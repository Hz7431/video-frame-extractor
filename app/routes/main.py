"""Page and upload routes."""
import os

from flask import render_template, request, jsonify

from . import frame_extractor_bp
from ..extensions import get_extension
from ..utils.validation import clamp_frame_count, safe_source_filename


def _allowed(filename, settings):
    return '.' in filename and \
        filename.rsplit('.', 1)[1].lower() in settings.allowed_extensions


@frame_extractor_bp.route('/')
def index():
    return render_template('index.html')


@frame_extractor_bp.route('/api/upload', methods=['POST'])
def upload_video():
    ext = get_extension()
    settings, tm, vp = ext.settings, ext.task_manager, ext.processor

    file = request.files.get('video')
    if file is None or not file.filename:
        return jsonify({'error': '未选择视频文件'}), 400
    if not _allowed(file.filename, settings):
        return jsonify({'error': '不支持的文件格式，支持：'
                        + ', '.join(settings.allowed_extensions)}), 400

    frame_count = clamp_frame_count(request.form.get('frame_count'), settings)
    smart = request.form.get('smart_selection', 'true').lower() == 'true'

    task_id = tm.create_task(file.filename, frame_count)
    upload_dir = os.path.join(settings.upload_folder, task_id)
    os.makedirs(upload_dir, exist_ok=True)
    source_name = safe_source_filename(file.filename)
    upload_path = os.path.join(upload_dir, source_name)

    try:
        file.save(upload_path)
        if not os.path.exists(upload_path) or os.path.getsize(upload_path) == 0:
            raise OSError('saved file is empty')
    except Exception:
        # Upload never started processing: remove record + partial files.
        tm.delete_task(task_id)
        return jsonify({'error': '视频上传失败，请重试'}), 400

    try:
        vp.start_processing(task_id, upload_path, frame_count, smart)
    except Exception as exc:
        tm.fail_task(task_id, f'无法启动处理：{exc}')
        return jsonify({'error': '服务繁忙，请稍后重试'}), 503

    return jsonify({'success': True, 'task_id': task_id,
                    'message': '上传成功，开始处理'}), 202
