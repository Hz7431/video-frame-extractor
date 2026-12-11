# -*- coding: utf-8 -*-
"""Media orientation (upright rotation) helpers.

Phone cameras frequently store a frame in landscape and attach a rotation
tag (MP4 ``side_data`` rotation / display matrix, MOV ``rotate`` tag, or the
image EXIF orientation).  Different OpenCV / FFmpeg builds behave differently:

* some apply the tag **automatically** when decoding every frame (the frame
  you retrieve is already upright, and ``CAP_PROP_FRAME_WIDTH/HEIGHT`` report
  the swapped, display dimensions);
* others leave the raw frame untouched and only expose the tag through
  ``CAP_PROP_ORIENTATION_META``.

Applying the tag a second time is the classic "upright frame turned
sideways" bug: the decoder already rotated it, and the pipeline rotates it
again.  This module decides, per video, whether a *manual* rotation is still
needed, so the same source works on both kinds of build.

Video pipeline
--------------
:func:`probe_video_rotation` compares the raw (stored) dimensions reported by
``ffprobe`` with the dimensions OpenCV reports.  For a 90/270 tag the two are
swapped when the decoder rotated automatically; in that case the manual
rotation is ``0``.  Otherwise the tag angle is returned for manual rotation.

Image pipeline
--------------
:func:`decode_image_bgr` reads bytes with ``cv2.imdecode`` and then applies
the EXIF orientation tag through Pillow's :func:`ImageOps.exif_transpose`, so
uploaded phone screenshots / photos are upright before detection.
"""
import json
import logging
import os
import subprocess
from typing import Optional, Tuple

import cv2
import numpy as np

logger = logging.getLogger(__name__)

#: cv2 rotation codes keyed by manual angle (degrees, same convention as the
#: previous pipeline: 90 = clockwise, 270 = counter-clockwise).
ROTATION_CODES = {
    90: cv2.ROTATE_90_CLOCKWISE,
    180: cv2.ROTATE_180,
    270: cv2.ROTATE_90_COUNTERCLOCKWISE,
}

#: Angles that swap width and height when applied.
_SWAP_ANGLES = {90, 270}


def _normalize_angle(value) -> int:
    """Coerce a raw rotation value (degrees, may be -90/270/None) to
    ``0/90/180/270``; anything that is not a multiple of 90 maps to 0."""
    try:
        angle = int(round(float(value)))
    except (TypeError, ValueError):
        return 0
    angle %= 360
    if angle not in ROTATION_CODES and angle != 0:
        return 0
    return angle


def _ffprobe_raw_stream(video_path: str, ffprobe_bin: str
                        ) -> Optional[Tuple[int, int, int]]:
    """Return ``(storage_width, storage_height, rotation)`` from ffprobe.

    ``rotation`` is normalised to 0/90/180/270.  Returns ``None`` when ffprobe
    is missing, fails, or cannot produce a video stream.
    """
    if not video_path or not os.path.isfile(video_path):
        return None
    try:
        proc = subprocess.run(
            [ffprobe_bin, '-v', 'error', '-select_streams', 'v:0',
             '-show_entries',
             'stream=width,height:stream_side_data=rotation'
             ':stream_tags=rotate',
             '-of', 'json', video_path],
            capture_output=True, text=True, timeout=20)
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout or '{}')
        streams = data.get('streams') or []
        if not streams:
            return None
        st = streams[0]
        sw, sh = st.get('width'), st.get('height')
        if not sw or not sh:
            return None
        rotation = 0
        side = st.get('side_data') or st.get('side_data_list') or []
        if isinstance(side, list) and side:
            rotation = side[0].get('rotation', rotation)
        tags = st.get('tags') or {}
        if not rotation and tags.get('rotate') is not None:
            rotation = tags['rotate']
        return int(sw), int(sh), _normalize_angle(rotation)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def probe_video_rotation(video_path: str, cap,
                         ffprobe_bin: str = 'ffprobe') -> int:
    """Return the manual rotation (0/90/180/270) still required to display
    ``cap`` upright.

    The value is ``0`` when the decoder has already applied the rotation tag,
    so frames are never rotated twice.  On any probe failure the caller falls
    back to the OpenCV meta property (legacy behaviour).
    """
    meta_prop = getattr(cv2, 'CAP_PROP_ORIENTATION_META', None)
    meta = 0
    if meta_prop is not None:
        try:
            meta = _normalize_angle(cap.get(meta_prop))
        except Exception:  # noqa: BLE001 - defensive: property unavailable
            meta = 0

    reported_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    reported_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)

    raw = _ffprobe_raw_stream(video_path, ffprobe_bin)
    if raw is not None:
        sw, sh, ff_rot = raw
        # Angle convention follows the OpenCV meta property (the legacy
        # cv2 rotation mapping); ffprobe rotation is used only to detect
        # whether a 90/270 tag is present and to read the stored dims.
        tag = meta or ff_rot
        if tag in _SWAP_ANGLES:
            # Decoder already rotated automatically iff the reported dims are
            # the swapped storage dims.
            already_swapped = (reported_w, reported_h) == (sh, sw)
            if already_swapped:
                logger.info('Video rotation %d already applied by decoder '
                            '(storage %dx%d -> %dx%d); no manual rotation.',
                            tag, sw, sh, reported_w, reported_h)
                return 0
            return tag
        # 180 keeps dimensions; ffprobe tag is trusted when present.
        return tag

    # ffprobe unavailable: use the OpenCV meta property.  If the reported
    # dims are already swapped for a 90/270 tag, the decoder rotated anyway.
    if meta in _SWAP_ANGLES and reported_w and reported_h:
        storage_is_portrait = reported_h > reported_w
        # Heuristic: a 90/270 meta on a build that auto-rotates reports the
        # swapped dims; without ffprobe we cannot know the storage dims, so
        # only skip the manual rotation when the frame looks upright already
        # (portrait for a held-phone sample) -- conservative fallback.
        if storage_is_portrait and meta in _SWAP_ANGLES:
            return 0
    return meta


def apply_rotation(frame: np.ndarray, rotation: int) -> np.ndarray:
    """Apply ``rotation`` (0/90/180/270) to a BGR frame; 0 returns it as-is."""
    code = ROTATION_CODES.get(_normalize_angle(rotation))
    if code is None:
        return frame
    return cv2.rotate(frame, code)


def upright_landscape_crop(bgr: np.ndarray):
    """Upright a landscape cuvette crop, choosing CW vs CCW from where the
    bright solution sits.

    A held cuvette portrait has the solution at the bottom.  When the same
    object is boxed sideways the crop is landscape; the solution is then
    either on the left or the right edge.  The bright-pixel column centroid
    decides which way rotates that edge to the bottom:

    * solution on the left  -> counter-clockwise 90 (270) puts it below;
    * solution on the right -> clockwise 90 (90) puts it below.

    Returns ``(rotated_bgr, applied_bool)``.  Portrait frames are untouched.
    """
    h, w = bgr.shape[:2]
    if h >= w:
        return bgr, False
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    cols = gray.sum(axis=0)
    total = float(cols.sum())
    if total <= 1e-6:
        return cv2.rotate(bgr, cv2.ROTATE_90_COUNTERCLOCKWISE), True
    centroid = float((cols * np.arange(w)).sum()) / total / w
    if centroid < 0.5:
        return cv2.rotate(bgr, cv2.ROTATE_90_COUNTERCLOCKWISE), True
    return cv2.rotate(bgr, cv2.ROTATE_90_CLOCKWISE), True


def rotate_crop(bgr: np.ndarray, mode: str):
    """Rotate a saved crop before writing it.

    ``mode='auto'`` uprights a landscape crop via
    :func:`upright_landscape_crop`; explicit ``90/180/270`` always apply that
    angle; ``none``/``0`` keep the crop as boxed.
    Returns ``(rotated_bgr, applied_bool)``.
    """
    mode = mode if mode in ('90', '180', '270', 'auto') else 'none'
    if mode == 'auto':
        return upright_landscape_crop(bgr)
    if mode in ('none', '0'):
        return bgr, False
    code = ROTATION_CODES[int(mode)]
    return cv2.rotate(bgr, code), True


#: A box counts as clearly landscape / portrait beyond this width:height ratio.
_ASPECT_EPS = 1.15


def bright_region_aspect(frame_bgr: np.ndarray, longest: int = 320) -> float:
    """Aspect (w/h) of the frame's bright core, used as a cheap sideways gate.

    Cuvette footage is dark with one bright object, so the extent of the
    bright columns / rows approximates the object's silhouette.  An upright
    cuvette gives a value well below 1, a sideways one well above 1.  This
    only decides whether it is worth loading the detector for
    :func:`content_rotation`; it never rotates anything by itself.
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return 0.0
    h, w = frame_bgr.shape[:2]
    scale = min(1.0, float(longest) / max(h, w))
    small = cv2.resize(frame_bgr, (max(2, int(w * scale)), max(2, int(h * scale))),
                       interpolation=cv2.INTER_LINEAR) if scale < 1.0 else frame_bgr
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
    level = max(40.0, float(np.percentile(gray, 97)))
    mask = gray >= level
    if int(mask.sum()) < 8:
        return 0.0
    cols = mask.sum(axis=0).astype(np.float32)
    rows = mask.sum(axis=1).astype(np.float32)
    col_on = np.nonzero(cols >= 0.25 * cols.max())[0]
    row_on = np.nonzero(rows >= 0.25 * rows.max())[0]
    if col_on.size == 0 or row_on.size == 0:
        return 0.0
    bw = float(col_on[-1] - col_on[0] + 1)
    bh = float(row_on[-1] - row_on[0] + 1)
    return bw / max(1.0, bh)


def _box_aspect(box) -> float:
    x1, y1, x2, y2 = box
    return float(max(1.0, x2 - x1)) / float(max(1.0, y2 - y1))


def content_rotation(frame_bgr: np.ndarray, detector,
                     conf_thres: float = 0.35,
                     min_gain: float = 0.15) -> Tuple[int, str]:
    """Rotation still needed because the *content* is sideways.

    Metadata is authoritative when a rotation tag exists, but plenty of clips
    (editor exports, screen recordings, re-encoded phone videos) carry no tag
    at all while the cuvette is filmed lying down.  This inspects one frame:

    * identity view first -- a confident portrait box means "already upright";
    * a confident landscape box, or no box at all, triggers the 90 / 270
      views; the winning view decides whether a rotation is needed;
    * the direction comes from where the bright solution sits inside the box,
      so the liquid ends up at the bottom (same rule as
      :func:`upright_landscape_crop`).

    Returns ``(rotation, reason)``; ``rotation`` is 0 when nothing should be
    changed.  Never raises: any detector problem yields ``(0, '')``.
    """
    if frame_bgr is None or frame_bgr.size == 0 or detector is None:
        return 0, ''
    try:
        dets = detector.detect(frame_bgr, rotations=(0, 90, 270),
                               scales=(1.0,), conf_thres=conf_thres)
    except Exception as exc:  # noqa: BLE001 - orientation must never fail a task
        logger.info('content orientation probe failed: %s', exc)
        return 0, ''
    if not dets:
        return 0, ''

    best = max(dets, key=lambda d: d.conf)
    ident = [d for d in dets if d.rotation == 0]
    best_ident = max(ident, key=lambda d: d.conf) if ident else None

    # Already upright: a confident portrait box in the as-shot view.
    if best_ident is not None and best_ident.conf >= conf_thres \
            and _box_aspect(best_ident.box) <= 1.0 / _ASPECT_EPS:
        return 0, ''

    def _centroid_rotation(box, why):
        """CW / CCW from where the bright solution sits inside a landscape box."""
        x1, y1, x2, y2 = [int(round(v)) for v in box]
        h, w = frame_bgr.shape[:2]
        x1, y1 = max(0, min(w - 1, x1)), max(0, min(h - 1, y1))
        x2, y2 = max(x1 + 1, min(w, x2)), max(y1 + 1, min(h, y2))
        region = frame_bgr[y1:y2, x1:x2]
        if region.size == 0:
            return 0, ''
        cols = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY).astype(np.float32).sum(axis=0)
        total = float(cols.sum())
        if total <= 1e-6:
            return 0, ''
        centroid = float((cols * np.arange(cols.size)).sum()) / total / cols.size
        rotation = 270 if centroid < 0.5 else 90
        return rotation, ('%s（置信度 %.2f，溶液重心 %.2f），自动扶正 %d°'
                          % (why, best.conf, centroid, rotation))

    # A rotated view wins: the detector only sees the cuvette once the frame
    # is turned, so that same angle is what the outputs need.
    if best.rotation in (90, 270):
        if best_ident is not None and best.conf - best_ident.conf < min_gain \
                and _box_aspect(best_ident.box) < _ASPECT_EPS:
            # The as-shot view is just as good and not clearly landscape.
            return 0, ''
        return best.rotation, ('画面内容判定比色皿横置（旋转 %d° 后检出，置信度 %.2f），'
                               '自动扶正 %d°' % (best.rotation, best.conf, best.rotation))

    # The as-shot view already detects it, but the box is landscape: the
    # cuvette lies down, so upright it by the solution position.
    if best_ident is not None and _box_aspect(best_ident.box) >= _ASPECT_EPS:
        return _centroid_rotation(best_ident.box, '画面内容判定比色皿横置')
    return 0, ''


def decode_image_bgr(data: bytes) -> Optional[np.ndarray]:
    """Decode image bytes to BGR, applying the EXIF orientation tag.

    Returns ``None`` when the bytes cannot be decoded.  Pillow is optional:
    if it is missing or the image carries no EXIF tag, the raw cv2 decode
    result is returned untouched.
    """
    arr = np.frombuffer(data, np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return None
    try:
        import io
        from PIL import Image, ImageOps

        pil = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
        rgb = np.asarray(pil.convert('RGB'))
        img = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    except Exception:  # noqa: BLE001 - keep the cv2 decode on any failure
        pass
    return img
