"""
Application factory.

Standalone:
    from app import create_app
    app = create_app()

Embedded in another Flask system:
    from app.extensions import init_app
    init_app(host_app, settings, url_prefix='/tools/video-frames')
"""
import os

from .config import Settings
from .extensions import init_app

APP_VERSION = '2.0.0'


def create_app(config_override=None):
    from flask import Flask
    app = Flask(__name__, static_folder='static', template_folder='templates')
    settings = Settings.from_overrides(config_override)
    # Standalone runs are multi-user by default. Embedded hosts and the
    # test-suite call init_app() directly and keep the legacy single-user
    # behaviour unless they opt in.
    explicit = {str(k).lower() for k in (config_override or {})}
    if 'auth_enabled' not in explicit and 'AUTH_ENABLED' not in os.environ:
        settings.auth_enabled = True
    app.config['SECRET_KEY'] = settings.secret_key
    app.config['MAX_CONTENT_LENGTH'] = settings.max_content_length
    init_app(app, settings)
    return app
