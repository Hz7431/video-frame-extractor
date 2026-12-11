"""The gradient dialog must preview live and send the supported align modes."""
import os
import re

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS = os.path.join(HERE, 'app', 'static', 'js', 'gradient-batch.js')
HTML = os.path.join(HERE, 'app', 'templates', 'detect.html')


@pytest.fixture(scope='module')
def js():
    with open(JS, encoding='utf-8') as fh:
        return fh.read()


@pytest.fixture(scope='module')
def html():
    with open(HTML, encoding='utf-8') as fh:
        return fh.read()


def test_dialog_has_a_preview_area(html):
    for el in ('vgrad-preview-wrap', 'vgrad-preview', 'vgrad-preview-state'):
        assert f'id="{el}"' in html, el


def test_dialog_has_the_uniform_size_toggle(html):
    assert 'id="vgrad-align"' in html
    assert '整支比色皿等宽、等高对齐' in html
    assert '整支比色皿（玻璃皿体）为基准' in html


def test_preview_calls_the_preview_endpoint(js):
    assert "'/api/gradient/preview'" in js
    assert "method: 'POST'" in js


def test_preview_is_debounced_and_ordered(js):
    """350 ms debounce plus a token so a slow render cannot overwrite a new one."""
    assert 'function schedulePreview' in js
    assert 'clearTimeout(previewTimer)' in js
    assert '350' in js
    assert '++previewToken' in js
    assert 'if (token !== previewToken) return;' in js


def test_every_figure_option_refreshes_the_preview(js):
    for el in ('els.unit', 'els.fs', 'els.gap', 'els.pos', 'els.bg',
               'els.scale', 'els.align'):
        assert f'{el}' in js
    # the three text/number inputs and the three selects are both bound
    assert js.count('schedulePreview(') >= 6


def test_selection_changes_refresh_the_preview(js):
    assert js.count('schedulePreview(') >= 8        # + checkboxes + all/none


def test_align_sends_cuvette_or_none(js):
    """Checked = content-level alignment (default); unchecked = raw panels."""
    assert "align: els.align && !els.align.checked ? 'none' : 'cuvette'" in js
    assert "'fit'" not in js            # panel-level fit is no longer the default
    assert 'data.content_fallback' in js
    assert '整支比色皿等宽等高、底边同线' in js


def test_preview_state_reports_rescued_panels(js):
    assert 'data.upgraded' in js
    assert '已改用完整比色皿的裁剪图' in js


def test_rescued_panels_are_marked_on_their_card(js):
    """A short thumbnail must explain itself instead of looking broken."""
    assert 'vgrad-rescued' in js
    assert 'card.dataset.taskId' in js
    assert 'function markRescued' in js
    assert '已自动补全' in js


def test_preview_endpoint_rejects_a_single_item(app):
    resp = app.test_client().post('/api/gradient/preview',
                                  json={'items': [{'task_id': 'x'}]})
    assert resp.status_code == 400
    assert '2' in resp.get_json()['error']


def test_preview_endpoint_is_registered(app):
    rules = {r.rule for r in app.url_map.iter_rules()}
    assert '/api/gradient/preview' in rules
