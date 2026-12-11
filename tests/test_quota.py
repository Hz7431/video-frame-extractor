import io
import os

from flask import Flask
import pytest

from app.config import Settings
from app.extensions import init_app


def make_app(tmp_path, **overrides):
    kwargs = dict(data_folder=str(tmp_path / 'data'), auth_enabled=True,
                  registration_code='invite', max_concurrent_tasks=1,
                  disk_reserve_mb=0)
    kwargs.update(overrides)
    settings = Settings(**kwargs)
    application = Flask(__name__)
    init_app(application, settings)
    return application


@pytest.fixture
def quota_app(tmp_path):
    return make_app(tmp_path)


def login(app, username='alice'):
    c = app.test_client()
    c.post('/register', data={'username': username, 'password': 'password123',
                              'confirm': 'password123',
                              'invite_code': 'invite'})
    return c


def upload(client, size=1024, name='x.mp4'):
    return client.post('/api/upload', data={
        'video': (io.BytesIO(b'\0' * size), name),
        'frame_count': '5',
    }, content_type='multipart/form-data')


def test_quota_blocks_upload(quota_app):
    c = login(quota_app)
    ext = quota_app.extensions['frame_extractor']
    uid = ext.users.get_by_username('alice')['id']
    ext.users.set_quota(uid, 1)

    r = upload(c, 2 * 1024 * 1024)
    assert r.status_code == 413
    assert '配额' in r.get_json()['error']
    assert ext.task_manager.iter_tasks(user_id=uid) == []


def test_request_body_limit_returns_friendly_413(tmp_path):
    app = make_app(tmp_path, max_content_length=4096)
    c = login(app)
    r = upload(c, 8192)
    assert r.status_code == 413
    assert '文件过大' in r.get_json()['error']


def test_disk_reserve_blocks_upload(tmp_path):
    app = make_app(tmp_path, disk_reserve_mb=10 ** 9)
    c = login(app)
    r = upload(c, 1024)
    assert r.status_code == 507
    assert '磁盘' in r.get_json()['error']


def test_new_user_defaults_to_unlimited(quota_app):
    ext = quota_app.extensions['frame_extractor']
    uid = ext.users.create_user('bob', 'password123')['id']

    assert ext.users.get(uid)['quota_mb'] == 0
    ext.storage.check_upload(uid, 64 * 1024 * 1024)


def test_disk_full_error_mentions_usage_and_cleanup(tmp_path):
    app = make_app(tmp_path, disk_reserve_mb=10 ** 9)
    c = login(app)
    ext = app.extensions['frame_extractor']
    uid = ext.users.get_by_username('alice')['id']
    tid = ext.task_manager.create_task('x.mp4', 5, user_id=uid)
    folder = os.path.join(ext.settings.video_folder, tid)
    os.makedirs(folder)
    with open(os.path.join(folder, 'x.mp4'), 'wb') as f:
        f.write(b'0' * 2048)

    r = upload(c, 1024)
    message = r.get_json()['error']
    assert r.status_code == 507
    assert '已占用' in message
    assert '历史记录' in message


def test_disk_summary_flags_low_space(tmp_path):
    app = make_app(tmp_path, disk_reserve_mb=10 ** 9)
    summary = app.extensions['frame_extractor'].storage.disk_summary()

    assert summary['total'] > 0
    assert summary['free'] <= summary['total']
    assert summary['tight'] is True


def test_usage_counts_saved_source(quota_app):
    ext = quota_app.extensions['frame_extractor']
    uid = ext.users.create_user('bob', 'password123')['id']
    tid = ext.task_manager.create_task('x.mp4', 5, user_id=uid)
    folder = os.path.join(ext.settings.video_folder, tid)
    os.makedirs(folder)
    with open(os.path.join(folder, 'x.mp4'), 'wb') as f:
        f.write(b'0' * 2048)

    usage = ext.storage.usage(uid)
    assert usage['tasks'] >= 2048
    assert usage['total'] >= 2048


def test_detect_quota_blocks_image(quota_app):
    c = login(quota_app)
    ext = quota_app.extensions['frame_extractor']
    uid = ext.users.get_by_username('alice')['id']
    ext.users.set_quota(uid, 1)
    job_id = c.post('/api/detect/jobs', json={}).get_json()['job_id']

    r = c.post(f'/api/detect/jobs/{job_id}/images', data={
        'image': (io.BytesIO(b'\0' * (2 * 1024 * 1024)), 'x.jpg'),
    }, content_type='multipart/form-data')
    assert r.status_code == 413
    assert '配额' in r.get_json()['error']


def test_detect_finalize_caches_storage_bytes(quota_app):
    ext = quota_app.extensions['frame_extractor']
    uid = ext.users.create_user('bob', 'password123')['id']
    store = ext.detect_jobs
    job = store.create(model_id='m', model_name='m', model_format='v8',
                       params={}, user_id=uid)
    os.makedirs(store.images_dir(job['job_id']), exist_ok=True)
    with open(os.path.join(store.images_dir(job['job_id']), 'a.jpg'),
              'wb') as f:
        f.write(b'x' * 1024)

    finalized = store.finalize(job['job_id'], user_id=uid)
    assert finalized['storage_bytes'] >= 1024
