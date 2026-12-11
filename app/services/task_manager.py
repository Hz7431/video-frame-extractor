"""
Task records, state machine and crash recovery.
File-backed (atomic JSON writes), thread-safe, singleton-free:
the extension layer owns the single instance.
"""
import json
import os
import time
import uuid
import shutil
import logging
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from ..config import Settings
from ..utils.transaction import atomic_text_write

logger = logging.getLogger(__name__)

INTERRUPTED_MESSAGE = ('服务重启导致任务中断，源视频已保留，'
                       '点击「重新处理」即可继续，无需重新上传')


class TaskStatus:
    PENDING = 'pending'
    PROCESSING = 'processing'
    ANALYZING = 'analyzing'
    EXTRACTING = 'extracting'
    PACKAGING = 'packaging'
    COMPLETED = 'completed'
    FAILED = 'failed'
    CANCELLED = 'cancelled'


TERMINAL_STATUSES = frozenset({
    TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED,
})
INTERRUPTED_STATUSES = frozenset({
    TaskStatus.PENDING, TaskStatus.PROCESSING, TaskStatus.ANALYZING,
    TaskStatus.EXTRACTING, TaskStatus.PACKAGING,
})


class TaskManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        settings.init_folders()  # idempotent; services must work standalone
        self._lock = threading.RLock()
        self._tasks = {}  # type: Dict[str, Dict[str, Any]]
        self._last_save = {}  # type: Dict[str, float]
        os.makedirs(settings.task_folder, exist_ok=True)
        self._load_all()

    # ----- persistence -------------------------------------------------
    def _task_path(self, task_id: str) -> str:
        return os.path.join(self.settings.task_folder, f'{task_id}.json')

    def _load_all(self) -> None:
        for name in os.listdir(self.settings.task_folder):
            if not name.endswith('.json'):
                continue
            task_id = name[:-5]
            try:
                with open(os.path.join(self.settings.task_folder, name),
                          encoding='utf-8') as f:
                    self._tasks[task_id] = json.load(f)
            except (OSError, json.JSONDecodeError) as exc:
                logger.error(f'Skipping corrupt task file {name}: {exc}')

    def _save(self, task_id: str, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_save.get(task_id, 0) < \
                self.settings.progress_save_interval:
            return
        self._last_save[task_id] = now
        atomic_text_write(
            self._task_path(task_id),
            json.dumps(self._tasks[task_id], ensure_ascii=False, indent=2),
        )

    # ----- lifecycle ---------------------------------------------------
    def create_task(self, video_filename: str, frame_count: int,
                    user_id: str = 'local', source_bytes: int = 0,
                    batch_id: Optional[str] = None,
                    batch_index: Optional[int] = None,
                    batch_size: Optional[int] = None,
                    batch_name: str = '',
                    concentration: Optional[float] = None) -> str:
        """Create a task record.

        ``batch_id`` / ``batch_index`` / ``batch_size`` / ``batch_name``
        describe the upload batch this video belongs to (one user action
        that submitted several videos).  A task without ``batch_id`` is
        still valid and is presented as a single-video batch in the UI.
        ``concentration`` is the value parsed from the file name (or
        overridden later by the user) and drives concentration-gradient
        figures.
        """
        task_id = str(uuid.uuid4())
        now = datetime.now().isoformat()
        with self._lock:
            self._tasks[task_id] = {
                'task_id': task_id,
                'user_id': user_id or 'local',
                'video_filename': video_filename,
                'frame_count': frame_count,
                'source_bytes': int(source_bytes or 0),
                'storage_bytes': 0,
                'status': TaskStatus.PENDING,
                'progress': 0,
                'message': '等待开始...',
                'created_at': now,
                'updated_at': now,
                'started_at': None,
                'completed_at': None,
                'eta_seconds': None,
                'frames_extracted': 0,
                'total_frames_in_video': 0,
                'result': None,
                'error': None,
                'note': '',
                'params': None,
                'batch_id': batch_id or None,
                'batch_index': int(batch_index) if batch_index is not None else None,
                'batch_size': int(batch_size) if batch_size else None,
                'batch_name': (batch_name or '').strip()[:120],
                'concentration': concentration,
                'concentration_source': ('filename' if concentration is not None
                                         else None),
            }
            self._save(task_id, force=True)
        return task_id

    # ----- batch / concentration ---------------------------------------
    def set_params(self, task_id: str, params: Dict[str, Any]) -> bool:
        """Remember how a task was submitted so it can be re-run as-is.

        ``params`` holds ``frame_count`` / ``smart`` / ``crop_options`` -
        everything :meth:`VideoProcessor.start_processing` needs, so a
        retry after an interruption does not ask the user to re-upload or
        to re-pick options.
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return False
            task['params'] = dict(params or {})
            task['updated_at'] = datetime.now().isoformat()
            self._save(task_id, force=True)
        return True

    def source_video_path(self, task_id: str) -> Optional[str]:
        """Path of the stored source video, or ``None`` when it is gone.

        A video lives in ``videos/<task_id>/`` once processing started and
        in ``uploads/<task_id>/`` while it is still queued.
        """
        for folder in (self.settings.video_folder,
                       self.settings.upload_folder):
            d = os.path.join(folder, task_id)
            if not os.path.isdir(d):
                continue
            for name in sorted(os.listdir(d)):
                path = os.path.join(d, name)
                if os.path.isfile(path) and os.path.getsize(path) > 0:
                    return path
        return None

    def reset_for_retry(self, task_id: str) -> bool:
        """Put a terminal task back into the queue for a fresh run.

        Keeps identity (batch, concentration, note, params) and clears
        everything the previous attempt produced.
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or task['status'] not in TERMINAL_STATUSES:
                return False
            now = datetime.now().isoformat()
            task.update({
                'status': TaskStatus.PENDING,
                'progress': 0,
                'message': '等待重新处理...',
                'updated_at': now,
                'started_at': None,
                'completed_at': None,
                'eta_seconds': None,
                'frames_extracted': 0,
                'total_frames_in_video': 0,
                'result': None,
                'error': None,
                'interrupted': False,
                'retry_count': int(task.get('retry_count') or 0) + 1,
            })
            self._save(task_id, force=True)
        return True

    def ack_interrupted(self, task_ids: List[str]) -> int:
        """Remember that the user postponed interrupted tasks.

        The startup prompt must not nag forever: once acknowledged the
        banner stays hidden, while the per-task 「重新处理」 buttons in the
        history list keep working.
        """
        updated = 0
        with self._lock:
            for task_id in task_ids:
                task = self._tasks.get(task_id)
                if not task or not task.get('interrupted'):
                    continue
                task['interrupted_ack'] = True
                task['updated_at'] = datetime.now().isoformat()
                self._save(task_id, force=True)
                updated += 1
        return updated

    def set_batch(self, task_id: str, batch_id: Optional[str],
                  batch_index: Optional[int] = None,
                  batch_size: Optional[int] = None,
                  batch_name: Optional[str] = None) -> bool:
        """Re-assign (or clear) the batch membership of one task."""
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return False
            task['batch_id'] = batch_id or None
            task['batch_index'] = (int(batch_index)
                                   if batch_index is not None else None)
            task['batch_size'] = int(batch_size) if batch_size else None
            if batch_name is not None:
                task['batch_name'] = (batch_name or '').strip()[:120]
            task['updated_at'] = datetime.now().isoformat()
            self._save(task_id, force=True)
        return True

    def group_tasks(self, task_ids: List[str], batch_id: str,
                    batch_name: str = '') -> int:
        """Put several existing tasks into one batch (retro-active grouping).

        Tasks are ordered by ``batch_index`` following the order of
        ``task_ids``.  Returns the number of tasks actually updated.
        """
        updated = 0
        with self._lock:
            size = len(task_ids)
            for index, task_id in enumerate(task_ids):
                task = self._tasks.get(task_id)
                if not task:
                    continue
                task['batch_id'] = batch_id
                task['batch_index'] = index + 1
                task['batch_size'] = size
                task['batch_name'] = (batch_name or '').strip()[:120]
                task['updated_at'] = datetime.now().isoformat()
                self._save(task_id, force=True)
                updated += 1
        return updated

    def ungroup_tasks(self, task_ids: List[str]) -> int:
        """Detach tasks from their batch (they become single-video batches)."""
        updated = 0
        with self._lock:
            for task_id in task_ids:
                task = self._tasks.get(task_id)
                if not task or not task.get('batch_id'):
                    continue
                task['batch_id'] = None
                task['batch_index'] = None
                task['batch_size'] = None
                task['batch_name'] = ''
                task['updated_at'] = datetime.now().isoformat()
                self._save(task_id, force=True)
                updated += 1
        return updated

    def set_concentration(self, task_id: str, value: Optional[float],
                          source: str = 'manual') -> bool:
        """Store a manual concentration override (``None`` clears it)."""
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return False
            task['concentration'] = value
            task['concentration_source'] = (None if value is None else source)
            task['updated_at'] = datetime.now().isoformat()
            self._save(task_id, force=True)
        return True

    def batch_members(self, batch_id: str,
                      user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """All tasks of one batch, ordered by ``batch_index`` then name."""
        with self._lock:
            members = [dict(t) for t in self._tasks.values()
                       if t.get('batch_id') == batch_id
                       and self._owned(t, user_id)]
        members.sort(key=lambda t: (t.get('batch_index') or 0,
                                    t.get('video_filename') or ''))
        return members

    @staticmethod
    def _owned(task: Dict[str, Any], user_id: Optional[str]) -> bool:
        return user_id is None or task.get('user_id') == user_id

    def set_source_bytes(self, task_id: str, size: int) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            task['source_bytes'] = max(0, int(size or 0))
            task['updated_at'] = datetime.now().isoformat()
            self._save(task_id, force=True)

    def set_storage_bytes(self, task_id: str, size: int) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            task['storage_bytes'] = max(0, int(size or 0))
            result = task.get('result')
            if isinstance(result, dict):
                result['storage_bytes'] = task['storage_bytes']
            task['updated_at'] = datetime.now().isoformat()
            self._save(task_id, force=True)

    def migrate_owner(self, uid: str) -> int:
        """Assign legacy records (no owner, or the auth-off 'local' id) to
        ``uid``.  Real owners are never overwritten."""
        moved = 0
        with self._lock:
            for task_id, task in self._tasks.items():
                owner = task.get('user_id')
                if owner and (owner != 'local' or uid == 'local'):
                    continue
                task['user_id'] = uid
                self._save(task_id, force=True)
                moved += 1
        return moved

    def update_note(self, task_id: str, note: str) -> None:
        """Attach a free-form user note to a task record."""
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return False
            task['note'] = (note or '').strip()[:500]
            task['updated_at'] = datetime.now().isoformat()
            self._save(task_id, force=True)
        return True

    def get_task(self, task_id: str,
                 user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or not self._owned(task, user_id):
                return None
            return dict(task)

    def iter_tasks(self, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(t) for t in self._tasks.values()
                    if self._owned(t, user_id)]

    def update_progress(self, task_id: str, progress: float, message: str,
                        status: Optional[str] = None, force: bool = False,
                        eta_seconds: Optional[int] = None, **extra) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or task['status'] in TERMINAL_STATUSES:
                return
            task['progress'] = min(99, max(0, progress))
            task['message'] = message
            task['updated_at'] = datetime.now().isoformat()
            if status:
                task['status'] = status
            if not task['started_at'] and status == TaskStatus.PROCESSING:
                task['started_at'] = task['updated_at']
            if eta_seconds is not None:
                task['eta_seconds'] = max(0, int(eta_seconds))
            task.update(extra)
            self._save(task_id, force=force)

    def _set_terminal(self, task_id: str, status: str, message: str,
                      **fields) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or task['status'] in TERMINAL_STATUSES:
                return
            task['status'] = status
            task['message'] = message
            task['completed_at'] = datetime.now().isoformat()
            task['progress'] = 100 if status == TaskStatus.COMPLETED else task['progress']
            task.update(fields)
            self._save(task_id, force=True)

    def complete_task(self, task_id: str, result: Dict[str, Any]) -> None:
        self._set_terminal(task_id, TaskStatus.COMPLETED,
                           '处理完成', result=result, eta_seconds=0)

    def fail_task(self, task_id: str, error: str) -> None:
        self._set_terminal(task_id, TaskStatus.FAILED, f'处理失败：{error}',
                           error=error)

    def cancel_task(self, task_id: str) -> None:
        self._set_terminal(task_id, TaskStatus.CANCELLED, '任务已取消')

    def list_terminal_tasks(self, limit: int = 50,
                            user_id: Optional[str] = None
                            ) -> List[Dict[str, Any]]:
        with self._lock:
            tasks = [dict(t) for t in self._tasks.values()
                     if t['status'] in TERMINAL_STATUSES
                     and self._owned(t, user_id)]
        tasks.sort(key=lambda t: t.get('completed_at') or t['created_at'],
                   reverse=True)
        return tasks[:limit]

    def query_tasks(self, *, q: Optional[str] = None,
                    status: Optional[str] = None,
                    date_from: Optional[str] = None,
                    date_to: Optional[str] = None,
                    limit: int = 20, offset: int = 0,
                    user_id: Optional[str] = None,
                    ) -> Tuple[List[Dict[str, Any]], int]:
        """Filter terminal tasks (keyword / status / created-date range) with
        pagination; returns ``(page, total)``."""
        with self._lock:
            tasks = [dict(t) for t in self._tasks.values()
                     if t['status'] in TERMINAL_STATUSES
                     and self._owned(t, user_id)]
        if status and status in TERMINAL_STATUSES:
            tasks = [t for t in tasks if t['status'] == status]
        if q:
            needle = q.lower()
            tasks = [t for t in tasks
                     if needle in (t.get('video_filename') or '').lower()
                     or needle in (t.get('note') or '').lower()
                     or needle in t['task_id']]
        if date_from:
            tasks = [t for t in tasks
                     if (t.get('created_at') or '')[:10] >= date_from]
        if date_to:
            tasks = [t for t in tasks
                     if (t.get('created_at') or '')[:10] <= date_to]
        tasks.sort(key=lambda t: t.get('completed_at') or t.get('created_at')
                   or '', reverse=True)
        total = len(tasks)
        page = tasks[offset:] if limit <= 0 else tasks[offset:offset + limit]
        return page, total

    def delete_task(self, task_id: str) -> bool:
        with self._lock:
            existed = self._tasks.pop(task_id, None) is not None
            path = self._task_path(task_id)
            if os.path.exists(path):
                os.remove(path)
            self._last_save.pop(task_id, None)
        return existed

    def purge_task_files(self, task_id: str) -> None:
        """Remove every file produced for a task (frames, videos, uploads,
        archive).  The task record itself is removed by :meth:`delete_task`."""
        task = self.get_task(task_id)
        paths = [
            os.path.join(self.settings.frame_folder, task_id),
            os.path.join(self.settings.video_folder, task_id),
            os.path.join(self.settings.upload_folder, task_id),
        ]
        if task:
            archive = ((task.get('result') or {}).get('archive')
                       or {}).get('filename')
            if archive:
                paths.append(os.path.join(self.settings.archive_folder,
                                          archive))
        for path in paths:
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
            elif os.path.exists(path):
                try:
                    os.remove(path)
                except OSError as exc:
                    logger.error(f'Cleanup failed for {path}: {exc}')

    # ----- crash recovery ---------------------------------------------
    def _scrub_task_files(self, task_id: str) -> None:
        """Drop half-written outputs but KEEP the source video.

        An interrupted task must stay re-runnable: deleting the upload
        here used to force the user to upload the (often large) video
        again after every restart.  Partial frames are removed so the
        retry starts from a clean directory.
        """
        frame_dir = os.path.join(self.settings.frame_folder, task_id)
        if os.path.isdir(frame_dir):
            shutil.rmtree(frame_dir, ignore_errors=True)
        # Archive is only renamed into place after success, so any .tmp here
        # belongs to an interrupted run.
        if os.path.isdir(self.settings.archive_folder):
            for name in os.listdir(self.settings.archive_folder):
                if name.endswith('.tmp'):
                    try:
                        os.remove(os.path.join(self.settings.archive_folder, name))
                    except OSError:
                        pass

    def recover_interrupted(self) -> int:
        """Mark stale non-terminal tasks failed, keeping their source video."""
        handled = 0
        with self._lock:
            ids = list(self._tasks.keys())
        for task_id in ids:
            task = self.get_task(task_id)
            if task and task['status'] in INTERRUPTED_STATUSES:
                self._scrub_task_files(task_id)
                self.fail_task(task_id, INTERRUPTED_MESSAGE)
                with self._lock:
                    t = self._tasks.get(task_id)
                    if t:
                        t['interrupted'] = True
                        self._save(task_id, force=True)
                handled += 1

        # Orphan upload directories (no matching task record)
        if os.path.isdir(self.settings.upload_folder):
            known = set(self._tasks.keys())
            for name in os.listdir(self.settings.upload_folder):
                if name not in known:
                    shutil.rmtree(
                        os.path.join(self.settings.upload_folder, name),
                        ignore_errors=True)
                    handled += 1
        if handled:
            logger.warning(f'Startup recovery handled {handled} stale item(s)')
        return handled

    @staticmethod
    def format_eta(seconds: Optional[int]) -> str:
        if seconds is None:
            return '计算中...'
        if seconds < 60:
            return f'预计剩余 {seconds} 秒'
        if seconds < 3600:
            return f'预计剩余 {seconds // 60} 分 {seconds % 60} 秒'
        return f'预计剩余 {seconds // 3600} 小时 {(seconds % 3600) // 60} 分'
