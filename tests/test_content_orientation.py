"""Content-level orientation fallback (videos with no rotation tag)."""
import numpy as np
import cv2

from app.services.cuvette_detector import Detection
from app.services.orientation import bright_region_aspect, content_rotation


def _frame(w=320, h=240, box=None, bright=None):
    """Dark frame with an optional bright rectangle (the cuvette/solution)."""
    img = np.full((h, w, 3), 12, np.uint8)
    if bright is not None:
        x1, y1, x2, y2 = bright
        img[y1:y2, x1:x2] = 210
    return img


def _upright_cuvette():
    """Tall bright column: an upright cuvette (aspect well below 1)."""
    return _frame(bright=(140, 20, 180, 220))


def _sideways_cuvette(solution='left'):
    """Wide bright band: a cuvette lying down, solution on one side."""
    if solution == 'left':
        return _frame(bright=(20, 100, 120, 140))
    return _frame(bright=(200, 100, 300, 140))


def test_bright_region_aspect_separates_upright_from_sideways():
    assert bright_region_aspect(_upright_cuvette()) < 1.0
    assert bright_region_aspect(_sideways_cuvette()) > 1.3


def test_bright_region_aspect_handles_empty_frames():
    assert bright_region_aspect(None) == 0.0
    assert bright_region_aspect(np.zeros((0, 0, 3), np.uint8)) == 0.0
    assert bright_region_aspect(np.zeros((40, 40, 3), np.uint8)) == 0.0


class _FakeDetector:
    """Returns a fixed box per requested rotation."""

    def __init__(self, by_rotation):
        self.by_rotation = by_rotation
        self.calls = []

    def detect(self, bgr, rotations=None, scales=None, conf_thres=None,
               iou_thres=None):
        self.calls.append((tuple(rotations or ()), tuple(scales or ())))
        out = []
        for rot in (rotations or (0,)):
            box = self.by_rotation.get(rot)
            if box is None:
                continue
            det = Detection('item', 0.9, box)
            det.rotation = rot
            out.append(det)
        return out


def test_upright_content_is_left_alone():
    det = _FakeDetector({0: (100, 20, 180, 220)})       # portrait box
    rot, reason = content_rotation(_upright_cuvette(), det)
    assert rot == 0 and reason == ''


def test_sideways_content_is_uprighted_by_the_solution_side():
    # Detector sees a landscape box in the as-shot view -> pick the angle
    # that puts the bright solution at the bottom.
    det = _FakeDetector({0: (20, 100, 300, 140)})
    left_rot, left_reason = content_rotation(_sideways_cuvette('left'), det)
    right_rot, right_reason = content_rotation(_sideways_cuvette('right'), det)
    assert left_rot == 270 and right_rot == 90
    assert left_rot != right_rot
    assert '自动扶正' in left_reason and '自动扶正' in right_reason


def test_rotation_only_view_wins_when_identity_finds_nothing():
    det = _FakeDetector({270: (20, 100, 300, 140)})
    rot, reason = content_rotation(_sideways_cuvette('left'), det)
    assert rot == 270
    assert '270' in reason


def test_detector_failure_never_breaks_a_task():
    class _Boom:
        def detect(self, *a, **k):
            raise RuntimeError('no model')

    assert content_rotation(_sideways_cuvette(), _Boom()) == (0, '')
    assert content_rotation(None, _Boom()) == (0, '')
    assert content_rotation(_sideways_cuvette(), None) == (0, '')


def test_probe_uses_one_multi_view_call():
    det = _FakeDetector({0: (100, 20, 180, 220)})
    content_rotation(_upright_cuvette(), det)
    assert len(det.calls) == 1
    assert det.calls[0] == ((0, 90, 270), (1.0,))


def test_uprighted_frame_becomes_portrait():
    """The rotation the probe returns must actually turn the frame upright."""
    frame = _sideways_cuvette('left')
    det = _FakeDetector({0: (20, 100, 300, 140)})
    rot, _ = content_rotation(frame, det)
    out = cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE) if rot == 270 \
        else cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
    assert out.shape[0] > out.shape[1]
    # solution must end up in the lower half
    gray = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)
    ys = np.nonzero(gray.max(axis=1) > 100)[0]
    assert ys.mean() > out.shape[0] / 2
