"""Panel rescue for the gradient figure: stored crop first, tallest box second.

Both rules were chosen from measurements on the user's real 11-video batch
(``bmxekibbjtrkrhffyvf``), where tasks extracted before the consensus box went
live contain a mix of full-cuvette crops (~215x760) and liquid-only crops
(~215x440).
"""
import os
import types

import cv2
import numpy as np
import pytest
from PIL import Image

from app.services import batch_gradient as bg
from app.services.cuvette_detector import Detection


def _settings(tmp_path):
    return types.SimpleNamespace(frame_folder=str(tmp_path))


@pytest.fixture(autouse=True)
def _clear_caches():
    """The module caches are keyed per data folder, but tests share ids."""
    bg._BEST_CROP_CACHE.clear()
    bg._FULL_BOX_CACHE.clear()
    bg._BODY_CAND_CACHE.clear()
    yield
    bg._BEST_CROP_CACHE.clear()
    bg._FULL_BOX_CACHE.clear()
    bg._BODY_CAND_CACHE.clear()


def _write(path, size, colour=(30, 30, 30)):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.new('RGB', size, colour).save(path)
    return path


def _task(tmp_path, task_id='t1', crops=(), frames=()):
    return {
        'task_id': task_id,
        'result': {
            'crops': {'files': list(crops)},
            'frames': {'files': list(frames)},
        },
    }


class _WobblyDetector:
    """Alternate full-cuvette and liquid-only boxes, as the real model does."""

    def __init__(self, tall=(100, 40, 180, 760), short=(100, 380, 180, 760)):
        self.tall, self.short = tall, short
        self.calls = 0

    def detect(self, bgr, rotations=None, scales=None, conf_thres=None,
               iou_thres=None):
        self.calls += 1
        box = self.tall if self.calls % 2 == 1 else self.short
        det = Detection('item', 0.9, box)
        det.rotation = 0
        det.scale = 1.0
        return [det]


# --------------------------------------------------------------------------
# best_stored_crop
# --------------------------------------------------------------------------

def test_best_stored_crop_picks_the_matching_geometry(tmp_path):
    """The liquid-only crop must lose to the full-cuvette one."""
    settings = _settings(tmp_path)
    names = ['a.jpg', 'b.jpg', 'c.jpg']
    _write(bg.crop_path(settings, 't1', 'a.jpg'), (215, 440))   # liquid only
    _write(bg.crop_path(settings, 't1', 'b.jpg'), (215, 760))   # full cuvette
    _write(bg.crop_path(settings, 't1', 'c.jpg'), (215, 430))
    task = _task(tmp_path, crops=names)

    rep = bg.best_stored_crop(task, settings, reference_aspect=0.28)
    assert rep is not None
    assert rep['name'] == 'b.jpg'
    assert rep['kind'] == 'crop'
    assert rep['aspect'] == pytest.approx(215 / 760, abs=0.01)


def test_best_stored_crop_returns_none_when_nothing_matches(tmp_path):
    """Every crop is liquid-only -> the caller must fall back to re-detect."""
    settings = _settings(tmp_path)
    for name in ('a.jpg', 'b.jpg', 'c.jpg'):
        _write(bg.crop_path(settings, 't1', name), (215, 440))
    task = _task(tmp_path, crops=['a.jpg', 'b.jpg', 'c.jpg'])

    assert bg.best_stored_crop(task, settings, reference_aspect=0.28) is None


def test_best_stored_crop_prefers_the_wanted_index_on_ties(tmp_path):
    settings = _settings(tmp_path)
    for name in ('a.jpg', 'b.jpg', 'c.jpg'):
        _write(bg.crop_path(settings, 't1', name), (215, 760))
    task = _task(tmp_path, crops=['a.jpg', 'b.jpg', 'c.jpg'])

    rep = bg.best_stored_crop(task, settings, reference_aspect=0.28,
                              pick='middle')
    assert rep['name'] == 'b.jpg'            # middle of three


def test_best_stored_crop_is_cached(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    _write(bg.crop_path(settings, 't1', 'a.jpg'), (215, 760))
    task = _task(tmp_path, crops=['a.jpg'])
    bg._BEST_CROP_CACHE.clear()

    calls = []
    real = bg._image_size
    monkeypatch.setattr(bg, '_image_size',
                        lambda p: (calls.append(p), real(p))[1])
    bg.best_stored_crop(task, settings, reference_aspect=0.28)
    bg.best_stored_crop(task, settings, reference_aspect=0.28)
    assert len(calls) == 1                    # second call served from cache


def test_best_stored_crop_ignores_missing_files(tmp_path):
    settings = _settings(tmp_path)
    _write(bg.crop_path(settings, 't1', 'b.jpg'), (215, 760))
    task = _task(tmp_path, crops=['gone.jpg', 'b.jpg'])

    rep = bg.best_stored_crop(task, settings, reference_aspect=0.28)
    assert rep['name'] == 'b.jpg'


# --------------------------------------------------------------------------
# full_cuvette_box -- tallest box wins
# --------------------------------------------------------------------------

def test_full_cuvette_box_takes_the_tallest_box(tmp_path):
    settings = _settings(tmp_path)
    frames = ['f%d.jpg' % i for i in range(6)]
    for name in frames:
        _write(bg.frame_path(settings, 't1', name), (400, 900))
    task = _task(tmp_path, frames=frames)
    bg._FULL_BOX_CACHE.clear()

    det = _WobblyDetector()
    found = bg.full_cuvette_box(task, settings, det, conf=0.3, iou=0.45,
                                samples=6)
    assert found is not None
    name, box = found
    assert box == (100.0, 40.0, 180.0, 760.0)      # the tall box, not the short
    assert name in frames


def test_full_cuvette_box_samples_every_frame_when_few(tmp_path):
    settings = _settings(tmp_path)
    frames = ['f0.jpg', 'f1.jpg']
    for name in frames:
        _write(bg.frame_path(settings, 't1', name), (400, 900))
    task = _task(tmp_path, frames=frames)
    bg._FULL_BOX_CACHE.clear()

    det = _WobblyDetector()
    bg.full_cuvette_box(task, settings, det, conf=0.3, iou=0.45, samples=9)
    assert det.calls == 2


def test_full_cuvette_box_survives_a_broken_detector(tmp_path):
    settings = _settings(tmp_path)
    frames = ['f0.jpg', 'f1.jpg', 'f2.jpg']
    for name in frames:
        _write(bg.frame_path(settings, 't1', name), (400, 900))
    task = _task(tmp_path, frames=frames)
    bg._FULL_BOX_CACHE.clear()

    class _Boom:
        def detect(self, *a, **k):
            raise RuntimeError('no model')

    assert bg.full_cuvette_box(task, settings, _Boom(), conf=0.3,
                               iou=0.45) is None


def test_full_cuvette_box_without_frames_is_none(tmp_path):
    settings = _settings(tmp_path)
    task = _task(tmp_path)
    assert bg.full_cuvette_box(task, settings, _WobblyDetector(), conf=0.3,
                               iou=0.45) is None


# --------------------------------------------------------------------------
# CJK paths -- cv2.imread cannot open them
# --------------------------------------------------------------------------

def test_read_bgr_handles_a_chinese_path(tmp_path):
    """The project lives under G:\\训练数据, so imread alone returns None."""
    folder = tmp_path / '训练数据'
    folder.mkdir()
    path = folder / '比色皿.jpg'
    Image.new('RGB', (40, 60), (10, 20, 30)).save(path)

    img = bg._read_bgr(str(path))
    assert img is not None
    assert img.shape[:2] == (60, 40)


def test_read_bgr_missing_file_is_none(tmp_path):
    assert bg._read_bgr(str(tmp_path / 'nope.jpg')) is None


def test_detect_and_crop_full_writes_an_upright_crop(tmp_path):
    settings = _settings(tmp_path)
    frames = ['f%d.jpg' % i for i in range(4)]
    for name in frames:
        _write(bg.frame_path(settings, 't1', name), (400, 900), (20, 60, 200))
    task = _task(tmp_path, frames=frames)
    bg._FULL_BOX_CACHE.clear()

    rep = bg.detect_and_crop_full(task, settings, _WobblyDetector(), conf=0.3,
                                  iou=0.45, workdir=str(tmp_path / 'out'))
    assert rep is not None
    assert rep['full'] is True
    assert os.path.isfile(rep['path'])
    with Image.open(rep['path']) as im:
        assert im.height > im.width          # upright cuvette
