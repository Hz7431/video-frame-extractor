"""ZIP / CSV exporters for persistent online-detect jobs.

Three archive layouts are supported so the same crops can serve different
downstream needs:

``class``  ``crops/<class>/<image-key>_<nn>.jpg``  (default, training-friendly)
``image``  ``crops/<image-key>/<nn>_<class>.jpg``  (per-photo review)
``flat``   ``crops/<image-key>_<nn>_<class>.jpg``  (one flat folder)

Optionally the archive also carries ``annotated/`` previews and
``labels/<image-key>.txt`` YOLO boxes (``class cx cy w h``, normalised),
plus ``metadata.json`` and ``detections.csv``.
"""
import csv
import io
import json
import os
import zipfile
from typing import Any, Dict, List, Optional, Sequence

LAYOUTS = ('class', 'image', 'flat')


def yolo_label_lines(image: Dict[str, Any],
                     class_index: Optional[Dict[str, int]] = None
                     ) -> List[str]:
    """Normalised YOLO lines for one image record."""
    width = float(image.get('width') or 0)
    height = float(image.get('height') or 0)
    if width <= 0 or height <= 0:
        return []
    lines = []
    for det in image.get('detections') or []:
        box = det.get('box') or []
        if len(box) != 4:
            continue
        name = det.get('class') or 'item'
        cid = (class_index or {}).get(name, 0)
        x1, y1, x2, y2 = (float(v) for v in box)
        cx = (x1 + x2) / 2.0 / width
        cy = (y1 + y2) / 2.0 / height
        bw = abs(x2 - x1) / width
        bh = abs(y2 - y1) / height
        lines.append(f'{cid} {cx:.6f} {cy:.6f} {bw:.6f} {bh:.6f}')
    return lines


def _crop_arcname(crop: Dict[str, Any], image_key: str, layout: str) -> str:
    """Destination path (relative to the ZIP root) of one crop."""
    cname = crop.get('class') or 'item'
    fname = os.path.basename(crop.get('file') or 'crop.jpg')
    if layout == 'image':
        return f'crops/{image_key}/{fname}'
    if layout == 'flat':
        return f'crops/{image_key}_{fname}'
    return f'crops/{cname}/{image_key}_{fname}'


def _metadata(job: Dict[str, Any], layout: str, include_annotated: bool,
              include_labels: bool) -> Dict[str, Any]:
    images = []
    for im in job.get('images') or []:
        if im.get('status') != 'ok':
            continue
        images.append({
            'name': im.get('name'),
            'key': im.get('key'),
            'width': im.get('width'),
            'height': im.get('height'),
            'detections': im.get('detections') or [],
            'crops': im.get('crops') or [],
            'elapsed_ms': im.get('elapsed_ms'),
        })
    return {
        'job_id': job.get('job_id'),
        'created_at': job.get('created_at'),
        'finished_at': job.get('finished_at'),
        'model': job.get('model_name'),
        'params': job.get('params') or {},
        'summary': job.get('summary') or {},
        'note': job.get('note') or '',
        'layout': layout,
        'includes_annotated': include_annotated,
        'includes_yolo_labels': include_labels,
        'images': images,
    }


def _csv_text(job: Dict[str, Any]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(['图片序号', '图片名', '类别', '置信度',
                     'x1', 'y1', 'x2', 'y2', '宽', '高', '状态'])
    for im in job.get('images') or []:
        dets = im.get('detections') or []
        if not dets:
            writer.writerow([im.get('index'), im.get('name'), '', '', '', '',
                             '', '', im.get('width'), im.get('height'),
                             im.get('error') or '未检出'])
            continue
        for d in dets:
            box = list(d.get('box') or [0, 0, 0, 0])
            writer.writerow([im.get('index'), im.get('name'),
                             d.get('class'), d.get('conf'),
                             box[0], box[1], box[2], box[3],
                             im.get('width'), im.get('height'), 'ok'])
    return buf.getvalue()


def _write_job_members(zf, job, job_dir, *, prefix='', layout='class',
                       include_annotated=True, include_labels=True,
                       records=None, crop_files=None):
    """Write one job's crops/annotated/labels/metadata/csv into ``zf``.

    ``prefix`` is an optional sub-folder every arc name is prepended with
    (used by the multi-job batch archive).  ``crop_files`` optionally
    restricts which crop relative paths are included.
    Returns the crop count written.
    """
    layout = layout if layout in LAYOUTS else 'class'
    recs = list(records if records is not None else (job.get('images') or []))
    recs = [im for im in recs if im.get('status') == 'ok']
    wanted = set(crop_files or [])

    class_names: List[str] = []
    for im in recs:
        for d in im.get('detections') or []:
            name = d.get('class') or 'item'
            if name not in class_names:
                class_names.append(name)
    class_index = {n: i for i, n in enumerate(class_names)}

    written = 0
    for im in recs:
        key = im.get('key') or f"{im.get('index', 0):03d}"
        for crop in im.get('crops') or []:
            rel = crop.get('file') or ''
            if wanted and rel not in wanted:
                continue
            src = os.path.join(job_dir, *rel.split('/')) if rel else ''
            if not src or not os.path.isfile(src):
                continue
            zf.write(src, f'{prefix}{_crop_arcname(crop, key, layout)}')
            written += 1
        if include_annotated and im.get('annotated') and not wanted:
            src = os.path.join(job_dir, *im['annotated'].split('/'))
            if os.path.isfile(src):
                zf.write(src, f'{prefix}annotated/{key}.jpg')
        if include_labels and not wanted:
            lines = yolo_label_lines(im, class_index)
            if lines:
                zf.writestr(f'{prefix}labels/{key}.txt',
                            '\n'.join(lines) + '\n',
                            compress_type=zipfile.ZIP_DEFLATED)

    zf.writestr(f'{prefix}classes.txt', '\n'.join(class_names) + '\n',
                compress_type=zipfile.ZIP_DEFLATED)
    zf.writestr(f'{prefix}metadata.json',
                json.dumps(_metadata(job, layout, include_annotated,
                                     include_labels),
                           ensure_ascii=False, indent=2),
                compress_type=zipfile.ZIP_DEFLATED)
    zf.writestr(f'{prefix}detections.csv', '\ufeff' + _csv_text(job),
                compress_type=zipfile.ZIP_DEFLATED)
    return written


def build_job_zip(job: Dict[str, Any], job_dir: str, dest_path: str, *,
                  layout: str = 'class', include_annotated: bool = True,
                  include_labels: bool = True,
                  images: Optional[Sequence[Dict[str, Any]]] = None,
                  crop_files: Optional[Sequence[str]] = None) -> int:
    """Write the archive for a whole job (or a subset of its images).

    ``crop_files`` (optional) restricts the export to exactly those crop
    relative paths (e.g. user-picked crops in the UI); images without a
    selected crop contribute no files.
    Returns the number of crop files written.
    """
    with zipfile.ZipFile(dest_path, 'w', zipfile.ZIP_STORED) as zf:
        return _write_job_members(
            zf, job, job_dir, layout=layout,
            include_annotated=include_annotated,
            include_labels=include_labels, records=images,
            crop_files=crop_files)


def build_batch_jobs_zip(jobs: Sequence[Dict[str, Any]],
                         store: Any, dest_path: str, *,
                         mode: str = 'crops', layout: str = 'flat') -> dict:
    """One archive spanning several detect jobs.

    ``mode='crops'``  every crop of every job, flat inside ``crops/``
                     (name collisions get a ``_2`` / ``_3`` suffix).
    ``mode='all'``   each job gets its own ``job_<id8>/`` folder containing
                     the full job export (crops by ``layout`` + annotated +
                     labels + metadata + csv).

    Returns ``{'jobs': n, 'crops': m}`` for the caller / UI.
    """
    mode = mode if mode in ('crops', 'all') else 'crops'
    layout = layout if layout in LAYOUTS else 'flat'
    jobs = [j for j in jobs if j and j.get('job_id')]
    crops_written = 0

    with zipfile.ZipFile(dest_path, 'w', zipfile.ZIP_STORED) as zf:
        if mode == 'crops':
            used: Dict[str, int] = {}
            manifest = []
            for job in jobs:
                job_id = job['job_id']
                for im in job.get('images') or []:
                    if im.get('status') != 'ok':
                        continue
                    key = im.get('key') or f"{im.get('index', 0):03d}"
                    for crop in im.get('crops') or []:
                        rel = crop.get('file') or ''
                        src = os.path.join(store.job_dir(job_id),
                                           *rel.split('/')) if rel else ''
                        if not src or not os.path.isfile(src):
                            continue
                        base = os.path.basename(rel)
                        name, ext = os.path.splitext(base)
                        n = used.get(base, 0) + 1
                        used[base] = n
                        arc = f'crops/{name}_{n}{ext}' if n > 1 \
                            else f'crops/{base}'
                        zf.write(src, arc)
                        crops_written += 1
                        manifest.append({
                            'file': arc,
                            'source_job': job_id[:8],
                            'source_image': im.get('name'),
                            'class': crop.get('class'),
                            'conf': crop.get('conf'),
                        })
            zf.writestr('metadata.json',
                        json.dumps({
                            'mode': 'crops',
                            'created_at': None,
                            'jobs': [j['job_id'][:8] for j in jobs],
                            'crops': manifest,
                        }, ensure_ascii=False, indent=2),
                        compress_type=zipfile.ZIP_DEFLATED)
        else:  # mode == 'all'
            for job in jobs:
                job_id = job['job_id']
                prefix = f"job_{job_id[:8]}/"
                crops_written += _write_job_members(
                    zf, job, store.job_dir(job_id), prefix=prefix,
                    layout=layout, include_annotated=True,
                    include_labels=True)
    return {'jobs': len(jobs), 'crops': crops_written}


def build_image_zip(job: Dict[str, Any], image: Dict[str, Any], job_dir: str,
                    dest_path: str, *, include_annotated: bool = True) -> int:
    """Archive a single image's original + annotated + crops."""
    written = 0
    key = image.get('key') or f"{image.get('index', 0):03d}"
    with zipfile.ZipFile(dest_path, 'w', zipfile.ZIP_STORED) as zf:
        for rel in (image.get('image'), image.get('annotated')):
            if not rel:
                continue
            src = os.path.join(job_dir, *rel.split('/'))
            if not os.path.isfile(src):
                continue
            if rel == image.get('annotated') and not include_annotated:
                continue
            folder = 'original' if rel == image.get('image') else 'annotated'
            zf.write(src, f"{folder}/{os.path.basename(rel)}")
        for crop in image.get('crops') or []:
            rel = crop.get('file') or ''
            src = os.path.join(job_dir, *rel.split('/')) if rel else ''
            if not src or not os.path.isfile(src):
                continue
            zf.write(src, f"crops/{crop.get('class') or 'item'}/"
                          f"{os.path.basename(rel)}")
            written += 1
        lines = yolo_label_lines(image)
        if lines:
            zf.writestr(f'labels/{key}.txt', '\n'.join(lines) + '\n',
                        compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('metadata.json',
                    json.dumps({
                        'job_id': job.get('job_id'),
                        'model': job.get('model_name'),
                        'params': job.get('params') or {},
                        'image': {k: image.get(k) for k in
                                  ('index', 'name', 'width', 'height',
                                   'status', 'error', 'elapsed_ms')},
                        'detections': image.get('detections') or [],
                    }, ensure_ascii=False, indent=2),
                    compress_type=zipfile.ZIP_DEFLATED)
    return written


def job_csv_text(job: Dict[str, Any]) -> str:
    return '\ufeff' + _csv_text(job)
