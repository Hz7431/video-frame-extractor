"""
Video Frame Extractor - Flask Application Factory
Designed for easy integration as a submodule in existing Flask systems.

To integrate into an existing Flask app:
    from video_frame_extractor.app import create_app
    # Or register the blueprint directly:
    from video_frame_extractor.app.routes import frame_extractor_bp
    your_app.register_blueprint(frame_extractor_bp, url_prefix='/video-frames')
"""
import os
import logging
from flask import Flask


def create_app(config_override=None):
    # TODO: this legacy factory is rewritten to use Settings in a later task.
    from .config import Config

    """
    Application factory pattern for flexible deployment.

    Args:
        config_override: Optional dictionary to override config settings
                        (useful when integrating into existing systems)
    """
    app = Flask(__name__,
                static_folder='static',
                template_folder='templates')

    # Load configuration
    app.config.from_object(Config)
    if config_override:
        app.config.update(config_override)

    # Ensure folders exist
    Config.init_folders()
    if config_override:
        # Re-init with overridden folders
        folders = ['UPLOAD_FOLDER', 'VIDEO_FOLDER', 'FRAME_FOLDER',
                   'ARCHIVE_FOLDER', 'TASK_FOLDER']
        for key in folders:
            if key in config_override:
                os.makedirs(config_override[key], exist_ok=True)

    # Configure logging
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s'
    )

    # Register blueprints
    from .routes import frame_extractor_bp
    app.register_blueprint(frame_extractor_bp)

    return app
