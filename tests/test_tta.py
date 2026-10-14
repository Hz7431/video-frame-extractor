"""Tests for multi-scale test-time augmentation in the cuvette detector."""
import numpy as np
import pytest

from app.services.cuvette_detector import (
    SCALES, Detection, map_box_through_scale, scale_image,
)


# ------------------------------------------------------------ scale_image

def test_scale_one_returns_input_unchanged():
    img = np.random.randint(0, 255, (80, 120, 3), dtype=np.uint8)
    view, sx, sy = scale_image(img, 1.0)
    assert view is img
    assert (sx, sy) == (1.0, 1.0)


def test_zoom_in_keeps_output_size_and_magnifies():
    img = np.zeros((100, 200, 3), np.uint8)
    img[40:60, 80:120] = 255                      # centre blob
    view, sx, sy = scale_image(img, 2.0)
    assert view.shape == img.shape
    # a view pixel maps back to original / 2
    assert sx == pytest.approx(0.5)
    assert sy == pytest.approx(0.5)
    # blob should now be twice as wide
    cols = np.where(view.any(axis=(0, 2)))[0]
    assert cols.max() - cols.min() == pytest.approx(80, abs=4)


def test_zoom_out_pads_and_shrinks_mapping():
    img = np.full((100, 200, 3), 255, np.uint8)
    view, sx, sy = scale_image(img, 0.5)
    assert view.shape[0] == 200                    # 2x taller
    assert view.shape[1] == 400                    # 2x wider
    assert sx == pytest.approx(0.5)
    black_rows = np.where(~view.any(axis=(1, 2)))[0]
    assert len(black_rows) == 100                  # 50 top + 50 bottom


def test_zoom_in_reflects_only_centre():
    img = np.zeros((100, 100, 3), np.uint8)
    img[:, 0:10] = 255                            # left edge marker
    view, _, _ = scale_image(img, 2.0)
    assert not view[:, 0:10].any()                 # left edge cropped away


# ------------------------------------------------- map_box_through_scale

def test_box_mapping_inverts_zoom_in():
    # a box around the centre blob, in the zoomed view
    box = (70.0, 30.0, 130.0, 70.0)
    out = map_box_through_scale(box, 0.5, 0.5, (100, 200, 3))
    assert out[0] == pytest.approx(35.0)
    assert out[1] == pytest.approx(15.0)
    assert out[2] == pytest.approx(65.0)
    assert out[3] == pytest.approx(35.0)


def test_box_mapping_inverts_zoom_out():
    box = (100.0, 50.0, 200.0, 100.0)
    out = map_box_through_scale(box, 0.5, 0.5, (200, 400, 3))
    assert out == pytest.approx((50.0, 25.0, 100.0, 50.0))


def test_box_mapping_resorts_inverted_corners():
    out = map_box_through_scale((130.0, 70.0, 70.0, 30.0), 0.5, 0.5,
                                (100, 200, 3))
    assert out[0] < out[2] and out[1] < out[3]


def test_box_mapping_clips_to_frame():
    out = map_box_through_scale((-50.0, -50.0, 500.0, 500.0), 1.0, 1.0,
                                (100, 200, 3))
    assert out[0] == 0.0 and out[1] == 0.0
    assert out[2] == 200.0 and out[3] == 100.0


def test_area_scales_with_zoom_squared():
    """Round-trip: a box measured in the view must map to the right area."""
    view, sx, sy = scale_image(np.zeros((400, 400, 3), np.uint8), 2.0)
    view_box = (100.0, 100.0, 200.0, 200.0)        # 100x100 in view
    out = map_box_through_scale(view_box, sx, sy, (400, 400, 3))
    area = (out[2] - out[0]) * (out[3] - out[1])
    assert area == pytest.approx(100 * 100 * 0.25, rel=1e-3)


# ------------------------------------------------------------- Detection

def test_detection_carries_scale_tag():
    d = Detection('Cuvette', 0.9, (1, 2, 3, 4), rotation=90, scale=1.7)
    assert d.scale == 1.7
    assert 'scale=1.7' in repr(d)
    assert 'rot=90' in repr(d)


def test_detection_defaults_are_identity():
    d = Detection('Cuvette', 0.9, (1, 2, 3, 4))
    assert d.rotation == 0
    assert d.scale == 1.0
    assert repr(d) == "Detection(Cuvette, 0.900, (1, 2, 3, 4))"


def test_detection_equality_ignores_view_tags():
    a = Detection('Cuvette', 0.9, (1, 2, 3, 4), rotation=90, scale=1.7)
    b = Detection('Cuvette', 0.9, (1, 2, 3, 4))
    assert a == b


# ---------------------------------------------------------------- scales

def test_default_scales_include_identity():
    assert 1.0 in SCALES


def test_default_scales_are_increasing_and_cover_closeups():
    assert list(SCALES) == sorted(SCALES)
    assert max(SCALES) >= 2.0, 'must be able to rescue a close-up shot'


def test_default_scales_include_zoom_out_for_distant_shots():
    assert min(SCALES) < 1.0, 'must handle the cuvette appearing smaller'
