"""Task status, cancellation, downloads and frame serving."""
import os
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
from ..extensions import get_extension
from ..services.task_manager import TaskStatus
from ..utils.validation import (
    validate_task_id, validate_frame_filename, safe_video_stem,
)


def _get_task_or_404(task_id):
    try:
        validate_task_id(task_id)
    except ValueError:
        abort(400)
    ext = get_extension()
    task = ext.task_manager.get_task(task_id)
    if not task:
        abort(404)
    return ext, task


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


@frame_extractor_bp.route('/api/batch/download', methods=['GET'])
def download_batch():
    """One-click download of several completed tasks as a SINGLE zip.

    Layout: one ASCII subfolder per source video (the sanitised video
    stem, unique; collisions get a task-id suffix), containing that
    video's frames and metadata.json, plus a top-level
    batch_summary.json. Query: ?task_ids=<id>,<id>,...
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
        task = ext.task_manager.get_task(tid)
        if not task:
            abort(404)
        if task['status'] != TaskStatus.COMPLETED:
            abort(409)
        tasks.append(task)

    # Unique subfolder names preserving the requested order.
    folders = {}
    used = set()
    for task in tasks:
        folder = safe_video_stem(
            task['video_filename'],
            fallback=f'video_{task["task_id"][:8]}')
        if folder in used:
            folder = f'{folder}_{task["task_id"][:8]}'
        used.add(folder)
        folders[task['task_id']] = folder

    out_path = os.path.join(
        ext.settings.archive_folder, f'batch_{uuid.uuid4().hex}.zip')
    summary = {
        'created_at': datetime.now().isoformat(),
        'task_count': len(tasks),
        'tasks': [],
    }
    with zipfile.ZipFile(out_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        for task in tasks:
            r = task['result']
            folder = folders[task['task_id']]
            frame_dir = os.path.join(
                ext.settings.frame_folder, task['task_id'])
            for name in r['frames']['files']:
                zf.write(os.path.join(frame_dir, name), f'{folder}/{name}')
            meta = {
                'task_id': task['task_id'],
                'source_video': task['video_filename'],
                'frames_requested': task['frame_count'],
                'frames_extracted': r['frames']['count'],
                'selection_mode': r.get('selection_mode'),
                'warnings': r.get('warnings', []),
                'frame_files': r['frames']['files'],
                'frame_timestamps': r['frames']['timestamps'],
                'frame_source_frames': r['frames'].get('source_frames', []),
            }
            zf.writestr(f'{folder}/metadata.json',
                        json.dumps(meta, ensure_ascii=False, indent=2))
            summary['tasks'].append({
                'task_id': task['task_id'],
                'source_video': task['video_filename'],
                'folder': folder,
                'frames_extracted': r['frames']['count'],
                'warnings': r.get('warnings', []),
            })
        zf.writestr('batch_summary.json',
                    json.dumps(summary, ensure_ascii=False, indent=2))

    @after_this_request
    def _remove_temp(response):
        try:
            os.remove(out_path)
        except OSError:
            pass
        return response

    download_name = (f'frames_batch_{datetime.now():%Y%m%d_%H%M%S}.zip')
    return send_file(out_path, mimetype='application/zip',
                     as_attachment=True, download_name=download_name)
