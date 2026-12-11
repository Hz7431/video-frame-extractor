"""History: filterable task list, details, batch ops, CSV exports."""
import csv
import io
import os
import shutil
import uuid
from typing import List

from flask import render_template, jsonify, abort, request, Response

from . import frame_extractor_bp
from .auth import auth_enabled, current_user_id, owned_task_or_404
from ..extensions import get_extension
from ..services.concentration import normalize_concentration, parse_concentration
from ..services.task_manager import TERMINAL_STATUSES
from ..utils.validation import validate_batch_id, validate_task_id

_PAGE_SIZE = 12


def _has_source_video(task_id: str) -> bool:
    """True when the uploaded video of a task is still on disk."""
    try:
        return get_extension().task_manager.source_video_path(task_id) is not None
    except Exception:  # noqa: BLE001 - never break the list over a probe
        return False


def _task_summary(t) -> dict:
    result = t.get('result') or {}
    frames = result.get('frames') or {}
    crops = result.get('crops') or {}
    # Legacy records (uploaded before concentrations existed) still show the
    # value parsed from their file name, so the batch row and the gradient
    # picker agree.
    concentration = t.get('concentration')
    concentration_source = t.get('concentration_source')
    if concentration is None:
        parsed = parse_concentration(t.get('video_filename') or '')
        if parsed is not None:
            concentration = parsed
            concentration_source = 'filename'
    # A failed / cancelled task can be re-run without uploading again as
    # long as its source video is still on disk.
    can_retry = (t.get('status') in ('failed', 'cancelled')
                 and _has_source_video(t['task_id']))
    return {
        'task_id': t['task_id'],
        'video_filename': t['video_filename'],
        'frame_count_requested': t['frame_count'],
        'frame_count_extracted': frames.get('count', 0),
        'status': t['status'],
        'error': t.get('error'),
        'note': t.get('note', ''),
        'created_at': t['created_at'],
        'completed_at': t.get('completed_at'),
        'archive_size_mb': (result.get('archive') or {}).get('size_mb', 0),
        'video_info': result.get('video_info', {}),
        'has_thumbnail': bool(result.get('thumbnail')),
        'selection_mode': result.get('selection_mode'),
        'crop_stats': crops.get('stats'),
        'crop_count': crops.get('count', 0),
        # --- batch (one user action = one row in the history list) ---
        'batch_id': t.get('batch_id') or None,
        'batch_index': t.get('batch_index'),
        'batch_size': t.get('batch_size'),
        'batch_name': t.get('batch_name') or '',
        # --- concentration (drives the concentration-gradient figure) ---
        'concentration': concentration,
        'concentration_source': concentration_source,
        # --- retry (no re-upload when the source video survived) ---
        'interrupted': bool(t.get('interrupted')),
        'can_retry': can_retry,
        'retry_count': int(t.get('retry_count') or 0),
        # live state, useful while a batch is still running
        'progress': t.get('progress', 0),
        'message': t.get('message', ''),
    }


def _group_key(task: dict) -> str:
    """Grouping key: the upload batch, or the task itself when ungrouped."""
    return task.get('batch_id') or f'single:{task["task_id"]}'


def _build_groups(tasks: List[dict]) -> List[dict]:
    """Collapse tasks into batch rows, newest batch first.

    A task without ``batch_id`` becomes its own one-video batch, so old
    single-video uploads keep rendering exactly as before.
    """
    groups = {}
    order = []
    for task in tasks:
        key = _group_key(task)
        group = groups.get(key)
        if group is None:
            group = {
                'group_id': key,
                'batch_id': task.get('batch_id') or None,
                'name': task.get('batch_name') or '',
                'videos': [],
                'video_count': 0,
                'completed': 0,
                'failed': 0,
                'cancelled': 0,
                'running': 0,
                'frames_requested': 0,
                'frames_extracted': 0,
                'crops': 0,
                'size_mb': 0.0,
                'created_at': task.get('created_at'),
                'completed_at': task.get('completed_at'),
                'status': 'pending',
            }
            groups[key] = group
            order.append(key)
        summary = _task_summary(task)
        group['videos'].append(summary)
        group['video_count'] += 1
        status = task.get('status')
        if status == 'completed':
            group['completed'] += 1
        elif status == 'failed':
            group['failed'] += 1
        elif status == 'cancelled':
            group['cancelled'] += 1
        else:
            group['running'] += 1
        group['frames_requested'] += int(task.get('frame_count') or 0)
        result = task.get('result') or {}
        group['frames_extracted'] += (result.get('frames') or {}).get('count', 0)
        group['crops'] += (result.get('crops') or {}).get('count', 0)
        group['size_mb'] += (result.get('archive') or {}).get('size_mb', 0) or 0
        # newest activity wins for sorting / display
        if (task.get('created_at') or '') > (group['created_at'] or ''):
            group['created_at'] = task.get('created_at')
        if (task.get('completed_at') or '') > (group['completed_at'] or ''):
            group['completed_at'] = task.get('completed_at')
        if not group['name'] and task.get('batch_name'):
            group['name'] = task.get('batch_name')

    for group in groups.values():
        # inside a batch, keep the upload order (batch_index) first
        group['videos'].sort(key=lambda v: (v.get('batch_index') or 0,
                                            v.get('video_filename') or ''))
        group['size_mb'] = round(group['size_mb'], 2)
        if group['failed'] and group['completed'] == 0 and not group['running']:
            group['status'] = 'failed'
        elif group['running']:
            group['status'] = 'running'
        elif group['completed'] == group['video_count']:
            group['status'] = 'completed'
        elif group['cancelled'] == group['video_count']:
            group['status'] = 'cancelled'
        else:
            group['status'] = 'partial'
        if not group['name']:
            first = group['videos'][0]['video_filename'] if group['videos'] else ''
            group['name'] = (first if group['video_count'] == 1
                             else f'{first} 等 {group["video_count"]} 个视频')
        # representative thumbnail: first completed video that has one
        thumb = None
        for video in group['videos']:
            if video.get('has_thumbnail') and video['status'] == 'completed':
                thumb = video['task_id']
                break
        group['thumbnail_task_id'] = thumb
        # concentrations present in this batch (sorted, de-duplicated)
        concs = sorted({v['concentration'] for v in group['videos']
                        if v.get('concentration') is not None})
        group['concentrations'] = concs
        group['has_concentration'] = bool(concs)
        group['retryable'] = sum(1 for v in group['videos']
                                 if v.get('can_retry'))

    result = [groups[key] for key in order]
    result.sort(key=lambda g: (g.get('completed_at') or g.get('created_at') or ''),
                reverse=True)
    return result


def _filters(request) -> dict:
    return {
        'q': (request.args.get('q') or '').strip() or None,
        'status': (request.args.get('status') or '').strip() or None,
        'date_from': (request.args.get('date_from') or '').strip() or None,
        'date_to': (request.args.get('date_to') or '').strip() or None,
    }


@frame_extractor_bp.route('/history')
def history_page():
    return render_template('history.html')


@frame_extractor_bp.route('/api/history', methods=['GET'])
def get_history():
    ext = get_extension()
    try:
        limit = min(max(1, int(request.args.get('limit', _PAGE_SIZE))), 100)
        offset = max(0, int(request.args.get('offset', 0)))
    except (TypeError, ValueError):
        limit, offset = _PAGE_SIZE, 0
    uid = current_user_id()
    page, total = ext.task_manager.query_tasks(limit=limit, offset=offset,
                                               user_id=uid,
                                               **_filters(request))
    tasks = [_task_summary(t) for t in page]

    # Overall stats across the *filtered* set (used for the overview bar).
    all_matching, _ = ext.task_manager.query_tasks(limit=0, offset=0,
                                                   user_id=uid,
                                                   **_filters(request))
    stats = {
        'total': total,
        'completed': 0,
        'failed': 0,
        'cancelled': 0,
        'frames_extracted': 0,
        'size_mb': 0.0,
        'crops': 0,
    }
    for t in all_matching:
        key = t['status']
        if key in stats:
            stats[key] += 1
        result = t.get('result') or {}
        stats['frames_extracted'] += (result.get('frames') or {}).get('count', 0)
        stats['size_mb'] += (result.get('archive') or {}).get('size_mb', 0)
        stats['crops'] += (result.get('crops') or {}).get('count', 0)
    stats['size_mb'] = round(stats['size_mb'], 2)

    # Batch rows: the history page shows ONE row per upload batch and
    # drills down into the individual videos.  ``tasks`` keeps its
    # original task-level meaning for API compatibility.
    all_groups = _build_groups(all_matching)
    group_page = all_groups[offset:offset + limit]

    return jsonify({'tasks': tasks, 'count': len(tasks), 'total': total,
                    'stats': stats,
                    'groups': group_page,
                    'group_count': len(group_page),
                    'group_total': len(all_groups)})


@frame_extractor_bp.route('/api/batch/<batch_id>', methods=['GET'])
def batch_detail(batch_id):
    """Members of one upload batch (used by every page that drills down)."""
    ext = get_extension()
    try:
        validate_batch_id(batch_id)
    except ValueError:
        abort(400)
    uid = current_user_id()
    members = ext.task_manager.batch_members(batch_id, user_id=uid)
    if not members:
        abort(404)
    group = _build_groups(members)[0]
    group['batch_id'] = batch_id
    return jsonify(group)


@frame_extractor_bp.route('/api/batch/group', methods=['POST'])
def batch_group():
    """Retro-actively merge existing tasks into one batch row."""
    ext = get_extension()
    body = request.get_json(silent=True, force=True) or {}
    ids = [str(i) for i in (body.get('task_ids') or []) if str(i).strip()]
    if len(ids) < 2:
        return jsonify({'error': '请至少选择两个任务'}), 400
    uid = current_user_id()
    owned = []
    for tid in ids[:200]:
        try:
            validate_task_id(tid)
        except ValueError:
            continue
        if ext.task_manager.get_task(tid, user_id=uid):
            owned.append(tid)
    if len(owned) < 2:
        return jsonify({'error': '可用的任务不足两个'}), 400
    batch_id = (body.get('batch_id') or '').strip() or uuid.uuid4().hex
    try:
        validate_batch_id(batch_id)
    except ValueError:
        return jsonify({'error': '批次编号格式不正确'}), 400
    name = (body.get('name') or '').strip()[:120]
    updated = ext.task_manager.group_tasks(owned, batch_id, name)
    return jsonify({'success': True, 'batch_id': batch_id,
                    'grouped': updated, 'name': name})


@frame_extractor_bp.route('/api/batch/ungroup', methods=['POST'])
def batch_ungroup():
    """Split a batch back into single-video rows."""
    ext = get_extension()
    body = request.get_json(silent=True, force=True) or {}
    ids = [str(i) for i in (body.get('task_ids') or []) if str(i).strip()]
    if not ids:
        return jsonify({'error': '未选择任务'}), 400
    uid = current_user_id()
    owned = [tid for tid in ids[:200]
             if ext.task_manager.get_task(tid, user_id=uid)]
    updated = ext.task_manager.ungroup_tasks(owned)
    return jsonify({'success': True, 'ungrouped': updated})


@frame_extractor_bp.route('/api/task/<task_id>/details', methods=['GET'])
def task_details(task_id):
    _ext, task = owned_task_or_404(task_id)
    return jsonify(task)


def _retry_one(ext, task, uid):
    """Re-run one terminal task from its stored video.

    Returns ``(ok, message)``; ``ok`` is False with a user-facing reason
    when the task cannot be retried (still running, video gone, ...).
    """
    task_id = task['task_id']
    if task.get('status') not in ('failed', 'cancelled'):
        return False, '只有失败或已取消的任务可以重新处理'
    source = ext.task_manager.source_video_path(task_id)
    if source is None:
        return False, '源视频已不存在，请重新上传'
    params = task.get('params') or {}
    frame_count = int(params.get('frame_count') or task.get('frame_count') or 0)
    if frame_count <= 0:
        frame_count = int(task.get('frame_count') or 20)
    smart = bool(params.get('smart', True))
    crop_options = params.get('crop_options')
    if not ext.task_manager.reset_for_retry(task_id):
        return False, '任务状态已变化，请刷新后重试'
    try:
        ext.processor.start_processing(task_id, source, frame_count, smart,
                                       crop_options, source_is_stored=True)
    except Exception as exc:  # noqa: BLE001 - report, never 500
        ext.task_manager.fail_task(task_id, f'无法启动处理：{exc}')
        return False, '服务繁忙，请稍后重试'
    return True, '已重新开始处理'


@frame_extractor_bp.route('/api/task/<task_id>/retry', methods=['POST'])
def retry_task(task_id):
    """Re-run a failed / cancelled task without uploading the video again."""
    ext, task = owned_task_or_404(task_id)
    ok, message = _retry_one(ext, task, current_user_id())
    if not ok:
        return jsonify({'error': message}), 400
    return jsonify({'success': True, 'task_id': task_id, 'message': message})


@frame_extractor_bp.route('/api/batch/<batch_id>/retry', methods=['POST'])
def retry_batch(batch_id):
    """Re-run every failed / cancelled video of one batch."""
    ext = get_extension()
    try:
        validate_batch_id(batch_id)
    except ValueError:
        abort(400)
    uid = current_user_id()
    members = ext.task_manager.batch_members(batch_id, user_id=uid)
    if not members:
        abort(404)
    retried, skipped = 0, []
    for task in members:
        if task.get('status') not in ('failed', 'cancelled'):
            continue
        ok, message = _retry_one(ext, task, uid)
        if ok:
            retried += 1
        else:
            skipped.append({'task_id': task['task_id'],
                            'video_filename': task.get('video_filename'),
                            'reason': message})
    if not retried and not skipped:
        return jsonify({'error': '该批次没有需要重新处理的视频'}), 400
    return jsonify({'success': True, 'batch_id': batch_id,
                    'retried': retried, 'skipped': skipped})


def _interrupted_tasks(ext, uid):
    """Interrupted tasks of this user that can still be resumed.

    ``interrupted`` is set by the crash-recovery pass when the server was
    restarted while a task was running; ``interrupted_ack`` records that
    the user already postponed it, so the startup prompt stays quiet.
    """
    rows = []
    for task in ext.task_manager.iter_tasks(user_id=uid):
        if not task.get('interrupted') or task.get('interrupted_ack'):
            continue
        if task.get('status') not in ('failed', 'cancelled'):
            continue
        if ext.task_manager.source_video_path(task['task_id']) is None:
            continue
        rows.append(_task_summary(task))
    rows.sort(key=lambda r: (r.get('batch_name') or '', r.get('batch_index')
                             or 0, r.get('video_filename') or ''))
    return rows


@frame_extractor_bp.route('/api/tasks/interrupted', methods=['GET'])
def list_interrupted():
    """Unfinished work left over from a previous run (startup prompt)."""
    ext = get_extension()
    rows = _interrupted_tasks(ext, current_user_id())
    return jsonify({
        'count': len(rows),
        'tasks': rows,
        'batch_ids': sorted({r['batch_id'] for r in rows if r.get('batch_id')}),
    })


@frame_extractor_bp.route('/api/tasks/interrupted/retry', methods=['POST'])
def retry_interrupted():
    """Resume every interrupted task (or only the ids in the request body)."""
    ext = get_extension()
    uid = current_user_id()
    body = request.get_json(silent=True, force=True) or {}
    wanted = [str(i) for i in (body.get('ids') or []) if str(i).strip()]
    rows = _interrupted_tasks(ext, uid)
    if wanted:
        keep = set(wanted)
        rows = [r for r in rows if r['task_id'] in keep]
    if not rows:
        return jsonify({'error': '没有可以继续处理的未完成任务'}), 400
    retried, skipped = 0, []
    for row in rows:
        task = ext.task_manager.get_task(row['task_id'])
        if not task:
            continue
        ok, message = _retry_one(ext, task, uid)
        if ok:
            retried += 1
        else:
            skipped.append({'task_id': row['task_id'],
                            'video_filename': row.get('video_filename'),
                            'reason': message})
    if not retried:
        return jsonify({'error': '无法继续处理未完成的任务',
                        'skipped': skipped}), 400
    return jsonify({'success': True, 'retried': retried, 'skipped': skipped})


@frame_extractor_bp.route('/api/tasks/interrupted/dismiss', methods=['POST'])
def dismiss_interrupted():
    """Hide the prompt for now; the tasks stay retryable from the history."""
    ext = get_extension()
    uid = current_user_id()
    body = request.get_json(silent=True, force=True) or {}
    ids = [str(i) for i in (body.get('ids') or []) if str(i).strip()]
    if not ids:
        ids = [r['task_id'] for r in _interrupted_tasks(ext, uid)]
    owned = [i for i in ids
             if ext.task_manager.get_task(i, user_id=uid) is not None]
    return jsonify({'success': True,
                    'dismissed': ext.task_manager.ack_interrupted(owned)})


@frame_extractor_bp.route('/api/task/<task_id>', methods=['PATCH'])
def update_task_note(task_id):
    """Patch the free-form note and/or the manual concentration override."""
    ext, _task = owned_task_or_404(task_id)
    body = request.get_json(silent=True, force=True) or {}
    has_note = 'note' in body
    has_conc = 'concentration' in body
    if not has_note and not has_conc:
        return jsonify({'error': '缺少 note 或 concentration 字段'}), 400

    payload = {'success': True}
    if has_note:
        note = str(body.get('note') or '')
        ext.task_manager.update_note(task_id, note)
        payload['note'] = note.strip()[:500]
    if has_conc:
        try:
            value = normalize_concentration(body.get('concentration'))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        ext.task_manager.set_concentration(task_id, value, source='manual')
        payload['concentration'] = value
        payload['concentration_source'] = None if value is None else 'manual'
    return jsonify(payload)


@frame_extractor_bp.route('/api/task/<task_id>/crops', methods=['GET'])
def task_crops(task_id):
    """Crop gallery payload for a completed task (no computation)."""
    ext, task = owned_task_or_404(task_id)
    if task['status'] != 'completed':
        return jsonify({'error': '任务未完成'}), 409
    crops = (task.get('result') or {}).get('crops') or {}
    meta = (task.get('result') or {}).get('crop')
    annotated = (task.get('result') or {}).get('annotated') or {}
    return jsonify({
        'task_id': task_id,
        'directory': crops.get('directory'),
        'files': crops.get('files', []),
        'by_class': crops.get('by_class', {}),
        'count': crops.get('count', 0),
        'classes': crops.get('classes', []),
        'mode': crops.get('mode'),
        'model': crops.get('model'),
        'stats': crops.get('stats') or (meta or {}).get('stats'),
        'annotated': annotated.get('files', []) if annotated.get('enabled') else [],
    })


def _delete_task_files(ext, task_id: str) -> None:
    task = ext.task_manager.get_task(task_id)
    if task:
        result = task.get('result') or {}
        paths = [
            os.path.join(ext.settings.frame_folder, task_id),
            os.path.join(ext.settings.video_folder, task_id),
            os.path.join(ext.settings.upload_folder, task_id),
        ]
        archive = (result.get('archive') or {}).get('filename')
        if archive:
            paths.append(os.path.join(ext.settings.archive_folder, archive))
        for path in paths:
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
            elif os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
    ext.task_manager.delete_task(task_id)


@frame_extractor_bp.route('/api/task/<task_id>', methods=['DELETE'])
def delete_task(task_id):
    try:
        validate_task_id(task_id)
    except ValueError:
        abort(400)
    ext = get_extension()
    task = ext.task_manager.get_task(task_id)
    if task and auth_enabled() \
            and task.get('user_id') != current_user_id():
        abort(404)
    _delete_task_files(ext, task_id)
    return jsonify({'success': True, 'message': '已删除'})


@frame_extractor_bp.route('/api/tasks/batch-delete', methods=['POST'])
def batch_delete_tasks():
    body = request.get_json(silent=True, force=True) or {}
    ids = [str(i) for i in body.get('ids', []) if str(i).strip()]
    if not ids:
        return jsonify({'error': '未选择任务'}), 400
    ext = get_extension()
    uid = current_user_id()
    deleted = 0
    for tid in ids[:200]:
        try:
            validate_task_id(tid)
        except ValueError:
            continue
        if not ext.task_manager.get_task(tid, user_id=uid):
            continue
        _delete_task_files(ext, tid)
        deleted += 1
    return jsonify({'success': True, 'deleted': deleted})


def _filtered_task_rows(ext, request) -> List[dict]:
    all_matching, _ = ext.task_manager.query_tasks(
        limit=0, offset=0, user_id=current_user_id(), **_filters(request))
    return all_matching


def _csv_response(rows: List[dict], headers: List[str], filename: str):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for r in rows:
        writer.writerow([r.get(h, '') for h in headers])
    return Response(
        '\ufeff' + buf.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition':
                 f'attachment; filename="{filename}"'})


@frame_extractor_bp.route('/api/history/export-csv', methods=['GET'])
def export_history_csv():
    ext = get_extension()
    rows = []
    for t in _filtered_task_rows(ext, request):
        result = t.get('result') or {}
        rows.append({
            'task_id': t['task_id'],
            'video_filename': t['video_filename'],
            'status': t['status'],
            'created_at': t['created_at'],
            'completed_at': t.get('completed_at') or '',
            'frames_requested': t['frame_count'],
            'frames_extracted': (result.get('frames') or {}).get('count', 0),
            'selection_mode': result.get('selection_mode') or '',
            'crop_count': (result.get('crops') or {}).get('count', 0),
            'archive_size_mb': (result.get('archive') or {}).get('size_mb', 0),
            'batch_id': t.get('batch_id') or '',
            'batch_index': t.get('batch_index') or '',
            'batch_name': t.get('batch_name') or '',
            'concentration': t.get('concentration') if t.get('concentration') is not None else '',
            'error': t.get('error') or '',
            'note': t.get('note') or '',
        })
    headers = ['task_id', 'video_filename', 'status', 'created_at',
               'completed_at', 'frames_requested', 'frames_extracted',
               'selection_mode', 'crop_count', 'archive_size_mb', 'batch_id',
               'batch_index', 'batch_name', 'concentration', 'error',
               'note']
    return _csv_response(rows, headers, 'history_tasks.csv')


@frame_extractor_bp.route('/api/history/crop-stats-csv', methods=['GET'])
def export_crop_stats_csv():
    ext = get_extension()
    rows = []
    for t in _filtered_task_rows(ext, request):
        result = t.get('result') or {}
        crops = result.get('crops') or {}
        stats = crops.get('stats') or {}
        per_class = stats.get('per_class') or {}
        class_summary = '; '.join(
            f'{k}:{v.get("count", 0)}' for k, v in per_class.items())
        conf = stats.get('conf') or {}
        rows.append({
            'task_id': t['task_id'],
            'video_filename': t['video_filename'],
            'created_at': t['created_at'],
            'status': t['status'],
            'frames_processed': stats.get('frames_processed', ''),
            'frames_detected': stats.get('frames_detected', ''),
            'detection_rate': stats.get('detection_rate', ''),
            'total_crops': stats.get('total_crops', ''),
            'avg_crops_per_frame': stats.get('avg_crops_per_frame', ''),
            'conf_mean': conf.get('mean', ''),
            'conf_min': conf.get('min', ''),
            'conf_max': conf.get('max', ''),
            'per_class_counts': class_summary,
            'model': stats.get('model', ''),
            'mode': stats.get('mode', ''),
        })
    headers = ['task_id', 'video_filename', 'created_at', 'status',
               'frames_processed', 'frames_detected', 'detection_rate',
               'total_crops', 'avg_crops_per_frame', 'conf_mean', 'conf_min',
               'conf_max', 'per_class_counts', 'model', 'mode']
    return _csv_response(rows, headers, 'crop_stats.csv')
