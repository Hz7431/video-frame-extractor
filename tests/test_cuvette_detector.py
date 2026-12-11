"""Unit tests for the cuvette detector (pure helpers + real-model smoke).

The YOLOv8 ONNX inference itself was validated against ultralytics
PyTorch results on 8 real frames (Cuvette IoU >= 0.90, conf delta <=
0.02); here we pin the coordinate math and the model's graceful
behaviour.
"""
import os

import numpy as np
import pytest

from app.config import Settings
from app.services.cuvette_detector import (
    CLASS_NAMES, CuvetteDetector, Detection, ModelNotFoundError,
    best_of_class, expand_box, letterbox, postprocess_generic,
)


def test_class_names_match_trained_model():
    assert CLASS_NAMES == {0: 'item'}


# ---- letterbox -----------------------------------------------------

def test_letterbox_portrait_1080x1920():
    img = np.zeros((1920, 1080, 3), np.uint8)
    canvas, scale, x0, y0 = letterbox(img, 640)
    assert canvas.shape == (640, 640, 3)
    assert scale == pytest.approx(640 / 1920)
    assert y0 == 0
    assert x0 == (640 - int(round(1080 * scale))) // 2
    # padding columns filled with the letterbox grey
    assert (canvas[:, :x0] == 114).all()


def test_letterbox_square_needs_no_padding():
    canvas, scale, x0, y0 = letterbox(np.zeros((640, 640, 3), np.uint8))
    assert scale == 1.0 and x0 == 0 and y0 == 0
    assert canvas.shape == (640, 640, 3)


# ---- postprocess ---------------------------------------------------

def _raw(anchors):
    """anchors: (cx, cy, w, h, score_Cuvette, score_Solution) rows."""
    names = ['Cuvette', 'Solution']
    arr = np.zeros((4 + len(names), len(anchors)), np.float32)
    for i, row in enumerate(anchors):
        arr[:, i] = row
    return arr


def test_postprocess_maps_box_to_original_coords_and_filters_low_conf():
    raw = _raw([
        (100.0, 200.0, 50.0, 80.0, 0.90, 0.05),   # Cuvette, kept
        (600.0, 600.0, 40.0, 40.0, 0.05, 0.95),   # Solution, conf ok but...
        (300.0, 300.0, 20.0, 20.0, 0.10, 0.10),   # below threshold, dropped
    ])
    dets = postprocess_generic(raw, scale=0.5, x0=0, y0=0,
                               conf_thres=0.35, iou_thres=0.5,
                               class_names=['Cuvette', 'Solution'],
                               yolo_version='v8')
    classes = sorted(d.class_name for d in dets)
    assert classes == ['Cuvette', 'Solution']
    cuv = next(d for d in dets if d.class_name == 'Cuvette')
    # letterbox coords -> original: (cx - w/2 - x0)/scale ...
    assert cuv.box == (
        pytest.approx((100 - 25) / 0.5), pytest.approx((200 - 40) / 0.5),
        pytest.approx((100 + 25) / 0.5), pytest.approx((200 + 40) / 0.5),
    )


def test_postprocess_offsets_are_subtracted():
    raw = _raw([(110.0, 220.0, 50.0, 80.0, 0.90, 0.01)])
    dets = postprocess_generic(raw, scale=1.0, x0=10, y0=20,
                               conf_thres=0.35, iou_thres=0.5,
                               class_names=['Cuvette', 'Solution'],
                               yolo_version='v8')
    assert dets[0].box == (pytest.approx(75.0), pytest.approx(160.0),
                           pytest.approx(125.0), pytest.approx(240.0))


def test_postprocess_nms_keeps_higher_conf_duplicate():
    raw = _raw([
        (100.0, 100.0, 60.0, 60.0, 0.90, 0.01),
        (102.0, 101.0, 60.0, 60.0, 0.80, 0.01),   # near-duplicate
    ])
    dets = postprocess_generic(raw, scale=1.0, x0=0, y0=0,
                               conf_thres=0.35, iou_thres=0.5,
                               class_names=['Cuvette', 'Solution'],
                               yolo_version='v8')
    assert len(dets) == 1
    assert dets[0].conf == pytest.approx(0.90, abs=1e-3)


def test_postprocess_empty_on_all_below_threshold():
    raw = _raw([(100.0, 100.0, 60.0, 60.0, 0.10, 0.20)])
    assert postprocess_generic(raw, 1.0, 0, 0, 0.35, 0.5,
                               class_names=['Cuvette', 'Solution'],
                               yolo_version='v8') == []


# ---- crop box helpers ----------------------------------------------

def test_expand_box_by_margin():
    out = expand_box((100, 100, 200, 300), (480, 640, 3), margin=0.1)
    assert out == (90, 80, 210, 320)   # +10% of w=100 / h=200


def test_expand_box_clips_at_image_edges():
    out = expand_box((0, 0, 50, 50), (480, 640, 3), margin=0.5)
    assert out == (0, 0, 75, 75)


def test_expand_box_zero_margin_returns_same_ints():
    out = expand_box((10.4, 20.6, 99.9, 200.1), (480, 640, 3), margin=0.0)
    assert out == (10, 21, 100, 200)   # rounded to int pixels


def test_best_of_class_picks_highest_conf():
    dets = [Detection('Cuvette', 0.5, (0, 0, 1, 1)),
            Detection('Solution', 0.99, (0, 0, 1, 1)),
            Detection('Cuvette', 0.8, (2, 2, 3, 3))]
    assert best_of_class(dets, 'Cuvette').conf == 0.8
    assert best_of_class(dets, 'Solution').conf == 0.99
    assert best_of_class(dets, 'Nope') is None
    assert best_of_class([], 'Cuvette') is None


# ---- detector (real model, optional) -------------------------------

def test_missing_model_raises_clear_error(tmp_path):
    det = CuvetteDetector(str(tmp_path / 'nope.onnx'))
    with pytest.raises(ModelNotFoundError, match='cuvette'):
        det.detect(np.zeros((32, 32, 3), np.uint8))


@pytest.mark.skipif(not os.path.isfile(Settings().cuvette_model_path),
                    reason='cuvette.onnx not present')
def test_real_model_on_black_image_returns_no_detections():
    det = CuvetteDetector(Settings().cuvette_model_path, conf_thres=0.35)
    assert det.detect(np.zeros((480, 640, 3), np.uint8)) == []


# ---- vectorised postprocess vs reference loop ---------------------

def _naive_decode_v8(arr2, scale, x0, y0, conf_thres, iou_thres, names):
    """Reference pure-Python decode of a (4+nc) x N v8 tensor."""
    import cv2
    boxes, scores, cids, offsets = [], [], [], []
    for row in arr2.T:
        cid = int(np.argmax(row[4:]))
        conf = float(row[4 + cid])
        if conf < conf_thres:
            continue
        cx, cy, w, h = (float(v) for v in row[:4])
        x1 = (cx - w / 2 - x0) / scale
        y1 = (cy - h / 2 - y0) / scale
        x2 = (cx + w / 2 - x0) / scale
        y2 = (cy + h / 2 - y0) / scale
        boxes.append([x1, y1, x2 - x1, y2 - y1])
        scores.append(conf)
        cids.append(cid)
        offsets.append((x1, y1, x2, y2))
    idx = cv2.dnn.NMSBoxes(boxes, scores, conf_thres, iou_thres)
    out = []
    if idx is not None and len(idx):
        for i in np.array(idx).flatten():
            x1, y1, x2, y2 = offsets[i]
            out.append((names[cids[i]], scores[i], (x1, y1, x2, y2)))
    out.sort(key=lambda t: -t[1])
    return out


def test_postprocess_vectorized_matches_reference_loop():
    import cv2  # noqa: F401  (used by the reference decoder)
    names = ['Cuvette', 'Solution']
    rng = np.random.default_rng(20261014)
    scale, x0, y0, ct, it = 0.7, 12, 8, 0.35, 0.45
    for trial in range(20):
        n = int(rng.integers(100, 9000))
        raw = np.zeros((1, 4 + len(names), n), np.float32)
        raw[0, :4] = rng.uniform(20, 620, (4, n)).astype(np.float32)
        raw[0, 4:] = (rng.random((len(names), n)) * 0.95).astype(np.float32)
        for _ in range(40):  # inject some clearly-positive anchors
            j = int(rng.integers(n))
            c = int(rng.integers(len(names)))
            raw[0, 4 + c, j] = float(rng.uniform(0.5, 0.99))
        got = postprocess_generic(raw, scale, x0, y0, ct, it,
                                  class_names=names)
        exp = _naive_decode_v8(raw[0], scale, x0, y0, ct, it, names)
        assert len(got) == len(exp), f'trial {trial} count mismatch'
        for g, e in zip(got, exp):
            assert g.class_name == e[0]
            assert g.conf == pytest.approx(e[1], abs=1e-6)
            for a, b in zip(g.box, e[2]):
                assert a == pytest.approx(b, abs=1e-3)
