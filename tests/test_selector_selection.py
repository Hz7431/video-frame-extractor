import cv2
import numpy as np
from app.config import Settings
from app.services.frame_selector import SmartFrameSelector
from app.utils.exceptions import InsufficientFramesError


def dish(color=(40, 90, 200), seed=0):
    rng = np.random.RandomState(seed)
    img = np.full((360, 480, 3), 235, np.uint8)
    cv2.circle(img, (240, 180), 100, color, -1)
    cv2.circle(img, (240, 180), 100, (20, 20, 20), 3)
    img = np.clip(img.astype(int) + rng.randint(-2, 2, img.shape),
                  0, 255).astype(np.uint8)
    return img


def transition(move):
    """Dish being moved (hand/table bands in frame) = never a stable hold."""
    rng = np.random.RandomState(0)
    img = np.full((360, 480, 3), 235, np.uint8)
    cv2.rectangle(img, (0, 0), (480, 40), (150, 120, 100), -1)
    cv2.rectangle(img, (0, 240), (480, 360), (150, 120, 100), -1)
    cv2.circle(img, (240 + move, 180), 100, (40, 90, 200), -1)
    img = np.clip(img.astype(int) + rng.randint(-2, 2, img.shape),
                  0, 255).astype(np.uint8)
    return img


def pan(i):
    """Continuous pan: sliding dish + occluder sweeping different rows."""
    rng = np.random.RandomState(i)
    img = np.full((360, 480, 3), 235, np.uint8)
    cv2.circle(img, (30 + i * 18, 160), 100, (40, 90, 200), -1)
    cv2.putText(img, str(i), (150, 330), cv2.FONT_HERSHEY_SIMPLEX,
                4, (0, 0, 0), 8)
    y0 = (i * 37) % 270
    cv2.rectangle(img, (0, y0), (480, y0 + 70), (120, 100, 90), -1)
    img = np.clip(img.astype(int) + rng.randint(-3, 3, img.shape),
                  0, 255).astype(np.uint8)
    return img


def build(sel, images):
    cands = [sel.build_candidate(img, i, i * 0.1) for i, img in enumerate(images)]
    sel.fill_pairwise_similarity(cands)
    sel.score_candidates(cands)
    return cands


def test_uniform_when_smart_off():
    sel = SmartFrameSelector(Settings())
    imgs = [dish(seed=i) for i in range(30)]
    res = sel.select(build(sel, imgs), 10, smart=False)
    assert res.mode == 'uniform'
    assert len(res.frames) == 10
    idxs = [f.frame_idx for f in res.frames]
    assert idxs == sorted(idxs)
    assert max(np.diff(idxs)) - min(np.diff(idxs)) <= 1  # evenly spaced


def test_stable_mode_picks_inside_segments():
    sel = SmartFrameSelector(Settings(stable_window=4))
    imgs = [dish(seed=i) for i in range(10)]
    imgs += [transition(m) for m in (60, 120, 180)]  # 3 transition frames
    imgs += [dish(color=(30, 160, 60), seed=i) for i in range(10)]
    res = sel.select(build(sel, imgs), 8, smart=True)
    assert res.mode in ('stable', 'mixed')
    chosen = {f.frame_idx for f in res.frames}
    assert not ({10, 11, 12} & chosen)  # no transition frames
    # Each static hold is one distinct scene: no near-duplicate padding,
    # so the result stays well below the requested 8 frames and reports it.
    assert 1 <= len(res.frames) <= 3
    assert any(str(8) in w and '帧' in w for w in res.warnings), res.warnings


def test_sweep_mode_for_continuous_pan():
    sel = SmartFrameSelector(Settings(stable_window=4))
    imgs = [pan(i) for i in range(24)]  # never static
    res = sel.select(build(sel, imgs), 8, smart=True)
    assert res.mode == 'sweep'
    assert len(res.frames) == 8
    # temporally spread across the whole video
    idxs = sorted(f.frame_idx for f in res.frames)
    assert idxs[0] < 6 and idxs[-1] > 17


def test_no_padding_with_near_duplicates():
    # Requesting 8 frames from footage that only contains two distinct
    # scenes must deliver 2 frames, not 8 near-duplicate fillers.
    sel = SmartFrameSelector(Settings())
    imgs = [dish(seed=0)] * 12 + [dish(color=(30, 160, 60), seed=0)] * 12
    res = sel.select(build(sel, imgs), 8, smart=True)
    idxs = [f.frame_idx for f in res.frames]
    assert len(set(idxs)) == len(idxs)
    assert len(res.frames) == 2, len(res.frames)
    assert any('最多筛选出 2 张' in w for w in res.warnings), res.warnings


def test_revisited_scene_is_deduped_across_distance():
    # blue hold -> transition -> green hold -> transition -> blue hold:
    # the second blue hold must not re-enter as a "new" frame even though
    # its temporally nearest kept frame is green, and transition frames
    # must never be selected (stable mode backfills from stable members).
    sel = SmartFrameSelector(Settings(stable_window=4))
    imgs = [dish(seed=0)] * 8
    imgs += [transition(m) for m in (60, 120, 180)]
    imgs += [dish(color=(30, 160, 60), seed=0)] * 8
    imgs += [transition(m) for m in (60, 120, 180)]
    imgs += [dish(seed=0)] * 8
    res = sel.select(build(sel, imgs), 10, smart=True)
    chosen = {f.frame_idx for f in res.frames}
    assert not ({8, 9, 10, 19, 20, 21} & chosen)
    assert len(res.frames) == 2, sorted(chosen)
    assert any('最多筛选出 2 张' in w for w in res.warnings), res.warnings


def test_warning_when_video_shorter_than_requested():
    sel = SmartFrameSelector(Settings())
    imgs = [dish(seed=i) for i in range(4)]
    res = sel.select(build(sel, imgs), 10, smart=True)
    assert len(res.frames) == 4
    assert any('帧' in w for w in res.warnings)


def test_global_weak_gate_rejects_isolated_black_frames():
    sel = SmartFrameSelector(Settings())
    imgs = [dish(seed=i) for i in range(14)]
    imgs[7] = np.zeros((360, 480, 3), np.uint8)  # one covered/black frame
    cands = build(sel, imgs)
    gated = sel.global_weak_gate(cands)
    assert cands[7] not in gated
    assert len(gated) >= 13


def test_global_weak_gate_disabled_when_majority_is_odd():
    # Gate must not purge the real samples when most of the video is black.
    sel = SmartFrameSelector(Settings())
    imgs = [np.zeros((360, 480, 3), np.uint8) for _ in range(20)]
    imgs[3] = dish(seed=1)
    imgs[4] = dish(seed=2)
    cands = build(sel, imgs)
    gated = sel.global_weak_gate(cands)
    assert cands[3] in gated and cands[4] in gated


def test_empty_candidates_raises():
    sel = SmartFrameSelector(Settings())
    try:
        sel.select([], 5)
        assert False
    except InsufficientFramesError:
        pass
