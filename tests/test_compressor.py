import os

import pytest

from conftest import make_video
from app.config import Settings
from app.services.compressor import (PRESETS, CompressError, VideoCompressor,
                                     build_ffmpeg_args)


def test_presets_exist():
    assert set(PRESETS) == {'tiny', 'balanced', 'quality', 'shrink'}


def test_ffmpeg_args_scale_only_when_needed():
    args = build_ffmpeg_args('balanced', 'in.mp4', 'out.mp4', 2,
                             src_w=1920, src_h=1080, src_fps=30)
    assert 'libx264' in args and 'veryfast' in args
    vf = args[args.index('-vf') + 1]
    assert 'min(1280,iw)' in vf


def test_ffmpeg_args_no_upscale_for_small_video():
    args = build_ffmpeg_args('balanced', 'in.mp4', 'out.mp4', 2,
                             src_w=640, src_h=480, src_fps=15)
    assert '-vf' not in args


def test_ffmpeg_args_fps_cap_for_tiny():
    args = build_ffmpeg_args('tiny', 'in.mp4', 'out.mp4', 2,
                             src_w=1280, src_h=720, src_fps=60)
    vf = args[args.index('-vf') + 1]
    assert 'fps=24' in vf


@pytest.fixture
def compressor(tmp_path):
    settings = Settings(data_folder=str(tmp_path / 'data'))
    return VideoCompressor(settings)


def test_rejects_unknown_extension(compressor):
    job = compressor.create_job('local')
    with pytest.raises(CompressError):
        compressor.add_video(job['job_id'], 'x.exe', 'missing.exe', 'local')


def test_compressor_end_to_end(tmp_path, compressor):
    if not compressor.available():
        pytest.skip('ffmpeg not installed')
    video = make_video(str(tmp_path / 'clip.mp4'), frames=60, fps=30)
    job = compressor.create_job('local', 'tiny')
    compressor.add_video(job['job_id'], 'clip.mp4', video, 'local')

    done = compressor.wait(job['job_id'], 180)
    assert done['status'] == 'completed', done
    item = done['items'][0]
    assert item['status'] == 'done', item
    assert item['width'] == 640 and item['duration'] > 0
    path = compressor.output_path(job['job_id'], 1, user_id='local')
    assert path and os.path.getsize(path) > 0
    assert item['output_bytes'] > 0

    zip_path = compressor.zip_path(job['job_id'], user_id='local')
    assert os.path.getsize(zip_path) > 0
    assert compressor.usage_bytes('local') > 0


@pytest.fixture
def api_app(tmp_path):
    from flask import Flask
    from app.extensions import init_app
    settings = Settings(data_folder=str(tmp_path / 'data2'), auth_enabled=True,
                        registration_code='invite', max_concurrent_tasks=1,
                        disk_reserve_mb=0)
    application = Flask(__name__)
    init_app(application, settings)
    return application


def register(app, name):
    c = app.test_client()
    c.post('/register', data={'username': name, 'password': 'password123',
                              'confirm': 'password123',
                              'invite_code': 'invite'})
    return c


def test_compress_api_lifecycle(api_app, tmp_path):
    ext = api_app.extensions['frame_extractor']
    if not ext.compressor.available():
        pytest.skip('ffmpeg not installed')
    c = register(api_app, 'alice')
    r = c.post('/api/compress/jobs', json={'preset': 'tiny'})
    assert r.status_code == 201, r.get_json()
    job_id = r.get_json()['job']['job_id']

    video = make_video(str(tmp_path / 'api.mp4'), frames=45, fps=30)
    with open(video, 'rb') as fh:
        r = c.post(f'/api/compress/jobs/{job_id}/videos',
                   data={'video': (fh, 'api.mp4')},
                   content_type='multipart/form-data')
    assert r.status_code == 201, r.get_json()

    ext = api_app.extensions['frame_extractor']
    job = ext.compressor.wait(job_id, 180)
    assert job['status'] == 'completed', job

    r = c.get(f'/api/compress/jobs/{job_id}')
    assert r.status_code == 200
    assert r.get_json()['items'][0]['status'] == 'done'

    r = c.get(f'/api/compress/jobs/{job_id}/items/1/download')
    assert r.status_code == 200
    r = c.get(f'/api/compress/jobs/{job_id}/download')
    assert r.status_code == 200

    r = c.post(f'/api/compress/jobs/{job_id}/items/1/extract')
    assert r.status_code == 202, r.get_json()
    tid = r.get_json()['task_id']
    assert ext.task_manager.get_task(tid)['user_id'] == \
        ext.users.get_by_username('alice')['id']

    c2 = register(api_app, 'bob')
    assert c2.get(f'/api/compress/jobs/{job_id}').status_code == 404
    assert c2.delete(f'/api/compress/jobs/{job_id}').status_code == 404

