"""Task status, cancellation, downloads and frame serving."""
import os
import posixpath

from flask import jsonify, request, send_from_directory, abort

from . import frame_extractor_bp
from ..extensions import get_extension
from ..services.task_manager import TaskStatus
from ..utils.validation import validate_task_id, validate_frame_filename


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
