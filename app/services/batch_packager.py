"""Batch ZIP packaging with a progress-reporting, single-flight job registry.

Why this module exists
----------------------
The old ``/api/batch/download`` route built the combined ZIP synchronously
inside the request: with hundreds of frames the browser just sat on a
spinner with no idea how far along packaging was, and impatient repeat
clicks each built (and threw away) another ZIP.

This module separates the *layout planning* (pure, unit-tested) from the
*packaging job* (background thread + progress + single-flight dedup):

* ``normalize_flat`` / ``build_folder_names`` / ``plan_arcnames`` /
  ``count_total_files`` are pure functions.
* :class:`BatchPackager` runs one packaging thread per distinct set of
  task ids; submitting the same ids again returns the SAME job instead of
  starting a second one, so repeated clicks can never produce duplicate
  ZIPs.
"""
import json
import os
import threading
import time
import uuid
import zipfile
from datetime import datetime
from typing import Dict, List, Optional, Sequence, Tuple

from ..utils.validation import safe_video_stem


class BatchPackError(RuntimeError):
    """Invalid pack request or unknown job id."""


_TRUTHY = {'1', 'true', 'yes', 'y', 'on', 'flat', 'all', 'single', 'one'}
_FALSY = {'0', 'false', 'no', 'n', 'off', 'group', 'grouped', 'folders',
          'folder', 'per-video'}


def normalize_flat(value) -> bool:
    """Interpret the export-layout option.

    ``True`` means "all images in ONE folder", ``False`` means "one
    subfolder per video" (the historical default).  Unknown or missing
    values fall back to grouped so nothing is silently flattened.
    """
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    token = str(value).strip().lower()
    if token in _TRUTHY:
        return True
    if token in _FALSY:
        return False
    return False


def build_folder_names(tasks: Sequence[dict]) -> Dict[str, str]:
    """Map task_id -> unique ASCII subfolder name.

    Uses the sanitised video stem; on collision (same stem uploaded more
    than once) a task-id prefix is appended so folders stay unique and
    the requested order is preserved.
    """
    names = {}       # type: Dict[str, str]
    used = set()
    for task in tasks:
        tid = task['task_id']
        folder = safe_video_stem(task.get('video_filename') or '',
                                 fallback=f'video_{tid[:8]}')
        if folder in used:
            folder = f'{folder}_{tid[:8]}'
        used.add(folder)
        names[tid] = folder
    return names


def plan_arcnames(folder_names: Dict[str, str],
                  frame_files: Dict[str, Sequence[str]],
                  flat: bool) -> List[Tuple[str, str]]:
    """Return ``[(folder, filename), ...]`` for every frame.

    ``folder`` is ``''`` in flat mode (everything at the ZIP root) and the
    per-video subfolder otherwise.  Filenames are de-duplicated in both
    modes so no frame can silently overwrite another.
    """
    pairs = []          # type: List[Tuple[str, str]]
    seen = {}           # type: Dict[str, int]
    for tid, folder in folder_names.items():
        for name in frame_files.get(tid, ()):
            key = name if flat else f'{folder}/{name}'
            count = seen.get(key, 0)
            seen[key] = count + 1
            if count:
                stem, ext = os.path.splitext(name)
                unique = f'{stem}_{count}{ext}'
                if flat:
                    pairs.append(('', unique))
                else:
                    pairs.append((folder, unique))
            else:
                pairs.append((folder, name) if not flat else ('', name))
    return pairs


def count_total_files(frame_files: Dict[str, Sequence[str]]) -> int:
    """Total number of image files across all tasks (for progress %)."""
    return sum(len(v) for v in frame_files.values())


_CLASSIFY_TRUE = {'1', 'true', 'yes', 'y', 'on', 'classify', 'classified',
                  'by-class', 'per-class', 'grouped', 'group', 'folders',
                  'folder'}
_CLASSIFY_FALSE = {'0', 'false', 'no', 'n', 'off', 'flat', 'single', 'one',
                   'all', 'together', 'none'}


def normalize_crop_classify(value) -> bool:
    """Interpret the crop-folder layout option.

    ``True`` (default) puts crops in ``crops/<class>/`` subfolders;
    ``False`` flattens every crop into a single ``crops/`` folder.
    Unknown values fall back to classified so a single-class layout is
    not silently de-grouped.
    """
    if value is None:
        return True
    if isinstance(value, bool):
        return value
    token = str(value).strip().lower()
    if token in _CLASSIFY_TRUE:
        return True
    if token in _CLASSIFY_FALSE:
        return False
    return True


def plan_crop_arcnames(folder_names: Dict[str, str],
                       tasks: Sequence[dict],
                       flat: bool,
                       crop_classify: bool) -> List[Tuple[str, str, str]]:
    """Return ``[(task_id, src_subpath, zip_arc), ...]`` for every crop.

    ``src_subpath`` is the crop's location relative to a task's
    ``crops/`` folder on disk (as stored in ``result['crops']['files']``).
    ``zip_arc`` is where it lands in the combined ZIP:

    * grouped (``flat=False``): ``<video>/crops/<class>/<file>`` or
      ``<video>/crops/<file>`` when flattened.
    * flat (``flat=True``): ``crops/<class>/<file>`` or ``crops/<file>``.

    A legacy flat crop (single-class / single-box mode stores it with no
    class folder) is given its class folder when ``crop_classify`` is on.
    All ZIP arcs are de-duplicated so no crop overwrites another.
    """
    pairs = []          # type: List[Tuple[str, str, str]]
    seen = {}           # type: Dict[str, int]
    for task in tasks:
        result = task.get('result') or {}
        crops = result.get('crops')
        if not crops:
            continue
        tid = task['task_id']
        folder = folder_names.get(tid, f'video_{tid[:8]}')
        prefix = '' if flat else f'{folder}/'
        default_cls = (crops.get('class')
                       or (crops.get('classes') or ['item'])[0])
        for src_arc in crops.get('files') or []:
            inner = str(src_arc).replace('\\', '/')
            parts = [p for p in inner.split('/') if p]
            if crop_classify:
                inner = f'{default_cls}/{parts[0]}' if len(parts) == 1 \
                    else '/'.join(parts)
            else:
                inner = parts[-1]
            arc = f'{prefix}crops/{inner}'
            count = seen.get(arc, 0)
            seen[arc] = count + 1
            if count:
                stem, ext = os.path.splitext(inner)
                arc = f'{prefix}crops/{stem}_{count}{ext}'
            pairs.append((tid, str(src_arc), arc))
    return pairs


def count_total_crops(tasks: Sequence[dict]) -> int:
    """Total number of crop images across all tasks (for progress %)."""
    total = 0
    for task in tasks:
        crops = (task.get('result') or {}).get('crops')
        if crops:
            total += len(crops.get('files') or [])
    return total


class BatchPackager:
    """Background ZIP builder with progress reporting and job dedup."""

    def __init__(self, archive_dir: str, frame_root: str,
                 task_provider=None, keep_seconds: float = 300.0):
        self.archive_dir = archive_dir
        self.frame_root = frame_root
        # ``task_provider(task_id) -> task dict``; injected so the packager
        # is unit-testable without a Flask app context.  Defaults to the
        # live extension.
        self._task_provider = task_provider
        self.keep_seconds = keep_seconds
        self._jobs = {}          # type: Dict[str, dict]
        self._by_key = {}        # type: Dict[Tuple[str, ...], str]
        self._lock = threading.Lock()
        self._threads = {}       # type: Dict[str, threading.Thread]
        os.makedirs(self.archive_dir, exist_ok=True)

    # ---- public API --------------------------------------------------
    @staticmethod
    def _owned(job: dict, user_id: Optional[str]) -> bool:
        return user_id is None or job.get('user_id') == user_id

    def submit(self, task_ids: Sequence[str], flat: bool = False,
               crop_classify: bool = True,
               user_id: Optional[str] = None) -> str:
        """Start (or reuse) a packaging job; returns the job id.

        Submitting the same set of ids (and layout) again while a job is
        still alive returns that job's id instead of creating a duplicate
        ZIP.  Jobs are scoped to ``user_id`` so two accounts can never
        observe or download each other's archive.
        """
        ids = [t for t in (task_ids or []) if t]
        if not ids:
            raise BatchPackError('没有选择要打包的任务')
        crop_classify = bool(crop_classify)
        key = (user_id, tuple(sorted(ids)), bool(flat), crop_classify)
        with self._lock:
            existing = self._by_key.get(key)
            if existing is not None:
                job = self._jobs.get(existing)
                if job is not None and job['status'] in ('running', 'done') \
                        and not self._expired(job):
                    return existing
            job_id = uuid.uuid4().hex
            now = time.time()
            self._jobs[job_id] = {
                'job_id': job_id,
                'key': key,
                'user_id': user_id,
                'status': 'running',
                'created_at': now,
                'done': 0,
                'total': 0,
                'percent': 0,
                'message': '准备打包...',
                'error': None,
                'zip_path': None,
                'download_name': None,
                'flat': bool(flat),
                'crop_classify': crop_classify,
                'task_count': len(key[1]),
            }
            self._by_key[key] = job_id
            thread = threading.Thread(target=self._run,
                                      args=(job_id, ids, bool(flat),
                                            crop_classify, user_id),
                                      daemon=True)
            self._threads[job_id] = thread
        thread.start()
        return job_id

    def status(self, job_id: str, user_id: Optional[str] = None) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or not self._owned(job, user_id):
                raise BatchPackError(f'打包任务不存在: {job_id}')
            snap = dict(job)
        snap['percent'] = int(round(snap.get('percent') or 0))
        return snap

    def path(self, job_id: str, user_id: Optional[str] = None) -> str:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or not self._owned(job, user_id):
                raise BatchPackError(f'打包任务不存在: {job_id}')
            if job['status'] != 'done' or not job['zip_path']:
                raise BatchPackError('打包尚未完成')
            return job['zip_path']

    def download_name(self, job_id: str,
                      user_id: Optional[str] = None) -> str:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or not self._owned(job, user_id):
                raise BatchPackError(f'打包任务不存在: {job_id}')
            return job['download_name'] or 'frames_batch.zip'

    def wait(self, job_id: str, timeout: float = 60.0) -> bool:
        thread = self._threads.get(job_id)
        if thread:
            thread.join(timeout)
        return self.status(job_id)['status'] == 'done'

    def cleanup(self, max_age: Optional[float] = None) -> int:
        """Drop finished jobs whose ZIP is older than the retention."""
        max_age = self.keep_seconds if max_age is None else max_age
        removed = 0
        with self._lock:
            for job_id, job in list(self._jobs.items()):
                if job['status'] not in ('done', 'error', 'cancelled'):
                    continue
                if not self._expired(job, max_age):
                    continue
                zip_path = job.get('zip_path')
                if zip_path:
                    try:
                        os.remove(zip_path)
                    except OSError:
                        pass
                self._jobs.pop(job_id, None)
                self._threads.pop(job_id, None)
                if self._by_key.get(job['key']) == job_id:
                    self._by_key.pop(job['key'], None)
                removed += 1
        return removed

    # ---- internals ---------------------------------------------------
    @staticmethod
    def _expired(job: dict, max_age: Optional[float] = None) -> bool:
        if job['status'] == 'running':
            return False
        finished = job.get('finished_at') or job['created_at']
        return (time.time() - finished) > (max_age or 300.0)

    def _run(self, job_id: str, ids: Sequence[str],
             flat: bool = False, crop_classify: bool = True,
             user_id: Optional[str] = None) -> None:
        try:
            tasks = []
            for tid in ids:
                task = self._lookup_task(tid)
                if task is None:
                    raise BatchPackError(f'任务不存在: {tid}')
                if user_id is not None and task.get('user_id') != user_id:
                    raise BatchPackError(f'任务不存在: {tid}')
                if task.get('status') != 'completed':
                    raise BatchPackError(f'任务未完成，无法打包: {tid}')
                tasks.append(task)
            self._build(job_id, tasks, flat, crop_classify)
        except Exception as exc:  # noqa: BLE001 - reported to the client
            self._update(job_id, status='error', error=str(exc),
                         message=f'打包失败：{exc}',
                         finished_at=time.time())
        finally:
            self.cleanup()

    def _lookup_task(self, task_id: str) -> Optional[dict]:
        if self._task_provider is not None:
            return self._task_provider(task_id)
        from ..extensions import get_extension
        return get_extension().task_manager.get_task(task_id)

    def _update(self, job_id: str, **fields) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.update(fields)
            done = job.get('done') or 0
            total = job.get('total') or 0
            if total and job['status'] == 'running':
                job['percent'] = min(99.0, 100.0 * done / total)
            elif job['status'] == 'done':
                job['percent'] = 100.0

    def _build(self, job_id: str, tasks: Sequence[dict],
               flat: bool = False, crop_classify: bool = True) -> None:
        """Write the combined ZIP (frames + crops), reporting progress."""
        frame_files = {t['task_id']: t['result']['frames']['files']
                       for t in tasks}
        folder_names = build_folder_names(tasks)
        n_frames = count_total_files(frame_files)
        crop_pairs = plan_crop_arcnames(folder_names, tasks, flat,
                                        crop_classify)
        n_crops = len(crop_pairs)
        total = n_frames + n_crops

        self._update(job_id, total=total, flat=flat,
                     crop_classify=crop_classify,
                     message=f'开始打包 {n_frames} 张图片...', done=0)

        out_path = os.path.join(
            self.archive_dir, f'batch_{uuid.uuid4().hex}.zip')
        summary = {
            'created_at': datetime.now().isoformat(),
            'task_count': len(tasks),
            'layout': 'flat' if flat else 'grouped',
            'crop_layout': 'classified' if crop_classify else 'flat',
            'frames_total': n_frames,
            'crops_total': n_crops,
            'tasks': [],
        }
        done = 0
        last_report = 0.0

        def _report(force=False):
            nonlocal last_report
            now = time.time()
            if force or now - last_report >= 0.2:
                last_report = now
                self._update(job_id, done=done,
                             message=f'正在打包 {done}/{total} 个文件...')

        # JPEGs are already compressed; store them (JSON metadata is deflated).
        with zipfile.ZipFile(out_path, 'w', zipfile.ZIP_STORED) as zf:
            for task in tasks:
                tid = task['task_id']
                folder = folder_names[tid]
                r = task['result']
                frame_dir = os.path.join(self.frame_root, tid)
                for name in r['frames']['files']:
                    src = os.path.join(frame_dir, name)
                    arc = name if flat else f'{folder}/{name}'
                    if os.path.isfile(src):
                        zf.write(src, arc)
                    done += 1
                    _report()
                crops = r.get('crops')
                meta = {
                    'task_id': tid,
                    'source_video': task['video_filename'],
                    'frames_requested': task['frame_count'],
                    'frames_extracted': r['frames']['count'],
                    'selection_mode': r.get('selection_mode'),
                    'warnings': r.get('warnings', []),
                    'frame_files': r['frames']['files'],
                    'frame_timestamps': r['frames']['timestamps'],
                    'frame_source_frames': r.get('source_frames', []),
                }
                if crops:
                    cstats = crops.get('stats') or {}
                    meta['crop'] = {
                        'class': crops.get('class'),
                        'classes': crops.get('classes'),
                        'mode': crops.get('mode'),
                        'model': crops.get('model'),
                        'crops_extracted': crops.get('count'),
                        'detection_rate': cstats.get('detection_rate'),
                        'class_counts': cstats.get('class_counts'),
                        'crop_files': crops.get('files'),
                    }
                meta_path = f'_meta_{folder}.json' if flat \
                    else f'{folder}/metadata.json'
                zf.writestr(meta_path,
                            json.dumps(meta, ensure_ascii=False, indent=2),
                            compress_type=zipfile.ZIP_DEFLATED)
                summary['tasks'].append({
                    'task_id': tid,
                    'source_video': task['video_filename'],
                    'folder': folder,
                    'frames_extracted': r['frames']['count'],
                    'crops_extracted': crops.get('count') if crops else 0,
                    'warnings': r.get('warnings', []),
                })
            # Crops (class-foldered or flattened per crop_classify).
            for tid, src_arc, zip_arc in crop_pairs:
                src = os.path.join(self.frame_root, tid, 'crops',
                                   *src_arc.replace('\\', '/').split('/'))
                if os.path.isfile(src):
                    zf.write(src, zip_arc)
                done += 1
                _report()
            zf.writestr('batch_summary.json',
                        json.dumps(summary, ensure_ascii=False, indent=2),
                        compress_type=zipfile.ZIP_DEFLATED)
            _report(force=True)

        download_name = f'frames_batch_{datetime.now():%Y%m%d_%H%M%S}.zip'
        self._update(job_id, status='done', done=total, percent=100.0,
                     zip_path=out_path, download_name=download_name,
                     message=f'打包完成，共 {total} 个文件（{n_frames} 帧 / '
                             f'{n_crops} 裁剪）',
                     finished_at=time.time())
