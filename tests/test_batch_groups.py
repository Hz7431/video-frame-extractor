"""Batch rows (one history row per upload batch), concentration overrides and
cross-video concentration-gradient figures."""
import io
import os

import cv2
import numpy as np
import pytest

from conftest import make_video
from app.services.concentration import (
    format_concentration, normalize_concentration, parse_concentration,
)
from app.services.cuvette_detector import Detection

BOX = (40, 60, 160, 280)


class FakeDetector:
    def __init__(self, box=BOX, label='cuvette'):
        self.box = box
        self.label = label

    def detect(self, bgr, rotations=(0,), scales=(1.0,),
               conf_thres=None, iou_thres=None):
        if self.box is None:
            return []
        return [Detection(self.label, 0.91, self.box)]


# ----------------------------------------------------------------------
# concentration parsing
# ----------------------------------------------------------------------

@pytest.mark.parametrize('name,expected', [
    ('7.5.mp4', 7.5),
    ('20.mp4', 20.0),
    ('06b74004_8.mp4', 8.0),
    ('2ca3364d_4.5.mp4', 4.5),
    ('150.MP4', 150.0),
    ('no-number.mp4', None),
    ('', None),
])
def test_parse_concentration(name, expected):
    assert parse_concentration(name) == expected


def test_normalize_and_format():
    assert normalize_concentration('12.5') == 12.5
    assert normalize_concentration('') is None
    assert normalize_concentration(None) is None
    with pytest.raises(ValueError):
        normalize_concentration('abc')
    with pytest.raises(ValueError):
        normalize_concentration(-1)
    assert format_concentration(8.0) == '8'
    assert format_concentration(7.5) == '7.5'
    assert format_concentration(None) == ''


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------

def _upload(app, name, n=3, crop=False, **extra):
    settings = app.extensions['frame_extractor'].settings
    video = make_video(os.path.join(os.path.dirname(settings.data_folder), name))
    data = {
        'video': (io.BytesIO(open(video, 'rb').read()), name),
        'frame_count': str(n),
        'smart_selection': 'false',
        'crop_cuvette': 'true' if crop else 'false',
    }
    data.update({k: str(v) for k, v in extra.items()})
    resp = app.test_client().post('/api/upload', data=data,
                                  content_type='multipart/form-data')
    assert resp.status_code == 202, resp.get_json()
    tid = resp.get_json()['task_id']
    ext = app.extensions['frame_extractor']
    ext.processor.wait_task(tid, 120)
    assert ext.task_manager.get_task(tid)['status'] == 'completed'
    return tid


# ----------------------------------------------------------------------
# history groups
# ----------------------------------------------------------------------

def test_history_groups_one_row_per_batch(app):
    batch_id = 'b' * 12
    ids = []
    for index, name in enumerate(['7.5.mp4', '20.mp4', '150.mp4'], start=1):
        ids.append(_upload(app, name, batch_id=batch_id, batch_index=index,
                           batch_size=3, batch_name='梯度实验 A'))
    client = app.test_client()
    data = client.get('/api/history').get_json()

    # task-level contract is untouched
    assert data['total'] == 3
    assert len(data['tasks']) == 3
    # ... and the new batch view collapses them into a single row
    assert data['group_total'] == 1
    group = data['groups'][0]
    assert group['batch_id'] == batch_id
    assert group['video_count'] == 3
    assert group['completed'] == 3
    assert group['status'] == 'completed'
    assert group['name'] == '梯度实验 A'
    assert [v['video_filename'] for v in group['videos']] == \
        ['7.5.mp4', '20.mp4', '150.mp4']
    assert group['concentrations'] == [7.5, 20.0, 150.0]
    assert group['frames_extracted'] == sum(
        v['frame_count_extracted'] for v in group['videos'])

    detail = client.get(f'/api/batch/{batch_id}').get_json()
    assert detail['video_count'] == 3
    assert detail['batch_id'] == batch_id
    assert client.get('/api/batch/short').status_code == 400
    assert client.get('/api/batch/bad%20id!').status_code == 400
    assert client.get('/api/batch/' + 'z' * 12).status_code == 404


def test_single_tasks_stay_separate_and_can_be_grouped(app):
    a = _upload(app, '6.5.mp4')
    b = _upload(app, '8.mp4')
    client = app.test_client()

    data = client.get('/api/history').get_json()
    assert data['group_total'] == 2
    assert all(g['video_count'] == 1 for g in data['groups'])

    r = client.post('/api/batch/group',
                    json={'task_ids': [a, b], 'name': '合并实验'})
    assert r.status_code == 200, r.get_json()
    batch_id = r.get_json()['batch_id']
    assert r.get_json()['grouped'] == 2

    data = client.get('/api/history').get_json()
    assert data['group_total'] == 1
    assert data['groups'][0]['video_count'] == 2
    assert data['groups'][0]['name'] == '合并实验'

    r = client.post('/api/batch/ungroup', json={'task_ids': [a, b]})
    assert r.status_code == 200
    assert r.get_json()['ungrouped'] == 2
    assert client.get('/api/history').get_json()['group_total'] == 2

    # at least two tasks are required to group
    assert client.post('/api/batch/group',
                       json={'task_ids': [a]}).status_code == 400


def test_legacy_task_shows_concentration_parsed_from_filename(app):
    """Records created before concentrations existed must still be usable."""
    tid = _upload(app, '7.5.mp4')
    ext = app.extensions['frame_extractor']
    # simulate a legacy record: the field was never written at upload time
    ext.task_manager.set_concentration(tid, None)
    stored = ext.task_manager.get_task(tid)
    assert stored.get('concentration') is None

    data = app.test_client().get('/api/history').get_json()
    task = data['tasks'][0]
    assert task['concentration'] == 7.5
    assert task['concentration_source'] == 'filename'
    group = data['groups'][0]
    assert group['concentrations'] == [7.5]
    assert group['has_concentration'] is True

    # a manual override still wins over the file name
    app.test_client().patch(f'/api/task/{tid}', json={'concentration': 9})
    data = app.test_client().get('/api/history').get_json()
    assert data['tasks'][0]['concentration'] == 9.0
    assert data['tasks'][0]['concentration_source'] == 'manual'


def test_concentration_override_persists(app):
    tid = _upload(app, 'unknown.mp4')
    client = app.test_client()
    assert client.get('/api/history').get_json()['tasks'][0]['concentration'] is None

    r = client.patch(f'/api/task/{tid}', json={'concentration': '12.25'})
    assert r.status_code == 200
    assert r.get_json()['concentration'] == 12.25
    stored = app.extensions['frame_extractor'].task_manager.get_task(tid)
    assert stored['concentration'] == 12.25
    assert stored['concentration_source'] == 'manual'

    assert client.patch(f'/api/task/{tid}',
                        json={'concentration': 'abc'}).status_code == 400
    assert client.patch(f'/api/task/{tid}', json={}).status_code == 400

    r = client.post(f'/api/task/{tid}/concentration', json={'concentration': 3})
    assert r.status_code == 200
    assert r.get_json()['label'] == '3'
    r = client.post(f'/api/task/{tid}/concentration', json={'concentration': ''})
    assert r.status_code == 200
    assert r.get_json()['concentration'] is None


# ----------------------------------------------------------------------
# cross-video concentration gradient
# ----------------------------------------------------------------------

def test_gradient_batches_and_figure(app, monkeypatch):
    ext = app.extensions['frame_extractor']
    monkeypatch.setattr(ext.registry, 'detector', lambda *a, **k: FakeDetector())
    batch_id = 'c' * 12
    ids = [_upload(app, name, batch_id=batch_id, batch_index=i, batch_size=3)
           for i, name in enumerate(['7.5.mp4', '20.mp4', '150.mp4'], start=1)]
    client = app.test_client()

    listing = client.get('/api/gradient/batches').get_json()
    assert listing['count'] == 1
    group = listing['groups'][0]
    assert group['usable_count'] == 3
    assert group['concentrations'] == [7.5, 20.0, 150.0]
    assert all(v['image_url'] for v in group['videos'])
    assert client.get(group['videos'][0]['image_url']).status_code == 200

    r = client.post('/api/gradient/from-tasks', json={
        'items': [{'task_id': tid} for tid in ids],
        'unit': 'μM',
        'batch_id': batch_id,
        'name': '第一批梯度',
        'background': 'black',
        'scale': 1,
    })
    assert r.status_code == 201, r.get_json()
    body = r.get_json()
    assert body['items'] == 3
    assert body['labels'] == ['7.5 μM', '20 μM', '150 μM']
    assert body['url'].startswith('/api/gradients/')
    assert client.get(body['url']).status_code == 200

    runs = client.get('/api/gradients').get_json()
    assert runs['count'] == 1
    assert runs['gradients'][0]['name'] == '第一批梯度'
    assert runs['gradients'][0]['batch_id'] == batch_id
    assert [it['concentration'] for it in runs['gradients'][0]['items']] == \
        [7.5, 20.0, 150.0]

    assert client.delete(f"/api/gradients/{body['run_id']}").status_code == 200
    assert client.get('/api/gradients').get_json()['count'] == 0
    assert client.delete(f"/api/gradients/{body['run_id']}").status_code == 404


def test_gradient_requires_two_videos_and_concentration(app):
    tid = _upload(app, 'no-number.mp4')
    client = app.test_client()
    r = client.post('/api/gradient/from-tasks',
                    json={'items': [{'task_id': tid}, {'task_id': tid}]})
    assert r.status_code == 400
    assert '浓度' in r.get_json()['error']
    assert client.post('/api/gradient/from-tasks',
                       json={'items': [{'task_id': tid}]}).status_code == 400


def test_gradient_detect_source_crops_on_the_fly(app, monkeypatch):
    ext = app.extensions['frame_extractor']
    monkeypatch.setattr(ext.registry, 'detector', lambda *a, **k: FakeDetector())
    ids = [_upload(app, name) for name in ['5.mp4', '10.mp4']]
    client = app.test_client()
    r = client.post('/api/gradient/from-tasks', json={
        'items': [{'task_id': tid, 'source': 'detect'} for tid in ids],
        'scale': 1,
    })
    assert r.status_code == 201, r.get_json()
    body = r.get_json()
    assert body['items'] == 2
    assert all(it['source'] == 'detect' for it in body['record'])
    assert client.get(body['url']).status_code == 200


def test_gradient_manual_concentration_overrides_filename(app):
    ids = [_upload(app, name) for name in ['5.mp4', '10.mp4']]
    client = app.test_client()
    r = client.post('/api/gradient/from-tasks', json={
        'items': [{'task_id': ids[0], 'concentration': 40},
                  {'task_id': ids[1], 'concentration': 2}],
        'scale': 1,
    })
    assert r.status_code == 201, r.get_json()
    # sorted ascending regardless of the request order
    assert [it['concentration'] for it in r.get_json()['record']] == [2.0, 40.0]


def test_gradient_rejects_foreign_task(app, settings):
    tid = _upload(app, '5.mp4')
    client = app.test_client()
    r = client.post('/api/gradient/from-tasks', json={
        'items': [{'task_id': tid},
                  {'task_id': '00000000-0000-0000-0000-000000000000'}],
    })
    assert r.status_code == 404


def test_history_csv_contains_batch_and_concentration(app):
    _upload(app, '7.5.mp4', batch_id='d' * 12, batch_index=1, batch_size=1)
    client = app.test_client()
    text = client.get('/api/history/export-csv').get_data(as_text=True)
    assert 'batch_id' in text.splitlines()[0]
    assert 'concentration' in text.splitlines()[0]
    assert '7.5' in text


# ----------------------------------------------------------------------
# retry (no re-upload after an interruption)
# ----------------------------------------------------------------------

def _force_failed(ext, task_id, error='模拟失败'):
    """Put a finished task back into the 'failed' state (crash simulation)."""
    task = ext.task_manager._tasks[task_id]
    task['status'] = 'failed'
    task['error'] = error
    ext.task_manager._save(task_id, force=True)


def test_retry_reuses_the_stored_video(app):
    tid = _upload(app, '7.5.mp4', n=3)
    ext = app.extensions['frame_extractor']
    # Simulate a failure that left the task terminal but the video in place.
    _force_failed(ext, tid)
    assert ext.task_manager.source_video_path(tid) is not None

    client = app.test_client()
    row = client.get('/api/history').get_json()['tasks'][0]
    assert row['can_retry'] is True

    r = client.post(f'/api/task/{tid}/retry')
    assert r.status_code == 200, r.get_json()
    ext.processor.wait_task(tid, 120)
    task = ext.task_manager.get_task(tid)
    assert task['status'] == 'completed', task.get('error')
    assert task['result']['frames']['count'] == 3
    assert task['retry_count'] == 1
    # a completed task is not retryable
    assert client.post(f'/api/task/{tid}/retry').status_code == 400


def test_retry_without_video_is_rejected(app):
    tid = _upload(app, '6.5.mp4', n=2)
    ext = app.extensions['frame_extractor']
    _force_failed(ext, tid)
    import shutil
    for folder in (ext.settings.video_folder, ext.settings.upload_folder):
        shutil.rmtree(os.path.join(folder, tid), ignore_errors=True)
    client = app.test_client()
    assert client.get('/api/history').get_json()['tasks'][0]['can_retry'] is False
    r = client.post(f'/api/task/{tid}/retry')
    assert r.status_code == 400
    assert '重新上传' in r.get_json()['error']


def test_batch_retry_reruns_failed_members(app):
    batch_id = 'r' * 12
    ok = _upload(app, '5.mp4', n=2, batch_id=batch_id, batch_index=1,
                 batch_size=3, batch_name='重试批次')
    bad1 = _upload(app, '10.mp4', n=2, batch_id=batch_id, batch_index=2,
                   batch_size=3, batch_name='重试批次')
    bad2 = _upload(app, '15.mp4', n=2, batch_id=batch_id, batch_index=3,
                   batch_size=3, batch_name='重试批次')
    ext = app.extensions['frame_extractor']
    _force_failed(ext, bad1)
    _force_failed(ext, bad2)

    client = app.test_client()
    group = client.get('/api/history').get_json()['groups'][0]
    assert group['retryable'] == 2

    r = client.post(f'/api/batch/{batch_id}/retry')
    assert r.status_code == 200, r.get_json()
    assert r.get_json()['retried'] == 2
    for tid in (bad1, bad2):
        ext.processor.wait_task(tid, 120)
        assert ext.task_manager.get_task(tid)['status'] == 'completed'
    # the already completed video is untouched
    assert ext.task_manager.get_task(ok)['status'] == 'completed'


# ----------------------------------------------------------------------
# startup prompt for interrupted work
# ----------------------------------------------------------------------

def _mark_interrupted(ext, task_id):
    task = ext.task_manager._tasks[task_id]
    task['status'] = 'failed'
    task['error'] = '服务重启导致任务中断，源视频已保留'
    task['interrupted'] = True
    ext.task_manager._save(task_id, force=True)


def test_interrupted_listing_and_resume(app):
    a = _upload(app, '5.mp4', n=2, batch_id='i' * 12, batch_index=1,
                batch_size=2, batch_name='中断批次')
    b = _upload(app, '10.mp4', n=2, batch_id='i' * 12, batch_index=2,
                batch_size=2, batch_name='中断批次')
    ext = app.extensions['frame_extractor']
    _mark_interrupted(ext, a)
    _mark_interrupted(ext, b)

    client = app.test_client()
    listing = client.get('/api/tasks/interrupted').get_json()
    assert listing['count'] == 2
    assert listing['batch_ids'] == ['i' * 12]
    assert [t['video_filename'] for t in listing['tasks']] == ['5.mp4', '10.mp4']

    # resume only the requested id
    r = client.post('/api/tasks/interrupted/retry', json={'ids': [a]})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()['retried'] == 1
    ext.processor.wait_task(a, 120)
    assert ext.task_manager.get_task(a)['status'] == 'completed'
    # the untouched one is still offered
    assert client.get('/api/tasks/interrupted').get_json()['count'] == 1

    # resume everything that is left
    r = client.post('/api/tasks/interrupted/retry', json={})
    assert r.status_code == 200, r.get_json()
    ext.processor.wait_task(b, 120)
    assert ext.task_manager.get_task(b)['status'] == 'completed'
    assert client.get('/api/tasks/interrupted').get_json()['count'] == 0
    # nothing left to resume -> explicit 400 instead of a silent success
    assert client.post('/api/tasks/interrupted/retry', json={}).status_code == 400


def test_interrupted_dismiss_hides_the_prompt_but_keeps_retry(app):
    tid = _upload(app, '7.5.mp4', n=2)
    ext = app.extensions['frame_extractor']
    _mark_interrupted(ext, tid)

    client = app.test_client()
    assert client.get('/api/tasks/interrupted').get_json()['count'] == 1
    r = client.post('/api/tasks/interrupted/dismiss', json={})
    assert r.status_code == 200
    assert r.get_json()['dismissed'] == 1
    assert client.get('/api/tasks/interrupted').get_json()['count'] == 0
    # the task itself stays retryable from the history page
    assert client.get('/api/history').get_json()['tasks'][0]['can_retry'] is True
    assert client.post(f'/api/task/{tid}/retry').status_code == 200
    ext.processor.wait_task(tid, 120)
    assert ext.task_manager.get_task(tid)['status'] == 'completed'


def test_interrupted_ignores_tasks_without_video(app):
    import shutil
    tid = _upload(app, '6.5.mp4', n=2)
    ext = app.extensions['frame_extractor']
    _mark_interrupted(ext, tid)
    for folder in (ext.settings.video_folder, ext.settings.upload_folder):
        shutil.rmtree(os.path.join(folder, tid), ignore_errors=True)
    client = app.test_client()
    assert client.get('/api/tasks/interrupted').get_json()['count'] == 0
    assert client.post('/api/tasks/interrupted/retry', json={}).status_code == 400
