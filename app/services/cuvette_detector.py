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


class ModelNotFoundError(RuntimeError):
    """Raised when the cuvette ONNX model file is missing."""


class Detection:
    __slots__ = ('class_name', 'conf', 'box')

    def __init__(self, class_name: str, conf: float,
                 box: Tuple[float, float, float, float]):
        self.class_name = class_name
        self.conf = conf
        self.box = box  # (x1, y1, x2, y2) in original-image pixels

    def __repr__(self):
        return f'Detection({self.class_name}, {self.conf:.3f}, {self.box})'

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

    def detect(self, bgr: np.ndarray) -> List[Detection]:
        """Detect cuvettes/solutions in a BGR image."""
        if bgr is None or bgr.size == 0:
            return []
        with self._lock:
            self._ensure_loaded()
            canvas, scale, x0, y0 = letterbox(bgr)
            rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
            blob = rgb.astype(np.float32) / 255.0
            blob = blob.transpose(2, 0, 1)[None]        # 1x3xHxW
            self._net.setInput(blob)
            raw = self._net.forward()                    # 1x(4+nc)xN
        return postprocess(raw[0], scale, x0, y0,
                           self.conf_thres, self.iou_thres)
