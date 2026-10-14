"""API tests for the async batch-pack endpoints (progress + single-flight)."""
import io
import json
import time
import zipfile

from conftest import make_video


def _two_completed(tmp_path, application):
    from flask import Flask
    ext = application.extensions['frame_extractor']
    ids = []
    for i, name in enumerate(('sample_a.mp4', 'sample_b.mp4')):
        v = make_video(str(tmp_path / name))
        resp = application.test_client().post('/api/upload', data={
            'video': (io.BytesIO(open(v, 'rb').read()), name),
            'frame_count': '4',
            'smart_selection': 'false',
        }, content_type='multipart/form-data')
        tid = resp.get_json()['task_id']
        ext.processor.wait_task(tid, 60)
        assert ext.task_manager.get_task(tid)['status'] == 'completed'
        ids.append(tid)
    return ids


def _wait_pack(client, job_id, timeout=30):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        r = client.get(f'/api/batch/pack/{job_id}')
        assert r.status_code == 200
        last = r.get_json()
        if last['status'] in ('done', 'error'):
            return last
        time.sleep(0.1)
    raise AssertionError(f'pack job did not finish: {last}')


def test_batch_pack_grouped_flow(tmp_path):
    from flask import Flask
    from app.config import Settings
    from app.extensions import init_app

    settings = Settings(data_folder=str(tmp_path / 'pdata'),
                        max_concurrent_tasks=2)
    application = Flask(__name__)
    init_app(application, settings)
    client = application.test_client()

    t1, t2 = _two_completed(tmp_path, application)

    r = client.get(f'/api/batch/pack?task_ids={t1},{t2}')
    assert r.status_code == 202
    job_id = r.get_json()['job_id']
    st = _wait_pack(client, job_id)
    assert st['status'] == 'done', st
    assert st['percent'] == 100
    assert st['total'] == 8

    r = client.get(f'/api/batch/pack/{job_id}/file')
    assert r.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    assert any(n.startswith('sample_a/') for n in names)
    assert any(n.startswith('sample_b/') for n in names)
    assert 'batch_summary.json' in names
    summary = json.loads(zipfile.ZipFile(io.BytesIO(r.data))
                         .read('batch_summary.json').decode())
    assert summary['layout'] == 'grouped'


def test_batch_pack_flat_flow(tmp_path):
    from flask import Flask
    from app.config import Settings
    from app.extensions import init_app

    settings = Settings(data_folder=str(tmp_path / 'pdata2'),
                        max_concurrent_tasks=2)
    application = Flask(__name__)
    init_app(application, settings)
    client = application.test_client()

    t1, t2 = _two_completed(tmp_path, application)

    r = client.get(f'/api/batch/pack?task_ids={t1},{t2}&flat=1')
    assert r.status_code == 202
    job_id = r.get_json()['job_id']
    st = _wait_pack(client, job_id)
    assert st['status'] == 'done', st

    r = client.get(f'/api/batch/pack/{job_id}/file')
    names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    # every image sits at the ZIP root, no per-video subfolders
    jpgs = [n for n in names if n.endswith('.jpg')]
    assert len(jpgs) == 8
    assert all('/' not in n for n in jpgs), jpgs
    assert not any(n.startswith('sample_a/') for n in names)
    summary = json.loads(zipfile.ZipFile(io.BytesIO(r.data))
                         .read('batch_summary.json').decode())
    assert summary['layout'] == 'flat'


def test_batch_pack_is_single_flight(tmp_path):
    """Submitting the same ids twice must reuse one job / one ZIP."""
    from flask import Flask
    from app.config import Settings
    from app.extensions import init_app

    settings = Settings(data_folder=str(tmp_path / 'pdata3'),
                        max_concurrent_tasks=2)
    application = Flask(__name__)
    init_app(application, settings)
    client = application.test_client()

    t1, t2 = _two_completed(tmp_path, application)

    r1 = client.get(f'/api/batch/pack?task_ids={t1},{t2}')
    r2 = client.get(f'/api/batch/pack?task_ids={t2},{t1}')   # order-independent
    assert r1.get_json()['job_id'] == r2.get_json()['job_id'], \
        'same task ids must reuse the same packaging job'
    _wait_pack(client, r1.get_json()['job_id'])


def test_batch_pack_validation(tmp_path):
    from flask import Flask
    from app.config import Settings
    from app.extensions import init_app

    settings = Settings(data_folder=str(tmp_path / 'pdata4'),
                        max_concurrent_tasks=1)
    application = Flask(__name__)
    init_app(application, settings)
    client = application.test_client()
    assert client.get('/api/batch/pack').status_code == 400
    assert client.get('/api/batch/pack?task_ids=nope').status_code == 400
    assert client.get('/api/batch/pack?task_ids='
                      '00000000-0000-0000-0000-000000000000'
                      ).status_code == 404
    assert client.get('/api/batch/pack/no-such-job').status_code == 404
    assert client.get('/api/batch/pack/no-such-job/file').status_code == 404


def test_legacy_batch_download_supports_flat(tmp_path):
    """The synchronous endpoint must also honour flat=1."""
    from flask import Flask
    from app.config import Settings
    from app.extensions import init_app

    settings = Settings(data_folder=str(tmp_path / 'pdata5'),
                        max_concurrent_tasks=2)
    application = Flask(__name__)
    init_app(application, settings)
    client = application.test_client()

    t1, t2 = _two_completed(tmp_path, application)
    r = client.get(f'/api/batch/download?task_ids={t1},{t2}&flat=1')
    assert r.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    jpgs = [n for n in names if n.endswith('.jpg')]
    assert len(jpgs) == 8
    assert all('/' not in n for n in jpgs), jpgs