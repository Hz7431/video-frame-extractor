"""History: list terminal tasks, details, delete."""
import os
import shutil

from flask import render_template, jsonify, abort, request

from . import frame_extractor_bp
from ..extensions import get_extension
from ..utils.validation import validate_task_id


@frame_extractor_bp.route('/history')
def history_page():
    return render_template('history.html')


@frame_extractor_bp.route('/api/history', methods=['GET'])
def get_history():
    ext = get_extension()
    try:
        limit = min(max(1, int(request.args.get('limit', 20))), 100)
    except (TypeError, ValueError):
        limit = 20
    tasks = ext.task_manager.list_terminal_tasks(limit=limit)
    out = []
    for t in tasks:
        result = t.get('result') or {}
        out.append({
            'task_id': t['task_id'],
            'video_filename': t['video_filename'],
            'frame_count_requested': t['frame_count'],
            'frame_count_extracted': (result.get('frames') or {}).get('count', 0),
            'status': t['status'],
            'error': t.get('error'),
            'created_at': t['created_at'],
            'completed_at': t.get('completed_at'),
            'archive_size_mb': (result.get('archive') or {}).get('size_mb', 0),
            'video_info': result.get('video_info', {}),
            'has_thumbnail': bool(result.get('thumbnail')),
        })
    return jsonify({'tasks': out, 'count': len(out)})


@frame_extractor_bp.route('/api/task/<task_id>/details', methods=['GET'])
def task_details(task_id):
    try:
        validate_task_id(task_id)
    except ValueError:
        abort(400)
    ext = get_extension()
    task = ext.task_manager.get_task(task_id)
    if not task:
        abort(404)
    return jsonify(task)


@frame_extractor_bp.route('/api/task/<task_id>', methods=['DELETE'])
def delete_task(task_id):
    try:
        validate_task_id(task_id)
    except ValueError:
        abort(400)
    ext = get_extension()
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
    return jsonify({'success': True, 'message': '已删除'})
