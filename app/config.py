"""
Application configuration
Easy to integrate as a submodule - modify UPLOAD_FOLDER and DATA_FOLDER to match your existing system
"""
import os

BASE_DIR = os.path.abspath(os.path.dirname(os.path.dirname(__file__)))

class Config:
    # Flask settings
    SECRET_KEY = os.environ.get('SECRET_KEY', 'dev-secret-key-change-in-production')
    MAX_CONTENT_LENGTH = 500 * 1024 * 1024  # 500MB max upload

    # File storage - can be overridden for integration
    DATA_FOLDER = os.environ.get('DATA_FOLDER', os.path.join(BASE_DIR, 'data'))
    UPLOAD_FOLDER = os.path.join(DATA_FOLDER, 'uploads')
    VIDEO_FOLDER = os.path.join(DATA_FOLDER, 'videos')
    FRAME_FOLDER = os.path.join(DATA_FOLDER, 'frames')
    ARCHIVE_FOLDER = os.path.join(DATA_FOLDER, 'archives')
    TASK_FOLDER = os.path.join(DATA_FOLDER, 'tasks')

    # Video processing settings
    ALLOWED_EXTENSIONS = {'mp4', 'avi', 'mov', 'mkv', 'webm', 'flv', 'wmv'}
    DEFAULT_FRAME_COUNT = 20
    MIN_FRAMES = 1
    MAX_FRAMES = 500
    FRAME_QUALITY = 95  # JPEG quality

    # Smart frame selection settings
    ENABLE_SMART_SELECTION = True
    BLUR_THRESHOLD = 100.0  # Laplacian variance threshold for blur detection
    SIMILARITY_THRESHOLD = 0.85  # SSIM threshold for duplicate detection
    STABLE_WINDOW_SIZE = 5  # Number of frames to consider for stability

    # Task management
    TASK_CLEANUP_DAYS = 7  # Auto clean old tasks after N days
    PROGRESS_UPDATE_INTERVAL = 0.5  # Seconds between progress updates

    @classmethod
    def init_folders(cls):
        """Ensure all required folders exist"""
        for folder in [cls.UPLOAD_FOLDER, cls.VIDEO_FOLDER, cls.FRAME_FOLDER,
                      cls.ARCHIVE_FOLDER, cls.TASK_FOLDER]:
            os.makedirs(folder, exist_ok=True)
