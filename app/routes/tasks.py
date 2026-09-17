"""
Task status routes: progress polling, cancellation, and result retrieval
"""
import os
from flask import jsonify, request, send_file, current_app, abort
from . import frame_extractor_bp
from ..config import Config
from ..utils.exceptions import TaskNotFoundError
from ..services import TaskManager, VideoProcessor, TaskStatus

task_manager = TaskManager()
video_processor = VideoProcessor()


@frame_extractor_bp.route('/api/task/<task_id>', methods=['GET'])
def get_task_status(task_id):
    """Get current task status and progress (used for polling)"""
    task = task_manager.get_task(task_id)
    if not task:
        return jsonify({'error': 'Task not found'}), 404

    # Add formatted ETA
    response = dict(task)
    if task.get('eta_seconds') is not None and task['status'] not in [TaskStatus.COMPLETED, TaskStatus.FAILED]:
        response['eta_formatted'] = TaskManager.format_eta(task['eta_seconds'])
    else:
        response['eta_formatted'] = None

    return jsonify(response)


@frame_extractor_bp.route('/api/task/<task_id>/cancel', methods=['POST'])
def cancel_task(task_id):
    """Cancel a running task"""
    task = task_manager.get_task(task_id)
    if not task:
        return jsonify({'error': 'Task not found'}), 404

    if task['status'] in [TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED]:
        return jsonify({'message': 'Task already finished', 'status': task['status']})

    video_processor.cancel_processing(task_id)
    return jsonify({'success': True, 'message': 'Cancellation requested'})


@frame_extractor_bp.route('/api/task/<task_id>/download', methods=['GET'])
def download_archive(task_id):
    """Download the ZIP archive of extracted frames"""
    task = task_manager.get_task(task_id)
    if not task or task['status'] != TaskStatus.COMPLETED:
        abort(404)

    result = task.get('result', {})
    archive_name = result.get('archive', {}).get('filename')
    if not archive_name:
        abort(404)

    archive_path = os.path.join(Config.ARCHIVE_FOLDER, archive_name)
    if not os.path.exists(archive_path):
        abort(404)

    video_name = result['video_info']['filename']
    base_name = os.path.splitext(video_name)[0]
    download_name = f"{base_name}_frames.zip"

    return send_file(
        archive_path,
        mimetype='application/zip',
        as_attachment=True,
        download_name=download_name
    )


@frame_extractor_bp.route('/api/task/<task_id>/frame/<filename>', methods=['GET'])
def get_frame(task_id, filename):
    """Serve an individual frame image"""
    # Security: prevent path traversal
    if '..' in filename or filename.startswith('/'):
        abort(400)

    frame_dir = os.path.join(Config.FRAME_FOLDER, task_id)
    filepath = os.path.join(frame_dir, filename)

    if not os.path.exists(filepath):
        abort(404)

    return send_file(filepath, mimetype='image/jpeg')


@frame_extractor_bp.route('/api/task/<task_id>/thumbnail', methods=['GET'])
def get_thumbnail(task_id):
    """Serve the thumbnail for a completed task"""
    task = task_manager.get_task(task_id)
    if not task or task['status'] != TaskStatus.COMPLETED:
        abort(404)

    result = task.get('result', {})
    thumb_name = result.get('thumbnail', 'thumb.jpg')
    return get_frame(task_id, thumb_name)
