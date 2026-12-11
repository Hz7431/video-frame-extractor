"""Batch video compression page and API."""
import os
import re
import shutil
import uuid

from flask import abort, jsonify, render_template, request, send_file

from . import frame_extractor_bp
from .auth import current_user_id
from ..extensions import get_extension
from ..services.compressor import (CompressError, CompressUnavailable,
                                   PRESET_LABELS, PRESETS)
from ..services.storage import StorageError
from ..utils.validation import safe_source_filename

_JOB_ID_RE = re.compile(r'^[0-9a-f]{32}$')
_EXT_RE = re.compile(r'\.([A-Za-z0-9]{1,10})$')


def _compressor(ext):
    if not ext.settings.compress_enabled:
        raise CompressUnavailable('压缩功能未开启')
    if not ext.compressor.available():
        raise CompressUnavailable('服务器未安装 ffmpeg，无法压缩视频')
    return ext.compressor


def _error(exc):
    status = 503 if isinstance(exc, CompressUnavailable) else 400
    return jsonify({'error': str(exc)}), status


def _validate_job_id(job_id):
    if not _JOB_ID_RE.match(job_id):
        abort(404)


def _job_or_404(compressor, job_id):
    job = compressor.get(job_id, user_id=current_user_id())
    if job is None:
        abort(404)
    return job


@frame_extractor_bp.route('/compress')
def compress_page():
    ext = get_extension()
    settings = ext.settings
    enabled = False
    try:
        _compressor(ext)
        enabled = True
    except CompressUnavailable:
        pass
    return render_template(
        'compress.html',
        enabled=enabled,
        presets=[{'id': key, 'label': label,
                  'crf': PRESETS[key]['crf'],
                  'max_side': PRESETS[key]['max_side']}
                 for key, label in PRESET_LABELS.items()],
        default_preset='balanced',
        max_items=settings.compress_max_items,
        max_mb=settings.max_content_length // (1024 * 1024),
        video_exts=' / '.join(e.upper() for e in settings.allowed_extensions),
        retention_days=settings.compress_retention_days,
    )


@frame_extractor_bp.route('/api/compress/jobs', methods=['POST'])
def create_compress_job():
    ext = get_extension()
    body = request.get_json(silent=True, force=True) or {}
    try:
        compressor = _compressor(ext)
        job = compressor.create_job(current_user_id(),
                                    body.get('preset') or 'balanced')
    except CompressError as exc:
        return _error(exc)
    return jsonify({'success': True, 'job': job}), 201


@frame_extractor_bp.route('/api/compress/jobs', methods=['GET'])
def list_compress_jobs():
    ext = get_extension()
    enabled = ext.settings.compress_enabled and ext.compressor.available()
    jobs = ext.compressor.query(user_id=current_user_id())
    return jsonify({'jobs': jobs, 'available': enabled,
                    'max_items': ext.settings.compress_max_items})


@frame_extractor_bp.route('/api/compress/jobs/<job_id>', methods=['GET'])
def compress_job_status(job_id):
    _validate_job_id(job_id)
    compressor = get_extension().compressor
    return jsonify(_job_or_404(compressor, job_id))


@frame_extractor_bp.route('/api/compress/jobs/<job_id>/videos',
                          methods=['POST'])
def add_compress_video(job_id):
    _validate_job_id(job_id)
    ext = get_extension()
    settings = ext.settings
    uid = current_user_id()
    try:
        compressor = _compressor(ext)
    except CompressError as exc:
        return _error(exc)
    job = _job_or_404(compressor, job_id)
    if len(job['items']) >= settings.compress_max_items:
        return jsonify({'error': f'单个压缩任务最多 '
                                 f'{settings.compress_max_items} 个视频'}), 400

    file = request.files.get('video')
    if file is None or not file.filename:
        return jsonify({'error': '未选择视频'}), 400
    match = _EXT_RE.search(file.filename)
    suffix = match.group(1).lower() if match else ''
    if suffix not in settings.allowed_extensions:
        return jsonify({'error': '不支持的文件格式，支持：'
                                 + ', '.join(settings.allowed_extensions)}), 400
    try:
        ext.storage.check_upload(uid, request.content_length or 0)
    except StorageError as exc:
        return jsonify({'error': str(exc)}), exc.status

    tmp_dir = os.path.join(compressor.job_dir(job_id), 'tmp')
    os.makedirs(tmp_dir, exist_ok=True)
    temp_path = os.path.join(tmp_dir, f'{uuid.uuid4().hex}.{suffix}')
    try:
        file.save(temp_path)
        if not os.path.isfile(temp_path) or os.path.getsize(temp_path) == 0:
            return jsonify({'error': '视频上传失败，请重试'}), 400
        try:
            ext.storage.check_upload(uid, 0)
        except StorageError as exc:
            return jsonify({'error': str(exc)}), exc.status
        item = compressor.add_video(job_id, file.filename, temp_path, uid)
    except CompressError as exc:
        return jsonify({'error': str(exc)}), 400
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
    return jsonify({
        'success': True,
        'item': item,
        'job': compressor.get(job_id, user_id=uid),
    }), 201


@frame_extractor_bp.route('/api/compress/jobs/<job_id>/cancel',
                          methods=['POST'])
def cancel_compress_job(job_id):
    _validate_job_id(job_id)
    compressor = get_extension().compressor
    _job_or_404(compressor, job_id)
    try:
        job = compressor.cancel(job_id, user_id=current_user_id())
    except CompressError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'success': True, 'job': job})


@frame_extractor_bp.route('/api/compress/jobs/<job_id>', methods=['DELETE'])
def delete_compress_job(job_id):
    _validate_job_id(job_id)
    compressor = get_extension().compressor
    if not compressor.delete(job_id, user_id=current_user_id()):
        return jsonify({'error': '压缩任务不存在或已被删除'}), 404
    return jsonify({'success': True})


@frame_extractor_bp.route('/api/compress/jobs/<job_id>/download')
def download_all_compressed(job_id):
    _validate_job_id(job_id)
    compressor = get_extension().compressor
    _job_or_404(compressor, job_id)
    try:
        path = compressor.zip_path(job_id, user_id=current_user_id())
    except CompressError as exc:
        return jsonify({'error': str(exc)}), 400
    return send_file(path, mimetype='application/zip', as_attachment=True,
                     download_name=f'compressed_{job_id[:8]}.zip',
                     conditional=True)


@frame_extractor_bp.route('/api/compress/jobs/<job_id>/items/<int:index>/download')
def download_compressed_item(job_id, index):
    _validate_job_id(job_id)
    compressor = get_extension().compressor
    job = _job_or_404(compressor, job_id)
    path = compressor.output_path(job_id, index,
                                  user_id=current_user_id())
    if path is None:
        return jsonify({'error': '该视频尚未压缩完成'}), 404
    item = next((i for i in job['items'] if i['index'] == index), {})
    return send_file(path, mimetype='video/mp4', as_attachment=True,
                     download_name=item.get('output_name') or 'video.mp4',
                     conditional=True)


@frame_extractor_bp.route('/api/compress/jobs/<job_id>/items/<int:index>/extract',
                          methods=['POST'])
def extract_from_compressed(job_id, index):
    """Queue a compressed video for frame extraction (same pipeline)."""
    _validate_job_id(job_id)
    ext = get_extension()
    settings, tm = ext.settings, ext.task_manager
    uid = current_user_id()
    compressor = ext.compressor
    job = _job_or_404(compressor, job_id)
    item = next((i for i in job['items'] if i['index'] == index), None)
    path = compressor.output_path(job_id, index, user_id=uid)
    if item is None or path is None:
        return jsonify({'error': '该视频尚未压缩完成'}), 404
    try:
        ext.storage.check_upload(uid, os.path.getsize(path))
    except StorageError as exc:
        return jsonify({'error': str(exc)}), exc.status

    task_id = tm.create_task(item['output_name'],
                             settings.default_frame_count, user_id=uid)
    upload_dir = os.path.join(settings.upload_folder, task_id)
    try:
        os.makedirs(upload_dir, exist_ok=True)
        dest = os.path.join(upload_dir,
                            safe_source_filename(item['output_name']))
        shutil.copyfile(path, dest)
        tm.set_source_bytes(task_id, os.path.getsize(dest))
        ext.processor.start_processing(task_id, dest,
                                       settings.default_frame_count, True,
                                       None)
    except Exception as exc:  # noqa: BLE001 - reported to the UI
        tm.fail_task(task_id, f'无法启动处理：{exc}')
        return jsonify({'error': f'无法启动帧提取：{exc}'}), 503
    return jsonify({
        'success': True,
        'task_id': task_id,
        'message': f'已开始提取帧（{settings.default_frame_count} 张），'
                   f'可在首页查看进度',
    }), 202
