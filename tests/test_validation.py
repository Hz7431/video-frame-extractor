import pytest
from app.config import Settings
from app.utils.validation import (
    validate_task_id, validate_frame_filename, clamp_frame_count,
    safe_source_filename, safe_video_stem, frame_timestamp_label,
    build_frame_filename,
)

GOOD = '12345678-1234-1234-1234-1234567890ab'


def test_task_id_accepts_uuid():
    assert validate_task_id(GOOD) == GOOD


@pytest.mark.parametrize('bad', ['', 'abc', '../etc', GOOD + '/',
                                 '12345678-1234-1234-1234-1234567890AB',
                                 '12345678-1234-1234-1234-1234567890ab\x00'])
def test_task_id_rejects(bad):
    with pytest.raises(ValueError):
        validate_task_id(bad)


@pytest.mark.parametrize('name', [
    'frame_0001.jpg', 'frame_4999.jpg', 'thumb.jpg',
    '比色皿实验_01m23s_007.jpg', 'dish-01_00m00s_001.jpg',
    'sample.A_b_59m59s_500.jpg', '长视频_01h02m03s_012.jpg',
])
def test_frame_name_accepts(name):
    assert validate_frame_filename(name) == name


@pytest.mark.parametrize('bad', ['../x.jpg', 'frame_1.jpg', 'thumb.png',
                                 'frame_0001.jpg\x00', 'FRAME_0001.JPG',
                                 'a_1m23s_001.jpg', 'a_01m23s_1.jpg',
                                 'a/../b_01m23s_001.jpg',
                                 'a_01:23_001.jpg', 'x.exe'])
def test_frame_name_rejects(bad):
    with pytest.raises(ValueError):
        validate_frame_filename(bad)


def test_clamp_frame_count():
    s = Settings()
    assert clamp_frame_count('20', s) == 20
    assert clamp_frame_count('99999', s) == s.max_frames
    assert clamp_frame_count('0', s) == s.min_frames
    assert clamp_frame_count('not-a-number', s) == s.default_frame_count
    assert clamp_frame_count(None, s) == s.default_frame_count


def test_safe_source_filename_handles_unicode_and_empty():
    assert safe_source_filename('比色皿实验.mp4').endswith('.mp4')
    name = safe_source_filename('视频.mp4')
    base = name[:-4]
    assert base and '/' not in name and '..' not in name
    assert safe_source_filename('....mp4').endswith('.mp4')


@pytest.mark.parametrize('raw,expected', [
    ('比色皿实验.mp4', '比色皿实验'),
    ('dish 01.MOV', 'dish_01'),
    ('a:b c*d.mp4', 'a_b_c_d'),
    ('   ', 'video'),
    ('', 'video'),
])
def test_safe_video_stem(raw, expected):
    assert safe_video_stem(raw) == expected


@pytest.mark.parametrize('seconds,label', [
    (0, '00m00s'),
    (83.4, '01m23s'),
    (3723, '01h02m03s'),
])
def test_frame_timestamp_label(seconds, label):
    assert frame_timestamp_label(seconds) == label


def test_build_frame_filename_roundtrip():
    name = build_frame_filename('比色皿实验.mp4', 7, 83.456)
    assert name == '比色皿实验_01m23s_007.jpg'
    assert validate_frame_filename(name) == name
    # Same second still yields unique names thanks to the sequence.
    assert build_frame_filename('v', 1, 10.0) != build_frame_filename('v', 2, 10.9)
