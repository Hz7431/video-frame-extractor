"""Gradient panel geometry: uniform cells, fill/fit modes, live preview.

The renderer normalises panel geometry **purely arithmetically** -- the
detector is never run on a tightly cropped panel (the model was trained on
full frames, so a crop is out of domain and returned garbage wide boxes).
Panels that were cropped too tight upstream are re-cropped in
``app/routes/gradient.py`` (``_align_body_panels``) instead.
"""
import base64
import io
import os

import numpy as np
import pytest
from PIL import Image

from app.services import gradient as G


def _panel(path, size, box=None, fill=(20, 20, 20), bright=(220, 200, 60)):
    """Dark panel with an optional bright cuvette rectangle."""
    img = Image.new('RGB', size, fill)
    if box:
        img.paste(Image.new('RGB', (box[2] - box[0], box[3] - box[1]), bright),
                  (box[0], box[1]))
    img.save(path)
    return str(path)


def _items(tmp_path, sizes, boxes=None):
    out = []
    for i, (w, h) in enumerate(sizes):
        box = (boxes or {}).get(w)
        path = _panel(tmp_path / f'p{i}.jpg', (w, h), box)
        out.append({'image_path': path, 'concentration': float(i * 10),
                    'label': f'{i * 10}', 'rotate': 'none'})
    return out


def test_panels_get_identical_cell_geometry(tmp_path):
    """Different source aspects must still produce identical cells."""
    sizes = [(200, 400), (400, 400), (300, 600)]
    items = _items(tmp_path, sizes)
    canvas, meta = G._render(items, align='fit', scale=1)
    assert meta['cell_width'] and meta['cell_height'] == 400
    expected = meta['cell_width'] * len(items)
    assert meta['width'] == pytest.approx(expected + 2 * 24 + 14 * (len(items) - 1),
                                          abs=2)


def test_cell_aspect_follows_the_batch_median(tmp_path):
    """A single odd panel must not change the cell shape for everyone."""
    items = _items(tmp_path, [(200, 400), (200, 400), (200, 400), (900, 400)])
    _canvas, meta = G._render(items, align='fit', scale=1)
    assert meta['cell_width'] == round(400 * 0.5)     # median aspect, not 0.6


def test_cell_aspect_is_clamped_to_a_cuvette_shape(tmp_path):
    """Even with only landscape panels the cells stay portrait-ish."""
    items = _items(tmp_path, [(600, 200), (600, 200)])
    _canvas, meta = G._render(items, align='fit', scale=1)
    assert meta['cell_width'] <= 400                   # aspect <= 1.0


def test_explicit_cell_aspect_wins(tmp_path):
    items = _items(tmp_path, [(200, 400), (300, 400)])
    _canvas, meta = G._render(items, align='fit', cell_aspect=0.25, scale=1)
    assert meta['cell_width'] == 100


def test_fit_keeps_the_whole_panel_visible(tmp_path):
    """contain: nothing is cropped, a wide panel is letterboxed instead."""
    items = _items(tmp_path, [(200, 400), (400, 400)],
                   boxes={200: (0, 0, 200, 400), 400: (0, 0, 400, 400)})
    canvas, meta = G._render(items, align='fit', scale=1)
    arr = np.asarray(canvas)
    cell_w, cell_h = meta['cell_width'], meta['cell_height']
    x0 = 24 + (cell_w + 14)                       # second panel, wide source
    cell = arr[24:24 + cell_h, x0:x0 + cell_w]
    bright = np.nonzero(cell.max(axis=2) > 120)
    height = bright[0].max() - bright[0].min() + 1
    assert 0 < height < cell_h                     # letterboxed vertically
    assert cell[0].max() < 120                     # top row is background
    assert cell[-1].max() < 120                    # bottom row is background


def test_fill_covers_the_cell_without_letterbox(tmp_path):
    items = _items(tmp_path, [(200, 400), (400, 400)],
                   boxes={200: (0, 0, 200, 400), 400: (0, 0, 400, 400)})
    canvas, meta = G._render(items, align='fill', scale=1)
    arr = np.asarray(canvas)
    cell_w, cell_h = meta['cell_width'], meta['cell_height']
    for i in range(2):
        x0 = 24 + i * (cell_w + 14)
        cell = arr[24:24 + cell_h, x0:x0 + cell_w]
        assert (cell.max(axis=2) > 120).any()     # every cell shows the cuvette
        assert cell[:, 0].max() > 120 or cell[:, -1].max() > 120


def test_unknown_align_mode_falls_back_to_cuvette(tmp_path):
    items = _items(tmp_path, [(200, 400), (400, 400)])
    _canvas, meta = G._render(items, align='bogus', scale=1)
    assert meta['align'] == 'cuvette'


def test_cuvette_is_the_default_mode(tmp_path):
    items = _items(tmp_path, [(200, 400), (400, 400)])
    _canvas, meta = G._render(items, scale=1)
    assert meta['align'] == 'cuvette'
    meta2 = G.preview_gradient(items, scale=1)
    assert meta2['align'] == 'cuvette'


# ---- content-level alignment: same cuvette width, bottoms on one line ----

WARM = (220, 200, 60)       # R - B = 160 > 40, R = 220 > 90  -> "liquid"


def _liquid_panel(path, size, liquid, speck=None):
    """Dark panel with a warm liquid rectangle ``liquid=(x1, y1, x2, y2)``.

    ``speck`` adds a small warm reflection somewhere else (must be ignored).
    """
    img = Image.new('RGB', size, (12, 12, 14))
    img.paste(Image.new('RGB', (liquid[2] - liquid[0], liquid[3] - liquid[1]),
                        WARM), (liquid[0], liquid[1]))
    if speck:
        img.paste(Image.new('RGB', (8, 8), WARM), speck)
    img.save(path)
    return str(path)


def _measure_liquid(canvas, meta, i):
    """Width and bottom row of the warm liquid inside cell ``i``."""
    arr = np.asarray(canvas.convert('RGB'), dtype=np.int16)
    r, b = arr[..., 0], arr[..., 2]
    mask = ((r - b) > G.LIQUID_WARM) & (r > G.LIQUID_BRIGHT)
    x0 = 24 + i * (meta['cell_width'] + 14)
    sub = mask[:, x0:x0 + meta['cell_width']]
    cols = np.nonzero(sub.sum(axis=0) > 0)[0]
    rows = np.nonzero(sub.sum(axis=1) > 0)[0]
    return int(cols.max() - cols.min() + 1), int(rows.max())


def test_cuvette_mode_equalises_width_and_bottom_regardless_of_margin(tmp_path):
    """Same liquid, different margins (one crop 15 % wider): the rendered
    cuvettes must have the same width and the same bottom line."""
    specs = [                                   # panel size, liquid box
        ((200, 760), (20, 300, 180, 750)),      # tight crop, liquid 160 wide
        ((230, 760), (35, 300, 195, 750)),      # wide margins, same liquid
        ((200, 600), (20, 200, 180, 590)),      # shorter crop, same liquid
        ((200, 760), (20, 250, 180, 745)),      # a little less full
    ]
    items = []
    for i, (size, liquid) in enumerate(specs):
        p = _liquid_panel(tmp_path / f'liq{i}.png', size, liquid)
        items.append({'image_path': p, 'concentration': float(i),
                      'label': str(i), 'rotate': 'none'})
    canvas, meta = G._render(items, align='cuvette', scale=1)
    assert meta['content_aligned'] == 4 and meta['content_fallback'] == 0
    widths, bottoms = zip(*(_measure_liquid(canvas, meta, i) for i in range(4)))
    assert max(widths) - min(widths) <= 2, widths
    assert max(bottoms) - min(bottoms) <= 1, bottoms
    # the baseline sits just above the cell bottom, not on the canvas edge
    assert 24 + meta['cell_height'] - 12 <= bottoms[0] < 24 + meta['cell_height']


def test_cuvette_mode_fits_the_tallest_panel(tmp_path):
    """Nothing is cropped at the top: the tallest panel still ends below
    the cell top."""
    specs = [((200, 760), (20, 10, 180, 750)), ((200, 500), (20, 10, 180, 490))]
    items = []
    for i, (size, liquid) in enumerate(specs):
        p = _liquid_panel(tmp_path / f't{i}.png', size, liquid)
        items.append({'image_path': p, 'concentration': float(i),
                      'label': str(i), 'rotate': 'none'})
    canvas, meta = G._render(items, align='cuvette', scale=1)
    arr = np.asarray(canvas)
    cell_top = 24
    for i in range(2):
        x0 = 24 + i * (meta['cell_width'] + 14)
        cell = arr[cell_top:cell_top + meta['cell_height'], x0:x0 + meta['cell_width']]
        assert cell[0].max() < 60                 # first row is background
        assert cell[-1].max() < 60                # last row is background


def test_cuvette_mode_ignores_small_warm_reflections(tmp_path):
    p = _liquid_panel(tmp_path / 'a.png', (200, 760), (20, 300, 180, 750),
                      speck=(130, 40))
    q = _liquid_panel(tmp_path / 'b.png', (200, 760), (20, 300, 180, 750))
    items = [{'image_path': p, 'concentration': 0.0, 'label': 'a', 'rotate': 'none'},
             {'image_path': q, 'concentration': 1.0, 'label': 'b', 'rotate': 'none'}]
    canvas, meta = G._render(items, align='cuvette', scale=1)
    assert meta['content_aligned'] == 2
    w0, b0 = _measure_liquid(canvas, meta, 0)
    w1, b1 = _measure_liquid(canvas, meta, 1)
    assert w0 == pytest.approx(w1, abs=1) and b0 == pytest.approx(b1, abs=1)


def test_cuvette_mode_falls_back_to_whole_panel_without_liquid(tmp_path):
    """A colourless sample (no warm pixels) is still scaled and aligned."""
    plain = _panel(tmp_path / 'plain.png', (200, 760), None)
    liquid = _liquid_panel(tmp_path / 'liq.png', (200, 760), (20, 300, 220, 750))
    items = [{'image_path': plain, 'concentration': 0.0, 'label': 'a', 'rotate': 'none'},
             {'image_path': liquid, 'concentration': 1.0, 'label': 'b', 'rotate': 'none'}]
    canvas, meta = G._render(items, align='cuvette', scale=1)
    assert meta['content_aligned'] == 1 and meta['content_fallback'] == 1
    assert canvas.size[0] == meta['width']


def test_liquid_bbox_locates_the_column(tmp_path):
    p = _liquid_panel(tmp_path / 'c.png', (300, 800), (50, 120, 250, 780))
    box = G.liquid_bbox(Image.open(p))
    assert box is not None
    assert box[0] == pytest.approx(50, abs=2) and box[2] == pytest.approx(250, abs=2)
    assert box[1] == pytest.approx(120, abs=3) and box[3] == pytest.approx(780, abs=3)


def test_liquid_bbox_rejects_a_dark_or_cold_panel(tmp_path):
    dark = _panel(tmp_path / 'd.png', (200, 760), None)
    assert G.liquid_bbox(Image.open(dark)) is None
    cold = _panel(tmp_path / 'k.png', (200, 760), None, bright=(60, 60, 200))
    assert G.liquid_bbox(Image.open(cold)) is None


def _blue_panel(path, size=(200, 760), liquid=(40, 300, 160, 750), glow=True):
    """Methylene-blue style sample: cold liquid, plus the cold glow under it.

    The glow is 190 px wide (the liquid only 120) and 4 px below it.
    """
    img = Image.new('RGB', size, (12, 12, 14))
    img.paste(Image.new('RGB', (liquid[2] - liquid[0], liquid[3] - liquid[1]),
                        (40, 90, 220)), (liquid[0], liquid[1]))
    if glow:                                   # wider than the cuvette, 6 px
        img.paste(Image.new('RGB', (190, 6), (30, 70, 200)), (5, liquid[3] + 4))
    img.save(path)
    return str(path)


def test_saturated_mode_handles_a_cold_dye_and_trims_the_glow(tmp_path):
    p = _blue_panel(tmp_path / 'blue.png')
    # the warm rule is hue-specific: a blue sample is "no liquid" to it
    assert G.liquid_bbox(Image.open(p)) is None
    box = G.liquid_bbox(Image.open(p), mode='saturated')
    assert box is not None
    assert box[0] == pytest.approx(40, abs=2) and box[2] == pytest.approx(160, abs=2)
    # the glow (4 px below the liquid, wider) is not part of the column
    assert box[3] == pytest.approx(750, abs=3)


def test_cuvette_mode_with_saturated_liquid_mode(tmp_path):
    items = []
    for i in range(2):
        p = _blue_panel(tmp_path / f'b{i}.png',
                        liquid=(40 + i * 15, 300, 160 + i * 15, 750))
        items.append({'image_path': p, 'concentration': float(i),
                      'label': str(i), 'rotate': 'none'})
    canvas, meta = G._render(items, align='cuvette', liquid_mode='saturated',
                             scale=1)
    assert meta['content_aligned'] == 2 and meta['liquid_mode'] == 'saturated'
    arr = np.asarray(canvas.convert('RGB'), dtype=np.int16)
    b = arr[..., 2]
    mask = b > 180
    bottoms = []
    for i in range(2):
        x0 = 24 + i * (meta['cell_width'] + 14)
        rows = np.nonzero(mask[:, x0:x0 + meta['cell_width']].sum(axis=1) > 0)[0]
        bottoms.append(int(rows.max()))
    assert bottoms[0] == pytest.approx(bottoms[1], abs=1)
    # unknown mode values are coerced, never crash
    _c, m2 = G._render(items, align='cuvette', liquid_mode='bogus', scale=1)
    assert m2['liquid_mode'] == 'warm'


def test_one_outlier_panel_does_not_shrink_the_whole_strip(tmp_path):
    """A 2x taller crop (per unit liquid width) loses its own top margin
    instead of halving every cuvette."""
    specs = [((200, 760), (20, 300, 180, 750))] * 3 + [((200, 1500), (20, 1100, 180, 1490))]
    items = []
    for i, (size, liquid) in enumerate(specs):
        p = _liquid_panel(tmp_path / f'o{i}.png', size, liquid)
        items.append({'image_path': p, 'concentration': float(i),
                      'label': str(i), 'rotate': 'none'})
    canvas, meta = G._render(items, align='cuvette', scale=1)
    w_out, _ = _measure_liquid(canvas, meta, 0)
    # the three normal panels keep most of the size they would have alone
    # (without the cap the outlier would set the scale: 50 %)
    normal = items[:3]
    _c, m_ref = G._render(normal, align='cuvette', scale=1)
    w_ref, _ = _measure_liquid(_c, m_ref, 0)
    assert w_out >= w_ref * 0.8
    # and every bottom is still on one line, outlier included
    bottoms = [_measure_liquid(canvas, meta, i)[1] for i in range(4)]
    assert max(bottoms) - min(bottoms) <= 1


def test_legacy_mode_keeps_variable_widths(tmp_path):
    items = _items(tmp_path, [(200, 400), (400, 400)])
    _canvas, meta = G._render(items, align='none', scale=1)
    assert meta['align'] == 'none'
    assert meta['cell_width'] is None


def test_every_panel_is_the_same_cell_size(tmp_path):
    """No ragged strip: every panel lands on the same cell geometry."""
    items = _items(tmp_path, [(200, 400), (600, 400), (214, 443), (215, 760)],
                   boxes={200: (0, 0, 200, 400), 600: (0, 0, 600, 400)})
    canvas, meta = G._render(items, align='fit', scale=1)
    assert meta['width'] == 4 * meta['cell_width'] + 2 * 24 + 3 * 14


def test_preview_returns_a_data_url_and_writes_nothing(tmp_path):
    items = _items(tmp_path, [(200, 400), (300, 400)])
    dest = tmp_path / 'out'
    meta = G.preview_gradient(items, align='fit', scale=1)
    assert meta['preview'] is True
    assert meta['url'].startswith('data:image/png;base64,')
    raw = base64.b64decode(meta['url'].split(',', 1)[1])
    assert Image.open(io.BytesIO(raw)).size == (meta['width'], meta['height'])
    assert not dest.exists()          # nothing written


def test_preview_is_capped_to_max_width(tmp_path):
    items = _items(tmp_path, [(200, 400)] * 12)
    meta = G.preview_gradient(items, align='fit', scale=1, max_width=600)
    raw = base64.b64decode(meta['url'].split(',', 1)[1])
    assert Image.open(io.BytesIO(raw)).size[0] == 600


def test_build_gradient_still_saves_and_reports_alignment(tmp_path):
    items = _items(tmp_path, [(200, 400), (300, 400)])
    dest = tmp_path / 'out'
    meta = G.build_gradient(items, str(dest), align='fit', scale=1)
    assert os.path.isfile(os.path.join(dest, meta['run_id'], 'gradient.png'))
    assert meta['align'] == 'fit'
    assert meta['cell_width']


def test_renderer_never_touches_a_detector(tmp_path):
    """A detector argument must not exist -- detection happens upstream."""
    import inspect
    assert 'detector' not in inspect.signature(G._render).parameters
    items = _items(tmp_path, [(200, 400), (300, 400)])
    _canvas, meta = G._render(items, align='fit', scale=1)
    assert meta['align'] == 'fit'


def test_contain_and_cover_helpers_are_exact():
    src = Image.new('RGB', (100, 200), (10, 10, 10))
    out = G._contain(src, 100, 200, (0, 0, 0))
    assert out.size == (100, 200)
    out = G._cover(src, 200, 200)
    assert out.size == (200, 200)
