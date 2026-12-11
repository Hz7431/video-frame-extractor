"""Per-user storage accounting, quota checks and disk-headroom protection."""
import os
import shutil
from typing import Any, Dict, Optional

from ..config import Settings
from ..utils.files import dir_size

_MB = 1024 * 1024


class StorageError(RuntimeError):
    """Base class for upload rejections."""

    status = 400


class QuotaExceeded(StorageError):
    status = 413


class DiskFull(StorageError):
    status = 507


class StorageService:
    def __init__(self, settings: Settings, task_manager, detect_jobs,
                 compressor=None, users=None):
        self.settings = settings
        self.task_manager = task_manager
        self.detect_jobs = detect_jobs
        self.compressor = compressor
        self.users = users

    # ----- usage ------------------------------------------------------
    def task_usage(self, user_id: str) -> int:
        return sum(self._task_bytes(task)
                   for task in self.task_manager.iter_tasks(user_id=user_id))

    def detect_usage(self, user_id: str) -> int:
        total = 0
        for job in self.detect_jobs.iter_jobs(user_id=user_id):
            total += self._job_bytes(job)
        return total

    def usage(self, user_id: str) -> Dict[str, int]:
        tasks = self.task_usage(user_id)
        detect = self.detect_usage(user_id)
        compress = 0
        if self.compressor is not None and hasattr(self.compressor,
                                                   'usage_bytes'):
            compress = int(self.compressor.usage_bytes(user_id) or 0)
        return {'tasks': tasks, 'detect': detect, 'compress': compress,
                'total': tasks + detect + compress}

    def _task_bytes(self, task: Dict[str, Any]) -> int:
        result = task.get('result') or {}
        cached = result.get('storage_bytes') or task.get('storage_bytes') or 0
        if task.get('status') in ('completed', 'failed', 'cancelled') \
                and cached:
            return int(cached)
        task_id = task['task_id']
        total = 0
        for folder in (self.settings.frame_folder,
                       self.settings.video_folder,
                       self.settings.upload_folder):
            total += dir_size(os.path.join(folder, task_id))
        archive = (result.get('archive') or {}).get('filename')
        if archive:
            total += dir_size(os.path.join(self.settings.archive_folder,
                                           archive))
        if cached or task.get('status') in ('completed', 'failed',
                                            'cancelled'):
            self.task_manager.set_storage_bytes(task_id, total)
        return total

    def _job_bytes(self, job: Dict[str, Any]) -> int:
        cached = int(job.get('storage_bytes') or 0)
        terminal = job.get('status') in ('completed', 'partial', 'failed',
                                         'interrupted')
        if terminal and cached:
            return cached
        total = dir_size(self.detect_jobs.job_dir(job['job_id']))
        if terminal and hasattr(self.detect_jobs, 'set_storage_bytes'):
            self.detect_jobs.set_storage_bytes(job['job_id'], total)
        return total

    # ----- admission --------------------------------------------------
    def disk_free(self) -> int:
        try:
            return shutil.disk_usage(self.settings.data_folder).free
        except OSError:
            return 0

    def disk_summary(self) -> Dict[str, Any]:
        total = free = 0
        try:
            usage = shutil.disk_usage(self.settings.data_folder)
            total, free = usage.total, usage.free
        except OSError:
            pass
        reserve = max(0, int(self.settings.disk_reserve_mb or 0)) * _MB
        tight = bool(total) and free - reserve < 2 * 1024 ** 3
        return {'total': total, 'free': free, 'reserve': reserve,
                'tight': tight}

    def check_upload(self, user_id: str, incoming_bytes: int = 0) -> None:
        incoming = max(0, int(incoming_bytes or 0))
        user = self.users.get(user_id) if self.users is not None else None
        if user is not None:
            quota = max(0, int(user.get('quota_mb') or 0)) * _MB
            if quota:
                used = self.usage(user_id)['total']
                if used + incoming > quota:
                    raise QuotaExceeded(
                        f'存储配额不足：已用 {used / _MB:.1f}MB，'
                        f'本次需要 {incoming / _MB:.1f}MB，'
                        f'配额 {quota / _MB:.0f}MB。请先在历史记录中清理，'
                        f'或联系管理员调整配额。')
        reserve = max(0, int(self.settings.disk_reserve_mb or 0)) * _MB
        free = self.disk_free()
        if free - incoming < reserve:
            used = self.usage(user_id)['total'] if user is not None else 0
            used_text = (f'{used / 1024 ** 3:.2f}GB' if used >= 1024 ** 3
                         else f'{used / _MB:.1f}MB')
            own = f'你的账号已占用 {used_text}。' if user is not None else ''
            raise DiskFull(
                f'服务器磁盘空间不足：可用 {free / 1024 ** 3:.1f}GB，'
                f'需保留 {reserve / 1024 ** 3:.1f}GB。{own}'
                f'请到「历史记录」或「压缩」页删除不再需要的文件后重试，'
                f'或联系管理员扩容。')

    def can_fit(self, user_id: str, incoming_bytes: int = 0) -> Optional[str]:
        try:
            self.check_upload(user_id, incoming_bytes)
            return None
        except StorageError as exc:
            return str(exc)
