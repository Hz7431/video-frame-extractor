"""
Assembly point for embedding the tool in a host Flask application:

    from app.extensions import init_app
    init_app(your_app, settings, url_prefix='/tools/video-frames')
"""
import logging
from datetime import timedelta

from flask import Flask, current_app, jsonify

from .config import Settings

logger = logging.getLogger(__name__)

_EXTENSION_KEY = 'frame_extractor'


class FrameExtractorExtension:
    def __init__(self, settings, task_manager, processor, packager=None,
                 registry=None, detect_jobs=None, users=None, storage=None,
                 compressor=None):
        self.settings = settings
        self.task_manager = task_manager
        self.processor = processor
        self.packager = packager
        self.registry = registry
        self.detect_jobs = detect_jobs
        self.users = users
        self.storage = storage
        self.compressor = compressor

    def migrate_owner(self, uid):
        """Hand legacy (unowned/local) records to the first real account."""
        count = self.task_manager.migrate_owner(uid)
        count += self.detect_jobs.migrate_owner(uid)
        if self.compressor is not None and hasattr(self.compressor,
                                                   'migrate_owner'):
            count += self.compressor.migrate_owner(uid)
        return count

    def purge_user_data(self, uid):
        """Delete every record and file owned by a user account."""
        tasks = self.task_manager.iter_tasks(user_id=uid)
        for task in tasks:
            self.task_manager.purge_task_files(task['task_id'])
            self.task_manager.delete_task(task['task_id'])
        jobs = self.detect_jobs.iter_jobs(user_id=uid)
        for job in jobs:
            self.detect_jobs.delete(job['job_id'])
        if self.compressor is not None and hasattr(self.compressor,
                                                   'purge_user'):
            self.compressor.purge_user(uid)
        return {'tasks': len(tasks), 'detect_jobs': len(jobs)}


def init_app(app, settings=None, url_prefix=None):
    settings = settings or Settings.from_overrides()
    settings.init_folders()

    # Sessions must be usable for the login cookie.  Embedded hosts may
    # already have their own secret; never overwrite a non-empty one.
    if not app.secret_key:
        app.secret_key = settings.secret_key
    # Flask ships MAX_CONTENT_LENGTH=None by default, so setdefault() would
    # never apply the configured limit; treat None as "not set by the host".
    if app.config.get('MAX_CONTENT_LENGTH') is None:
        app.config['MAX_CONTENT_LENGTH'] = settings.max_content_length
    app.config.setdefault('SESSION_COOKIE_HTTPONLY', True)
    app.config.setdefault('SESSION_COOKIE_SAMESITE', 'Lax')
    app.config.setdefault('SESSION_COOKIE_SECURE',
                          settings.session_cookie_secure)
    app.config.setdefault('PERMANENT_SESSION_LIFETIME',
                          timedelta(days=max(1, settings.session_days)))

    from .services.user_store import UserStore
    users = UserStore(settings)

    from .services.task_manager import TaskManager
    task_manager = TaskManager(settings)
    task_manager.recover_interrupted()

    # User-uploaded YOLO model registry (built-in + custom weights).
    from .services.model_registry import ModelRegistry
    registry = ModelRegistry(settings)

    # Persistent online-detect jobs (multi-image batch + history records).
    from .services.detect_jobs import DetectJobStore
    detect_jobs = DetectJobStore(settings)
    # Drop cached ZIPs / folders whose job record is gone (crash leftovers).
    detect_jobs.cleanup_expired_exports(ttl_seconds=7 * 24 * 3600.0)

    # Start the GPU/CPU acceleration probe on a background thread so it is
    # ready (GPU device + measured speedup) by the time the first detection runs.
    from .services import accel
    accel.start_probe(settings.cuvette_model_path)

    # Imported lazily so this module loads before video_processor exists.
    from .services.video_processor import VideoProcessor
    processor = VideoProcessor(settings, task_manager, registry=registry)

    # Batch ZIP packager: background job + progress + single-flight dedup,
    # so repeat clicks on "download all" cannot create duplicate ZIPs.
    from .services.batch_packager import BatchPackager
    packager = BatchPackager(
        settings.archive_folder, settings.frame_folder,
        # Injected so the background packing thread never needs a Flask
        # application context (it runs outside of any request).
        task_provider=task_manager.get_task)

    from .services.storage import StorageService
    from .services.compressor import VideoCompressor
    compressor = VideoCompressor(settings)
    compressor.cleanup_expired()
    compressor.start_cleanup_loop()
    storage = StorageService(settings, task_manager, detect_jobs,
                             compressor=compressor, users=users)

    ext = FrameExtractorExtension(settings, task_manager, processor, packager,
                                  registry, detect_jobs, users=users,
                                  storage=storage, compressor=compressor)
    app.extensions[_EXTENSION_KEY] = ext

    # Records created before multi-user support (or while auth was off)
    # belong to the single local account / first admin.  If no account
    # exists yet, registration will perform this migration instead.
    if not settings.auth_enabled:
        ext.migrate_owner('local')
    else:
        admin = users.first_admin()
        if admin:
            ext.migrate_owner(admin['id'])

    from .routes import frame_extractor_bp
    app.register_blueprint(frame_extractor_bp, url_prefix=url_prefix)

    @app.errorhandler(413)
    def file_too_large(_error):
        mb = settings.max_content_length // (1024 * 1024)
        return jsonify({'error': f'文件过大，单文件最大 {mb}MB'}), 413

    return ext


def get_extension():
    ext = current_app.extensions.get(_EXTENSION_KEY)
    if ext is None:
        raise RuntimeError(
            'Frame extractor is not initialised; call '
            'frame_extractor.init_app(app, settings) first.')
    return ext
