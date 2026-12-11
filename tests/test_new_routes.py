"""API tests for the new routes: /api/detect, tool-media, reprocess-crop,
crop gallery / crop-file serving, history filters/pagination/batch/CSV."""
import io
import json
import os
import zipfile
from datetime import date

import cv2
import numpy as np

from conftest import make_video
from app.services.cuvette_detector import Detection

BOX = (40, 60, 160, 280)


class FakeDetector:
    def __init__(self, box=BOX, label='item'):
        self.box = box
        self.label = label

    def detect(self, bgr, rotations=(0,), scales=(1.0,),
               conf_thres=None, iou_thres=None):
        if self.box is None:
            return []
        return [Detection(self.label, 0.93, self.box)]


def _jpeg_bytes():
    img = np.full((240, 320, 3), 128, np.uint8)
    ok, buf = cv2.imencode('.jpg', img)
    assert ok
    return buf.tobytes()


def _upload_task(app, name='seg.mp4', n=4, crop=True):
    tmp_path = app.extensions['frame_extractor'].settings.data_folder
    video = make_video(os.path.join(os.path.dirname(tmp_path), name))
    data = {
        'video': (io.BytesIO(open(video, 'rb').read()), name),
        'frame_count': str(n),
        'smart_selection': 'false',
        'crop_cuvette': 'true' if crop else 'false',
    }
    resp = app.test_client().post('/api/upload', data=data,
                                  content_type='multipart/form-data')
    assert resp.status_code == 202, resp.get_json()
    tid = resp.get_json()['task_id']
    ext = app.extensions['frame_extractor']
    ext.processor.wait_task(tid, 90)
    assert ext.task_manager.get_task(tid)['status'] == 'completed'
    return tid


# ----------------------------------------------------------------------
# online detect
# ----------------------------------------------------------------------

def test_detect_image_flow(tmp_path, settings, app, monkeypatch):
    ext = app.extensions['frame_extractor']
    monkeypatch.setattr(ext.registry, 'detector',
                        lambda *a, **k: FakeDetector(BOX))
    client = app.test_client()
    r = client.post('/api/detect', data={
        'image': (io.BytesIO(_jpeg_bytes()), 'dish.jpg'),
        'model_id': '',
        'conf': '0.35',
        'iou': '0.45',
        'margin': '0.08',
    }, content_type='multipart/form-data')
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body['count'] == 1
    assert body['detections'][0]['class'] == 'item'
    assert body['crops'][0]['file'].startswith('crops/')
    # annotated + crop are served
    assert client.get(body['annotated']).status_code == 200
    assert client.get(f"/api/tool-media/{body['media_id']}/"
                      + body['crops'][0]['file']).status_code == 200
    # path validation (werkzeug normalises '..' before routing -> 404)
    assert client.get(f"/api/tool-media/{body['media_id']}/../../x").status_code in (400, 404)


def test_detect_rejects_bad_image_and_missing_file(tmp_path, settings, app):
    client = app.test_client()
    assert client.post('/api/detect').status_code == 400
    r = client.post('/api/detect', data={
        'image': (io.BytesIO(b'not-an-image'), 'x.jpg'),
    }, content_type='multipart/form-data')
    assert r.status_code == 400


# ----------------------------------------------------------------------
# reprocess-crop (online re-detect of saved frames)
# ----------------------------------------------------------------------

def test_reprocess_crop_flow(tmp_path, settings, app, monkeypatch):
    ext = app.extensions['frame_extractor']
    monkeypatch.setattr(ext.registry, 'detector',
                        lambda *a, **k: FakeDetector(BOX))
    tid = _upload_task(app, 'repro.mp4', n=4, crop=False)
    client = app.test_client()

    r = client.post(f'/api/task/{tid}/reprocess-crop', json={
        'model_id': '',
        'classes': 'item',
        'mode': 'multi',
        'margin': 0.08,
        'conf': 0.35,
        'annotate': True,
        'enhance': False,
        'max_frames': 10,
    })
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body['count'] == 4
    assert body['stats']['detection_rate'] == 1.0
    assert body['crop_files'][0].startswith('item/')

    # preview images served
    for f in body['crop_files'][:1]:
        assert client.get(body['media_prefix'] + '/crops/' + f).status_code == 200

    # ZIP download contains crops + annotated + metadata
    r = client.get(body['download_url'])
    assert r.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(r.data))
    names = zf.namelist()
    assert len([n for n in names if n.startswith('crops/item/')]) == 4
    assert len([n for n in names if n.startswith('annotated/')]) == 4
    meta = json.loads(zf.read('metadata.json'))
    assert meta['crop_stats']['total_crops'] == 4

    # non-completed task -> 409; bad class -> 400; missing run file -> 410
    assert client.post('/api/task/00000000-0000-0000-0000-000000000000/reprocess-crop',
                       json={}).status_code == 404
    assert client.post('/api/task/no-such/reprocess-crop', json={}).status_code == 400
    r = client.post(f'/api/task/{tid}/reprocess-crop', json={'classes': 'Nope'})
    assert r.status_code == 400
    assert client.get(f'/api/task/{tid}/reprocess-crop/deadbeef/file').status_code == 410


# ----------------------------------------------------------------------
# history: filters, pagination, stats, note, crops, batch, CSV
# ----------------------------------------------------------------------

def test_history_filters_stats_pagination(tmp_path, settings, app, monkeypatch):
    ext = app.extensions['frame_extractor']
    monkeypatch.setattr(ext.processor, '_detector_for',
                        lambda *a, **k: FakeDetector(BOX))
    t1 = _upload_task(app, 'alpha.mp4', n=3, crop=True)
    t2 = _upload_task(app, 'beta.mp4', n=2, crop=False)
    client = app.test_client()

    r = client.get('/api/history')
    assert r.status_code == 200
    body = r.get_json()
    assert body['total'] == 2
    assert body['stats']['completed'] == 2
    assert body['stats']['crops'] == 3
    alpha = next(t for t in body['tasks'] if t['task_id'] == t1)
    assert alpha['crop_count'] == 3
    assert alpha['crop_stats']['detection_rate'] == 1.0

    # keyword search
    assert client.get('/api/history?q=alpha').get_json()['total'] == 1
    # status filter
    assert client.get('/api/history?status=completed').get_json()['total'] == 2
    # date filters (today includes, tomorrow excludes)
    today = date.today().isoformat()
    assert client.get(f'/api/history?date_from={today}').get_json()['total'] == 2
    assert client.get(f'/api/history?date_from={today}'
                      '&date_to=2000-01-01').get_json()['total'] == 0
    # pagination
    page = client.get('/api/history?limit=1&offset=1').get_json()
    assert page['count'] == 1 and page['total'] == 2

    # note PATCH + details
    r = client.patch(f'/api/task/{t1}', json={'note': '实验第一批'})
    assert r.status_code == 200
    assert client.get(f'/api/task/{t1}/details').get_json()['note'] == '实验第一批'

    # crop gallery + crop-file serving
    r = client.get(f'/api/task/{t1}/crops')
    assert r.status_code == 200
    crops = r.get_json()
    assert crops['count'] == 3
    assert crops['files'][0].endswith('.jpg')
    name = crops['files'][0]
    assert client.get(f'/api/task/{t1}/crop-file/{name}').status_code == 200
    assert client.get(f'/api/task/{t1}/crop-file/../{name}').status_code == 400
    # traversal must not reach the frames root even when the target exists
    frame0 = client.get('/api/history').get_json()['tasks'][0]  # any task id
    tid0 = frame0['task_id']
    fn0 = client.get(f'/api/task/{tid0}/details').get_json()['result']['frames']['files'][0]
    assert client.get(f'/api/task/{t1}/crop-file/../{fn0}').status_code == 400
    assert client.get(f'/api/task/{t1}/crops').status_code == 200

    # CSV exports
    r = client.get('/api/history/export-csv')
    assert r.status_code == 200
    assert 'task_id' in r.data.decode('utf-8-sig')
    r = client.get('/api/history/crop-stats-csv')
    assert r.status_code == 200
    csv_text = r.data.decode('utf-8-sig')
    assert 'detection_rate' in csv_text
    assert 'total_crops' in csv_text

    # batch delete
    r = client.post('/api/tasks/batch-delete', json={'ids': [t1, t2]})
    assert r.status_code == 200 and r.get_json()['deleted'] == 2
    assert client.get('/api/history').get_json()['total'] == 0
