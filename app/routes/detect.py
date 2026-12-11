"""Online detection tools.

Page
----
``GET  /detect``                       multi-image batch detect + history

Batch jobs (persisted — this is what the history list shows)
------------------------------------------------------------
``GET    /api/detect/options``         models + server-side defaults
``POST   /api/detect/jobs``            open a new job
``POST   /api/detect/jobs/<id>/images``    upload + detect ONE image
``POST   /api/detect/jobs/<id>/finalize``  close the job, compute summary
``GET    /api/detect/jobs``            paginated history list + stats
``GET    /api/detect/jobs/<id>``       full detail (per-image records)
``PATCH  /api/detect/jobs/<id>``       update the note
``DELETE /api/detect/jobs/<id>``       delete job + all its files
``POST   /api/detect/jobs/batch-delete``
``GET    /api/detect/jobs/<id>/download``          ZIP (layout selectable)
``GET    /api/detect/jobs/<id>/images/<n>/download`` single-image ZIP
``GET    /api/detect/jobs/<id>/detections.csv``    detection table
``GET    /api/detect/jobs/<id>/media/<path>``      stored images / crops

Legacy / ad-hoc
---------------
``POST /api/detect``                   one-shot detect, transient media
``GET  /api/tool-media/<id>/<path>``   serve that transient media
``POST /api/task/<id>/reprocess-crop`` re-run detection on a finished
                                       video task's frames and export ZIP
``GET  /api/task/<id>/reprocess-crop/<run>/file``
"""
import csv
import hashlib
import io
import json
import os
import re
import shutil
import time
import uuid
import zipfile

import cv2
import numpy as np
from flask import (abort, jsonify, render_template, request, Response,
                   send_file, send_from_directory)

from . import frame_extractor_bp
from .auth import current_user_id
from .tasks import _get_task_or_404
from ..extensions import get_extension
from ..services.annotate import draw_detections
from ..services.crop_stats import summarize_crop_stats
from ..services.cuvette_detector import (
    ROTATIONS, Detection, dedupe_detections, expand_box,
)
from ..services.dense_split import split_dense_boxes
from ..services import orientation as orient
from ..services.detect_export import build_batch_jobs_zip, build_image_zip, \
    build_job_zip, job_csv_text
from ..services.gradient import build_gradient
from ..services.model_registry import ModelRegistryError
from ..services.storage import StorageError
from ..services.task_manager import TaskStatus
from ..utils.validation import safe_video_stem, validate_task_id

_MEDIA_ID_RE = re.compile(r'^[A-Za-z0-9_-]{6,64}$')
_MEDIA_PATH_RE = re.compile(r'^[A-Za-z0-9_.\-]+(/[A-Za-z0-9_.\-]+)*$')
_JOB_ID_RE = re.compile(r'^[0-9a-f]{32}$')
_IMAGE_EXT_RE = re.compile(r'\.([A-Za-z0-9]{1,10})$')


def _parse_float(raw, default, low, high):
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return min(high, max(low, value))


def _parse_bool(raw, default=False):
    if raw is None:
        return default
    return str(raw).strip().lower() in ('1', 'true', 'yes', 'on')


def _save_jpeg(path, bgr, quality):
    ok, buf = cv2.imencode('.jpg', bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        return False
    with open(path, 'wb') as f:
        f.write(buf.tobytes())
    return True


def _read_frame(path):
    """Read an image via Python open() + imdecode (unicode-safe)."""
    with open(path, 'rb') as f:
        return cv2.imdecode(np.frombuffer(f.read(), np.uint8),
                            cv2.IMREAD_COLOR)


def _validate_job_id(job_id):
    if not isinstance(job_id, str) or not _JOB_ID_RE.match(job_id):
        abort(400)
    return job_id


def _store():
    return get_extension().detect_jobs


def _cleanup_tool_media(settings) -> int:
    root = os.path.join(settings.archive_folder, 'tool_media')
    if not os.path.isdir(root):
        return 0
    now = time.time()
    ttl = settings.detect_media_ttl_seconds
    removed = 0
    for name in os.listdir(root):
        path = os.path.join(root, name)
        try:
            if now - os.path.getmtime(path) > ttl:
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
        except OSError:
            pass
    return removed


def _write_media_meta(base: str) -> None:
    with open(os.path.join(base, 'meta.json'), 'w', encoding='utf-8') as fh:
        json.dump({'user_id': current_user_id()}, fh)


def _media_owned(base: str) -> bool:
    if not get_extension().settings.auth_enabled:
        return True
    try:
        with open(os.path.join(base, 'meta.json'), encoding='utf-8') as fh:
            meta = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return False
    return meta.get('user_id') == current_user_id()


def _resolve_model(ext, model_id):
    """Return the model record for ``model_id`` (or the default one)."""
    registry = ext.registry
    return registry.get(model_id) if model_id else registry.get_default()


def _split_merged(img, dets):
    """Cut boxes that cover several side-by-side cuvettes into one box each.

    A dense strip of cuvettes (10+ in one image) is only ~50 px wide per
    cuvette inside the network's 640 px canvas, so the model returns merged
    boxes of 2-6 cuvettes.  ``dense_split`` measures the dark seams between
    the cuvettes and cuts those boxes, which turns "4 boxes / 11 cuvettes"
    back into 11 crops.  Returns ``(detections, info)``; ``info`` is None
    when nothing had to be cut.
    """
    if not dets:
        return dets, None
    parts = split_dense_boxes(img, [d.box for d in dets])
    if not any(p.split for p in parts):
        return dets, None
    out = []
    for p in parts:
        src = dets[p.source]
        d = Detection(src.class_name, src.conf, p.box,
                      rotation=getattr(src, 'rotation', 0),
                      scale=getattr(src, 'scale', 1.0),
                      cls_id=getattr(src, 'cls_id', None))
        out.append(d)
    out.sort(key=lambda d: (d.box[0], d.box[1]))
    merged = sum(1 for p in parts if p.total > 1 and p.index == 1)
    return out, {'merged_boxes': merged, 'before': len(dets),
                 'detections': len(out)}


def _run_detector(ext, rec, img, *, conf, iou, enhance, auto_tta=None,
                  dense=True):
    """Run YOLO on one BGR image; detections sorted by confidence desc.

    Default (``enhance=False``) does one fast identity-view pass.  When that
    pass finds nothing and ``auto_tta_on_miss`` is enabled, a light
    multi-rotation + multi-scale rescue pass runs automatically — this
    recovers sideways / close-up crops that the identity view misses, which
    is the common case when feeding an already-cropped cuvette image back
    into the detector.  ``enhance=True`` uses the full TTA grid directly.
    """
    settings = ext.settings
    detector = ext.registry.detector(rec['id'])
    rescued = False
    if enhance:
        dets = detector.detect(
            img, rotations=None, scales=None,
            conf_thres=conf, iou_thres=iou)
    else:
        dets = detector.detect(
            img, rotations=(0,), scales=(1.0,),
            conf_thres=conf, iou_thres=iou)
        use_fallback = (auto_tta if auto_tta is not None
                        else settings.auto_tta_on_miss)
        if not dets and use_fallback:
            rescue = detector.detect(
                img, rotations=tuple(ROTATIONS),
                scales=tuple(settings.tta_fallback_scales),
                conf_thres=conf, iou_thres=iou)
            dets = dedupe_detections(dets + rescue, iou)
            rescued = bool(dets)
    info = None
    if dense:
        dets, info = _split_merged(img, dets)
    dets.sort(key=lambda d: -d.conf)
    return dets, rescued, info


def _thumb(bgr, width):
    """Downscale for grid / history previews (never enlarges)."""
    h, w = bgr.shape[:2]
    if w <= width:
        return bgr
    scale = width / float(w)
    return cv2.resize(bgr, (width, max(1, int(round(h * scale)))),
                      interpolation=cv2.INTER_AREA)


def _apply_crop_rotation(bgr, rotate: str):
    """Rotate a crop before saving; delegates to
    :func:`orientation.rotate_crop`.

    ``auto`` uprights a landscape crop from the solution position;
    portrait crops are untouched. Returns ``(rotated, applied_bool)``.
    """
    return orient.rotate_crop(bgr, str(rotate or 'auto'))


# ----------------------------------------------------------------------
# pages
# ----------------------------------------------------------------------

@frame_extractor_bp.route('/detect')
def detect_page():
    settings = get_extension().settings
    return render_template(
        'detect.html',
        default_conf=settings.crop_conf_threshold,
        default_iou=settings.crop_iou_threshold,
        default_margin=settings.crop_margin,
        defaults_image_exts=' / '.join(
            e.upper() for e in settings.detect_allowed_image_exts),
    )


@frame_extractor_bp.route('/api/detect/options', methods=['GET'])
def detect_options():
    """Everything the detect page needs to render its controls."""
    ext = get_extension()
    settings = ext.settings
    models = ext.registry.list()
    default = next((m for m in models if m['default']),
                   models[0] if models else None)
    return jsonify({
        'models': models,
        'default_model_id': default['id'] if default else '',
        'defaults': {
            'conf': settings.crop_conf_threshold,
            'iou': settings.crop_iou_threshold,
            'margin': settings.crop_margin,
            'enhance': False,
        },
        'limits': {
            'max_images': settings.detect_max_images_per_job,
            'max_image_mb': round(settings.detect_max_image_bytes / 1048576, 1),
            'exts': list(settings.detect_allowed_image_exts),
        },
    })


# ----------------------------------------------------------------------
# batch jobs
# ----------------------------------------------------------------------

@frame_extractor_bp.route('/api/detect/jobs', methods=['POST'])
def create_detect_job():
    ext = get_extension()
    settings = ext.settings
    store = _store()
    body = request.get_json(silent=True, force=True) or {}

    model_id = (body.get('model_id') or '').strip() or None
    try:
        rec = _resolve_model(ext, model_id)
    except ModelRegistryError as exc:
        return jsonify({'error': f'模型不可用: {exc}'}), 400

    conf = _parse_float(body.get('conf'), settings.crop_conf_threshold,
                        0.05, 0.95)
    iou = _parse_float(body.get('iou'), settings.crop_iou_threshold,
                       0.05, 0.95)
    margin = _parse_float(body.get('margin'), settings.crop_margin, 0.0, 0.5)
    enhance = _parse_bool(body.get('enhance'))
    dense_raw = body.get('dense')
    dense = True if dense_raw is None else _parse_bool(dense_raw)
    # io filters: only keep detections above these (off by default)
    min_conf = _parse_float(body.get('min_conf'), 0.0, 0.0, 0.95)
    max_det = int(_parse_float(body.get('max_det'), 0, 0, 500))
    rotate = (str(body.get('rotate') or 'auto').strip()
              .lower() or 'auto')
    if rotate not in ('auto', 'none', '0', '90', '180', '270'):
        rotate = 'auto'

    job = store.create(
        model_id=rec['id'],
        model_name=rec.get('name') or rec['id'],
        model_format=rec.get('format', 'v8'),
        params={
            'conf': conf, 'iou': iou, 'margin': margin, 'enhance': enhance,
            'dense': dense,
            'min_conf': min_conf, 'max_det': max_det, 'rotate': rotate,
        },
        note=(body.get('note') or ''),
        user_id=current_user_id(),
    )
    return jsonify({
        'success': True,
        'job_id': job['job_id'],
        'model': job['model_name'],
        'class_names': list(rec.get('class_names') or []),
        'params': job['params'],
        'media_prefix': f"/api/detect/jobs/{job['job_id']}/media",
        'max_images': settings.detect_max_images_per_job,
    }), 201


@frame_extractor_bp.route('/api/detect/jobs/<job_id>/images', methods=['POST'])
def add_detect_job_image(job_id):
    """Upload one image, run detection, persist the result immediately."""
    _validate_job_id(job_id)
    ext = get_extension()
    settings = ext.settings
    store = _store()
    uid = current_user_id()
    job = store.get(job_id, user_id=uid)
    if not job:
        return jsonify({'error': '识别任务不存在或已被删除'}), 404
    if len(job.get('images') or []) >= settings.detect_max_images_per_job:
        return jsonify({'error': f"单个任务最多 {settings.detect_max_images_per_job} 张图片"}), 400

    file = request.files.get('image')
    if file is None or not file.filename:
        return jsonify({'error': '未选择图片'}), 400
    try:
        ext.storage.check_upload(uid, request.content_length or 0)
    except StorageError as exc:
        return jsonify({'error': str(exc)}), exc.status
    data = file.read()
    if not data:
        return jsonify({'error': '图片内容为空'}), 400
    if len(data) > settings.detect_max_image_bytes:
        return jsonify({'error': f"图片过大（{len(data) / 1048576:.1f}MB），"
                                 f"上限 {settings.detect_max_image_bytes / 1048576:.0f}MB"}), 413
    try:
        ext.storage.check_upload(uid, len(data))
    except StorageError as exc:
        return jsonify({'error': str(exc)}), exc.status

    ext_match = _IMAGE_EXT_RE.search(file.filename or '')
    suffix = (ext_match.group(1).lower() if ext_match else 'jpg')
    if suffix not in settings.detect_allowed_image_exts:
        suffix = 'jpg'
    if suffix == 'jpeg':
        suffix = 'jpg'

    img = orient.decode_image_bgr(data)
    if img is None:
        return jsonify({'error': '无法解析图片（支持 '
                                 + ' / '.join(settings.detect_allowed_image_exts)
                                 + '）'}), 400

    index = len(job.get('images') or []) + 1
    stem = safe_video_stem(file.filename, fallback='image')
    key = f'{index:03d}_{stem}'
    store.ensure_dirs(job_id)
    os.makedirs(os.path.join(store.crops_dir(job_id), key), exist_ok=True)

    params = job.get('params') or {}
    conf = float(params.get('conf', settings.crop_conf_threshold))
    iou = float(params.get('iou', settings.crop_iou_threshold))
    enhance = bool(params.get('enhance'))
    margin = float(params.get('margin', settings.crop_margin))
    min_conf = float(params.get('min_conf', 0.0) or 0.0)
    max_det = int(params.get('max_det', 0) or 0)
    rotate = (str(params.get('rotate') or 'auto').strip().lower() or 'auto')

    started = time.time()
    record = {
        'index': index, 'name': file.filename, 'key': key,
        'size': len(data),
        'width': int(img.shape[1]), 'height': int(img.shape[0]),
        'status': 'ok', 'error': None,
        'detections': [], 'crops': [],
        'skipped_small': 0, 'filtered': 0, 'tta_rescued': False,
    }
    try:
        rec = _resolve_model(ext, job.get('model_id'))
        dense = bool(params.get('dense', True))
        dets, rescued, dense_info = _run_detector(
            ext, rec, img, conf=conf, iou=iou, enhance=enhance, dense=dense)
        record['tta_rescued'] = rescued
        record['dense_split'] = dense_info
        total_found = len(dets)
        if min_conf > 0:
            dets = [d for d in dets if d.conf >= min_conf]
        if max_det > 0:
            dets = dets[:max_det]
        record['filtered'] = total_found - len(dets)

        # original (verbatim bytes -> no re-encode, no quality loss)
        img_rel = f'images/{key}.{suffix}'
        with open(os.path.join(store.job_dir(job_id), 'images',
                               f'{key}.{suffix}'), 'wb') as fh:
            fh.write(data)
        record['image'] = img_rel

        os.makedirs(store.annotated_dir(job_id), exist_ok=True)
        os.makedirs(os.path.join(store.job_dir(job_id), 'thumbs'),
                    exist_ok=True)
        annotated = draw_detections(img, dets)
        _save_jpeg(os.path.join(store.annotated_dir(job_id), f'{key}.jpg'),
                   annotated, settings.frame_quality)
        record['annotated'] = f'annotated/{key}.jpg'
        _save_jpeg(os.path.join(store.job_dir(job_id), 'thumbs',
                                f'{key}.jpg'),
                   _thumb(annotated, settings.detect_thumb_width),
                   settings.frame_quality)
        record['thumb'] = f'thumbs/{key}.jpg'

        crops = []
        for i, d in enumerate(dets):
            x1, y1, x2, y2 = expand_box(d.box, img.shape, margin)
            if x2 - x1 < settings.crop_min_side \
                    or y2 - y1 < settings.crop_min_side:
                record['skipped_small'] += 1
                continue
            crop_img = img[y1:y2, x1:x2]
            crop_img, rotated = _apply_crop_rotation(crop_img, rotate)
            fname = f'{i + 1:02d}_{safe_video_stem(d.class_name, "item")}.jpg'
            rel = f'crops/{key}/{fname}'
            if _save_jpeg(os.path.join(store.job_dir(job_id), *rel.split('/')),
                          crop_img, settings.frame_quality):
                ch, cw = crop_img.shape[:2]
                crops.append({
                    'file': rel, 'name': fname, 'class': d.class_name,
                    'conf': round(float(d.conf), 3),
                    'box': [int(round(v)) for v in d.box],
                    'crop_box': [x1, y1, x2, y2],
                    'w': cw, 'h': ch,
                    'rotated': rotated,
                })
        record['crops'] = crops
        record['count'] = len(crops)
        record['detections'] = [
            {'class': d.class_name, 'conf': round(float(d.conf), 3),
             'box': [int(round(v)) for v in d.box]}
            for d in dets]
        record['total_detections'] = len(dets)
    except ModelRegistryError as exc:
        record.update({'status': 'error', 'error': f'模型不可用: {exc}'})
    except Exception as exc:                      # noqa: BLE001 - report to UI
        record.update({'status': 'error',
                       'error': f'{type(exc).__name__}: {exc}'})

    record.setdefault('count', 0)
    record.setdefault('total_detections', len(record.get('detections') or []))
    record['elapsed_ms'] = int((time.time() - started) * 1000)

    stored = store.add_image(job_id, record)
    return jsonify({
        'success': record['status'] == 'ok',
        'job_id': job_id,
        'image': stored,
        'media_prefix': f'/api/detect/jobs/{job_id}/media',
        'summary': (store.get(job_id, user_id=uid) or {}).get('summary'),
    })


@frame_extractor_bp.route('/api/detect/jobs/<job_id>/finalize',
                          methods=['POST'])
def finalize_detect_job(job_id):
    _validate_job_id(job_id)
    store = _store()
    job = store.finalize(job_id, user_id=current_user_id())
    if not job:
        return jsonify({'error': '识别任务不存在'}), 404
    return jsonify({'success': True, 'job': job})


@frame_extractor_bp.route('/api/detect/jobs', methods=['GET'])
def list_detect_jobs():
    store = _store()
    try:
        limit = min(max(1, int(request.args.get('limit', 12))), 100)
        offset = max(0, int(request.args.get('offset', 0)))
    except (TypeError, ValueError):
        limit, offset = 12, 0
    filters = {
        'q': (request.args.get('q') or '').strip() or None,
        'status': (request.args.get('status') or '').strip() or None,
        'date_from': (request.args.get('date_from') or '').strip() or None,
        'date_to': (request.args.get('date_to') or '').strip() or None,
    }
    uid = current_user_id()
    page, total = store.query(limit=limit, offset=offset, user_id=uid,
                              **filters)
    return jsonify({
        'jobs': [store.to_summary(j) for j in page],
        'count': len(page),
        'total': total,
        'stats': store.stats(user_id=uid, **filters),
    })


@frame_extractor_bp.route('/api/detect/jobs/export-csv', methods=['GET'])
def export_detect_jobs_csv():
    """Record-level CSV of every online-detect job matching the filters."""
    store = _store()
    filters = {
        'q': (request.args.get('q') or '').strip() or None,
        'status': (request.args.get('status') or '').strip() or None,
        'date_from': (request.args.get('date_from') or '').strip() or None,
        'date_to': (request.args.get('date_to') or '').strip() or None,
    }
    jobs, _total = store.query(limit=0, offset=0,
                               user_id=current_user_id(), **filters)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(['任务ID', '状态', '开始时间', '完成时间', '模型',
                     '置信度', 'IoU', '外扩边距', '多角度增强',
                     '图片数', '成功', '失败', '有检出', '未检出',
                     '检出目标数', '裁剪数', '平均置信度', '备注', '图片名称'])
    for job in jobs:
        s = job.get('summary') or {}
        p = job.get('params') or {}
        writer.writerow([
            job.get('job_id'), job.get('status'), job.get('created_at'),
            job.get('finished_at'), job.get('model_name'),
            p.get('conf'), p.get('iou'), p.get('margin'),
            '是' if p.get('enhance') else '否',
            s.get('images', 0), s.get('images_ok', 0), s.get('images_failed', 0),
            s.get('images_detected', 0), s.get('images_empty', 0),
            s.get('total_detections', 0), s.get('total_crops', 0),
            (s.get('conf') or {}).get('mean', ''),
            job.get('note') or '',
            ' | '.join(im.get('name') or '' for im in job.get('images') or []),
        ])
    return Response(
        '\ufeff' + buf.getvalue(), mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition':
                 'attachment; filename="detect_records.csv"'})


@frame_extractor_bp.route('/api/detect/jobs/<job_id>', methods=['GET'])
def get_detect_job(job_id):
    _validate_job_id(job_id)
    store = _store()
    job = store.get(job_id, user_id=current_user_id())
    if not job:
        return jsonify({'error': '识别任务不存在'}), 404
    # Normalise legacy media paths (bare file names) so every <img> resolves.
    for im in job.get('images') or []:
        for field in ('image', 'annotated', 'thumb'):
            if im.get(field):
                im[field] = store.normalize_rel(job_id, im[field])
    job['media_prefix'] = f'/api/detect/jobs/{job_id}/media'
    return jsonify(job)


@frame_extractor_bp.route('/api/detect/jobs/<job_id>', methods=['PATCH'])
def update_detect_job(job_id):
    _validate_job_id(job_id)
    store = _store()
    body = request.get_json(silent=True, force=True) or {}
    note = body.get('note')
    if note is None:
        return jsonify({'error': '缺少 note 字段'}), 400
    if not store.update_note(job_id, str(note),
                             user_id=current_user_id()):
        return jsonify({'error': '识别任务不存在'}), 404
    return jsonify({'success': True, 'note': str(note).strip()[:500]})


@frame_extractor_bp.route('/api/detect/jobs/<job_id>', methods=['DELETE'])
def delete_detect_job(job_id):
    _validate_job_id(job_id)
    ext = get_extension()
    store = _store()
    if ext.settings.auth_enabled:
        uid = current_user_id()
        job = store.get(job_id)
        if job and job.get('user_id') != uid:
            abort(404)
        store.delete(job_id, user_id=uid)
    else:
        store.delete(job_id)
    return jsonify({'success': True})


@frame_extractor_bp.route('/api/detect/jobs/batch-delete', methods=['POST'])
def batch_delete_detect_jobs():
    body = request.get_json(silent=True, force=True) or {}
    ids = [str(i) for i in body.get('ids', []) if str(i).strip()]
    if not ids:
        return jsonify({'error': '未选择记录'}), 400
    store = _store()
    uid = current_user_id()
    deleted = 0
    for job_id in ids[:200]:
        if _JOB_ID_RE.match(job_id) and store.get(job_id, user_id=uid):
            store.delete(job_id, user_id=uid)
            deleted += 1
    return jsonify({'success': True, 'deleted': deleted})


# ----------------------------------------------------------------------
# downloads
# ----------------------------------------------------------------------

def _export_cache_path(store, job_id, key: str) -> str:
    """Deterministic cache path; the job's ``updated_at`` invalidates it."""
    folder = store.exports_dir(job_id)
    os.makedirs(folder, exist_ok=True)
    stamp = (store.get(job_id) or {}).get('updated_at') or ''
    digest = hashlib.sha1(f'{key}|{stamp}'.encode('utf-8')).hexdigest()[:12]
    return os.path.join(folder, f'{digest}.zip')


@frame_extractor_bp.route('/api/detect/jobs/<job_id>/download', methods=['GET'])
def download_detect_job(job_id):
    _validate_job_id(job_id)
    ext = get_extension()
    store = ext.detect_jobs
    job = store.get(job_id, user_id=current_user_id())
    if not job:
        return jsonify({'error': '识别任务不存在'}), 404
    if not (job.get('images') or []):
        return jsonify({'error': '该记录没有可下载的图片'}), 409

    layout = (request.args.get('layout') or 'class').strip()
    if layout not in ('class', 'image', 'flat'):
        layout = 'class'
    include_annotated = _parse_bool(request.args.get('annotated'), True)
    include_labels = _parse_bool(request.args.get('labels'), True)

    # Optional subset: ?indices=1,3,5 (used by "只下载当前筛选出的图片").
    subset = None
    raw_indices = (request.args.get('indices') or '').strip()
    if raw_indices:
        wanted = set()
        for chunk in raw_indices.split(','):
            chunk = chunk.strip()
            if chunk.isdigit():
                wanted.add(int(chunk))
        if wanted:
            subset = [im for im in job['images']
                      if int(im.get('index') or 0) in wanted]
            if not subset:
                return jsonify({'error': '所选图片在任务中不存在'}), 404

    # Optional crop-level subset: ?crops=crops/001_x/01_item.jpg,... (used
    # by "只下载勾选的裁剪图").
    crop_files = None
    raw_crops = (request.args.get('crops') or '').strip()
    if raw_crops:
        crop_files = [c.strip() for c in raw_crops.split(',') if c.strip()]
        existing = {c.get('file') for im in job.get('images') or []
                    for c in im.get('crops') or []}
        missing = [c for c in crop_files if c not in existing]
        if missing:
            return jsonify({'error': f'所选裁剪图不存在：{missing[0]}'}), 404

    cache_key = (f'{job_id}|{layout}|{int(include_annotated)}|'
                 f'{int(include_labels)}|{raw_indices}|{raw_crops}')
    path = _export_cache_path(store, job_id, cache_key)
    if not os.path.isfile(path):
        build_job_zip(job, store.job_dir(job_id), path, layout=layout,
                      include_annotated=include_annotated,
                      include_labels=include_labels, images=subset,
                      crop_files=crop_files)
    label = safe_video_stem(job.get('model_name') or 'detect', 'detect')
    name = f"detect_{job_id[:8]}_{label}_{layout}.zip"
    return send_file(path, mimetype='application/zip', as_attachment=True,
                     download_name=name, conditional=True)


@frame_extractor_bp.route('/api/detect/jobs/<job_id>/images/<int:index>/download',
                          methods=['GET'])
def download_detect_job_image(job_id, index):
    _validate_job_id(job_id)
    store = _store()
    job = store.get(job_id, user_id=current_user_id())
    if not job:
        return jsonify({'error': '识别任务不存在'}), 404
    image = next((im for im in job.get('images') or []
                  if int(im.get('index') or 0) == index), None)
    if not image:
        return jsonify({'error': '图片不存在'}), 404

    include_annotated = _parse_bool(request.args.get('annotated'), True)
    cache_key = f'img{index}|{int(include_annotated)}'
    path = _export_cache_path(store, job_id, cache_key)
    if not os.path.isfile(path):
        build_image_zip(job, image, store.job_dir(job_id), path,
                        include_annotated=include_annotated)
    stem = safe_video_stem(image.get('name') or f'image{index}', 'image')
    return send_file(path, mimetype='application/zip', as_attachment=True,
                     download_name=f'{job_id[:8]}_{index:03d}_{stem}.zip')


@frame_extractor_bp.route('/api/detect/jobs/<job_id>/detections.csv',
                          methods=['GET'])
def download_detect_job_csv(job_id):
    _validate_job_id(job_id)
    store = _store()
    job = store.get(job_id, user_id=current_user_id())
    if not job:
        return jsonify({'error': '识别任务不存在'}), 404
    text = job_csv_text(job)
    return Response(
        text, mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition':
                 f'attachment; filename="detections_{job_id[:8]}.csv"'})


@frame_extractor_bp.route('/api/detect/jobs/batch-download', methods=['GET'])
def batch_download_detect_jobs():
    """ZIP spanning several records.

    ``mode=crops``  every crop of every selected record, all flat inside a
                    single ``crops/`` folder (name collisions get suffixes).
    ``mode=all``    each record gets its own ``job_<id8>/`` folder with the
                    complete export.
    """
    raw = request.args.get('ids') or ''
    ids = [i.strip() for i in raw.split(',') if _JOB_ID_RE.match(i.strip())]
    if not ids:
        return jsonify({'error': '未选择任何记录'}), 400
    ext = get_extension()
    store = ext.detect_jobs
    uid = current_user_id()
    jobs = []
    for jid in ids[:100]:
        job = store.get(jid, user_id=uid)
        if job and (job.get('images') or []):
            jobs.append(job)
    if not jobs:
        return jsonify({'error': '所选记录不存在或没有可下载的图片'}), 404

    mode = (request.args.get('mode') or 'crops').strip()
    if mode not in ('crops', 'all'):
        mode = 'crops'
    layout = (request.args.get('layout') or 'flat').strip()
    if layout not in ('class', 'image', 'flat'):
        layout = 'flat'

    digest = hashlib.sha1(
        f'batch|{",".join(sorted(ids))}|{mode}|{layout}'
        .encode('utf-8')).hexdigest()[:16]
    folder = os.path.join(ext.settings.archive_folder, 'detect_batch')
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f'{digest}.zip')
    if not os.path.isfile(path):
        build_batch_jobs_zip(jobs, store, path, mode=mode, layout=layout)
    label = '裁剪图' if mode == 'crops' else '全部内容'
    return send_file(path, mimetype='application/zip', as_attachment=True,
                     download_name=f'detect_batch_{len(jobs)}条_{label}.zip',
                     conditional=True)


@frame_extractor_bp.route('/api/detect/jobs/<job_id>/gradient',
                          methods=['POST'])
def create_detect_gradient(job_id):
    """Generate a concentration-gradient figure from picked crops.

    Body: ``items`` [{im_index, crop_file, concentration}], ``unit``,
    ``label_position``, ``font_size``, ``background``, ``scale``.
    The resulting PNG is stored under ``gradients/<run_id>/`` inside the job
    folder and attached to the job record (``job['gradients']``).
    """
    _validate_job_id(job_id)
    ext = get_extension()
    store = ext.detect_jobs
    job = store.get(job_id, user_id=current_user_id())
    if not job:
        return jsonify({'error': '识别任务不存在'}), 404

    body = request.get_json(silent=True, force=True) or {}
    raw_items = body.get('items') or []
    if not isinstance(raw_items, list) or len(raw_items) < 2:
        return jsonify({'error': '至少需要 2 个不同浓度的比色皿'}), 400

    images = {int(im.get('index')): im
              for im in job.get('images') or [] if im.get('status') == 'ok'}
    items = []
    seen = set()
    for raw in raw_items:
        try:
            im_index = int(raw.get('im_index'))
            concentration = float(raw.get('concentration'))
        except (TypeError, ValueError):
            return jsonify({'error': '浓度必须是数字'}), 400
        if concentration < 0:
            return jsonify({'error': '浓度不能为负数'}), 400
        crop_file = str(raw.get('crop_file') or '').strip()
        im = images.get(im_index)
        crop = next((c for c in (im or {}).get('crops') or []
                     if c.get('file') == crop_file), None)
        if im is None or crop is None:
            return jsonify({
                'error': f'裁剪图 {crop_file} 不属于该识别记录'}), 400
        key = (im_index, crop_file)
        if key in seen:
            continue
        seen.add(key)
        items.append({
            'image_path': os.path.join(store.job_dir(job_id),
                                       *crop_file.split('/')),
            'concentration': concentration,
            'rotate': str(raw.get('rotate') or 'auto'),
        })
    if len(items) < 2:
        return jsonify({'error': '至少需要 2 个不同浓度的比色皿'}), 400
    items.sort(key=lambda it: it['concentration'])

    unit = str(body.get('unit') or '').strip()
    for it in items:
        it['label'] = (f"{it['concentration']:g}"
                       + (f" {unit}" if unit else ""))

    try:
        meta = build_gradient(
            items,
            os.path.join(store.job_dir(job_id), 'gradients'),
            label_position=str(body.get('label_position') or 'below'),
            font_size=int(body.get('font_size') or 30),
            background=str(body.get('background') or 'black'),
            unit=unit,
            scale=int(body.get('scale') or 2),
            gap=int(body.get('gap')) if body.get('gap') is not None else 14,
            label_offset_x=int(body.get('label_offset_x') or 0),
            label_offset_y=int(body.get('label_offset_y') or 0))
    except (TypeError, ValueError) as exc:
        return jsonify({'error': f'参数错误：{exc}'}), 400
    except RuntimeError as exc:
        return jsonify({'error': str(exc)}), 400

    grads = job.setdefault('gradients', [])
    grads.append(meta)
    store.save(job)

    # meta['url'] stays job-relative (gradients/<run_id>/gradient.png);
    # the client prefixes it with the media endpoint.
    meta['job_id'] = job_id
    return jsonify({'success': True, **meta}), 201


@frame_extractor_bp.route('/api/detect/jobs/<job_id>/gradients/<run_id>',
                          methods=['DELETE'])
def delete_detect_gradient(job_id, run_id):
    """Remove one generated gradient figure from a detect job."""
    _validate_job_id(job_id)
    if not re.fullmatch(r'[0-9a-f]{12}', run_id or ''):
        abort(400)
    store = _store()
    job = store.get(job_id, user_id=current_user_id())
    if not job:
        return jsonify({'error': '识别任务不存在'}), 404
    grads = job.get('gradients') or []
    kept = [g for g in grads if g.get('run_id') != run_id]
    if len(kept) == len(grads):
        return jsonify({'error': '该梯度图不存在'}), 404
    job['gradients'] = kept
    store.save(job)
    # Best-effort cleanup of the figure folder (cached exports keep working).
    folder = os.path.join(store.job_dir(job_id), 'gradients', run_id)
    if os.path.isdir(folder):
        shutil.rmtree(folder, ignore_errors=True)
    return jsonify({'success': True})


@frame_extractor_bp.route('/api/detect/jobs/<job_id>/media/<path:subpath>',
                          methods=['GET'])
def detect_job_media(job_id, subpath):
    _validate_job_id(job_id)
    if not _MEDIA_PATH_RE.match(subpath) or '..' in subpath.split('/'):
        abort(400)
    store = _store()
    if not store.get(job_id, user_id=current_user_id()):
        abort(404)
    base = store.job_dir(job_id)
    if not os.path.isdir(base):
        abort(404)
    return send_from_directory(base, subpath)


# ----------------------------------------------------------------------
# legacy one-shot detect (no persistence)
# ----------------------------------------------------------------------

@frame_extractor_bp.route('/api/detect', methods=['POST'])
def detect_image():
    ext = get_extension()
    settings = ext.settings
    _cleanup_tool_media(settings)
    file = request.files.get('image')
    if file is None or not file.filename:
        return jsonify({'error': '未选择图片'}), 400
    data = file.read()
    img = orient.decode_image_bgr(data)
    if img is None:
        return jsonify({'error': '无法解析图片（支持 JPG/PNG/BMP）'}), 400

    model_id = (request.form.get('model_id') or '').strip() or None
    try:
        rec = _resolve_model(ext, model_id)
        conf = _parse_float(request.form.get('conf'),
                            settings.crop_conf_threshold, 0.05, 0.95)
        iou = _parse_float(request.form.get('iou'),
                           settings.crop_iou_threshold, 0.05, 0.95)
    except ModelRegistryError as exc:
        return jsonify({'error': f'模型不可用: {exc}'}), 400
    margin = _parse_float(request.form.get('margin'),
                          settings.crop_margin, 0.0, 0.5)
    enhance = _parse_bool(request.form.get('enhance'))
    dense_raw = request.form.get('dense')
    dense = True if dense_raw is None else _parse_bool(dense_raw)

    dets, _rescued, dense_info = _run_detector(
        ext, rec, img, conf=conf, iou=iou, enhance=enhance, dense=dense)

    media_id = uuid.uuid4().hex
    base = os.path.join(settings.archive_folder, 'tool_media', media_id)
    os.makedirs(os.path.join(base, 'crops'), exist_ok=True)
    _write_media_meta(base)
    crops = []
    for i, d in enumerate(dets):
        x1, y1, x2, y2 = expand_box(d.box, img.shape, margin)
        if x2 - x1 < settings.crop_min_side or y2 - y1 < settings.crop_min_side:
            continue
        crop = img[y1:y2, x1:x2]
        fname = f'{i + 1:02d}_{d.class_name}.jpg'
        if _save_jpeg(os.path.join(base, 'crops', fname), crop,
                      settings.frame_quality):
            crops.append({'file': f'crops/{fname}',
                          'class': d.class_name,
                          'conf': round(d.conf, 3),
                          'box': [int(round(v)) for v in d.box]})
    _save_jpeg(os.path.join(base, 'annotated.jpg'),
               draw_detections(img, dets), settings.frame_quality)

    return jsonify({
        'success': True,
        'media_id': media_id,
        'model': rec.get('name'),
        'annotated': f'/api/tool-media/{media_id}/annotated.jpg',
        'detections': [
            {'class': d.class_name, 'conf': round(d.conf, 3),
             'box': [int(round(v)) for v in d.box]}
            for d in dets],
        'crops': crops,
        'count': len(crops),
        'total_detections': len(dets),
    })


@frame_extractor_bp.route('/api/tool-media/<media_id>/<path:subpath>',
                          methods=['GET'])
def tool_media_file(media_id, subpath):
    if not _MEDIA_ID_RE.match(media_id) or not _MEDIA_PATH_RE.match(subpath) \
            or '..' in subpath.split('/'):
        abort(400)
    ext = get_extension()
    base = os.path.join(ext.settings.archive_folder, 'tool_media', media_id)
    if not _media_owned(base):
        abort(404)
    return send_from_directory(base, subpath)


# ----------------------------------------------------------------------
# re-process a finished video task's frames
# ----------------------------------------------------------------------

def _resolve_classes(registry, model_id, raw_classes):
    rec = registry.get(model_id) if model_id else registry.get_default()
    classes = [c.strip() for c in (raw_classes or '').split(',') if c.strip()]
    valid = set(rec.get('class_names') or [])
    unknown = [c for c in classes if c not in valid]
    if unknown:
        raise ValueError(
            f'类别 {", ".join(unknown)} 不在模型「{rec["name"]}」中，'
            f'可用类别: {", ".join(sorted(valid))}')
    if not classes:
        classes = [rec['class_names'][0]]
    return rec, classes


@frame_extractor_bp.route('/api/task/<task_id>/reprocess-crop',
                          methods=['POST'])
def reprocess_crop(task_id):
    """Re-run YOLO detection on a completed task's saved frames and build a
    fresh crop ZIP (with the model / classes / mode of your choice)."""
    try:
        validate_task_id(task_id)
    except ValueError:
        abort(400)
    ext, task = _get_task_or_404(task_id)
    if task['status'] != TaskStatus.COMPLETED:
        return jsonify({'error': '任务未完成，无法重新识别'}), 409
    settings = ext.settings
    _cleanup_tool_media(settings)

    body = request.get_json(silent=True, force=True) or {}
    model_id = (body.get('model_id') or '').strip() or None
    try:
        rec, classes = _resolve_classes(ext.registry, model_id,
                                        body.get('classes') or '')
        conf = _parse_float(body.get('conf'),
                            settings.crop_conf_threshold, 0.05, 0.95)
        detector = ext.registry.detector(model_id)
    except (ModelRegistryError, ValueError) as exc:
        return jsonify({'error': str(exc)}), 400

    mode = (body.get('mode') or 'single').strip()
    if mode not in ('single', 'multi'):
        return jsonify({'error': '裁剪模式只支持 single 或 multi'}), 400
    margin = _parse_float(body.get('margin'),
                          settings.crop_margin, 0.0, 0.5)
    annotate = bool(body.get('annotate'))
    enhance = bool(body.get('enhance'))
    rotate = str(body.get('rotate') or 'auto')
    try:
        max_frames = max(1, min(int(body.get('max_frames')
                                    or settings.max_reprocess_frames), 500))
    except (TypeError, ValueError):
        max_frames = settings.max_reprocess_frames

    result = task['result'] or {}
    frames = (result.get('frames') or {}).get('files', [])[:max_frames]
    source = (result.get('frames') or {}).get('source_frames',
                                              list(range(len(frames))))
    if not frames:
        return jsonify({'error': '任务没有已保存的帧，无法重新识别'}), 409

    run_id = uuid.uuid4().hex
    base = os.path.join(settings.archive_folder, 'tool_media', run_id)
    crops_dir = os.path.join(base, 'crops')
    os.makedirs(crops_dir, exist_ok=True)
    _write_media_meta(base)
    ann_dir = os.path.join(base, 'annotated')
    if annotate:
        os.makedirs(ann_dir, exist_ok=True)

    frame_dir = os.path.join(settings.frame_folder, task_id)
    arc_files = []          # ZIP arc names relative to the crops/ root
    missed = 0
    n_detected_frames = 0
    confs, area_ratios, widths, heights = [], [], [], []
    class_counts = {c: 0 for c in classes}
    class_frames = {c: 0 for c in classes}
    cls_order = {c: i for i, c in enumerate(classes)}

    for name in frames:
        img = _read_frame(os.path.join(frame_dir, name))
        if img is None:
            continue
        if enhance:
            dets = detector.detect(
                img, rotations=None, scales=None, conf_thres=conf)
        else:
            dets = detector.detect(
                img, rotations=(0,), scales=(1.0,), conf_thres=conf)
            if settings.auto_tta_on_miss:
                rescue = detector.detect(
                    img, rotations=tuple(ROTATIONS),
                    scales=tuple(settings.tta_fallback_scales),
                    conf_thres=conf)
                dets = dedupe_detections(
                    dets + rescue, settings.crop_iou_threshold)
        picked = []  # (class_name, Detection)
        for cls in classes:
            cdets = [d for d in dets if d.class_name == cls]
            if not cdets:
                continue
            class_frames[cls] += 1
            if mode == 'multi':
                picked.extend((cls, d) for d in cdets)
            else:
                picked.append((cls, max(cdets, key=lambda d: d.conf)))
        if picked:
            n_detected_frames += 1
        else:
            missed += 1
        picked.sort(key=lambda t: (cls_order[t[0]], -t[1].conf))

        per_frame_seen = {}
        for cls, det in picked:
            x1, y1, x2, y2 = expand_box(det.box, img.shape, margin)
            if x2 - x1 < settings.crop_min_side \
                    or y2 - y1 < settings.crop_min_side:
                continue
            crop = img[y1:y2, x1:x2]
            crop, _rotated = _apply_crop_rotation(crop, rotate)
            base_name = os.path.splitext(name)[0]
            k = per_frame_seen.get(cls, 0)
            per_frame_seen[cls] = k + 1
            fname = name if k == 0 else f'{base_name}_t{k + 1}.jpg'
            arc = f'{cls}/{fname}'
            os.makedirs(os.path.join(crops_dir, cls), exist_ok=True)
            if _save_jpeg(os.path.join(crops_dir, cls, fname), crop,
                          settings.frame_quality):
                arc_files.append(arc)
                class_counts[cls] += 1
                confs.append(float(det.conf))
                fw, fh = x2 - x1, y2 - y1
                widths.append(fw)
                heights.append(fh)
                area_ratios.append(
                    fw * fh / float(img.shape[1] * img.shape[0]))
        if annotate and dets:
            _save_jpeg(os.path.join(ann_dir, name),
                       draw_detections(img, dets, classes),
                       settings.frame_quality)

    stats = summarize_crop_stats(
        n_frames=len(frames),
        n_detected_frames=n_detected_frames,
        n_crops=len(arc_files),
        class_counts=class_counts,
        class_frames=class_frames,
        confs=confs,
        area_ratios=area_ratios,
        widths=widths,
        heights=heights,
        mode=mode,
        model_name=rec.get('name'),
        classes=classes,
    )

    meta = {
        'task_id': task_id,
        'source_video': task['video_filename'],
        'created_at': time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime()),
        'model': rec.get('name'),
        'classes': classes,
        'mode': mode,
        'margin': margin,
        'frames_processed': len(frames),
        'frames_missed': missed,
        'crop_stats': stats,
        'crop_files': arc_files,
    }
    zip_path = os.path.join(base, 'out.zip')
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_STORED) as zf:
        for arc in arc_files:
            zf.write(os.path.join(crops_dir, *arc.split('/')),
                     f'crops/{arc}')
        if annotate:
            for name in os.listdir(ann_dir):
                zf.write(os.path.join(ann_dir, name), f'annotated/{name}')
        zf.writestr('metadata.json',
                    json.dumps(meta, ensure_ascii=False, indent=2),
                    compress_type=zipfile.ZIP_DEFLATED)

    return jsonify({
        'success': True,
        'run_id': run_id,
        'model': rec.get('name'),
        'frames_processed': len(frames),
        'count': len(arc_files),
        'crop_files': arc_files,
        'stats': stats,
        'media_prefix': f'/api/tool-media/{run_id}',
        'download_url': f'/api/task/{task_id}/reprocess-crop/{run_id}/file',
    })


@frame_extractor_bp.route('/api/task/<task_id>/reprocess-crop/<run_id>/file',
                          methods=['GET'])
def reprocess_crop_file(task_id, run_id):
    if not _MEDIA_ID_RE.match(run_id):
        abort(400)
    _ext, _task = _get_task_or_404(task_id)
    settings = _ext.settings
    zip_path = os.path.join(settings.archive_folder, 'tool_media',
                            run_id, 'out.zip')
    if not os.path.isfile(zip_path):
        return jsonify({'error': '导出文件已过期，请重新执行识别'}), 410
    return send_from_directory(
        os.path.dirname(zip_path), 'out.zip', mimetype='application/zip',
        as_attachment=True,
        download_name=f'reprocess_{task_id[:8]}_{run_id[:8]}.zip')
