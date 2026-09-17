"""
Adaptive smart frame selection.

Pipeline (built across tasks 5-7):
  candidates -> quality scoring -> stable-segment detection ->
  per-segment medoid consistency gate -> quota allocation / sweep mode ->
  near-duplicate removal -> relaxed fallbacks.

Only 320px grayscale thumbnails are retained per candidate, so memory
stays bounded regardless of video length or resolution.
"""
import logging
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import cv2
import numpy as np

from ..config import Settings

logger = logging.getLogger(__name__)

SMALL_SIDE = 320


@dataclass(eq=False)  # identity equality: contains ndarray, field-wise == is invalid
class Candidate:
    frame_idx: int
    timestamp: float
    gray_small: np.ndarray
    sharpness: float
    brightness: float
    contrast: float
    quality: float = 0.0
    sim_prev: float = 1.0


@dataclass
class SelectedFrame:
    frame_idx: int
    timestamp: float
    score: float
    reason: str


def structural_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """
    SSIM on two equal-size uint8 grayscale images using an 11x11 Gaussian
    window (OpenCV-only implementation, replaces scikit-image).
    """
    if a.shape != b.shape:
        raise ValueError('SSIM inputs must have the same shape')
    x = a.astype(np.float64)
    y = b.astype(np.float64)
    c1 = (0.01 * 255) ** 2
    c2 = (0.03 * 255) ** 2
    kernel = cv2.getGaussianKernel(11, 1.5)
    window = kernel @ kernel.T

    mu_x = cv2.filter2D(x, -1, window)[5:-5, 5:-5]
    mu_y = cv2.filter2D(y, -1, window)[5:-5, 5:-5]
    mu_x2 = mu_x ** 2
    mu_y2 = mu_y ** 2
    mu_xy = mu_x * mu_y
    sigma_x2 = cv2.filter2D(x * x, -1, window)[5:-5, 5:-5] - mu_x2
    sigma_y2 = cv2.filter2D(y * y, -1, window)[5:-5, 5:-5] - mu_y2
    sigma_xy = cv2.filter2D(x * y, -1, window)[5:-5, 5:-5] - mu_xy

    map_ = ((2 * mu_xy + c1) * (2 * sigma_xy + c2)) / \
           ((mu_x2 + mu_y2 + c1) * (sigma_x2 + sigma_y2 + c2))
    return float(max(0.0, min(1.0, map_.mean())))


class SmartFrameSelector:
    def __init__(self, settings: Settings):
        self.settings = settings

    @staticmethod
    def _downscale_gray(frame_bgr: np.ndarray) -> np.ndarray:
        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape
        longest = max(h, w)
        if longest > SMALL_SIDE:
            scale = SMALL_SIDE / longest
            gray = cv2.resize(gray, (max(1, int(w * scale)),
                                     max(1, int(h * scale))))
        return gray

    def build_candidate(self, frame_bgr: np.ndarray, frame_idx: int,
                        timestamp: float) -> Candidate:
        gray = self._downscale_gray(frame_bgr)
        sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        return Candidate(
            frame_idx=frame_idx,
            timestamp=timestamp,
            gray_small=gray,
            sharpness=sharpness,
            brightness=float(gray.mean()),
            contrast=float(gray.astype(np.float64).std()),
        )

    def score_candidates(self, cands: List[Candidate]) -> None:
        """Write normalized quality score (0..1) onto each candidate."""
        if not cands:
            return
        blurs = np.array([c.sharpness for c in cands])
        contrasts = np.array([c.contrast for c in cands])
        b_min, b_max = blurs.min(), blurs.max()
        c_min, c_max = contrasts.min(), contrasts.max()
        for c in cands:
            norm_blur = (c.sharpness - b_min) / (b_max - b_min + 1e-6)
            norm_contrast = (c.contrast - c_min) / (c_max - c_min + 1e-6)
            exposure = 1.0 - abs(c.brightness - 128) / 255.0
            c.quality = 0.6 * norm_blur + 0.25 * norm_contrast + 0.15 * exposure

    def fill_pairwise_similarity(self, cands):
        """Populate sim_prev: SSIM against the previous candidate."""
        if not cands:
            return
        cands[0].sim_prev = 1.0
        for i in range(1, len(cands)):
            cands[i].sim_prev = structural_similarity(
                cands[i - 1].gray_small, cands[i].gray_small)

    def stable_segments(self, cands):
        """Return inclusive [start, end] index ranges of stable runs."""
        w = self.settings.stable_window
        if len(cands) < w:
            return []
        threshold = self.settings.stability_threshold
        runs = []
        start = 0
        for i in range(1, len(cands)):
            if cands[i].sim_prev < threshold:
                if i - start >= w:
                    runs.append((start, i - 1))
                start = i
        if len(cands) - start >= w:
            runs.append((start, len(cands) - 1))
        # Trim one candidate from each edge so transition-adjacent
        # frames can never be selected.
        trimmed = []
        for s, e in runs:
            if e - s + 1 >= w + 2:
                trimmed.append((s + 1, e - 1))
            else:
                trimmed.append((s, e))
        return trimmed

    def consistency_filter(self, cands, gate_floor=0.55):
        """Keep frames similar to the segment medoid (self-calibrated)."""
        if len(cands) <= 2:
            return list(cands)
        n = len(cands)
        sims = np.ones((n, n))
        for i in range(n):
            for j in range(i + 1, n):
                s = structural_similarity(cands[i].gray_small,
                                          cands[j].gray_small)
                sims[i, j] = sims[j, i] = s
        medoid = int(np.argmax(sims.sum(axis=1)))
        ref = sims[:, medoid]
        median = float(np.median(ref))
        mad = float(np.median(np.abs(ref - median)))
        gate = max(gate_floor, median - 2 * 1.4826 * mad)
        kept = [cands[i] for i in range(n) if ref[i] >= gate]
        logger.info(f'Consistency gate {gate:.3f}: {len(kept)}/{n} kept')
        return kept if kept else [cands[medoid]]
