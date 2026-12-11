from flask import Flask
import pytest

from app.config import Settings
from app.extensions import init_app


@pytest.fixture
def auth_app(tmp_path):
    settings = Settings(data_folder=str(tmp_path / 'data'), auth_enabled=True,
                        registration_code='invite-123',
                        max_concurrent_tasks=1)
    application = Flask(__name__)
    init_app(application, settings)
    return application


def register(client, username, password='password123', code='invite-123'):
    return client.post('/register', data={
        'username': username, 'password': password,
        'confirm': password, 'invite_code': code,
    }, follow_redirects=False)


def test_first_user_becomes_admin_and_can_login(auth_app):
    c = auth_app.test_client()
    assert register(c, 'alice').status_code == 302
    ext = auth_app.extensions['frame_extractor']
    u = ext.users.get_by_username('alice')
    assert u['is_admin'] is True
    c.post('/logout')
    r = c.post('/login', data={'username': 'alice', 'password': 'password123'})
    assert r.status_code == 302


def test_register_requires_invite_after_first_user(auth_app):
    c = auth_app.test_client()
    register(c, 'alice')
    c.post('/logout')
    bad = c.post('/register', data={
        'username': 'bob', 'password': 'password123',
        'confirm': 'password123', 'invite_code': 'wrong',
    })
    assert bad.status_code == 400
    assert b'\xe9\x82\x80\xe8\xaf\xb7\xe7\xa0\x81' in bad.data


def test_api_requires_login(auth_app):
    c = auth_app.test_client()
    r = c.get('/api/history')
    assert r.status_code == 401
    assert r.get_json()['error']


def test_disabled_user_is_logged_out(auth_app):
    c = auth_app.test_client()
    register(c, 'alice')
    ext = auth_app.extensions['frame_extractor']
    uid = ext.users.get_by_username('alice')['id']
    ext.users.set_active(uid, False)
    assert c.get('/api/history').status_code == 401


def test_admin_can_create_user(auth_app):
    c = auth_app.test_client()
    register(c, 'alice')
    ext = auth_app.extensions['frame_extractor']
    r = c.post('/admin/users/create', data={
        'username': 'bob', 'password': 'password123', 'quota_mb': '1024',
    })
    assert r.status_code == 302
    assert ext.users.get_by_username('bob')['quota_mb'] == 1024


def test_admin_can_make_all_accounts_unlimited(auth_app):
    c = auth_app.test_client()
    register(c, 'alice')
    ext = auth_app.extensions['frame_extractor']
    ext.users.create_user('bob', 'password123', is_admin=False,
                          quota_mb=1024)

    r = c.post('/admin/users/quota-all', data={'quota_mb': '0'})

    assert r.status_code == 302
    assert ext.users.get_by_username('bob')['quota_mb'] == 0
    assert ext.users.get_by_username('alice')['quota_mb'] == 0


def test_non_admin_cannot_open_admin_page(auth_app):
    c = auth_app.test_client()
    register(c, 'alice')
    ext = auth_app.extensions['frame_extractor']
    ext.users.create_user('bob', 'password123', is_admin=False)
    c.post('/logout')
    c.post('/login', data={'username': 'bob', 'password': 'password123'})
    assert c.get('/admin/users').status_code == 403


def test_legacy_records_go_to_first_admin(auth_app):
    ext = auth_app.extensions['frame_extractor']
    tid = ext.task_manager.create_task('legacy.mp4', 3)
    assert ext.task_manager.get_task(tid)['user_id'] == 'local'
    c = auth_app.test_client()
    register(c, 'alice')
    uid = ext.users.get_by_username('alice')['id']
    assert ext.task_manager.get_task(tid)['user_id'] == uid


def test_cross_origin_post_is_rejected(auth_app):
    c = auth_app.test_client()
    register(c, 'alice')
    r = c.post('/admin/users/create', data={
        'username': 'mallory', 'password': 'password123',
    }, headers={'Origin': 'https://evil.example'})
    assert r.status_code == 403
    assert auth_app.extensions['frame_extractor'].users.get_by_username(
        'mallory') is None


def test_login_rate_limited(auth_app, monkeypatch):
    from app.routes import auth as auth_routes
    monkeypatch.setattr(auth_routes, '_LOGIN_MAX_FAILS', 2)
    c = auth_app.test_client()
    register(c, 'alice')
    c.post('/logout')
    for _ in range(2):
        assert c.post('/login', data={
            'username': 'alice', 'password': 'wrong'}).status_code == 401
    r = c.post('/login', data={
        'username': 'alice', 'password': 'password123'})
    assert r.status_code == 429
