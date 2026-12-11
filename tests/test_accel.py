# -*- coding: utf-8 -*-
import glob
import os

import pytest

from app.services import accel


def test_pick_primary_discrete_priority():
    names = ["GameViewer Virtual Display Adapter",
             "Intel(R) Iris(R) Xe Graphics",
             "NVIDIA GeForce MX450"]
    assert accel.pick_primary_gpu(names) == "NVIDIA GeForce MX450"


def test_pick_primary_amd_priority():
    names = ["Intel(R) UHD Graphics", "AMD Radeon RX 6800"]
    assert accel.pick_primary_gpu(names) == "AMD Radeon RX 6800"


def test_pick_primary_filters_virtual():
    assert accel.pick_primary_gpu(
        ["GameViewer Virtual Display Adapter"]) is None
    assert accel.pick_primary_gpu([]) is None


def test_pick_primary_igpu_fallback():
    assert accel.pick_primary_gpu(
        ["Intel(R) Iris(R) Xe Graphics"]) == "Intel(R) Iris(R) Xe Graphics"


def test_registry_gpus_is_list():
    assert isinstance(accel._gpus_from_registry(), list)


def test_is_available_bool():
    assert isinstance(accel.is_available(), bool)


VAL_DIR = r"E:\cuvette_training_server\data\unified_data\images\val"


def _first_real_image():
    paths = sorted(glob.glob(os.path.join(VAL_DIR, "*.jpg")))
    if not paths:
        return None, None
    import cv2
    return cv2.imread(paths[0]), paths[0]


@pytest.mark.skipif(not accel.is_available(),
                    reason="onnxruntime not installed")
def test_ort_cpu_detects_real_image():
    import cv2
    from app.services.ort_detector import ORTDetector
    img, _ = _first_real_image()
    if img is None:
        pytest.skip("no real calibration images")
    det = ORTDetector("app/models/item.onnx", class_names=["item"],
                      providers=["CPUExecutionProvider"])
    dets = det.detect(img, rotations=(0,), scales=(1.0,))
    assert len(dets) >= 1
    assert dets[0].class_name == "item"
    det.close()


@pytest.mark.skipif(not accel.is_available(),
                    reason="onnxruntime not installed")
def test_ort_and_cv2_agree():
    import cv2
    from app.services.cuvette_detector import CuvetteDetector
    from app.services.ort_detector import ORTDetector

    def iou(a, b):
        ax1, ay1, ax2, ay2 = a
        bx1, by1, bx2, by2 = b
        ix1, iy1 = max(ax1, bx1), max(ay1, by1)
        ix2, iy2 = min(ax2, bx2), min(ay2, by2)
        inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
        ua = (ax2 - ax1) * (ay2 - ay1) + (bx2 - bx1) * (by2 - by1) - inter
        return inter / ua if ua > 0 else 0.0

    img, _ = _first_real_image()
    if img is None:
        pytest.skip("no real calibration images")
    ort_det = ORTDetector("app/models/item.onnx", class_names=["item"],
                          providers=["CPUExecutionProvider"])
    cv_det = CuvetteDetector("app/models/item.onnx", class_names=["item"])
    d_ort = ort_det.detect(img, rotations=(0,), scales=(1.0,))
    d_cv = cv_det.detect(img, rotations=(0,), scales=(1.0,))
    assert d_ort and d_cv
    assert iou(d_ort[0].box, d_cv[0].box) >= 0.9
    ort_det.close()
    cv_det.close()
