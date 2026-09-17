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
# thumb.jpg, legacy frame_0001.jpg, and the new
# '<video-stem>_<MMmSSs>_<NNN>.jpg' naming (stem may contain CJK chars).
FRAME_FILE_RE = re.compile(
    r'^(?:thumb|frame_\d{4}|[\w.\-]+_(?:\d{2}h)?\d{2}m\d{2}s_\d{3})\.jpg$',
    re.UNICODE,
)


def validate_task_id(task_id: str) -> str:
    if not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
        raise ValueError(f'Invalid task id: {task_id!r}')
    return task_id


def validate_frame_filename(name: str) -> str:
    if not isinstance(name, str) or '..' in name \
            or '/' in name or '\\' in name or not FRAME_FILE_RE.match(name):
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


# Characters that are illegal in Windows filenames or used as path
# separators on any supported platform.
_UNSAFE_NAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_WHITESPACE_RE = re.compile(r'\s+')
_DUPLICATE_UNDERSCORE_RE = re.compile(r'_+')


def safe_video_stem(original: str, fallback: str = 'video') -> str:
    """Turn an uploaded video name into a filesystem-safe prefix.

    Unlike secure_filename(), non-ASCII characters (e.g. Chinese names
    such as '比色皿实验') are preserved. Illegal Windows characters,
    path separators and whitespace are replaced with underscores.
    The result is capped at 60 characters and never empty.
    """
    stem = original or ''
    # Replace illegal characters BEFORE basename/splitdrive: otherwise
    # Windows would interpret a leading 'x:' as a drive letter.
    stem = _UNSAFE_NAME_RE.sub('_', stem)
    stem = os.path.splitext(os.path.basename(stem))[0]
    stem = _WHITESPACE_RE.sub('_', stem.strip())
    stem = _DUPLICATE_UNDERSCORE_RE.sub('_', stem).strip('._ -')
    return stem[:60] or fallback


def frame_timestamp_label(seconds: float) -> str:
    """Format a frame position inside the video as a filesystem-safe
    label: 'MMmSSs', prefixed with 'HHh' for videos longer than an hour
    (colons are illegal in Windows filenames).
    """
    total = max(0, int(float(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f'{hours:02d}h{minutes:02d}m{secs:02d}s'
    return f'{minutes:02d}m{secs:02d}s'


def build_frame_filename(stem: str, seq: int, timestamp: float) -> str:
    """Compose an exported frame name: '<video-stem>_<timestamp>_<seq>.jpg'

    e.g. '比色皿实验_01m23s_007.jpg'. The sequence number is 1-based and
    zero-padded to three digits.
    """
    return f'{safe_video_stem(stem)}_{frame_timestamp_label(timestamp)}_{seq:03d}.jpg'
