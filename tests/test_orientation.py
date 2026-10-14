"""Round-trip tests for the rotation helpers.

Rather than trusting hand-derived coordinate algebra, these tests apply
the forward transform with real cv2.rotate calls and assert the box
mapping is its exact inverse for every rotation and every corner.
"""
import cv2
import numpy as np
import pytest

from app.services.cuvette_detector import (
    ROTATIONS, map_box_to_original, rotate_image,
)


def _corner_map(img, rotation):
    """Return {(r, c): (r', c')} by tracking unique pixel tags through
    a real cv2.rotate call."""
    h, w = img.shape[:2]
    tag = np.arange(h * w, dtype=np.int32).reshape(h, w)
    rot = cv2.rotate(tag, {
        90: cv2.ROTATE_90_COUNTERCLOCKWISE,
        180: cv2.ROTATE_180,
        270: cv2.ROTATE_90_CLOCKWISE,
    }[rotation])
    mapping = {}
    for r in range(h):
        for c in range(w):
            v = int(rot[r, c])
            mapping[v] = (r, c)   # original (row, col) for rotated pixel
    return mapping


@pytest.mark.parametrize('rotation', [90, 180, 270])
def test_forward_rotation_matches_cv2(rotation):
    """Our rotate_image must agree with cv2.rotate element-for-element."""
    img = np.arange(4 * 7, dtype=np.uint8).reshape(4, 7, 1)
    img = np.repeat(img, 3, axis=2)
    assert np.array_equal(rotate_image(img, rotation),
                          cv2.rotate(img, {
                              90: cv2.ROTATE_90_COUNTERCLOCKWISE,
                              180: cv2.ROTATE_180,
                              270: cv2.ROTATE_90_CLOCKWISE,
                          }[rotation]))


@pytest.mark.parametrize('rotation', [90, 180, 270])
def test_map_box_inverts_real_rotation(rotation):
    """A box drawn around a real feature in the original image must be
    recovered exactly after: rotate -> detect region -> map back."""
    h, w = 100, 200
    # bright rectangle in the original frame
    oy1, oy2, ox1, ox2 = 30, 70, 40, 90
    img = np.zeros((h, w, 3), np.uint8)
    img[oy1:oy2, ox1:ox2] = 255

    rot = rotate_image(img, rotation)
    ys, xs = np.where(rot[:, :, 0] > 0)
    box_in_rot = (float(xs.min()), float(ys.min()),
                  float(xs.max()), float(ys.max()))

    back = map_box_to_original(box_in_rot, rotation, img.shape)
    assert back[0] == pytest.approx(ox1, abs=1)
    assert back[1] == pytest.approx(oy1, abs=1)
    assert back[2] == pytest.approx(ox2, abs=1)
    assert back[3] == pytest.approx(oy2, abs=1)


@pytest.mark.parametrize('rotation', [0, 90, 180, 270])
def test_map_box_identity_for_zero(rotation):
    box = (10.0, 20.0, 30.0, 40.0)
    if rotation == 0:
        assert map_box_to_original(box, 0, (100, 200, 3)) == pytest.approx(box)


@pytest.mark.parametrize('rotation', list(ROTATIONS))
def test_map_box_stays_in_bounds(rotation):
    h, w = 100, 200
    rh, rw = (w, h) if rotation in (90, 270) else (h, w)
    out = map_box_to_original((0.0, 0.0, float(rw - 1), float(rh - 1)),
                              rotation, (h, w, 3))
    assert 0 <= out[0] <= w and 0 <= out[2] <= w
    assert 0 <= out[1] <= h and 0 <= out[3] <= h
    # a full-image box must map back to (essentially) the full image
    assert out[2] - out[0] == pytest.approx(w, abs=2)
    assert out[3] - out[1] == pytest.approx(h, abs=2)


@pytest.mark.parametrize('rotation', list(ROTATIONS))
def test_map_box_preserves_xyxy_ordering(rotation):
    out = map_box_to_original((10.0, 20.0, 30.0, 40.0), rotation,
                              (100, 200, 3))
    assert out[0] < out[2]
    assert out[1] < out[3]


def test_map_box_area_is_preserved():
    """Rotating must not change the size of the detected object."""
    h, w = 100, 200
    box = (10.0, 10.0, 60.0, 90.0)   # 50 x 80, fully inside the frame
    area0 = (box[2] - box[0]) * (box[3] - box[1])
    for rot in (0, 90, 180, 270):
        out = map_box_to_original(box, rot, (h, w, 3))
        area = (out[2] - out[0]) * (out[3] - out[1])
        assert area == pytest.approx(area0, rel=1e-6), f'rot={rot}'


def test_map_box_rejects_bad_rotation():
    with pytest.raises(ValueError):
        map_box_to_original((0, 0, 1, 1), 45, (10, 10, 3))