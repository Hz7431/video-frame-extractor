"""
Smart frame selection with self-calibration
Uses image quality metrics and content analysis to select the best frames
specifically for colorimetric dish/culture plate scenarios
"""
import cv2
import numpy as np
from typing import List, Tuple, Optional
from skimage.metrics import structural_similarity as ssim
import logging

logger = logging.getLogger(__name__)


class FrameQuality:
    """Container for frame quality metrics"""
    __slots__ = ['frame_idx', 'frame', 'blur_score', 'brightness',
                 'contrast', 'stable_score', 'timestamp', 'total_score']

    def __init__(self, frame_idx: int, frame: np.ndarray, timestamp: float):
        self.frame_idx = frame_idx
        self.frame = frame
        self.timestamp = timestamp
        self.blur_score = 0.0
        self.brightness = 0.0
        self.contrast = 0.0
        self.stable_score = 0.0
        self.total_score = 0.0


class SmartFrameSelector:
    """
    Intelligently select high-quality, consistent frames from video.
    Designed for laboratory scenarios (cuvettes, petri dishes, colorimetry):
    - Rejects blurry frames (camera shake, motion)
    - Filters out transitional frames (moving camera, hand obstruction)
    - Ensures selected frames have similar content (same subject)
    - Prioritizes well-lit, clear frames
    """

    def __init__(self, blur_threshold: float = 100.0,
                 similarity_threshold: float = 0.85,
                 stable_window: int = 5):
        self.blur_threshold = blur_threshold
        self.similarity_threshold = similarity_threshold
        self.stable_window = stable_window

    @staticmethod
    def calculate_blur_score(gray_frame: np.ndarray) -> float:
        """
        Calculate sharpness using Laplacian variance.
        Higher value = sharper image. Blurry images have low variance.
        """
        return cv2.Laplacian(gray_frame, cv2.CV_64F).var()

    @staticmethod
    def calculate_brightness(gray_frame: np.ndarray) -> float:
        """Calculate average brightness (0-255)"""
        return np.mean(gray_frame)

    @staticmethod
    def calculate_contrast(gray_frame: np.ndarray) -> float:
        """Calculate RMS contrast"""
        return np.std(gray_frame.astype(float))

    @staticmethod
    def calculate_color_distribution(frame: np.ndarray) -> Tuple[float, float, float]:
        """Analyze color distribution for detecting stable scenes"""
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        h, s, v = cv2.split(hsv)
        return np.mean(h), np.mean(s), np.mean(v)

    @staticmethod
    def frames_similarity(frame1_gray: np.ndarray, frame2_gray: np.ndarray) -> float:
        """
        Calculate SSIM between two frames.
        Returns 0-1, higher = more similar.
        """
        # Resize for faster comparison
        h, w = frame1_gray.shape
        scale = min(1.0, 320 / max(h, w))
        if scale < 1.0:
            small1 = cv2.resize(frame1_gray, None, fx=scale, fy=scale)
            small2 = cv2.resize(frame2_gray, None, fx=scale, fy=scale)
        else:
            small1, small2 = frame1_gray, frame2_gray

        try:
            score, _ = ssim(small1, small2, full=True)
            return max(0, score)
        except Exception:
            # Fallback: use histogram comparison
            hist1 = cv2.calcHist([small1], [0], None, [64], [0, 256])
            hist2 = cv2.calcHist([small2], [0], None, [64], [0, 256])
            cv2.normalize(hist1, hist1)
            cv2.normalize(hist2, hist2)
            return cv2.compareHist(hist1, hist2, cv2.HISTCMP_CORREL)

    def analyze_frame(self, frame: np.ndarray, frame_idx: int, timestamp: float) -> FrameQuality:
        """Analyze a single frame's quality metrics"""
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        fq = FrameQuality(frame_idx, frame, timestamp)
        fq.blur_score = self.calculate_blur_score(gray)
        fq.brightness = self.calculate_brightness(gray)
        fq.contrast = self.calculate_contrast(gray)
        return fq

    def _score_frames(self, frame_metrics: List[FrameQuality]) -> List[FrameQuality]:
        """Calculate composite quality scores and filter poor frames"""
        if not frame_metrics:
            return []

        # Collect metric ranges for normalization
        blur_scores = [f.blur_score for f in frame_metrics]
        brightness_scores = [f.brightness for f in frame_metrics]
        contrast_scores = [f.contrast for f in frame_metrics]

        blur_min, blur_max = min(blur_scores), max(blur_scores)
        bright_min, bright_max = min(brightness_scores), max(brightness_scores)
        contrast_min, contrast_max = min(contrast_scores), max(contrast_scores)

        # Ideal brightness range (not too dark, not overexposed)
        ideal_brightness = 128

        scored = []
        for f in frame_metrics:
            # Skip extremely blurry frames
            if f.blur_score < self.blur_threshold * 0.3:
                continue

            # Normalize scores 0-1
            norm_blur = (f.blur_score - blur_min) / (blur_max - blur_min + 1e-6)
            norm_contrast = (f.contrast - contrast_min) / (contrast_max - contrast_min + 1e-6)
            norm_brightness = 1.0 - abs(f.brightness - ideal_brightness) / 255

            # Weighted score: prioritize sharpness most, then contrast, then brightness
            f.total_score = (norm_blur * 0.5 + norm_contrast * 0.3 + norm_brightness * 0.2)
            scored.append(f)

        return scored

    def _find_stable_segments(self, frame_metrics: List[FrameQuality]) -> List[List[FrameQuality]]:
        """
        Find segments where the camera is stable (content similar between consecutive frames).
        Moving/transition frames are excluded.
        """
        if len(frame_metrics) < self.stable_window:
            return [frame_metrics] if frame_metrics else []

        stable_segments = []
        current_segment = [frame_metrics[0]]
        prev_gray = cv2.cvtColor(frame_metrics[0].frame, cv2.COLOR_BGR2GRAY)

        for i in range(1, len(frame_metrics)):
            curr_gray = cv2.cvtColor(frame_metrics[i].frame, cv2.COLOR_BGR2GRAY)
            similarity = self.frames_similarity(prev_gray, curr_gray)

            if similarity >= self.similarity_threshold:
                current_segment.append(frame_metrics[i])
            else:
                if len(current_segment) >= self.stable_window:
                    stable_segments.append(current_segment)
                current_segment = [frame_metrics[i]]

            prev_gray = curr_gray

        # Don't forget the last segment
        if len(current_segment) >= self.stable_window:
            stable_segments.append(current_segment)

        # If no stable segments found, use all frames
        if not stable_segments:
            logger.info("No stable segments found, using uniform sampling")
            return [frame_metrics]

        logger.info(f"Found {len(stable_segments)} stable video segments")
        return stable_segments

    def select_frames(self, frame_metrics: List[FrameQuality], target_count: int) -> List[FrameQuality]:
        """
        Select the best frames using quality scoring and stable segment detection.
        Returns approximately target_count frames evenly distributed across stable segments.
        """
        if not frame_metrics:
            return []

        if len(frame_metrics) <= target_count:
            return frame_metrics

        # First, score all frames
        scored_frames = self._score_frames(frame_metrics)

        if not scored_frames:
            # Fallback to uniform sampling if all frames were filtered
            logger.warning("All frames failed quality filter, falling back to uniform sampling")
            indices = np.linspace(0, len(frame_metrics) - 1, target_count, dtype=int)
            return [frame_metrics[i] for i in indices]

        # Find stable segments
        stable_segments = self._find_stable_segments(scored_frames)

        # Allocate frames proportionally to segment duration
        total_stable_frames = sum(len(seg) for seg in stable_segments)

        if total_stable_frames == 0:
            indices = np.linspace(0, len(scored_frames) - 1, target_count, dtype=int)
            return [scored_frames[i] for i in indices]

        selected = []

        for segment in stable_segments:
            # Proportional allocation
            seg_alloc = max(1, int(round(len(segment) / total_stable_frames * target_count)))

            # Select top-scoring frames, evenly spaced
            segment.sort(key=lambda f: f.total_score, reverse=True)
            take = min(seg_alloc, len(segment))

            # Take top frames but ensure they're spread out in time
            segment.sort(key=lambda f: f.frame_idx)

            if take == 1:
                # Take the highest scoring frame in this segment
                best = max(segment, key=lambda f: f.total_score)
                selected.append(best)
            else:
                # Evenly space across the segment, but prefer high-scoring frames
                indices = np.linspace(0, len(segment) - 1, take, dtype=int)
                for idx in indices:
                    # Look at a small window around the target position
                    window_start = max(0, idx - self.stable_window)
                    window_end = min(len(segment), idx + self.stable_window + 1)
                    window = segment[window_start:window_end]
                    best_in_window = max(window, key=lambda f: f.total_score)
                    if best_in_window not in selected:
                        selected.append(best_in_window)

        # If we didn't get enough frames, fill with highest scoring remaining frames
        if len(selected) < target_count:
            remaining = [f for f in scored_frames if f not in selected]
            remaining.sort(key=lambda f: f.total_score, reverse=True)
            selected.extend(remaining[:target_count - len(selected)])

        # If we got too many, trim to target count with even temporal spacing
        if len(selected) > target_count:
            selected.sort(key=lambda f: f.frame_idx)
            indices = np.linspace(0, len(selected) - 1, target_count, dtype=int)
            selected = [selected[i] for i in indices]

        # Sort by frame index for output
        selected.sort(key=lambda f: f.frame_idx)

        logger.info(f"Selected {len(selected)} frames from {len(frame_metrics)} candidates")
        return selected
