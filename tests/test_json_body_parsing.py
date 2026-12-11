"""JSON request bodies must be parsed even without a JSON content type.

Regression guard for the "selected but nothing was selected" bug: apiFetch()
used to send a JSON string body with no Content-Type, fetch() labelled it
text/plain, and Flask's request.get_json(silent=True) returned None -- so the
server saw an EMPTY body and every JSON POST (gradient items, saved
concentrations, detect options, batch selection...) was silently ignored.
"""
import json
import os

import pytest


def test_detect_job_options_survive_a_text_plain_body(app):
    """A JSON body sent as text/plain must still reach the handler."""
    client = app.test_client()
    body = json.dumps({'model_id': '', 'conf': 0.5, 'iou': 0.45,
                       'margin': 0.05, 'enhance': False})
    resp = client.post('/api/detect/jobs', data=body,
                       content_type='text/plain;charset=UTF-8')
    assert resp.status_code == 201, resp.get_json()
    params = resp.get_json()['params']
    assert params['conf'] == pytest.approx(0.5)
    assert params['margin'] == pytest.approx(0.05)


def test_detect_job_options_survive_a_missing_content_type(app):
    client = app.test_client()
    resp = client.post('/api/detect/jobs',
                       data=json.dumps({'conf': 0.42, 'rotate': 'none'}))
    assert resp.status_code == 201, resp.get_json()
    assert resp.get_json()['params']['conf'] == pytest.approx(0.42)
    assert resp.get_json()['params']['rotate'] == 'none'


def test_gradient_items_are_not_swallowed(app):
    """The reported symptom: 11 ticked videos -> 'needs 2 different
    concentrations'.  With the body parsed, the request must get past the
    item-count check (it fails later on the fake task ids instead)."""
    client = app.test_client()
    items = [{'task_id': 'a' * 20, 'concentration': 0},
             {'task_id': 'b' * 20, 'concentration': 5}]
    resp = client.post('/api/gradient/from-tasks',
                       data=json.dumps({'items': items}),
                       content_type='text/plain')
    assert resp.status_code != 400 or \
        '至少需要 2 个' not in (resp.get_json() or {}).get('error', '')
    assert '至少需要 2 个不同浓度的视频' not in (resp.get_json() or {}).get(
        'error', '')


def test_batch_selection_is_not_swallowed(app):
    """Batch delete / grouping must see the ids the user ticked."""
    client = app.test_client()
    resp = client.post('/api/tasks/batch-delete',
                       data=json.dumps({'ids': ['x' * 20]}),
                       content_type='text/plain')
    # an empty body would answer 400 "未选择任务"
    assert resp.status_code == 200, resp.get_json()


def test_multipart_uploads_still_work(app):
    """force=True must not break the endpoints that parse file uploads."""
    import io

    import cv2
    import numpy as np

    img = np.full((64, 64, 3), 128, np.uint8)
    ok, buf = cv2.imencode('.jpg', img)
    assert ok
    job = app.test_client().post('/api/detect/jobs', json={}).get_json()
    resp = app.test_client().post(
        f"/api/detect/jobs/{job['job_id']}/images",
        data={'image': (io.BytesIO(buf.tobytes()), 'a.jpg')},
        content_type='multipart/form-data')
    assert resp.status_code in (200, 201, 202), resp.get_json()


def test_apifetch_sends_the_json_content_type():
    """The client-side half of the fix (static check on the shipped file)."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(here, 'app', 'static', 'js', 'common.js')
    with open(path, encoding='utf-8') as fh:
        src = fh.read()
    assert "typeof options.body === 'string'" in src
    assert "'Content-Type': 'application/json'" in src
    # the JSON header must not be applied to FormData / Blob uploads
    assert '...(isJsonBody ?' in src
