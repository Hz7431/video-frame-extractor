"""Batch video compression backed by ffmpeg.

Each compression *job* owns a folder under ``data/compress/<job_id>/``::

    job.json                  metadata + per-item records (atomic writes)
    items/001/input.mp4       the uploaded original
    items/001/output.mp4      the compressed result
    downloads/*.zip           cached "download all" archive
    tmp/                      in-flight uploads (removed after a move)

A background thread per job walks the item list sequentially.  Progress is
parsed from ``ffmpeg -progress pipe:1`` so the UI can show a real percentage
instead of an indefinite spinner.  Only one ffmpeg process per job runs at a
time; different jobs may run concurrently (each capped by
``settings.compress_threads``).
"""
import json
import os
import shutil
import subprocess
import threading
import time
import uuid
import zipfile
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..config import Settings
from ..utils.files import dir_size
from ..utils.transaction import atomic_text_write
from ..utils.validation import safe_video_stem

ST_QUEUED = 'queued'
ST_PROCESSING = 'processing'
ST_COMPLETED = 'completed'
ST_PARTIAL = 'partial'
ST_FAILED = 'failed'
ST_CANCELLED = 'cancelled'

TERMINAL_STATUSES = frozenset({ST_COMPLETED, ST_PARTIAL, ST_FAILED,
                               ST_CANCELLED})

INTERRUPTED_MESSAGE = '服务重启导致压缩中断，请重新上传'

PRESETS = {
    'tiny':     {'max_side': 640,  'crf': 30, 'fps': 24},
    'balanced': {'max_side': 1280, 'crf': 26, 'fps': None},
    'quality':  {'max_side': 1920, 'crf': 22, 'fps': None},
    'shrink':   {'max_side': None, 'crf': 28, 'fps': None},
}

PRESET_LABELS = {
    'tiny': '最小体积 · 640p',
    'balanced': '均衡 · 1280p',
    'quality': '高质量 · 1920p',
    'shrink': '仅压缩 · 不缩放',
}


class CompressError(RuntimeError):
    """Invalid request or state for a compression job."""


class CompressUnavailable(CompressError):
    """ffmpeg / ffprobe is not installed on this server."""


def build_ffmpeg_args(preset: str, src: str, dst: str, threads: int = 2,
                      src_w: int = 0, src_h: int = 0,
                      src_fps: float = 0.0) -> List[str]:
    """Build the ffmpeg argument list for one compression run.

    Scaling never upscales: the ``-vf`` chain is only added when the source
    is wider than the preset's ``max_side`` (or, for ``tiny``, when its fps
    exceeds the cap).  ``src_w``/``src_h``/``src_fps`` come from ffprobe.
    """
    p = PRESETS.get(preset) or PRESETS['balanced']
    vf = []
    if p['max_side'] and src_w and src_w > p['max_side']:
        vf.append(f"scale='min({p['max_side']},iw)':-2")
    if p['fps'] and src_fps and src_fps > p['fps'] + 0.01:
        vf.append(f'fps={p["fps"]}')

    args = ['-hide_banner', '-y', '-i', src]
    if vf:
        args += ['-vf', ','.join(vf)]
    args += [
        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', str(p['crf']),
        '-pix_fmt', 'yuv420p',
        '-c:a', 'aac', '-b:a', '128k',
        '-movflags', '+faststart',
        '-threads', str(max(1, int(threads or 1))),
        '-progress', 'pipe:1', '-nostats',
        dst,
    ]
    return args


def _now() -> str:
    return datetime.now().isoformat(timespec='seconds')


class VideoCompressor:
    """Thread-safe, file-backed batch compression queue."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.root = settings.compress_folder
        os.makedirs(self.root, exist_ok=True)
        self._lock = threading.RLock()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._threads: Dict[str, threading.Thread] = {}
        self._procs: Dict[str, subprocess.Popen] = {}
        self._available_cache: Optional[bool] = None
        self._cleanup_started = False
        self._load_all()

    # ------------------------------------------------------------------
    # paths & persistence
    # ------------------------------------------------------------------

    def job_dir(self, job_id: str) -> str:
        return os.path.join(self.root, job_id)

    def _job_path(self, job_id: str) -> str:
        return os.path.join(self.job_dir(job_id), 'job.json')

    def _persist(self, job: Dict[str, Any]) -> None:
        atomic_text_write(self._job_path(job['job_id']),
                          json.dumps(job, ensure_ascii=False, indent=2))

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
            if job.get('status') in (ST_QUEUED, ST_PROCESSING):
                # The process died mid-run: keep finished outputs, remove
                # half-written ones and report the interruption.
                done = 0
                for item in job.get('items') or []:
                    if item.get('status') == 'done':
                        done += 1
                        continue
                    item['status'] = 'failed'
                    item['error'] = INTERRUPTED_MESSAGE
                    out = item.get('output')
                    if out:
                        try:
                            os.remove(os.path.join(path, *out.split('/')))
                        except OSError:
                            pass
                job['status'] = ST_PARTIAL if done else ST_FAILED
                job['message'] = INTERRUPTED_MESSAGE
                job['finished_at'] = job.get('finished_at') or _now()
                job['updated_at'] = _now()
                self._persist(job)
            self._jobs[job['job_id']] = job

    # ------------------------------------------------------------------
    # availability
    # ------------------------------------------------------------------

    def available(self) -> bool:
        if self._available_cache is None:
            self._available_cache = bool(
                shutil.which(self.settings.ffmpeg_bin)
                and shutil.which(self.settings.ffprobe_bin))
        return self._available_cache

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    def create_job(self, user_id: str, preset: str = 'balanced'
                   ) -> Dict[str, Any]:
        if not self.available():
            raise CompressUnavailable('服务器未安装 ffmpeg，无法压缩视频')
        preset = preset if preset in PRESETS else 'balanced'
        job_id = uuid.uuid4().hex
        os.makedirs(self.job_dir(job_id), exist_ok=True)
        now = _now()
        job = {
            'job_id': job_id,
            'user_id': user_id or 'local',
            'status': ST_QUEUED,
            'preset': preset,
            'preset_label': PRESET_LABELS.get(preset, preset),
            'created_at': now,
            'updated_at': now,
            'finished_at': None,
            'progress': 0,
            'message': '等待上传...',
            'cancel_requested': False,
            'items': [],
        }
        with self._lock:
            self._jobs[job_id] = job
            self._persist(job)
        return self._copy(job)

    @staticmethod
    def _copy(job: Dict[str, Any]) -> Dict[str, Any]:
        return json.loads(json.dumps(job))

    @staticmethod
    def _owned(job: Dict[str, Any], user_id: Optional[str]) -> bool:
        return user_id is None or job.get('user_id') == user_id

    def get(self, job_id: str,
            user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or not self._owned(job, user_id):
                return None
            return self._copy(job)

    def iter_jobs(self, user_id: Optional[str] = None
                  ) -> List[Dict[str, Any]]:
        with self._lock:
            return [self._copy(j) for j in self._jobs.values()
                    if self._owned(j, user_id)]

    def query(self, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        jobs = self.iter_jobs(user_id)
        jobs.sort(key=lambda j: j.get('created_at') or '', reverse=True)
        return jobs

    def migrate_owner(self, uid: str) -> int:
        moved = 0
        with self._lock:
            for job in self._jobs.values():
                owner = job.get('user_id')
                if owner and (owner != 'local' or uid == 'local'):
                    continue
                job['user_id'] = uid
                self._persist(job)
                moved += 1
        return moved

    def purge_user(self, uid: str) -> int:
        jobs = self.iter_jobs(user_id=uid)
        for job in jobs:
            self.delete(job['job_id'])
        return len(jobs)

    def add_video(self, job_id: str, filename: str, temp_path: str,
                  user_id: Optional[str] = None) -> Dict[str, Any]:
        """Attach one already-saved upload and kick the worker."""
        ext = os.path.splitext(filename or '')[1].lower().lstrip('.')
        if ext not in self.settings.allowed_extensions:
            raise CompressError('不支持的视频格式：'
                                + ', '.join(self.settings.allowed_extensions))
        ext = ext or 'mp4'
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or not self._owned(job, user_id):
                raise CompressError('压缩任务不存在或已被删除')
            if len(job['items']) >= self.settings.compress_max_items:
                raise CompressError(
                    f'单个压缩任务最多 {self.settings.compress_max_items} '
                    f'个视频')
            index = len(job['items']) + 1
            item_dir = os.path.join(self.job_dir(job_id), 'items',
                                    f'{index:03d}')
            os.makedirs(item_dir, exist_ok=True)
            input_name = f'input.{ext}'
            dest = os.path.join(item_dir, input_name)
            shutil.move(temp_path, dest)
            try:
                source_size = os.path.getsize(dest)
            except OSError:
                source_size = 0
            item = {
                'index': index,
                'name': filename,
                'input': f'items/{index:03d}/{input_name}',
                'output': f'items/{index:03d}/output.mp4',
                'output_name': safe_video_stem(
                    filename, fallback=f'video_{index:03d}'
                ) + '_compressed.mp4',
                'status': 'pending',
                'progress': 0,
                'error': None,
                'input_bytes': source_size,
                'output_bytes': 0,
                'duration': 0,
                'width': 0,
                'height': 0,
                'fps': 0,
                'started_at': None,
                'finished_at': None,
            }
            if job.get('status') in TERMINAL_STATUSES:
                job['status'] = ST_QUEUED
                job['finished_at'] = None
                job['progress'] = 0
            job['items'].append(item)
            job['updated_at'] = _now()
            job['message'] = f'已添加 {len(job["items"])} 个视频'
            self._persist(job)
            snapshot = self._copy(item)
        self.start(job_id)
        return snapshot

    def start(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.get('cancel_requested'):
                return
            thread = self._threads.get(job_id)
            if thread is not None and thread.is_alive():
                return
            if not any(i.get('status') == 'pending'
                       for i in job.get('items') or []):
                self._finish_locked(job)
                return
            job['status'] = ST_PROCESSING
            job['message'] = '正在压缩...'
            self._persist(job)
            thread = threading.Thread(target=self._worker, args=(job_id,),
                                      daemon=True)
            self._threads[job_id] = thread
        thread.start()

    def wait(self, job_id: str, timeout: float = 120.0) -> Dict[str, Any]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            job = self.get(job_id)
            if job is None:
                raise CompressError('压缩任务不存在或已被删除')
            if job.get('status') in TERMINAL_STATUSES:
                return job
            time.sleep(0.2)
        raise CompressError('压缩超时，请稍后刷新查看')

    # ------------------------------------------------------------------
    # worker
    # ------------------------------------------------------------------

    def _worker(self, job_id: str) -> None:
        try:
            while True:
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job is None:
                        return
                    if job.get('cancel_requested'):
                        self._finish_locked(job, ST_CANCELLED)
                        return
                    item = next((i for i in job['items']
                                 if i.get('status') == 'pending'), None)
                    if item is None:
                        self._finish_locked(job)
                        return
                    item['status'] = 'running'
                    item['progress'] = 0
                    item['started_at'] = _now()
                    job['message'] = (
                        f"正在压缩 {item['index']}/{len(job['items'])}："
                        f"{item['name']}")
                    job['updated_at'] = _now()
                    self._persist(job)
                    preset = job['preset']
                self._process_item(job_id, item, preset)
        except Exception as exc:  # noqa: BLE001 - reported in the job record
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    for item in job['items']:
                        if item.get('status') in ('pending', 'running'):
                            item['status'] = 'failed'
                            item['error'] = f'{type(exc).__name__}: {exc}'
                    self._finish_locked(job, ST_FAILED,
                                        message=f'压缩失败：{exc}')
        finally:
            with self._lock:
                self._threads.pop(job_id, None)
                self._procs.pop(job_id, None)

    def _finish_locked(self, job: Dict[str, Any],
                       status: Optional[str] = None,
                       message: Optional[str] = None) -> None:
        items = job.get('items') or []
        done = sum(1 for i in items if i.get('status') == 'done')
        failed = sum(1 for i in items if i.get('status') == 'failed')
        cancelled = sum(1 for i in items if i.get('status') == 'cancelled')
        if status is None:
            if not items or failed == 0 and cancelled == 0:
                status = ST_COMPLETED
            elif done == 0 and cancelled == len(items):
                status = ST_CANCELLED
            elif done == 0:
                status = ST_FAILED
            else:
                status = ST_PARTIAL
        job['status'] = status
        job['cancel_requested'] = False
        job['progress'] = 0 if status == ST_CANCELLED else 100
        job['finished_at'] = _now()
        job['updated_at'] = job['finished_at']
        if message is None:
            if status == ST_COMPLETED:
                message = f'压缩完成，共 {done} 个视频'
            elif status == ST_PARTIAL:
                message = f'{done} 个成功，{failed} 个失败'
            elif status == ST_FAILED:
                message = '全部压缩失败'
            elif status == ST_CANCELLED:
                message = '压缩已取消'
        job['message'] = message
        self._persist(job)

    def _probe(self, path: str) -> Dict[str, float]:
        cmd = [self.settings.ffprobe_bin, '-v', 'error',
               '-select_streams', 'v:0',
               '-show_entries', 'stream=width,height,r_frame_rate:format=duration',
               '-of', 'json', path]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CompressError(f'无法读取视频信息：{exc}') from exc
        if proc.returncode != 0:
            detail = proc.stderr.decode('utf-8', 'replace').strip()
            raise CompressError(f'无法读取视频信息：{detail[:300]}')
        try:
            data = json.loads(proc.stdout.decode('utf-8', 'replace') or '{}')
        except json.JSONDecodeError as exc:
            raise CompressError('视频信息解析失败') from exc
        stream = (data.get('streams') or [{}])[0]
        rate = str(stream.get('r_frame_rate') or '0/1')
        num, _, den = rate.partition('/')
        try:
            fps = float(num) / float(den or 1) if float(den or 1) else 0.0
        except (ValueError, ZeroDivisionError):
            fps = 0.0
        try:
            duration = float((data.get('format') or {}).get('duration') or 0)
        except (TypeError, ValueError):
            duration = 0.0
        return {
            'width': int(stream.get('width') or 0),
            'height': int(stream.get('height') or 0),
            'fps': fps,
            'duration': duration,
        }

    def _process_item(self, job_id: str, item: Dict[str, Any],
                      preset: str) -> None:
        src = os.path.join(self.job_dir(job_id), *item['input'].split('/'))
        dst = os.path.join(self.job_dir(job_id), *item['output'].split('/'))
        os.makedirs(os.path.dirname(dst), exist_ok=True)

        try:
            info = self._probe(src)
        except CompressError as exc:
            self._fail_item(job_id, item, str(exc))
            return

        with self._lock:
            item.update({'width': info['width'], 'height': info['height'],
                         'fps': round(info['fps'], 3),
                         'duration': round(info['duration'], 3)})
            job = self._jobs.get(job_id)
            if job:
                self._persist(job)

        args = build_ffmpeg_args(
            preset, src, dst, self.settings.compress_threads,
            src_w=info['width'], src_h=info['height'], src_fps=info['fps'])
        cmd = [self.settings.ffmpeg_bin] + args
        tail: List[str] = []

        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding='utf-8', errors='replace', bufsize=1)
        except OSError as exc:
            self._fail_item(job_id, item, f'无法启动 ffmpeg：{exc}')
            return

        drain = threading.Thread(target=self._drain, args=(proc.stderr, tail),
                                 daemon=True)
        drain.start()
        with self._lock:
            self._procs[job_id] = proc

        duration = info['duration'] or 0.0
        last_persist = 0.0
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line.startswith(('out_time_us=', 'out_time_ms=')):
                    continue
                try:
                    micros = int(line.split('=', 1)[1])
                except (IndexError, ValueError):
                    continue
                percent = min(99.0, 100.0 * (micros / 1e6) / duration) \
                    if duration > 0 else 0.0
                now = time.time()
                with self._lock:
                    item['progress'] = round(percent, 1)
                    job = self._jobs.get(job_id)
                    if job and now - last_persist >= 1.0:
                        last_persist = now
                        self._persist(job)
            proc.wait()
        finally:
            drain.join(timeout=2)
            with self._lock:
                self._procs.pop(job_id, None)

        with self._lock:
            job = self._jobs.get(job_id)
            cancelled = bool(job and job.get('cancel_requested'))
        if cancelled:
            try:
                os.remove(dst)
            except OSError:
                pass
            item['status'] = 'cancelled'
            item['progress'] = 0
            item['finished_at'] = _now()
            self._persist_if_present(job_id)
            return

        if proc.returncode != 0 or not os.path.isfile(dst) \
                or os.path.getsize(dst) == 0:
            detail = tail[-6:]
            message = '；'.join(detail)[-600:] or f'ffmpeg 退出码 {proc.returncode}'
            self._fail_item(job_id, item, f'压缩失败：{message}')
            return

        item['status'] = 'done'
        item['progress'] = 100
        item['output_bytes'] = os.path.getsize(dst)
        item['finished_at'] = _now()
        item['error'] = None
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job['updated_at'] = _now()
                self._persist(job)

    def _persist_if_present(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                self._persist(job)

    @staticmethod
    def _drain(pipe, sink: List[str]) -> None:
        try:
            for line in pipe:
                sink.append(line.rstrip())
                if len(sink) > 40:
                    del sink[0]
        except (OSError, ValueError):
            pass

    def _fail_item(self, job_id: str, item: Dict[str, Any],
                   error: str) -> None:
        item['status'] = 'failed'
        item['error'] = error
        item['progress'] = 0
        item['finished_at'] = _now()
        self._persist_if_present(job_id)

    # ------------------------------------------------------------------
    # cancel / delete
    # ------------------------------------------------------------------

    def cancel(self, job_id: str,
               user_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or not self._owned(job, user_id):
                raise CompressError('压缩任务不存在或已被删除')
            if job.get('status') in TERMINAL_STATUSES:
                return self._copy(job)
            job['cancel_requested'] = True
            job['message'] = '正在取消...'
            for item in job['items']:
                if item.get('status') == 'pending':
                    item['status'] = 'cancelled'
                    item['finished_at'] = _now()
            proc = self._procs.get(job_id)
            alive = bool(self._threads.get(job_id)
                         and self._threads[job_id].is_alive())
            if not alive:
                self._finish_locked(job, ST_CANCELLED)
            self._persist(job)
            snapshot = self._copy(job)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        return snapshot

    def delete(self, job_id: str,
               user_id: Optional[str] = None) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or not self._owned(job, user_id):
                return False
            job['cancel_requested'] = True
            proc = self._procs.get(job_id)
            self._jobs.pop(job_id, None)
            self._threads.pop(job_id, None)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        shutil.rmtree(self.job_dir(job_id), ignore_errors=True)
        return True

    # ------------------------------------------------------------------
    # downloads & storage
    # ------------------------------------------------------------------

    def output_path(self, job_id: str, index: int,
                    user_id: Optional[str] = None) -> Optional[str]:
        job = self.get(job_id, user_id=user_id)
        if not job:
            return None
        item = next((i for i in job['items'] if i.get('index') == index),
                    None)
        if not item or item.get('status') != 'done':
            return None
        path = os.path.join(self.job_dir(job_id), *item['output'].split('/'))
        return path if os.path.isfile(path) else None

    def zip_path(self, job_id: str,
                 user_id: Optional[str] = None) -> str:
        job = self.get(job_id, user_id=user_id)
        if not job:
            raise CompressError('压缩任务不存在或已被删除')
        done = [i for i in job['items'] if i.get('status') == 'done']
        if not done:
            raise CompressError('没有可下载的压缩视频')
        out_dir = os.path.join(self.job_dir(job_id), 'downloads')
        os.makedirs(out_dir, exist_ok=True)
        zip_dest = os.path.join(out_dir,
                                f'compressed_{job_id[:8]}.zip')
        sources = [os.path.join(self.job_dir(job_id),
                                *i['output'].split('/')) for i in done]
        latest = max((os.path.getmtime(p) for p in sources
                      if os.path.isfile(p)), default=0)
        if not os.path.isfile(zip_dest) or os.path.getmtime(zip_dest) < latest:
            used: Dict[str, int] = {}
            tmp = zip_dest + '.tmp'
            with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_STORED) as zf:
                for item in done:
                    src = os.path.join(self.job_dir(job_id),
                                       *item['output'].split('/'))
                    if not os.path.isfile(src):
                        continue
                    name = item['output_name']
                    count = used.get(name, 0)
                    used[name] = count + 1
                    if count:
                        stem, ext = os.path.splitext(name)
                        name = f'{stem}_{count}{ext}'
                    zf.write(src, name)
            os.replace(tmp, zip_dest)
        return zip_dest

    def usage_bytes(self, user_id: str) -> int:
        return sum(dir_size(self.job_dir(job['job_id']))
                   for job in self.iter_jobs(user_id=user_id))

    # ------------------------------------------------------------------
    # retention
    # ------------------------------------------------------------------

    def cleanup_expired(self, max_age: Optional[float] = None) -> int:
        days = max(0, int(self.settings.compress_retention_days or 0))
        max_age = days * 86400.0 if max_age is None else max_age
        if max_age <= 0:
            return 0
        removed = 0
        now = time.time()
        for job in self.iter_jobs():
            if job.get('status') not in TERMINAL_STATUSES:
                continue
            stamp = job.get('finished_at') or job.get('created_at') or ''
            try:
                age = now - datetime.fromisoformat(stamp).timestamp()
            except (TypeError, ValueError):
                age = max_age + 1
            if age > max_age:
                if self.delete(job['job_id']):
                    removed += 1
        # Folders left behind by a crash before job.json was written.
        with self._lock:
            known = set(self._jobs.keys())
        for name in os.listdir(self.root):
            if name in known:
                continue
            path = os.path.join(self.root, name)
            try:
                if now - os.path.getmtime(path) > max_age:
                    shutil.rmtree(path, ignore_errors=True)
                    removed += 1
            except OSError:
                pass
        return removed

    def start_cleanup_loop(self, interval: float = 12 * 3600.0) -> None:
        if self._cleanup_started:
            return
        self._cleanup_started = True

        def _loop():
            while True:
                time.sleep(interval)
                try:
                    self.cleanup_expired()
                except Exception:  # noqa: BLE001 - background maintenance
                    pass

        threading.Thread(target=_loop, daemon=True).start()
