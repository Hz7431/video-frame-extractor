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
    def submit(self, task_ids: Sequence[str], flat: bool = False) -> str:
        """Start (or reuse) a packaging job; returns the job id.

        Submitting the same set of ids again while a job is still alive
        returns that job's id instead of creating a duplicate ZIP.
        """
        ids = [t for t in (task_ids or []) if t]
        if not ids:
            raise BatchPackError('没有选择要打包的任务')
        key = (tuple(sorted(ids)), bool(flat))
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
                'task_count': len(key[0]),
            }
            self._by_key[key] = job_id
            thread = threading.Thread(target=self._run,
                                      args=(job_id, ids, bool(flat)),
                                      daemon=True)
            self._threads[job_id] = thread
        thread.start()
        return job_id

    def status(self, job_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise BatchPackError(f'打包任务不存在: {job_id}')
            snap = dict(job)
        snap['percent'] = int(round(snap.get('percent') or 0))
        return snap

    def path(self, job_id: str) -> str:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise BatchPackError(f'打包任务不存在: {job_id}')
            if job['status'] != 'done' or not job['zip_path']:
                raise BatchPackError('打包尚未完成')
            return job['zip_path']

    def download_name(self, job_id: str) -> str:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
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
             flat: bool = False) -> None:
        try:
            tasks = []
            for tid in ids:
                task = self._lookup_task(tid)
                if task is None:
                    raise BatchPackError(f'任务不存在: {tid}')
                if task.get('status') != 'completed':
                    raise BatchPackError(f'任务未完成，无法打包: {tid}')
                tasks.append(task)
            self._build(job_id, tasks, flat)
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
               flat: bool = False) -> None:
        """Write the combined ZIP, reporting progress per file."""
        frame_files = {t['task_id']: t['result']['frames']['files']
                       for t in tasks}
        folder_names = build_folder_names(tasks)
        pairs = plan_arcnames(folder_names, frame_files, flat)
        total = count_total_files(frame_files)

        self._update(job_id, total=total, flat=flat,
                     message=f'开始打包 {total} 张图片...', done=0)

        out_path = os.path.join(
            self.archive_dir, f'batch_{uuid.uuid4().hex}.zip')
        summary = {
            'created_at': datetime.now().isoformat(),
            'task_count': len(tasks),
            'layout': 'flat' if flat else 'grouped',
            'tasks': [],
        }
        done = 0
        last_report = 0.0
        with zipfile.ZipFile(out_path, 'w', zipfile.ZIP_DEFLATED) as zf:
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
                    now = time.time()
                    if now - last_report >= 0.2 or done == total:
                        last_report = now
                        self._update(job_id, done=done,
                                     message=f'正在打包 {done}/{total} 张图片...')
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
                if flat:
                    zf.writestr(f'_meta_{folder}.json',
                                json.dumps(meta, ensure_ascii=False, indent=2))
                else:
                    zf.writestr(f'{folder}/metadata.json',
                                json.dumps(meta, ensure_ascii=False, indent=2))
                summary['tasks'].append({
                    'task_id': tid,
                    'source_video': task['video_filename'],
                    'folder': folder,
                    'frames_extracted': r['frames']['count'],
                    'warnings': r.get('warnings', []),
                })
            zf.writestr('batch_summary.json',
                        json.dumps(summary, ensure_ascii=False, indent=2))

        download_name = f'frames_batch_{datetime.now():%Y%m%d_%H%M%S}.zip'
        self._update(job_id, status='done', done=total, percent=100.0,
                     zip_path=out_path, download_name=download_name,
                     message=f'打包完成，共 {total} 张图片',
                     finished_at=time.time())
