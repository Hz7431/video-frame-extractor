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
from typing import Any, Dict, List, Optional

from ..config import Settings
from ..utils.transaction import atomic_text_write

logger = logging.getLogger(__name__)

INTERRUPTED_MESSAGE = '服务重启导致任务中断，请重新上传视频'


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
    def create_task(self, video_filename: str, frame_count: int) -> str:
        task_id = str(uuid.uuid4())
        now = datetime.now().isoformat()
        with self._lock:
            self._tasks[task_id] = {
                'task_id': task_id,
                'video_filename': video_filename,
                'frame_count': frame_count,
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
            }
            self._save(task_id, force=True)
        return task_id

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            task = self._tasks.get(task_id)
            return dict(task) if task else None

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

    def list_terminal_tasks(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            tasks = [dict(t) for t in self._tasks.values()
                     if t['status'] in TERMINAL_STATUSES]
        tasks.sort(key=lambda t: t.get('completed_at') or t['created_at'],
                   reverse=True)
        return tasks[:limit]

    def delete_task(self, task_id: str) -> bool:
        with self._lock:
            existed = self._tasks.pop(task_id, None) is not None
            path = self._task_path(task_id)
            if os.path.exists(path):
                os.remove(path)
            self._last_save.pop(task_id, None)
        return existed

    # ----- crash recovery ---------------------------------------------
    def _scrub_task_files(self, task_id: str) -> None:
        for path in (os.path.join(self.settings.frame_folder, task_id),
                     os.path.join(self.settings.video_folder, task_id),
                     os.path.join(self.settings.upload_folder, task_id)):
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
            elif os.path.exists(path):
                try:
                    os.remove(path)
                except OSError as exc:
                    logger.error(f'Cleanup failed for {path}: {exc}')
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
        """Mark stale non-terminal tasks failed and scrub their files."""
        handled = 0
        with self._lock:
            ids = list(self._tasks.keys())
        for task_id in ids:
            task = self.get_task(task_id)
            if task and task['status'] in INTERRUPTED_STATUSES:
                self._scrub_task_files(task_id)
                self.fail_task(task_id, INTERRUPTED_MESSAGE)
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
