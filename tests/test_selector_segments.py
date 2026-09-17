import numpy as np
import cv2
from app.config import Settings
from app.services.frame_selector import SmartFrameSelector, Candidate


def make_candidate(sel, idx, img):
    return sel.build_candidate(img, idx, timestamp=idx * 0.1)


def dish(color=(40, 90, 200), noise_seed=0):
    """Lab dish on a bright, subtly-noisy background (realistic sensor noise)."""
    rng = np.random.RandomState(noise_seed)
    img = np.full((360, 480, 3), 235, np.uint8)
    cv2.circle(img, (240, 180), 100, color, -1)
    cv2.circle(img, (240, 180), 100, (20, 20, 20), 3)
    img = np.clip(img.astype(int) + rng.randint(-2, 2, img.shape),
                  0, 255).astype(np.uint8)
    return img


def shifted_dish():
    """Dish moved far away + hand/table bands = realistic transition frame."""
    rng = np.random.RandomState(0)
    img = np.full((360, 480, 3), 235, np.uint8)
    cv2.rectangle(img, (0, 0), (480, 40), (150, 120, 100), -1)
    cv2.rectangle(img, (0, 240), (480, 360), (150, 120, 100), -1)
    cv2.circle(img, (60, 300), 100, (40, 90, 200), -1)
    img = np.clip(img.astype(int) + rng.randint(-2, 2, img.shape),
                  0, 255).astype(np.uint8)
    return img


def obstruction():
    """Hand-like full-frame coverage."""
    rng = np.random.RandomState(0)
    img = np.full((360, 480, 3), 235, np.uint8)
    cv2.rectangle(img, (0, 0), (480, 360), (90, 110, 140), -1)
    img = np.clip(img.astype(int) + rng.randint(-2, 2, img.shape),
                  0, 255).astype(np.uint8)
    return img


def moving_dish(i):
    """Continuous motion: sliding dish + occluder sweeping different rows.

    SSIM is translation-invariant for stationary textures, so pure sliding
    stays above the stability threshold; adding a per-frame moving occluder
    (hand/object passing through) models the real 'never holds still' case.
    """
    rng = np.random.RandomState(i)
    img = np.full((360, 480, 3), 235, np.uint8)
    cv2.circle(img, (30 + i * 45, 160), 100, (40, 90, 200), -1)
    cv2.putText(img, str(i), (150, 330), cv2.FONT_HERSHEY_SIMPLEX,
                4, (0, 0, 0), 8)
    y0 = (i * 37) % 270
    cv2.rectangle(img, (0, y0), (480, y0 + 70), (120, 100, 90), -1)
    img = np.clip(img.astype(int) + rng.randint(-3, 3, img.shape),
                  0, 255).astype(np.uint8)
    return img


def test_pairwise_similarity_flags_transition():
    sel = SmartFrameSelector(Settings(stability_threshold=0.82))
    cands = [make_candidate(sel, i, dish(noise_seed=i)) for i in range(6)]
    cands.append(make_candidate(sel, 6, shifted_dish()))
    sel.fill_pairwise_similarity(cands)
    assert all(c.sim_prev >= 0.9 for c in cands[:-1])
    # The moved-dish frame must fall below the stability threshold.
    assert cands[-1].sim_prev < sel.settings.stability_threshold


def test_stable_segments_basic_and_trim():
    sel = SmartFrameSelector(Settings(stable_window=4))
    # 6 stable, 2 transition, 5 stable
    imgs = [dish(noise_seed=i) for i in range(6)]
    imgs += [shifted_dish(), obstruction()]
    imgs += [dish(color=(30, 160, 60), noise_seed=i) for i in range(5)]
    cands = [make_candidate(sel, i, imgs[i]) for i in range(len(imgs))]
    sel.fill_pairwise_similarity(cands)
    segments = sel.stable_segments(cands)
    assert segments, 'expected at least one stable segment'
    # No segment may contain the transition frames (indices 5,6,7);
    # segments are trimmed one candidate inward at each edge.
    covered = {i for s, e in segments for i in range(s, e + 1)}
    assert not (covered & {5, 6, 7})
    assert covered & {1, 2, 3, 4}   # first stable region represented


def test_stable_segments_none_when_all_moving():
    sel = SmartFrameSelector(Settings(stable_window=4))
    cands = [make_candidate(sel, i, moving_dish(i)) for i in range(10)]
    sel.fill_pairwise_similarity(cands)
    assert sel.stable_segments(cands) == []


def test_consistency_filter_removes_obstruction():
    sel = SmartFrameSelector(Settings())
    good = [make_candidate(sel, i, dish(noise_seed=i)) for i in range(8)]
    bad = make_candidate(sel, 99, obstruction())
    kept = sel.consistency_filter(good + [bad])
    assert bad not in kept
    assert len(kept) == 8


def test_consistency_filter_keeps_consistent_set_when_all_diverse():
    # No single bad frame: gate must not wipe a normal stable segment.
    sel = SmartFrameSelector(Settings())
    cands = [make_candidate(sel, i, dish(noise_seed=i)) for i in range(6)]
    kept = sel.consistency_filter(cands)
    assert len(kept) >= 5
