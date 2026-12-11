"""Concentration-gradient figures built from extracted video frames.

Endpoints (all task-scoped, so every page can reuse them):

* ``GET    /api/gradient/batches``        batches + per-video candidates
* ``POST   /api/gradient/from-tasks``     build one gradient from N videos
* ``GET    /api/gradients``               generated figures (history)
* ``GET    /api/gradients/<run_id>/image``serve the PNG
* ``DELETE /api/gradients/<run_id>``      delete one figure
"""
import logging
import os
import re
import shutil
import tempfile

from flask import abort, jsonify, request, send_file

from . import frame_extractor_bp
from .auth import current_user_id
from .history import _build_groups
from ..extensions import get_extension
from ..services import batch_gradient as bg
from ..services import gradient as gradient_service
from ..services.concentration import (
    format_concentration, normalize_concentration,
)
from ..utils.validation import validate_task_id

_RUN_ID_RE = re.compile(r'^[0-9a-f]{6,32}$')
_MAX_ITEMS = 40

logger = logging.getLogger(__name__)


def _base_dir(ext, uid):
    """Per-user gradient folder (created on demand)."""
    folder = os.path.join(ext.settings.gradient_folder, str(uid or 'local'))
    os.makedirs(folder, exist_ok=True)
    return folder


def _video_payload(task, settings, source='auto', pick='middle'):
    """One row of the batch picker: concentration + representative preview."""
    images = bg.task_images(task)
    concentration = bg.concentration_of(task)
    rep = bg.resolve_stored(task, settings, source=source, pick=pick)
    return {
        'task_id': task['task_id'],
        'video_filename': task.get('video_filename'),
        'status': task.get('status'),
        'concentration': concentration,
        'concentration_label': format_concentration(concentration),
        'concentration_source': task.get('concentration_source'),
        'frames': len(images['frames']),
        'crops': len(images['crops']),
        'has_image': rep is not None,
        'image_url': rep['url'] if rep else None,
        'image_kind': rep['kind'] if rep else None,
        'image_name': rep['name'] if rep else None,
        'thumbnail': bool((task.get('result') or {}).get('thumbnail')),
    }


@frame_extractor_bp.route('/api/gradient/batches', methods=['GET'])
def gradient_batches():
    """Batches (and their videos) that can feed a concentration gradient."""
    ext = get_extension()
    settings = ext.settings
    uid = current_user_id()
    source = (request.args.get('source') or 'auto').strip()
    if source not in bg.SOURCES:
        source = 'auto'
    pick = (request.args.get('pick') or 'middle').strip()
    if pick not in bg.PICKS:
        pick = 'middle'

    tasks = [t for t in ext.task_manager.iter_tasks(user_id=uid)
             if t.get('status') == 'completed']
    groups = _build_groups(tasks)
    payload = []
    for group in groups:
        videos = [_video_payload(t, settings, source=source, pick=pick)
                  for t in _group_tasks(ext, group, uid)]
        usable = [v for v in videos if v['has_image']]
        if not usable:
            continue
        concs = sorted({v['concentration'] for v in usable
                        if v['concentration'] is not None})
        payload.append({
            'group_id': group['group_id'],
            'batch_id': group['batch_id'],
            'name': group['name'],
            'video_count': len(videos),
            'usable_count': len(usable),
            'concentrations': concs,
            'has_concentration': len(concs) >= 2,
            'created_at': group.get('created_at'),
            'completed_at': group.get('completed_at'),
            'videos': videos,
        })
    payload.sort(key=lambda g: (g.get('completed_at') or g.get('created_at') or ''),
                 reverse=True)
    return jsonify({
        'groups': payload,
        'count': len(payload),
        'sources': [{'value': s, 'label': bg.SOURCE_LABELS[s]}
                    for s in bg.SOURCES],
        'picks': list(bg.PICKS),
    })


def _group_tasks(ext, group, uid):
    """Task records behind a history group row (ordered as in the row)."""
    ids = [v['task_id'] for v in group.get('videos') or []]
    tasks = []
    for task_id in ids:
        task = ext.task_manager.get_task(task_id, user_id=uid)
        if task:
            tasks.append(task)
    return tasks


def _figure_options(body, settings):
    """Figure options shared by the final render and the live preview."""
    try:
        gap = int(body.get('gap')) if body.get('gap') is not None else 14
    except (TypeError, ValueError):
        gap = 14
    try:
        font_size = int(body.get('font_size') or 30)
    except (TypeError, ValueError):
        font_size = 30
    try:
        scale = int(body.get('scale') or 2)
    except (TypeError, ValueError):
        scale = 2
    align = str(body.get('align') or 'cuvette').strip().lower()
    if align not in gradient_service.ALIGN_MODES:
        align = 'cuvette'
    liquid_mode = str(body.get('liquid_mode') or 'warm').strip().lower()
    if liquid_mode not in gradient_service.LIQUID_MODES:
        liquid_mode = 'warm'
    try:
        cell_aspect = float(body.get('cell_aspect')) \
            if body.get('cell_aspect') else None
    except (TypeError, ValueError):
        cell_aspect = None
    # 液面对齐：默认开启。它只移动画面里的液面位置（不改颜色、不改液柱粗细），
    # 让每个面板的液面落在同一条线上；关掉就是原始装液高度。
    surface_raw = body.get('surface')
    surface_align = True if surface_raw is None else bool(surface_raw)
    return {
        'label_position': str(body.get('label_position') or 'below'),
        'font_size': font_size,
        'background': str(body.get('background') or 'black'),
        'scale': scale,
        'gap': gap,
        'label_offset_x': int(body.get('label_offset_x') or 0),
        'label_offset_y': int(body.get('label_offset_y') or 0),
        'align': align,
        'liquid_mode': liquid_mode,
        'cell_aspect': cell_aspect,
        'surface_align': surface_align,
    }


def _resolve_items(ext, uid, body, raw_items):
    """Turn ``[{task_id, concentration, source, pick, index, rotate}]`` into
    renderable items.  Returns ``(items, skipped, detector, workdir, error)``
    where ``error`` is a ``(payload, status)`` pair when the request is bad.
    """
    settings = ext.settings
    unit = str(body.get('unit') or '').strip()[:16]
    workdir = None
    items = []
    skipped = []
    detector = None
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        task_id = str(raw.get('task_id') or '').strip()
        try:
            validate_task_id(task_id)
        except ValueError:
            return None, None, None, None, (
                {'error': '任务编号格式不正确'}, 400)
        task = ext.task_manager.get_task(task_id, user_id=uid)
        if not task:
            return None, None, None, None, (
                {'error': '任务不存在或无权访问'}, 404)
        if task.get('status') != 'completed':
            skipped.append({'task_id': task_id,
                            'reason': '任务未完成'})
            continue

        concentration = bg.concentration_of(task, raw.get('concentration'))
        if concentration is None:
            skipped.append({'task_id': task_id,
                            'video_filename': task.get('video_filename'),
                            'reason': '缺少浓度，请在列表中填写'})
            continue

        source = str(raw.get('source') or 'auto').strip()
        if source not in bg.SOURCES:
            source = 'auto'
        pick = str(raw.get('pick') or 'middle').strip()
        if pick not in bg.PICKS:
            pick = 'middle'
        index = raw.get('index')

        rep = None
        if source in ('auto', 'crop', 'frame'):
            rep = bg.resolve_stored(task, settings, source=source,
                                    pick=pick, index=index)
        if rep is None and source in ('auto', 'detect'):
            if detector is None:
                try:
                    rec = ext.registry.get_default()
                    detector = ext.registry.detector(rec['id'])
                except Exception as exc:  # pragma: no cover - env issue
                    skipped.append({'task_id': task_id,
                                    'reason': f'识别模型不可用：{exc}'})
                    continue
            if workdir is None:
                workdir = tempfile.mkdtemp(prefix='vfe-grad-')
            rep = bg.detect_and_crop(
                task, settings, detector,
                conf=float(body.get('conf') or settings.crop_conf_threshold),
                iou=float(body.get('iou') or settings.crop_iou_threshold),
                margin=float(body.get('margin') or 0.0),
                pick=pick, index=index, workdir=workdir)
        if rep is None:
            skipped.append({'task_id': task_id,
                            'video_filename': task.get('video_filename'),
                            'reason': '没有可用的图片'})
            continue

        items.append({
            'image_path': rep['path'],
            'concentration': concentration,
            'label': bg.label_for(concentration, unit),
            'rotate': str(raw.get('rotate') or
                          ('none' if rep['kind'] == 'crop' else 'auto')),
            'task_id': task_id,
            'video_filename': task.get('video_filename'),
            'source': rep['kind'],
            'name': rep.get('name'),
        })

    items.sort(key=lambda it: (it['concentration'],
                               it.get('video_filename') or ''))
    return items, skipped, detector, workdir, None


def _align_body_panels(ext, body, items, workdir=None):
    """Give every panel a complete cuvette with the same proportions.

    The renderer can only line up what a panel contains: a crop that stops
    below the rim can never show a whole cuvette, and a tall cuvette next to
    a short one always looks ragged.  So before rendering, every stored-crop
    panel is swapped for the crop of the same video whose *measured cuvette
    body* is complete (the body does not touch the top edge of the crop) and
    whose proportions are closest to the batch median.

    Panels that were re-detected (``source='detect'``) or that come from a
    full frame are left alone, and an explicit ``index`` in the request wins
    over automatic selection.

    Returns ``(items, upgraded, workdir)``; ``workdir`` must stay alive until
    the figure has been rendered, so the caller owns its cleanup.
    """
    if body.get('index') is not None:
        return items, [], workdir
    settings = ext.settings
    tasks = {}
    for it in items:
        if it.get('source') != 'crop':
            continue
        task = ext.task_manager.get_task(it['task_id'],
                                        user_id=current_user_id())
        if task:
            tasks[it['task_id']] = task
    if not tasks:
        return items, [], workdir

    measured = {tid: bg.body_candidates(task, settings)
                for tid, task in tasks.items()}
    aspects = sorted(c['aspect'] for cs in measured.values()
                     for c in cs if not c['cut'])
    if not aspects:
        aspects = sorted(c['aspect'] for cs in measured.values() for c in cs)
    if not aspects:
        return items, [], workdir
    reference = aspects[len(aspects) // 2]

    upgraded = []
    for it in items:
        task = tasks.get(it['task_id'])
        if task is None:
            continue
        rep = bg.best_body_crop(task, settings, reference_aspect=reference)
        if rep is None or rep['path'] == it['image_path']:
            continue
        it['image_path'] = rep['path']
        it['source'] = 'crop'
        it['name'] = rep.get('name')
        it['rotate'] = 'none'
        upgraded.append({'task_id': it['task_id'],
                         'video_filename': it.get('video_filename'),
                         'reason': '已改用同一视频中框到整支比色皿的裁剪图'})
    return items, upgraded, workdir


@frame_extractor_bp.route('/api/gradient/from-tasks', methods=['POST'])
def gradient_from_tasks():
    """Build one concentration-gradient figure from several videos.

    Body: ``items`` ``[{task_id, concentration?, source?, pick?, index?,
    rotate?}]`` plus the usual figure options (``unit``, ``label_position``,
    ``font_size``, ``background``, ``scale``, ``gap``, ``label_offset_x``,
    ``label_offset_y``, ``align``, ``cell_aspect``) and an optional ``name``.
    """
    ext = get_extension()
    uid = current_user_id()
    body = request.get_json(silent=True, force=True) or {}
    raw_items = body.get('items') or []
    if not isinstance(raw_items, list) or len(raw_items) < 2:
        return jsonify({'error': '至少需要 2 个不同浓度的视频'}), 400
    if len(raw_items) > _MAX_ITEMS:
        return jsonify({'error': f'一次最多 { _MAX_ITEMS } 个视频'}), 400

    unit = str(body.get('unit') or '').strip()[:16]
    workdir = None
    items = []
    skipped = []
    detector = None
    try:
        items, skipped, detector, workdir, error = _resolve_items(
            ext, uid, body, raw_items)
        if error is not None:
            return jsonify(error[0]), error[1]

        if len(items) < 2:
            reason = '；'.join(f"{s.get('video_filename') or s['task_id']}："
                               f"{s['reason']}" for s in skipped) or '无可用图片'
            return jsonify({'error': f'可用于生成梯度图的视频不足 2 个（{reason}）',
                            'skipped': skipped}), 400

        dest = _base_dir(ext, uid)
        options = _figure_options(body, ext.settings)
        items, upgraded, workdir = _align_body_panels(ext, body, items, workdir)
        try:
            meta = bg.build_from_tasks(
                items, dest, unit=unit,
                extra={'name': str(body.get('name') or '').strip()[:120],
                       'batch_id': body.get('batch_id') or None,
                       'skipped': skipped,
                       'user_id': str(uid or 'local')},
                **options)
        except (TypeError, ValueError) as exc:
            return jsonify({'error': f'参数错误：{exc}'}), 400
        except RuntimeError as exc:
            return jsonify({'error': str(exc)}), 400
    finally:
        if workdir and os.path.isdir(workdir):
            shutil.rmtree(workdir, ignore_errors=True)

    meta['url'] = f"/api/gradients/{meta['run_id']}/image"
    meta['skipped'] = skipped
    meta['upgraded'] = upgraded
    meta['record'] = [
        {'task_id': it['task_id'], 'video_filename': it['video_filename'],
         'concentration': it['concentration'], 'label': it['label'],
         'source': it['source']}
        for it in items
    ]
    return jsonify({'success': True, **meta}), 201


@frame_extractor_bp.route('/api/gradient/preview', methods=['POST'])
def gradient_preview():
    """Render the figure without saving it, for the live preview.

    Same body as ``/api/gradient/from-tasks``.  Returns a ``data:`` URL, so
    nothing is written to disk and no history entry is created.
    """
    ext = get_extension()
    uid = current_user_id()
    body = request.get_json(silent=True, force=True) or {}
    raw_items = body.get('items') or []
    if not isinstance(raw_items, list) or len(raw_items) < 2:
        return jsonify({'error': '至少需要 2 个不同浓度的视频'}), 400
    if len(raw_items) > _MAX_ITEMS:
        return jsonify({'error': f'一次最多 { _MAX_ITEMS } 个视频'}), 400

    workdir = None
    try:
        items, skipped, detector, workdir, error = _resolve_items(
            ext, uid, body, raw_items)
        if error is not None:
            return jsonify(error[0]), error[1]
        if len(items) < 2:
            reason = '；'.join(f"{s.get('video_filename') or s['task_id']}："
                               f"{s['reason']}" for s in skipped) or '无可用图片'
            return jsonify({'error': f'可用于生成梯度图的视频不足 2 个（{reason}）',
                            'skipped': skipped}), 400

        options = _figure_options(body, ext.settings)
        items, upgraded, workdir = _align_body_panels(ext, body, items, workdir)
        options['scale'] = 1          # preview: same layout, half the pixels
        try:
            meta = bg.preview_gradient(items, max_width=1400, **options)
        except (TypeError, ValueError) as exc:
            return jsonify({'error': f'参数错误：{exc}'}), 400
        except RuntimeError as exc:
            return jsonify({'error': str(exc)}), 400
    finally:
        if workdir and os.path.isdir(workdir):
            shutil.rmtree(workdir, ignore_errors=True)

    resp = jsonify({'success': True, **meta, 'skipped': skipped,
                    'upgraded': upgraded})
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@frame_extractor_bp.route('/api/gradients', methods=['GET'])
def list_gradients():
    ext = get_extension()
    uid = current_user_id()
    runs = bg.list_runs(_base_dir(ext, uid))
    batch_id = (request.args.get('batch_id') or '').strip()
    if batch_id:
        runs = [r for r in runs if r.get('batch_id') == batch_id]
    return jsonify({'gradients': runs, 'count': len(runs)})


@frame_extractor_bp.route('/api/gradients/<run_id>/image', methods=['GET'])
def gradient_image(run_id):
    if not _RUN_ID_RE.match(run_id or ''):
        abort(400)
    ext = get_extension()
    path = os.path.join(_base_dir(ext, current_user_id()), run_id,
                        'gradient.png')
    if not os.path.isfile(path):
        abort(404)
    return send_file(path, mimetype='image/png', conditional=True)


@frame_extractor_bp.route('/api/gradients/<run_id>', methods=['DELETE'])
def delete_gradient(run_id):
    if not _RUN_ID_RE.match(run_id or ''):
        abort(400)
    ext = get_extension()
    if not bg.delete_run(_base_dir(ext, current_user_id()), run_id):
        return jsonify({'error': '该梯度图不存在'}), 404
    return jsonify({'success': True})


@frame_extractor_bp.route('/api/task/<task_id>/concentration',
                          methods=['POST'])
def set_task_concentration(task_id):
    """Shortcut used by the gradient picker to persist a manual value."""
    ext = get_extension()
    try:
        validate_task_id(task_id)
    except ValueError:
        abort(400)
    task = ext.task_manager.get_task(task_id, user_id=current_user_id())
    if not task:
        abort(404)
    body = request.get_json(silent=True, force=True) or {}
    try:
        value = normalize_concentration(body.get('concentration'))
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    ext.task_manager.set_concentration(task_id, value, source='manual')
    return jsonify({'success': True, 'concentration': value,
                    'label': format_concentration(value)})
