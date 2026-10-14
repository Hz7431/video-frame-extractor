"""
Assembly point for embedding the tool in a host Flask application:

    from app.extensions import init_app
    init_app(your_app, settings, url_prefix='/tools/video-frames')
"""
import logging
from flask import Flask, current_app, jsonify

from .config import Settings

logger = logging.getLogger(__name__)

_EXTENSION_KEY = 'frame_extractor'


class FrameExtractorExtension:
    def __init__(self, settings, task_manager, processor, packager=None):
        self.settings = settings
        self.task_manager = task_manager
        self.processor = processor
        self.packager = packager


def init_app(app, settings=None, url_prefix=None):
    settings = settings or Settings.from_overrides()
    settings.init_folders()

    from .services.task_manager import TaskManager
    task_manager = TaskManager(settings)
    task_manager.recover_interrupted()

    # Imported lazily so this module loads before video_processor exists.
    from .services.video_processor import VideoProcessor
    processor = VideoProcessor(settings, task_manager)

    # Batch ZIP packager: background job + progress + single-flight dedup,
    # so repeat clicks on "download all" cannot create duplicate ZIPs.
    from .services.batch_packager import BatchPackager
    packager = BatchPackager(
        settings.archive_folder, settings.frame_folder,
        # Injected so the background packing thread never needs a Flask
        # application context (it runs outside of any request).
        task_provider=task_manager.get_task)

    ext = FrameExtractorExtension(settings, task_manager, processor, packager)
    app.extensions[_EXTENSION_KEY] = ext

    from .routes import frame_extractor_bp
    app.register_blueprint(frame_extractor_bp, url_prefix=url_prefix)

    @app.errorhandler(413)
    def file_too_large(_error):
        return jsonify({'error': '视频文件过大，最大支持 500MB'}), 413

    return ext


def get_extension():
    ext = current_app.extensions.get(_EXTENSION_KEY)
    if ext is None:
        raise RuntimeError(
            'Frame extractor is not initialised; call '
            'frame_extractor.init_app(app, settings) first.')
    return ext
