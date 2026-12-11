"""Concentration-gradient figures built from extracted video frames.

The online-detect page can already build a gradient from hand-picked crops
of ONE detect job.  This module covers the other case the lab actually
works with: a batch of videos that were shot at different concentrations
(``7.5.mp4`` / ``20.mp4`` / ``150.mp4`` ...).  One representative cuvette
image is taken from each video, the videos are sorted by concentration
ascending and rendered into a single comparison strip.

Representative image resolution order (``source='auto'``):

1. a stored YOLO crop of the task (already upright, tight box);
2. otherwise the chosen frame is re-detected with the built-in cuvette
   model and the best box is cropped + uprighted on the fly;
3. otherwise the full frame is used as-is.

Every step degrades gracefully: a video that cannot contribute an image is
reported in ``skipped`` instead of failing the whole figure.
"""
import json
import os
import shutil
import tempfile
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import cv2
import numpy as np

from . import orientation as orient
from .concentration import format_concentration, parse_concentration
from .cuvette_detector import expand_box
from .gradient import build_gradient, preview_gradient

SOURCES = ('auto', 'crop', 'detect', 'frame')
PICKS = ('middle', 'first', 'last')
SOURCE_LABELS = {
    'auto': '自动（优先已裁剪图）',
    'crop': '仅用已裁剪图',
    'detect': '重新识别并裁剪',
    'frame': '整帧原图',
}


def task_images(task: Dict[str, Any]) -> Dict[str, List[str]]:
    """Return the frame / crop file names recorded for a task."""
    result = task.get('result') or {}
    frames = (result.get('frames') or {}).get('files') or []
    crops = (result.get('crops') or {}).get('files') or []
    return {
        'frames': [str(f) for f in frames if f],
        'crops': [str(f) for f in crops if f],
    }


def pick_index(count: int, pick: str = 'middle',
               index: Optional[int] = None) -> int:
    """Map a pick keyword (or explicit index) to a valid list index."""
    if count <= 0:
        return 0
    if index is not None:
        try:
            return max(0, min(count - 1, int(index)))
        except (TypeError, ValueError):
            pass
    if pick == 'first':
        return 0
    if pick == 'last':
        return count - 1
    return count // 2


def frame_path(settings, task_id: str, name: str) -> str:
    return os.path.join(settings.frame_folder, task_id,
                        *str(name).replace('\\', '/').split('/'))


def crop_path(settings, task_id: str, name: str) -> str:
    return os.path.join(settings.frame_folder, task_id, 'crops',
                        *str(name).replace('\\', '/').split('/'))


def frame_url(task_id: str, name: str) -> str:
    return f'/api/task/{task_id}/frame/{quote(str(name))}'


def crop_url(task_id: str, name: str) -> str:
    return f'/api/task/{task_id}/crop-file/{quote(str(name))}'


def resolve_stored(task: Dict[str, Any], settings, *, source: str = 'auto',
                   pick: str = 'middle',
                   index: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """Representative image that already exists on disk (no detection)."""
    task_id = task['task_id']
    images = task_images(task)
    if source in ('auto', 'crop') and images['crops']:
        name = images['crops'][pick_index(len(images['crops']), pick, index)]
        path = crop_path(settings, task_id, name)
        if os.path.isfile(path):
            return {'path': path, 'kind': 'crop', 'name': name,
                    'url': crop_url(task_id, name)}
        if source == 'crop':
            return None
    if source in ('auto', 'frame', 'detect') and images['frames']:
        name = images['frames'][pick_index(len(images['frames']), pick, index)]
        path = frame_path(settings, task_id, name)
        if os.path.isfile(path):
            return {'path': path, 'kind': 'frame', 'name': name,
                    'url': frame_url(task_id, name)}
    return None


def _read_bgr(path: str):
    """Decode an image file, tolerating non-ASCII paths.

    ``cv2.imread`` silently returns None for paths containing CJK characters
    (this project lives under ``G:\\训练数据\\...``), which used to make
    "重新识别并裁剪" report "没有可用的图片".
    """
    if not os.path.isfile(path):
        return None
    try:
        with open(path, 'rb') as fh:
            data = fh.read()
    except OSError:
        return None
    if not data:
        return None
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def _box_iou(a, b) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    ua = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    ub = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    return inter / max(1e-6, ua + ub - inter)


#: (task_id, pick, index) -> (frame name, full-cuvette box) so the live
#: preview does not re-run detection on every keystroke.
_FULL_BOX_CACHE: Dict[tuple, Any] = {}
_FULL_BOX_CACHE_MAX = 256

#: task_id + reference aspect -> best stored crop, same reason.
_BEST_CROP_CACHE: Dict[tuple, Any] = {}
_BEST_CROP_CACHE_MAX = 512


def _image_size(path: str):
    """``(width, height)`` from the file header only, or ``None``."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            return im.size
    except Exception:  # noqa: BLE001 - unreadable crop is simply skipped
        return None


def best_stored_crop(task: Dict[str, Any], settings, *,
                     reference_aspect: float, pick: str = 'middle',
                     index: Optional[int] = None,
                     tolerance: float = 1.2) -> Optional[Dict[str, Any]]:
    """Stored crop whose geometry is closest to ``reference_aspect``.

    Tasks extracted before the consensus box went live contain a mix of
    geometries: some frames box the whole cuvette (~215x760, aspect 0.28) and
    some only the liquid (~215x440, aspect 0.48).  "Pick the middle crop" is
    therefore a lottery -- on the user's 11-video batch it landed on a
    liquid-only crop twice, which is exactly what made the gradient strip
    ragged.  Scanning the crop headers and choosing the geometry closest to
    the batch reference fixes that without running the detector at all.
    """
    images = task_images(task)
    crops = images['crops']
    if not crops or not reference_aspect or reference_aspect <= 0:
        return None
    key = (getattr(settings, 'frame_folder', ''), task['task_id'],
           round(float(reference_aspect), 3), pick, index)
    if key in _BEST_CROP_CACHE:
        return _BEST_CROP_CACHE[key]

    mid = pick_index(len(crops), pick, index)
    best = None
    for i, name in enumerate(crops):
        path = crop_path(settings, task['task_id'], name)
        size = _image_size(path)
        if not size or size[1] <= 0:
            continue
        aspect = size[0] / float(size[1])
        # closest geometry wins; ties go to the crop nearest the wanted index
        score = (round(abs(aspect - reference_aspect), 3), abs(i - mid))
        if best is None or score < best[0]:
            best = (score, aspect, i, name, path)
    result = None
    if best is not None and best[1] <= reference_aspect * tolerance:
        _, aspect, i, name, path = best
        result = {'path': path, 'kind': 'crop', 'name': name,
                  'url': crop_url(task['task_id'], name), 'aspect': aspect,
                  'index': i, 'temp': False}
    if len(_BEST_CROP_CACHE) >= _BEST_CROP_CACHE_MAX:
        _BEST_CROP_CACHE.clear()
    _BEST_CROP_CACHE[key] = result
    return result


#: task_id -> measured cuvette bodies of a few stored crops, so the live
#: preview does not re-measure every crop on every keystroke.
_BODY_CAND_CACHE: Dict[tuple, Any] = {}
_BODY_CAND_CACHE_MAX = 256


def body_candidates(task: Dict[str, Any], settings, *,
                    samples: int = 12) -> List[Dict[str, Any]]:
    """Measure the cuvette body in a few stored crops of one task.

    Returns one dict per readable crop (``path``, ``name``, ``url``,
    ``index``, ``aspect``, ``top_gap``, ``cut``); ``aspect`` is body height
    over body width and ``cut`` means the crop stops below the rim, so the
    cuvette in it can never be shown whole.
    """
    from PIL import Image

    from .gradient_body import measure_body

    images = task_images(task)
    crops = images['crops']
    if not crops:
        return []
    task_id = task['task_id']
    key = (getattr(settings, 'frame_folder', ''), task_id, int(samples))
    cached = _BODY_CAND_CACHE.get(key)
    if cached is not None:
        return cached

    n = len(crops)
    samples = max(1, min(int(samples), n))
    idxs = sorted({int(round(i * (n - 1) / max(1, samples - 1)))
                   for i in range(samples)})
    out: List[Dict[str, Any]] = []
    for i in idxs:
        name = crops[i]
        path = crop_path(settings, task_id, name)
        if not os.path.isfile(path):
            continue
        try:
            with Image.open(path) as raw:
                im = raw.convert('RGB')
        except Exception:  # noqa: BLE001 - unreadable crop is simply skipped
            continue
        m = measure_body(im, path)
        if m is None:
            continue
        box = m['box']
        w = max(1, box[2] - box[0])
        h = max(1, box[3] - box[1])
        out.append({'path': path, 'name': name, 'url': crop_url(task_id, name),
                    'index': i, 'aspect': h / float(w),
                    'top_gap': int(box[1]),
                    'cut': bool(m['cut_left'] or m['cut_right'] or m['cut_top']),
                    'estimated': bool(m['cut_left'] or m['cut_right'] or m['cut_top'])})
    if len(_BODY_CAND_CACHE) >= _BODY_CAND_CACHE_MAX:
        _BODY_CAND_CACHE.clear()
    _BODY_CAND_CACHE[key] = out
    return out


def best_body_crop(task: Dict[str, Any], settings, *,
                   reference_aspect: Optional[float] = None,
                   pick: str = 'middle', index: Optional[int] = None,
                   samples: int = 12) -> Optional[Dict[str, Any]]:
    """Stored crop showing a complete cuvette closest to ``reference_aspect``.

    ``reference_aspect`` is the batch's median body aspect (height / width);
    without it the most complete crop wins.  Ties go to the crop nearest the
    wanted index, so an explicit ``index`` still has influence.
    """
    cands = body_candidates(task, settings, samples=samples)
    if not cands:
        return None
    mid = pick_index(len(task_images(task)['crops']), pick, index)
    # a crop that clipped the tube, or whose measurement had to be inferred,
    # is a last resort: the whole point is a panel that shows the whole body
    pool = ([c for c in cands if not c['cut']] or
            [c for c in cands if not c.get('estimated')] or cands)
    if reference_aspect and reference_aspect > 0:
        best = min(pool, key=lambda c: (round(abs(c['aspect'] - reference_aspect), 3),
                                        abs(c['index'] - mid)))
    else:
        best = max(pool, key=lambda c: (round(c['aspect'], 3),
                                        -abs(c['index'] - mid)))
    return {'path': best['path'], 'kind': 'crop', 'name': best['name'],
            'url': best['url'], 'aspect': best['aspect'],
            'index': best['index'], 'temp': False}


def full_cuvette_box(task: Dict[str, Any], settings, detector, *,
                     conf: float, iou: float, pick: str = 'middle',
                     index: Optional[int] = None, samples: int = 9):
    """Stable full-cuvette box for a task, measured on several of its frames.

    The detector's box jitters on a static sample: it keeps the width but the
    top edge wanders, so some frames box the whole cuvette and others only the
    liquid.  "Highest confidence" and "union of the boxes that agree with the
    median" were both measured and both unstable (aspect spread 0.13-0.20 over
    the 11 real videos).  The **tallest** box is the one that contains the
    whole cuvette, and it is stable: aspect 0.27-0.30, spread 0.03, matching
    the crops the extraction pipeline produces.
    """
    images = task_images(task)
    frames = images['frames']
    if not frames or detector is None:
        return None
    key = (getattr(settings, 'frame_folder', ''), task['task_id'],
           pick, index, samples)
    if key in _FULL_BOX_CACHE:
        return _FULL_BOX_CACHE[key]

    n = len(frames)
    mid = pick_index(n, pick, index)
    samples = max(1, min(int(samples), n))
    idxs = sorted({int(round(i * (n - 1) / max(1, samples - 1)))
                   for i in range(samples)})
    boxes = []
    for i in idxs:
        img = _read_bgr(frame_path(settings, task['task_id'], frames[i]))
        if img is None:
            continue
        try:
            dets = detector.detect(img, rotations=(0,), scales=(1.0,),
                                   conf_thres=conf, iou_thres=iou)
        except Exception:  # noqa: BLE001 - never break a figure
            continue
        if not dets:
            continue
        boxes.append((i, max(dets, key=lambda d: d.conf).box))

    result = None
    if boxes:
        i, box = max(boxes, key=lambda t: t[1][3] - t[1][1])
        result = (frames[i],
                  (float(box[0]), float(box[1]), float(box[2]), float(box[3])))
    if len(_FULL_BOX_CACHE) >= _FULL_BOX_CACHE_MAX:
        _FULL_BOX_CACHE.clear()
    _FULL_BOX_CACHE[key] = result
    return result


def detect_and_crop_full(task: Dict[str, Any], settings, detector, *,
                         conf: float, iou: float, margin: float = 0.0,
                         pick: str = 'middle',
                         index: Optional[int] = None,
                         workdir: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Crop the whole cuvette from a frame using the tallest-box rule."""
    found = full_cuvette_box(task, settings, detector, conf=conf, iou=iou,
                             pick=pick, index=index)
    if found is None:
        return None
    name, box = found
    src = frame_path(settings, task['task_id'], name)
    img = _read_bgr(src)
    if img is None:
        return None
    x1, y1, x2, y2 = expand_box(box, img.shape, margin)
    crop = img[y1:y2, x1:x2]
    if crop.size == 0:
        return None
    crop, _applied = orient.rotate_crop(crop, 'auto')
    workdir = workdir or tempfile.mkdtemp(prefix='vfe-grad-')
    os.makedirs(workdir, exist_ok=True)
    out = os.path.join(workdir, f"{task['task_id'][:8]}_full_{os.path.basename(name)}")
    if not cv2.imwrite(out, crop):
        return None
    return {'path': out, 'kind': 'detect', 'name': name, 'temp': True,
            'full': True}


def detect_and_crop(task: Dict[str, Any], settings, detector, *,
                    conf: float, iou: float, margin: float = 0.0,
                    pick: str = 'middle',
                    index: Optional[int] = None,
                    workdir: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Re-detect the cuvette in one frame and write an upright crop.

    Returns ``{'path', 'kind': 'detect', 'name', 'conf'}`` or ``None`` when
    the frame cannot be read or nothing is detected.
    """
    images = task_images(task)
    if not images['frames']:
        return None
    name = images['frames'][pick_index(len(images['frames']), pick, index)]
    src = frame_path(settings, task['task_id'], name)
    img = _read_bgr(src)
    if img is None:
        return None
    dets = detector.detect(img, rotations=(0,), scales=(1.0,),
                           conf_thres=conf, iou_thres=iou)
    if not dets:
        dets = detector.detect(img, rotations=(0, 90, 180, 270),
                               scales=tuple(settings.tta_fallback_scales),
                               conf_thres=conf, iou_thres=iou)
    if not dets:
        return None
    dets.sort(key=lambda d: -d.conf)
    best = dets[0]
    x1, y1, x2, y2 = expand_box(best.box, img.shape, margin)
    crop = img[y1:y2, x1:x2]
    if crop.size == 0:
        return None
    crop, _applied = orient.rotate_crop(crop, 'auto')
    workdir = workdir or tempfile.mkdtemp(prefix='vfe-grad-')
    os.makedirs(workdir, exist_ok=True)
    out = os.path.join(workdir, f"{task['task_id'][:8]}_{os.path.basename(name)}")
    if not cv2.imwrite(out, crop):
        return None
    return {'path': out, 'kind': 'detect', 'name': name,
            'conf': round(float(best.conf), 4), 'temp': True}


def concentration_of(task: Dict[str, Any],
                     override: Any = None) -> Optional[float]:
    """Concentration for a task: explicit override > stored > file name."""
    if override not in (None, ''):
        try:
            return float(override)
        except (TypeError, ValueError):
            return None
    stored = task.get('concentration')
    if stored is not None:
        try:
            return float(stored)
        except (TypeError, ValueError):
            pass
    return parse_concentration(task.get('video_filename') or '')


def label_for(concentration: Optional[float], unit: str) -> str:
    if concentration is None:
        return ''
    text = format_concentration(concentration)
    return f'{text} {unit}'.strip() if unit else text


def build_from_tasks(items: List[Dict[str, Any]], dest_dir: str, *,
                     unit: str = '',
                     extra: Optional[Dict[str, Any]] = None,
                     **options) -> Dict[str, Any]:
    """Render the gradient and attach a ``record.json`` describing it.

    ``items``: ``[{image_path, concentration, label, rotate, task_id,
    video_filename, source, name}]`` — already sorted by the caller.
    """
    meta = build_gradient(items, dest_dir, unit=unit, **options)
    record = {
        'run_id': meta['run_id'],
        'created_at': meta.get('created_at'),
        'unit': meta.get('unit', ''),
        'label_position': meta.get('label_position'),
        'font_size': meta.get('font_size'),
        'background': meta.get('background'),
        'scale': meta.get('scale'),
        'gap': meta.get('gap'),
        'width': meta.get('width'),
        'height': meta.get('height'),
        'items': [
            {
                'task_id': it.get('task_id'),
                'video_filename': it.get('video_filename'),
                'concentration': it.get('concentration'),
                'label': it.get('label'),
                'source': it.get('source'),
                'name': it.get('name'),
            }
            for it in items
        ],
    }
    record.update({k: v for k, v in (extra or {}).items()})
    run_dir = os.path.join(dest_dir, meta['run_id'])
    try:
        with open(os.path.join(run_dir, 'record.json'), 'w',
                  encoding='utf-8') as fh:
            json.dump(record, fh, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return meta


def read_record(run_dir: str) -> Optional[Dict[str, Any]]:
    for name in ('record.json', 'meta.json'):
        path = os.path.join(run_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding='utf-8') as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            if name == 'meta.json':
                data.setdefault('run_id', os.path.basename(run_dir))
            return data
    return None


def list_runs(base_dir: str) -> List[Dict[str, Any]]:
    """Every gradient run under ``base_dir``, newest first."""
    runs: List[Dict[str, Any]] = []
    if not os.path.isdir(base_dir):
        return runs
    for run_id in os.listdir(base_dir):
        run_dir = os.path.join(base_dir, run_id)
        if not os.path.isdir(run_dir):
            continue
        image = os.path.join(run_dir, 'gradient.png')
        if not os.path.isfile(image):
            continue
        record = read_record(run_dir) or {'run_id': run_id}
        record['run_id'] = record.get('run_id') or run_id
        record['url'] = f'/api/gradients/{record["run_id"]}/image'
        record['size_bytes'] = os.path.getsize(image)
        runs.append(record)
    runs.sort(key=lambda r: r.get('created_at') or '', reverse=True)
    return runs


def delete_run(base_dir: str, run_id: str) -> bool:
    run_dir = os.path.join(base_dir, run_id)
    if not os.path.isdir(run_dir):
        return False
    shutil.rmtree(run_dir, ignore_errors=True)
    return True
