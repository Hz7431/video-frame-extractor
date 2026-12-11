"""Whole-cuvette alignment: every panel shows a cuvette of the same size.

The renderer normalises the *glass body* of each cuvette -- not just the
liquid column -- so all panels end up with the same body width, the same
body height and their bottoms on one line.  Panels whose stored crop stops
below the rim are swapped for a complete crop of the same video before the
figure is rendered.
"""
import os
import types

import numpy as np
import pytest
from PIL import Image

from app.services import batch_gradient as bg
from app.services import gradient as G

BG = (12, 12, 14)
GLASS = (70, 70, 78)
WARM = (220, 200, 60)
MARGIN = 24          # canvas margin used by the renderer
GAP = 14             # gap between two cells


def _cuvette(path, size, body, liquid=None):
    """Dark panel with a visible glass body and an optional warm liquid."""
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    img = Image.new('RGB', size, BG)
    img.paste(Image.new('RGB', (body[2] - body[0], body[3] - body[1]), GLASS),
              (body[0], body[1]))
    if liquid:
        img.paste(Image.new('RGB', (liquid[2] - liquid[0],
                                    liquid[3] - liquid[1]), WARM),
                  (liquid[0], liquid[1]))
    img.save(path)
    return str(path)


def _items(paths):
    return [{'image_path': p, 'concentration': float(i), 'label': str(i),
             'rotate': 'none'} for i, p in enumerate(paths)]


def _measure_body(canvas, meta, i):
    """(width, height, bottom row) of the cuvette body inside cell ``i``."""
    arr = np.asarray(canvas.convert('RGB'), dtype=np.int16)
    x0 = MARGIN + i * (meta['cell_width'] + GAP)
    sub = arr[MARGIN:MARGIN + meta['cell_height'],
              x0:x0 + meta['cell_width']]
    mask = sub.max(axis=2) > 40          # glass and liquid beat the dark cell
    cols = np.nonzero(mask.sum(axis=0) > 0)[0]
    rows = np.nonzero(mask.sum(axis=1) > 0)[0]
    return (int(cols.max() - cols.min() + 1),
            int(rows.max() - rows.min() + 1),
            int(rows.max()) + MARGIN)


# --------------------------------------------------------------------------
# renderer
# --------------------------------------------------------------------------

def test_every_cuvette_is_rendered_the_same_size(tmp_path):
    """Different source bodies -> identical width, height and bottom line."""
    specs = [
        ((240, 780), (20, 20, 220, 760), (30, 400, 210, 755)),   # whole cuvette
        ((240, 780), (20, 20, 220, 760), (30, 300, 210, 755)),   # fuller sample
        ((260, 780), (30, 60, 230, 760), (40, 420, 220, 755)),   # more margin
        ((240, 520), (20, 0, 220, 500), (30, 200, 210, 495)),    # rim cut off
    ]
    paths = [_cuvette(tmp_path / f'c{i}.png', *spec)
             for i, spec in enumerate(specs)]
    canvas, meta = G._render(_items(paths), align='cuvette', scale=1)

    assert meta['body_aligned'] == 4 and meta['content_fallback'] == 0
    # the rim-cut panel (last) is reported and still lands on the common size
    assert meta['body_cropped'] + meta['body_padded'] == 1
    widths, heights, bottoms = zip(
        *(_measure_body(canvas, meta, i) for i in range(4)))
    assert max(widths) - min(widths) <= 2, widths
    assert max(heights) - min(heights) <= 2, heights
    assert max(bottoms) - min(bottoms) <= 1, bottoms


def test_the_tallest_cuvette_is_cropped_not_padded(tmp_path):
    """A much taller body is reported as trimmed; the others keep their size."""
    tall = _cuvette(tmp_path / 'tall.png', (240, 1100), (20, 20, 220, 1080),
                    (30, 700, 210, 1075))
    normal = [_cuvette(tmp_path / f'short{i}.png', (240, 780),
                       (20, 20, 220, 760), (30, 400 + i * 30, 210, 755))
              for i in range(3)]
    canvas, meta = G._render(_items([tall] + normal), align='cuvette', scale=1)
    assert meta['body_cropped'] == 1 and meta['content_fallback'] == 0
    sizes = [_measure_body(canvas, meta, i) for i in range(4)]
    widths = [s[0] for s in sizes]
    heights = [s[1] for s in sizes]
    bottoms = [s[2] for s in sizes]
    assert max(widths) - min(widths) <= 2, widths
    assert max(heights) - min(heights) <= 2, heights
    assert max(bottoms) - min(bottoms) <= 1, bottoms
    # the cell still has background above and below the body
    arr = np.asarray(canvas.convert('RGB'))
    x0 = MARGIN
    cell = arr[MARGIN:MARGIN + meta['cell_height'], x0:x0 + meta['cell_width']]
    assert cell[0].max() < 60 and cell[-1].max() < 60


def test_liquid_mode_is_still_available(tmp_path):
    """``align='liquid'`` keeps the old liquid-column behaviour."""
    paths = [_cuvette(tmp_path / f'l{i}.png', (240, 780), (20, 20, 220, 760),
                      (30, 400 + i * 40, 210, 755)) for i in range(2)]
    _canvas, meta = G._render(_items(paths), align='liquid', scale=1)
    assert meta['align'] == 'liquid'
    assert meta['body_aligned'] == 0


# --------------------------------------------------------------------------
# crop selection
# --------------------------------------------------------------------------

def _settings(tmp_path):
    return types.SimpleNamespace(frame_folder=str(tmp_path))


def _task(task_id='t1', crops=()):
    return {'task_id': task_id,
            'result': {'crops': {'files': list(crops)},
                       'frames': {'files': []}}}


@pytest.fixture(autouse=True)
def _clear_caches():
    bg._BODY_CAND_CACHE.clear()
    yield
    bg._BODY_CAND_CACHE.clear()


def test_body_candidates_flag_a_cut_crop(tmp_path):
    settings = _settings(tmp_path)
    _cuvette(bg.crop_path(settings, 't1', 'cut.jpg'), (240, 520),
             (20, 0, 220, 500), (30, 200, 210, 495))
    _cuvette(bg.crop_path(settings, 't1', 'full.jpg'), (240, 780),
             (20, 20, 220, 760), (30, 400, 210, 755))
    task = _task(crops=['cut.jpg', 'full.jpg'])

    cands = {c['name']: c for c in bg.body_candidates(task, settings)}
    assert cands['cut.jpg']['cut'] is True
    assert cands['full.jpg']['cut'] is False
    assert cands['full.jpg']['aspect'] > cands['cut.jpg']['aspect']


def test_best_body_crop_prefers_a_complete_cuvette(tmp_path):
    settings = _settings(tmp_path)
    _cuvette(bg.crop_path(settings, 't1', 'cut.jpg'), (240, 520),
             (20, 0, 220, 500), (30, 200, 210, 495))
    _cuvette(bg.crop_path(settings, 't1', 'full.jpg'), (240, 780),
             (20, 20, 220, 760), (30, 400, 210, 755))
    task = _task(crops=['cut.jpg', 'full.jpg'])

    rep = bg.best_body_crop(task, settings, reference_aspect=3.7)
    assert rep is not None and rep['name'] == 'full.jpg'
    assert rep['kind'] == 'crop'


def test_best_body_crop_follows_the_reference_aspect(tmp_path):
    """Two complete crops: the one closest to the batch reference wins."""
    settings = _settings(tmp_path)
    _cuvette(bg.crop_path(settings, 't1', 'wide.jpg'), (300, 780),
             (20, 20, 280, 760), (40, 400, 260, 755))
    _cuvette(bg.crop_path(settings, 't1', 'slim.jpg'), (240, 780),
             (20, 20, 220, 760), (30, 400, 210, 755))
    task = _task(crops=['wide.jpg', 'slim.jpg'])

    slim = bg.best_body_crop(task, settings, reference_aspect=3.7)
    wide = bg.best_body_crop(task, settings, reference_aspect=2.6)
    assert slim['name'] == 'slim.jpg'
    assert wide['name'] == 'wide.jpg'


def test_body_candidates_are_cached(tmp_path):
    settings = _settings(tmp_path)
    _cuvette(bg.crop_path(settings, 't1', 'full.jpg'), (240, 780),
             (20, 20, 220, 760), (30, 400, 210, 755))
    task = _task(crops=['full.jpg'])

    first = bg.body_candidates(task, settings)
    second = bg.body_candidates(task, settings)
    assert first and first is second


def test_body_candidates_skip_unreadable_crops(tmp_path):
    settings = _settings(tmp_path)
    _cuvette(bg.crop_path(settings, 't1', 'full.jpg'), (240, 780),
             (20, 20, 220, 760), (30, 400, 210, 755))
    task = _task(crops=['missing.jpg', 'full.jpg'])

    cands = bg.body_candidates(task, settings)
    assert [c['name'] for c in cands] == ['full.jpg']
    assert bg.best_body_crop(task, settings)['name'] == 'full.jpg'


def test_best_body_crop_without_candidates_is_none(tmp_path):
    settings = _settings(tmp_path)
    assert bg.best_body_crop(_task(crops=[]), settings) is None


# --------------------------------------------------------------------------
# route glue
# --------------------------------------------------------------------------

class _Manager:
    def __init__(self, tasks):
        self._tasks = {t['task_id']: t for t in tasks}

    def get_task(self, task_id, user_id=None):
        return self._tasks.get(task_id)


class _Ext:
    def __init__(self, settings, tasks):
        self.settings = settings
        self.task_manager = _Manager(tasks)


def test_route_swaps_a_cut_crop_for_a_complete_one(tmp_path, monkeypatch):
    from app.routes import gradient as route

    settings = _settings(tmp_path)
    full = _cuvette(bg.crop_path(settings, 't1', 'a-full.jpg'), (240, 780),
                    (20, 20, 220, 760), (30, 400, 210, 755))
    cut = _cuvette(bg.crop_path(settings, 't1', 'b-cut.jpg'), (240, 520),
                   (20, 0, 220, 500), (30, 200, 210, 495))
    other = _cuvette(bg.crop_path(settings, 't2', 'a-full.jpg'), (240, 780),
                     (20, 20, 220, 760), (30, 300, 210, 755))
    tasks = [_task('t1', crops=['a-full.jpg', 'b-cut.jpg']),
             _task('t2', crops=['a-full.jpg'])]
    items = [
        {'image_path': cut, 'concentration': 5.0, 'label': '5', 'rotate': 'none',
         'task_id': 't1', 'video_filename': '5.mp4', 'source': 'crop', 'name': 'b-cut.jpg'},
        {'image_path': other, 'concentration': 10.0, 'label': '10', 'rotate': 'none',
         'task_id': 't2', 'video_filename': '10.mp4', 'source': 'crop', 'name': 'a-full.jpg'},
    ]
    monkeypatch.setattr(route, 'current_user_id', lambda: 'local')

    out, upgraded, workdir = route._align_body_panels(_Ext(settings, tasks), {}, items, None)
    assert out[0]['image_path'] == full
    assert out[0]['source'] == 'crop' and out[0]['name'] == 'a-full.jpg'
    assert out[1]['image_path'] == other
    assert [u['task_id'] for u in upgraded] == ['t1']
    assert workdir is None


def test_route_respects_an_explicit_index(tmp_path, monkeypatch):
    from app.routes import gradient as route

    settings = _settings(tmp_path)
    full = _cuvette(bg.crop_path(settings, 't1', 'a-full.jpg'), (240, 780),
                    (20, 20, 220, 760), (30, 400, 210, 755))
    cut = _cuvette(bg.crop_path(settings, 't1', 'b-cut.jpg'), (240, 520),
                   (20, 0, 220, 500), (30, 200, 210, 495))
    task = _task('t1', crops=['a-full.jpg', 'b-cut.jpg'])
    items = [{'image_path': cut, 'concentration': 5.0, 'label': '5', 'rotate': 'none',
              'task_id': 't1', 'video_filename': '5.mp4', 'source': 'crop', 'name': 'b-cut.jpg'},
             {'image_path': full, 'concentration': 10.0, 'label': '10', 'rotate': 'none',
              'task_id': 't1', 'video_filename': '10.mp4', 'source': 'crop', 'name': 'a-full.jpg'}]
    monkeypatch.setattr(route, 'current_user_id', lambda: 'local')

    out, upgraded, _ = route._align_body_panels(_Ext(settings, [task]), {'index': 1}, items, None)
    assert out[0]['image_path'] == cut          # the user asked for that crop
    assert upgraded == []


# --------------------------------------------------------------------------
# liquid surface
# --------------------------------------------------------------------------

def _surface_row(canvas, meta, i):
    """Topmost row of the warm liquid inside cell ``i`` (cell coordinates)."""
    arr = np.asarray(canvas.convert('RGB'), dtype=np.int16)
    x0 = MARGIN + i * (meta['cell_width'] + GAP)
    sub = arr[MARGIN:MARGIN + meta['cell_height'],
              x0:x0 + meta['cell_width']]
    warm = (sub[:, :, 0] > 150) & (sub[:, :, 2] < 140)
    rows = np.nonzero(warm.sum(axis=1) > sub.shape[1] * 0.30)[0]
    return int(rows.min()) if rows.size else -1


def test_liquid_surfaces_land_on_one_line(tmp_path):
    """Different fill levels -> one liquid surface line, same base line.

    Each video was filled a little differently; the figure must still let a
    reader compare the *columns*, so the surface is moved onto the batch line
    by a vertical remap inside the tube (colours untouched).
    """
    # a realistic spread: the same tube filled slightly differently by hand
    tops = [400, 450, 500, 550]
    paths = [_cuvette(tmp_path / f'p{i}.png', (240, 780), (20, 20, 220, 760),
                      (30, top, 210, 755)) for i, top in enumerate(tops)]
    canvas, meta = G._render(_items(paths), align='cuvette', scale=1)

    assert meta['body_aligned'] == 4
    assert meta['surface_aligned'] >= 3
    assert meta['surface_shift_max'] <= 0.13

    surfaces = [_surface_row(canvas, meta, i) for i in range(4)]
    assert min(surfaces) > 0, surfaces
    assert max(surfaces) - min(surfaces) <= 4, surfaces

    sizes = [_measure_body(canvas, meta, i) for i in range(4)]
    heights = [s[1] for s in sizes]
    bottoms = [s[2] for s in sizes]
    assert max(heights) - min(heights) <= 2, heights
    assert max(bottoms) - min(bottoms) <= 1, bottoms


def test_surface_alignment_can_be_switched_off(tmp_path):
    """``surface_align=False`` keeps the photographed fill levels."""
    tops = [400, 450, 500, 550]
    paths = [_cuvette(tmp_path / f'q{i}.png', (240, 780), (20, 20, 220, 760),
                      (30, top, 210, 755)) for i, top in enumerate(tops)]
    canvas, meta = G._render(_items(paths), align='cuvette', scale=1,
                             surface_align=False)
    assert meta['surface_aligned'] == 0

    surfaces = [_surface_row(canvas, meta, i) for i in range(4)]
    assert max(surfaces) - min(surfaces) > 10, surfaces
