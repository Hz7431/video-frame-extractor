"""Concentration-gradient figure generator.

Takes a list of cuvette crop images plus their concentrations, lays them out
side by side (ascending concentration), and stamps a Times New Roman label on
each cell.  The result is saved as ``gradients/<run_id>/gradient.png`` under a
detect job directory, so it is permanently attached to the job record.

Reference style: rows of cuvettes with the concentration centred under each
one (see the user's ``0-400 浓度照片``).  Label placement can be switched to
the middle / above / bottom of each cell; the cell column is always exactly
centred so the whole strip stays aligned.

Panel geometry
--------------
Every panel comes from a different video, so the crops never share one
geometry: one video's crop is a tight full cuvette, another's has wide
margins, a third only boxes the liquid.  Rendering them at their natural
aspect produced a ragged strip (the reported "图大小不一样"), and scaling
each *panel* to a common cell still left one cuvette visibly smaller when
its crop had 11 % more margin ("150 比 50 矮一截").  ``align`` fixes that:

``cuvette`` (default)
    Whole-cuvette normalisation (``gradient_body``).  The glass body of
    every panel is located, then scaled so that it has the *same width*,
    the *same height* and its base on *one baseline*; every cell has the
    same size.  Heights are equalised with a vertical correction of at most
    10 %; a body that is still taller is cropped at the top, a body that is
    clearly shorter is padded and reported.
``liquid``
    Legacy content-level mode: the liquid column is the reference (same
    liquid width, liquid bottoms on one line).  Kept for comparison.
``fit``
    One cell for the whole strip (aspect = median panel aspect); every panel
    is scaled to fit inside it and centred on the background, so all panels
    are exactly the same size (the cuvette inside them may still differ).
``fill``
    Same uniform cell, but each panel is scaled to cover it and centre-cropped
    (no letterbox, no distortion; trims the edges).
``none``
    Legacy behaviour: equal height, width follows each image's aspect.

Detection is deliberately NOT used here: the model is trained on frames, and
measured on real panels it finds nothing inside a tight crop (0/11) while the
TTA rescue returns junk wide boxes.  Panels that only contain the liquid are
fixed upstream instead, by re-cropping them from the original frame (see
``batch_gradient.detect_and_crop_full``).
"""
import base64
import hashlib
import io
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover - PIL is a hard dependency
    Image = ImageDraw = ImageFont = None  # type: ignore

try:
    import numpy as np
except Exception:  # pragma: no cover - numpy is a hard dependency
    np = None  # type: ignore

try:
    from .gradient_body import (body_cell, liquid_surface_row, measure_body,
                                plan_geometry, reference_ratio, resolve_box,
                                source_background)
except ImportError:  # pragma: no cover - direct module import
    from gradient_body import (body_cell, liquid_surface_row, measure_body,
                               plan_geometry, reference_ratio, resolve_box,
                               source_background)

LABEL_POSITIONS = ('below', 'above', 'middle')
BACKGROUNDS = ('white', 'black')

#: ``cuvette``  content-level: every cuvette the same width, bottoms on one
#:              line (default).  ``fit`` / ``fill`` normalise the *panel*
#:              geometry only; ``none`` keeps the raw aspect.
ALIGN_MODES = ('cuvette', 'liquid', 'fit', 'fill', 'none')

#: Liquid segmentation thresholds (RGB).  The cuvette body is dark glass; the
#: liquid is the one warm, bright region (yellow -> orange, R > B).  The blue
#: glow under the cuvette fails ``R - B``, dark glass fails ``R > bright``.
LIQUID_WARM = 40          # R - B
LIQUID_BRIGHT = 90        # R
LIQUID_MIN_HEIGHT = 0.15  # of image height, below this it is not a cuvette
LIQUID_MIN_WIDTH = 0.20   # of image width
#: ``warm``    : yellow/orange dyes on the dark stand (default; the blue glow
#:               under the cuvette is rejected by ``R - B``).
#: ``saturated``: any saturated bright colour (methylene blue, green dyes...).
#:               The glow is rejected by its width, not its hue.
LIQUID_MODES = ('warm', 'saturated')
#: A panel whose height per unit liquid width exceeds the batch median by
#: more than this factor is an outlier (a full frame among crops): it loses
#: its own top margin instead of shrinking every other cuvette.
CONTENT_RATIO_CAP = 1.2

# User-facing names for the three label placements.
POSITION_LABELS = {
    'below': '比色皿下方空白处',
    'above': '溶液上方比色皿空白处',
    'middle': '溶液颜色区域居中',
}

_FONT_CANDIDATES = (
    r'C:\Windows\Fonts\times.ttf',        # Times New Roman (regular)
    r'C:\Windows\Fonts\timesbd.ttf',      # Times New Roman (bold)
    r'C:\Windows\Fonts\arial.ttf',        # fallback sans
)



def find_times_font() -> Optional[str]:
    """Locate a Times New Roman font on this Windows machine."""
    for path in _FONT_CANDIDATES:
        if os.path.isfile(path):
            return path
    return None


def _load_font(path: Optional[str], size: int) -> Any:
    if path and ImageFont is not None:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            pass
    try:
        return ImageFont.load_default()
    except Exception:
        return None


def _clean_name(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|\r\n]+', '_', text).strip('_') or 'item'


def _contain(image, cell_w: int, cell_h: int, bg_rgb):
    """Scale the whole image into the cell, centred on the background."""
    scale = min(cell_w / float(image.width), cell_h / float(image.height))
    nw = max(1, int(round(image.width * scale)))
    nh = max(1, int(round(image.height * scale)))
    small = image.resize((nw, nh), Image.LANCZOS)
    cell = Image.new('RGB', (cell_w, cell_h), bg_rgb)
    cell.paste(small, ((cell_w - nw) // 2, (cell_h - nh) // 2))
    return cell


def _cover(image, cell_w: int, cell_h: int):
    """Scale to cover the cell and centre-crop (no distortion, no letterbox)."""
    scale = max(cell_w / float(image.width), cell_h / float(image.height))
    nw = max(cell_w, int(round(image.width * scale)))
    nh = max(cell_h, int(round(image.height * scale)))
    big = image.resize((nw, nh), Image.LANCZOS)
    left = (nw - cell_w) // 2
    top = (nh - cell_h) // 2
    return big.crop((left, top, left + cell_w, top + cell_h))


def _median(values: List[float], default: float) -> float:
    vals = sorted(v for v in values if v and v > 0)
    if not vals:
        return default
    mid = len(vals) // 2
    if len(vals) % 2:
        return vals[mid]
    return (vals[mid - 1] + vals[mid]) / 2.0


def _longest_run(profile: np.ndarray, threshold: float,
                 max_gap: int = 4) -> Optional[Tuple[int, int]]:
    """Longest run of indices where ``profile >= threshold``.

    Runs separated by at most ``max_gap`` sub-threshold indices (the meniscus
    highlight, a dark reflection) are merged.  Returns ``(start, end)`` with
    ``end`` exclusive, or ``None``.
    """
    on = profile >= threshold
    best = None
    start = None
    gap = 0
    for i, flag in enumerate(on):
        if flag:
            if start is None:
                start = i
            gap = 0
            last = i
        elif start is not None:
            gap += 1
            if gap > max_gap:
                if best is None or (last + 1 - start) > (best[1] - best[0]):
                    best = (start, last + 1)
                start = None
                gap = 0
    if start is not None and (best is None or (len(on) - start) > (best[1] - best[0])):
        best = (start, len(on))
    return best


#: (path, mtime, size, mode, warm, bright) -> box or None.  The live preview
#: re-renders on every option change; the panels do not change in between.
_BBOX_CACHE: Dict[tuple, Any] = {}
_BBOX_CACHE_MAX = 512


def liquid_bbox(image, path: Optional[str] = None, *,
                warm: int = LIQUID_WARM, bright: int = LIQUID_BRIGHT,
                mode: str = 'warm') -> Optional[Tuple[int, int, int, int]]:
    """Bounding box ``(x1, y1, x2, y2)`` of the liquid column, or ``None``.

    Measured on the user's 11-video batch: every crop has the liquid 3-8 px
    above the crop bottom and 201-217 px wide, while the *crop* widths differ
    by 11 % (one detector box had more margin).  Normalising on the crop
    therefore makes that cuvette 11 % smaller; normalising on the liquid
    width does not.  Width is used rather than height because the liquid
    height depends on how full the cuvette is, the width does not.

    ``mode='warm'`` (default) keys on ``R - B > warm`` — the yellow/orange
    dyes on the dark stand.  ``mode='saturated'`` keys on colourfulness
    (``max - min > warm`` and ``max > bright``) so blue / green dyes work
    too; the blue glow under the cuvette passes that test, so rows wider
    than the liquid column are trimmed off the bottom of the run.
    """
    if np is None or image is None:
        return None
    if mode not in LIQUID_MODES:
        mode = 'warm'
    key = None
    if path:
        try:
            st = os.stat(path)
            key = (path, int(st.st_mtime), st.st_size, mode, warm, bright)
        except OSError:
            key = None
        if key is not None and key in _BBOX_CACHE:
            return _BBOX_CACHE[key]

    arr = np.asarray(image.convert('RGB'), dtype=np.int16)
    if mode == 'saturated':
        mx = arr.max(axis=2)
        mask = ((mx - arr.min(axis=2)) > warm) & (mx > bright)
    else:
        r, b = arr[..., 0], arr[..., 2]
        mask = ((r - b) > warm) & (r > bright)
    h, w = mask.shape
    if h == 0 or w == 0:
        return None

    # Rows: the liquid is a tall block, so its rows carry a large fraction
    # of the warm pixels.  35 % of the busiest row filters reflections.
    rows = mask.sum(axis=1)
    peak = int(rows.max())
    if peak < w * LIQUID_MIN_WIDTH:
        box = None
    else:
        yr = _longest_run(rows.astype(np.float32), peak * 0.35)
        box = None
        if yr is not None:
            if mode == 'saturated':
                # the glow under the cuvette is wider than the liquid column:
                # drop rows wider than 1.3x the column's typical width, then
                # the dark gap that separated the glow from the liquid
                width = rows[yr[0]:yr[1]]
                typical = float(np.median(width))
                y2 = yr[1]
                while y2 - yr[0] > 4 and width[y2 - 1 - yr[0]] > typical * 1.3:
                    y2 -= 1
                while y2 - yr[0] > 4 and width[y2 - 1 - yr[0]] < peak * 0.35:
                    y2 -= 1
                yr = (yr[0], y2)
            sub = mask[yr[0]:yr[1]]
            cols = sub.sum(axis=0)
            xr = _longest_run(cols.astype(np.float32), (yr[1] - yr[0]) * 0.5)
            if xr is not None:
                bw, bh = xr[1] - xr[0], yr[1] - yr[0]
                if bw >= w * LIQUID_MIN_WIDTH and bh >= h * LIQUID_MIN_HEIGHT:
                    box = (int(xr[0]), int(yr[0]), int(xr[1]), int(yr[1]))
    if key is not None:
        if len(_BBOX_CACHE) >= _BBOX_CACHE_MAX:
            _BBOX_CACHE.clear()
        _BBOX_CACHE[key] = box
    return box


def _content_cell(image, box, target_w: float, cell_w: int, cell_h: int,
                  pad_bottom: int, bg_rgb):
    """Scale so the liquid is ``target_w`` wide, bottom-align it, centre it.

    ``box`` is the liquid bbox in source pixels.  The scale is uniform, so
    the cuvette keeps its proportions; whatever falls outside the cell is
    background margin, never cuvette (``target_w`` is chosen so the tallest
    panel fits).
    """
    bw = max(1.0, box[2] - box[0])
    s = target_w / bw
    nw = max(1, int(round(image.width * s)))
    nh = max(1, int(round(image.height * s)))
    placed = image.resize((nw, nh), Image.LANCZOS)
    x = int(round(cell_w / 2.0 - (box[0] + bw / 2.0) * s))
    y = int(round(cell_h - pad_bottom - box[3] * s))
    cell = Image.new('RGB', (cell_w, cell_h), bg_rgb)
    cell.paste(placed, (x, y))
    return cell


def _render(items: List[Dict[str, Any]], *,
            label_position: str = 'below',
            font_size: int = 30,
            background: str = 'black',
            unit: str = 'μM',
            scale: int = 2,
            gap: int = 14,
            label_offset_x: int = 0,
            label_offset_y: int = 0,
            align: str = 'cuvette',
            cell_aspect: Optional[float] = None,
            liquid_mode: str = 'warm',
            surface_align: bool = True):
    """Compose the figure and return ``(canvas, meta)`` (nothing written)."""
    if Image is None:
        raise RuntimeError('Pillow 不可用，无法生成浓度梯度图')
    if len(items) < 2:
        raise RuntimeError('至少需要 2 个不同浓度的比色皿才能生成梯度图')
    if label_position not in LABEL_POSITIONS:
        label_position = 'below'
    if background not in BACKGROUNDS:
        background = 'black'
    if align not in ALIGN_MODES:
        align = 'cuvette'
    if liquid_mode not in LIQUID_MODES:
        liquid_mode = 'warm'
    scale = max(1, int(scale) or 1)
    font_size = max(8, int(font_size) or 30)
    unit = (unit or '').strip()
    gap = max(0, int(gap) if gap is not None else 14)
    off_x = int(label_offset_x or 0)
    off_y = int(label_offset_y or 0)

    font_path = find_times_font()
    font = _load_font(font_path, int(font_size * scale))
    bold_font = _load_font(
        font_path.replace('.ttf', 'bd.ttf') if font_path else None,
        int(font_size * scale))

    bg_rgb = (250, 250, 250) if background == 'white' else (17, 24, 39)
    text_rgb = (17, 24, 39) if background == 'white' else (255, 255, 255)

    cell_h = 400 * scale
    gap_px = gap * scale
    pad = 24 * scale

    # ---- load every panel in its final orientation --------------------
    panels: List[Dict[str, Any]] = []
    for it in items:
        try:
            im = Image.open(it['image_path']).convert('RGB')
        except Exception as exc:
            raise RuntimeError(f"无法读取裁剪图 {it.get('image_path')}：{exc}")
        # Per-cell rotation (cuvette may be tilted / sideways): rotate the
        # raw photo first so the cuvette stands upright.  ``auto`` mirrors
        # the YOLO behaviour (landscape -> CCW 90°, solution at the bottom).
        rot = str(it.get('rotate') or 'none').strip()
        if rot == 'auto':
            rot = '270' if im.size[0] > im.size[1] else 'none'
        if rot in ('90', '180', '270'):
            angle = {'90': 270, '180': 180, '270': 90}[rot]  # PIL CCW degrees
            im = im.rotate(angle, expand=True)
        if im.size[1] <= 0 or im.size[0] <= 0:
            continue
        panels.append({
            'img': im,
            'label': it.get('label') or '',
            'concentration': it.get('concentration'),
            'rotate': rot,
            'path': it.get('image_path'),
        })
    if len(panels) < 2:
        raise RuntimeError('至少需要 2 个有效比色皿图')

    # ---- one cell geometry for the whole strip ------------------------
    content_found = 0
    body_stretch = 0
    surface_aligned = 0
    surface_shift_max = 0.0
    surface_ratio_used = 0.0
    body_modes: List[str] = []
    if align == 'cuvette':
        # Whole-cuvette normalisation: the glass body is the reference, so
        # every panel shows the same width, the same height and one bottom
        # line.  (Earlier releases normalised on the liquid column, which
        # left the body a different size whenever the liquid filled it in a
        # different proportion.)
        # measure every tube, then correct the boxes that a crop cut at
        # its edge: the physical cuvette is identical in every photograph,
        # so a wrong aspect is a measurement error, not a different tube.
        measured = []
        for p in panels:
            liquid = liquid_bbox(p['img'], p.get('path'), mode=liquid_mode)
            p['liquid'] = liquid
            measured.append(measure_body(p['img'], p.get('path'), liquid=liquid,
                                         mode=liquid_mode))
        aspect_ref = reference_ratio(measured)
        if aspect_ref <= 0:
            aspect_ref = 3.55
        for p, m in zip(panels, measured):
            p['measure'] = m
            if m is None:
                p['box'] = (0, 0, p['img'].width, p['img'].height)
                p['estimated'] = True
                p['mode'] = 'padded'
            else:
                content_found += 1
                resolved = resolve_box(m, aspect_ref, p['img'].size)
                p['box'] = resolved['box']
                p['estimated'] = resolved['estimated']
                p['mode'] = resolved['mode']
        # Liquid level: every video was filled a little differently, and a
        # reader compares the surface line as much as the base line.  The
        # surface row is measured inside each resolved box and then put on the
        # batch median by a small vertical remap inside the tube (see
        # ``_warp_vertical``) -- colours and the glass outline stay as
        # photographed.
        surfaces = []
        for p in panels:
            p['surface'] = liquid_surface_row(p['img'], p['box'])
            h_box = max(1, p['box'][3] - p['box'][1])
            if p['surface'] is not None:
                surfaces.append((p['surface'] - p['box'][1]) / float(h_box))
        if surface_align and surfaces:
            surface_ratio_used = _median(surfaces, 0.70)
            surface_ratio_used = min(0.90, max(0.10, surface_ratio_used))
        else:
            surface_ratio_used = 0.0
        geo = plan_geometry([(p['box'][3] - p['box'][1])
                              / float(max(1, p['box'][2] - p['box'][0]))
                              for p in panels], cell_h)
        cell_w = geo['cell_w']
        panel_geometry = []
        cells = []
        for p in panels:
            info = {}
            cell, distortion = body_cell(
                p['img'], p['box'], geo['target_w'], geo['target_h'],
                cell_w, cell_h, geo['pad_bottom'], None, bg_rgb,
                surface=p.get('surface'),
                surface_ref=surface_ratio_used or None,
                info=info)
            shift = abs(float(info.get('surface_shift') or 0.0))
            if shift > 0.002:
                surface_aligned += 1
            surface_shift_max = max(surface_shift_max, shift)
            if distortion > 0.01:
                body_stretch += 1
            body_modes.append(p['mode'])
            panel_geometry.append({
                'label': p['label'],
                'tw': int(p['box'][2] - p['box'][0]),
                'th': int(p['box'][3] - p['box'][1]),
                'distortion': round(float(distortion), 3),
                'mode': p['mode'],
                'estimated': bool(p.get('estimated')),
                'surface': (round((p['surface'] - p['box'][1])
                                  / float(max(1, p['box'][3] - p['box'][1])), 3)
                            if p.get('surface') is not None else None),
                'surface_shift': float(info.get('surface_shift') or 0.0),
            })
            cells.append({'img': cell, 'label': p['label'],
                          'concentration': p['concentration']})
    elif align == 'liquid':
        # Legacy content-level mode: the liquid column is the reference.
        for p in panels:
            box = liquid_bbox(p['img'], p.get('path'), mode=liquid_mode)
            if box is None:
                box = (0, 0, p['img'].width, p['img'].height)
            else:
                content_found += 1
            p['box'] = box
        ratios = [p['img'].height / float(p['box'][2] - p['box'][0])
                  for p in panels]
        ratio_ref = min(max(ratios),
                        _median(ratios, max(ratios)) * CONTENT_RATIO_CAP)
        target_w = cell_h * 0.95 / max(ratio_ref, 1e-6)
        pad_bottom = max(4, int(round(cell_h * 0.02)))
        pad_x = max(8, int(round(target_w * 0.14)))
        cell_w = max(1, int(round(target_w)) + 2 * pad_x)
        cells = []
        for p in panels:
            cells.append({
                'img': _content_cell(p['img'], p['box'], target_w, cell_w,
                                     cell_h, pad_bottom, bg_rgb),
                'label': p['label'], 'concentration': p['concentration'],
            })
    elif align == 'none':
        cells = []
        for p in panels:
            im = p['img']
            tw = max(1, round(cell_h * im.width / im.height))
            cells.append({
                'img': im.resize((tw, cell_h), Image.LANCZOS),
                'label': p['label'], 'concentration': p['concentration'],
            })
        cell_w = None
    else:
        aspect = float(cell_aspect) if (cell_aspect and cell_aspect > 0) \
            else _median([p['img'].width / float(p['img'].height)
                          for p in panels], 0.45)
        # a cuvette panel is always taller than wide; clamp so one odd panel
        # cannot turn the strip into a row of wide empty cells
        aspect = min(1.0, max(0.2, aspect))
        cell_w = max(1, int(round(cell_h * aspect)))
        cells = []
        for p in panels:
            if align == 'fill':
                img = _cover(p['img'], cell_w, cell_h)
            else:
                img = _contain(p['img'], cell_w, cell_h, bg_rgb)
            cells.append({
                'img': img, 'label': p['label'],
                'concentration': p['concentration'],
            })

    # Label block height depends on placement.
    label_h = 0
    if label_position in ('below', 'above'):
        label_h = int(font_size * scale * 1.9)
    total_w = pad * 2 + sum(c['img'].width for c in cells) + gap_px * (len(cells) - 1)
    total_h = pad * 2 + cell_h + (label_h if label_position in ('below', 'above') else 0)

    canvas = Image.new('RGB', (total_w, total_h), bg_rgb)
    draw = ImageDraw.Draw(canvas)

    x = pad
    for c in cells:
        img = c['img']
        if label_position == 'above':
            y = pad + label_h
        else:
            y = pad
        canvas.paste(img, (x, y))
        cx = x + img.width // 2 + off_x * scale  # cell centre + drag offset

        text = c['label']
        if text:
            # Measure with the regular face; prefer bold for contrast.
            f = bold_font or font
            try:
                bbox = draw.textbbox((0, 0), text, font=f)
                tw = bbox[2] - bbox[0]
                th = bbox[3] - bbox[1]
            except Exception:
                tw, th = len(text) * font_size, font_size
            tx = cx - tw // 2

            if label_position == 'below':
                ty = pad + cell_h + (label_h - th) // 2 + off_y * scale
                draw.text((tx, ty), text, font=f, fill=text_rgb)
            elif label_position == 'above':
                ty = (label_h - th) // 2 + off_y * scale
                draw.text((tx, ty), text, font=f, fill=text_rgb)
            elif label_position == 'middle':
                ty = pad + (cell_h - th) // 2 + off_y * scale
                # readable on any cuvette colour: outline + soft backdrop
                draw.rounded_rectangle(
                    (tx - 10, ty - 4, tx + tw + 10, ty + th + 4),
                    radius=6, fill=(0, 0, 0, 120))
                draw.text((tx, ty), text, font=f, fill=(255, 255, 255),
                          stroke_width=2, stroke_fill=(0, 0, 0))
        x += img.width + gap_px

    meta = {
        'width': total_w,
        'height': total_h,
        'items': len(cells),
        'labels': [c['label'] for c in cells],
        'unit': unit,
        'label_position': label_position,
        'label_position_label': {
            'below': '比色皿下方空白处', 'above': '溶液上方比色皿空白处',
            'middle': '溶液颜色区域居中',
        }.get(label_position, label_position),
        'font_size': font_size,
        'background': background,
        'scale': scale,
        'gap': gap,
        'align': align,
        'cell_width': cell_w,
        'cell_height': cell_h,
        'content_aligned': content_found if align == 'cuvette' else 0,
        'body_aligned': content_found if align == 'cuvette' else 0,
        'body_cropped': body_modes.count('cropped') if align == 'cuvette' else 0,
        'body_padded': body_modes.count('padded') if align == 'cuvette' else 0,
        'body_stretched': body_stretch if align == 'cuvette' else 0,
        'body_estimated': sum(1 for p in panels if p.get('estimated')) if align == 'cuvette' else 0,
        'surface_aligned': surface_aligned if align == 'cuvette' else 0,
        'surface_ratio': round(float(surface_ratio_used), 3),
        'surface_shift_max': round(float(surface_shift_max), 3),
        'body_max_distortion': (round(max((g['distortion'] for g in panel_geometry), default=0.0), 3)
                                if align == 'cuvette' else 0.0),
        'panel_geometry': panel_geometry if align == 'cuvette' else [],
        'content_fallback': (len(cells) - content_found) if align == 'cuvette' else 0,
        'liquid_mode': liquid_mode if align == 'cuvette' else None,
        'label_offset_x': off_x,
        'label_offset_y': off_y,
        'font': os.path.basename(font_path) if font_path else 'default',
    }
    return canvas, meta


def preview_gradient(items: List[Dict[str, Any]], *, max_width: int = 1400,
                     **options) -> Dict[str, Any]:
    """Render a preview without writing anything to disk.

    Returns the same metadata as :func:`build_gradient` plus ``url`` holding
    a ``data:image/png;base64,...`` string, so the browser can show it
    immediately and no temporary files need cleaning up.
    """
    options.setdefault('scale', 1)
    canvas, meta = _render(items, **options)
    if max_width and canvas.width > max_width:
        ratio = max_width / float(canvas.width)
        canvas = canvas.resize(
            (int(max_width), max(1, int(round(canvas.height * ratio)))),
            Image.LANCZOS)
    buf = io.BytesIO()
    canvas.save(buf, 'PNG')
    data = buf.getvalue()
    meta['url'] = 'data:image/png;base64,' + base64.b64encode(data).decode('ascii')
    meta['bytes'] = len(data)
    meta['preview'] = True
    return meta


def build_gradient(
        items: List[Dict[str, Any]],
        dest_dir: str, *,
        label_position: str = 'below',
        font_size: int = 30,
        background: str = 'black',
        unit: str = 'μM',
        scale: int = 2,
        gap: int = 14,
        label_offset_x: int = 0,
        label_offset_y: int = 0,
        align: str = 'cuvette',
        cell_aspect: Optional[float] = None,
        liquid_mode: str = 'warm',
        surface_align: bool = True,
) -> Dict[str, Any]:
    """Render and save the gradient figure.

    ``items``: ``[{image_path, label(str, e.g. "10 μM"), concentration(float)}]``
    sorted by the caller (ascending).

    ``gap``: horizontal spacing between cuvette cells (base pixels,
    multiplied by ``scale``).  ``label_offset_x/y`` shift every label by an
    extra delta (base pixels, multiplied by ``scale``; x is added after the
    per-cell centring, y on top of the position formula) — used by the UI
    drag-to-place preview.  ``align`` / ``cell_aspect`` control panel geometry
    (see the module docstring).

    Returns metadata for the job record:
    ``{run_id, url, width, height, items, unit, label_position, font_size,
       background, scale, created_at}``
    """
    canvas, meta = _render(
        items, label_position=label_position, font_size=font_size,
        background=background, unit=unit, scale=scale, gap=gap,
        label_offset_x=label_offset_x, label_offset_y=label_offset_y,
        align=align, cell_aspect=cell_aspect, liquid_mode=liquid_mode,
        surface_align=surface_align)

    os.makedirs(dest_dir, exist_ok=True)
    run_id = hashlib.md5(
        f'{time.time()}|{len(items)}|{json.dumps(meta["labels"])}'
        .encode('utf-8')).hexdigest()[:12]
    out = os.path.join(dest_dir, run_id, 'gradient.png')
    os.makedirs(os.path.dirname(out), exist_ok=True)
    canvas.save(out, 'PNG')

    meta.update({
        'run_id': run_id,
        'url': f'gradients/{run_id}/gradient.png',
        'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
    })
    with open(os.path.join(dest_dir, run_id, 'meta.json'), 'w',
              encoding='utf-8') as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
    return meta
