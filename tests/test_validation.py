import pytest
from app.config import Settings
from app.utils.validation import (
    validate_task_id, validate_frame_filename, clamp_frame_count,
    safe_source_filename, safe_video_stem, build_frame_filename,
    number_width,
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
    '比色皿实验_083s2490帧_第007张.jpg',
    '实验视频_00s0000帧_第001张.jpg',
    '长视频_3723s111690帧_第500张.jpg',
    'cuvette-01_083s2490f_007.jpg',
    'video_a1b2c3d4_00s0012f_001.jpg',
    'sample.A_b_199s5970f_500.jpg',
])
def test_frame_name_accepts(name):
    assert validate_frame_filename(name) == name


@pytest.mark.parametrize('bad', ['../x.jpg', 'frame_1.jpg', 'thumb.png',
                                 'frame_0001.jpg\x00', 'FRAME_0001.JPG',
                                 'a_1m23s_001.jpg', 'a_01m23s_1.jpg',
                                 'a/../b_01m23s_001.jpg',
                                 'a_01:23_001.jpg', 'x.exe',
                                 '比色皿实验_83s2490_第007张.jpg',
                                 '比色皿实验_83帧2490s_第007张.jpg',
                                 '比色皿实验_83s2490帧_第7张.jpg',
                                 'cuvette_83s2490_007.jpg',
                                 'cuvette_83f2490s_007.jpg',
                                 'cuvette_83s2490f_7.jpg',
                                 '比色皿实验_083s2490f_007.jpg'])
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
    ('比色皿实验.mp4', 'video'),
    ('比色皿cuvette-01.mp4', 'cuvette-01'),
    ('dish 01.MOV', 'dish_01'),
    ('a:b c*d.mp4', 'a_b_c_d'),
    ('6.mp4', '6'),
    ('6.5.mp4', '6_5'),
    ('v1.2.3.mp4', 'v1_2_3'),
    ('   ', 'video'),
    ('', 'video'),
])
def test_safe_video_stem(raw, expected):
    assert safe_video_stem(raw) == expected


def test_safe_video_stem_is_idempotent():
    # An already sanitised stem must not change on a second pass.
    assert safe_video_stem('6_5') == '6_5'
    assert safe_video_stem('v1_2_3') == 'v1_2_3'


def test_safe_video_stem_custom_fallback():
    assert safe_video_stem('实验视频.mp4', fallback='video_ab12cd34') == 'video_ab12cd34'


@pytest.mark.parametrize('max_value,minimum,width', [
    (0, 2, 2), (4, 2, 2), (83, 2, 2), (120, 2, 3), (3723, 2, 4),
    (120, 4, 4), (3600, 4, 4),
])
def test_number_width(max_value, minimum, width):
    assert number_width(max_value, minimum=minimum) == width


def test_build_frame_filename_roundtrip():
    name = build_frame_filename('cuvette-01.mp4', 7, 83.456, 2490,
                                seconds_width=3, frame_width=4)
    assert name == 'cuvette-01_083s2490f_007.jpg'
    assert name.isascii()
    assert validate_frame_filename(name) == name
    # Chinese-only stems collapse to the ASCII fallback.
    cjk = build_frame_filename('比色皿实验.mp4', 1, 0.0, 12)
    assert cjk == 'video_00s0012f_001.jpg' and cjk.isascii()
    # Same second still yields unique names thanks to the source frame.
    a = build_frame_filename('v', 1, 10.0, 300)
    b = build_frame_filename('v', 2, 10.9, 315)
    assert a != b
    assert a.isascii() and b.isascii()


def test_frame_filename_lexical_order_is_time_order():
    # Simulate a 200 s / 6000-frame export; lexical sort must match
    # chronological order across digit-width boundaries.
    import random
    picks = [(0, 0), (9, 270), (10, 300), (99, 2970), (100, 3000),
             (199, 5970)]
    names = [
        build_frame_filename('v', i + 1, sec, fidx,
                             seconds_width=3, frame_width=4)
        for i, (sec, fidx) in enumerate(picks)
    ]
    shuffled = names[:]
    random.shuffle(shuffled)
    assert sorted(shuffled) == names
