"""Task status, cancellation, downloads and frame serving."""
import os
import re
import json
import uuid
import zipfile
import posixpath
from datetime import datetime

from flask import (
    jsonify, request, send_from_directory, send_file, abort,
    after_this_request,
)

from . import frame_extractor_bp
from .auth import current_user_id, owned_task_or_404
from ..extensions import get_extension
from ..services.task_manager import TaskStatus
from ..utils.validation import (
    validate_task_id, validate_frame_filename, safe_video_stem,
)


def _get_task_or_404(task_id):
    return owned_task_or_404(task_id)


@frame_extractor_bp.route('/api/task/<task_id>', methods=['GET'])
def get_task_status(task_id):
    _ext, task = _get_task_or_404(task_id)
    response = dict(task)
    if task['status'] in (TaskStatus.COMPLETED, TaskStatus.FAILED,
                          TaskStatus.CANCELLED):
        response['eta_formatted'] = None
    else:
        from ..services.task_manager import TaskManager
        response['eta_formatted'] = TaskManager.format_eta(task.get('eta_seconds'))
    return jsonify(response)


@frame_extractor_bp.route('/api/task/<task_id>/cancel', methods=['POST'])
def cancel_task(task_id):
    ext, task = _get_task_or_404(task_id)
    if task['status'] in ('completed', 'failed', 'cancelled'):
        return jsonify({'message': '任务已结束', 'status': task['status']})
    ext.processor.request_cancel(task_id)
    return jsonify({'success': True, 'message': '已请求取消'})


@frame_extractor_bp.route('/api/task/<task_id>/download', methods=['GET'])
def download_archive(task_id):
    ext, task = _get_task_or_404(task_id)
    if task['status'] != TaskStatus.COMPLETED:
        abort(404)
    archive = task['result']['archive']['filename']
    stem = os.path.splitext(task['video_filename'])[0]
    return send_from_directory(
        ext.settings.archive_folder, archive,
        mimetype='application/zip', as_attachment=True,
        download_name=f'{stem}_frames.zip')


@frame_extractor_bp.route('/api/task/<task_id>/frame/<filename>', methods=['GET'])
def get_frame(task_id, filename):
    ext, _task = _get_task_or_404(task_id)
    try:
        validate_frame_filename(filename)
    except ValueError:
        abort(400)
    # Forward-slash relative path: werkzeug safe_join rejects a path that
    # already contains os.sep (backslash on Windows).
    return send_from_directory(
        ext.settings.frame_folder, posixpath.join(task_id, filename),
        mimetype='image/jpeg')


_CROP_PATH_RE = re.compile(r'^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$')


@frame_extractor_bp.route('/api/task/<task_id>/crop-file/<path:subpath>',
                          methods=['GET'])
def get_crop_file(task_id, subpath):
    """Serve a cropped region by ZIP arc name (``name.jpg`` or
    ``Cuvette/name.jpg`` when grouped by class)."""
    ext, _task = _get_task_or_404(task_id)
    if not _CROP_PATH_RE.match(subpath) or '..' in subpath.split('/'):
        abort(400)
    return send_from_directory(
        ext.settings.frame_folder,
        posixpath.join(task_id, 'crops', subpath),
        mimetype='image/jpeg')


@frame_extractor_bp.route('/api/task/<task_id>/thumbnail', methods=['GET'])
def get_thumbnail(task_id):
    _ext, task = _get_task_or_404(task_id)
    if task['status'] != TaskStatus.COMPLETED:
        abort(404)
    return get_frame(task_id, task['result'].get('thumbnail', 'thumb.jpg'))


@frame_extractor_bp.route('/api/task/<task_id>/frames', methods=['GET'])
def list_frames(task_id):
    _ext, task = _get_task_or_404(task_id)
    if task['status'] != TaskStatus.COMPLETED:
        abort(404)
    result = task['result']
    return jsonify({
        'task_id': task_id,
        'count': result['frames']['count'],
        'files': result['frames']['files'],
        'timestamps': result['frames']['timestamps'],
        'source_frames': result['frames'].get('source_frames', []),
        'video_info': result['video_info'],
    })


@frame_extractor_bp.route('/api/batch/pack', methods=['GET', 'POST'])
def start_batch_pack():
    """Submit (or reuse) a background batch-packaging job.

    Query/form: ``task_ids=<id>,<id>,...`` and optional ``flat=1`` to put
    every image in ONE folder instead of one subfolder per video.

    Returns ``{job_id, status, percent, total, reuse}``.  Submitting the
    same ids again returns the same job (single-flight) so repeated
    clicks cannot produce duplicate ZIPs.
    """
    ext = get_extension()
    raw = request.values.get('task_ids', '')
    ids = []
    for part in raw.split(','):
        part = part.strip()
        if not part:
            continue
        try:
            validate_task_id(part)
        except ValueError:
            abort(400)
        if part not in ids:
            ids.append(part)
    if not ids:
        abort(400)

    # Validate up-front so obvious problems fail before a thread starts.
    uid = current_user_id()
    for tid in ids:
        task = ext.task_manager.get_task(tid, user_id=uid)
        if not task:
            abort(404)
        if task['status'] != TaskStatus.COMPLETED:
            abort(409)

    from ..services.batch_packager import normalize_flat, normalize_crop_classify
    flat = normalize_flat(request.values.get('flat'))
    crop_classify = normalize_crop_classify(
        request.values.get('crop_classify'))
    reuse = False
    try:
        job_id = ext.packager.submit(ids, flat=flat,
                                     crop_classify=crop_classify,
                                     user_id=uid)
        status = ext.packager.status(job_id)
        reuse = bool(status.get('done')) and status.get('status') == 'done' \
            and status.get('percent') == 100
    except Exception as exc:  # noqa: BLE001
        return jsonify({'error': f'无法开始打包：{exc}'}), 500
    return jsonify({'success': True, 'job_id': job_id, 'status': status['status'],
                    'percent': status['percent'], 'total': status['total'],
                    'reuse': reuse}), 202


@frame_extractor_bp.route('/api/batch/pack/<job_id>', methods=['GET'])
def batch_pack_status(job_id):
    """Progress of a packaging job (polled by the UI)."""
    ext = get_extension()
    try:
        st = ext.packager.status(job_id, user_id=current_user_id())
    except Exception as exc:  # noqa: BLE001
        return jsonify({'error': str(exc)}), 404
    payload = {
        'job_id': st['job_id'],
        'status': st['status'],
        'percent': st['percent'],
        'done': st['done'],
        'total': st['total'],
        'message': st['message'],
        'error': st['error'],
        'task_count': st['task_count'],
        'flat': st['flat'],
        'crop_classify': st.get('crop_classify', True),
        'ready': st['status'] == 'done',
        'download_url': f'/api/batch/pack/{job_id}/file'
        if st['status'] == 'done' else None,
    }
    return jsonify(payload)


@frame_extractor_bp.route('/api/batch/pack/<job_id>/file', methods=['GET'])
def batch_pack_file(job_id):
    """Download the finished ZIP for a packaging job."""
    ext = get_extension()
    uid = current_user_id()
    try:
        path = ext.packager.path(job_id, user_id=uid)
        name = ext.packager.download_name(job_id, user_id=uid)
    except Exception as exc:  # noqa: BLE001
        return jsonify({'error': str(exc)}), 404
    if not os.path.isfile(path):
        return jsonify({'error': '打包文件已过期，请重新点击下载'}), 410

    @after_this_request
    def _remove_temp(response):
        try:
            os.remove(path)
        except OSError:
            pass
        return response

    return send_file(path, mimetype='application/zip',
                     as_attachment=True, download_name=name)


@frame_extractor_bp.route('/api/batch/download', methods=['GET'])
def download_batch():
    """One-click download of several completed tasks as a SINGLE zip.

    Query: ``?task_ids=<id>,<id>,...`` and optional ``flat=1``.

    Grouped (default): one ASCII subfolder per source video containing
    that video's frames + metadata.json, plus a top-level
    ``batch_summary.json``.  With ``flat=1`` every image lands in ONE
    folder at the ZIP root and each video's metadata becomes a uniquely
    prefixed ``_meta_<folder>.json``.

    Kept for direct/scripted downloads; the UI uses the async
    ``/api/batch/pack`` flow, which reports progress.
    """
    ext = get_extension()
    ids = []
    for raw in request.args.get('task_ids', '').split(','):
        raw = raw.strip()
        if raw and raw not in ids:
            try:
                validate_task_id(raw)
            except ValueError:
                abort(400)
            ids.append(raw)
    if not ids:
        abort(400)

    tasks = []
    for tid in ids:
        task = ext.task_manager.get_task(tid, user_id=current_user_id())
        if not task:
            abort(404)
        if task['status'] != TaskStatus.COMPLETED:
            abort(409)
        tasks.append(task)

    from ..services.batch_packager import (
        build_folder_names, normalize_flat, normalize_crop_classify,
        plan_crop_arcnames,
    )
    flat = normalize_flat(request.args.get('flat'))
    crop_classify = normalize_crop_classify(
        request.args.get('crop_classify'))
    folders = build_folder_names(tasks)
    crop_pairs = plan_crop_arcnames(folders, tasks, flat, crop_classify)

    out_path = os.path.join(
        ext.settings.archive_folder, f'batch_{uuid.uuid4().hex}.zip')
    summary = {
        'created_at': datetime.now().isoformat(),
        'task_count': len(tasks),
        'layout': 'flat' if flat else 'grouped',
        'crop_layout': 'classified' if crop_classify else 'flat',
        'crops_total': len(crop_pairs),
        'tasks': [],
    }
    # JPEGs are already compressed; store them (JSON metadata is deflated).
    with zipfile.ZipFile(out_path, 'w', zipfile.ZIP_STORED) as zf:
        for task in tasks:
            tid = task['task_id']
            r = task['result']
            folder = folders[tid]
            frame_dir = os.path.join(ext.settings.frame_folder, tid)
            for name in r['frames']['files']:
                src = os.path.join(frame_dir, name)
                if not os.path.isfile(src):
                    continue
                zf.write(src, name if flat else f'{folder}/{name}')
            crops = r.get('crops')
            meta = {
                'task_id': tid,
                'source_video': task['video_filename'],
                'frames_requested': task['frame_count'],
                'frames_extracted': r['frames']['count'],
                'selection_mode': r.get('selection_mode'),
                'warnings': r.get('warnings', []),
                'frame_files': r['frames']['files'],
                'frame_timestamps': r['frames']['timestamps'],
                'frame_source_frames': r.get('source_frames', []),
            }
            if crops:
                cstats = crops.get('stats') or {}
                meta['crop'] = {
                    'class': crops.get('class'),
                    'classes': crops.get('classes'),
                    'mode': crops.get('mode'),
                    'model': crops.get('model'),
                    'crops_extracted': crops.get('count'),
                    'detection_rate': cstats.get('detection_rate'),
                    'class_counts': cstats.get('class_counts'),
                    'crop_files': crops.get('files'),
                }
            meta_name = f'_meta_{folder}.json' if flat \
                else f'{folder}/metadata.json'
            zf.writestr(meta_name,
                        json.dumps(meta, ensure_ascii=False, indent=2),
                        compress_type=zipfile.ZIP_DEFLATED)
            summary['tasks'].append({
                'task_id': tid,
                'source_video': task['video_filename'],
                'folder': folder,
                'frames_extracted': r['frames']['count'],
                'crops_extracted': crops.get('count') if crops else 0,
                'warnings': r.get('warnings', []),
            })
        for cid, src_arc, zip_arc in crop_pairs:
            src = os.path.join(ext.settings.frame_folder, cid, 'crops',
                               *src_arc.replace('\\', '/').split('/'))
            if os.path.isfile(src):
                zf.write(src, zip_arc)
        zf.writestr('batch_summary.json',
                    json.dumps(summary, ensure_ascii=False, indent=2),
                    compress_type=zipfile.ZIP_DEFLATED)

    @after_this_request
    def _remove_temp(response):
        try:
            os.remove(out_path)
        except OSError:
            pass
        return response

    download_name = f'frames_batch_{datetime.now():%Y%m%d_%H%M%S}.zip'
    return send_file(out_path, mimetype='application/zip',
                     as_attachment=True, download_name=download_name)
