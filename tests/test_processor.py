import os
import re
import json
import time
import zipfile

import cv2
import numpy as np

from conftest import make_video
from app.services.task_manager import TaskManager, TaskStatus
from app.services.video_processor import VideoProcessor
from app.utils.validation import validate_task_id


def test_write_jpeg_unicode_path(tmp_path):
    """cv2.imwrite fails on non-ASCII (e.g. CJK) paths on Windows."""
    d = tmp_path / '中文目录'
    d.mkdir()
    img = np.full((20, 30, 3), 120, np.uint8)
    p = str(d / 'frame_0001.jpg')
    assert VideoProcessor._write_jpeg(p, img, 90)
    assert os.path.getsize(p) > 0
    back = VideoProcessor._read_jpeg(p)
    assert back is not None and back.shape[0] == 20


def start_task(settings, video_path, n=10, smart=True):
    tm = TaskManager(settings)
    vp = VideoProcessor(settings, tm)
    tid = tm.create_task('实验视频.mp4', n)
    upload_dir = os.path.join(settings.upload_folder, tid)
    os.makedirs(upload_dir, exist_ok=True)
    upload_path = os.path.join(upload_dir, 'source.mp4')
    import shutil
    shutil.copy(video_path, upload_path)
    vp.start_processing(tid, upload_path, n, smart)
    return tm, vp, tid


def test_success_pipeline(tmp_path, settings):
    # Pan footage has a distinct frame every moment, so the requested
    # count is fully delivered.
    video = make_video(str(tmp_path / 'a.mp4'), pattern='pan')
    tm, vp, tid = start_task(settings, video, 10)
    vp.wait_task(tid, 60)
    task = tm.get_task(tid)
    assert task['status'] == TaskStatus.COMPLETED, task['error']
    result = task['result']
    assert result['frames']['count'] == 10
    frame_dir = os.path.join(settings.frame_folder, tid)
    files = sorted(os.listdir(frame_dir))
    assert 'thumb.jpg' in files
    jpgs = [f for f in files if f != 'thumb.jpg']
    assert len(jpgs) == 10
    # Naming (ASCII-only): Chinese upload names fall back to
    # 'video_<task-id-prefix>_<SS>s<FFFF>f_<NNN>.jpg' (4 s / 120 frames).
    name_re = re.compile(
        r'^video_[0-9a-f]{8}_\d{2}s\d{4}f_\d{3}\.jpg$')
    assert all(name_re.match(f) for f in jpgs), jpgs
    assert jpgs[0].endswith('f_001.jpg'), jpgs[0]
    assert all(f.isascii() for f in jpgs), jpgs
    frames = result['frames']
    # Export order is chronological: source frames strictly increasing,
    # timestamps non-decreasing, 第N张 assigned in that order.
    assert frames['source_frames'] == sorted(frames['source_frames'])
    assert all(b > a for a, b in zip(frames['source_frames'],
                                     frames['source_frames'][1:]))
    assert all(b >= a for a, b in zip(frames['timestamps'],
                                      frames['timestamps'][1:]))
    # Lexical filename order must equal chronological order.
    assert frames['files'] == jpgs
    archive = os.path.join(settings.archive_folder,
                           result['archive']['filename'])
    assert os.path.exists(archive)
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
        assert 'metadata.json' in names
        zipped = [n for n in names if n.endswith('.jpg')]
        assert zipped == frames['files']
        meta = json.loads(zf.read('metadata.json'))
        assert meta['frames_requested'] == 10
        assert meta['frames_extracted'] == 10
        assert meta['frame_files'] == frames['files']
        assert meta['frame_source_frames'] == frames['source_frames']
        assert meta['selection_mode'] in ('stable', 'sweep', 'mixed', 'uniform')
    # upload temp dir removed after success
    assert not os.path.exists(os.path.join(settings.upload_folder, tid))


def test_shortfall_delivers_actual_count_with_warning(tmp_path, settings):
    # 120-frame footage with ~96 clear static frames and a blurry moving
    # middle: requesting 100 delivers every clear stable frame (many
    # near-identical photos per hold are kept on purpose) and reports the
    # gap, never pulling moving/blur frames in to pad.
    video = make_video(str(tmp_path / 'static.mp4'), pattern='segments')
    tm, vp, tid = start_task(settings, video, 100)
    vp.wait_task(tid, 60)
    task = tm.get_task(tid)
    assert task['status'] == TaskStatus.COMPLETED, task.get('error')
    result = task['result']
    count = result['frames']['count']
    assert 70 <= count < 100, count
    assert result['warnings'], 'shortfall must be reported'
    assert any('最多筛选出' in w and str(count) in w for w in result['warnings'])
    frame_dir = os.path.join(settings.frame_folder, tid)
    jpgs = sorted(f for f in os.listdir(frame_dir) if f != 'thumb.jpg')
    assert len(jpgs) == count
    archive = os.path.join(settings.archive_folder,
                           result['archive']['filename'])
    with zipfile.ZipFile(archive) as zf:
        meta = json.loads(zf.read('metadata.json'))
        assert meta['frames_requested'] == 100
        assert meta['frames_extracted'] == count
        assert len([n for n in zf.namelist() if n.endswith('.jpg')]) == count
        # moving middle (source frames 48..71) never pads the shortfall
        assert all(not (48 <= i <= 71)
                   for i in meta['frame_source_frames'])


def test_non_smart_uniform(tmp_path, settings):
    video = make_video(str(tmp_path / 'b.mp4'), frames=90)
    tm, vp, tid = start_task(settings, video, 9, smart=False)
    vp.wait_task(tid, 60)
    assert tm.get_task(tid)['status'] == TaskStatus.COMPLETED
    assert tm.get_task(tid)['result']['frames']['count'] == 9


def test_corrupt_video_fails_and_cleans(tmp_path, settings):
    tm = TaskManager(settings)
    vp = VideoProcessor(settings, tm)
    tid = tm.create_task('bad.mp4', 10)
    upload_dir = os.path.join(settings.upload_folder, tid)
    os.makedirs(upload_dir)
    bad = os.path.join(upload_dir, 'source.mp4')
    with open(bad, 'wb') as f:
        f.write(b'not a video at all')
    vp.start_processing(tid, bad, 10)
    vp.wait_task(tid, 60)
    task = tm.get_task(tid)
    assert task['status'] == TaskStatus.FAILED
    assert task['error']
    # outputs are rolled back ...
    assert not os.path.exists(os.path.join(settings.frame_folder, tid))
    # ... but the source video survives, so the task can be retried
    assert tm.source_video_path(tid) is not None


def test_cancel_rolls_back(tmp_path, settings):
    # Long enough to still be processing when cancel is requested.
    video = make_video(str(tmp_path / 'long.mp4'), frames=400,
                       size=(1280, 720))
    tm = TaskManager(settings)
    vp = VideoProcessor(settings, tm)
    tid = tm.create_task('long.mp4', 50)
    upload_dir = os.path.join(settings.upload_folder, tid)
    os.makedirs(upload_dir)
    import shutil
    upload_path = os.path.join(upload_dir, 'source.mp4')
    shutil.copy(video, upload_path)
    vp.start_processing(tid, upload_path, 50)

    deadline = time.time() + 10
    while tm.get_task(tid)['status'] == TaskStatus.PENDING and time.time() < deadline:
        time.sleep(0.02)
    assert vp.request_cancel(tid) is True
    vp.wait_task(tid, 60)
    task = tm.get_task(tid)
    assert task['status'] == TaskStatus.CANCELLED
    assert not os.path.exists(os.path.join(settings.frame_folder, tid))
    # a cancelled task keeps its source video so it can be re-run
    assert tm.source_video_path(tid) is not None
    validate_task_id(tid)


def test_storage_bytes_and_source_cleanup(tmp_path, settings):
    settings.keep_source_video = False
    video = make_video(str(tmp_path / 'drop.mp4'), frames=60)
    tm, vp, tid = start_task(settings, video, 5)
    vp.wait_task(tid, 60)
    task = tm.get_task(tid)
    assert task['status'] == TaskStatus.COMPLETED, task.get('error')
    assert task['result']['storage_bytes'] > 0
    assert os.path.getsize(os.path.join(settings.archive_folder,
                                        task['result']['archive']['filename'])) <= \
        task['result']['storage_bytes']
    assert not os.path.exists(os.path.join(settings.video_folder, tid))
