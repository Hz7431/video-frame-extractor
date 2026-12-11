"""API tests for the persisted multi-image online-detect jobs:
create -> upload images one by one -> finalize -> history list -> ZIP /
CSV downloads -> note -> delete.
"""
import io
import json
import os
import zipfile

import cv2
import numpy as np

from app.services.cuvette_detector import Detection

BOX = (40, 60, 160, 280)


class FakeDetector:
    """Returns one detection per image, or none for a 'blank' name."""

    def __init__(self, box=BOX, label='item'):
        self.box = box
        self.label = label

    def detect(self, bgr, rotations=(0,), scales=(1.0,),
               conf_thres=None, iou_thres=None):
        if self.box is None:
            return []
        return [Detection(self.label, 0.91, self.box)]


def _jpeg_bytes(w=320, h=240):
    img = np.full((h, w, 3), 128, np.uint8)
    ok, buf = cv2.imencode('.jpg', img)
    assert ok
    return buf.tobytes()


def _patch(app, monkeypatch, detector=None):
    ext = app.extensions['frame_extractor']
    monkeypatch.setattr(ext.registry, 'detector',
                        lambda *a, **k: detector or FakeDetector())
    return ext


def _create_job(client, **overrides):
    body = {'model_id': '', 'conf': 0.35, 'iou': 0.45, 'margin': 0.0,
            'enhance': False}
    body.update(overrides)
    r = client.post('/api/detect/jobs', json=body)
    assert r.status_code == 201, r.get_json()
    return r.get_json()


def _upload(client, job_id, name='dish.jpg', data=None):
    return client.post(
        f'/api/detect/jobs/{job_id}/images',
        data={'image': (io.BytesIO(data or _jpeg_bytes()), name)},
        content_type='multipart/form-data')


# ----------------------------------------------------------------------
# options
# ----------------------------------------------------------------------

def test_options_endpoint(app):
    r = app.test_client().get('/api/detect/options')
    assert r.status_code == 200
    body = r.get_json()
    assert body['defaults']['margin'] == 0.0
    assert body['limits']['max_images'] >= 1
    assert body['models']


# ----------------------------------------------------------------------
# batch flow
# ----------------------------------------------------------------------

def test_batch_job_full_flow(app, monkeypatch):
    _patch(app, monkeypatch)
    client = app.test_client()
    job = _create_job(client, margin=0.0)
    job_id = job['job_id']

    for name in ('a.jpg', 'b.png', 'c.jpg'):
        r = _upload(client, job_id, name)
        assert r.status_code == 200, r.get_json()
        rec = r.get_json()['image']
        assert rec['status'] == 'ok'
        assert rec['count'] == 1
        assert rec['total_detections'] == 1
        assert rec['crops'][0]['crop_box'] == [40, 60, 160, 240]  # margin 0,
        # y2 clipped to the 240px-tall test image

    # media (thumb / annotated / crop) are served
    job_body = client.get(f'/api/detect/jobs/{job_id}').get_json()
    assert len(job_body['images']) == 3
    first = job_body['images'][0]
    prefix = job_body['media_prefix']
    for rel in (first['image'], first['annotated'], first['thumb'],
                first['crops'][0]['file']):
        assert client.get(f'{prefix}/{rel}').status_code == 200, rel

    r = client.post(f'/api/detect/jobs/{job_id}/finalize')
    assert r.status_code == 200
    job_body = r.get_json()['job']
    assert job_body['status'] == 'completed'
    assert job_body['summary']['images'] == 3
    assert job_body['summary']['total_crops'] == 3
    assert job_body['summary']['images_detected'] == 3
    assert job_body['summary']['class_crops'] == {'item': 3}


def test_margin_custom_extends_the_crop(app, monkeypatch):
    _patch(app, monkeypatch)
    client = app.test_client()
    job_id = _create_job(client, margin=0.5)['job_id']
    rec = _upload(client, job_id).get_json()['image']
    # 0.5 margin on a 120x180 box -> 60 px horizontally, 90 px vertically;
    # everything is then clipped to the 320x240 test image.
    assert rec['crops'][0]['crop_box'] == [0, 0, 220, 240]
    assert rec['crops'][0]['w'] == 220
    assert rec['crops'][0]['h'] == 240


def test_partial_and_failed_status(app, monkeypatch):
    ext = _patch(app, monkeypatch)
    client = app.test_client()

    # a job where every image fails (bad bytes) -> failed
    job_id = _create_job(client)['job_id']
    r = _upload(client, job_id, 'broken.jpg', b'not-an-image')
    assert r.status_code == 400
    job = client.post(f'/api/detect/jobs/{job_id}/finalize').get_json()['job']
    assert job['status'] == 'failed'
    assert job['summary']['images'] == 0

    # no detections at all -> completed but images_empty
    monkeypatch.setattr(ext.registry, 'detector',
                        lambda *a, **k: FakeDetector(box=None))
    job_id = _create_job(client)['job_id']
    _upload(client, job_id, 'empty.jpg')
    job = client.post(f'/api/detect/jobs/{job_id}/finalize').get_json()['job']
    assert job['status'] == 'completed'
    assert job['summary']['images_empty'] == 1
    assert job['summary']['total_crops'] == 0


def test_unknown_job_is_404(app):
    client = app.test_client()
    assert client.get('/api/detect/jobs/' + 'a' * 32).status_code == 404
    assert client.post('/api/detect/jobs/' + 'a' * 32 + '/finalize').status_code == 404
    assert client.post('/api/detect/jobs', json={
        'model_id': 'nope'}).status_code == 400


# ----------------------------------------------------------------------
# history list / note / delete
# ----------------------------------------------------------------------

def test_history_list_filters_and_stats(app, monkeypatch):
    _patch(app, monkeypatch)
    client = app.test_client()
    ids = []
    for name in ('alpha.jpg', 'beta.jpg'):
        job_id = _create_job(client, note=name)['job_id']
        _upload(client, job_id, name)
        client.post(f'/api/detect/jobs/{job_id}/finalize')
        ids.append(job_id)

    r = client.get('/api/detect/jobs')
    body = r.get_json()
    assert body['total'] == 2
    assert body['stats']['jobs'] == 2
    assert body['stats']['images'] == 2
    assert body['stats']['crops'] == 2
    assert body['jobs'][0]['thumbs']

    assert client.get('/api/detect/jobs?q=alpha').get_json()['total'] == 1
    assert client.get('/api/detect/jobs?q=%E4%B8%8D%E5%AD%98%E5%9C%A8').get_json()['total'] == 0
    assert client.get('/api/detect/jobs?status=completed').get_json()['total'] == 2
    assert client.get('/api/detect/jobs?status=failed').get_json()['total'] == 0
    assert client.get('/api/detect/jobs?date_from=2999-01-01').get_json()['total'] == 0

    # pagination
    body = client.get('/api/detect/jobs?limit=1&offset=0').get_json()
    assert body['count'] == 1 and body['total'] == 2


def test_note_update_and_delete(app, monkeypatch):
    _patch(app, monkeypatch)
    client = app.test_client()
    job_id = _create_job(client)['job_id']
    _upload(client, job_id)
    client.post(f'/api/detect/jobs/{job_id}/finalize')

    r = client.patch(f'/api/detect/jobs/{job_id}', json={'note': '第一批比色皿'})
    assert r.status_code == 200
    assert client.get(f'/api/detect/jobs/{job_id}').get_json()['note'] == '第一批比色皿'
    assert client.patch(f'/api/detect/jobs/{job_id}', json={}).status_code == 400

    data_folder = app.extensions['frame_extractor'].settings.data_folder
    job_dir = os.path.join(data_folder, 'detect_jobs', job_id)
    assert os.path.isdir(job_dir)

    assert client.delete(f'/api/detect/jobs/{job_id}').status_code == 200
    assert not os.path.exists(job_dir)
    assert client.get(f'/api/detect/jobs/{job_id}').status_code == 404


def test_batch_delete(app, monkeypatch):
    _patch(app, monkeypatch)
    client = app.test_client()
    ids = []
    for i in range(3):
        job_id = _create_job(client)['job_id']
        _upload(client, job_id, f'x{i}.jpg')
        ids.append(job_id)
    r = client.post('/api/detect/jobs/batch-delete', json={'ids': ids[:2]})
    assert r.get_json()['deleted'] == 2
    assert client.get('/api/detect/jobs').get_json()['total'] == 1
    assert client.post('/api/detect/jobs/batch-delete', json={'ids': []}).status_code == 400


def test_persistence_across_restart(app, monkeypatch, settings):
    """A fresh store on the same data folder sees the finished job."""
    _patch(app, monkeypatch)
    client = app.test_client()
    job_id = _create_job(client)['job_id']
    _upload(client, job_id)
    client.post(f'/api/detect/jobs/{job_id}/finalize')

    from app.services.detect_jobs import DetectJobStore, JOB_STATUS_INTERRUPTED
    store = DetectJobStore(settings)
    assert store.get(job_id)['status'] == 'completed'

    # a job left mid-run is marked interrupted but keeps its images
    running = _create_job(client)['job_id']
    _upload(client, running, 'half.jpg')
    store2 = DetectJobStore(settings)
    rec = store2.get(running)
    assert rec['status'] == JOB_STATUS_INTERRUPTED
    assert len(rec['images']) == 1


# ----------------------------------------------------------------------
# downloads
# ----------------------------------------------------------------------

def test_zip_downloads_and_csv(app, monkeypatch):
    _patch(app, monkeypatch)
    client = app.test_client()
    job_id = _create_job(client)['job_id']
    for name in ('one.jpg', 'two.jpg'):
        _upload(client, job_id, name)
    client.post(f'/api/detect/jobs/{job_id}/finalize')

    r = client.get(f'/api/detect/jobs/{job_id}/download?layout=class')
    assert r.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(r.data))
    names = zf.namelist()
    assert len([n for n in names if n.startswith('crops/item/')]) == 2
    assert len([n for n in names if n.startswith('annotated/')]) == 2
    assert len([n for n in names if n.startswith('labels/')]) == 2
    assert 'classes.txt' in names and 'metadata.json' in names
    assert 'detections.csv' in names
    meta = json.loads(zf.read('metadata.json'))
    assert meta['summary']['total_crops'] == 2
    assert meta['params']['margin'] == 0.0
    labels = zf.read([n for n in names if n.startswith('labels/')][0]).decode()
    assert labels.split()[0] == '0'

    # layout switch
    r = client.get(f'/api/detect/jobs/{job_id}/download?layout=flat')
    names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    assert all(n.count('/') == 1 for n in names if n.startswith('crops/'))

    # no-annotated / no-labels switches
    r = client.get(f'/api/detect/jobs/{job_id}/download'
                   '?annotated=0&labels=0')
    names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    assert not [n for n in names if n.startswith('annotated/')]
    assert not [n for n in names if n.startswith('labels/')]

    # subset download
    r = client.get(f'/api/detect/jobs/{job_id}/download?indices=2')
    names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    assert len([n for n in names if n.startswith('crops/')]) == 1
    assert client.get(f'/api/detect/jobs/{job_id}/download?indices=99').status_code == 404

    # per-image ZIP
    r = client.get(f'/api/detect/jobs/{job_id}/images/1/download')
    assert r.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    assert any(n.startswith('original/') for n in names)
    assert any(n.startswith('crops/') for n in names)

    # CSV
    r = client.get(f'/api/detect/jobs/{job_id}/detections.csv')
    assert r.status_code == 200
    assert '图片名' in r.data.decode('utf-8-sig')
    assert client.get('/api/detect/jobs/' + 'b' * 32 + '/download').status_code == 404


def test_download_empty_job_is_409(app):
    client = app.test_client()
    job_id = _create_job(client)['job_id']
    assert client.get(f'/api/detect/jobs/{job_id}/download').status_code == 409


# ----------------------------------------------------------------------
# page renders
# ----------------------------------------------------------------------

def test_pages_render(tmp_path):
    """The full app factory must render /detect and /help (the bare test app
    from conftest has no template folder configured)."""
    from app import create_app
    application = create_app({'data_folder': str(tmp_path / 'data'),
                              'auth_enabled': False})
    client = application.test_client()
    for url, needle in (('/detect', 'YOLO 在线识别'),
                        ('/help', '使用指南'),
                        ('/', '视频帧提取器')):
        r = client.get(url)
        assert r.status_code == 200, url
        assert needle in r.get_data(as_text=True), url
