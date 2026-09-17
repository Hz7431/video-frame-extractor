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
# thumb.jpg, legacy frame_0001.jpg, the previous
# '<stem>_<MMmSSs>_<NNN>.jpg' naming, and the current
# '<stem>_<S>s<F>帧_第<NNN>张.jpg' naming (stems may contain CJK chars).
FRAME_FILE_RE = re.compile(
    r'^(?:thumb|frame_\d{4}'
    r'|[\w.\-]+_(?:\d{2}h)?\d{2}m\d{2}s_\d{3}'
    r'|[\w.\-]+_\d+s\d+帧_第\d{3}张)\.jpg$',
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


def number_width(max_value: int, minimum: int = 2) -> int:
    """Zero-pad width for a numeric field so that lexical filename
    sorting matches numeric/time order within one export batch.
    """
    return max(minimum, len(str(max(1, int(max_value)))))


def build_frame_filename(stem: str, seq: int, timestamp: float,
                         source_frame: int, seconds_width: int = 2,
                         frame_width: int = 4) -> str:
    """Compose an exported frame name.

    Format: '<video-stem>_<seconds>s<source-frame>帧_第<seq>张.jpg',
    e.g. '比色皿实验_083s2490帧_第007张.jpg' (83rd second, original video
    frame 2490, the 7th extracted image). Seconds and source-frame
    numbers are zero-padded to a width derived from the video duration /
    total frame count, so lexical filename order equals chronological
    order (time-series training friendly); the 第N张 sequence is 1-based
    and three digits.
    """
    secs = max(0, int(float(timestamp)))
    return (f'{safe_video_stem(stem)}'
            f'_{secs:0{seconds_width}d}s{int(source_frame):0{frame_width}d}帧'
            f'_第{int(seq):03d}张.jpg')
