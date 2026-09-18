"""
Adaptive smart frame selection.

Pipeline (built across tasks 5-7):
  candidates -> quality scoring -> stable-segment detection ->
  per-segment medoid consistency gate -> quota allocation / sweep mode ->
  near-duplicate removal (no duplicate padding: a shortfall is reported).

Only 320px grayscale thumbnails are retained per candidate, so memory
stays bounded regardless of video length or resolution.
"""
import bisect
import logging
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import cv2
import numpy as np

from ..config import Settings
from ..utils.exceptions import InsufficientFramesError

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
    # Normalized 32-bin hue histogram over saturated pixels, or None when
    # the frame contains too little colored area (color check skipped).
    hue_hist: Optional[np.ndarray] = None


@dataclass
class SelectedFrame:
    frame_idx: int
    timestamp: float
    score: float
    reason: str


@dataclass
class SelectionResult:
    frames: List[SelectedFrame]
    mode: str
    warnings: List[str] = field(default_factory=list)


def structural_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """
    SSIM on two equal-size uint8 grayscale images using an 11x11 window
    (OpenCV-only implementation, replaces scikit-image).

    Uses separable box statistics (cv2.boxFilter) in float32: O(W*H) per
    pair instead of a naive correlation, so the O(n^2) per-segment gates
    stay fast even for ~600 candidates.  Values are within a few percent of
    the Gaussian-window SSIM and thresholds are calibrated against them.
    """
    if a.shape != b.shape:
        raise ValueError('SSIM inputs must have the same shape')
    x = a.astype(np.float32)
    y = b.astype(np.float32)
    c1 = (0.01 * 255) ** 2
    c2 = (0.03 * 255) ** 2
    win = (11, 11)
    mu_x = cv2.boxFilter(x, -1, win)[5:-5, 5:-5]
    mu_y = cv2.boxFilter(y, -1, win)[5:-5, 5:-5]
    mu_x2 = mu_x ** 2
    mu_y2 = mu_y ** 2
    mu_xy = mu_x * mu_y
    sigma_x2 = cv2.boxFilter(x * x, -1, win)[5:-5, 5:-5] - mu_x2
    sigma_y2 = cv2.boxFilter(y * y, -1, win)[5:-5, 5:-5] - mu_y2
    sigma_xy = cv2.boxFilter(x * y, -1, win)[5:-5, 5:-5] - mu_xy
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
            hue_hist=self._hue_histogram(frame_bgr),
        )

    @staticmethod
    def _hue_histogram(frame_bgr: np.ndarray):
        """32-bin hue histogram over saturated pixels, or None.

        Grayscale SSIM cannot tell two same-shape, different-color scenes
        apart (e.g. blue vs green cuvette solution), which matters for
        colorimetric footage. Only saturated pixels contribute, so a
        neutral background does not mask the sample color.
        """
        hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
        mask = ((hsv[:, :, 1] > 60) &
                (hsv[:, :, 2] > 40) & (hsv[:, :, 2] < 245)).astype(np.uint8)
        if int(mask.sum()) < 0.01 * mask.size:
            return None
        hist = cv2.calcHist([hsv], [0], mask, [32], [0, 180])
        cv2.normalize(hist, hist)
        return hist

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

    # ----- selection ---------------------------------------------------
    def _uniform(self, cands, n, reason='uniform'):
        if not cands:
            return []
        idx = np.linspace(0, len(cands) - 1, min(n, len(cands))).astype(int)
        return [SelectedFrame(cands[i].frame_idx, cands[i].timestamp,
                              cands[i].quality, reason) for i in sorted(set(idx))]

    @staticmethod
    def _allocate(lengths, total):
        """Largest-remainder apportionment across segments."""
        weighted = sum(lengths) or 1
        quotas = [total * l / weighted for l in lengths]
        alloc = [int(q) for q in quotas]
        left = total - sum(alloc)
        order = sorted(range(len(lengths)),
                       key=lambda k: quotas[k] - alloc[k], reverse=True)
        for k in order[:left]:
            alloc[k] += 1
        return [max(0, a) for a in alloc]

    def _pick_in_segment(self, seg, take):
        """Evenly anchored picks, upgraded to best quality within +/-1."""
        anchors = np.linspace(0, len(seg) - 1, take).astype(int)
        picked = []
        for a in anchors:
            window = seg[max(0, a - 1):min(len(seg), a + 2)]
            best = max(window, key=lambda c: c.quality)
            if best not in picked:
                picked.append(best)
        return picked

    def _sweep(self, cands, n):
        """One best (quality - motion penalty) frame per temporal window."""
        if not cands:
            return []
        m = len(cands)

        def motion(i):
            prev = 1.0 - cands[i].sim_prev
            nxt = 1.0 - (cands[i + 1].sim_prev if i + 1 < m else cands[i].sim_prev)
            return 0.5 * (prev + nxt)

        bounds = np.linspace(0, m, n + 1).astype(int)
        out = []
        for k in range(n):
            lo, hi = int(bounds[k]), int(bounds[k + 1])
            if hi <= lo:
                continue
            best_i = lo + max(
                range(hi - lo),
                key=lambda j: cands[lo + j].quality
                - self.settings.motion_penalty * motion(lo + j))
            best = cands[best_i]
            out.append(SelectedFrame(best.frame_idx, best.timestamp,
                                     best.quality, 'sweep'))
        return out

    @staticmethod
    def _nearest_kept(cand, kept_sorted):
        """The already-kept candidate with the closest frame index.
        Near-duplicates are temporally local, so comparing against the
        nearest kept frame (one SSIM call) is enough and stays O(n log n).
        """
        ids = [c.frame_idx for c in kept_sorted]
        i = bisect.bisect_left(ids, cand.frame_idx)
        neighbours = []
        if i > 0:
            neighbours.append(kept_sorted[i - 1])
        if i < len(kept_sorted):
            neighbours.append(kept_sorted[i])
        return min(neighbours,
                   key=lambda c: abs(c.frame_idx - cand.frame_idx))

    @staticmethod
    def _insert_sorted(kept_sorted, cand):
        """Insert cand keeping the list sorted by frame_idx (Py3.9-safe)."""
        ids = [c.frame_idx for c in kept_sorted]
        kept_sorted.insert(bisect.bisect_left(ids, cand.frame_idx), cand)

    def _is_distinct(self, cand, kept_sorted):
        """True if cand is not a near-duplicate of any kept frame.

        Near-duplicates are temporally local, so first compare against the
        kept frames immediately before and after the candidate (one SSIM
        call each). A frame is a structural duplicate when grayscale SSIM
        exceeds dedup_threshold AND, when both frames carry color
        descriptors, their saturated-pixel hue correlation also matches
        (so a same-position solution color change stays distinct).

        When the adjacent scenes both differ, a revisited scene can still
        sit further away in time (e.g. blue sample, green sample, blue
        sample). Those twins are found cheaply by pre-filtering on hue
        correlation and paying an SSIM call only for same-color kept
        frames, keeping the work bounded.
        """
        if not kept_sorted:
            return True
        ids = [c.frame_idx for c in kept_sorted]
        i = bisect.bisect_left(ids, cand.frame_idx)
        neighbours = []
        if i > 0:
            neighbours.append(kept_sorted[i - 1])
        if i < len(kept_sorted):
            neighbours.append(kept_sorted[i])

        def is_duplicate(other):
            if structural_similarity(
                    other.gray_small, cand.gray_small) \
                    <= self.settings.dedup_threshold:
                return False
            if other.hue_hist is None or cand.hue_hist is None:
                return True
            return cv2.compareHist(other.hue_hist, cand.hue_hist,
                                   cv2.HISTCMP_CORREL) \
                >= self.settings.color_hist_threshold

        if any(is_duplicate(n) for n in neighbours):
            return False
        # Adjacent kept scenes differ structurally: only a same-color kept
        # frame can still be a structural twin seen earlier/later.
        if cand.hue_hist is not None:
            for other in kept_sorted:
                if other in neighbours or other.hue_hist is None:
                    continue
                corr = cv2.compareHist(other.hue_hist, cand.hue_hist,
                                       cv2.HISTCMP_CORREL)
                if corr >= self.settings.color_hist_threshold and \
                        is_duplicate(other):
                    return False
        return True

    def _dedupe(self, chosen_cands, pool):
        """Remove near-duplicates (vs nearest kept frame) and backfill.

        Backfill only accepts frames that are visually distinct from what
        is already kept: if the video does not contain enough distinct
        moments, the result stays short instead of padding with repeated
        frames (the caller reports the actual achievable count). The
        backfill scan is temporal (frame order), not quality order:
        near-duplicates are temporally local, so a quality-sorted scan
        would compare a frame against the wrong scene and could re-add a
        duplicate whose real twin sits further away in time.
        """
        chosen_cands = sorted(chosen_cands, key=lambda c: c.frame_idx)
        unique = []
        for c in chosen_cands:
            if not self._is_distinct(c, unique):
                near = self._nearest_kept(c, unique)
                if c.quality > near.quality:
                    # Replace the lower-quality duplicate in place.
                    unique[unique.index(near)] = c
            else:
                self._insert_sorted(unique, c)
        target_slots = len(chosen_cands)
        chosen_ids = {c.frame_idx for c in unique}
        for c in sorted(pool, key=lambda x: x.frame_idx):
            if len(unique) >= target_slots:
                break
            if c.frame_idx not in chosen_ids and self._is_distinct(c, unique):
                self._insert_sorted(unique, c)
                chosen_ids.add(c.frame_idx)
        return sorted(unique, key=lambda c: c.frame_idx)

    def global_weak_gate(self, cands):
        """
        Loose global filter for black/covered/foreign-scene frames.
        A frame is dropped only when BOTH its grayscale histogram
        correlation to the per-video median histogram is <= 0 AND its
        edge density is a robust outlier in the LOW direction (significantly
        below the median).  Frames with more structure than the median are
        never purged, so when most of the video is black the few real
        samples survive.  If the gate would still drop over 40% of
        candidates it is judged unreliable and disabled.
        """
        if len(cands) < 5:
            return list(cands)
        hists = []
        edges = []
        for c in cands:
            hist = cv2.calcHist([c.gray_small], [0], None, [64], [0, 256])
            cv2.normalize(hist, hist)
            hists.append(hist)
            edges.append(float(np.mean(cv2.Canny(c.gray_small, 80, 160) > 0)))
        # Per-bin median histogram: a true consensus frame that stays
        # correct even when an outlier sits at the middle index.
        representative_hist = np.median(np.stack(hists), axis=0)
        correlations = np.array([
            cv2.compareHist(h, representative_hist, cv2.HISTCMP_CORREL)
            for h in hists])
        edges = np.array(edges)
        med_e = float(np.median(edges))
        mad_e = float(np.median(np.abs(edges - med_e))) * 1.4826
        low_edge = edges < med_e - 3 * max(mad_e, 1e-9)
        keep = [c for i, c in enumerate(cands)
                if correlations[i] > 0 or not low_edge[i]]
        if len(keep) < 0.6 * len(cands):
            return list(cands)
        return keep

    def select(self, cands, target_count, smart=True):
        if not cands:
            raise InsufficientFramesError('视频中没有可读帧')
        if not smart or len(cands) <= target_count:
            frames = self._uniform(cands, target_count)
            warnings = []
            if len(frames) < target_count:
                warnings.append(
                    f'视频最多可读 {len(frames)} 帧（目标 {target_count} 张），'
                    '已按实际帧数生成')
            return SelectionResult(frames, 'uniform', warnings)

        self.score_candidates(cands)
        self.fill_pairwise_similarity(cands)

        sharp = np.array([c.sharpness for c in cands])
        blur_floor = max(self.settings.blur_floor, float(np.median(sharp)) * 0.3)
        pool = [c for c in self.global_weak_gate(cands)
                if c.sharpness >= blur_floor]
        if len(pool) < 3:
            pool = cands  # whole-video blur / gate overreach: keep everything

        segments = self.stable_segments(pool)
        stable_ids = {i for s, e in segments for i in range(s, e + 1)}
        coverage = len(stable_ids) / len(pool)

        warnings = []
        chosen_cands = []
        # Frames allowed to fill slots left by dedup: stable mode only
        # draws from consistency-passed stable members (never transition
        # frames); sweep/mixed modes may use the whole pool.
        eligible = pool
        if coverage == 0:
            mode = 'sweep'
            chosen = self._sweep(pool, target_count)
            chosen_cands = [next(c for c in pool if c.frame_idx == f.frame_idx)
                            for f in chosen]
        else:
            mode = 'stable' if coverage >= self.settings.stable_coverage_ratio \
                else 'mixed'
            seg_groups = []
            for s, e in segments:
                seg = pool[s:e + 1]
                for gate_floor in (0.55, 0.45, 0.35):
                    filtered = self.consistency_filter(seg, gate_floor)
                    if len(filtered) >= min(3, len(seg)):
                        break
                seg_groups.append(filtered)
            if mode == 'stable':
                eligible = [c for group in seg_groups for c in group]
            alloc = self._allocate([len(g) for g in seg_groups], target_count)
            for group, take in zip(seg_groups, alloc):
                if take:
                    chosen_cands.extend(self._pick_in_segment(group, take))
            if mode == 'mixed':
                stable_set = {c.frame_idx for c in chosen_cands}
                rest = [c for c in pool if c.frame_idx not in stable_set]
                need = target_count - len(chosen_cands)
                if rest and need > 0:
                    swept = self._sweep(rest, need)
                    chosen_cands.extend(
                        c for c in rest
                        if c.frame_idx in {f.frame_idx for f in swept})

        chosen_cands = self._dedupe(chosen_cands, eligible)
        chosen_cands = chosen_cands[:target_count]

        if len(chosen_cands) < target_count:
            # Last-resort: sweep the mode-eligible remainder, but accept
            # only frames visually distinct from what is kept. No
            # near-duplicate padding: if the video only contains a few
            # distinct moments, the result stays short and is reported.
            have = {c.frame_idx for c in chosen_cands}
            extra = self._sweep(
                [c for c in eligible if c.frame_idx not in have],
                target_count - len(chosen_cands))
            by_idx = {c.frame_idx: c for c in eligible}
            for f in sorted(extra, key=lambda x: x.frame_idx):
                cand = by_idx[f.frame_idx]
                if self._is_distinct(cand, chosen_cands):
                    self._insert_sorted(chosen_cands, cand)

        if not chosen_cands:
            raise InsufficientFramesError(
                '未筛选到任何清晰且不重复的可用帧，'
                '请尝试更稳定地拍摄或改善光线')
        if len(chosen_cands) < target_count:
            warnings.append(
                f'视频中最多筛选出 {len(chosen_cands)} 张清晰且不重复的帧'
                f'（目标 {target_count} 张），已按实际数量生成；'
                '如需更多画面请更换视频或降低帧数')

        frames = [SelectedFrame(c.frame_idx, c.timestamp, c.quality,
                                mode if mode != 'mixed' else
                                ('stable' if c.frame_idx in stable_ids else 'sweep'))
                  for c in chosen_cands]
        logger.info(f'Selected {len(frames)} frames, mode={mode}')
        return SelectionResult(frames, mode, warnings)

    def fill_pairwise_similarity(self, cands):
        """Populate sim_prev: similarity to the previous candidate.

        Combines grayscale SSIM with saturated-pixel hue correlation, so a
        same-position solution color change (invisible to grayscale SSIM)
        still breaks stable-segment detection.
        """
        if not cands:
            return
        cands[0].sim_prev = 1.0
        for i in range(1, len(cands)):
            ssim = structural_similarity(
                cands[i - 1].gray_small, cands[i].gray_small)
            if cands[i - 1].hue_hist is not None and \
                    cands[i].hue_hist is not None:
                hue_corr = cv2.compareHist(cands[i - 1].hue_hist,
                                           cands[i].hue_hist,
                                           cv2.HISTCMP_CORREL)
                ssim = min(ssim, max(0.0, float(hue_corr)))
            cands[i].sim_prev = ssim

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
        """Keep frames similar to the segment medoid (self-calibrated).

        Medoid is approximated by the frame with minimum L1 distance to the
        per-pixel mean of the segment (O(n*W*H), no O(n^2) SSIM matrix);
        the gate then compares every frame to that medoid in O(n) SSIM.
        """
        if len(cands) <= 2:
            return list(cands)
        n = len(cands)
        mean_img = np.mean(np.stack([c.gray_small for c in cands]), axis=0)
        medoid_i = min(range(n), key=lambda i: int(
            np.abs(cands[i].gray_small.astype(np.int16) - mean_img).sum()))
        medoid = cands[medoid_i]
        ref = np.array([structural_similarity(medoid.gray_small, c.gray_small)
                        for c in cands])
        median = float(np.median(ref))
        mad = float(np.median(np.abs(ref - median)))
        gate = max(gate_floor, median - 2 * 1.4826 * mad)
        kept = [cands[i] for i in range(n) if ref[i] >= gate]
        logger.info(f'Consistency gate {gate:.3f}: {len(kept)}/{n} kept')
        return kept if kept else [medoid]
