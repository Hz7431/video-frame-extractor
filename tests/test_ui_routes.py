from flask import Flask
import pytest

from app.config import Settings
from app.extensions import init_app


@pytest.fixture
def auth_app(tmp_path):
    settings = Settings(data_folder=str(tmp_path / 'data'), auth_enabled=True,
                        registration_code='invite', max_concurrent_tasks=1)
    application = Flask(__name__)
    init_app(application, settings)
    return application


def register(app, name='alice'):
    c = app.test_client()
    c.post('/register', data={'username': name, 'password': 'password123',
                              'confirm': 'password123',
                              'invite_code': 'invite'})
    return c


def test_pages_render_for_logged_in_user(auth_app):
    c = register(auth_app)
    for path in ('/', '/compress', '/history', '/detect', '/models', '/help',
                 '/account', '/admin/users'):
        r = c.get(path)
        assert r.status_code == 200, path


def test_compress_page_content(auth_app):
    c = register(auth_app)
    html = c.get('/compress').get_data(as_text=True)
    assert '批量视频压缩' in html
    assert '开始压缩' in html
    assert 'id="compress-app"' in html
    # The nav offers the compression entry on every page.
    assert '压缩' in c.get('/').get_data(as_text=True)


def test_account_page_shows_elastic_unlimited_quota(auth_app):
    c = register(auth_app)
    html = c.get('/account').get_data(as_text=True)

    assert '弹性配额' in html
    assert '不限额' in html
    assert '0 B / 0 B' not in html


def test_admin_page_shows_server_capacity_and_bulk_unlimited(auth_app):
    c = register(auth_app)
    html = c.get('/admin/users').get_data(as_text=True)

    assert '服务器存储' in html
    assert '全部设为不限额' in html
    assert '不限额' in html


def test_compress_page_requires_login(auth_app):
    r = auth_app.test_client().get('/compress')
    assert r.status_code == 302
    assert '/login' in r.headers['Location']
