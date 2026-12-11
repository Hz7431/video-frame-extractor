"""Tests for crop uprighting, explicit rotation and TTA dedupe helpers."""
import numpy as np
import cv2

from app.services.orientation import rotate_crop, upright_landscape_crop
from app.services.cuvette_detector import Detection, dedupe_detections


def _landscape(bright_side: str) -> np.ndarray:
    img = np.zeros((100, 200, 3), np.uint8)
    if bright_side == 'left':
        img[:, :60] = 220
    else:
        img[:, 140:] = 220
    return img


def test_portrait_crop_is_left_untouched():
    img = np.zeros((200, 100, 3), np.uint8)
    out, applied = upright_landscape_crop(img)
    assert not applied
    assert out.shape == img.shape


def test_landscape_left_solution_rotates_ccw_to_portrait():
    img = _landscape('left')
    out, applied = upright_landscape_crop(img)
    assert applied
    h, w = out.shape[:2]
    assert h > w  # uprighted to portrait


def test_landscape_right_solution_rotates_cw_to_portrait():
    img = _landscape('right')
    out, applied = upright_landscape_crop(img)
    assert applied
    h, w = out.shape[:2]
    assert h > w


def test_rotate_crop_explicit_angles():
    img = np.zeros((100, 200, 3), np.uint8)
    for angle in ('90', '180', '270'):
        out, applied = rotate_crop(img, angle)
        assert applied
    out, applied = rotate_crop(img, 'none')
    assert not applied
    assert out.shape == img.shape


def test_dedupe_keeps_highest_confidence_same_class():
    a = Detection('item', 0.9, (10, 10, 60, 90))
    b = Detection('item', 0.6, (12, 12, 62, 92))  # near-duplicate
    kept = dedupe_detections([a, b], 0.45)
    assert len(kept) == 1
    assert kept[0].conf == 0.9


def test_dedupe_keeps_different_classes():
    a = Detection('item', 0.9, (10, 10, 60, 90))
    b = Detection('solution', 0.8, (12, 12, 62, 92))
    kept = dedupe_detections([a, b], 0.45)
    assert len(kept) == 2


def test_dedupe_separate_boxes_both_kept():
    a = Detection('item', 0.9, (10, 10, 50, 80))
    b = Detection('item', 0.8, (120, 10, 160, 80))
    kept = dedupe_detections([a, b], 0.45)
    assert len(kept) == 2
