# -*- coding: utf-8 -*-
"""Candidate-frame sampling through a single ffmpeg pass.

Why
---
The OpenCV path walks the whole stream with ``grab()`` (entropy decode of
every frame), then converts the wanted frames with ``retrieve()`` and encodes
them itself.  On the reference workload (HEVC, 1080x1920, 240 fps, 2260
frames) that costs ~20 s per video, and it is by far the largest part of a
task.  Measured on the same machine:

======================  ==========
path                    pass-1 time
======================  ==========
OpenCV grab + retrieve    ~20 s
ffmpeg software          ~11 s
ffmpeg + Intel QSV        ~6.6 s
======================  ==========

ffmpeg also applies the container rotation tag itself (autorotate), so the
frames it writes match what OpenCV returns - the caller still verifies the
first frame against OpenCV before trusting the batch.

The module is deliberately defensive: every failure (missing binary, unknown
codec, hardware decoder refusing the stream, truncated output) returns
``None`` so the caller falls back to the OpenCV implementation.
"""
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: Codecs with a hardware (Intel Quick Sync) decoder worth trying.
_HW_DECODERS = {'hevc': 'hevc_qsv', 'h264': 'h264_qsv'}

#: Remember which decoders failed so later videos do not pay for the retry.
_hw_failures: Dict[str, bool] = {}
_lock = threading.Lock()

#: Cost model used to pick the decoder order.  Measured on the reference
#: machine (1080x1920 HEVC, 2260 frames): Intel QSV needs ~1.9 s of one-off
#: device/session initialisation and then ~0.58 ns per pixel-frame, software
#: decoding has no setup cost but ~1.3 ns per pixel-frame.  Below ~1.2k
#: 1080p frames software wins, above it QSV wins.
_HW_SETUP_SEC = 1.9
_HW_NS_PER_PIXEL_FRAME = 0.58e-9
_SW_NS_PER_PIXEL_FRAME = 1.3e-9
#: Only prefer software when the estimate says it is clearly cheaper, so a
#: mis-calibrated machine still lands on the faster path.
_SW_MARGIN = 0.6


def prefer_software(total_frames: int, pixels: int) -> bool:
    """True when software decoding should be tried before the QSV decoder."""
    frames = max(0, int(total_frames))
    pixels = max(1, int(pixels))
    work = frames * pixels
    sw = work * _SW_NS_PER_PIXEL_FRAME
    hw = _HW_SETUP_SEC + work * _HW_NS_PER_PIXEL_FRAME
    return sw < hw * _SW_MARGIN


def _resolve(binary: str) -> Optional[str]:
    return shutil.which(binary) or (binary if os.path.isfile(binary) else None)


def available(ffmpeg_bin: str = 'ffmpeg') -> bool:
    """True when the ffmpeg binary can be used for sampling."""
    return _resolve(ffmpeg_bin) is not None


def probe_codec(video_path: str, ffprobe_bin: str = 'ffprobe') -> str:
    """Container codec name of the first video stream ('' when unknown)."""
    exe = _resolve(ffprobe_bin)
    if not exe or not os.path.isfile(video_path):
        return ''
    try:
        proc = subprocess.run(
            [exe, '-v', 'error', '-select_streams', 'v:0', '-show_entries',
             'stream=codec_name', '-of', 'json', video_path],
            capture_output=True, text=True, timeout=20)
        if proc.returncode != 0:
            return ''
        streams = (json.loads(proc.stdout or '{}').get('streams') or [])
        return str(streams[0].get('codec_name') or '').lower() if streams else ''
    except (OSError, ValueError, subprocess.SubprocessError):
        return ''


def qscale_for(quality: int) -> int:
    """Map a 0-100 JPEG quality to ffmpeg's 2-31 mjpeg qscale."""
    quality = max(1, min(100, int(quality)))
    if quality >= 92:
        return 2
    return max(2, min(31, int(round(31 - (quality - 40) * 0.55))))


def _count_jpegs(out_dir: str) -> int:
    try:
        return sum(1 for n in os.listdir(out_dir) if n.endswith('.jpg'))
    except OSError:
        return 0


def _wipe(out_dir: str) -> None:
    """Remove every JPEG from an output directory (best effort)."""
    try:
        names = os.listdir(out_dir)
    except OSError:
        return
    for name in names:
        if name.endswith('.jpg'):
            try:
                os.remove(os.path.join(out_dir, name))
            except OSError:
                pass


def small_size(width: int, height: int, longest: int = 320) -> Tuple[int, int]:
    """Scaled (w, h) whose longest side is ``longest`` (aspect preserved).

    Mirrors ``SmartFrameSelector._downscale_*`` so the thumbnails ffmpeg
    writes can be fed to the selector without another resize.  Returns the
    original size when it already fits.
    """
    width, height = max(1, int(width)), max(1, int(height))
    long_side = max(width, height)
    if long_side <= longest:
        return width, height
    scale = longest / float(long_side)
    return max(2, int(round(width * scale))), max(2, int(round(height * scale)))


def _run_once(video_path: str, out_dir: str, step: int, qscale: int,
              decoder: Optional[str], ffmpeg_bin: str,
              expected: int, on_progress: Optional[Callable[[int, int], None]],
              cancelled: Optional[Callable[[], bool]],
              timeout: float,
              small_dir: Optional[str] = None,
              small_wh: Optional[Tuple[int, int]] = None) -> Tuple[bool, str]:
    """Run one extraction attempt.  Returns ``(ok, message)``."""
    pattern = os.path.join(out_dir, 'c_%05d.jpg')
    cmd = [ffmpeg_bin, '-hide_banner', '-loglevel', 'error', '-y']
    if decoder:
        cmd += ['-c:v', decoder]
        if decoder.endswith('_qsv'):
            # Deeper async queue: measured ~0.4 s faster on a 2260-frame HEVC
            # clip because the decoder keeps the iGPU busy while frames are
            # handed to the JPEG encoder.
            cmd += ['-async_depth', '4']
    if small_dir and small_wh:
        # One decode, two outputs: full-resolution candidates (the frames that
        # survive selection) plus small thumbnails used only for scoring.  The
        # selector never needs the full frame, so this removes ~200 full-size
        # JPEG decodes (~1.3 s) from every task.
        select = "select='not(mod(n\\,%d))'" % max(1, step)
        cmd += ['-i', video_path, '-filter_complex',
                '[0:v]%s,split=2[full][sm];[sm]scale=%d:%d:flags=area[small]'
                % (select, small_wh[0], small_wh[1]),
                '-map', '[full]', '-fps_mode', 'passthrough',
                '-q:v', str(qscale), pattern,
                '-map', '[small]', '-fps_mode', 'passthrough',
                '-q:v', '3', os.path.join(small_dir, 'c_%05d.jpg')]
    else:
        cmd += ['-i', video_path,
                '-vf', "select='not(mod(n\\,%d))'" % max(1, step),
                '-fps_mode', 'passthrough', '-q:v', str(qscale), pattern]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True)
    except OSError as exc:
        return False, f'无法启动 ffmpeg: {exc}'

    deadline = time.time() + timeout
    try:
        while proc.poll() is None:
            if cancelled is not None and cancelled():
                proc.kill()
                proc.wait(timeout=10)
                return False, 'cancelled'
            if time.time() > deadline:
                proc.kill()
                proc.wait(timeout=10)
                return False, 'timeout'
            if on_progress is not None:
                on_progress(_count_jpegs(out_dir), expected)
            time.sleep(0.25)
        stderr = (proc.stderr.read() or '')[-400:] if proc.stderr else ''
        proc.stderr and proc.stderr.close()
    except Exception as exc:  # noqa: BLE001 - never let sampling break a task
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        return False, f'ffmpeg 监控失败: {exc}'

    if proc.returncode != 0:
        return False, f'ffmpeg 退出码 {proc.returncode}: {stderr.strip()}'
    return True, ''


def extract_candidates(video_path: str, out_dir: str, step: int,
                       quality: int = 95, ffmpeg_bin: str = 'ffmpeg',
                       ffprobe_bin: str = 'ffprobe', use_hw: bool = True,
                       expected: int = 0,
                       on_progress: Optional[Callable[[int, int], None]] = None,
                       cancelled: Optional[Callable[[], bool]] = None,
                       timeout: float = 900.0,
                       small_dir: Optional[str] = None,
                       small_wh: Optional[Tuple[int, int]] = None,
                       total_frames: int = 0,
                       frame_pixels: int = 0
                       ) -> Optional[List[Tuple[int, str]]]:
    """Write every ``step``-th frame as a JPEG and return ``(index, path)``.

    Returns ``None`` when the fast path cannot be used; the caller then keeps
    its own OpenCV sampling.  The output directory is created by the caller
    and left untouched on failure so a fallback can reuse it.

    When ``small_dir`` / ``small_wh`` are given, a second set of thumbnails
    (same file names, ``small_wh`` pixels) is written in the *same* ffmpeg run
    for scoring; the caller can then map a candidate to its thumbnail with
    ``os.path.join(small_dir, os.path.basename(path))``.

    ``total_frames`` / ``frame_pixels`` only steer the decoder order: QSV
    carries a ~1.9 s one-off initialisation cost, so short clips are decoded
    in software instead (see :func:`prefer_software`).
    """
    exe = _resolve(ffmpeg_bin)
    if not exe or not os.path.isfile(video_path):
        return None
    step = max(1, int(step))
    expected = expected or 1
    os.makedirs(out_dir, exist_ok=True)
    if small_dir and small_wh:
        os.makedirs(small_dir, exist_ok=True)

    decoders: List[Optional[str]] = []
    codec = probe_codec(video_path, ffprobe_bin) if use_hw else ''
    hw = _HW_DECODERS.get(codec)
    if hw:
        with _lock:
            broken = _hw_failures.get(hw, False)
        if not broken:
            decoders.append(hw)
    decoders.append(None)          # software decode always available
    if (total_frames and frame_pixels
            and prefer_software(total_frames, frame_pixels)
            and len(decoders) > 1):
        # Short clip: the hardware session would cost more than it saves.
        decoders.reverse()
        logger.info('短视频（%d 帧）优先使用软件解码', total_frames)

    for decoder in decoders:
        if cancelled is not None and cancelled():
            return None
        started = time.time()
        ok, message = _run_once(video_path, out_dir, step, qscale_for(quality),
                                decoder, exe, expected, on_progress, cancelled,
                                timeout, small_dir=small_dir, small_wh=small_wh)
        if not ok:
            if decoder:
                with _lock:
                    _hw_failures[decoder] = True
                logger.info('ffmpeg 硬件解码 %s 不可用（%s），尝试下一个解码器',
                            decoder, message)
            else:
                logger.info('ffmpeg 软件解码失败：%s', message)
            _wipe(out_dir)
            if small_dir:
                _wipe(small_dir)
            continue
        files = sorted(n for n in os.listdir(out_dir) if n.endswith('.jpg'))
        if len(files) < max(1, int(expected * 0.6)):
            logger.info('ffmpeg 采样输出不足（%d/%d，解码器 %s），尝试下一个解码器',
                        len(files), expected, decoder or 'software')
            _wipe(out_dir)
            if small_dir:
                _wipe(small_dir)
            continue
        if small_dir and small_wh:
            thumbs = sorted(n for n in os.listdir(small_dir)
                            if n.endswith('.jpg'))
            if len(thumbs) != len(files):
                logger.info('ffmpeg 缩略图数量不一致（%d/%d），忽略缩略图',
                            len(thumbs), len(files))
                _wipe(small_dir)
                small_dir = None
        result = [(i * step, os.path.join(out_dir, name))
                  for i, name in enumerate(files)]
        logger.info('ffmpeg 采样完成：%d 帧，步长 %d，解码器 %s，缩略图 %s，'
                    '用时 %.2fs', len(result), step, decoder or 'software',
                    'yes' if small_dir and small_wh else 'no',
                    time.time() - started)
        return result
    return None
