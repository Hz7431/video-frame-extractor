"""Page and upload routes."""
import os
import shutil
import sys

from flask import render_template, request, jsonify

from . import frame_extractor_bp
from .. import APP_VERSION
from ..config import BASE_DIR
from .auth import current_user_id
from ..extensions import get_extension
from ..services.storage import StorageError
from ..services.concentration import (
    normalize_concentration, parse_concentration,
)
from ..utils.markdown import load_markdown_file, render_markdown
from ..utils.validation import (
    clamp_frame_count, safe_source_filename, validate_batch_id,
)


def _allowed(filename, settings):
    return '.' in filename and \
        filename.rsplit('.', 1)[1].lower() in settings.allowed_extensions


def _parse_float(raw, default, low, high):
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return min(high, max(low, value))


def _build_crop_options(ext, form):
    """Validate crop request options and resolve them against the model
    registry.  Raises ValueError with a user-facing message on bad input."""
    settings, registry = ext.settings, ext.registry
    model_id = (form.get('model_id') or '').strip() or None
    try:
        rec = registry.get(model_id) if model_id else registry.get_default()
    except Exception as exc:  # registry/model errors -> user-facing 400
        raise ValueError(f'无法使用指定模型: {exc}') from exc
    # Builtin model lives next to the app; honour CUVETTE_MODEL / test
    # overrides of settings.cuvette_model_path at upload time.
    model_path = settings.cuvette_model_path if rec.get('is_builtin') \
        else rec['path']
    if not os.path.isfile(model_path):
        raise ValueError(f'模型文件不存在: {model_path}，请检查模型库')

    classes_raw = (form.get('crop_classes') or '').strip()
    if classes_raw:
        classes = [c.strip() for c in classes_raw.split(',') if c.strip()]
    else:
        legacy = (form.get('crop_class') or 'item').strip()
        classes = [legacy] if legacy else []
    valid = set(rec.get('class_names') or [])
    unknown = [c for c in classes if c not in valid]
    if unknown:
        raise ValueError(
            f'类别 {", ".join(unknown)} 不在模型「{rec["name"]}」中，'
            f'可用类别: {", ".join(sorted(valid))}')
    if not classes:
        raise ValueError('请至少选择一个要识别的类别')

    mode = (form.get('crop_mode') or 'single').strip()
    if mode not in ('single', 'multi'):
        raise ValueError('裁剪模式只支持 single（每帧最优目标）或 multi（全部目标）')
    margin = _parse_float(form.get('crop_margin'),
                          settings.crop_margin, 0.0, 0.5)
    conf = _parse_float(form.get('crop_conf'),
                        settings.crop_conf_threshold, 0.05, 0.95)
    annotate = form.get('annotate', 'false').lower() == 'true'
    enhance = form.get('enhance', 'false').lower() == 'true'
    rotate = (form.get('crop_rotate') or 'auto').strip()
    if rotate not in ('auto', 'none', '90', '180', '270'):
        raise ValueError('裁剪图方向只支持 auto / none / 90 / 180 / 270')
    return {
        'model_id': rec['id'],
        'classes': classes,
        'mode': mode,
        'margin': margin,
        'conf': conf,
        'annotate': annotate,
        'enhance': enhance,
        'rotate': rotate,
    }


@frame_extractor_bp.route('/')
def index():
    settings = get_extension().settings
    return render_template(
        'index.html',
        max_video_mb=settings.max_content_length // (1024 * 1024),
        max_frames=settings.max_frames,
        default_frames=settings.default_frame_count,
    )


@frame_extractor_bp.route('/favicon.ico')
def favicon():
    """避免浏览器隐式请求 /favicon.ico 时返回 404（控制台噪音）。

    页面已通过内联 SVG data-URI 声明站点图标，这里再兜底一次：
    返回 204 而不是 404，浏览器就不会在控制台报错。
    """
    return '', 204


@frame_extractor_bp.route('/healthz')
def healthz():
    """Public liveness probe for systemd / Nginx / uptime monitors."""
    ext = get_extension()
    usage = shutil.disk_usage(ext.settings.data_folder)
    return jsonify({
        'status': 'ok',
        'version': APP_VERSION,
        'auth_enabled': ext.settings.auth_enabled,
        'ffmpeg': bool(ext.compressor and ext.compressor.available()),
        'disk_free_mb': usage.free // (1024 * 1024),
        'users': ext.users.count() if ext.users else 0,
    })


@frame_extractor_bp.route('/help')
def help_page():
    """使用指南：核心流程 / 功能介绍 / 参数详解 / 算法细节 / 常见问题。"""
    ext = get_extension()
    settings = ext.settings
    # Algorithm notes are rendered from docs/algorithm.md so the page and the
    # document never drift apart.  Frozen builds ship the folder as data, so a
    # few candidate locations are probed.
    candidates = [
        os.path.join(BASE_DIR, 'docs', 'algorithm.md'),
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     '..', 'docs', 'algorithm.md'),
    ]
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        candidates.append(os.path.join(meipass, 'docs', 'algorithm.md'))
    algorithm_md = load_markdown_file(candidates)
    algorithm_html, algorithm_toc = render_markdown(algorithm_md or '')
    return render_template(
        'help.html',
        algorithm_html=algorithm_html,
        algorithm_toc=algorithm_toc,
        algorithm_available=bool(algorithm_md),
        limits={
            'max_frames': settings.max_frames,
            'min_frames': settings.min_frames,
            'default_frames': settings.default_frame_count,
            'max_video_mb': settings.max_content_length // (1024 * 1024),
            'max_images': settings.detect_max_images_per_job,
            'max_image_mb': round(settings.detect_max_image_bytes / 1048576, 1),
            'detect_ttl_hours': round(settings.detect_media_ttl_seconds / 3600),
            'max_reprocess_frames': settings.max_reprocess_frames,
            'concurrency': settings.max_concurrent_tasks,
            'compress_max_items': settings.compress_max_items,
            'compress_retention_days': settings.compress_retention_days,
        },
        defaults={
            'conf': settings.crop_conf_threshold,
            'iou': settings.crop_iou_threshold,
            'margin': settings.crop_margin,
            'frame_quality': settings.frame_quality,
            'video_exts': list(settings.allowed_extensions),
            'image_exts': list(settings.detect_allowed_image_exts),
        })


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

    # Optional YOLO crop (built-in or user-uploaded model); validated here
    # so bad options fail fast (400) before any file is written.
    crop_options = None
    if request.form.get('crop_cuvette', 'false').lower() == 'true':
        try:
            crop_options = _build_crop_options(ext, request.form)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400

    uid = current_user_id()
    try:
        ext.storage.check_upload(uid, request.content_length or 0)
    except StorageError as exc:
        return jsonify({'error': str(exc)}), exc.status

    # --- batch metadata (optional): one user action -> several videos ---
    batch_id = (request.form.get('batch_id') or '').strip() or None
    batch_index = None
    batch_size = None
    batch_name = (request.form.get('batch_name') or '').strip()[:120]
    if batch_id:
        try:
            validate_batch_id(batch_id)
        except ValueError:
            return jsonify({'error': '批次编号格式不正确'}), 400
        raw_index = (request.form.get('batch_index') or '').strip()
        raw_size = (request.form.get('batch_size') or '').strip()
        if raw_index.isdigit():
            batch_index = max(1, int(raw_index))
        if raw_size.isdigit():
            batch_size = max(1, int(raw_size))

    # Concentration: explicit form value wins, otherwise parsed from the
    # file name (e.g. '7.5.mp4' / '06b74004_8.mp4' -> 7.5 / 8).
    concentration = None
    conc_source = None
    raw_conc = (request.form.get('concentration') or '').strip()
    if raw_conc:
        try:
            concentration = normalize_concentration(raw_conc)
            conc_source = 'manual'
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
    if concentration is None:
        concentration = parse_concentration(file.filename)
        conc_source = 'filename' if concentration is not None else None

    task_id = tm.create_task(file.filename, frame_count, user_id=uid,
                             batch_id=batch_id, batch_index=batch_index,
                             batch_size=batch_size, batch_name=batch_name,
                             concentration=concentration)
    if conc_source == 'manual' and concentration is not None:
        tm.set_concentration(task_id, concentration, source='manual')
    upload_dir = os.path.join(settings.upload_folder, task_id)
    os.makedirs(upload_dir, exist_ok=True)
    source_name = safe_source_filename(file.filename)
    upload_path = os.path.join(upload_dir, source_name)

    try:
        file.save(upload_path)
        if not os.path.exists(upload_path) or os.path.getsize(upload_path) == 0:
            raise OSError('saved file is empty')
        tm.set_source_bytes(task_id, os.path.getsize(upload_path))
        # Remember the submission so an interrupted / failed task can be
        # re-run with exactly the same options (no re-upload needed).
        tm.set_params(task_id, {
            'frame_count': frame_count,
            'smart': smart,
            'crop_options': crop_options,
        })
        # The multipart Content-Length is only an estimate; re-check the
        # real size now that the bytes are on disk.
        ext.storage.check_upload(uid, 0)
    except StorageError as exc:
        tm.delete_task(task_id)
        shutil.rmtree(upload_dir, ignore_errors=True)
        return jsonify({'error': str(exc)}), exc.status
    except Exception:
        # Upload never started processing: remove record + partial files.
        tm.delete_task(task_id)
        shutil.rmtree(upload_dir, ignore_errors=True)
        return jsonify({'error': '视频上传失败，请重试'}), 400

    try:
        vp.start_processing(task_id, upload_path, frame_count, smart,
                            crop_options)
    except Exception as exc:
        tm.fail_task(task_id, f'无法启动处理：{exc}')
        return jsonify({'error': '服务繁忙，请稍后重试'}), 503

    return jsonify({'success': True, 'task_id': task_id,
                    'batch_id': batch_id,
                    'concentration': concentration,
                    'message': '上传成功，开始处理'}), 202
