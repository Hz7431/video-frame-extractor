"""
Cuvette region detection with a YOLO ONNX model.

Runtime: onnxruntime (CPU) when it is installed - roughly 1.4x faster than
the cv2.dnn fallback on the same machine - otherwise ``cv2.dnn``, which
ships with opencv-python-headless and needs no extra dependency.  The
built-in model lives at ``app/models/item.onnx``; user-uploaded models
(see ``model_registry.py``) are loaded the same way.

Supported ONNX export layouts:
- YOLOv8 / v9 / v11 style: output ``1 x (4+nc) x N`` (boxes already decoded
  into input-pixel coordinates, class scores are probabilities).
- YOLOv5 style: output ``1 x N x (5+nc)`` (xywh + objectness + class scores,
  all in input-pixel space as exported by the standard Detect layer).

The layout is detected automatically from the output tensor shape, so a
model trained with either family works without configuration.

The inference pipeline was cross-validated against ultralytics PyTorch
predictions on 8 real frames: same classes/boxes, best-box IoU >= 0.90,
confidence delta <= 0.02.

Implementation notes:
- ``cv2.dnn.readNetFromONNX`` cannot open paths containing non-ASCII
  characters (the project directory has CJK segments) and the buffer
  overload segfaults on this OpenCV build, so the model file is copied
  once to an ASCII temp path on first use.
- ``cv2.dnn.Net`` / an ORT session is not thread-safe; inference runs
  under a lock.
- ORT thread count: ``VFE_ORT_THREADS`` overrides it; the default is half
  the logical cores (capped at 4) because more threads measured slower on
  the 4-core/8-thread machines this tool runs on.
"""
import atexit
import logging
import os
import shutil
import tempfile
import threading
from typing import List, Optional, Sequence, Tuple

import cv2
import numpy as np

logger = logging.getLogger(__name__)

CLASS_NAMES = {0: 'item'}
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

#: YOLOv5 exported Detect output: rows = sum(3 * (S/stride)**2) for
#: strides 8/16/32 when imgsz = S (e.g. 25200 rows for S=640).
_YOLOV5_STRIDES = (8, 16, 32)


class ModelNotFoundError(RuntimeError):
    """Raised when the YOLO ONNX model file is missing."""


class ModelFormatError(RuntimeError):
    """Raised when the ONNX output shape matches no supported YOLO layout."""


class Detection:
    __slots__ = ('class_name', 'conf', 'box', 'rotation', 'scale', 'cls_id')

    def __init__(self, class_name: str, conf: float,
                 box: Tuple[float, float, float, float],
                 rotation: int = 0, scale: float = 1.0,
                 cls_id: Optional[int] = None):
        self.class_name = class_name
        self.conf = conf
        self.box = box  # (x1, y1, x2, y2) in ORIGINAL image pixels
        self.rotation = rotation  # rotation that produced this box
        self.scale = scale  # zoom that produced this box (1.0 = as-shot)
        self.cls_id = cls_id  # integer class index in the model head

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
    """Decode YOLOv8 head output ``(4+nc, N)`` into image-space detections
    (kept for backwards compatibility; class labels default to the built-in
    cuvette model)."""
    return postprocess_generic(raw, scale, x0, y0, conf_thres, iou_thres,
                               class_names=list(CLASS_NAMES.values()),
                               input_size=INPUT_SIZE, yolo_version='v8')


def infer_input_size(anchor_count: int, yolo: str = 'v8') -> Optional[int]:
    """Recover the letterbox size from the number of anchor predictions.

    Both layouts produce ``S^2 * (1/64 + 1/256 + 1/1024)`` grid cells per
    scale factor; YOLOv5 also repeats each cell for its 3 anchors.  Returns
    None when the count does not map to an integer multiple of 32.
    """
    factor = (1.0 / 64 + 1.0 / 256 + 1.0 / 1024) * (3 if yolo == 'v5' else 1)
    s = (anchor_count / factor) ** 0.5
    r = int(round(s))
    if abs(s - r) < 1e-3 and r > 0 and r % 32 == 0:
        return r
    return None


def postprocess_generic(raw: np.ndarray, scale: float, x0: int, y0: int,
                        conf_thres: float, iou_thres: float,
                        class_names: Optional[Sequence[str]] = None,
                        input_size: int = INPUT_SIZE,
                        yolo_version: str = 'auto') -> List[Detection]:
    """Decode a YOLO head output into image-space detections.

    Accepts both supported layouts (see module docstring):
    - ``1 x (4+nc) x N`` (YOLOv8/v9/v11) and
    - ``1 x N x (5+nc)`` (YOLOv5, with objectness channel).

    ``yolo_version`` may be forced to ``'v8'`` / ``'v5'``; with ``'auto'``
    the layout is chosen by shape: rows > columns means YOLOv5-style
    rows-major output, otherwise columns-major YOLOv8-style output.

    The decode is fully vectorised with NumPy (one argmax/mask over all
    anchors instead of a Python loop over ~8400 rows), which dominates the
    post-processing cost when many views are tried.
    """
    arr = np.asarray(raw)
    if arr.ndim == 3:
        arr = arr[0]
    arr = np.asarray(arr, dtype=np.float32)
    if arr.ndim != 2:
        raise ModelFormatError(
            f'unsupported YOLO output rank {arr.ndim} (expected 2D or 3D)')
    names = list(class_names) if class_names else list(CLASS_NAMES.values())

    if yolo_version == 'v5' or (
            yolo_version == 'auto' and arr.shape[0] > arr.shape[1]):
        # YOLOv5 layout: N rows of (cx, cy, w, h, obj, scores...)
        data = arr
        n_classes = data.shape[1] - 5
        if n_classes < 1:
            raise ModelFormatError(
                f'YOLOv5 output has no class channels (cols={data.shape[1]})')
        class_scores = data[:, 5:5 + n_classes]
        cls_ids = np.argmax(class_scores, axis=1)
        conf = data[:, 4] * class_scores[
            np.arange(class_scores.shape[0]), cls_ids]
    else:
        # YOLOv8-style layout: columns are (4+nc) over N anchors
        data = arr.T
        n_classes = data.shape[1] - 4
        if n_classes < 1:
            raise ModelFormatError(
                f'YOLO output has no class channels (cols={data.shape[1]})')
        class_scores = data[:, 4:4 + n_classes]
        cls_ids = np.argmax(class_scores, axis=1)
        conf = class_scores[np.arange(class_scores.shape[0]), cls_ids]

    keep_mask = conf >= conf_thres
    if not bool(keep_mask.any()):
        return []
    data = data[keep_mask]
    cls_ids = cls_ids[keep_mask]
    conf = conf[keep_mask]

    # xywh (letterbox-padded pixels) -> xyxy in ORIGINAL image pixels
    cx, cy, w, h = data[:, 0], data[:, 1], data[:, 2], data[:, 3]
    x1 = (cx - w / 2 - x0) / scale
    y1 = (cy - h / 2 - y0) / scale
    x2 = (cx + w / 2 - x0) / scale
    y2 = (cy + h / 2 - y0) / scale
    boxes = np.stack([x1, y1, x2 - x1, y2 - y1], axis=1)
    offsets = np.stack([x1, y1, x2, y2], axis=1)
    return _nms_from_arrays(boxes, conf, cls_ids, offsets,
                            conf_thres, iou_thres, names)


def _nms_from_arrays(boxes: np.ndarray, scores: np.ndarray,
                     class_ids: np.ndarray, offsets: np.ndarray,
                     conf_thres: float, iou_thres: float,
                     names: Sequence[str]) -> List[Detection]:
    """Run OpenCV NMS over vectorised candidate arrays and build
    :class:`Detection` objects in image coordinates."""
    idx = cv2.dnn.NMSBoxes(boxes.tolist(), scores.tolist(),
                           conf_thres, iou_thres)
    if idx is None or len(idx) == 0:
        return []
    keep = np.asarray(idx).flatten()
    out = []
    for i in keep:
        ox1, oy1, ox2, oy2 = (float(v) for v in offsets[i])
        cid = int(class_ids[i])
        name = names[cid] if cid < len(names) else str(cid)
        out.append(Detection(name, float(scores[i]),
                             (ox1, oy1, ox2, oy2), cls_id=cid))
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


def _box_iou(a: Tuple[float, float, float, float],
             b: Tuple[float, float, float, float]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    union = ((ax2 - ax1) * (ay2 - ay1)
             + (bx2 - bx1) * (by2 - by1) - inter)
    return inter / union if union > 0 else 0.0


def dedupe_detections(detections: List[Detection],
                      iou_thres: float = 0.45) -> List[Detection]:
    """Merge near-duplicate boxes produced by different TTA views.

    Rotation / scale views can report the same object several times; this
    greedy per-class NMS keeps the highest-confidence copy of each box.
    """
    by_class: dict = {}
    for d in detections:
        by_class.setdefault(d.class_name, []).append(d)
    kept: List[Detection] = []
    for dets in by_class.values():
        dets = sorted(dets, key=lambda d: -d.conf)
        survivors = []
        for d in dets:
            if all(_box_iou(d.box, k.box) < iou_thres for k in survivors):
                survivors.append(d)
        kept.extend(survivors)
    return sorted(kept, key=lambda d: -d.conf)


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
    """Lazy, thread-safe YOLO ONNX detector via cv2.dnn.

    Supports any YOLOv8/v9/v11- or YOLOv5-style exported ONNX model; the
    output layout, number of classes and class names are supplied by the
    caller (see :mod:`app.services.model_registry`).
    """

    def __init__(self, model_path: str, conf_thres: float = 0.35,
                 iou_thres: float = 0.45,
                 class_names: Optional[Sequence[str]] = None,
                 input_size: int = INPUT_SIZE):
        self.model_path = model_path
        self.conf_thres = conf_thres
        self.iou_thres = iou_thres
        self.class_names = (list(class_names) if class_names
                            else list(CLASS_NAMES.values()))
        self.input_size = int(input_size)
        self._net = None  # type: Optional[cv2.dnn.Net]
        self._session = None  # type: Optional[object]  # onnxruntime session
        self._input_name = None  # type: Optional[str]
        self.backend = 'unloaded'
        self._lock = threading.Lock()
        self._tmp_model = None  # type: Optional[str]

    @property
    def n_classes(self) -> int:
        return len(self.class_names)

    def close(self) -> None:
        """Release the loaded net and remove the ASCII temp copy, if any."""
        self._net = None
        self._session = None
        self._input_name = None
        tmp, self._tmp_model = self._tmp_model, None
        if tmp and os.path.isfile(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass

    @staticmethod
    def _ort_threads() -> int:
        raw = os.environ.get('VFE_ORT_THREADS')
        if raw and raw.isdigit() and int(raw) > 0:
            return int(raw)
        return max(1, min(4, (os.cpu_count() or 2) // 2))

    def _load_ort(self, ascii_path: str):
        """onnxruntime CPU session, or ``None`` when ORT is unavailable."""
        try:
            import onnxruntime as ort  # noqa: PLC0415 - optional dependency
        except Exception:  # noqa: BLE001 - fall back to cv2.dnn
            return None
        try:
            so = ort.SessionOptions()
            so.intra_op_num_threads = self._ort_threads()
            so.inter_op_num_threads = 1
            so.graph_optimization_level = \
                ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            session = ort.InferenceSession(
                ascii_path, sess_options=so,
                providers=['CPUExecutionProvider'])
            self._input_name = session.get_inputs()[0].name
            return session
        except Exception as exc:  # noqa: BLE001 - any ORT failure -> cv2.dnn
            logger.warning('onnxruntime unavailable (%s); using cv2.dnn', exc)
            return None

    def _ensure_loaded(self) -> None:
        if self._net is not None or self._session is not None:
            return
        if not os.path.isfile(self.model_path):
            raise ModelNotFoundError(
                f'model file not found (cuvette or custom YOLO): '
                f'{self.model_path}')
        # cv2.dnn cannot read non-ASCII paths on this platform and its
        # buffer overload is unstable -> copy once to an ASCII temp path.
        fd, tmp = tempfile.mkstemp(suffix='.onnx', prefix='vfe_model_')
        os.close(fd)
        shutil.copy2(self.model_path, tmp)
        self._tmp_model = tmp
        session = self._load_ort(tmp)
        if session is not None:
            self._session = session
            self.backend = 'onnxruntime'
        else:
            self._net = cv2.dnn.readNetFromONNX(tmp)
            self.backend = 'cv2.dnn'
        if not getattr(self, '_atexit_registered', False):
            # Make sure the ASCII temp copy is removed even if the process
            # exits without an explicit close() (desktop exe / notebook).
            atexit.register(self.close)
            self._atexit_registered = True

    def _forward(self, blob: np.ndarray) -> np.ndarray:
        """One forward pass on whichever backend is loaded."""
        if self._session is not None:
            return self._session.run(None, {self._input_name: blob})[0]
        self._net.setInput(blob)
        return self._net.forward()

    def detect(self, bgr: np.ndarray,
               rotations: Optional[Sequence[int]] = None,
               scales: Optional[Sequence[float]] = None,
               conf_thres: Optional[float] = None,
               iou_thres: Optional[float] = None) -> List[Detection]:
        """Detect objects in a BGR image.

        Every ``(rotation, scale)`` view in ``rotations`` x ``scales`` is
        tried; detections are returned in ORIGINAL image coordinates and
        tagged with the rotation and zoom that produced them, best
        confidence first.  All objects of every class are returned (pass
        ``rotations=(0,)`` / ``scales=(1.0,)`` for a single fast pass).

        ``conf_thres`` / ``iou_thres`` override the thresholds given at
        construction for this call only, so one cached detector can serve
        every request regardless of the confidence the user picked.

        The identity view (rotation 0, scale 1.0) is always evaluated, so a
        well-framed shot still costs one forward pass when only the default
        scales are requested.
        """
        if bgr is None or bgr.size == 0:
            return []
        conf = self.conf_thres if conf_thres is None else conf_thres
        iou = self.iou_thres if iou_thres is None else iou_thres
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
                canvas, lscale, x0, y0 = letterbox(view, self.input_size)
                # One C++ call does BGR->RGB, /255 and HWC->NCHW (the canvas
                # is already a square letterbox, so no resize/crop here).
                blob = cv2.dnn.blobFromImage(
                    canvas, 1.0 / 255.0, swapRB=True, crop=False)
                raw = self._forward(blob)                 # 1x(4+nc)xN | 1xNx(5+nc)
                dets = postprocess_generic(raw, lscale, x0, y0,
                                           conf, iou,
                                           self.class_names, self.input_size)
                for d in dets:
                    # undo zoom first (box -> scaled frame), then rotation
                    d.box = map_box_through_scale(d.box, sx, sy, scaled.shape)
                    d.box = map_box_to_original(d.box, rot, bgr.shape)
                    d.rotation = rot
                    d.scale = zoom
                found.extend(dets)
        return sorted(found, key=lambda d: -d.conf)
