import os
import cv2
import numpy as np
import pytest

from app.config import Settings
from app.extensions import init_app


def draw_dish(img, cx, color, blur=False):
    cv2.circle(img, (cx, img.shape[0] // 2), 90, color, -1)
    cv2.circle(img, (cx, img.shape[0] // 2), 90, (20, 20, 20), 3)
    if blur:
        img[:] = cv2.GaussianBlur(img, (31, 31), 0)


def make_video(path, frames=120, size=(640, 480), fps=30, pattern='segments'):
    """pattern='segments': stable dishes + a blurry moving middle section."""
    fourcc = cv2.VideoWriter_fourcc(*'mp4v')
    w = cv2.VideoWriter(path, fourcc, fps, size)
    for i in range(frames):
        img = np.full((size[1], size[0], 3), 235, np.uint8)
        if pattern == 'segments':
            if i < frames * 0.4:
                draw_dish(img, 180, (40, 90, 200))
            elif i < frames * 0.6:
                cx = 180 + int((i - frames * 0.4) / (frames * 0.2) * 280)
                draw_dish(img, cx, (40, 90, 200), blur=True)
            else:
                draw_dish(img, 460, (30, 160, 60))
        else:  # 'pan': dish moves every frame, never static
            draw_dish(img, 60 + int(i * (size[0] - 120) / max(1, frames - 1)),
                      (40, 90, 200))
            # Full-width moving occluder + changing frame label keep
            # adjacent-frame similarity below the stability threshold
            # (SSIM is translation-insensitive on flat scenes, a small
            # strip is not enough).
            y0 = (i * 37) % max(1, size[1] - 70)
            cv2.rectangle(img, (0, y0), (size[0], y0 + 70), (120, 100, 90), -1)
            cv2.putText(img, str(i), (size[0] // 4, size[1] - 30),
                        cv2.FONT_HERSHEY_SIMPLEX, 3, (0, 0, 0), 8)
        w.write(img)
    w.release()
    return path


@pytest.fixture
def settings(tmp_path):
    return Settings(data_folder=str(tmp_path / 'data'),
                    max_concurrent_tasks=1)


@pytest.fixture
def app(settings):
    from flask import Flask
    application = Flask(__name__)
    init_app(application, settings)
    return application
