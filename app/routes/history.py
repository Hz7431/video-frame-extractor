"""
History routes: list past tasks, view results, delete records
"""
import os
import shutil
from flask import render_template, jsonify, request, current_app
from . import frame_extractor_bp
from ..config import Config
from ..services import TaskManager, TaskStatus
from ..utils.transaction import FileTransaction

task_manager = TaskManager()


@frame_extractor_bp.route('/history')
def history_page():
    """Render history page"""
    return render_template('history.html')


@frame_extractor_bp.route('/api/history', methods=['GET'])
def get_history():
    """Get task history with pagination"""
    try:
        limit = min(int(request.args.get('limit', 20)), 100)
    except ValueError:
        limit = 20

    tasks = task_manager.get_completed_tasks(limit=limit)

    # Summary data for each task (don't send all frame filenames in list view)
    result = []
    for task in tasks:
        res = task.get('result', {})
        result.append({
            'task_id': task['task_id'],
            'video_filename': task['video_filename'],
            'frame_count_requested': task['frame_count'],
            'frame_count_extracted': res.get('frames', {}).get('count', 0),
            'status': task['status'],
            'created_at': task['created_at'],
            'completed_at': task['completed_at'],
            'archive_size_mb': res.get('archive', {}).get('size_mb', 0),
            'video_info': res.get('video_info', {}),
            'has_thumbnail': bool(res.get('thumbnail'))
        })

    return jsonify({
        'tasks': result,
        'count': len(result)
    })


@frame_extractor_bp.route('/api/task/<task_id>/details', methods=['GET'])
def get_task_details(task_id):
    """Get full details for a task including frame list"""
    task = task_manager.get_task(task_id)
    if not task:
        return jsonify({'error': 'Task not found'}), 404

    return jsonify(task)


@frame_extractor_bp.route('/api/task/<task_id>', methods=['DELETE'])
def delete_task(task_id):
    """Delete a task and all associated files"""
    task = task_manager.get_task(task_id)
    if not task:
        return jsonify({'error': 'Task not found'}), 404

    # Clean up all associated files
    with FileTransaction() as tx:
        # We're deleting, so actually just remove directly. Transaction acts as safety net.
        paths_to_cleanup = [
            os.path.join(Config.FRAME_FOLDER, task_id),
            os.path.join(Config.VIDEO_FOLDER, task_id),
        ]

        result = task.get('result', {})
        archive_name = result.get('archive', {}).get('filename')
        if archive_name:
            paths_to_cleanup.append(os.path.join(Config.ARCHIVE_FOLDER, archive_name))

        for path in paths_to_cleanup:
            tx.add_temp_dir(path) if os.path.isdir(path) else tx.add_temp_file(path)

        try:
            for path in paths_to_cleanup:
                if os.path.isdir(path):
                    shutil.rmtree(path)
                elif os.path.exists(path):
                    os.remove(path)
        except Exception as e:
            current_app.logger.error(f"Error cleaning up task files: {e}")
            # Continue anyway - we'll still remove the DB record
            pass

        task_manager.delete_task(task_id)
        tx.commit()  # Files already deleted, nothing to roll back

    return jsonify({'success': True, 'message': 'Task deleted'})


@frame_extractor_bp.route('/api/task/<task_id>/frames', methods=['GET'])
def list_task_frames(task_id):
    """List all frames for a task (for gallery view)"""
    task = task_manager.get_task(task_id)
    if not task or task['status'] != TaskStatus.COMPLETED:
        return jsonify({'error': 'Task not found or not completed'}), 404

    result = task.get('result', {})
    frames = result.get('frames', {})

    return jsonify({
        'task_id': task_id,
        'count': frames.get('count', 0),
        'files': frames.get('files', []),
        'timestamps': frames.get('timestamps', []),
        'video_info': result.get('video_info', {})
    })
