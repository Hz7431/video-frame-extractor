# -*- coding: utf-8 -*-
"""
YOLO ONNX detector backed by ONNX Runtime.

Same public interface and view-search strategy as
:class:`app.services.cuvette_detector.CuvetteDetector` (``detect`` returns
:class:`Detection` objects in original-image coordinates), but inference runs
on ONNX Runtime so it can use the DirectML (GPU) or the INT8 CPU engine
chosen by :mod:`app.services.accel`.

Preprocessing (letterbox / rotations / scales) and the vectorized
post-processing are reused from ``cuvette_detector`` so both backends stay
numerically identical.
"""
import os
import threading
from typing import List, Optional, Sequence

import cv2
import numpy as np

try:
    import onnxruntime as ort
except ImportError:  # optional dependency; cv2.dnn is the fallback
    ort = None

from .cuvette_detector import (
    CLASS_NAMES,
    Detection,
    ModelNotFoundError,
    ROTATIONS,
    SCALES,
    letterbox,
    map_box_through_scale,
    map_box_to_original,
    postprocess_generic,
    rotate_image,
    scale_image,
)


def _ort_threads() -> int:
    """Threads per session: half the logical cores, capped at 4.

    Measured on the 4-core / 8-thread machines this tool runs on: 4 threads
    is ~1.8x faster than ORT's default (all 8), and several videos running
    at once stop fighting over the same cores.
    ``VFE_ORT_THREADS`` overrides the value.
    """
    raw = os.environ.get('VFE_ORT_THREADS')
    if raw and raw.isdigit() and int(raw) > 0:
        return int(raw)
    return max(1, min(4, (os.cpu_count() or 2) // 2))


class ORTDetector:
    """Lazy, thread-safe YOLO ONNX detector via ONNX Runtime."""

    def __init__(self, model_path: str, conf_thres: float = 0.35,
                 iou_thres: float = 0.45,
                 class_names: Optional[Sequence[str]] = None,
                 input_size: int = 640,
                 providers: Optional[Sequence[str]] = None):
        self.model_path = model_path
        self.conf_thres = conf_thres
        self.iou_thres = iou_thres
        self.class_names = (list(class_names) if class_names
                            else list(CLASS_NAMES.values()))
        self.input_size = int(input_size)
        self.providers = list(providers) if providers else None
        self._sess = None  # type: Optional[ort.InferenceSession]
        self._input_name = None  # type: Optional[str]
        self._lock = threading.Lock()

    @property
    def n_classes(self) -> int:
        return len(self.class_names)

    def close(self) -> None:
        with self._lock:
            self._sess = None
            self._input_name = None

    def _ensure_loaded(self) -> None:
        if self._sess is not None:
            return
        if ort is None:
            raise RuntimeError("onnxruntime unavailable")
        if not os.path.isfile(self.model_path):
            raise ModelNotFoundError(
                f'model file not found: {self.model_path}')
        options = ort.SessionOptions()
        options.graph_optimization_level = \
            ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        threads = _ort_threads()
        if threads:
            options.intra_op_num_threads = threads
            options.inter_op_num_threads = 1
        self._sess = ort.InferenceSession(
            self.model_path, sess_options=options,
            providers=self.providers if self.providers is not None
            else ["CPUExecutionProvider"])
        self._input_name = self._sess.get_inputs()[0].name

    def _forward(self, canvas: np.ndarray) -> np.ndarray:
        # One C++ call does BGR->RGB, /255 and HWC->NCHW (the canvas is
        # already a square letterbox, so no resize/crop here).
        blob = cv2.dnn.blobFromImage(
            canvas, 1.0 / 255.0, swapRB=True, crop=False)
        out = self._sess.run(None, {self._input_name: blob})
        return out[0]

    def detect(self, bgr: np.ndarray,
               rotations: Optional[Sequence[int]] = None,
               scales: Optional[Sequence[float]] = None,
               conf_thres: Optional[float] = None,
               iou_thres: Optional[float] = None) -> List[Detection]:
        """Detect objects in a BGR image (same contract as CuvetteDetector)."""
        if bgr is None or bgr.size == 0:
            return []
        conf = self.conf_thres if conf_thres is None else conf_thres
        iou = self.iou_thres if iou_thres is None else iou_thres
        rots = tuple(rotations) if rotations else ROTATIONS
        scs = tuple(scales) if scales else SCALES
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
                raw = self._forward(canvas)
                dets = postprocess_generic(raw, lscale, x0, y0,
                                           conf, iou,
                                           self.class_names, self.input_size)
                for d in dets:
                    d.box = map_box_through_scale(d.box, sx, sy, scaled.shape)
                    d.box = map_box_to_original(d.box, rot, bgr.shape)
                    d.rotation = rot
                    d.scale = zoom
                found.extend(dets)
        return sorted(found, key=lambda d: -d.conf)
