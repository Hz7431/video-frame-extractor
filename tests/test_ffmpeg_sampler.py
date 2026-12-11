"""ffmpeg candidate sampler: contract, fallbacks and orientation guard."""
import os

import cv2
import numpy as np
import pytest

from conftest import make_video
from app.services import ffmpeg_sampler
from app.services.video_processor import VideoProcessor

HAS_FFMPEG = ffmpeg_sampler.available()


def test_qscale_mapping_is_monotonic():
    assert ffmpeg_sampler.qscale_for(95) == 2
    assert ffmpeg_sampler.qscale_for(100) == 2
    assert ffmpeg_sampler.qscale_for(1) <= 31
    # lower quality must never map to a better qscale
    for good, bad in ((90, 80), (80, 60), (60, 30)):
        assert ffmpeg_sampler.qscale_for(good) <= ffmpeg_sampler.qscale_for(bad)


def test_missing_binary_or_video_returns_none(tmp_path):
    out = tmp_path / 'cand'
    assert ffmpeg_sampler.extract_candidates(
        str(tmp_path / 'nope.mp4'), str(out), 1,
        ffmpeg_bin='definitely-not-ffmpeg') is None
    assert ffmpeg_sampler.available('definitely-not-ffmpeg') is False


def test_broken_video_returns_none(tmp_path):
    video = tmp_path / 'broken.mp4'
    video.write_bytes(b'not a video at all')
    out = tmp_path / 'cand'
    assert ffmpeg_sampler.extract_candidates(str(video), str(out), 1) is None


@pytest.mark.skipif(not HAS_FFMPEG, reason='ffmpeg not installed')
def test_extract_candidates_indexes_and_count(tmp_path):
    video = make_video(str(tmp_path / 'v.mp4'), frames=60, size=(320, 240))
    out = tmp_path / 'cand'
    picked = ffmpeg_sampler.extract_candidates(video, str(out), step=6,
                                              expected=10)
    assert picked is not None
    assert [idx for idx, _ in picked] == [0, 6, 12, 18, 24, 30, 36, 42, 48, 54]
    assert all(os.path.isfile(path) for _, path in picked)
    first = cv2.imread(picked[0][1])
    assert first is not None and first.shape[:2] == (240, 320)


@pytest.mark.skipif(not HAS_FFMPEG, reason='ffmpeg not installed')
def test_extract_candidates_cancellation(tmp_path):
    video = make_video(str(tmp_path / 'v.mp4'), frames=600, size=(640, 480))
    out = tmp_path / 'cand'
    assert ffmpeg_sampler.extract_candidates(
        video, str(out), step=1, expected=600,
        cancelled=lambda: True) is None


def test_orientation_guard_rejects_a_mismatched_batch(app, tmp_path):
    """A sideways batch must never be accepted as the fast path."""
    vp = app.extensions['frame_extractor'].processor
    rng = np.random.default_rng(7)
    ref = rng.integers(0, 255, (240, 320, 3), dtype=np.uint8)
    sideways = cv2.rotate(ref, cv2.ROTATE_90_CLOCKWISE)
    out = tmp_path / 'cand'
    os.makedirs(out, exist_ok=True)
    cv2.imwrite(str(out / 'c_00001.jpg'), sideways)

    assert vp._frames_similar(ref, sideways) is False
    assert vp._frames_similar(ref, ref.copy()) is True
    assert vp._frames_similar(ref, None) is False
    assert vp._frames_similar(None, None) is False
    # different shapes are rejected outright (90/270 mistake)
    assert vp._frames_similar(ref, cv2.resize(ref, (200, 300))) is False


def test_frames_similar_tolerates_jpeg_noise():
    rng = np.random.default_rng(0)
    base = rng.integers(0, 255, (240, 320, 3), dtype=np.uint8)
    noisy = cv2.imdecode(
        cv2.imencode('.jpg', base, [cv2.IMWRITE_JPEG_QUALITY, 95])[1],
        cv2.IMREAD_COLOR)
    assert VideoProcessor._frames_similar(base, noisy) is True


def test_small_size_keeps_the_aspect_ratio():
    assert ffmpeg_sampler.small_size(1920, 1080) == (320, 180)
    assert ffmpeg_sampler.small_size(1080, 1920) == (180, 320)
    assert ffmpeg_sampler.small_size(200, 100) == (200, 100)   # already small
    # never degenerate
    assert all(v >= 2 for v in ffmpeg_sampler.small_size(4000, 3))


def test_prefer_software_only_for_short_clips():
    pixels = 1920 * 1080
    assert ffmpeg_sampler.prefer_software(300, pixels) is True
    assert ffmpeg_sampler.prefer_software(2260, pixels) is False
    # the decision must be monotonic in length
    decisions = [ffmpeg_sampler.prefer_software(n, pixels)
                 for n in (100, 400, 800, 1200, 2000, 4000)]
    assert decisions == sorted(decisions, reverse=True)


@pytest.mark.skipif(not HAS_FFMPEG, reason='ffmpeg not installed')
def test_small_thumbnails_are_written_in_the_same_run(tmp_path):
    """Scoring reads 320px thumbnails instead of full-size JPEGs."""
    video = make_video(str(tmp_path / 'v2.mp4'), frames=60, size=(640, 480))
    out = tmp_path / 'cand'
    small = tmp_path / 'small'
    picked = ffmpeg_sampler.extract_candidates(
        video, str(out), step=6, expected=10,
        small_dir=str(small), small_wh=ffmpeg_sampler.small_size(640, 480))
    assert picked is not None
    assert len(picked) == 10
    for _idx, path in picked:
        thumb = os.path.join(str(small), os.path.basename(path))
        assert os.path.isfile(thumb)
        full = cv2.imread(path)
        tiny = cv2.imread(thumb)
        assert full.shape[:2] == (480, 640)
        assert max(tiny.shape[:2]) <= 320
        assert tiny.shape[0] / tiny.shape[1] == pytest.approx(
            full.shape[0] / full.shape[1], abs=0.02)


@pytest.mark.skipif(not HAS_FFMPEG, reason='ffmpeg not installed')
def test_contract_is_unchanged_without_thumbnails(tmp_path):
    video = make_video(str(tmp_path / 'v3.mp4'), frames=30, size=(320, 240))
    picked = ffmpeg_sampler.extract_candidates(video, str(tmp_path / 'c3'),
                                               step=5, expected=6)
    assert picked is not None
    assert [idx for idx, _ in picked] == [0, 5, 10, 15, 20, 25]
    assert all(os.path.isfile(p) for _, p in picked)
