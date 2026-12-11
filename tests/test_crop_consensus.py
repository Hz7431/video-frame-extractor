"""Consensus crop geometry: one stable box per task."""
import os

import cv2
import numpy as np
import pytest

from app.config import Settings
from app.services.cuvette_detector import Detection
from app.services.video_processor import _CropStage, _box_iou


class _WobblyDetector:
    """Boxes the same cuvette with a wandering top edge.

    Mirrors the real failure: the width is stable but some frames only box the
    liquid, so every crop would come out with a different height.
    """

    def __init__(self):
        self.calls = 0

    def detect(self, bgr, rotations=None, scales=None, conf_thres=None,
               iou_thres=None):
        self.calls += 1
        tall = self.calls % 2 == 1
        y1 = 40 if tall else 300
        det = Detection('item', 0.9, (100, y1, 180, 400))
        det.rotation = 0
        det.scale = 1.0
        return [det]


class _Processor:
    def __init__(self, tmp_path):
        self.registry = None
        self._dir = str(tmp_path)
        self.written = []

    def _detector_for(self, model_id):
        return _WobblyDetector()

    def _read_jpeg(self, path):
        with open(path, 'rb') as f:
            return cv2.imdecode(np.frombuffer(f.read(), np.uint8),
                                cv2.IMREAD_COLOR)

    def _write_jpeg(self, path, bgr, quality=95):
        self.written.append((os.path.basename(path), bgr.shape[:2]))
        return bool(cv2.imwrite(path, bgr, [cv2.IMWRITE_JPEG_QUALITY, quality]))


def _stage(tmp_path, consensus=True):
    s = Settings()
    s.crop_consensus = consensus
    s.crop_consensus_iou = 0.35
    s.crop_consensus_snap_iou = 0.15
    s.crop_consensus_samples = 5
    return _CropStage(_Processor(tmp_path), 'task', str(tmp_path),
                      {'classes': ['item'], 'mode': 'single', 'rotate': 'auto'},
                      8, _NullTM(), s)


class _NullTM:
    def update_progress(self, *a, **k):
        pass


def _frame():
    img = np.full((480, 320, 3), 20, np.uint8)
    img[40:400, 100:180] = 200
    return img


def test_box_iou_basics():
    assert _box_iou((0, 0, 10, 10), (0, 0, 10, 10)) == pytest.approx(1.0)
    assert _box_iou((0, 0, 10, 10), (20, 20, 30, 30)) == 0.0
    assert 0 < _box_iou((0, 0, 10, 10), (5, 0, 15, 10)) < 1


def test_consensus_makes_every_crop_the_same_geometry(tmp_path):
    stage = _stage(tmp_path)
    for i in range(8):
        stage.process_frame(_frame(), 'f%03d.jpg' % i, i)
    stage.flush()
    heights = {shape[0] for _, shape in stage.p.written}
    assert len(heights) == 1, stage.p.written
    assert stage.consensus_used['item'] == 8
    assert stage.consensus['item'][1] == 40        # union keeps the tall box
    # no extra inference: one detect call per frame
    assert stage.detector.calls == 8


def test_consensus_disabled_keeps_per_frame_boxes(tmp_path):
    stage = _stage(tmp_path, consensus=False)
    for i in range(8):
        stage.process_frame(_frame(), 'f%03d.jpg' % i, i)
    stage.flush()
    heights = {shape[0] for _, shape in stage.p.written}
    assert len(heights) == 2          # tall and short boxes alternate
    assert stage.consensus == {}


def test_consensus_needs_three_agreeing_frames(tmp_path):
    stage = _stage(tmp_path)
    for i in range(2):                # fewer frames than the burn-in
        stage.process_frame(_frame(), 'f%03d.jpg' % i, i)
    stage.flush()
    assert stage.consensus == {}      # not enough evidence -> per-frame boxes


def test_metadata_reports_the_consensus(tmp_path):
    stage = _stage(tmp_path)
    for i in range(6):
        stage.process_frame(_frame(), 'f%03d.jpg' % i, i)
    stage.flush()
    meta, result, files, annotated = stage.finish('task', [])
    assert meta['consensus'] is True
    assert meta['consensus_boxes']['item'] == [100, 40, 180, 400]
    assert meta['consensus_frames'] == 6
    assert result['consensus'] is True
    assert len(files) == 6


def test_unrelated_box_is_not_forced_onto_the_consensus(tmp_path):
    """A box that does not overlap the consensus keeps its own geometry."""
    stage = _stage(tmp_path)
    for i in range(5):
        stage.process_frame(_frame(), 'f%03d.jpg' % i, i)
    stage.flush()
    assert stage.consensus['item'] == (100.0, 40.0, 180.0, 400.0)

    class _FarDetector(_WobblyDetector):
        def detect(self, bgr, rotations=None, scales=None, conf_thres=None,
                   iou_thres=None):
            det = Detection('item', 0.9, (240, 20, 300, 120))
            det.rotation = 0
            det.scale = 1.0
            return [det]

    stage.detector = _FarDetector()
    before = len(stage.p.written)
    stage.process_frame(_frame(), 'far.jpg', 99)
    name, shape = stage.p.written[before]
    assert name == 'far.jpg'
    assert shape == (100, 60)        # its own box, not the consensus
