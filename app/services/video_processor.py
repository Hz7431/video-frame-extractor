"""
Background video processing workflow.

Stages: move upload -> open -> sample/analyze -> smart select ->
grab/retrieve extraction -> thumbnail -> atomic ZIP.  Every output path is
registered with a FileTransaction; any exception or cancellation rolls the
whole task back without leaving orphan files.
"""
import os
import json
import time
import shutil
import zipfile
import logging
import threading
from datetime import datetime
from typing import Dict, List, Set

import cv2
import numpy as np

from ..config import Settings
from ..utils.exceptions import (
    VideoCorruptError, FrameExtractionError, InsufficientFramesError,
)
from ..utils.transaction import FileTransaction
from ..utils.validation import (
    build_frame_filename, number_width, safe_video_stem,
)
from .task_manager import TaskManager, TaskStatus
from .frame_selector import SmartFrameSelector
from .cuvette_detector import best_of_class, expand_box

logger = logging.getLogger(__name__)

_ROTATIONS = {
    90: cv2.ROTATE_90_CLOCKWISE,
    180: cv2.ROTATE_180,
    270: cv2.ROTATE_90_COUNTERCLOCKWISE,
}


class VideoProcessor:
    def __init__(self, settings: Settings, task_manager: TaskManager):
        self.settings = settings
        self.task_manager = task_manager
        self.selector = SmartFrameSelector(settings)
        self._semaphore = threading.BoundedSemaphore(settings.max_concurrent_tasks)
        self._waiting = 0
        self._cancel_flags = {}   # type: Dict[str, bool]
        self._threads = {}       # type: Dict[str, threading.Thread]
        self._lock = threading.Lock()
        self._detector = None
        self._detector_lock = threading.Lock()

    def _get_detector(self):
        """Lazy cuvette detector (12MB model copy + net init ~1s)."""
        with self._detector_lock:
            if self._detector is None:
                from .cuvette_detector import CuvetteDetector
                self._detector = CuvetteDetector(
                    self.settings.cuvette_model_path,
                    conf_thres=self.settings.crop_conf_threshold,
                    iou_thres=self.settings.crop_iou_threshold)
            return self._detector

    # ----- public API --------------------------------------------------
    def start_processing(self, task_id, upload_path, frame_count, smart=True,
                         crop_options=None):
        with self._lock:
            if task_id in self._threads:
                logger.warning(f'Task {task_id} already running')
                return
            self._cancel_flags[task_id] = False
            thread = threading.Thread(
                target=self._worker,
                args=(task_id, upload_path, frame_count, smart, crop_options),
                daemon=True)
            self._threads[task_id] = thread
        thread.start()

    def request_cancel(self, task_id):
        with self._lock:
            if task_id not in self._threads:
                return False
            self._cancel_flags[task_id] = True
        return True

    def wait_task(self, task_id, timeout=60.0):
        with self._lock:
            thread = self._threads.get(task_id)
        if thread:
            thread.join(timeout)

    # ----- worker ------------------------------------------------------
    def _cancelled(self, task_id):
        return self._cancel_flags.get(task_id, False)

    def _check_cancel(self, task_id):
        if self._cancelled(task_id):
            raise KeyboardInterrupt('cancelled')

    @staticmethod
    def _eta(done, total, started):
        """Linear ETA from processed-frame rate since the stage started."""
        elapsed = max(1e-6, time.time() - started)
        rate = done / elapsed
        remaining_units = max(0, total - done)
        return int(remaining_units / rate) if rate > 0 else None

    def _orientation(self, cap):
        prop = getattr(cv2, 'CAP_PROP_ORIENTATION_META', None)
        if prop is None:
            return 0
        try:
            return int(cap.get(prop))
        except Exception:
            return 0

    def _apply_orientation(self, frame, orientation):
        if orientation in _ROTATIONS:
            return cv2.rotate(frame, _ROTATIONS[orientation])
        return frame

    @staticmethod
    def _write_jpeg(path, bgr, quality):
        """Encode + write a JPEG via Python open().

        cv2.imwrite cannot handle non-ASCII paths on Windows (it uses
        fopen internally); the project directory may contain CJK chars.
        """
        ok, buf = cv2.imencode('.jpg', bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if not ok:
            return False
        with open(path, 'wb') as f:
            f.write(buf.tobytes())
        return True

    @staticmethod
    def _read_jpeg(path):
        """Read a JPEG via Python open() + imdecode (unicode-safe)."""
        with open(path, 'rb') as f:
            return cv2.imdecode(np.frombuffer(f.read(), np.uint8),
                                cv2.IMREAD_COLOR)

    def _worker(self, task_id, upload_path, target_count, smart,
                crop_options=None):
        # KeyboardInterrupt is used as an internal cancellation signal so
        # it cannot be confused with a processing error.
        tm = self.task_manager
        s = self.settings
        tx = FileTransaction()
        committed = False
        cap = None
        acquired = False
        started = time.time()
        frame_dir = os.path.join(s.frame_folder, task_id)
        video_dir = os.path.join(s.video_folder, task_id)
        upload_dir = os.path.dirname(upload_path)

        try:
            tx.__enter__()
            os.makedirs(frame_dir, exist_ok=True)
            os.makedirs(video_dir, exist_ok=True)
            tx.add_temp_dir(frame_dir)
            tx.add_temp_dir(video_dir)
            tx.add_temp_dir(upload_dir)

            # Queueing gate (cancellable while waiting).
            with self._lock:
                self._waiting += 1
            while not acquired:
                self._check_cancel(task_id)
                acquired = self._semaphore.acquire(timeout=0.5)
                if not acquired:
                    tm.update_progress(task_id, 1, '排队中，等待其他视频处理完成...')
            with self._lock:
                self._waiting -= 1

            # Move upload into the per-task archive location.
            self._check_cancel(task_id)
            stored_name = f'{task_id[:8]}_{os.path.basename(upload_path)}'
            video_path = os.path.join(video_dir, stored_name)
            shutil.move(upload_path, video_path)

            tm.update_progress(task_id, 5, '正在打开视频...',
                               TaskStatus.PROCESSING, force=True)
            cap = cv2.VideoCapture(video_path)
            if not cap.isOpened():
                raise VideoCorruptError('无法打开视频文件，格式可能不受支持')
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            orientation = self._orientation(cap)
            if total <= 0 or width <= 0 or height <= 0:
                raise VideoCorruptError('视频元数据异常（帧数或分辨率为 0）')
            duration = total / fps
            # ASCII-only prefix for exported frame names: the ORIGINAL
            # uploaded filename. Non-ASCII names (e.g. Chinese) lose the
            # stem entirely, so fall back to a unique task-id prefix.
            video_stem = safe_video_stem(
                tm.get_task(task_id)['video_filename'],
                fallback=f'video_{task_id[:8]}')
            # Zero-pad widths derived from this video so that filename
            # lexical order == chronological order (time-series friendly).
            sec_width = number_width(duration, minimum=2)
            frame_width = number_width(total, minimum=4)
            tm.update_progress(task_id, 8, '分析视频画面...', TaskStatus.ANALYZING,
                               total_frames_in_video=total, force=True)

            # ---- Pass 1: sample candidates (grab-skip + retrieve only targets)
            k = int(min(total, max(target_count * s.candidate_multiplier,
                                   s.candidate_floor)))
            k = max(target_count, min(k, s.candidate_cap))
            wanted = {int(i) for i in np.linspace(0, total - 1, k)}
            candidates = []
            idx = 0
            last_save = [0.0]
            while idx < total and wanted:
                self._check_cancel(task_id)
                if not cap.grab():
                    break
                if idx in wanted:
                    ok, frame = cap.retrieve()
                    if ok:
                        frame = self._apply_orientation(frame, orientation)
                        cand = self.selector.build_candidate(frame, idx, idx / fps)
                        candidates.append(cand)
                    wanted.discard(idx)
                    now = time.time()
                    if now - last_save[0] > s.progress_save_interval:
                        progress = 10 + 45 * idx / total
                        tm.update_progress(task_id, progress,
                                           f'分析画面 {len(candidates)}/{k}...',
                                           eta_seconds=self._eta(
                                               idx, total, started))
                        last_save[0] = now
                idx += 1
            cap.release()
            cap = None
            if not candidates:
                raise InsufficientFramesError('无法从视频中读取任何画面')

            # ---- Selection (pure in-memory)
            tm.update_progress(task_id, 60, '智能筛选最佳帧...', force=True)
            selection = self.selector.select(candidates, target_count, smart=smart)
            # Extract and number strictly in chronological order so that
            # 第N张 follows time order (time-series training friendly).
            chosen = sorted(selection.frames, key=lambda f: f.frame_idx)

            # ---- Pass 2: extract chosen frames with grab/retrieve, early stop
            self._check_cancel(task_id)
            tm.update_progress(task_id, 68, '导出图片...', TaskStatus.EXTRACTING,
                               force=True)
            wanted = {f.frame_idx for f in chosen}  # type: Set[int]
            last_target = max(wanted)
            by_idx = {f.frame_idx: f for f in chosen}
            cap = cv2.VideoCapture(video_path)
            idx = 0
            saved = []  # type: List[str]
            timestamps = []
            source_frames = []
            while idx <= last_target:
                self._check_cancel(task_id)
                if not cap.grab():
                    break
                if idx in wanted:
                    ok, frame = cap.retrieve()
                    if not ok:
                        raise FrameExtractionError(f'第 {idx} 帧解码失败')
                    frame = self._apply_orientation(frame, orientation)
                    name = build_frame_filename(
                        video_stem, len(saved) + 1,
                        by_idx[idx].timestamp, idx,
                        seconds_width=sec_width, frame_width=frame_width)
                    path = os.path.join(frame_dir, name)
                    if not self._write_jpeg(path, frame, s.frame_quality) \
                            or not os.path.exists(path) \
                            or os.path.getsize(path) == 0:
                        raise FrameExtractionError(f'图片写入失败: {name}')
                    saved.append(name)
                    timestamps.append(round(by_idx[idx].timestamp, 3))
                    source_frames.append(idx)
                    progress = 70 + 8 * len(saved) / len(chosen)
                    tm.update_progress(task_id, progress,
                                       f'导出图片 {len(saved)}/{len(chosen)}...',
                                       frames_extracted=len(saved))
                idx += 1
            cap.release()
            cap = None
            if not saved:
                raise FrameExtractionError('没有成功导出任何图片')

            # ---- Optional YOLO cuvette crop (highest-confidence box of
            # the requested class, expanded by crop_margin; frames with
            # no detection keep the original image and are reported).
            crop_files = []  # type: List[str]
            crop_misses = []  # type: List[int]
            crop_meta = None
            crop_result = None
            warnings = list(selection.warnings)
            if crop_options:
                self._check_cancel(task_id)
                crop_class = crop_options['class_name']
                crop_display = '比色皿' if crop_class == 'Cuvette' else '溶液'
                tm.update_progress(task_id, 80,
                                   f'识别并裁剪{crop_display}区域...',
                                   force=True)
                detector = self._get_detector()
                crop_dir = os.path.join(frame_dir, 'crops')
                os.makedirs(crop_dir, exist_ok=True)
                for i, name in enumerate(saved):
                    self._check_cancel(task_id)
                    img = self._read_jpeg(os.path.join(frame_dir, name))
                    if img is None:
                        raise FrameExtractionError(
                            f'裁剪阶段读取图片失败: {name}')
                    best = best_of_class(detector.detect(img), crop_class)
                    if best is not None:
                        x1, y1, x2, y2 = expand_box(
                            best.box, img.shape, s.crop_margin)
                    if best is None or x2 - x1 < s.crop_min_side \
                            or y2 - y1 < s.crop_min_side:
                        crop_misses.append(source_frames[i])
                        continue
                    crop = img[y1:y2, x1:x2]
                    if not self._write_jpeg(os.path.join(crop_dir, name),
                                            crop, s.frame_quality):
                        raise FrameExtractionError(f'裁剪图写入失败: {name}')
                    crop_files.append(name)
                    tm.update_progress(
                        task_id, 80 + 10 * (i + 1) / len(saved),
                        f'识别并裁剪 {i + 1}/{len(saved)}...')
                if crop_misses:
                    warnings.append(
                        f'{len(crop_misses)} 张图片未检出{crop_display}区域，'
                        '已保留原图（crops/ 中不含这些图片）')
                crop_meta = {
                    'enabled': True,
                    'class': crop_class,
                    'margin': s.crop_margin,
                    'model': 'cuvette.onnx (YOLOv8n)',
                    'crop_files': crop_files,
                    'missed_source_frames': crop_misses,
                }
                crop_result = {
                    'count': len(crop_files),
                    'files': crop_files,
                    'directory': f'{task_id}/crops',
                    'class': crop_class,
                }

            # ---- Thumbnail from the first saved frame
            thumb = self._read_jpeg(os.path.join(frame_dir, saved[0]))
            if thumb is None:
                raise FrameExtractionError('缩略图读取失败')
            scale = s.thumbnail_width / thumb.shape[1]
            thumb = cv2.resize(
                thumb, (s.thumbnail_width, int(thumb.shape[0] * scale)))
            thumb_path = os.path.join(frame_dir, 'thumb.jpg')
            if not self._write_jpeg(thumb_path, thumb, 80):
                raise FrameExtractionError('缩略图生成失败')

            # ---- Atomic ZIP package
            tm.update_progress(task_id, 93, '打包压缩文件...',
                               TaskStatus.PACKAGING, force=True)
            archive_name = f'frames_{task_id[:8]}.zip'
            tmp_archive = os.path.join(s.archive_folder, archive_name + '.tmp')
            tx.add_temp_file(tmp_archive)
            metadata = {
                'task_id': task_id,
                'source_video': self.task_manager.get_task(task_id)['video_filename'],
                'video_duration_seconds': round(duration, 2),
                'video_resolution': f'{width}x{height}',
                'fps': round(fps, 3),
                'total_video_frames': total,
                'frames_requested': target_count,
                'frames_extracted': len(saved),
                'extraction_time': datetime.now().isoformat(),
                'smart_selection_enabled': smart,
                'selection_mode': selection.mode,
                'warnings': warnings,
                'frame_timestamps': timestamps,
                'frame_files': saved,
                'frame_source_frames': source_frames,
                'filename_pattern': '<video-stem>_<S>s<F>f_<NNN>.jpg (ASCII-only)',
            }
            if crop_meta is not None:
                metadata['crop'] = crop_meta
            with zipfile.ZipFile(tmp_archive, 'w', zipfile.ZIP_DEFLATED) as zf:
                for name in saved:
                    zf.write(os.path.join(frame_dir, name), name)
                for name in crop_files:
                    zf.write(os.path.join(frame_dir, 'crops', name),
                             f'crops/{name}')
                zf.writestr('metadata.json',
                            json.dumps(metadata, ensure_ascii=False, indent=2))
            final_archive = os.path.join(s.archive_folder, archive_name)
            os.replace(tmp_archive, final_archive)
            # Track the final name too: if complete_task fails afterwards the
            # rollback must not leave an orphan ZIP.
            tx.add_temp_file(final_archive)
            size = os.path.getsize(final_archive)

            result = {
                'video_info': {
                    'filename': stored_name,
                    'duration': round(duration, 2),
                    'resolution': f'{width}x{height}',
                    'fps': round(fps, 3),
                    'total_frames': total,
                },
                'frames': {
                    'count': len(saved),
                    'files': saved,
                    'timestamps': timestamps,
                    'source_frames': source_frames,
                    'directory': task_id,
                },
                'archive': {
                    'filename': archive_name,
                    'size_bytes': size,
                    'size_mb': round(size / (1024 * 1024), 2),
                },
                'thumbnail': 'thumb.jpg',
                'warnings': warnings,
                'selection_mode': selection.mode,
            }
            if crop_result is not None:
                result['crops'] = crop_result
            self.task_manager.complete_task(task_id, result)
            committed = True

        except KeyboardInterrupt:
            logger.info(f'Task {task_id} cancelled')
            self.task_manager.cancel_task(task_id)
        except Exception as exc:
            logger.error(f'Task {task_id} failed: {exc}', exc_info=True)
            self.task_manager.fail_task(task_id, str(exc))
        finally:
            if cap is not None:
                cap.release()
            try:
                self._semaphore.release()
            except ValueError:
                pass
            if committed:
                # Outputs stay; only the upload temp directory is removed now.
                shutil.rmtree(upload_dir, ignore_errors=True)
                tx.commit()
            tx.__exit__(None, None, None)
            if not acquired:
                # Cancelled while still in the queue: balance the counter.
                with self._lock:
                    self._waiting = max(0, self._waiting - 1)
            with self._lock:
                self._threads.pop(task_id, None)
                self._cancel_flags.pop(task_id, None)
