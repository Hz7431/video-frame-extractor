"""
Core video processing service
Handles video reading, frame extraction, smart selection, and packaging
"""
import cv2
import os
import json
import zipfile
import shutil
import threading
import logging
import numpy as np
from datetime import datetime
from typing import List, Dict, Optional
from ..config import Config
from ..utils.exceptions import (
    VideoCorruptError, FrameExtractionError, InsufficientFramesError
)
from ..utils.transaction import FileTransaction
from .task_manager import TaskManager, TaskStatus
from .frame_selector import SmartFrameSelector, FrameQuality

logger = logging.getLogger(__name__)


class VideoProcessor:
    """
    Process video files to extract and select high-quality frames.
    All processing is done in background threads with progress tracking.
    """

    def __init__(self):
        self.task_manager = TaskManager()
        self.frame_selector = SmartFrameSelector(
            blur_threshold=Config.BLUR_THRESHOLD,
            similarity_threshold=Config.SIMILARITY_THRESHOLD,
            stable_window=Config.STABLE_WINDOW_SIZE
        )
        self._processing_threads: Dict[str, threading.Thread] = {}
        self._cancel_flags: Dict[str, bool] = {}

    def start_processing(self, task_id: str, video_path: str, frame_count: int,
                        smart_selection: bool = True) -> None:
        """Start video processing in a background thread"""
        if task_id in self._processing_threads:
            logger.warning(f"Task {task_id} already processing")
            return

        self._cancel_flags[task_id] = False
        thread = threading.Thread(
            target=self._process_video_worker,
            args=(task_id, video_path, frame_count, smart_selection),
            daemon=True
        )
        self._processing_threads[task_id] = thread
        thread.start()

    def cancel_processing(self, task_id: str) -> bool:
        """Cancel a running task"""
        if task_id in self._processing_threads:
            self._cancel_flags[task_id] = True
            return True
        return False

    def _is_cancelled(self, task_id: str) -> bool:
        return self._cancel_flags.get(task_id, False)

    def _process_video_worker(self, task_id: str, video_path: str,
                             target_frame_count: int, smart_selection: bool):
        """
        Main processing worker.
        Uses transaction pattern: if anything fails, all output is cleaned up.
        """
        tm = self.task_manager
        transaction = FileTransaction()
        should_commit = False

        try:
            transaction.__enter__()

            # Create output directories for this task
            task_frame_dir = os.path.join(Config.FRAME_FOLDER, task_id)
            task_video_dir = os.path.join(Config.VIDEO_FOLDER, task_id)
            os.makedirs(task_frame_dir, exist_ok=True)
            os.makedirs(task_video_dir, exist_ok=True)
            transaction.add_temp_dir(task_frame_dir)
            transaction.add_temp_dir(task_video_dir)

            # Also track the uploaded video temp file if it's in the upload folder
            if Config.UPLOAD_FOLDER in video_path:
                transaction.add_temp_file(video_path)

            # Move uploaded video to final location
            video_filename = os.path.basename(video_path)
            final_video_path = os.path.join(task_video_dir, video_filename)
            if video_path != final_video_path and os.path.exists(video_path):
                shutil.move(video_path, final_video_path)

            # === Phase 1: Open video ===
            tm.update_progress(task_id, 5, "Opening video file...", TaskStatus.PROCESSING)
            cap = cv2.VideoCapture(final_video_path)
            if not cap.isOpened():
                raise VideoCorruptError("Cannot open video file - format may be unsupported")

            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            fps = cap.get(cv2.CAP_PROP_FPS) or 30
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            duration = total_frames / fps if fps > 0 else 0

            if total_frames <= 0:
                cap.release()
                raise VideoCorruptError("Video contains no frames")

            logger.info(f"Video opened: {total_frames} frames, {fps} FPS, {width}x{height}")

            if self._is_cancelled(task_id):
                cap.release()
                return

            # === Phase 2: Read and analyze candidate frames ===
            tm.update_progress(
                task_id, 10, "Analyzing video frames...",
                TaskStatus.ANALYZING,
                total_frames_in_video=total_frames
            )

            frame_metrics: List[FrameQuality] = []
            frames_read = 0
            frame_idx = 0

            # Sampling strategy for efficiency
            sample_interval = max(1, total_frames // (min(total_frames, max(target_frame_count * 10, 100))))

            while True:
                if self._is_cancelled(task_id):
                    cap.release()
                    return

                ret, frame = cap.read()
                if not ret:
                    break

                if frame_idx % sample_interval == 0:
                    timestamp = frame_idx / fps
                    fq = self.frame_selector.analyze_frame(frame, frame_idx, timestamp)
                    frame_metrics.append(fq)
                    frames_read += 1

                    progress = 10 + int(50 * frames_read * sample_interval / total_frames)
                    tm.update_progress(task_id, progress,
                                     f"Analyzing frame {frames_read}...",
                                     frames_extracted=0)

                frame_idx += 1

            cap.release()

            if frames_read == 0:
                raise InsufficientFramesError("No valid frames could be read from the video")

            logger.info(f"Read {frames_read} candidate frames")

            if self._is_cancelled(task_id):
                return

            # === Phase 3: Select best frames ===
            tm.update_progress(task_id, 65, "Selecting best quality frames...")

            if smart_selection and Config.ENABLE_SMART_SELECTION:
                selected_frames = self.frame_selector.select_frames(frame_metrics, target_frame_count)
            else:
                if len(frame_metrics) <= target_frame_count:
                    selected_frames = frame_metrics
                else:
                    indices = np.linspace(0, len(frame_metrics) - 1, target_frame_count, dtype=int)
                    selected_frames = [frame_metrics[i] for i in indices]

            if len(selected_frames) < min(target_frame_count, 3):
                raise InsufficientFramesError(
                    f"Only found {len(selected_frames)} usable frames. "
                    "Try recording with less camera movement or better lighting."
                )

            if self._is_cancelled(task_id):
                return

            # === Phase 4: Extract and save selected frames ===
            tm.update_progress(task_id, 70, "Extracting selected frames...", TaskStatus.EXTRACTING)

            saved_paths = []
            saved_timestamps = []

            cap = cv2.VideoCapture(final_video_path)
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)

            current_frame_idx = 0
            selected_indices = set(f.frame_idx for f in selected_frames)
            saved_count = 0

            while True:
                if self._is_cancelled(task_id):
                    cap.release()
                    return

                ret, frame = cap.read()
                if not ret:
                    break

                if current_frame_idx in selected_indices:
                    fq = next(f for f in selected_frames if f.frame_idx == current_frame_idx)
                    frame_num = saved_count + 1
                    filename = f"frame_{frame_num:04d}.jpg"
                    filepath = os.path.join(task_frame_dir, filename)

                    cv2.imwrite(filepath, frame, [cv2.IMWRITE_JPEG_QUALITY, Config.FRAME_QUALITY])
                    saved_paths.append(filename)
                    saved_timestamps.append(round(fq.timestamp, 3))
                    saved_count += 1

                    progress = 70 + int(20 * saved_count / len(selected_frames))
                    tm.update_progress(
                        task_id, progress,
                        f"Saving frame {saved_count}/{len(selected_frames)}...",
                        frames_extracted=saved_count
                    )

                current_frame_idx += 1

            cap.release()

            if saved_count == 0:
                raise FrameExtractionError("Failed to save any frames")

            logger.info(f"Saved {saved_count} frames")

            if self._is_cancelled(task_id):
                return

            # === Phase 5: Create ZIP archive ===
            tm.update_progress(task_id, 92, "Creating ZIP archive...", TaskStatus.PACKAGING)

            archive_name = f"frames_{task_id[:8]}.zip"
            archive_path = os.path.join(Config.ARCHIVE_FOLDER, archive_name)
            transaction.add_temp_file(archive_path)

            with zipfile.ZipFile(archive_path, 'w', zipfile.ZIP_DEFLATED) as zf:
                for filename in saved_paths:
                    frame_path = os.path.join(task_frame_dir, filename)
                    zf.write(frame_path, filename)

                metadata = {
                    'task_id': task_id,
                    'source_video': video_filename,
                    'video_duration_seconds': round(duration, 2),
                    'video_resolution': f'{width}x{height}',
                    'fps': fps,
                    'total_video_frames': total_frames,
                    'frames_extracted': saved_count,
                    'extraction_time': datetime.now().isoformat(),
                    'smart_selection_enabled': smart_selection,
                    'frame_timestamps': saved_timestamps
                }
                metadata_bytes = json.dumps(metadata, indent=2).encode('utf-8')
                zf.writestr('metadata.json', metadata_bytes)

            archive_size = os.path.getsize(archive_path)

            # Prepare thumbnail
            thumbnail_filename = 'thumb.jpg'
            thumb = selected_frames[0].frame
            thumb = cv2.resize(thumb, (320, int(320 * height / width)))
            thumb_path = os.path.join(task_frame_dir, thumbnail_filename)
            cv2.imwrite(thumb_path, thumb, [cv2.IMWRITE_JPEG_QUALITY, 80])

            # Mark for commit (don't clean up)
            should_commit = True

            result = {
                'task_id': task_id,
                'video_info': {
                    'filename': video_filename,
                    'duration': round(duration, 2),
                    'resolution': f'{width}x{height}',
                    'fps': fps,
                    'total_frames': total_frames
                },
                'frames': {
                    'count': saved_count,
                    'files': saved_paths,
                    'timestamps': saved_timestamps,
                    'directory': task_id
                },
                'archive': {
                    'filename': archive_name,
                    'size_bytes': archive_size,
                    'size_mb': round(archive_size / (1024 * 1024), 2)
                },
                'thumbnail': thumbnail_filename
            }

            tm.complete_task(task_id, result)
            logger.info(f"Task {task_id} completed successfully")

        except Exception as e:
            if self._is_cancelled(task_id):
                logger.info(f"Task {task_id} was cancelled by user")
                tm.cancel_task(task_id)
            else:
                logger.error(f"Task {task_id} failed: {e}", exc_info=True)
                tm.fail_task(task_id, str(e))

        finally:
            # Commit or rollback transaction
            if should_commit:
                transaction.commit()
            transaction.__exit__(None, None, None)

            # Clean up thread tracking
            self._processing_threads.pop(task_id, None)
            self._cancel_flags.pop(task_id, None)

    @staticmethod
    def get_file_size_formatted(size_bytes: int) -> str:
        """Format bytes to human-readable size"""
        if size_bytes < 1024:
            return f"{size_bytes} B"
        elif size_bytes < 1024 * 1024:
            return f"{size_bytes / 1024:.1f} KB"
        else:
            return f"{size_bytes / (1024 * 1024):.1f} MB"
