import io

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


def login(app, username='alice'):
    c = app.test_client()
    c.post('/register', data={'username': username, 'password': 'password123',
                              'confirm': 'password123', 'invite_code': 'invite'})
    return c


def test_task_owner_isolation(app):
    c1 = login(app, 'alice')
    c2 = login(app, 'bob')
    ext = app.extensions['frame_extractor']
    a = ext.users.get_by_username('alice')
    tid = ext.task_manager.create_task('a.mp4', 5, user_id=a['id'])
    ext.task_manager.complete_task(tid, {
        'frames': {'count': 0, 'files': [], 'timestamps': []},
        'archive': {'filename': 'none.zip', 'size_mb': 0},
        'video_info': {},
    })

    assert c1.get(f'/api/task/{tid}').status_code == 200
    assert c2.get(f'/api/task/{tid}').status_code == 404
    assert c2.delete(f'/api/task/{tid}').status_code == 404
    assert c2.get(f'/api/task/{tid}/download').status_code == 404

    h1 = c1.get('/api/history').get_json()
    h2 = c2.get('/api/history').get_json()
    assert any(t['task_id'] == tid for t in h1['tasks'])
    assert all(t['task_id'] != tid for t in h2['tasks'])


def test_upload_records_owner(app):
    c = login(app, 'alice')
    ext = app.extensions['frame_extractor']
    r = c.post('/api/upload', data={
        'video': (io.BytesIO(b'not-a-video'), 'x.mp4'),
        'frame_count': '5',
    }, content_type='multipart/form-data')
    tid = r.get_json()['task_id']
    task = ext.task_manager.get_task(tid)
    assert task['user_id'] == ext.users.get_by_username('alice')['id']
    assert task['source_bytes'] > 0
