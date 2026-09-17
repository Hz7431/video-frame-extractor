"""
Task management with progress tracking and ETA estimation
Thread-safe for background processing
"""
import json
import os
import uuid
import time
import threading
from datetime import datetime, timedelta
from typing import Dict, Optional, Any
from ..utils.transaction import atomic_write
from ..config import Config


class TaskStatus:
    PENDING = 'pending'
    UPLOADING = 'uploading'
    PROCESSING = 'processing'
    ANALYZING = 'analyzing'
    EXTRACTING = 'extracting'
    PACKAGING = 'packaging'
    COMPLETED = 'completed'
    FAILED = 'failed'
    CANCELLED = 'cancelled'


class TaskManager:
    """
    Manages background tasks with progress tracking.
    Uses file-based storage for persistence across restarts.
    """

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialize()
        return cls._instance

    def _initialize(self):
        self._tasks: Dict[str, Dict] = {}
        self._load_tasks()

    def _load_tasks(self):
        """Load existing tasks from disk"""
        task_dir = Config.TASK_FOLDER
        if not os.path.exists(task_dir):
            return
        for filename in os.listdir(task_dir):
            if filename.endswith('.json'):
                try:
                    task_id = filename[:-5]
                    with open(os.path.join(task_dir, filename), 'r', encoding='utf-8') as f:
                        self._tasks[task_id] = json.load(f)
                except Exception:
                    pass

    def _save_task(self, task_id: str):
        """Persist task to disk"""
        task_path = os.path.join(Config.TASK_FOLDER, f'{task_id}.json')
        with atomic_write(task_path, 'w', encoding='utf-8') as f:
            json.dump(self._tasks[task_id], f, ensure_ascii=False, indent=2)

    def create_task(self, video_filename: str, frame_count: int) -> str:
        """Create a new task and return its ID"""
        task_id = str(uuid.uuid4())
        now = datetime.now().isoformat()
        self._tasks[task_id] = {
            'task_id': task_id,
            'video_filename': video_filename,
            'frame_count': frame_count,
            'status': TaskStatus.PENDING,
            'progress': 0,
            'message': 'Waiting to start...',
            'created_at': now,
            'updated_at': now,
            'started_at': None,
            'completed_at': None,
            'eta_seconds': None,
            'frames_extracted': 0,
            'total_frames_in_video': 0,
            'result': None,
            'error': None
        }
        self._save_task(task_id)
        return task_id

    def update_progress(self, task_id: str, progress: float, message: str,
                       status: str = None, **kwargs):
        """Update task progress and calculate ETA"""
        if task_id not in self._tasks:
            return

        task = self._tasks[task_id]
        task['progress'] = min(99, max(0, progress))
        task['message'] = message
        task['updated_at'] = datetime.now().isoformat()

        if status:
            task['status'] = status

        if not task['started_at'] and status in [TaskStatus.PROCESSING, TaskStatus.EXTRACTING]:
            task['started_at'] = datetime.now().isoformat()

        # Calculate ETA based on progress
        if task['started_at'] and progress > 1:
            start = datetime.fromisoformat(task['started_at'])
            elapsed = (datetime.now() - start).total_seconds()
            if elapsed > 0 and progress > 0:
                total_estimated = elapsed / (progress / 100)
                remaining = total_estimated - elapsed
                task['eta_seconds'] = max(0, int(remaining))

        # Add any extra data
        task.update(kwargs)

        self._save_task(task_id)

    def complete_task(self, task_id: str, result: Dict[str, Any]):
        """Mark task as completed"""
        if task_id not in self._tasks:
            return
        task = self._tasks[task_id]
        task['status'] = TaskStatus.COMPLETED
        task['progress'] = 100
        task['message'] = 'Completed successfully!'
        task['completed_at'] = datetime.now().isoformat()
        task['result'] = result
        task['eta_seconds'] = 0
        self._save_task(task_id)

    def fail_task(self, task_id: str, error: str):
        """Mark task as failed"""
        if task_id not in self._tasks:
            return
        task = self._tasks[task_id]
        task['status'] = TaskStatus.FAILED
        task['message'] = f'Error: {error}'
        task['completed_at'] = datetime.now().isoformat()
        task['error'] = error
        self._save_task(task_id)

    def cancel_task(self, task_id: str):
        """Mark task as cancelled"""
        if task_id not in self._tasks:
            return
        task = self._tasks[task_id]
        if task['status'] in [TaskStatus.COMPLETED, TaskStatus.FAILED]:
            return
        task['status'] = TaskStatus.CANCELLED
        task['message'] = 'Task was cancelled'
        task['completed_at'] = datetime.now().isoformat()
        self._save_task(task_id)

    def get_task(self, task_id: str) -> Optional[Dict]:
        """Get task status"""
        return self._tasks.get(task_id)

    def get_all_tasks(self, limit: int = 50) -> list:
        """Get recent tasks, ordered by creation time"""
        tasks = list(self._tasks.values())
        tasks.sort(key=lambda t: t['created_at'], reverse=True)
        return tasks[:limit]

    def get_completed_tasks(self, limit: int = 50) -> list:
        """Get successfully completed tasks"""
        tasks = [t for t in self._tasks.values() if t['status'] == TaskStatus.COMPLETED]
        tasks.sort(key=lambda t: t['completed_at'] or t['created_at'], reverse=True)
        return tasks[:limit]

    def delete_task(self, task_id: str) -> bool:
        """Delete a task record"""
        if task_id in self._tasks:
            del self._tasks[task_id]
            task_path = os.path.join(Config.TASK_FOLDER, f'{task_id}.json')
            if os.path.exists(task_path):
                os.remove(task_path)
            return True
        return False

    @staticmethod
    def format_eta(seconds: Optional[int]) -> str:
        """Format ETA seconds to human-readable string"""
        if seconds is None:
            return 'Calculating...'
        if seconds < 60:
            return f'{seconds} seconds remaining'
        elif seconds < 3600:
            minutes = seconds // 60
            secs = seconds % 60
            return f'{minutes} min {secs} sec remaining'
        else:
            hours = seconds // 3600
            minutes = (seconds % 3600) // 60
            return f'{hours} hr {minutes} min remaining'
