"""Model registry tests: builtin presence, add/probe, default, delete,
and the /api/models endpoints (upload/list/default/delete)."""
import io
import os
import shutil

import pytest

from app.services.model_registry import (
    BUILTIN_MODEL_ID, ModelRegistry, ModelRegistryError,
)


def _builtin_onnx() -> str:
    import app
    path = os.path.join(os.path.dirname(app.__file__),
                        'models', 'item.onnx')
    assert os.path.isfile(path), 'builtin onnx missing'
    return path


@pytest.fixture
def registry(settings):
    return ModelRegistry(settings)


def test_builtin_always_present_and_default(registry):
    lst = registry.list()
    ids = [r['id'] for r in lst]
    assert BUILTIN_MODEL_ID in ids
    rec = registry.get(BUILTIN_MODEL_ID)
    assert rec['is_builtin'] is True
    assert rec['class_names'] == ['item']
    assert rec['imgsz'] == 640
    assert registry.get_default()['id'] == BUILTIN_MODEL_ID
    assert any(r['default'] for r in lst)


def test_add_custom_onnx_probed(registry, tmp_path):
    src = _builtin_onnx()
    dst = tmp_path / 'custom.onnx'
    shutil.copy2(src, str(dst))
    rec = registry.add(filename='custom.onnx', file_path=str(dst),
                       name='我的模型', class_names=['item'],
                       imgsz=640)
    assert rec['format'] == 'v8'
    assert rec['class_names'] == ['item']
    assert rec['is_builtin'] is False
    assert rec['default'] is False
    # files stored under data/models/<id>/
    assert os.path.isfile(rec['path'])
    # manifest persisted and reloadable
    reg2 = ModelRegistry(registry.settings)
    assert reg2.get(rec['id'])['name'] == '我的模型'


def test_add_wrong_extension_rejected(registry, tmp_path):
    f = tmp_path / 'weights.txt'
    f.write_text('nope')
    with pytest.raises(ModelRegistryError):
        registry.add(filename='weights.txt', file_path=str(f))


def test_set_default_and_delete_custom(registry, tmp_path):
    src = _builtin_onnx()
    dst = tmp_path / 'custom.onnx'
    shutil.copy2(src, str(dst))
    rid = registry.add(filename='custom.onnx', file_path=str(dst),
                       class_names=['item'])['id']
    registry.set_default(rid)
    assert registry.get_default()['id'] == rid
    assert registry.get(BUILTIN_MODEL_ID)['default'] is False
    registry.delete(rid)
    with pytest.raises(ModelRegistryError):
        registry.get(rid)
    assert registry.get_default()['id'] == BUILTIN_MODEL_ID


def test_builtin_cannot_be_deleted(registry):
    with pytest.raises(ModelRegistryError):
        registry.delete(BUILTIN_MODEL_ID)


def test_unknown_model_errors(registry):
    with pytest.raises(ModelRegistryError):
        registry.get('no-such-model')
    with pytest.raises(ModelRegistryError):
        registry.set_default('no-such-model')


def test_models_api_upload_list_default_delete(tmp_path, settings, app):
    client = app.test_client()
    src = _builtin_onnx()

    r = client.post('/api/models/upload', data={
        'model': (io.BytesIO(open(src, 'rb').read()), 'item_v2.onnx'),
        'name': 'item v2',
        'class_names': 'item',
        'imgsz': '640',
    }, content_type='multipart/form-data')
    assert r.status_code == 201, r.get_json()
    mid = r.get_json()['model']['id']

    lst = client.get('/api/models').get_json()
    ids = [m['id'] for m in lst['models']]
    assert mid in ids and BUILTIN_MODEL_ID in ids

    r = client.post(f'/api/models/{mid}/default')
    assert r.status_code == 200
    assert client.get('/api/models').get_json()['default_id'] == mid

    r = client.delete(f'/api/models/{mid}')
    assert r.status_code == 200
    assert mid not in [m['id'] for m in client.get('/api/models').get_json()['models']]

    # builtin cannot be deleted
    assert client.delete(f'/api/models/{BUILTIN_MODEL_ID}').status_code == 400

    # bad extension -> 400
    r = client.post('/api/models/upload', data={
        'model': (io.BytesIO(b'x'), 'model.txt'),
    }, content_type='multipart/form-data')
    assert r.status_code == 400


def test_detector_cached_per_model_ignoring_threshold(registry):
    """The same model must return one shared detector regardless of the
    requested confidence (thresholds are passed per detect() call), so a
    request never reloads the 12 MB network or leaks a temp copy."""
    import numpy as np
    d1 = registry.detector(None, conf_thres=0.35)
    d2 = registry.detector(None, conf_thres=0.80)
    assert d1 is d2
    # per-call threshold is accepted without rebuilding the network
    assert d1.detect(np.zeros((480, 640, 3), np.uint8),
                     rotations=(0,), scales=(1.0,), conf_thres=0.9) == []


def test_detector_released_after_custom_model_delete(registry, tmp_path):
    src = _builtin_onnx()
    dst = tmp_path / 'custom.onnx'
    shutil.copy2(src, str(dst))
    rec = registry.add(filename='custom.onnx', file_path=str(dst),
                       class_names=['item'], imgsz=640)
    d = registry.detector(rec['id'])
    assert registry.detector(rec['id']) is d
    registry.delete(rec['id'])
    assert rec['id'] not in registry._detectors
    with pytest.raises(ModelRegistryError):
        registry.get(rec['id'])
