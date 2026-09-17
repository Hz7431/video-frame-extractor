"""
Hard validation for all externally supplied identifiers.
Anything coming from a URL path or upload field passes through here
before touching the filesystem.
"""
import re
import os
from typing import Any

from werkzeug.utils import secure_filename

from ..config import Settings

TASK_ID_RE = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
)
FRAME_FILE_RE = re.compile(r'^(frame_\d{4}|thumb)\.jpg$')


def validate_task_id(task_id: str) -> str:
    if not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
        raise ValueError(f'Invalid task id: {task_id!r}')
    return task_id


def validate_frame_filename(name: str) -> str:
    if not isinstance(name, str) or not FRAME_FILE_RE.match(name):
        raise ValueError(f'Invalid frame filename: {name!r}')
    return name


def clamp_frame_count(value: Any, settings: Settings) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return settings.default_frame_count
    return max(settings.min_frames, min(settings.max_frames, n))


_EXT_RE = re.compile(r'\.([A-Za-z0-9]{1,10})$')


def safe_source_filename(original: str, fallback: str = 'video') -> str:
    """Return '<safe-stem>.<ext>'; never empty, never traversing.

    secure_filename() strips non-ASCII characters, so the original
    extension is captured first (via regex, not splitext: a stem of
    only dots is not an extension on Windows) and re-attached when the
    sanitised stem loses it (e.g. '比色皿实验.mp4' -> 'mp4.mp4').
    """
    original = original or ''
    m = _EXT_RE.search(original)
    orig_ext = ('.' + m.group(1).lower()) if m else ''
    cleaned = secure_filename(original)
    stem, ext = os.path.splitext(cleaned)
    ext = ext.lower()
    if not ext:
        ext = orig_ext
    if not stem:
        stem = fallback
    return f'{stem}{ext}'
