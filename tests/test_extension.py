from flask import Flask
from app.extensions import init_app, get_extension
from app.config import Settings
from app.services.task_manager import TaskManager


def test_init_app_wires_services_and_recovers(tmp_path):
    app = Flask(__name__)
    settings = Settings(data_folder=str(tmp_path / 'data'))
    ext = init_app(app, settings)
    assert isinstance(ext.task_manager, TaskManager)
    assert ext.settings.data_folder == str(tmp_path / 'data')
    assert app.extensions['frame_extractor'] is ext
    assert any(str(r.rule).endswith('/api/history') for r in app.url_map.iter_rules())


def test_get_extension_requires_context(tmp_path):
    import pytest
    app = Flask(__name__)
    init_app(app, Settings(data_folder=str(tmp_path / 'd')))
    with app.app_context():
        assert get_extension().settings is not None


def test_create_app_overrides(tmp_path):
    from app import create_app
    app = create_app({'DATA_FOLDER': str(tmp_path / 'override')})
    ext = app.extensions['frame_extractor']
    assert ext.settings.frame_folder.endswith('frames')
    assert str(tmp_path) in ext.settings.data_folder
