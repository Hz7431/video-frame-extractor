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
from typing import Dict, List, Optional, Set

import cv2
import numpy as np

from ..config import Settings
from ..utils.exceptions import (
    VideoCorruptError, FrameExtractionError, InsufficientFramesError,
)
from ..utils.files import dir_size
from ..utils.transaction import FileTransaction
from ..utils.validation import (
    build_frame_filename, number_width, safe_video_stem,
)
from .task_manager import TaskManager, TaskStatus
from .frame_selector import SmartFrameSelector
from .cuvette_detector import (
    ROTATIONS, dedupe_detections, expand_box,
)
from .crop_stats import summarize_crop_stats
from .model_registry import ModelRegistry, ModelRegistryError
from . import orientation as orient
from . import ffmpeg_sampler

logger = logging.getLogger(__name__)


class VideoProcessor:
    def __init__(self, settings: Settings, task_manager: TaskManager,
                 registry: Optional[ModelRegistry] = None):
        self.settings = settings
        self.task_manager = task_manager
        self.registry = registry
        self.selector = SmartFrameSelector(settings)
        self._semaphore = threading.BoundedSemaphore(settings.max_concurrent_tasks)
        self._waiting = 0
        self._cancel_flags = {}   # type: Dict[str, bool]
        self._threads = {}       # type: Dict[str, threading.Thread]
        self._lock = threading.Lock()
        self._detectors = {}      # (model_id, conf) -> CuvetteDetector
        self._detector_lock = threading.Lock()

    def _detector_for(self, model_id: Optional[str] = None):
        """Lazy YOLO detector for a model, cached per model id only.

        The network is expensive to load; the registry keeps one shared
        instance per model and confidence is supplied per ``detect()`` call,
        so choosing a different threshold never reloads the weights.
        """
        key = model_id or 'default'
        with self._detector_lock:
            det = self._detectors.get(key)
            if det is None:
                if self.registry is not None:
                    det = self.registry.detector(model_id)
                else:  # legacy path without a registry (tests / embedding)
                    from .cuvette_detector import CuvetteDetector
                    det = CuvetteDetector(
                        self.settings.cuvette_model_path,
                        conf_thres=self.settings.crop_conf_threshold,
                        iou_thres=self.settings.crop_iou_threshold)
                self._detectors[key] = det
            return det

    def _make_crop_stage(self, task_id, frame_dir, crop_options, total, tm, s):
        """Build a per-frame crop session (see :class:`_CropStage`)."""
        return _CropStage(self, task_id, frame_dir, crop_options, total, tm, s)

    # ----- public API --------------------------------------------------
    def start_processing(self, task_id, upload_path, frame_count, smart=True,
                         crop_options=None, source_is_stored=False):
        with self._lock:
            if task_id in self._threads:
                logger.warning(f'Task {task_id} already running')
                return
            self._cancel_flags[task_id] = False
            thread = threading.Thread(
                target=self._worker,
                args=(task_id, upload_path, frame_count, smart, crop_options,
                      source_is_stored),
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

    def _resolve_rotation(self, cap, video_path):
        """Manual rotation still required, avoiding double rotation when the
        decoder already applied the phone orientation tag (see orientation)."""
        try:
            return orient.probe_video_rotation(
                video_path, cap, ffprobe_bin=self.settings.ffprobe_bin)
        except Exception:  # noqa: BLE001 - fall back to meta property
            prop = getattr(cv2, 'CAP_PROP_ORIENTATION_META', None)
            if prop is None:
                return 0
            try:
                return int(cap.get(prop))
            except Exception:
                return 0

    @staticmethod
    def _apply_orientation(frame, rotation):
        return orient.apply_rotation(frame, rotation)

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

    def _reference_frame(self, video_path, index, rotation):
        """Decode one frame with OpenCV exactly as the pipeline would."""
        cap = cv2.VideoCapture(video_path)
        try:
            if index:
                cap.set(cv2.CAP_PROP_POS_FRAMES, index)
            if not cap.grab():
                return None
            ok, frame = cap.retrieve()
            if not ok or frame is None:
                return None
            return self._apply_orientation(frame, rotation)
        except Exception:  # noqa: BLE001 - probe only, never fatal
            return None
        finally:
            cap.release()

    @staticmethod
    def _frames_similar(a, b, tol=4.0):
        """True when two frames are the same picture (shape + content).

        Used to prove that ffmpeg's decoder produced the same orientation as
        OpenCV before the ffmpeg batch is trusted: a 90/270 mistake changes
        the shape (rejected outright) and a 180 / mirror mistake shows up as
        a large pixel difference.
        """
        if a is None or b is None or a.shape != b.shape:
            return False
        size = (160, 160)
        ga = cv2.resize(cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), size)
        gb = cv2.resize(cv2.cvtColor(b, cv2.COLOR_BGR2GRAY), size)
        return float(np.abs(ga.astype(np.float32) - gb.astype(np.float32))
                     .mean()) < tol

    def _sample_with_ffmpeg(self, task_id, video_path, total, fps, k,
                            orientation, cache_dir, started, frame_size=None):
        """Fast pass 1: one ffmpeg run writes every k-th candidate as JPEG.

        Returns ``(candidates, cached_paths)`` or ``None`` when the fast
        path is unavailable / untrustworthy, in which case the caller keeps
        the OpenCV implementation.  ``cached_paths`` maps a frame index to
        the JPEG already on disk, so pass 2 only renames it.

        When the frame is larger than the selector's working size the same
        ffmpeg run also writes 320px thumbnails; scoring then reads those
        instead of decoding every full-resolution candidate (measured ~2 s
        saved on a 206-candidate task).
        """
        s = self.settings
        if not getattr(s, 'ffmpeg_sampling', True) or total <= 1:
            return None
        if not ffmpeg_sampler.available(s.ffmpeg_bin):
            return None
        step = max(1, int(round(total / max(1, k))))
        expected = (total + step - 1) // step
        os.makedirs(cache_dir, exist_ok=True)
        small_dir = os.path.join(os.path.dirname(cache_dir), '_small')
        small_wh = None
        if frame_size:
            sw, sh = ffmpeg_sampler.small_size(frame_size[0], frame_size[1])
            if (sw, sh) != (int(frame_size[0]), int(frame_size[1])):
                small_wh = (sw, sh)
                os.makedirs(small_dir, exist_ok=True)
                ffmpeg_sampler._wipe(small_dir)

        def _progress(done, exp):
            tm = self.task_manager
            tm.update_progress(
                task_id, 10 + 45 * min(1.0, done / max(1, exp)),
                f'分析画面 {done}/{exp}...',
                eta_seconds=self._eta(done, exp, started))

        picked = ffmpeg_sampler.extract_candidates(
            video_path, cache_dir, step, quality=s.frame_quality,
            ffmpeg_bin=s.ffmpeg_bin,
            ffprobe_bin=getattr(s, 'ffprobe_bin', 'ffprobe'),
            use_hw=getattr(s, 'ffmpeg_hwaccel', True), expected=expected,
            on_progress=_progress, cancelled=lambda: self._cancelled(task_id),
            small_dir=small_dir if small_wh else None, small_wh=small_wh,
            total_frames=total,
            frame_pixels=(int(frame_size[0]) * int(frame_size[1])
                          if frame_size else 0))
        if not picked:
            shutil.rmtree(small_dir, ignore_errors=True)
            return None

        # Orientation guard: ffmpeg applies the container rotation tag on its
        # own, so the first frame must equal what OpenCV would have produced.
        first_idx, first_path = picked[0]
        ref = self._reference_frame(video_path, first_idx, orientation)
        got = self._read_jpeg(first_path)
        if not self._frames_similar(ref, got):
            logger.warning('ffmpeg 采样方向与 OpenCV 不一致，回退 OpenCV 路径')
            for name in os.listdir(cache_dir):
                if name.endswith('.jpg'):
                    try:
                        os.remove(os.path.join(cache_dir, name))
                    except OSError:
                        pass
            shutil.rmtree(small_dir, ignore_errors=True)
            return None

        candidates = []
        cached = {}      # type: Dict[int, str]
        use_thumbs = bool(small_wh) and os.path.isdir(small_dir)
        for idx, path in picked:
            if self._cancelled(task_id):
                return None
            src = os.path.join(small_dir, os.path.basename(path)) \
                if use_thumbs else path
            frame = self._read_jpeg(src)
            if frame is None:
                continue
            candidates.append(self.selector.build_candidate(frame, idx,
                                                            idx / fps))
            cached[idx] = path
        if not candidates:
            return None
        logger.info('ffmpeg 采样：%d 候选帧（步长 %d，缩略图 %s）',
                    len(candidates), step, 'yes' if use_thumbs else 'no')
        return candidates, cached

    def _worker(self, task_id, upload_path, target_count, smart,
                crop_options=None, source_is_stored=False):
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
            # Only the OUTPUT directory is rolled back on failure: the
            # source video must survive so an interrupted / failed task
            # can be re-run without uploading again.
            tx.add_temp_dir(frame_dir)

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
            if source_is_stored:
                # Retry of an already stored video: nothing to move.
                video_path = upload_path
                stored_name = os.path.basename(upload_path)
            else:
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
            orientation = self._resolve_rotation(cap, video_path)
            if total <= 0 or width <= 0 or height <= 0:
                raise VideoCorruptError('视频元数据异常（帧数或分辨率为 0）')

            # ---- Content-level orientation fallback.
            # Metadata wins when a rotation tag exists; when it does not, a
            # clip can still be filmed with the cuvette lying down.  One
            # frame is decoded (no seek) and inspected; the extra rotation is
            # applied when the outputs are written, never to the candidates
            # that scoring already consumed.
            content_rot, content_reason = 0, ''
            if orientation == 0 and getattr(s, 'content_orientation', True):
                probe = None
                if cap.grab():
                    ok_probe, probe = cap.retrieve()
                    if not ok_probe:
                        probe = None
                if probe is not None:
                    probe = self._apply_orientation(probe, orientation)
                    aspect = orient.bright_region_aspect(probe)
                    if aspect >= getattr(s, 'content_orientation_min_aspect', 1.3):
                        try:
                            detector = self._detector_for(
                                (crop_options or {}).get('model_id'))
                            content_rot, content_reason = orient.content_rotation(
                                probe, detector,
                                conf_thres=(crop_options or {}).get('conf')
                                or s.crop_conf_threshold)
                        except Exception as exc:  # noqa: BLE001 - never fatal
                            logger.info('内容方向判定失败：%s', exc)
                            content_rot, content_reason = 0, ''
                    if content_rot:
                        logger.info('Task %s: %s', task_id, content_reason)
            if content_rot:
                # The capture is about to be rewound for sampling.
                cap.release()
                cap = cv2.VideoCapture(video_path)
                if not cap.isOpened():
                    raise VideoCorruptError('无法重新打开视频文件')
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
            # Candidate density scales with the requested count, but never
            # below the requested count (bounded by total frames and the cap),
            # so a large request still has enough material to fill slots.
            k = int(min(total, max(target_count,
                                   target_count * s.candidate_multiplier,
                                   s.candidate_floor)))
            k = min(k, s.candidate_cap, total)
            k = max(1, k)
            wanted = {int(i) for i in np.linspace(0, total - 1, k)}
            cache_dir = os.path.join(frame_dir, '_cand')
            cached = {}             # type: Dict[int, str]
            candidates = []
            use_cache = False

            # ---- Fast pass 1: one ffmpeg run (hardware decode when the
            # codec allows) writes every candidate as JPEG.  Falls through
            # to the OpenCV walk below when it is unavailable or when the
            # orientation guard does not match.
            fast = self._sample_with_ffmpeg(task_id, video_path, total, fps,
                                            k, orientation, cache_dir,
                                            started, frame_size=(width, height))
            if fast:
                candidates, cached = fast
                use_cache = True
                cap.release()
                cap = None

            if not fast:
                # Decode-speed probe: a long video costs seconds to walk a
                # second time, so for those we keep every candidate frame as a
                # JPEG while pass 1 runs and never decode the video again.
                probe_n, probe_t = 0, time.perf_counter()
                while probe_n < 30 and cap.grab():
                    probe_n += 1
                grab_rate = ((time.perf_counter() - probe_t) / probe_n
                             if probe_n else 0.005)
                cap.release()
                cap = cv2.VideoCapture(video_path)
                if not cap.isOpened():
                    raise VideoCorruptError('无法重新打开视频文件')
                second_pass_cost = total * grab_rate + target_count * 0.04
                cache_cost = k * 0.008
                use_cache = second_pass_cost > cache_cost * 1.3
                if use_cache:
                    os.makedirs(cache_dir, exist_ok=True)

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
                            cand = self.selector.build_candidate(frame, idx,
                                                                idx / fps)
                            candidates.append(cand)
                            if use_cache:
                                cpath = os.path.join(cache_dir, f'{idx}.jpg')
                                if self._write_jpeg(cpath, frame,
                                                    s.frame_quality):
                                    cached[idx] = cpath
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
            # Scoring thumbnails are dead weight once the frames are chosen.
            shutil.rmtree(os.path.join(frame_dir, '_small'), ignore_errors=True)
            # Extract and number strictly in chronological order so that
            # 第N张 follows time order (time-series training friendly).
            chosen = sorted(selection.frames, key=lambda f: f.frame_idx)

            # ---- Pass 2: export the chosen frames
            self._check_cancel(task_id)
            tm.update_progress(task_id, 68, '导出图片...', TaskStatus.EXTRACTING,
                               force=True)
            wanted = {f.frame_idx for f in chosen}  # type: Set[int]
            last_target = max(wanted)
            by_idx = {f.frame_idx: f for f in chosen}
            saved = []  # type: List[str]
            timestamps = []
            source_frames = []
            first_frame = None  # kept in memory for the thumbnail
            crop_stage = self._make_crop_stage(
                task_id, frame_dir, crop_options, len(chosen), tm, s) \
                if crop_options else None

            if use_cache and wanted <= set(cached):
                # Fast path: every chosen frame is already encoded on disk.
                for f in chosen:
                    self._check_cancel(task_id)
                    name = build_frame_filename(
                        video_stem, len(saved) + 1,
                        f.timestamp, f.frame_idx,
                        seconds_width=sec_width, frame_width=frame_width)
                    path = os.path.join(frame_dir, name)
                    if content_rot:
                        # Extra rotation from the content check: the cached
                        # JPEG is in the as-shot orientation, so it has to be
                        # decoded / rotated / re-encoded once.
                        raw = self._read_jpeg(cached[f.frame_idx])
                        if raw is None:
                            raise FrameExtractionError(
                                f'图片读取失败: {os.path.basename(path)}')
                        frame = self._apply_orientation(raw, content_rot)
                        if not self._write_jpeg(path, frame, s.frame_quality):
                            raise FrameExtractionError(f'图片写入失败: {name}')
                        try:
                            os.remove(cached[f.frame_idx])
                        except OSError:
                            pass
                    else:
                        os.replace(cached[f.frame_idx], path)
                        frame = self._read_jpeg(path)
                        if frame is None:
                            raise FrameExtractionError(f'图片读取失败: {name}')
                    saved.append(name)
                    timestamps.append(round(f.timestamp, 3))
                    source_frames.append(f.frame_idx)
                    if first_frame is None:
                        first_frame = frame
                    if crop_stage is not None:
                        crop_stage.process_frame(frame, name, f.frame_idx)
                    else:
                        progress = 70 + 8 * len(saved) / len(chosen)
                        tm.update_progress(task_id, progress,
                                           f'导出图片 {len(saved)}/{len(chosen)}...',
                                           frames_extracted=len(saved))
                shutil.rmtree(cache_dir, ignore_errors=True)
            else:
                if use_cache:
                    shutil.rmtree(cache_dir, ignore_errors=True)
                cap = cv2.VideoCapture(video_path)
                idx = 0
                while idx <= last_target:
                    self._check_cancel(task_id)
                    if not cap.grab():
                        break
                    if idx in wanted:
                        ok, frame = cap.retrieve()
                        if not ok:
                            raise FrameExtractionError(f'第 {idx} 帧解码失败')
                        frame = self._apply_orientation(frame, orientation)
                        if content_rot:
                            frame = self._apply_orientation(frame, content_rot)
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
                        if first_frame is None:
                            first_frame = frame
                        if crop_stage is not None:
                            # Detect/crop on the frame while it is still in memory.
                            crop_stage.process_frame(frame, name, idx)
                        else:
                            progress = 70 + 8 * len(saved) / len(chosen)
                            tm.update_progress(task_id, progress,
                                               f'导出图片 {len(saved)}/{len(chosen)}...',
                                               frames_extracted=len(saved))
                    idx += 1
                cap.release()
                cap = None
            if not saved:
                raise FrameExtractionError('没有成功导出任何图片')

            # ---- Optional YOLO crop finalisation (detection ran inline above)
            crop_meta = None
            crop_result = None
            crop_files = []       # type: List[str]
            annotated_files = []  # type: List[str]
            warnings = list(selection.warnings)
            if content_rot:
                warnings.append(
                    f'视频没有旋转标签且画面中比色皿横置，已自动扶正 {content_rot}°'
                    '（可在配置中关闭 content_orientation）')
            if crop_stage is not None:
                crop_stage.flush()   # write the burn-in frames
                crop_meta, crop_result, crop_files, annotated_files = \
                    crop_stage.finish(task_id, warnings)

            # ---- Thumbnail from the first extracted frame (kept in memory)
            thumb = first_frame
            if thumb is None:
                raise FrameExtractionError('缩略图生成失败：缺少已导出帧')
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
                'rotation_applied': orientation,
                'content_rotation': content_rot,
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
            if annotated_files:
                metadata['annotated'] = {
                    'enabled': True,
                    'count': len(annotated_files),
                    'files': annotated_files,
                }
            # JPEGs are already compressed; storing them avoids a pointless
            # DEFLATE pass (measured ~17x slower with negligible size gain),
            # only the JSON metadata is deflated.
            with zipfile.ZipFile(tmp_archive, 'w', zipfile.ZIP_STORED) as zf:
                for name in saved:
                    zf.write(os.path.join(frame_dir, name), name)
                for arc in crop_files:
                    zf.write(os.path.join(frame_dir, 'crops', *arc.split('/')),
                             f'crops/{arc}')
                for name in annotated_files:
                    zf.write(os.path.join(frame_dir, 'annotated', name),
                             f'annotated/{name}')
                zf.writestr('metadata.json',
                            json.dumps(metadata, ensure_ascii=False, indent=2),
                            compress_type=zipfile.ZIP_DEFLATED)
            final_archive = os.path.join(s.archive_folder, archive_name)
            os.replace(tmp_archive, final_archive)
            # Track the final name too: if complete_task fails afterwards the
            # rollback must not leave an orphan ZIP.
            tx.add_temp_file(final_archive)
            size = os.path.getsize(final_archive)

            if not s.keep_source_video:
                # Only the extracted frames + ZIP are kept; the source is
                # often far larger than the outputs.
                try:
                    shutil.rmtree(video_dir)
                except OSError as exc:
                    logger.warning(
                        f'Task {task_id}: could not remove source video: {exc}')
            storage_bytes = dir_size(frame_dir) + size
            if os.path.isdir(video_dir):
                storage_bytes += dir_size(video_dir)

            result = {
                'video_info': {
                    'filename': stored_name,
                    'duration': round(duration, 2),
                    'resolution': f'{width}x{height}',
                    'rotation_applied': orientation,
                    'content_rotation': content_rot,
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
                'storage_bytes': storage_bytes,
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
                # Outputs stay; only the upload temp directory is removed now
                # (a retry runs straight from the stored video, so there is
                # no upload directory to clean in that case).
                if not source_is_stored:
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


def _box_iou(a, b) -> float:
    """IoU of two ``(x1, y1, x2, y2)`` boxes."""
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    ua = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    ub = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    return inter / max(1e-6, ua + ub - inter)


def _rotate_crop(bgr, rotate: str):
    """Rotate a crop before saving; delegates to
    :func:`orientation.rotate_crop`.

    ``auto`` uprights a landscape crop, choosing CW/CCW from where the
    bright solution sits (solution ends up at the bottom); portrait
    crops are left untouched. Explicit 90/180/270 apply that angle;
    ``none``/``0`` keep the crop exactly as boxed.
    """
    out, _ = orient.rotate_crop(bgr, str(rotate or 'auto'))
    return out



class _CropStage:
    """Detect/crop/annotate each chosen frame while it is still in memory.

    Running this inline during extraction (instead of re-reading every saved
    JPEG from disk) removes one full JPEG decode per frame.  Output layout is
    unchanged: flat filenames for the legacy single-class / single-box mode,
    otherwise ``<Class>/<file>`` (with ``_tK`` suffixes when several objects
    of one class share a frame).

    By default only the identity view (rotation 0, scale 1.0) is evaluated --
    one forward pass per frame.  ``enhance=True`` switches to the full
    multi-rotation / multi-scale test-time augmentation for sideways or
    distant cuvettes at the cost of more passes.
    """

    def __init__(self, processor, task_id, frame_dir, crop_options, total,
                 tm, s):
        self.p = processor
        self.task_id = task_id
        self.tm = tm
        self.s = s
        self.total = max(1, int(total))

        classes = [str(c) for c in (crop_options.get('classes') or [])]
        if not classes:
            classes = [crop_options.get('class_name') or 'item']
        self.classes = classes
        self.mode = str(crop_options.get('mode') or 'single')
        m = crop_options.get('margin')
        self.margin = float(m) if m is not None else s.crop_margin
        self.conf = crop_options.get('conf')
        self.annotate = bool(crop_options.get('annotate'))
        self.model_id = crop_options.get('model_id')
        self.enhanced = bool(crop_options.get('enhance'))
        self.rotate = str(crop_options.get('rotate') or 'auto')
        self.detector = processor._detector_for(self.model_id)

        self.model_name = 'cuvette.onnx (YOLOv8n)'
        if processor.registry is not None:
            try:
                rec = processor.registry.get(self.model_id) \
                    if self.model_id else processor.registry.get_default()
                self.model_name = rec.get('name') or self.model_name
            except ModelRegistryError:
                pass

        self.crop_dir = os.path.join(frame_dir, 'crops')
        os.makedirs(self.crop_dir, exist_ok=True)
        self.legacy_flat = self.mode == 'single' and len(classes) == 1
        if not self.legacy_flat:
            for cls in classes:
                os.makedirs(os.path.join(self.crop_dir, cls), exist_ok=True)
        self.ann_dir = os.path.join(frame_dir, 'annotated')
        if self.annotate:
            os.makedirs(self.ann_dir, exist_ok=True)

        self.crop_files = []        # ZIP arc names (flat or <Class>/<file>)
        self.annotated_files = []   # flat annotated filenames
        self.by_class = {c: [] for c in classes}
        self.missed = []            # source frame indices with no target
        self.n_detected_frames = 0
        self.confs, self.area_ratios, self.widths, self.heights = [], [], [], []
        self.class_counts = {c: 0 for c in classes}
        self.class_frames = {c: 0 for c in classes}
        self.cls_order = {c: i for i, c in enumerate(classes)}
        # Consensus box per class: one stable geometry for the whole task.
        self.consensus = {}          # class -> (x1, y1, x2, y2)
        self.consensus_used = {c: 0 for c in classes}
        # Two thresholds, two jobs: a strict one decides which boxes are
        # allowed to *define* the consensus, a permissive one decides which
        # frames *adopt* it.  A frame that only boxes the liquid overlaps the
        # full cuvette by ~0.25 IoU -- too little to shape the consensus, but
        # plenty to prove it is the same object and should be cropped alike.
        self.consensus_iou = float(getattr(s, 'crop_consensus_iou', 0.35))
        self.snap_iou = float(getattr(s, 'crop_consensus_snap_iou', 0.15))
        # The first few frames are detected but not written yet: their boxes
        # decide the consensus geometry, so every crop (including theirs) is
        # written with the same box.  No extra inference is needed because
        # these detections are the ones the frames would have used anyway.
        self._burn_in = max(3, int(getattr(s, 'crop_consensus_samples', 5)))
        self._pending = [] if getattr(s, 'crop_consensus', True) else None
        self._consensus_ready = False
        self._done = 0

    def _resolve_consensus(self, det_lists):
        """Turn the burn-in detections into one box per class.

        Measured on real cuvette footage the detector keeps the width but its
        top edge wanders by 100-400 px on a static sample: some frames box the
        whole cuvette, others only the liquid, so crops of one object came out
        with 20 different geometries in 20 frames.  The union of the boxes
        that agree with the median box is stable (802-840 px tall across five
        different tasks) and always contains the full cuvette.
        """
        per_class = {c: [] for c in self.classes}
        for dets in det_lists:
            for cls in self.classes:
                cdets = [d for d in dets if d.class_name == cls]
                if cdets:
                    per_class[cls].append(max(cdets, key=lambda d: d.conf).box)
        for cls, boxes in per_class.items():
            if len(boxes) < 3:
                continue
            arr = np.array(boxes, dtype=np.float32)
            median = np.median(arr, axis=0)
            agree = [b for b in boxes if _box_iou(b, median) >= self.consensus_iou]
            if len(agree) < 3:
                continue
            a = np.array(agree, dtype=np.float32)
            self.consensus[cls] = (float(a[:, 0].min()), float(a[:, 1].min()),
                                   float(a[:, 2].max()), float(a[:, 3].max()))
            logger.info('共识框 %s: %s（%d/%d 帧一致）',
                        cls, [int(v) for v in self.consensus[cls]],
                        len(agree), len(boxes))

    def flush(self):
        """Write the buffered burn-in frames once the consensus is known."""
        if not self._pending:
            return
        if not self._consensus_ready:
            self._resolve_consensus([dets for _, _, _, dets in self._pending])
            self._consensus_ready = True
        pending, self._pending = self._pending, None
        for img, name, source_frame, dets in pending:
            self._write(img, name, source_frame, dets)

    def process_frame(self, img, name, source_frame):
        """Detect on one extracted BGR frame and write its crops/annotation."""
        dets = self._detect(img)
        if self._pending is not None and not self._consensus_ready:
            self._pending.append((img, name, source_frame, dets))
            if len(self._pending) >= self._burn_in:
                self.flush()
            return
        self._write(img, name, source_frame, dets)

    def _detect(self, img):
        s = self.s
        if self.enhanced:
            dets = self.detector.detect(
                img, rotations=None, scales=None,
                conf_thres=self.conf)
        else:
            dets = self.detector.detect(
                img, rotations=(0,), scales=(1.0,),
                conf_thres=self.conf)
            if not dets and s.auto_tta_on_miss:
                rescue = self.detector.detect(
                    img, rotations=tuple(ROTATIONS),
                    scales=tuple(s.tta_fallback_scales),
                    conf_thres=self.conf)
                dets = dedupe_detections(
                    dets + rescue, s.crop_iou_threshold)
        return dets

    def _write(self, img, name, source_frame, dets):
        s = self.s
        picked = []  # (class_name, Detection)
        for cls in self.classes:
            cdets = [d for d in dets if d.class_name == cls]
            if not cdets:
                continue
            self.class_frames[cls] += 1
            if self.mode == 'multi':
                picked.extend((cls, d) for d in cdets)
            else:
                picked.append((cls, max(cdets, key=lambda d: d.conf)))
        if picked:
            self.n_detected_frames += 1
        else:
            self.missed.append(source_frame)
        picked.sort(key=lambda t: (self.cls_order[t[0]], -t[1].conf))

        per_frame_seen = {}  # class -> count written so far this frame
        for cls, det in picked:
            box = det.box
            cons = self.consensus.get(cls)
            if cons is not None and _box_iou(box, cons) >= self.snap_iou:
                # Same object, same place: use the task-wide geometry so all
                # crops of this cuvette line up.
                box = cons
                self.consensus_used[cls] += 1
            x1, y1, x2, y2 = expand_box(box, img.shape, self.margin)
            if x2 - x1 < s.crop_min_side or y2 - y1 < s.crop_min_side:
                continue
            crop = img[y1:y2, x1:x2]
            # Cuvette orientation: landscape crops are turned
            # counter-clockwise by default so the cuvette stands upright
            # with the solution at the bottom (same rule as online YOLO).
            crop = _rotate_crop(crop, self.rotate)
            base = os.path.splitext(name)[0]
            k = per_frame_seen.get(cls, 0)
            per_frame_seen[cls] = k + 1
            if self.legacy_flat or k == 0:
                fname = name
            else:
                fname = f'{base}_t{k + 1}.jpg'
            arc = fname if self.legacy_flat else f'{cls}/{fname}'
            out_path = os.path.join(self.crop_dir, *arc.split('/'))
            if not self.p._write_jpeg(out_path, crop, s.frame_quality):
                raise FrameExtractionError(f'裁剪图写入失败: {arc}')
            self.crop_files.append(arc)
            self.by_class[cls].append(arc)
            self.class_counts[cls] += 1
            self.confs.append(float(det.conf))
            fw, fh = x2 - x1, y2 - y1
            self.widths.append(fw)
            self.heights.append(fh)
            self.area_ratios.append(fw * fh / float(img.shape[1] * img.shape[0]))

        if self.annotate and dets:
            from .annotate import draw_detections
            if self.p._write_jpeg(os.path.join(self.ann_dir, name),
                                 draw_detections(img, dets, self.classes),
                                 s.frame_quality):
                self.annotated_files.append(name)

        self._done += 1
        self.tm.update_progress(
            self.task_id, 80 + 10 * self._done / self.total,
            f'识别并裁剪 {self._done}/{self.total}...',
            frames_extracted=self._done)

    def finish(self, task_id, warnings):
        """Build the metadata / result dicts once every frame is processed."""
        stats = summarize_crop_stats(
            n_frames=self._done,
            n_detected_frames=self.n_detected_frames,
            n_crops=len(self.crop_files),
            class_counts=self.class_counts,
            class_frames=self.class_frames,
            confs=self.confs,
            area_ratios=self.area_ratios,
            widths=self.widths,
            heights=self.heights,
            mode=self.mode,
            model_name=self.model_name,
            classes=self.classes,
        )
        if self.missed:
            warnings.append(
                f'{len(self.missed)} 张图片未检出目标区域（{"、".join(self.classes)}），'
                '已保留原图（crops/ 中不含这些图片）')
        crop_meta = {
            'enabled': True,
            'class': self.classes[0],
            'classes': self.classes,
            'mode': self.mode,
            'margin': self.margin,
            'conf_threshold': self.conf if self.conf is not None
            else self.s.crop_conf_threshold,
            'enhanced': self.enhanced,
            'model': self.model_name,
            'model_id': self.model_id or 'default',
            'consensus': bool(self.consensus),
            'consensus_boxes': {c: [int(round(v)) for v in box]
                                for c, box in self.consensus.items()},
            'consensus_frames': sum(self.consensus_used.values()),
            'crop_files': self.crop_files,
            'by_class': self.by_class,
            'missed_source_frames': self.missed,
            'stats': stats,
        }
        crop_result = {
            'count': len(self.crop_files),
            'files': self.crop_files,
            'by_class': self.by_class,
            'directory': f'{task_id}/crops',
            'class': self.classes[0],
            'classes': self.classes,
            'mode': self.mode,
            'model': self.model_name,
            'stats': stats,
            'consensus': bool(self.consensus),
            'consensus_frames': sum(self.consensus_used.values()),
        }
        return crop_meta, crop_result, self.crop_files, self.annotated_files
