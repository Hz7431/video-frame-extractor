import io
import os
import json
import time

from conftest import make_video


def upload(app, video_path, n=12, smart='true'):
    with open(video_path, 'rb') as f:
        resp = app.test_client().post('/api/upload', data={
            'video': (io.BytesIO(f.read()), os.path.basename(video_path)),
            'frame_count': str(n), 'smart_selection': smart,
        }, content_type='multipart/form-data', headers={'X-Requested-With': 'XMLHttpRequest'})
    assert resp.status_code == 202, resp.get_json()
    return resp.get_json()['task_id']


def test_segments_video_selects_stable_frames_only(tmp_path, settings, app):
    video = make_video(str(tmp_path / 'seg.mp4'), pattern='segments')
    tid = upload(app, video, 10)
    ext = app.extensions['frame_extractor']
    ext.processor.wait_task(tid, 60)
    task = ext.task_manager.get_task(tid)
    assert task['status'] == 'completed', task.get('error')
    result = task['result']
    ts = result['frames']['timestamps']
    duration = result['video_info']['duration']
    # Middle 20% is the blurry moving section. A candidate at the exact
    # segment boundary (0.6*duration) is allowed, so assert statistically:
    # at least 90% of selected timestamps must fall outside [0.4d, 0.6d].
    outside = sum(not (0.4 * duration <= t <= 0.6 * duration) for t in ts)
    assert outside >= 0.9 * len(ts), (outside, len(ts))
    # The static holds contain plenty of clear frames: the requested
    # count is fully delivered (multiple photos per hold are wanted).
    assert result['frames']['count'] == 10
    assert not result['warnings']


def test_pan_video_completes_in_sweep_mode(tmp_path, settings, app):
    video = make_video(str(tmp_path / 'pan.mp4'), pattern='pan')
    tid = upload(app, video, 8)
    ext = app.extensions['frame_extractor']
    ext.processor.wait_task(tid, 60)
    task = ext.task_manager.get_task(tid)
    assert task['status'] == 'completed', task.get('error')
    assert task['result']['selection_mode'] in ('sweep', 'mixed')
    assert task['result']['frames']['count'] == 8


def test_cancel_via_api_cleans_everything(tmp_path, settings, app):
    video = make_video(str(tmp_path / 'cancel.mp4'), frames=400, size=(1280, 720))
    tid = upload(app, video, 50)
    client = app.test_client()
    ext = app.extensions['frame_extractor']
    deadline = time.time() + 10
    while ext.task_manager.get_task(tid)['status'] == 'pending' and time.time() < deadline:
        time.sleep(0.02)
    r = client.post(f'/api/task/{tid}/cancel')
    assert r.status_code == 200
    ext.processor.wait_task(tid, 60)
    assert ext.task_manager.get_task(tid)['status'] == 'cancelled'
    assert not os.path.exists(os.path.join(settings.frame_folder, tid))
    assert not os.path.exists(os.path.join(settings.video_folder, tid))
    assert not os.path.exists(os.path.join(settings.upload_folder, tid))


def test_simulated_restart_recovers_and_cleans(tmp_path, settings, app):
    """Mark a task interrupted, create orphan uploads, re-init extension."""
    from app.extensions import init_app
    from flask import Flask
    video = make_video(str(tmp_path / 'r.mp4'))
    tid = upload(app, video, 5)
    ext = app.extensions['frame_extractor']
    ext.processor.wait_task(tid, 60)
    # Fabricate a stuck task like a mid-processing kill would leave behind.
    stuck = ext.task_manager.create_task('stuck.mp4', 9)
    ext.task_manager.update_progress(stuck, 33, 'x', 'extracting', force=True)
    os.makedirs(os.path.join(settings.frame_folder, stuck))
    os.makedirs(os.path.join(settings.upload_folder, 'orphan-dir'))

    second = Flask(__name__)
    init_app(second, settings)
    with second.app_context():
        tm2 = second.extensions['frame_extractor'].task_manager
        assert tm2.get_task(stuck)['status'] == 'failed'
        assert '中断' in tm2.get_task(stuck)['error']
        assert not os.path.exists(os.path.join(settings.upload_folder, 'orphan-dir'))
        # Completed task survives the restart.
        assert tm2.get_task(tid)['status'] == 'completed'


def test_download_zip_contains_metadata_and_images(tmp_path, settings, app):
    import zipfile
    video = make_video(str(tmp_path / 'dl.mp4'), pattern='pan')
    tid = upload(app, video, 6)
    ext = app.extensions['frame_extractor']
    ext.processor.wait_task(tid, 60)
    data = app.test_client().get(f'/api/task/{tid}/download').data
    zf = zipfile.ZipFile(io.BytesIO(data))
    jpgs = [n for n in zf.namelist() if n.endswith('.jpg')]
    assert len(jpgs) == 6
    meta = json.loads(zf.read('metadata.json'))
    assert meta['source_video'] == 'dl.mp4'
