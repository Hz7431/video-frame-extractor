"""Model library: upload, list, delete and default-selection of YOLO weights."""
import os
import uuid

from flask import render_template, jsonify, request

from . import frame_extractor_bp
from .auth import admin_required
from ..extensions import get_extension
from ..services.model_registry import ModelRegistryError, BUILTIN_MODEL_ID


@frame_extractor_bp.route('/models')
def models_page():
    return render_template('models.html')


@frame_extractor_bp.route('/api/models', methods=['GET'])
def list_models():
    ext = get_extension()
    return jsonify({'models': ext.registry.list(),
                    'default_id': ext.registry.get_default()['id'],
                    'pt_supported': ext.registry.pt_supported()})


@frame_extractor_bp.route('/api/models/upload', methods=['POST'])
@admin_required
def upload_model():
    ext = get_extension()
    file = request.files.get('model')
    if file is None or not file.filename:
        return jsonify({'error': '未选择权重文件'}), 400
    name = (request.form.get('name') or '').strip()
    class_names = [c.strip() for c in
                   (request.form.get('class_names') or '').split(',')
                   if c.strip()]
    try:
        imgsz = int(request.form.get('imgsz') or 640)
    except (TypeError, ValueError):
        imgsz = 640
    if imgsz not in (320, 384, 416, 512, 640, 768, 1024):
        return jsonify({'error': '输入尺寸请使用常见 YOLO 尺寸：'
                        '320/384/416/512/640/768/1024'}), 400

    ext = get_extension()
    tmp_dir = os.path.join(ext.settings.upload_folder,
                           f'model_tmp_{uuid.uuid4().hex[:8]}')
    os.makedirs(tmp_dir, exist_ok=True)
    tmp_path = os.path.join(tmp_dir, file.filename)
    try:
        file.save(tmp_path)
        if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
            raise OSError('saved model file is empty')
        rec = ext.registry.add(filename=file.filename, file_path=tmp_path,
                               name=name, class_names=class_names, imgsz=imgsz)
    except ModelRegistryError as exc:
        return jsonify({'error': str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        return jsonify({'error': f'模型上传失败: {exc}'}), 500
    finally:
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return jsonify({'success': True, 'model': ext.registry._public(rec)}), 201


@frame_extractor_bp.route('/api/models/<model_id>/default', methods=['POST'])
@admin_required
def set_default_model(model_id):
    ext = get_extension()
    try:
        ext.registry.set_default(model_id)
    except ModelRegistryError as exc:
        return jsonify({'error': str(exc)}), 404
    return jsonify({'success': True, 'default_id': model_id})


@frame_extractor_bp.route('/api/models/<model_id>', methods=['DELETE'])
@admin_required
def delete_model(model_id):
    ext = get_extension()
    if model_id == BUILTIN_MODEL_ID:
        return jsonify({'error': '内置模型不可删除'}), 400
    try:
        ext.registry.delete(model_id)
    except ModelRegistryError as exc:
        return jsonify({'error': str(exc)}), 404
    return jsonify({'success': True, 'message': '模型已删除',
                    'default_id': ext.registry.get_default()['id']})
