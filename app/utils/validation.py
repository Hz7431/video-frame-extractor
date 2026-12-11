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
# Batch ids are client-generated opaque tokens (uuid4 hex / uuid string);
# they only ever end up in JSON records and directory names, never in a
# path built from user input, but they are still validated.
BATCH_ID_RE = re.compile(r'^[A-Za-z0-9_-]{8,64}$')


def validate_batch_id(batch_id: str) -> str:
    if not isinstance(batch_id, str) or not BATCH_ID_RE.match(batch_id):
        raise ValueError(f'Invalid batch id: {batch_id!r}')
    return batch_id
# thumb.jpg, legacy frame_0001.jpg, the previous
# '<stem>_<MMmSSs>_<NNN>.jpg' / '<stem>_<S>s<F>帧_第<NNN>张.jpg' schemes,
# and the current ASCII-only '<stem>_<S>s<F>f_<NNN>.jpg' scheme.
FRAME_FILE_RE = re.compile(
    r'^(?:thumb|frame_\d{4}'
    r'|[\w.\-]+_(?:\d{2}h)?\d{2}m\d{2}s_\d{3}'
    r'|[\w.\-]+_\d+s\d+帧_第\d{3}张'
    r'|[A-Za-z0-9._\-]+_\d+s\d+f_\d{3})\.jpg$',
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
# A single real trailing extension ('.mp4'); greedy group(1) keeps dots
# that are part of the name ('6.5.mp4' -> '6.5').
_REAL_EXT_RE = re.compile(r'^(.*)(\.[A-Za-z0-9]{1,10})$')
# Exported frame filenames must stay ASCII-only (ML pipelines and some
# filesystems/tools do not handle non-ASCII paths well).
_NON_ASCII_RE = re.compile(r'[^A-Za-z0-9._\-\s]')


def safe_video_stem(original: str, fallback: str = 'video') -> str:
    """Turn an uploaded video name into an ASCII-only filesystem-safe
    prefix for exported frame names.

    Illegal Windows characters and whitespace become underscores; all
    other non-ASCII characters (e.g. Chinese names such as '比色皿实验')
    are removed. Dots remaining INSIDE the name (e.g. '6.5.mp4' ->
    '6.5') also become underscores ('6_5'), so labels such as 6 and 6.5
    never share a prefix. The function is idempotent: an already
    sanitised stem ('6_5') is returned unchanged. If nothing remains,
    the fallback is used (the caller passes 'video_<task-id-prefix>' so
    names stay unique across tasks). The result is capped at 60 chars
    and never empty.
    """
    stem = original or ''
    # Replace illegal characters BEFORE basename/splitdrive: otherwise
    # Windows would interpret a leading 'x:' as a drive letter.
    stem = _UNSAFE_NAME_RE.sub('_', stem)
    base = os.path.basename(stem)
    m = _REAL_EXT_RE.match(base)
    if m:
        base = m.group(1)
    stem = _NON_ASCII_RE.sub('', base)
    stem = stem.replace('.', '_')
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
    """Compose an ASCII-only exported frame name.

    Format: '<video-stem>_<seconds>s<source-frame>f_<seq>.jpg',
    e.g. 'cuvette-01_083s2490f_007.jpg' (83rd second, original video
    frame 2490, the 7th extracted image). Seconds and source-frame
    numbers are zero-padded to a width derived from the video duration /
    total frame count, so lexical filename order equals chronological
    order (time-series training friendly); the sequence number is
    1-based and three digits.
    """
    secs = max(0, int(float(timestamp)))
    return (f'{safe_video_stem(stem)}'
            f'_{secs:0{seconds_width}d}s{int(source_frame):0{frame_width}d}f'
            f'_{int(seq):03d}.jpg')
