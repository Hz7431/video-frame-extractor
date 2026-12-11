from flask import Flask
import pytest

from app.config import Settings
from app.extensions import init_app


@pytest.fixture
def app(tmp_path):
    settings = Settings(data_folder=str(tmp_path / 'data'), auth_enabled=True,
                        registration_code='invite', max_concurrent_tasks=1)
    application = Flask(__name__)
    init_app(application, settings)
    return application


def login(app, name):
    c = app.test_client()
    c.post('/register', data={'username': name, 'password': 'password123',
                              'confirm': 'password123', 'invite_code': 'invite'})
    return c


def make_job(app, uid):
    store = app.extensions['frame_extractor'].detect_jobs
    return store.create(model_id=None, model_name='m', model_format='v8',
                        params={}, user_id=uid)


def test_detect_job_isolation(app):
    c1, c2 = login(app, 'alice'), login(app, 'bob')
    uid = app.extensions['frame_extractor'].users.get_by_username('alice')['id']
    job = make_job(app, uid)
    jid = job['job_id']
    assert c1.get(f'/api/detect/jobs/{jid}').status_code == 200
    assert c2.get(f'/api/detect/jobs/{jid}').status_code == 404
    assert c2.delete(f'/api/detect/jobs/{jid}').status_code == 404
    assert all(j['job_id'] != jid
               for j in c2.get('/api/detect/jobs').get_json()['jobs'])


def test_detect_media_isolation(app):
    c1 = login(app, 'alice')
    c2 = login(app, 'bob')
    ext = app.extensions['frame_extractor']
    uid = ext.users.get_by_username('alice')['id']
    job = make_job(app, uid)
    media_dir = ext.detect_jobs.job_dir(job['job_id'])
    import os
    with open(os.path.join(media_dir, 'secret.txt'), 'w') as fh:
        fh.write('top secret')
    url = f"/api/detect/jobs/{job['job_id']}/media/secret.txt"
    assert c1.get(url).status_code == 200
    assert c2.get(url).status_code == 404


def test_batch_pack_job_isolation(app):
    c1, c2 = login(app, 'alice'), login(app, 'bob')
    ext = app.extensions['frame_extractor']
    uid = ext.users.get_by_username('alice')['id']
    tid = ext.task_manager.create_task('a.mp4', 3, user_id=uid)
    ext.task_manager.complete_task(tid, {
        'frames': {'count': 0, 'files': [], 'timestamps': []},
        'archive': {'filename': 'none.zip', 'size_mb': 0},
        'video_info': {},
    })
    r = c1.post('/api/batch/pack', data={'task_ids': tid})
    assert r.status_code in (202, 409)
    jid = r.get_json()['job_id']
    assert c2.get(f'/api/batch/pack/{jid}').status_code == 404


def test_non_admin_cannot_change_models(app):
    c = login(app, 'alice')
    ext = app.extensions['frame_extractor']
    ext.users.create_user('bob', 'password123', is_admin=False)
    c.post('/logout')
    c.post('/login', data={'username': 'bob', 'password': 'password123'})
    assert c.post('/api/models/upload').status_code == 403
    assert c.post('/api/models/anything/default').status_code == 403
    assert c.post('/api/backup').status_code == 403
