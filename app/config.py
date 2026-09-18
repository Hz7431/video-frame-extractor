"""
Application settings.
All paths/limits/algorithm constants live here so the blueprint can be
embedded into an existing Flask system with a single override dict.
"""
import os
from dataclasses import dataclass, fields
from typing import Any, Dict, Optional, Tuple

BASE_DIR = os.path.abspath(os.path.dirname(os.path.dirname(__file__)))


@dataclass
class Settings:
    # Flask
    secret_key: str = os.environ.get('SECRET_KEY', 'dev-secret-key-change-in-production')
    max_content_length: int = 500 * 1024 * 1024  # 500MB

    # Storage root; derived folders are populated in __post_init__
    data_folder: str = os.path.join(BASE_DIR, 'data')
    upload_folder: str = ''
    video_folder: str = ''
    frame_folder: str = ''
    archive_folder: str = ''
    task_folder: str = ''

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
    dedup_threshold: float = 0.95
    # Hue-histogram correlation below which two structurally identical
    # frames still count as distinct (different cuvette solution color).
    color_hist_threshold: float = 0.90
    candidate_floor: int = 120
    candidate_multiplier: int = 10
    candidate_cap: int = 600
    stable_coverage_ratio: float = 0.30
    motion_penalty: float = 0.35

    # Execution
    max_concurrent_tasks: int = 2
    progress_save_interval: float = 1.0

    def __post_init__(self):
        if not self.data_folder:
            self.data_folder = os.environ.get('DATA_FOLDER',
                                              os.path.join(BASE_DIR, 'data'))
        self.upload_folder = os.path.join(self.data_folder, 'uploads')
        self.video_folder = os.path.join(self.data_folder, 'videos')
        self.frame_folder = os.path.join(self.data_folder, 'frames')
        self.archive_folder = os.path.join(self.data_folder, 'archives')
        self.task_folder = os.path.join(self.data_folder, 'tasks')

    @classmethod
    def from_overrides(cls, overrides: Optional[Dict[str, Any]] = None) -> "Settings":
        kwargs = {}
        if overrides:
            kwargs = {str(k).lower(): v for k, v in overrides.items()}
        elif os.environ.get('DATA_FOLDER'):
            kwargs['data_folder'] = os.environ['DATA_FOLDER']
        known = {f.name for f in fields(cls)}
        kwargs = {k: v for k, v in kwargs.items() if k in known}
        return cls(**kwargs)

    def init_folders(self) -> None:
        for path in (self.data_folder, self.upload_folder, self.video_folder,
                     self.frame_folder, self.archive_folder, self.task_folder):
            os.makedirs(path, exist_ok=True)
