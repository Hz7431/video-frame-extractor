"""
Application factory.

Standalone:
    from app import create_app
    app = create_app()

Embedded in another Flask system:
    from app.extensions import init_app
    init_app(host_app, settings, url_prefix='/tools/video-frames')
"""
from .config import Settings
from .extensions import init_app


def create_app(config_override=None):
    from flask import Flask
    app = Flask(__name__, static_folder='static', template_folder='templates')
    settings = Settings.from_overrides(config_override)
    app.config['SECRET_KEY'] = settings.secret_key
    app.config['MAX_CONTENT_LENGTH'] = settings.max_content_length
    init_app(app, settings)
    return app
