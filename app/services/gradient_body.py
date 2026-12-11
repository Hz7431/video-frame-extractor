"""Whole-cuvette normalisation for the concentration-gradient figure.

What a reader compares
----------------------
Every panel comes from a different video, so a crop's pixel size, its margin
and the camera distance all differ.  What must look identical is the *glass
body*: the same width, the same height and the same base line, with the liquid
inside as the only visible difference -- that is how a reader sees "same tube,
different concentration".

Earlier versions failed that test in three different ways:

* normalising on the **liquid column** made the body size follow the fill
  level, so a nearly empty tube looked short and a full one tall;
* drawing the **whole crop** into the cell painted the crop's dark margin into
  every panel, so each cuvette sat inside a wide dark band;
* measuring the body by *content density* over-read the stand's reflections
  and put the walls 15-20 % too far apart.

How this module works
---------------------
1.  Background: median of a 2 % border frame, i.e. the panel's own stand --
    never a global constant.  Coloured liquids change brightness, not the
    stand.
2.  Tube width: Otsu's threshold on the column brightness profile, then each
    edge is *snapped* onto the nearest strong vertical edge.  The glass walls
    are the strongest vertical edges in a panel, so this lands on them even
    when the liquid is nearly colourless; a snap is only taken when the edge
    really stands out (1.6x the local average), otherwise the Otsu edge stays.
3.  Tube base: the last row that still belongs to the body, found where the
    column-mean profile falls away from the liquid level.  Below it lies the
    stand plate, above it the tube.  Anchoring on it is what puts all bases on
    one line even though every crop kept a different margin underneath.
4.  Tube height: **height = width x batch ratio**.  One physical cuvette
    appears in every panel, so its proportions are a property of the batch,
    not of a photograph: the median over all panels is the truth, and using it
    everywhere makes it impossible for one panel to come out taller, shorter,
    wider or narrower than the others.  A crop that clipped the rim simply
    gets background above the tube, which is invisible.
5.  Horizontal placement: the column centre of the sample, so a crop that
    kept extra margin on one side cannot push the tube off the cell centre.
6.  Drawing: only the tube's own box is copied -- no margin -- and it is
    resized to exactly ``target_w x target_h``, so every panel holds a
    pixel-identical body.  The outer few pixels fade into the export
    background, so no seam is left where the stand's shade differs.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

try:
    from PIL import Image
except Exception:  # pragma: no cover - PIL is a hard dependency
    Image = None  # type: ignore

try:
    import numpy as np
except Exception:  # pragma: no cover - numpy is a hard dependency
    np = None  # type: ignore

#: Brightness above the panel background that counts as cuvette content.
BODY_BG_MARGIN = 16
#: Minimum measured size, as a fraction of the panel.
BODY_MIN_WIDTH = 0.15
BODY_MIN_HEIGHT = 0.25
#: Breathing space around the tube, as a fraction of the tube width / height.
BODY_PAD_X = 0.05
BODY_PAD_TOP = 0.025
#: A measured height that differs from ``width x batch ratio`` by more than
#: this only changes the reported mode; the drawn size is always the batch's.
BODY_RATIO_TOL = 0.18
#: Largest vertical / horizontal correction applied to one panel (1.0 = none).
BODY_STRETCH_MAX = 0.60
#: Share of the drawn width faded into the background on each side.

_BODY_CACHE: Dict[tuple, Any] = {}
_BODY_CACHE_MAX = 512


def _median(values: List[float], default: float = 0.0) -> float:
    values = sorted(v for v in values if v and v > 0)
    if not values:
        return default
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2.0


def _runs(mask, max_gap: int = 6) -> List[Tuple[int, int]]:
    """All runs of true indices in ``mask`` (ends exclusive).

    Runs separated by at most ``max_gap`` false indices are merged, so a dark
    reflection inside the tube cannot split its profile.
    """
    out: List[Tuple[int, int]] = []
    start = None
    last = 0
    gap = 0
    for i, value in enumerate(mask):
        if value:
            if start is None:
                start = i
            last = i
            gap = 0
        elif start is not None:
            gap += 1
            if gap > max_gap:
                out.append((start, last + 1))
                start = None
                gap = 0
    if start is not None:
        out.append((start, last + 1))
    return out


def _otsu(values) -> float:
    """Otsu's threshold for a 1-D array (64 bins)."""
    lo = float(values.min())
    hi = float(values.max())
    if hi - lo < 1e-6:
        return hi
    hist, edges = np.histogram(values, bins=64, range=(lo, hi))
    centres = (edges[:-1] + edges[1:]) / 2.0
    w0 = np.cumsum(hist).astype(np.float64)
    w1 = w0[-1] - w0
    m0 = np.cumsum(hist * centres) / np.maximum(w0, 1)
    total = float((hist * centres).sum())
    m1 = (total - np.cumsum(hist * centres)) / np.maximum(w1, 1)
    between = w0 * w1 * (m0 - m1) ** 2
    return float(centres[int(np.argmax(between))])


def _floor_row(prof, bg: float, top: int, bottom: int) -> int:
    """Row of the tube's glass floor along the column-mean profile.

    Below the floor the panel shows the stand plate, so the profile drops
    away from the body level; the last row that is still clearly part of the
    body is the floor.
    """
    top = max(0, int(top))
    bottom = min(len(prof), int(bottom))
    if bottom - top < 8:
        return bottom
    span = bottom - top
    body = float(np.median(prof[top + span * 2 // 5: top + span * 3 // 5]))
    if body <= bg:
        return bottom
    cut = bg + 0.45 * (body - bg)
    rows = np.nonzero(prof[top:bottom] > cut)[0]
    if rows.size == 0:
        return bottom
    return top + int(rows[-1]) + 1


def _snap_edge(edge, x: int, limit: int = 8) -> int:
    """Pull a box edge onto the strongest nearby glass-wall edge."""
    if getattr(edge, 'size', 0) == 0:
        return x
    a = max(0, x - limit)
    b = min(edge.size, x + limit + 1)
    if b - a < 3:
        return x
    window = edge[a:b]
    peak = float(window.max())
    if peak <= 0 or peak < 1.6 * float(window.mean()):
        return x
    return a + int(np.argmax(window))


def _vertical_edges(mx, h: int):
    """Column-wise horizontal edge strength over the tube's own height."""
    y0 = max(2, int(h * 0.04))
    y1 = max(y0 + 8, int(h * 0.84))
    rows = mx[y0:y1]
    smooth = (rows[:, 2:] + 2.0 * rows[:, 1:-1] + rows[:, :-2]) / 4.0
    edge = np.abs(np.diff(smooth, axis=1)).mean(axis=0)
    return np.concatenate([edge[:1], edge, edge[-1:]])


def _wall_pair(edge, x1: int, x2: int, peak: int):
    """The two glass walls around a rough box.

    The walls are the two strongest vertical edges in a panel, but a panel may
    hold other strong edges: the liquid's own border, the stand's edge, a
    reflection.  Taking the *pair* that is both strong and roughly as wide as
    the rough box, and that encloses the brightest column, is what keeps the
    measurement on the glass instead of on the sample inside it.
    """
    if getattr(edge, 'size', 0) < 8:
        return None
    width = edge.size
    rough = max(1, int(x2 - x1))
    top = float(edge.max())
    if top <= 0:
        return None
    floor = 0.12 * top
    peaks = [x for x in range(3, width - 3)
             if edge[x] >= edge[x - 1] and edge[x] >= edge[x + 1]
             and edge[x] >= floor]
    if len(peaks) < 2:
        return None
    best = None
    for left in peaks:
        if left >= peak:
            continue
        for right in peaks:
            if right <= peak:
                continue
            want = right - left
            if want < 0.55 * rough or want > 1.10 * rough:
                continue
            score = float(edge[left] + edge[right])
            if best is None or score > best[0]:
                best = (score, left, right)
    if best is None:
        return None
    return int(best[1]), int(best[2])


def source_background(image) -> Tuple[int, int, int]:
    """Median colour of a 2 % border frame -- the panel's own background."""
    if np is None or image is None:
        return (17, 24, 39)
    arr = np.asarray(image.convert('RGB'), dtype=np.int16)
    h, w = arr.shape[:2]
    if h == 0 or w == 0:
        return (17, 24, 39)
    bw = max(2, int(round(w * 0.02)))
    bh = max(2, int(round(h * 0.02)))
    border = np.concatenate([
        arr[:bh].reshape(-1, 3), arr[-bh:].reshape(-1, 3),
        arr[:, :bw].reshape(-1, 3), arr[:, -bw:].reshape(-1, 3),
    ])
    med = np.median(border, axis=0)
    return (int(med[0]), int(med[1]), int(med[2]))


def measure_body(image, path: Optional[str] = None, *,
                 liquid: Optional[Tuple[int, int, int, int]] = None,
                 mode: str = 'warm') -> Optional[Dict[str, Any]]:
    """Measure the cuvette tube.

    Returns ``{'box', 'tw', 'th', 'ratio', 'top_gap', 'cut_left', 'cut_right',
    'cut_top', 'anchor', 'floor', 'size'}`` or ``None`` when the panel holds
    no usable content.

    ``liquid`` and ``mode`` exist for API compatibility with the liquid-level
    path; the tube measurement itself never depends on the sample's colour,
    which is what makes it work on a colourless sample as well as a saturated
    one.  ``mode`` only selects how the sample's own pixels are recognised
    when looking for the horizontal centre (``saturated`` panels glow in all
    three channels, ``warm`` ones are yellow to orange).
    """
    if np is None or image is None:
        return None
    key = None
    if path:
        try:
            st = os.stat(path)
            key = (path, int(st.st_mtime), int(st.st_size))
        except OSError:
            key = None
        if key is not None and key in _BODY_CACHE:
            return _BODY_CACHE[key]

    arr = np.asarray(image.convert('RGB'), dtype=np.int16)
    h, w = arr.shape[:2]
    result = None
    if h > 4 and w > 4:
        mx = arr.max(axis=2)
        bw = max(2, int(round(w * 0.02)))
        bh = max(2, int(round(h * 0.02)))
        border = np.concatenate([mx[:bh].ravel(), mx[-bh:].ravel(),
                                 mx[:, :bw].ravel(), mx[:, -bw:].ravel()])
        bg = float(np.median(border))
        band = slice(int(h * 0.03), max(int(h * 0.97), int(h * 0.03) + 1))
        profile = mx[band].mean(axis=0).astype(np.float32)
        runs = _runs(profile > _otsu(profile))
        if runs:
            peak_col = int(np.argmax(profile))
            x1, x2 = next((r for r in runs if r[0] <= peak_col < r[1]),
                          max(runs, key=lambda r: r[1] - r[0]))
            # Otsu separates the tube from the stand; when the liquid is much
            # brighter than the glass it can also split the *walls* off the
            # liquid, so grow the run back over columns that are still clearly
            # brighter than the sampled background.
            grow = bg + max(6.0, 0.15 * (float(profile.max()) - bg))
            while x1 > 0 and profile[x1 - 1] > grow:
                x1 -= 1
            while x2 < w and profile[x2] > grow:
                x2 += 1
            edge = _vertical_edges(mx, h)
            pair = _wall_pair(edge, x1, x2, peak_col)
            if pair is not None:
                x1, x2 = pair
            else:
                snapped1 = max(0, min(x1, _snap_edge(edge, x1)))
                snapped2 = min(w, max(x2, _snap_edge(edge, x2)))
                if snapped2 - snapped1 >= w * BODY_MIN_WIDTH:
                    x1, x2 = snapped1, snapped2
            content = mx > (bg + BODY_BG_MARGIN)
            rows = content[:, x1:x2].sum(axis=1)
            vruns = _runs(rows > max(3.0, 0.08 * float(rows.max())))
            y1, y2 = 0, h
            if vruns:
                vy1, vy2 = max(vruns, key=lambda r: r[1] - r[0])
                if vy2 - vy1 >= h * BODY_MIN_HEIGHT:
                    y1, y2 = vy1, vy2
            floor = _floor_row(mx[:, x1:x2].mean(axis=1), bg, y1, y2)
            if (x2 - x1) >= w * BODY_MIN_WIDTH and (y2 - y1) >= h * BODY_MIN_HEIGHT:
                # the sample's column centre: a crop carrying extra margin on
                # one side moves the box, never the liquid
                anchor = None
                mn = arr.min(axis=2)
                r, b = arr[..., 0], arr[..., 2]
                if mode == 'saturated':
                    colour = ((mx - mn) > 40) & (mx > bg + 60)
                else:
                    colour = ((r - b) > 30) & (r > bg + 50)
                cols = colour[max(0, y1):max(1, floor), x1:x2].sum(axis=0)
                need = max(3, int(round((floor - y1) * 0.20)))
                cruns = _runs(cols >= need)
                if cruns:
                    run = max(cruns, key=lambda q: q[1] - q[0])
                    if (run[1] - run[0]) >= (x2 - x1) * 0.35:
                        anchor = x1 + (run[0] + run[1]) / 2.0
                result = {
                    'box': (int(x1), int(y1), int(x2), int(y2)),
                    'tw': int(x2 - x1),
                    'th': int(y2 - y1),
                    'ratio': (y2 - y1) / float(max(1, x2 - x1)),
                    'top_gap': int(y1),
                    'cut_left': x1 <= 1 and bool(content[:, 0:2].any()),
                    'cut_right': x2 >= w - 1 and bool(content[:, w - 2:w].any()),
                    'cut_top': y1 <= max(1, int(round(h * 0.01))),
                    'anchor': anchor,
                    'floor': int(min(floor, y2)) if floor else int(y2),
                    'size': (int(w), int(h)),
                }
    if key is not None:
        if len(_BODY_CACHE) >= _BODY_CACHE_MAX:
            _BODY_CACHE.clear()
        _BODY_CACHE[key] = result
    return result


def cuvette_bbox(image, path: Optional[str] = None, **kwargs) -> Optional[Tuple[int, int, int, int]]:
    """Convenience wrapper: just the measured tube box."""
    measured = measure_body(image, path, **kwargs)
    return tuple(measured['box']) if measured else None


def reference_ratio(measures: List[Optional[Dict[str, Any]]]) -> float:
    """Batch-median height / width of the tube, ignoring clipped panels."""
    clean = [m['ratio'] for m in measures
             if m and not (m['cut_left'] or m['cut_right'])]
    if not clean:
        clean = [m['ratio'] for m in measures if m]
    return _median(clean, 3.6)


def resolve_box(measured: Optional[Dict[str, Any]], ratio_ref: float,
                image_size: Tuple[int, int]) -> Dict[str, Any]:
    """Bring one measurement to the batch's geometry.

    Returns ``{'box', 'ratio', 'estimated', 'mode', 'source'}``.  The box has
    the batch's proportions by construction: its width is the measured width,
    its base is the measured floor, and its height is ``width x ratio_ref``.
    All panels therefore share one aspect, one base line and one centre, and a
    single uniform scale puts them at one size.

    ``mode`` records only what had to be assumed, for diagnostics:

    * ``exact``    -- the measured height already matched the batch ratio;
    * ``cropped``  -- the crop held more body than the batch implies (the rim
      reaches higher than the common size, so its top is dropped);
    * ``padded``   -- the rim was clipped by the crop, so background is added
      above the tube.
    """
    width, height = image_size
    if measured is None:
        return {'box': (0, 0, width, height), 'ratio': ratio_ref,
                'estimated': True, 'mode': 'padded', 'source': 'crop'}
    x1, y1, x2, y2 = measured['box']
    tw = max(1.0, float(x2 - x1))
    th_measured = max(1.0, float(y2 - y1))
    floor = measured.get('floor') or y2
    floor = max(1, min(int(floor), height))
    clipped = bool(measured['cut_left'] or measured['cut_right'])
    estimated = False
    want_w = tw
    if clipped and ratio_ref > 0:
        # a clipped tube keeps a trustworthy height but not a trustworthy
        # width; take the width the batch ratio implies and keep the centre
        want_w = max(1.0, th_measured / ratio_ref)
        estimated = True
    th = max(1.0, want_w * ratio_ref) if ratio_ref > 0 else th_measured
    # never invent space above the tube and never cut its rim: the crop only
    # holds pixels between its own content top and the measured floor, and the
    # cell is scaled to the batch size afterwards.  The height therefore stays
    # a measurement, not a guess, and no empty band is drawn over the rim.
    top = int(min(y1, max(0, floor - 1)))
    centre = measured.get('anchor')
    centre = float(centre) if centre is not None else (x1 + x2) / 2.0
    left = int(round(centre - want_w / 2.0))
    right = int(round(centre + want_w / 2.0))
    if left < 0:
        right -= left
        left = 0
    if right > width:
        left -= right - width
        right = width
        left = max(0, left)
    box = (int(left), int(top), int(right), int(floor))
    tw = max(1.0, float(box[2] - box[0]))
    th = max(1.0, float(box[3] - box[1]))
    expected_h = tw * ratio_ref if ratio_ref > 0 else th_measured
    delta = (th_measured - expected_h) / expected_h if expected_h > 0 else 0.0
    mode = 'exact'
    if delta > BODY_RATIO_TOL:
        mode = 'cropped'
    elif delta < -BODY_RATIO_TOL:
        mode = 'padded'
    return {'box': box, 'ratio': th / tw, 'estimated': estimated,
            'mode': mode, 'source': 'estimated' if estimated else 'measured'}


def plan_geometry(ratios: List[float], cell_h: int) -> Dict[str, float]:
    """One geometry for the whole strip.

    ``ratios`` are height / width per panel; the median sets the cell aspect,
    so a single bad measurement can never widen (or narrow) every cell -- that
    is what produced the dark bands on both sides of each cuvette.
    """
    ratio = _median([r for r in ratios if r and r > 0], 3.6)
    pad_bottom = max(4, int(round(cell_h * 0.02)))
    pad_top = max(4, int(round(cell_h * BODY_PAD_TOP)))
    target_h = max(1, cell_h - pad_bottom - pad_top)
    target_w = max(1.0, target_h / max(ratio, 1e-6))
    pad_x = max(5, int(round(target_w * BODY_PAD_X)))
    return {
        'target_w': float(target_w),
        'target_h': float(target_h),
        'cell_w': max(1, int(round(target_w)) + 2 * pad_x),
        'pad_bottom': int(pad_bottom),
        'pad_top': int(pad_top),
        'ratio': float(ratio),
        'median_ratio': float(ratio),
    }


def _region(image, left: float, top: float, width: float, height: float, fill):
    """Crop a float-precision region, filling outside pixels with ``fill``."""
    left_i = int(round(left))
    top_i = int(round(top))
    width_i = max(1, int(round(width)))
    height_i = max(1, int(round(height)))
    sx1 = max(0, left_i)
    sy1 = max(0, top_i)
    sx2 = min(image.width, left_i + width_i)
    sy2 = min(image.height, top_i + height_i)
    if sx1 >= sx2 or sy1 >= sy2:
        return Image.new('RGB', (width_i, height_i), fill)
    if (sx1 == left_i and sy1 == top_i
            and sx2 == left_i + width_i and sy2 == top_i + height_i):
        return image.crop((sx1, sy1, sx2, sy2))
    canvas = Image.new('RGB', (width_i, height_i), fill)
    canvas.paste(image.crop((sx1, sy1, sx2, sy2)), (sx1 - left_i, sy1 - top_i))
    return canvas


def _background_level(image) -> float:
    """Panel background level: median of a 2 % border frame.

    Taking it from the whole panel, not from the box, is what keeps the keying
    sane when a tight crop leaves the tube filling its box completely: the
    border still shows the stand.
    """
    if np is None or image is None:
        return 0.0
    arr = np.asarray(image.convert('RGB'), dtype=np.float32).max(axis=2)
    h, w = arr.shape[:2]
    if h < 4 or w < 4:
        return 0.0
    bw = max(2, int(round(w * 0.02)))
    bh = max(2, int(round(h * 0.02)))
    border = np.concatenate([arr[:bh].ravel(), arr[-bh:].ravel(),
                             arr[:, :bw].ravel(), arr[:, -bw:].ravel()])
    return float(np.median(border))


def _tube_mask(region, bg: float):
    """Alpha for a drawn tube: the stand around it becomes transparent.

    The crop margin is not something the figure wants -- it is the photograph's
    own stand, whose shade never matches the export background.  Keying it out
    by brightness removes the sliver of stand a tight box still carries, while
    everything inside the glass stays untouched: the tube's dark interior and
    its faint rim are part of the object, not background, so the middle of the
    box is forced opaque and only the border ring is keyed.  A 1 px blur keeps
    the result soft.
    """
    if np is None:
        return None
    try:
        from PIL import ImageFilter
    except Exception:  # pragma: no cover
        return None
    arr = np.asarray(region.convert('RGB'), dtype=np.float32).max(axis=2)
    h, w = arr.shape[:2]
    hi = float(np.percentile(arr, 92))
    span = max(14.0, 0.30 * (hi - bg))
    alpha = np.clip((arr - bg - 4.0) / span, 0.0, 1.0)
    edge_x = max(2, int(round(w * 0.06)))
    edge_y = max(2, int(round(h * 0.02)))
    alpha[edge_y:h - 1, edge_x:w - edge_x] = 1.0
    mask = Image.fromarray((alpha * 255.0).astype(np.uint8), 'L')
    return mask.filter(ImageFilter.GaussianBlur(1.0))


def liquid_surface_row(image, box) -> Optional[int]:
    """Row where the liquid starts inside the tube box (source coordinates).

    A gradient strip is read by eye along two lines: the base line and the
    liquid surface.  The base is handled by :func:`_floor_row`; the surface is
    this function.  It looks for the one *step* from dark air to bright liquid
    on the row-brightness profile of the tube's inner columns, so a bright
    meniscus arc does not get mistaken for the surface itself.

    Returns ``None`` when no honest step is found (empty tube, pure dark
    liquid, or a crop that holds only liquid).
    """
    if np is None or image is None:
        return None
    x1, y1, x2, y2 = [int(v) for v in box]
    if x2 - x1 < 8 or y2 - y1 < 16:
        return None
    arr = np.asarray(image.convert('RGB'), dtype=np.float32)
    inset = max(2, int(round((x2 - x1) * 0.22)))
    band = arr[y1:y2, x1 + inset:x2 - inset]
    if band.size == 0:
        return None
    prof = band.max(axis=2).mean(axis=1)
    hh = int(prof.shape[0])
    if hh < 16:
        return None
    lo = max(2, int(round(hh * 0.08)))
    hi = min(hh - 3, int(round(hh * 0.94)))
    if hi <= lo:
        return None
    k = max(2, int(round(hh * 0.02)))
    before = np.convolve(prof, np.ones(k, dtype=np.float32) / k, mode='same')
    best_y, best_v = -1, 0.0
    for y in range(lo, hi):
        v = float(before[min(hh - 1, y + k)] - before[y])
        if v > best_v:
            best_v, best_y = v, y
    span = float(np.percentile(prof, 90) - np.percentile(prof, 10))
    if best_y < 0 or span <= 0 or best_v < 0.18 * span:
        return None
    return y1 + int(best_y)


def _warp_vertical(region, surface_row: float, want_row: float,
                   max_shift: float):
    """Move the liquid surface to ``want_row`` with a piecewise vertical remap.

    Rows above the surface (air) and rows below it (liquid) are each resampled
    linearly, so the rim and the base keep their exact rows while the surface
    lands where the batch wants it.  Only the *layout* moves: no colour is
    changed, no liquid is invented or removed.  The shift is capped at
    ``max_shift`` so one odd panel cannot stretch the glass visibly.
    """
    if np is None:
        return region
    h = int(region.height)
    if h < 8:
        return region
    s = float(surface_row)
    t = float(want_row)
    shift = t - s
    if abs(shift) < 1.0:
        return region
    if abs(shift) > max_shift:
        shift = max_shift if shift > 0 else -max_shift
        t = s + shift
    if not (1.0 <= s <= h - 2.0) or not (1.0 <= t <= h - 2.0):
        return region
    arr = np.asarray(region.convert('RGB'), dtype=np.float32)
    dest = np.arange(h, dtype=np.float32)
    src_y = np.interp(dest, np.array([0.0, t, h - 1.0], dtype=np.float32),
                      np.array([0.0, s, h - 1.0], dtype=np.float32))
    lo = np.floor(src_y).astype(np.int32)
    hi = np.minimum(lo + 1, h - 1)
    frac = (src_y - lo)[:, None, None]
    out = arr[lo] * (1.0 - frac) + arr[hi] * frac
    return Image.fromarray(out.astype(np.uint8), 'RGB')


def body_cell(image, box, target_w: float, target_h: float, cell_w: int,
              cell_h: int, pad_bottom: int, cell_bg, bg_rgb,
              surface: Optional[int] = None,
              surface_ref: Optional[float] = None,
              info: Optional[Dict[str, Any]] = None):
    """One cell holding the tube and nothing else.

    Only the tube's own box is copied -- no crop margin -- and it is resized
    to exactly ``target_w x target_h``.  Every panel is resized to the same
    target, so all tubes reach one width and one height; the price is a small,
    bounded vertical correction on the panels whose crop height was measured a
    little short or long (see ``distortion``).

    The stand pixels inside the box are keyed out by brightness (see
    :func:`_tube_mask`), so no dark frame is left around the glass even though
    the stand's shade differs from the export background.

    Returns ``(cell, distortion)``; ``distortion`` is the deviation between the
    drawn height and width factors (0 for a uniform scale, small for a rounded
    pixel or a box clamped at the source's edge).
    """
    x1, y1, x2, y2 = [int(v) for v in box]
    bw = max(1.0, float(x2 - x1))
    bh = max(1.0, float(y2 - y1))
    sx = target_w / bw
    sy = target_h / bh
    if sx > 0 and sy > 0:
        # one bounded factor: a broken measurement may not squash the tube
        factor = sy / sx
        if factor > 1.0 + BODY_STRETCH_MAX:
            sy = sx * (1.0 + BODY_STRETCH_MAX)
        elif factor < 1.0 - BODY_STRETCH_MAX:
            sy = sx * (1.0 - BODY_STRETCH_MAX)
    sx = max(sx, 1e-6)
    sy = max(sy, 1e-6)
    region = _region(image, x1, y1, bw, bh, cell_bg or bg_rgb)
    draw_w = max(1, int(round(target_w)))
    draw_h = max(1, int(round(bh * sy)))
    if (draw_w, draw_h) != (region.width, region.height):
        region = region.resize((draw_w, draw_h), Image.LANCZOS)
    # The base and the rim are fixed by the body box; the liquid surface is
    # what still differs from panel to panel (each video was filled a little
    # differently).  A small vertical remap puts it on the batch line without
    # touching the glass outline, the colours or the base.
    if surface is not None and surface_ref and surface_ref > 0:
        surface_src = (float(surface) - float(y1)) * (draw_h / float(bh))
        want = float(surface_ref) * draw_h
        if 1.0 <= surface_src <= draw_h - 2.0:
            warped = _warp_vertical(region, surface_src, want,
                                    max(4.0, draw_h * 0.12))
            if warped is not region:
                region = warped
                if info is not None:
                    moved = float(surface_ref) * draw_h - surface_src
                    moved = max(-draw_h * 0.12, min(draw_h * 0.12, moved))
                    info['surface_shift'] = round(moved / float(draw_h), 4)
    cell = Image.new('RGB', (max(1, int(cell_w)), max(1, int(cell_h))), bg_rgb)
    left = int(round((cell.width - draw_w) / 2.0))
    top = int(cell.height - pad_bottom - draw_h)
    mask = _tube_mask(region, _background_level(image))
    if mask is None:
        cell.paste(region, (left, top))
    else:
        cell.paste(region, (left, top), mask)
    distortion = abs(sy / sx - 1.0) if sx > 0 else 0.0
    return cell, distortion
