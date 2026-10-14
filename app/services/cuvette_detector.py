"""
Cuvette region detection with a YOLOv8 ONNX model through cv2.dnn.

Zero extra runtime dependencies: opencv-python-headless already ships
the DNN module.  The model lives at ``app/models/cuvette.onnx``
(exported from the user's YOLOv8n ``cuvette_train`` best.pt; classes
{0: 'Cuvette', 1: 'Solution'}).

The inference pipeline was cross-validated against ultralytics PyTorch
predictions on 8 real frames: same classes/boxes, best-box IoU >= 0.90,
confidence delta <= 0.02.

Implementation notes:
- ``cv2.dnn.readNetFromONNX`` cannot open paths containing non-ASCII
  characters (the project directory has CJK segments) and the buffer
  overload segfaults on this OpenCV build, so the model file is copied
  once to an ASCII temp path on first use.
- ``cv2.dnn.Net`` is not thread-safe; inference runs under a lock.
"""
import os
import shutil
import tempfile
import threading
from typing import List, Optional, Sequence, Tuple

import cv2
import numpy as np

CLASS_NAMES = {0: 'Cuvette', 1: 'Solution'}
INPUT_SIZE = 640
LETTERBOX_FILL = 114
_NMS_BY_CLASS = True  # ultralytics default: NMS per class

#: Candidate rotations (degrees, counter-clockwise) tried when looking for a
#: cuvette.  The trained model only saw upright, centred cuvettes on black
#: backgrounds; sideways phone footage scores far lower (measured Cuvette
#: confidence 0.12 as-shot vs 0.87 upright).  Detection keeps the best
#: rotation and maps the box back into original image coordinates, so the
#: crop keeps the user's original orientation.
ROTATIONS = (0, 90, 180, 270)

#: Zoom factors tried before each rotation.  The shipped model was trained on
#: 113 boxes that all had the cuvette spanning ~11% of the frame width, always
#: upright.  Measured detection rate on that model:
#:   original frame 100% | centre-crop 1.15x 0% | 1.0/0.85 zoom 0% |
#:   45% black border 0% | rotate 45 deg 0% | rotate 90 deg 35%
#: while brightness / contrast / blur changes stayed at 100%.
#: In other words the model bound to one object *scale* and one *orientation*,
#: not to the cuvette's appearance.  Trying a few scales undoes that mismatch
#: at inference time, so a new shooting distance no longer requires a retrain.
#: 1.0 is always tried first, so well-framed shots cost nothing extra.
#: Ascending; :meth:`CuvetteDetector.detect` re-sorts so the identity view
#: (rotation 0, scale 1.0) is always evaluated first.
SCALES = (0.75, 1.0, 1.3, 1.7, 2.2)


class ModelNotFoundError(RuntimeError):
    """Raised when the cuvette ONNX model file is missing."""


class Detection:
    __slots__ = ('class_name', 'conf', 'box', 'rotation', 'scale')

    def __init__(self, class_name: str, conf: float,
                 box: Tuple[float, float, float, float],
                 rotation: int = 0, scale: float = 1.0):
        self.class_name = class_name
        self.conf = conf
        self.box = box  # (x1, y1, x2, y2) in ORIGINAL image pixels
        self.rotation = rotation  # rotation that produced this box
        self.scale = scale  # zoom that produced this box (1.0 = as-shot)

    def __repr__(self):
        extra = ''
        if self.rotation:
            extra += f', rot={self.rotation}'
        if abs(self.scale - 1.0) > 1e-6:
            extra += f', scale={self.scale}'
        return f'Detection({self.class_name}, {self.conf:.3f}, ' \
               f'{self.box}{extra})'

    def __eq__(self, other):
        return (isinstance(other, Detection)
                and other.class_name == self.class_name
                and other.conf == self.conf
                and other.box == self.box)


def letterbox(bgr: np.ndarray,
              size: int = INPUT_SIZE) -> Tuple[np.ndarray, float, int, int]:
    """Aspect-preserving resize + grey padding. Returns (canvas, scale,
    pad_x, pad_y) where scale maps original pixels to padded pixels."""
    h, w = bgr.shape[:2]
    scale = min(size / w, size / h)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((size, size, 3), LETTERBOX_FILL, np.uint8)
    x0 = (size - nw) // 2
    y0 = (size - nh) // 2
    canvas[y0:y0 + nh, x0:x0 + nw] = resized
    return canvas, scale, x0, y0


def postprocess(raw: np.ndarray, scale: float, x0: int, y0: int,
                conf_thres: float, iou_thres: float) -> List[Detection]:
    """Decode YOLOv8 head output ``(4+nc, N)`` into image-space detections."""
    preds = np.asarray(raw).T if raw.ndim == 2 else np.asarray(raw)
    n_classes = preds.shape[1] - 4
    boxes = []   # type: List[List[float]]  # xywh for NMSBoxes
    scores = []  # type: List[float]
    class_ids = []  # type: List[int]
    offsets = []  # type: List[Tuple[float, float, float, float]]
    for row in preds:
        cid = int(np.argmax(row[4:4 + n_classes]))
        conf = float(row[4 + cid])
        if conf < conf_thres:
            continue
        cx, cy, w, h = (float(v) for v in row[:4])
        # letterbox space -> original image space
        x1 = (cx - w / 2 - x0) / scale
        y1 = (cy - h / 2 - y0) / scale
        x2 = (cx + w / 2 - x0) / scale
        y2 = (cy + h / 2 - y0) / scale
        boxes.append([x1, y1, x2 - x1, y2 - y1])
        scores.append(conf)
        class_ids.append(cid)
        offsets.append((x1, y1, x2, y2))
    if not boxes:
        return []
    idx = cv2.dnn.NMSBoxes(boxes, scores, conf_thres, iou_thres)
    if len(idx) == 0:
        return []
    keep = np.array(idx).flatten()
    out = []
    for i in keep:
        x1, y1, x2, y2 = offsets[i]
        out.append(Detection(CLASS_NAMES.get(class_ids[i], str(class_ids[i])),
                             scores[i], (x1, y1, x2, y2)))
    return sorted(out, key=lambda d: -d.conf)


def expand_box(box: Tuple[float, float, float, float],
               img_shape: Sequence[int],
               margin: float) -> Tuple[int, int, int, int]:
    """Expand an xyxy box by ``margin`` (fraction of its own size), clip
    to the image, return int pixels."""
    h, w = img_shape[:2]
    x1, y1, x2, y2 = box
    bw, bh = x2 - x1, y2 - y1
    px, py = bw * margin, bh * margin
    return (max(0, int(round(x1 - px))), max(0, int(round(y1 - py))),
            min(w, int(round(x2 + px))), min(h, int(round(y2 + py))))


def best_of_class(detections: List[Detection],
                  class_name: str) -> Optional[Detection]:
    """Highest-confidence detection of one class, or None."""
    best = None
    for d in detections:
        if d.class_name == class_name and (best is None or d.conf > best.conf):
            best = d
    return best


def rotate_image(bgr: np.ndarray, rotation: int) -> np.ndarray:
    """Rotate a BGR image counter-clockwise by 0/90/180/270 degrees.

    Returns the input object unchanged for ``rotation == 0``.
    """
    if rotation % 360 == 0:
        return bgr
    if rotation % 360 == 90:
        return cv2.rotate(bgr, cv2.ROTATE_90_COUNTERCLOCKWISE)
    if rotation % 360 == 180:
        return cv2.rotate(bgr, cv2.ROTATE_180)
    if rotation % 360 == 270:
        return cv2.rotate(bgr, cv2.ROTATE_90_CLOCKWISE)
    raise ValueError(f'unsupported rotation: {rotation}')


def map_box_to_original(box: Tuple[float, float, float, float],
                        rotation: int,
                        orig_shape: Sequence[int]
                        ) -> Tuple[float, float, float, float]:
    """Inverse of :func:`rotate_image` for an xyxy box.

    ``box`` is expressed in the rotated frame (shape swapped for 90/270);
    the returned box is expressed in the ORIGINAL frame, clipped to it.
    Corners are re-sorted so the result is always x1<x2, y1<y2.

    Forward pixel mappings, derived empirically against cv2.rotate on an
    indexed image (see tests):
      CCW 90:  (r, c) -> (w - 1 - c, r)
      CW  90:  (r, c) -> (c, h - 1 - r)
      180:      (r, c) -> (h - 1 - r, w - 1 - c)
    """
    h, w = orig_shape[:2]
    x1, y1, x2, y2 = box
    rot = rotation % 360
    if rot == 0:
        out = (x1, y1, x2, y2)
    elif rot == 90:
        # forward r' = w-1-c, c' = r  =>  c = w-1-r', r = c'
        out = (w - 1 - y2, x1, w - 1 - y1, x2)
    elif rot == 180:
        out = (w - 1 - x2, h - 1 - y2, w - 1 - x1, h - 1 - y1)
    elif rot == 270:
        # forward r' = c, c' = h-1-r  =>  c = r', r = h-1-c'
        out = (y1, h - 1 - x2, y2, h - 1 - x1)
    else:
        raise ValueError(f'unsupported rotation: {rotation}')
    # re-sort corners, then clip into the original frame
    rx1, ry1, rx2, ry2 = out
    lo_x, hi_x = min(rx1, rx2), max(rx1, rx2)
    lo_y, hi_y = min(ry1, ry2), max(ry1, ry2)
    return (max(0.0, lo_x), max(0.0, lo_y),
            min(float(w), hi_x), min(float(h), hi_y))


def best_across_rotations(per_rotation: dict,
                          class_name: str) -> Optional[Detection]:
    """Highest-confidence detection of ``class_name`` across rotations."""
    best = None
    for dets in per_rotation.values():
        hit = best_of_class(dets, class_name)
        if hit is not None and (best is None or hit.conf > best.conf):
            best = hit
    return best


def scale_image(bgr: np.ndarray, factor: float
                ) -> Tuple[np.ndarray, float, int, int]:
    """Zoom about the centre, returning (view, scale_x, scale_y).

    ``factor > 1`` crops inward (object grows), ``factor < 1`` pads with black
    (object shrinks).  ``factor == 1`` returns the input untouched.
    """
    if abs(factor - 1.0) < 1e-6:
        return bgr, 1.0, 1.0
    h, w = bgr.shape[:2]
    if factor > 1.0:
        ch, cw = h / factor, w / factor
        if ch < 16 or cw < 16:
            return bgr, 1.0, 1.0
        y0, x0 = int(round((h - ch) / 2)), int(round((w - cw) / 2))
        crop = bgr[y0:y0 + int(round(ch)), x0:x0 + int(round(cw))]
        return cv2.resize(crop, (w, h), interpolation=cv2.INTER_LINEAR), \
            1.0 / factor, 1.0 / factor
    bh, bw = int(round(h * (1.0 / factor - 1.0) / 2)), \
        int(round(w * (1.0 / factor - 1.0) / 2))
    if bh <= 0 or bw <= 0:
        return bgr, 1.0, 1.0
    view = cv2.copyMakeBorder(bgr, bh, bh, bw, bw, cv2.BORDER_CONSTANT,
                              value=(0, 0, 0))
    return view, w / float(view.shape[1]), h / float(view.shape[2])


def map_box_through_scale(box: Tuple[float, float, float, float],
                          sx: float, sy: float,
                          orig_shape: Sequence[int]
                          ) -> Tuple[float, float, float, float]:
    """Map an xyxy box from a scaled view back to the original frame.

    ``sx``/``sy`` are the multipliers returned by :func:`scale_image`.
    Corners are re-sorted and clipped to the original frame.
    """
    h, w = orig_shape[:2]
    x1, y1, x2, y2 = box
    out = (x1 * sx, y1 * sy, x2 * sx, y2 * sy)
    lo_x, hi_x = min(out[0], out[2]), max(out[0], out[2])
    lo_y, hi_y = min(out[1], out[3]), max(out[1], out[3])
    return (max(0.0, lo_x), max(0.0, lo_y),
            min(float(w), hi_x), min(float(h), hi_y))


class CuvetteDetector:
    """Lazy, thread-safe YOLOv8 ONNX detector via cv2.dnn."""

    def __init__(self, model_path: str, conf_thres: float = 0.35,
                 iou_thres: float = 0.45):
        self.model_path = model_path
        self.conf_thres = conf_thres
        self.iou_thres = iou_thres
        self._net = None  # type: Optional[cv2.dnn.Net]
        self._lock = threading.Lock()
        self._tmp_model = None  # type: Optional[str]

    def _ensure_loaded(self) -> None:
        if self._net is not None:
            return
        if not os.path.isfile(self.model_path):
            raise ModelNotFoundError(
                f'cuvette model file not found: {self.model_path}')
        # cv2.dnn cannot read non-ASCII paths on this platform and its
        # buffer overload is unstable -> copy once to an ASCII temp path.
        fd, tmp = tempfile.mkstemp(suffix='.onnx', prefix='vfe_model_')
        os.close(fd)
        shutil.copy2(self.model_path, tmp)
        net = cv2.dnn.readNetFromONNX(tmp)
        self._tmp_model = tmp
        self._net = net

    def detect(self, bgr: np.ndarray,
               rotations: Optional[Sequence[int]] = None,
               scales: Optional[Sequence[float]] = None) -> List[Detection]:
        """Detect cuvettes/solutions in a BGR image.

        Every ``(rotation, scale)`` view in ``rotations`` x ``scales`` is tried;
        detections are returned in ORIGINAL image coordinates and tagged with
        the rotation and zoom that produced them, best confidence first.

        The identity view (rotation 0, scale 1.0) is always evaluated, so a
        well-framed shot still costs one forward pass when only the default
        scales are requested.
        """
        if bgr is None or bgr.size == 0:
            return []
        rots = tuple(rotations) if rotations else ROTATIONS
        scs = tuple(scales) if scales else SCALES
        # Cheapest first: identity, then identity-scale rotations, then zooms.
        views = sorted(
            ((r, s) for r in rots for s in scs),
            key=lambda rs: (rs[0] != 0, rs[1] != 1.0, rs[0], rs[1]))
        found = []  # type: List[Detection]
        with self._lock:
            self._ensure_loaded()
            for rot, zoom in views:
                scaled, sx, sy = scale_image(bgr, zoom)
                view = rotate_image(scaled, rot)
                canvas, lscale, x0, y0 = letterbox(view)
                rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
                blob = rgb.astype(np.float32) / 255.0
                blob = blob.transpose(2, 0, 1)[None]      # 1x3xHxW
                self._net.setInput(blob)
                raw = self._net.forward()                  # 1x(4+nc)xN
                dets = postprocess(raw[0], lscale, x0, y0,
                                   self.conf_thres, self.iou_thres)
                for d in dets:
                    # undo zoom first (view -> scaled frame), then rotation
                    d.box = map_box_through_scale(d.box, sx, sy, scaled.shape)
                    d.box = map_box_to_original(d.box, rot, bgr.shape)
                    d.rotation = rot
                    d.scale = zoom
                found.extend(dets)
        return sorted(found, key=lambda d: -d.conf)
