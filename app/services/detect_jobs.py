"""Persistent online-detect jobs: multi-image batch detection + history.

Every session on the ``/detect`` page becomes a *job* — a self-contained
folder under ``data/detect_jobs/<job_id>/``::

    job.json                     metadata + per-image records (atomic write)
    images/001_xxx.jpg           the uploaded originals (kept as-is)
    annotated/001_xxx.jpg        box-annotated previews
    crops/001_xxx/*.jpg          crop regions of that image
    exports/*.zip                cached download archives

Because the job is written to disk after every finished image, the online
detect module behaves like the video pipeline: results survive a page
refresh, a browser crash or a server restart, and show up in the history
list with download / delete / note support.
"""
import json
import os
import shutil
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..config import Settings
from ..utils.files import dir_size
from ..utils.transaction import atomic_text_write

JOB_STATUS_RUNNING = 'running'
JOB_STATUS_COMPLETED = 'completed'
JOB_STATUS_PARTIAL = 'partial'
JOB_STATUS_FAILED = 'failed'
JOB_STATUS_INTERRUPTED = 'interrupted'

TERMINAL_JOB_STATUSES = frozenset({
    JOB_STATUS_COMPLETED, JOB_STATUS_PARTIAL, JOB_STATUS_FAILED,
    JOB_STATUS_INTERRUPTED,
})
#: Statuses a delete/list filter may ask for.
ALL_JOB_STATUSES = (
    JOB_STATUS_RUNNING, JOB_STATUS_COMPLETED, JOB_STATUS_PARTIAL,
    JOB_STATUS_FAILED, JOB_STATUS_INTERRUPTED,
)

INTERRUPTED_MESSAGE = '服务重启导致识别中断，结果可能不完整'


def _now() -> str:
    return datetime.now().isoformat(timespec='seconds')


def new_job_id() -> str:
    return uuid.uuid4().hex


def summarize_images(images: Sequence[dict]) -> Dict[str, Any]:
    """Aggregate per-image records into the job summary dict."""
    ok = [im for im in images if im.get('status') == 'ok']
    failed = [im for im in images if im.get('status') != 'ok']
    detected = [im for im in images if (im.get('detections') or [])]

    total_crops = 0
    total_detections = 0
    class_counts: Dict[str, int] = {}
    class_crops: Dict[str, int] = {}
    confs: List[float] = []
    for im in images:
        dets = im.get('detections') or []
        total_detections += len(dets)
        confs.extend(float(d.get('conf') or 0.0) for d in dets)
        for c in im.get('crops') or []:
            total_crops += 1
            name = c.get('class') or 'item'
            class_crops[name] = class_crops.get(name, 0) + 1
        for d in dets:
            name = d.get('class') or 'item'
            class_counts[name] = class_counts.get(name, 0) + 1

    summary: Dict[str, Any] = {
        'images': len(images),
        'images_ok': len(ok),
        'images_failed': len(failed),
        'images_detected': len(detected),
        'images_empty': len(ok) - len(detected),
        'total_detections': total_detections,
        'total_crops': total_crops,
        'class_counts': class_counts,
        'class_crops': class_crops,
        'detection_rate': round(len(detected) / len(images), 4) if images else 0.0,
        'avg_crops_per_image': round(total_crops / len(images), 3) if images else 0.0,
    }
    if confs:
        summary['conf'] = {
            'min': round(min(confs), 3),
            'max': round(max(confs), 3),
            'mean': round(sum(confs) / len(confs), 3),
        }
    else:
        summary['conf'] = {'min': 0.0, 'max': 0.0, 'mean': 0.0}
    return summary


def resolve_job_status(images: Sequence[dict], finalized: bool) -> str:
    """Derive the job status from its image records."""
    if not images:
        return JOB_STATUS_FAILED if finalized else JOB_STATUS_RUNNING
    ok = sum(1 for im in images if im.get('status') == 'ok')
    if ok == len(images):
        return JOB_STATUS_COMPLETED
    if ok:
        return JOB_STATUS_PARTIAL
    return JOB_STATUS_FAILED


class DetectJobStore:
    """Thread-safe, file-backed store of online detect jobs."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.root = settings.detect_job_folder
        self._lock = threading.RLock()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        os.makedirs(self.root, exist_ok=True)
        self._load_all()

    # ------------------------------------------------------------------
    # paths
    # ------------------------------------------------------------------

    def job_dir(self, job_id: str) -> str:
        return os.path.join(self.root, job_id)

    def job_path(self, job_id: str) -> str:
        return os.path.join(self.job_dir(job_id), 'job.json')

    def images_dir(self, job_id: str) -> str:
        return os.path.join(self.job_dir(job_id), 'images')

    def annotated_dir(self, job_id: str) -> str:
        return os.path.join(self.job_dir(job_id), 'annotated')

    def crops_dir(self, job_id: str) -> str:
        return os.path.join(self.job_dir(job_id), 'crops')

    def exports_dir(self, job_id: str) -> str:
        return os.path.join(self.job_dir(job_id), 'exports')

    def ensure_dirs(self, job_id: str) -> None:
        for path in (self.job_dir(job_id), self.images_dir(job_id),
                     self.crops_dir(job_id), self.exports_dir(job_id)):
            os.makedirs(path, exist_ok=True)

    # ------------------------------------------------------------------
    # persistence
    # ------------------------------------------------------------------

    def _load_all(self) -> None:
        for name in os.listdir(self.root):
            path = os.path.join(self.root, name)
            job_file = os.path.join(path, 'job.json')
            if not os.path.isdir(path) or not os.path.isfile(job_file):
                continue
            try:
                with open(job_file, encoding='utf-8') as f:
                    job = json.load(f)
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(job, dict) or not job.get('job_id'):
                continue
            # A job left in 'running' means the server died (or the browser
            # was closed) before the client could finalize it: keep whatever
            # images were already finished, but flag the record as truncated.
            if job.get('status') == JOB_STATUS_RUNNING:
                job['status'] = JOB_STATUS_INTERRUPTED
                job['interrupted'] = True
                job['message'] = INTERRUPTED_MESSAGE
                job['finished_at'] = job.get('finished_at') or _now()
                job['summary'] = summarize_images(job.get('images') or [])
                self._jobs[job['job_id']] = job
                self._write(job)
            else:
                self._jobs[job['job_id']] = job

    def _write(self, job: Dict[str, Any]) -> None:
        atomic_text_write(self.job_path(job['job_id']),
                          json.dumps(job, ensure_ascii=False, indent=2))

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    def create(self, *, model_id: Optional[str], model_name: str,
               model_format: str, params: Dict[str, Any],
               note: str = '', user_id: str = 'local') -> Dict[str, Any]:
        job_id = new_job_id()
        self.ensure_dirs(job_id)
        now = _now()
        job = {
            'job_id': job_id,
            'user_id': user_id or 'local',
            'status': JOB_STATUS_RUNNING,
            'created_at': now,
            'updated_at': now,
            'finished_at': None,
            'model_id': model_id,
            'model_name': model_name,
            'model_format': model_format,
            'params': params,
            'note': (note or '').strip()[:500],
            'images': [],
            'summary': summarize_images([]),
            'message': '正在识别...',
            'total_elapsed_ms': 0,
            'interrupted': False,
        }
        with self._lock:
            self._jobs[job_id] = job
            self._write(job)
        return dict(job)

    @staticmethod
    def _owned(job: Dict[str, Any], user_id: Optional[str]) -> bool:
        return user_id is None or job.get('user_id') == user_id

    def get(self, job_id: str,
            user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or not self._owned(job, user_id):
                return None
            return json.loads(json.dumps(job))

    def iter_jobs(self, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            return [json.loads(json.dumps(j)) for j in self._jobs.values()
                    if self._owned(j, user_id)]

    def migrate_owner(self, uid: str) -> int:
        """Assign legacy jobs without an owner (or the auth-off 'local' id)."""
        moved = 0
        with self._lock:
            for job in self._jobs.values():
                owner = job.get('user_id')
                if owner and (owner != 'local' or uid == 'local'):
                    continue
                job['user_id'] = uid
                self._write(job)
                moved += 1
        return moved

    def add_image(self, job_id: str, record: Dict[str, Any]) -> Optional[dict]:
        """Append one finished image record and persist immediately."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return None
            record['index'] = len(job['images']) + 1
            job['images'].append(record)
            # More images can arrive after a mid-run finalize(): go back to
            # 'running' until the client closes the job for good.
            if job.get('status') in TERMINAL_JOB_STATUSES:
                job['status'] = JOB_STATUS_RUNNING
            job['updated_at'] = _now()
            job['summary'] = summarize_images(job['images'])
            job['total_elapsed_ms'] = int(
                job.get('total_elapsed_ms', 0)
                + int(record.get('elapsed_ms') or 0))
            job['message'] = (
                f"已识别 {len(job['images'])} 张，"
                f"检出目标 {job['summary']['total_detections']} 个")
            self._write(job)
            return json.loads(json.dumps(record))

    def finalize(self, job_id: str,
                 user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or not self._owned(job, user_id):
                return None
            job['status'] = resolve_job_status(job['images'], finalized=True)
            job['summary'] = summarize_images(job['images'])
            job['finished_at'] = _now()
            job['updated_at'] = job['finished_at']
            job['message'] = self._done_message(job)
            job['storage_bytes'] = dir_size(self.job_dir(job_id))
            self._write(job)
            return json.loads(json.dumps(job))

    @staticmethod
    def _done_message(job: Dict[str, Any]) -> str:
        s = job['summary']
        if not s['images']:
            return '未上传任何图片'
        if job['status'] == JOB_STATUS_COMPLETED:
            return (f"全部 {s['images']} 张识别完成，"
                    f"共检出 {s['total_detections']} 个目标")
        if job['status'] == JOB_STATUS_PARTIAL:
            return (f"{s['images_ok']}/{s['images']} 张识别成功，"
                    f"{s['images_failed']} 张失败")
        return '全部图片识别失败'

    def set_storage_bytes(self, job_id: str, size: int) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job['storage_bytes'] = max(0, int(size or 0))
            self._write(job)

    def update_note(self, job_id: str, note: str,
                    user_id: Optional[str] = None) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or not self._owned(job, user_id):
                return False
            job['note'] = (note or '').strip()[:500]
            job['updated_at'] = _now()
            self._write(job)
        return True

    def save(self, job: Dict[str, Any]) -> bool:
        """Persist an updated in-memory job record (e.g. after attaching a
        gradient figure or editing metadata)."""
        job_id = job.get('job_id')
        if not job_id:
            return False
        with self._lock:
            self._jobs[job_id] = job
            job['updated_at'] = _now()
            self._write(job)
        return True

    def delete(self, job_id: str, user_id: Optional[str] = None) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or not self._owned(job, user_id):
                return False
            self._jobs.pop(job_id, None)
        shutil.rmtree(self.job_dir(job_id), ignore_errors=True)
        return True

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------

    def _all_jobs(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [json.loads(json.dumps(j)) for j in self._jobs.values()]

    @staticmethod
    def _matches(job: Dict[str, Any], q: Optional[str],
                 status: Optional[str], date_from: Optional[str],
                 date_to: Optional[str]) -> bool:
        if status == 'active':
            if job.get('status') not in (JOB_STATUS_RUNNING,
                                         JOB_STATUS_PARTIAL):
                return False
        elif status and job.get('status') != status:
            return False
        if date_from and (job.get('created_at') or '')[:10] < date_from:
            return False
        if date_to and (job.get('created_at') or '')[:10] > date_to:
            return False
        if q:
            needle = q.lower()
            haystack = ' '.join([
                job.get('job_id', ''),
                job.get('model_name') or '',
                job.get('note') or '',
                ' '.join(im.get('name') or '' for im in job.get('images') or []),
            ]).lower()
            if needle not in haystack:
                return False
        return True

    def query(self, *, q: Optional[str] = None, status: Optional[str] = None,
              date_from: Optional[str] = None, date_to: Optional[str] = None,
              limit: int = 12, offset: int = 0,
              user_id: Optional[str] = None
              ) -> Tuple[List[Dict[str, Any]], int]:
        jobs = [j for j in self._all_jobs()
                if self._owned(j, user_id)
                and self._matches(j, q, status, date_from, date_to)]
        jobs.sort(key=lambda j: j.get('finished_at')
                  or j.get('updated_at') or j.get('created_at') or '',
                  reverse=True)
        total = len(jobs)
        page = jobs[offset:] if limit <= 0 else jobs[offset:offset + limit]
        return page, total

    def stats(self, *, q: Optional[str] = None, status: Optional[str] = None,
              date_from: Optional[str] = None, date_to: Optional[str] = None,
              user_id: Optional[str] = None
              ) -> Dict[str, Any]:
        jobs = [j for j in self._all_jobs()
                if self._owned(j, user_id)
                and self._matches(j, q, status, date_from, date_to)]
        out = {
            'jobs': len(jobs),
            'completed': 0, 'partial': 0, 'failed': 0,
            'running': 0, 'interrupted': 0,
            'images': 0, 'crops': 0, 'detections': 0,
        }
        for j in jobs:
            key = j.get('status') or JOB_STATUS_FAILED
            if key in out:
                out[key] += 1
            s = j.get('summary') or {}
            out['images'] += s.get('images', 0)
            out['crops'] += s.get('total_crops', 0)
            out['detections'] += s.get('total_detections', 0)
        return out

    # ------------------------------------------------------------------
    # serialisation helpers
    # ------------------------------------------------------------------

    def normalize_rel(self, job_id: str, rel: str) -> str:
        """Resolve a (possibly legacy/bare) job-relative media path.

        Old records sometimes stored only the bare file name (e.g.
        ``002_4_5_00s0002f_003.jpg``) instead of ``thumbs/…`` /
        ``annotated/…`` / ``images/…``, which made every front-end <img>
        request 404.  Try the value itself, then the known sub-folders;
        return the first path that actually exists.
        """
        rel = (rel or '').strip()
        if not rel or rel.startswith('/') or '..' in rel.split('/'):
            return rel
        base = self.job_dir(job_id)
        candidates = [rel]
        base_name = os.path.basename(rel.replace('\\', '/'))
        if '/' not in rel and '\\' not in rel:
            candidates += [f'thumbs/{base_name}', f'annotated/{base_name}',
                           f'images/{base_name}']
        for cand in candidates:
            if os.path.isfile(os.path.join(base, *cand.split('/'))):
                return cand
        return rel

    def to_summary(self, job: Dict[str, Any]) -> Dict[str, Any]:
        """Compact card payload for the history list."""
        images = job.get('images') or []
        job_id = job.get('job_id') or ''
        thumbs = []
        for im in images:
            # Prefer the dedicated small thumbnail; fall back to the
            # annotated preview (legacy jobs recorded only that field).
            t = self.normalize_rel(job_id, im.get('thumb')
                                   or im.get('annotated') or '')
            if t:
                thumbs.append(t)
        thumbs = thumbs[:4]
        return {
            'job_id': job_id,
            'status': job.get('status'),
            'created_at': job.get('created_at'),
            'finished_at': job.get('finished_at'),
            'model_name': job.get('model_name'),
            'note': job.get('note') or '',
            'params': job.get('params') or {},
            'summary': job.get('summary') or summarize_images(images),
            'image_names': [im.get('name') for im in images[:8]],
            'thumbs': thumbs,
            'message': job.get('message') or '',
        }

    def cleanup_expired_exports(self, ttl_seconds: float = 3600.0) -> int:
        """Drop cached ZIPs whose job is gone or that are older than TTL."""
        removed = 0
        now = time.time()
        if not os.path.isdir(self.root):
            return 0
        with self._lock:
            known = set(self._jobs.keys())
        for name in os.listdir(self.root):
            if name not in known:
                shutil.rmtree(os.path.join(self.root, name),
                              ignore_errors=True)
                continue
            exports = os.path.join(self.root, name, 'exports')
            if not os.path.isdir(exports):
                continue
            for fname in os.listdir(exports):
                fpath = os.path.join(exports, fname)
                try:
                    if now - os.path.getmtime(fpath) > ttl_seconds:
                        os.remove(fpath)
                        removed += 1
                except OSError:
                    pass
        return removed
