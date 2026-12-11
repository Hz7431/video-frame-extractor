from flask import Flask

from app.config import Settings
from app.extensions import init_app


def make_app(tmp_path, auth_enabled=True):
    settings = Settings(data_folder=str(tmp_path / 'data'),
                        auth_enabled=auth_enabled,
                        registration_code='invite',
                        max_concurrent_tasks=1)
    application = Flask(__name__)
    init_app(application, settings)
    return application


def test_healthz_public(tmp_path):
    client = make_app(tmp_path).test_client()
    r = client.get('/healthz')
    assert r.status_code == 200
    data = r.get_json()
    assert data['status'] == 'ok'
    assert data['auth_enabled'] is True
    assert data['users'] == 0
    assert isinstance(data['disk_free_mb'], int)
    assert isinstance(data['ffmpeg'], bool)
    assert data['version']


def test_healthz_without_auth(tmp_path):
    client = make_app(tmp_path, auth_enabled=False).test_client()
    r = client.get('/healthz')
    assert r.status_code == 200
    assert r.get_json()['auth_enabled'] is False
