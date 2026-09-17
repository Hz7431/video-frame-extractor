import numpy as np
import cv2
from app.config import Settings
from app.services.frame_selector import (
    Candidate, SmartFrameSelector, structural_similarity, SMALL_SIDE,
)


def sharp_dish_frame(seed=0, size=(480, 640)):
    rng = np.random.RandomState(seed)
    img = np.full((*size, 3), 235, np.uint8)  # bright lab background
    cv2.circle(img, (320, 240), 120, (40, 90, 200), -1)  # colored dish
    cv2.circle(img, (320, 240), 120, (20, 20, 20), 3)
    img[100:380, 200:440] = np.clip(
        img[100:380, 200:440].astype(int) + rng.randint(-8, 8, (280, 240, 3)),
        0, 255).astype(np.uint8)
    return img


def test_ssim_identity_and_dissimilar():
    a = sharp_dish_frame(1)
    g = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
    assert structural_similarity(g, g) > 0.999
    black = np.zeros_like(g)
    assert structural_similarity(g, black) < 0.2


def test_ssim_blurry_lower_than_sharp_pair():
    a = sharp_dish_frame(2)
    b = sharp_dish_frame(3)  # same dish, different noise -> near identical
    blurry = cv2.GaussianBlur(b, (31, 31), 0)
    ga = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
    gb = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY)
    gblur = cv2.cvtColor(blurry, cv2.COLOR_BGR2GRAY)
    assert structural_similarity(ga, gb) > structural_similarity(ga, gblur)


def test_build_candidate_downscales_and_metrics():
    sel = SmartFrameSelector(Settings())
    c = sel.build_candidate(sharp_dish_frame(), frame_idx=10, timestamp=0.5)
    assert max(c.gray_small.shape) <= SMALL_SIDE
    assert c.sharpness > 0
    assert 0 < c.brightness < 255
    assert c.contrast > 0


def test_sharp_frame_scores_higher_than_blurry():
    sel = SmartFrameSelector(Settings())
    sharp = sharp_dish_frame(5)
    blurry = cv2.GaussianBlur(sharp, (41, 41), 0)
    c_sharp = sel.build_candidate(sharp, 0, 0)
    c_blur = sel.build_candidate(blurry, 1, 1)
    sel.score_candidates([c_sharp, c_blur])
    assert c_sharp.quality > c_blur.quality
