"""Integration tests: crop_cuvette upload option through the whole pipeline.

Uses a fake detector (fixed box / no detections) so the tests do not
depend on model availability; the real model's numerics are covered by
tests/test_cuvette_detector.py and the ultralytics cross-validation.
"""
import io
import json
import os
import time
import zipfile

import cv2
import numpy as np
import pytest

from conftest import make_video
from app.services.cuvette_detector import Detection

BOX = (40, 60, 160, 280)


class FakeDetector:
    def __init__(self, box=BOX):
        self.box = box
        self.view_calls = []

    def detect(self, bgr, rotations=None, scales=None,
               conf_thres=None, iou_thres=None):
        self.view_calls.append((rotations, scales, conf_thres))
        if self.box is None:
            return []
        return [Detection('item', 0.93, self.box)]


def _upload(client, video_path, n=5, crop='true', crop_class=None):
    data = {
        'video': (io.BytesIO(open(video_path, 'rb').read()),
                  os.path.basename(video_path)),
        'frame_count': str(n),
        'smart_selection': 'true',
        'crop_cuvette': crop,
    }
    if crop_class:
        data['crop_class'] = crop_class
    return client.post('/api/upload', data=data,
                       content_type='multipart/form-data')


def _run_to_completion(app, tid):
    ext = app.extensions['frame_extractor']
    ext.processor.wait_task(tid, 90)
    return ext.task_manager.get_task(tid)


def test_crop_creates_cropped_files_and_zip_entries(
        tmp_path, settings, app, monkeypatch):
    ext = app.extensions['frame_extractor']
    monkeypatch.setattr(ext.processor, '_detector_for',
                        lambda *a, **k: FakeDetector(BOX))
    video = make_video(str(tmp_path / 'seg.mp4'))
    resp = _upload(app.test_client(), video, n=5)
    assert resp.status_code == 202, resp.get_json()
    task = _run_to_completion(app, resp.get_json()['task_id'])
    assert task['status'] == 'completed', task.get('error')

    result = task['result']
    n_frames = result['frames']['count']
    assert n_frames >= 3
    assert result['crops']['count'] == n_frames
    assert result['crops']['files'] == result['frames']['files']

    # cropped files on disk, same name under crops/
    crop_dir = os.path.join(settings.frame_folder, task['task_id'], 'crops')
    for name in result['crops']['files'][:2]:
        assert os.path.isfile(os.path.join(crop_dir, name))

    # ZIP contains crops/ entries + metadata crop section
    archive = os.path.join(settings.archive_folder,
                           result['archive']['filename'])
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
        meta = json.loads(zf.read('metadata.json'))
    for name in result['crops']['files']:
        assert f'crops/{name}' in names
    assert meta['crop']['enabled'] is True
    assert meta['crop']['class'] == 'item'
    assert meta['crop']['crop_files'] == result['crops']['files']
    assert meta['crop']['missed_source_frames'] == []

    # the crop actually cropped: smaller image than the source frame
    frame0 = result['frames']['files'][0]
    import cv2
    with open(os.path.join(settings.frame_folder, task['task_id'],
                           frame0), 'rb') as f:
        orig = cv2.imdecode(np.frombuffer(f.read(), np.uint8), cv2.IMREAD_COLOR)
    with open(os.path.join(crop_dir, frame0), 'rb') as f:
        crop = cv2.imdecode(np.frombuffer(f.read(), np.uint8), cv2.IMREAD_COLOR)
    assert 0 < crop.shape[0] < orig.shape[0]
    assert 0 < crop.shape[1] < orig.shape[1]


def test_crop_second_class_selected(tmp_path, settings, app, monkeypatch):
    class ThingOnly:
        def detect(self, bgr, rotations=None, scales=None,
                   conf_thres=None, iou_thres=None):
            return [Detection('thing', 0.9, (30, 30, 260, 420))]

    ext = app.extensions['frame_extractor']
    # Expose a second class on the builtin record for this test so the
    # pipeline accepts a non-default class selection.
    ext.registry.get_default()['class_names'] = ['item', 'thing']
    monkeypatch.setattr(ext.processor, '_detector_for',
                        lambda *a, **k: ThingOnly())
    video = make_video(str(tmp_path / 'seg2.mp4'))
    resp = _upload(app.test_client(), video, n=3, crop_class='thing')
    assert resp.status_code == 202
    task = _run_to_completion(app, resp.get_json()['task_id'])
    assert task['status'] == 'completed', task.get('error')
    assert task['result']['crops']['count'] == task['result']['frames']['count']
    archive = os.path.join(settings.archive_folder,
                           task['result']['archive']['filename'])
    with zipfile.ZipFile(archive) as zf:
        meta = json.loads(zf.read('metadata.json'))
    assert meta['crop']['class'] == 'thing'


def test_crop_miss_keeps_originals_and_warns(
        tmp_path, settings, app, monkeypatch):
    ext = app.extensions['frame_extractor']
    monkeypatch.setattr(ext.processor, '_detector_for',
                        lambda *a, **k: FakeDetector(None))
    video = make_video(str(tmp_path / 'seg3.mp4'))
    resp = _upload(app.test_client(), video, n=4)
    assert resp.status_code == 202
    task = _run_to_completion(app, resp.get_json()['task_id'])
    assert task['status'] == 'completed', task.get('error')
    result = task['result']
    assert result['crops']['count'] == 0
    assert result['frames']['count'] == 4          # originals intact
    assert any('未检出' in w for w in result['warnings'])
    archive = os.path.join(settings.archive_folder, result['archive']['filename'])
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
    assert not any(n.startswith('crops/') for n in names)


def test_crop_disabled_by_default(tmp_path, settings, app):
    video = make_video(str(tmp_path / 'seg4.mp4'))
    resp = _upload(app.test_client(), video, n=3, crop='false')
    assert resp.status_code == 202
    task = _run_to_completion(app, resp.get_json()['task_id'])
    assert task['status'] == 'completed', task.get('error')
    assert 'crops' not in task['result'] or \
        task['result']['crops']['count'] == 0


def test_crop_defaults_to_single_view_per_frame(
        tmp_path, settings, app, monkeypatch):
    """Without the enhance flag the crop stage runs exactly ONE identity view
    per frame (regression guard: it previously paid the full 4-rotation x
    5-scale TTA -- about 20x the inference cost -- on every frame).

    The content-orientation probe may add one 3-view call on the first frame
    when a video has no rotation tag; that is a single call per task, not per
    frame, so it is filtered out here.
    """
    ext = app.extensions['frame_extractor']
    fake = FakeDetector(BOX)
    monkeypatch.setattr(ext.processor, '_detector_for', lambda *a, **k: fake)
    video = make_video(str(tmp_path / 'seg_singleview.mp4'))
    resp = _upload(app.test_client(), video, n=4)
    assert resp.status_code == 202, resp.get_json()
    task = _run_to_completion(app, resp.get_json()['task_id'])
    assert task['status'] == 'completed', task.get('error')
    n = task['result']['frames']['count']
    identity = [c for c in fake.view_calls
                if c[0] == (0,) and c[1] == (1.0,)]
    assert len(identity) == n
    assert len(fake.view_calls) - len(identity) <= 1
    archive = os.path.join(settings.archive_folder,
                           task['result']['archive']['filename'])
    with zipfile.ZipFile(archive) as zf:
        meta = json.loads(zf.read('metadata.json'))
    assert meta['crop']['enhanced'] is False


class MultiFakeDetector:
    """Two objects of the same class per frame -> multi-target crop."""

    def detect(self, bgr, rotations=None, scales=None,
               conf_thres=None, iou_thres=None):
        return [Detection('item', 0.9, (30, 30, 150, 240)),
                Detection('item', 0.8, (200, 40, 320, 230)),
                Detection('thing', 0.7, (60, 60, 120, 180))]


def test_crop_multi_class_writes_class_subfolders(
        tmp_path, settings, app, monkeypatch):
    """Non-legacy mode (multi / several classes) must write crops under
    per-class subfolders -- regression: parent dirs were never created."""
    ext = app.extensions['frame_extractor']
    ext.registry.get_default()['class_names'] = ['item', 'thing']
    monkeypatch.setattr(ext.processor, '_detector_for',
                        lambda *a, **k: MultiFakeDetector())
    video = make_video(str(tmp_path / 'seg_multi.mp4'))
    resp = app.test_client().post('/api/upload', data={
        'video': (io.BytesIO(open(video, 'rb').read()),
                  os.path.basename(video)),
        'frame_count': '3',
        'smart_selection': 'false',
        'crop_cuvette': 'true',
        'crop_classes': 'item,thing',
        'crop_mode': 'multi',
        'crop_margin': '0.0',
        'crop_conf': '0.35',
        'annotate': 'false',
    }, content_type='multipart/form-data')
    assert resp.status_code == 202, resp.get_json()
    task = _run_to_completion(app, resp.get_json()['task_id'])
    assert task['status'] == 'completed', task.get('error')

    result = task['result']
    crops = result['crops']
    assert crops['count'] == 3 * 3               # 3 frames x 3 boxes
    assert all(a.startswith(('item/', 'thing/'))
               for a in crops['files']), crops['files']
    assert set(crops['classes']) == {'item', 'thing'}
    # every arc exists on disk (dirs must have been created)
    crop_dir = os.path.join(settings.frame_folder, task['task_id'], 'crops')
    for arc in crops['files']:
        assert os.path.isfile(os.path.join(crop_dir, *arc.split('/')))
    assert crops['stats']['per_class']['item']['count'] == 6
    assert crops['stats']['per_class']['thing']['count'] == 3


def test_invalid_crop_class_rejected_400(tmp_path, settings, app):
    video = make_video(str(tmp_path / 'seg5.mp4'))
    resp = _upload(app.test_client(), video, n=3, crop_class='itemXX')
    assert resp.status_code == 400
    assert 'itemXX' in resp.get_json()['error']


def test_crop_without_model_fails_fast_at_upload(
        tmp_path, settings, app, monkeypatch):
    monkeypatch.setattr(settings, 'cuvette_model_path',
                        str(tmp_path / 'missing.onnx'))
    video = make_video(str(tmp_path / 'seg6.mp4'))
    resp = _upload(app.test_client(), video, n=3)
    assert resp.status_code == 400
    assert '模型' in resp.get_json()['error']


class RotatedFakeDetector:
    """Mimics the real detector: the cuvette is only visible in a rotated
    view, and the returned box is already mapped back to original pixels.
    Asserts the pipeline crops the ORIGINAL image, not a rotated one."""

    def __init__(self, box):
        self.box = box
        self.calls = []

    def detect(self, bgr, rotations=None, scales=None,
               conf_thres=None, iou_thres=None):
        self.calls.append(bgr.shape)
        return [Detection('item', 0.87, self.box, rotation=90)]


def test_crop_uses_original_orientation_after_rotation(
        tmp_path, settings, app, monkeypatch):
    """A box found via rotation must still be applied to the original frame,
    so the crop keeps the user's original framing."""
    ext = app.extensions['frame_extractor']
    ext = app.extensions['frame_extractor']
    video = make_video(str(tmp_path / 'seg_rot.mp4'))
    # landscape-ish box on a 640x360-ish frame: wide and short
    box = (120, 90, 320, 250)
    fake = RotatedFakeDetector(box)
    monkeypatch.setattr(ext.processor, '_detector_for', lambda *a, **k: fake)

    resp = _upload(app.test_client(), video, n=4)
    assert resp.status_code == 202
    task = _run_to_completion(app, resp.get_json()['task_id'])
    assert task['status'] == 'completed', task.get('error')

    crops = task['result']['crops']
    assert crops['count'] > 0, 'expected crops from rotated detection'

    frames_dir = os.path.join(settings.frame_folder, task['task_id'])
    crop_dir = os.path.join(frames_dir, 'crops')
    names = os.listdir(crop_dir)
    assert names
    # crop aspect must follow the box on the ORIGINAL frame (wide-ish),
    # i.e. width > height -> proves we did not crop the rotated view.
    img = cv2.imdecode(np.frombuffer(
        open(os.path.join(crop_dir, names[0]), 'rb').read(), np.uint8),
        cv2.IMREAD_COLOR)
