# -*- coding: utf-8 -*-
"""Split one YOLO box that covers several side-by-side cuvettes.

Why this exists
---------------
The detector was trained on frames where a single cuvette fills the 640 px
network canvas.  Feed it an already-composed strip of a dozen cuvettes and
every cuvette is only ~50 px wide inside that canvas: the network sees one
continuous bright band and returns a *merged* box.  The default image path
runs a single identity view (the multi-scale rescue only fires when nothing
is found at all), so a strip of 11 cuvettes comes back as 3-4 boxes of 2-6
cuvettes each.

This module repairs the result afterwards, without touching the model:

1. boxes whose width/height is clearly wider than one cuvette are collected
   into groups (a group is the union of boxes that overlap each other, so
   overlapping merges do not produce duplicate cells);
2. inside the group the column-brightness profile is thresholded: cuvettes
   are bright bands, the gaps between them are background; each bright run
   becomes one cell;
3. each cell's vertical extent is re-measured on its own row profile, then
   the median top/bottom of the group is applied to every cell, so all cells
   of one row share exactly the same height and baseline;
4. a group that yields a single cell is returned unchanged (a genuine single
   cuvette is never cut).

Everything is deterministic, NumPy/OpenCV only, no extra model run.
"""
from typing import List, NamedTuple, Optional, Sequence, Tuple

import cv2
import numpy as np

#: A box wider (w/h) than this is treated as "more than one cuvette".
MERGE_ASPECT = 0.72
#: Single-cuvette w/h used when no clean single box exists in the image.
ASPECT_PRIOR = 0.46
#: Body width / cell pitch (the gap between two cuvettes is ~20% of the pitch).
PITCH_PER_BODY = 1.20
#: A bright run shorter than this fraction of the reference width is a
#: cut-off neighbour, not a cuvette of its own.
MIN_RUN_FRAC = 0.45
#: Threshold on the column profile, as a fraction of (peak - background).
COL_THRESH = 0.28
#: Weak threshold used to grow a cell into its dim glass walls.
COL_WEAK = 0.10
#: Threshold on the row profile, same convention.
ROW_THRESH = 0.26


class SplitBox(NamedTuple):
    """One output box plus provenance."""

    box: Tuple[float, float, float, float]
    source: int      # index of the box it came from
    index: int       # 1-based position inside that box
    total: int       # how many cells that box was cut into
    split: bool      # True when the source box was actually cut


def _smooth(profile: np.ndarray, radius: int) -> np.ndarray:
    """Small box blur; ``radius<=0`` returns the input untouched.

    Edge values are replicated instead of zero-padded, so the first and
    last cuvette of a strip keep their brightness and are not clipped
    (the C# port in ``desktop`` uses the same rule).
    """
    if radius <= 0 or profile.size < 3:
        return profile
    k = radius * 2 + 1
    padded = np.pad(profile.astype(np.float32), (radius, radius), mode='edge')
    kernel = np.ones(k, dtype=np.float32) / float(k)
    return np.convolve(padded, kernel, mode='valid')[:profile.size]


def _runs(mask: np.ndarray, min_len: int) -> List[Tuple[int, int]]:
    """Contiguous ``True`` runs of ``mask`` as ``(start, end)`` (end exclusive)."""
    if mask.size == 0:
        return []
    padded = np.concatenate(([False], mask.astype(bool), [False]))
    edges = np.flatnonzero(np.diff(padded.astype(np.int8)))
    runs = [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2])]
    return [(a, b) for a, b in runs if b - a >= min_len]


def _close_small_gaps(mask: np.ndarray, max_gap: int) -> np.ndarray:
    """Fill holes up to ``max_gap`` px inside a boolean profile."""
    if max_gap <= 0 or mask.size == 0:
        return mask
    out = mask.copy()
    falses = ~mask
    padded = np.concatenate(([True], falses.astype(bool), [True]))
    edges = np.flatnonzero(np.diff(padded.astype(np.int8)))
    for a, b in zip(edges[::2], edges[1::2]):
        if 0 < b - a <= max_gap and a > 0 and b < mask.size:
            out[a:b] = True
    return out


def _column_cells(gray: np.ndarray,
                  x1: int, x2: int, y1: int, y2: int,
                  ref_w: float) -> List[Tuple[int, int]]:
    """Cut the ``x1..x2`` band into cuvette cells by brightness runs.

    Two thresholds are used: a strong one finds the lit body of each cuvette
    (so neighbours are never bridged), a weak one then grows the cell into
    its dim glass walls.  Growth stops at the black seam, so a cell gets its
    own glass but never a sliver of the next cuvette.
    """
    h = max(1, y2 - y1)
    # Middle band only: the rim / meniscus highlight rows would blur the
    # separation between neighbouring cuvettes.
    ty0 = y1 + int(round(h * 0.18))
    ty1 = y2 - int(round(h * 0.12))
    if ty1 <= ty0:
        ty0, ty1 = y1, y2
    band = gray[ty0:ty1, x1:x2]
    if band.size == 0:
        return []
    col = band.mean(axis=0).astype(np.float32)
    radius = max(1, int(round(ref_w * 0.015))) if ref_w else 1
    col = _smooth(col, radius)
    bg = float(np.percentile(col, 5))
    peak = float(np.percentile(col, 92))
    if peak - bg < 6.0:                     # flat band: nothing to separate
        return []
    strong = _close_small_gaps(col > bg + COL_THRESH * (peak - bg),
                               max(2, int(round(ref_w * 0.06))))
    weak = col > bg + COL_WEAK * (peak - bg)
    runs = _runs(strong, max(6, int(round(ref_w * MIN_RUN_FRAC))))
    if not runs:
        return []
    cells: List[Tuple[int, int]] = []
    for i, (a, b) in enumerate(runs):
        lo = 0 if i == 0 else runs[i - 1][1]
        hi = col.size if i == len(runs) - 1 else runs[i + 1][0]
        left, right = a, b
        while left > lo and weak[left - 1]:
            left -= 1
        while right < hi and weak[right]:
            right += 1
        if right - left > 3:
            cells.append((x1 + left, x1 + right))
    return cells


def _row_band(gray: np.ndarray, x1: int, x2: int,
              y1: int, y2: int) -> Optional[Tuple[int, int]]:
    """Vertical extent of the bright body inside one cell."""
    sub = gray[y1:y2, x1:x2]
    if sub.size == 0:
        return None
    row = sub.mean(axis=1).astype(np.float32)
    row = _smooth(row, 2)
    bg = float(np.percentile(row, 8))
    peak = float(np.percentile(row, 92))
    if peak - bg < 6.0:
        return None
    mask = _close_small_gaps(row > bg + ROW_THRESH * (peak - bg), 3)
    runs = _runs(mask, max(6, int(round((y2 - y1) * 0.15))))
    if not runs:
        return None
    # The tallest run is the cuvette body; a shorter one would be a stray
    # highlight (or the label strip printed under the image).
    best = max(runs, key=lambda ab: ab[1] - ab[0])
    return y1 + best[0], y1 + best[1]


def _cluster(boxes: Sequence[Tuple[float, float, float, float]],
             min_area: float = 0.06,
             max_gap_frac: float = 0.20) -> List[List[int]]:
    """Group boxes that describe the same row of cuvettes.

    Two boxes join a group when they overlap vertically and either overlap
    horizontally (>= ``min_area`` of the smaller box) or sit side by side
    with a gap smaller than ``max_gap_frac`` of their width.  Overlapping
    merges therefore collapse into one union instead of producing
    duplicate cells.
    """
    n = len(boxes)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        a, b = find(i), find(j)
        if a != b:
            parent[b] = a

    for i in range(n):
        xi1, yi1, xi2, yi2 = boxes[i]
        wi, hi = max(1.0, xi2 - xi1), max(1.0, yi2 - yi1)
        for j in range(i + 1, n):
            xj1, yj1, xj2, yj2 = boxes[j]
            wj, hj = max(1.0, xj2 - xj1), max(1.0, yj2 - yj1)
            iy = min(yi2, yj2) - max(yi1, yj1)
            if iy <= 0 or iy < 0.5 * min(hi, hj):
                continue
            ix = min(xi2, xj2) - max(xi1, xj1)
            if ix > 0:
                small = min(wi * hi, wj * hj)
                if small > 0 and (ix * iy) / small >= min_area:
                    union(i, j)
            elif -ix <= max_gap_frac * min(wi, wj):
                union(i, j)
    groups: dict = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return [members for members in groups.values() if members]


def split_dense_boxes(bgr: np.ndarray,
                      boxes: Sequence[Tuple[float, float, float, float]],
                      aspect_prior: float = ASPECT_PRIOR,
                      merge_aspect: float = MERGE_ASPECT) -> List[SplitBox]:
    """Cut merged boxes into one box per cuvette.

    ``boxes`` are ``(x1, y1, x2, y2)`` in image pixels.  Boxes that already
    describe a single cuvette are returned untouched (``split=False``).
    """
    if not boxes:
        return []
    gray = bgr if bgr.ndim == 2 else cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]

    ratios = []
    for (x1, y1, x2, y2) in boxes:
        bw, bh = max(1.0, x2 - x1), max(1.0, y2 - y1)
        ratios.append(bw / bh)
    single_w = [x2 - x1 for (x1, _, x2, _), r in zip(boxes, ratios)
                if r <= merge_aspect]
    ref_w = float(np.median(single_w)) if single_w else 0.0
    if ref_w <= 0:
        ref_h = float(np.median([y2 - y1 for (_, y1, _, y2) in boxes]))
        ref_w = max(8.0, ref_h * aspect_prior)

    dense = [i for i, (r, (x1, _, x2, _)) in enumerate(zip(ratios, boxes))
             if r > merge_aspect or (x2 - x1) > ref_w * 1.45]
    if not dense:
        return [SplitBox(tuple(b), i, 1, 1, False)
                for i, b in enumerate(boxes)]

    out: List[SplitBox] = []
    done: set = set()
    groups = _cluster(boxes)
    for members in groups:
        if not any(i in dense for i in members):
            continue
        done.update(members)
        gx1 = int(round(min(boxes[i][0] for i in members)))
        gy1 = int(round(min(boxes[i][1] for i in members)))
        gx2 = int(round(max(boxes[i][2] for i in members)))
        gy2 = int(round(max(boxes[i][3] for i in members)))
        gx1, gy1 = max(0, gx1), max(0, gy1)
        gx2, gy2 = min(w, gx2), min(h, gy2)
        if gx2 - gx1 < 8 or gy2 - gy1 < 8:
            continue
        cells = _column_cells(gray, gx1, gx2, gy1, gy2, ref_w)
        if len(cells) < 2:
            pitch = ref_w * PITCH_PER_BODY
            expect = int(round((gx2 - gx1) / pitch)) if pitch > 0 else 1
            if expect < 2:
                continue                     # a genuine single cuvette
            step = (gx2 - gx1) / float(expect)
            cells = [(gx1 + int(round(k * step)), gx1 + int(round((k + 1) * step)))
                     for k in range(expect)]
        # Re-measure each cell vertically, then share one band inside the
        # group so the cells are exactly the same height / baseline.
        bands = []
        for (cx1, cx2) in cells:
            b = _row_band(gray, cx1 + 2, cx2 - 2, gy1, gy2)
            if b is not None:
                bands.append(b)
        if bands:
            top = int(np.median([b[0] for b in bands]))
            bot = int(np.median([b[1] for b in bands]))
            pad_y = max(2, int(round((bot - top) * 0.015)))
            top, bot = max(0, top - pad_y), min(h, bot + pad_y)
        else:
            top, bot = gy1, gy2
        if bot - top < 8:
            top, bot = gy1, gy2
        # Cuvettes are identical objects: if the measured cells disagree by
        # more than 10% (a dim glass wall was clipped), pull them all to the
        # median width around their own centre.
        widths = [c[1] - c[0] for c in cells]
        med_w = float(np.median(widths)) if widths else 0.0
        if len(cells) >= 3 and med_w > 0 and max(widths) > med_w * 1.10:
            fixed = []
            for (cx1, cx2) in cells:
                centre = (cx1 + cx2) / 2.0
                left = int(round(centre - med_w / 2.0))
                right = int(round(centre + med_w / 2.0))
                if left < gx1:
                    left = gx1
                    right = min(gx2, gx1 + int(round(med_w)))
                if right > gx2:
                    right = gx2
                    left = max(gx1, gx2 - int(round(med_w)))
                fixed.append((max(gx1, left), min(gx2, right)))
            cells = fixed
        src = members[0]
        for k, (cx1, cx2) in enumerate(cells):
            pad_x = max(1, int(round((cx2 - cx1) * 0.02)))
            out.append(SplitBox(
                (float(max(0, cx1 - pad_x)), float(top),
                 float(min(w, cx2 + pad_x)), float(bot)),
                src, k + 1, len(cells), len(cells) > 1))

    for i, b in enumerate(boxes):
        if i not in done:
            out.append(SplitBox(tuple(b), i, 1, 1, False))
    out.sort(key=lambda s: (s.box[0], s.box[1]))
    return out
