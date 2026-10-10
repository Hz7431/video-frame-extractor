import io
import os
import time
import json

from conftest import make_video


def post_video(app, path, n=10, smart='true'):
    with open(path, 'rb') as f:
        data = {
            'video': (io.BytesIO(f.read()), '比色皿-01.mp4'),
            'frame_count': str(n),
            'smart_selection': smart,
        }
        return app.test_client().post(
            '/api/upload', data=data, content_type='multipart/form-data',
            headers={'X-Requested-With': 'XMLHttpRequest'})


def wait_terminal(app, tid, timeout=60):
    ext = app.extensions['frame_extractor']
    ext.processor.wait_task(tid, timeout)
    return ext.task_manager.get_task(tid)


def test_upload_and_poll_flow(tmp_path, settings, app):
    video = make_video(str(tmp_path / 'x.mp4'), pattern='pan')
    client = app.test_client()
    resp = post_video(app, video)
    assert resp.status_code == 202, resp.get_json()
    tid = resp.get_json()['task_id']
    task = wait_terminal(app, tid)
    assert task['status'] == 'completed'

    status = client.get(f'/api/task/{tid}').get_json()
    assert status['progress'] == 100

    frames = client.get(f'/api/task/{tid}/frames').get_json()
    assert frames['count'] == 10
    first = frames['files'][0]
    assert client.get(f'/api/task/{tid}/frame/{first}').status_code == 200
    assert client.get(f'/api/task/{tid}/thumbnail').status_code == 200

    dl = client.get(f'/api/task/{tid}/download')
    assert dl.status_code == 200
    assert dl.mimetype == 'application/zip'

    details = client.get(f'/api/task/{tid}/details').get_json()
    assert details['result']['frames']['count'] == 10


def test_history_lists_completed(tmp_path, settings, app):
    video = make_video(str(tmp_path / 'y.mp4'), pattern='pan')
    resp = post_video(app, video, n=6)
    tid = resp.get_json()['task_id']
    wait_terminal(app, tid)
    data = app.test_client().get('/api/history?limit=20').get_json()
    assert data['count'] >= 1
    item = next(t for t in data['tasks'] if t['task_id'] == tid)
    assert item['status'] == 'completed'
    assert item['frame_count_extracted'] == 6


def test_delete_is_idempotent_and_cleans(tmp_path, settings, app):
    video = make_video(str(tmp_path / 'z.mp4'))
    tid = post_video(app, video).get_json()['task_id']
    wait_terminal(app, tid)
    client = app.test_client()
    assert client.delete(f'/api/task/{tid}').status_code == 200
    assert client.delete(f'/api/task/{tid}').status_code == 200
    assert client.get(f'/api/task/{tid}').status_code == 404
    assert not os.path.exists(os.path.join(settings.frame_folder, tid))


def test_invalid_task_id_400(tmp_path, settings, app):
    client = app.test_client()
    assert client.get('/api/task/../etc').status_code in (400, 404)
    assert client.get('/api/task/abc/frame/frame_0001.jpg').status_code in (400, 404)


def test_bad_extension_rejected(tmp_path, settings, app):
    client = app.test_client()
    resp = client.post('/api/upload', data={
        'video': (io.BytesIO(b'xxxx'), 'notes.txt'),
    }, content_type='multipart/form-data')
    assert resp.status_code == 400


def test_failed_task_visible_in_history(tmp_path, settings, app):
    client = app.test_client()
    resp = client.post('/api/upload', data={
        'video': (io.BytesIO(b'broken bytes'), 'bad.mp4'),
    }, content_type='multipart/form-data')
    tid = resp.get_json()['task_id']
    task = wait_terminal(app, tid)
    assert task['status'] == 'failed'
    data = client.get('/api/history').get_json()
    item = next(t for t in data['tasks'] if t['task_id'] == tid)
    assert item['status'] == 'failed'
    assert item['error']


def test_batch_upload_multiple_videos(tmp_path):
    """Submitting several videos in one go creates one task per video;
    the processor runs them in parallel up to the limit and queues the rest,
    and every task yields its own downloadable archive."""
    from flask import Flask
    from app.config import Settings
    from app.extensions import init_app

    settings = Settings(data_folder=str(tmp_path / 'bdata'),
                        max_concurrent_tasks=2)
    application = Flask(__name__)
    init_app(application, settings)
    client = application.test_client()
    ext = application.extensions['frame_extractor']

    tids = []
    for n in range(3):
        vpath = make_video(str(tmp_path / f'v{n}.mp4'), pattern='pan')
        with open(vpath, 'rb') as f:
            data = {
                'video': (io.BytesIO(f.read()), f'clip-{n}.mp4'),
                'frame_count': '8',
                'smart_selection': 'true',
            }
            resp = client.post(
                '/api/upload', data=data,
                content_type='multipart/form-data',
                headers={'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 202, resp.get_json()
        tids.append(resp.get_json()['task_id'])

    for tid in tids:
        ext.processor.wait_task(tid, 60)
        task = ext.task_manager.get_task(tid)
        assert task['status'] == 'completed', task.get('error')

    # Each task has its own frame directory and downloadable archive.
    archives = set()
    for tid in tids:
        dl = client.get(f'/api/task/{tid}/download')
        assert dl.status_code == 200
        assert dl.mimetype == 'application/zip'
        archives.add(dl.data)
    assert len(archives) == len(tids)

    # All batch tasks are listed in history.
    hist = client.get('/api/history?limit=20').get_json()
    listed = {t['task_id'] for t in hist['tasks']}
    assert all(tid in listed for tid in tids)


def _start_named_video(application, tmp_path, index, name, n=8):
    vpath = make_video(str(tmp_path / f'bv{index}.mp4'), pattern='pan')
    client = application.test_client()
    with open(vpath, 'rb') as f:
        resp = client.post(
            '/api/upload',
            data={'video': (io.BytesIO(f.read()), name),
                  'frame_count': str(n), 'smart_selection': 'true'},
            content_type='multipart/form-data',
            headers={'X-Requested-With': 'XMLHttpRequest'})
    assert resp.status_code == 202, resp.get_json()
    return resp.get_json()['task_id']


def test_batch_download_combined_zip(tmp_path):
    """One-click batch download returns one zip with a subfolder per video."""
    import zipfile
    from flask import Flask
    from app.config import Settings
    from app.extensions import init_app

    settings = Settings(data_folder=str(tmp_path / 'cdata'),
                        max_concurrent_tasks=2)
    application = Flask(__name__)
    init_app(application, settings)
    client = application.test_client()
    ext = application.extensions['frame_extractor']

    t1 = _start_named_video(application, tmp_path, 1, 'sample_a.mp4')
    t2 = _start_named_video(application, tmp_path, 2, 'sample_b.mp4')
    for tid in (t1, t2):
        ext.processor.wait_task(tid, 60)
        assert ext.task_manager.get_task(tid)['status'] == 'completed'

    resp = client.get(f'/api/batch/download?task_ids={t1},{t2}')
    assert resp.status_code == 200
    assert resp.mimetype == 'application/zip'
    names = zipfile.ZipFile(io.BytesIO(resp.data)).namelist()
    assert any(n.startswith('sample_a/') and n.endswith('.jpg') for n in names)
    assert any(n.startswith('sample_b/') and n.endswith('.jpg') for n in names)
    assert 'sample_a/metadata.json' in names
    assert 'sample_b/metadata.json' in names
    assert 'batch_summary.json' in names
    # Each video contributes 8 frames.
    assert sum(n.startswith('sample_a/') and n.endswith('.jpg') for n in names) == 8
    assert sum(n.startswith('sample_b/') and n.endswith('.jpg') for n in names) == 8


def test_batch_download_validation(tmp_path):
    from flask import Flask
    from app.config import Settings
    from app.extensions import init_app

    settings = Settings(data_folder=str(tmp_path / 'vdata'),
                        max_concurrent_tasks=1)
    application = Flask(__name__)
    init_app(application, settings)
    client = application.test_client()
    ext = application.extensions['frame_extractor']
    assert client.get('/api/batch/download').status_code == 400
    assert client.get('/api/batch/download?task_ids=not-a-uuid').status_code == 400
    # Unknown but well-formed id -> 404.
    missing = '00000000-0000-0000-0000-000000000000'
    assert client.get(
        f'/api/batch/download?task_ids={missing}').status_code == 404
    # A failed (non-completed) task cannot be included -> 409.
    bad = client.post('/api/upload', data={
        'video': (io.BytesIO(b'broken bytes'), 'bad.mp4'),
    }, content_type='multipart/form-data').get_json()['task_id']
    ext.processor.wait_task(bad, 30)
    assert client.get(
        f'/api/batch/download?task_ids={bad}').status_code == 409
