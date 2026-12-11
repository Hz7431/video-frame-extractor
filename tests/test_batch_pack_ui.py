"""The batch export UI must expose the layout switch and progress bar."""
import io
import re

import pytest


@pytest.fixture(scope='module')
def template():
    path = 'app/templates/index.html'
    with io.open(path, encoding='utf-8') as fh:
        return fh.read()


@pytest.fixture(scope='module')
def script():
    with io.open('app/static/js/main.js', encoding='utf-8') as fh:
        return fh.read()


@pytest.mark.parametrize('element_id', [
    'batch-flat',
    'batch-pack-progress',
    'batch-pack-message',
    'batch-pack-percent',
    'batch-pack-bar',
    'batch-download-all-label',
])
def test_template_contains_pack_elements(template, element_id):
    assert f'id="{element_id}"' in template


def test_flat_toggle_is_checked_by_default(template):
    seg = re.search(r'<input[^>]*id="batch-flat"[^>]*>', template).group(0)
    assert 'checked' in seg


def test_download_button_starts_disabled_style(template):
    """The main download CTA must look visibly disabled while packaging."""
    seg = re.search(r'<button[^>]*id="batch-download-all-btn"[^>]*>', template).group(0)
    # 主按钮已升级为渐变 CTA，禁用态由 disabled:from-/disabled:to- 表达。
    assert 'disabled:bg-gray-300' in seg or (
        'disabled:from-gray-300' in seg and 'disabled:to-gray-300' in seg
    )


@pytest.mark.parametrize('fragment', [
    "/api/batch/pack?task_ids=",
    "'&flat=' + flat",
    'setInterval',
    'function pollPack',
    'function packBusy',
    'function syncBatchLabel',
])
def test_script_wires_up_pack_flow(script, fragment):
    assert fragment in script


def test_script_never_uses_legacy_batch_download(script):
    """The synchronous /api/batch/download path is replaced by the job flow."""
    assert '/api/batch/download' not in script


def test_button_click_guards_against_double_submit(script):
    seg = script[script.index("els.batchDownloadAllBtn.addEventListener"):]
    assert 'packPollTimer' in seg
    assert 'startPack(ids)' in seg
