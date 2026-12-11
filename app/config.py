"""
Application settings.
All paths/limits/algorithm constants live here so the blueprint can be
embedded into an existing Flask system with a single override dict.
"""
import os
import sys
from dataclasses import dataclass, fields
from typing import Any, Dict, Optional, Tuple


def resolve_base_dir(frozen: Optional[bool] = None,
                     executable: Optional[str] = None,
                     module_file: Optional[str] = None) -> str:
    """
    Return the directory user data should live next to.

    Unfrozen: the project root (parent of the ``app`` package), derived
    from this module's ``__file__``.
    Frozen (PyInstaller): the directory containing the executable.  Under
    onefile freezing ``__file__`` points into the temporary ``_MEIPASS``
    extraction dir, which is wiped on exit - data must not go there.
    """
    if frozen is None:
        frozen = bool(getattr(sys, 'frozen', False))
    if frozen:
        exe = executable or sys.executable
        return os.path.dirname(os.path.abspath(exe))
    here = module_file or __file__
    return os.path.abspath(os.path.dirname(os.path.dirname(here)))


BASE_DIR = resolve_base_dir()

_MB = 1024 * 1024

# Environment variables are read only when the field was not explicitly
# supplied to Settings(...), so tests/embedded hosts stay deterministic.
_ENV_ALIASES = {
    'secret_key': ('SECRET_KEY', 'str'),
    'data_folder': ('DATA_FOLDER', 'str'),
    'max_content_length': ('MAX_VIDEO_MB', 'mb'),
    'auth_enabled': ('AUTH_ENABLED', 'bool'),
    'registration_code': ('REGISTRATION_CODE', 'str'),
    'admin_username': ('ADMIN_USERNAME', 'str'),
    'admin_password': ('ADMIN_PASSWORD', 'str'),
    'session_days': ('SESSION_DAYS', 'int'),
    'session_cookie_secure': ('SESSION_COOKIE_SECURE', 'bool'),
    'user_quota_mb': ('USER_QUOTA_MB', 'int'),
    'disk_reserve_mb': ('DISK_RESERVE_MB', 'int'),
    'keep_source_video': ('KEEP_SOURCE_VIDEO', 'bool'),
    'compress_enabled': ('COMPRESS_ENABLED', 'bool'),
    'compress_threads': ('COMPRESS_THREADS', 'int'),
    'compress_max_items': ('COMPRESS_MAX_ITEMS', 'int'),
    'compress_retention_days': ('COMPRESS_RETENTION_DAYS', 'int'),
    'ffmpeg_bin': ('FFMPEG_BIN', 'str'),
    'ffprobe_bin': ('FFPROBE_BIN', 'str'),
    'ffmpeg_sampling': ('FFMPEG_SAMPLING', 'bool'),
    'ffmpeg_hwaccel': ('FFMPEG_HWACCEL', 'bool'),
    'content_orientation': ('CONTENT_ORIENTATION', 'bool'),
    'content_orientation_min_aspect': ('CONTENT_ORIENTATION_MIN_ASPECT', 'float'),
    'crop_consensus': ('CROP_CONSENSUS', 'bool'),
    'crop_consensus_iou': ('CROP_CONSENSUS_IOU', 'float'),
    'crop_consensus_snap_iou': ('CROP_CONSENSUS_SNAP_IOU', 'float'),
    'crop_consensus_samples': ('CROP_CONSENSUS_SAMPLES', 'int'),
    'max_concurrent_tasks': ('MAX_CONCURRENT_TASKS', 'int'),
}


def _read_env(name: str, kind: str):
    raw = os.environ.get(name)
    if raw is None or raw.strip() == '':
        return None
    raw = raw.strip()
    if kind == 'bool':
        return raw.lower() in ('1', 'true', 'yes', 'on')
    if kind == 'int':
        try:
            return int(raw)
        except ValueError:
            return None
    if kind == 'mb':
        try:
            return int(float(raw) * _MB)
        except ValueError:
            return None
    if kind == 'float':
        try:
            return float(raw)
        except ValueError:
            return None
    return raw


@dataclass
class Settings:
    # Flask
    secret_key: str = os.environ.get('SECRET_KEY', 'dev-secret-key-change-in-production')
    max_content_length: int = 500 * 1024 * 1024  # 500MB

    # Authentication / users.  Embedded hosts and the test-suite use
    # init_app() with auth off; the standalone create_app() turns it on.
    auth_enabled: bool = False
    registration_code: str = ''
    admin_username: str = ''
    admin_password: str = ''
    session_days: int = 14
    session_cookie_secure: bool = False
    # 0 = no personal cap: usage is elastic, bounded only by the disk
    # reserve below. Admins can still set a per-user cap when needed.
    user_quota_mb: int = 0
    disk_reserve_mb: int = 5120

    # Storage root; derived folders are populated in __post_init__
    data_folder: str = os.path.join(BASE_DIR, 'data')
    upload_folder: str = ''
    video_folder: str = ''
    frame_folder: str = ''
    archive_folder: str = ''
    task_folder: str = ''
    model_folder: str = ''
    detect_job_folder: str = ''
    compress_folder: str = ''
    gradient_folder: str = ''
    user_db_path: str = ''

    # Upload / extraction limits
    allowed_extensions: Tuple[str, ...] = (
        'mp4', 'avi', 'mov', 'mkv', 'webm', 'flv', 'wmv',
    )
    default_frame_count: int = 20
    min_frames: int = 1
    max_frames: int = 500
    frame_quality: int = 95
    thumbnail_width: int = 320

    # Smart selection
    blur_floor: float = 40.0
    stability_threshold: float = 0.82
    stable_window: int = 4
    candidate_floor: int = 120
    candidate_multiplier: int = 10
    candidate_cap: int = 600
    stable_coverage_ratio: float = 0.30
    motion_penalty: float = 0.35

    # Execution
    # 2 measured as the throughput sweet spot on a 4-core / 8-thread machine
    # (video decode + YOLO both want several cores): 12.8 s per video with 2
    # workers vs 13.3 s with 3 and 15.6 s with 1.
    max_concurrent_tasks: int = 2
    progress_save_interval: float = 1.0

    # Candidate sampling through one ffmpeg pass instead of walking the
    # stream with OpenCV.  Measured on the reference HEVC 1080x1920 240 fps
    # clip: OpenCV ~20 s, ffmpeg software ~11 s, ffmpeg + Intel QSV ~6.6 s.
    # The first frame is always compared against OpenCV before the batch is
    # trusted, and any failure falls back to the OpenCV path.
    ffmpeg_sampling: bool = True
    ffmpeg_hwaccel: bool = True

    # Content-level orientation fallback: when a clip carries no rotation tag
    # but the cuvette is filmed lying down, one frame is inspected (cheap
    # bright-region gate first, YOLO 0/90/270 views only when it looks
    # sideways) and the outputs are rotated so the cuvette stands upright.
    content_orientation: bool = True
    content_orientation_min_aspect: float = 1.3

    # Default crop model (YOLOv8 ONNX via cv2.dnn; zero extra runtime deps).
    # Ships with the app as app/models/item.onnx (single class "item",
    # exported from the user's weights/best.pt). The CUVETTE_MODEL env var
    # can point to a different model without code changes. User-uploaded
    # models live in data/models (see model_registry.py).
    cuvette_model_path: str = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), 'models', 'item.onnx')
    cuvette_class_names: Tuple[str, ...] = ('item',)
    crop_conf_threshold: float = 0.35
    crop_iou_threshold: float = 0.45
    # No extra padding around the detected box by default: the exported
    # crop is exactly the model's box (raise it if you want breathing room).
    crop_margin: float = 0.0
    crop_min_side: int = 32
    crop_mode_default: str = 'single'          # 'single' | 'multi'
    crop_classes_default: Tuple[str, ...] = ('item',)
    #: When a first single-view / single-scale pass finds nothing, re-run a
    #: light multi-rotation + multi-scale TTA rescue pass automatically.  This
    #: rescues sideways or close-up crops that the identity view misses; set
    #: False to keep the strict one-pass behaviour.
    auto_tta_on_miss: bool = True
    #: Scales used by the automatic TTA rescue pass (identity always first).
    tta_fallback_scales: Tuple[float, ...] = (1.0, 0.75, 1.3)
    #: One stable crop geometry per task.  Measured on real cuvette footage the
    #: detector keeps the width but its top edge wanders by 100-400 px, so
    #: crops of one static cuvette came out with different heights.  A few
    #: sampled frames are detected first; the union of the boxes that agree
    #: with the median becomes the task-wide box, and every frame whose own
    #: box overlaps it (IoU >= crop_consensus_iou) is cropped with it.
    crop_consensus: bool = True
    crop_consensus_iou: float = 0.35
    crop_consensus_snap_iou: float = 0.15
    crop_consensus_samples: int = 5

    # Detect-tool / re-process transient media retention (seconds).
    detect_media_ttl_seconds: float = 4 * 3600.0
    max_reprocess_frames: int = 100

    # Keep the uploaded source video after a successful extraction.
    # Desktop keeps it (re-processing / manual inspection); the 40GB
    # server turns it off to save disk.
    keep_source_video: bool = True

    # Batch video compression (ffmpeg).
    compress_enabled: bool = True
    compress_threads: int = 2
    compress_max_items: int = 20
    compress_retention_days: int = 7
    ffmpeg_bin: str = 'ffmpeg'
    ffprobe_bin: str = 'ffprobe'

    # Online detect: persisted multi-image jobs (history survives restarts).
    detect_max_images_per_job: int = 300
    detect_max_image_bytes: int = 40 * 1024 * 1024
    detect_allowed_image_exts: Tuple[str, ...] = (
        'jpg', 'jpeg', 'png', 'bmp', 'webp', 'tif', 'tiff',
    )
    detect_thumb_width: int = 480

    def __post_init__(self):
        if not self.data_folder:
            self.data_folder = os.environ.get('DATA_FOLDER',
                                              os.path.join(BASE_DIR, 'data'))
        env_model = os.environ.get('CUVETTE_MODEL')
        if env_model:
            self.cuvette_model_path = env_model
        self.upload_folder = os.path.join(self.data_folder, 'uploads')
        self.video_folder = os.path.join(self.data_folder, 'videos')
        self.frame_folder = os.path.join(self.data_folder, 'frames')
        self.archive_folder = os.path.join(self.data_folder, 'archives')
        self.task_folder = os.path.join(self.data_folder, 'tasks')
        self.model_folder = os.path.join(self.data_folder, 'models')
        self.detect_job_folder = os.path.join(self.data_folder, 'detect_jobs')
        self.compress_folder = os.path.join(self.data_folder, 'compress')
        self.gradient_folder = os.path.join(self.data_folder, 'gradients')
        self.user_db_path = os.path.join(self.data_folder, 'app.db')

    @classmethod
    def from_overrides(cls, overrides: Optional[Dict[str, Any]] = None) -> "Settings":
        kwargs = {}
        if overrides:
            kwargs = {str(k).lower(): v for k, v in overrides.items()}
        elif os.environ.get('DATA_FOLDER'):
            kwargs['data_folder'] = os.environ['DATA_FOLDER']
        for name, (env_name, kind) in _ENV_ALIASES.items():
            if name in kwargs:
                continue
            value = _read_env(env_name, kind)
            if value is not None:
                kwargs[name] = value
        known = {f.name for f in fields(cls)}
        kwargs = {k: v for k, v in kwargs.items() if k in known}
        return cls(**kwargs)

    def init_folders(self) -> None:
        for path in (self.data_folder, self.upload_folder, self.video_folder,
                     self.frame_folder, self.archive_folder, self.task_folder,
                     self.model_folder, self.detect_job_folder,
                     self.compress_folder, self.gradient_folder):
            os.makedirs(path, exist_ok=True)
