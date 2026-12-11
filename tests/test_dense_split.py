# -*- coding: utf-8 -*-
"""Tests for :mod:`app.services.dense_split` — cutting merged boxes.

A strip of 11 side-by-side cuvettes comes out of the detector as 3-4 merged
boxes (each covering 2-6 cuvettes) because every cuvette is only ~50 px wide
inside the network's 640 px canvas.  ``dense_split`` has to turn that back
into one box per cuvette, with equal widths and a shared baseline.
"""
import os

import cv2
import numpy as np
import pytest

from app.services.dense_split import split_dense_boxes

BG = 24
BODY = 120


def _strip(count=7, cell_w=60, gap=14, height=200, width_extra=30, top=40):
    """Synthetic dark background with ``count`` evenly spaced bright bodies."""
    pitch = cell_w + gap
    w = pitch * count + width_extra
    h = height + top + 30
    img = np.full((h, w, 3), BG, np.uint8)
    boxes = []
    for i in range(count):
        x1 = 10 + i * pitch
        x2 = x1 + cell_w
        y1 = top
        y2 = top + height
        cv2.rectangle(img, (x1, y1), (x2, y2), (BODY, BODY, BODY), -1)
        # a darker meniscus line, like a real cuvette
        cv2.line(img, (x1, y1 + 30), (x2, y1 + 30), (60, 60, 60), 3)
        boxes.append((float(x1), float(y1), float(x2), float(y2)))
    return img, boxes


def test_each_cuvette_gets_its_own_box():
    img, boxes = _strip(7)
    merged = (boxes[0][0], boxes[0][1], boxes[-1][2], boxes[-1][3])
    out = split_dense_boxes(img, [merged])

    assert len(out) == 7, f'expected 7 cells, got {len(out)}'
    assert all(p.split for p in out)
    widths = [p.box[2] - p.box[0] for p in out]
    tops = [p.box[1] for p in out]
    bottoms = [p.box[3] for p in out]
    assert max(widths) - min(widths) <= 6, widths
    assert max(tops) - min(tops) <= 2, tops
    assert max(bottoms) - min(bottoms) <= 2, bottoms


def test_single_cuvette_box_is_never_cut():
    img, boxes = _strip(1)
    out = split_dense_boxes(img, [boxes[0]])
    assert len(out) == 1
    assert out[0].split is False
    assert out[0].box == pytest.approx(boxes[0])


def test_overlapping_merges_collapse_into_one_cell_per_cuvette():
    img, boxes = _strip(6)
    # 1st: tight single box; 2nd: merge of cuvettes 1-3; 3rd: merge 3-5
    tight = boxes[0]
    merge_a = (boxes[0][0], boxes[0][1], boxes[2][2], boxes[2][3])
    merge_b = (boxes[2][0], boxes[2][1], boxes[5][2], boxes[5][3])
    out = split_dense_boxes(img, [tight, merge_a, merge_b])
    assert len(out) == 6, f'expected 6 unique cells, got {len(out)}'
    xs = sorted(p.box[0] for p in out)
    assert xs[0] < xs[1] < xs[2] and 0 < xs[-1] < img.shape[1]


def test_no_split_when_nothing_is_merged():
    img, boxes = _strip(2)
    out = split_dense_boxes(img, [boxes[0], boxes[1]])
    assert [p.split for p in out] == [False, False]
    assert len(out) == 2


REAL = r'G:\数据\26\11-17\滴定视频\浓度梯度对比.png'
REAL_BOXES = [(49, 336, 265, 839), (59, 332, 742, 872),
              (240, 327, 1451, 945), (1237, 330, 2747, 941)]


@pytest.mark.skipif(not os.path.isfile(REAL), reason='real strip image not available')
def test_real_eleven_cuvette_strip():
    img = cv2.imdecode(np.fromfile(REAL, dtype=np.uint8), cv2.IMREAD_COLOR)
    out = split_dense_boxes(img, REAL_BOXES)
    assert len(out) == 11, f'expected 11 cells, got {len(out)}'
    widths = [p.box[2] - p.box[0] for p in out]
    tops = [p.box[1] for p in out]
    bottoms = [p.box[3] for p in out]
    assert max(widths) - min(widths) <= 6, widths
    assert max(tops) - min(tops) <= 2, tops
    assert max(bottoms) - min(bottoms) <= 2, bottoms
    assert all(p.box[2] - p.box[0] > 150 for p in out)
