# -*- coding: utf-8 -*-
"""
Acceleration probe: pick the best ONNX Runtime engine at runtime.

Single GPU engine through DirectML (``DmlExecutionProvider``): works on
NVIDIA, AMD and Intel GPUs under Windows 10+ without bundling the ~1.5 GB
CUDA runtime.  When no GPU is available it falls back to a CPU engine that
uses an INT8-quantized model (typically ~2x faster than the FP32 CPU).

The probe runs once on a background thread so app startup never blocks;
the result is cached and exposed to both the console banner and the web UI.
"""
import json
import os
import re
import subprocess
import threading
import time
from typing import Dict, List, Optional

import numpy as np

try:
    import onnxruntime as ort
    _HAS_ORT = True
except ImportError:  # onnxruntime is optional; cv2.dnn is the fallback engine
    ort = None
    _HAS_ORT = False


def is_available() -> bool:
    """True when ONNX Runtime can be imported in this process."""
    return _HAS_ORT

DML_PROVIDER = "DmlExecutionProvider"
CPU_PROVIDER = "CPUExecutionProvider"

# Display adapters that are virtual / remote / software, not usable GPUs.
_VIRTUAL_RE = re.compile(
    r"virtual|remote|hyper-v|hyperv|basic render|microsoft basic|"
    r"parallels|vmware|citrix|gameviewer|indirect|mirror|duet|"
    r"spacedesk|parsec|sunshine|moonlight|rdp|usb display|secondary|"
    r"virtual display|cloud|android emulator|bluestacks", re.I)

_NVIDIA_RE = re.compile(r"nvidia|geforce|quadro|tesla|rtx|gtx|titans?", re.I)
_AMD_RE = re.compile(r"amd|radeon|advanced micro|rx\s?\d", re.I)
_INTEL_DISCRETE_RE = re.compile(r"intel\(r\)\s*arc|arc\s?[a ]", re.I)
_INTEL_RE = re.compile(r"intel|iris|uhd|hd graphics|arc", re.I)


def _vendor_for(name: str) -> str:
    if _NVIDIA_RE.search(name):
        return "nvidia"
    if _AMD_RE.search(name):
        return "amd"
    if _INTEL_RE.search(name):
        return "intel"
    return "other"


def _gpus_from_registry() -> List[str]:
    """Display adapter names from the display class registry (fast, stdlib)."""
    try:
        import winreg
    except ImportError:
        return []
    names = []
    class_guid = r"SYSTEM\CurrentControlSet\Control\Class" \
                 r"\{4d36e968-e325-11ce-bfc1-08002be10318}"
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, class_guid)
    except OSError:
        return []
    i = 0
    while True:
        try:
            sub = winreg.EnumKey(key, i)
        except OSError:
            break
        i += 1
        if not sub.isdigit():
            continue
        try:
            sk = winreg.OpenKey(key, sub)
            desc, _ = winreg.QueryValueEx(sk, "DriverDesc")
            if desc:
                names.append(str(desc).strip())
        except OSError:
            pass
    return names


def enumerate_gpus() -> List[str]:
    """Physical GPU names (registry first; WMI/PowerShell only as fallback)."""
    names = _gpus_from_registry()
    if names:
        return names
    cmd = [
        "powershell", "-NoProfile", "-Command",
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
        "Get-CimInstance Win32_VideoController | "
        "ForEach-Object { $_.Name }",
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=15,
                             encoding="utf-8", errors="ignore")
        names = [ln.strip() for ln in out.stdout.splitlines() if ln.strip()]
    except Exception:
        names = []
    if names:
        return names
    try:
        out = subprocess.run(
            ["wmic", "path", "win32_VideoController", "get", "name"],
            capture_output=True, timeout=15, encoding="utf-8",
            errors="ignore")
        lines = [ln.strip() for ln in out.stdout.splitlines()]
        return [ln for ln in lines if ln and ln.lower() != "name"]
    except Exception:
        return []


def pick_primary_gpu(names: List[str]) -> Optional[str]:
    """Choose the discrete GPU; fall back to an Intel iGPU; skip virtual."""
    physical = [n for n in names if not _VIRTUAL_RE.search(n)]
    if not physical:
        return None
    # Discrete vendors first.
    for n in physical:
        if _NVIDIA_RE.search(n) or _AMD_RE.search(n) or _INTEL_DISCRETE_RE.search(n):
            return n
    return physical[0]


def _can_use_dml(model_path: str) -> bool:
    if not _HAS_ORT or DML_PROVIDER not in ort.get_available_providers():
        return False
    if not os.path.isfile(model_path):
        return False
    try:
        sess = ort.InferenceSession(
            model_path,
            providers=[DML_PROVIDER, CPU_PROVIDER])
        return DML_PROVIDER in sess.get_providers()
    except Exception:
        return False


def _bench(model_path: str, providers: List[str], n: int = 3,
           size: int = 640) -> float:
    if not _HAS_ORT:
        raise RuntimeError("onnxruntime unavailable")
    sess = ort.InferenceSession(model_path, providers=providers)
    inp = sess.get_inputs()[0].name
    x = np.random.rand(1, 3, size, size).astype(np.float32)
    for _ in range(2):
        sess.run(None, {inp: x})
    t = time.time()
    for _ in range(n):
        sess.run(None, {inp: x})
    return (time.time() - t) / n


def _bench_legacy_cv2(onnx_path: str, n: int = 3, size: int = 640) -> float:
    """Benchmark the original cv2.dnn engine (pre-upgrade baseline)."""
    from .cuvette_detector import CuvetteDetector
    det = CuvetteDetector(onnx_path, class_names=["item"], input_size=size)
    det._ensure_loaded()
    x = np.random.rand(1, 3, size, size).astype(np.float32)
    det._net.setInput(x)
    for _ in range(2):
        det._net.forward()
    t = time.time()
    for _ in range(n):
        det._net.forward()
    dt = (time.time() - t) / n
    det.close()
    return dt


def _int8_path_for(fp32_path: str) -> str:
    cand = os.path.join(os.path.dirname(fp32_path), "item_int8.onnx")
    return cand if os.path.isfile(cand) else fp32_path


def probe(fp32_model_path: str) -> Dict[str, object]:
    """Run the detection + benchmark and return the AccelInfo dict."""
    all_gpus = enumerate_gpus()
    gpu_name = pick_primary_gpu(all_gpus)
    if not _HAS_ORT:
        # No ONNX Runtime -> only the cv2.dnn fallback engine is usable.
        return {
            "ready": True, "engine": "cpu", "device_kind": "cpu",
            "provider": "cv2.dnn", "providers": ["cv2.dnn"],
            "gpu_name": None, "gpu_vendor": None, "all_gpus": all_gpus,
            "model_file": fp32_model_path, "use_int8": False,
            "baseline_cpu_sec": 0.0, "legacy_cpu_sec": 0.0,
            "engine_sec": 0.0, "speedup": 1.0,
            "headline": "已启用 CPU 推理",
            "detail": "（onnxruntime 未安装，使用内置 OpenCV 引擎）",
        }
    force_cpu = os.environ.get('VFE_FORCE_CPU', '').lower() in (
        '1', 'true', 'yes')
    dml_available = (bool(gpu_name) and not force_cpu
                     and DML_PROVIDER in ort.get_available_providers())

    # Legacy baseline: FP32 CPU (the pre-upgrade speed).
    try:
        baseline = _bench(fp32_model_path, [CPU_PROVIDER])
    except Exception:
        baseline = 0.0

    # GPU path: DirectML. The benchmark itself is the availability test.
    dml_sec = None
    if dml_available and os.path.isfile(fp32_model_path):
        try:
            dml_sec = _bench(fp32_model_path,
                             [DML_PROVIDER, CPU_PROVIDER])
        except Exception:
            dml_sec = None
    if dml_sec is not None and baseline > 0 and dml_sec < baseline:
        speedup = max(1.0, baseline / dml_sec)
        vendor = _vendor_for(gpu_name)
        return {
            "ready": True,
            "engine": "gpu",
            "device_kind": "gpu",
            "provider": DML_PROVIDER,
            "providers": [DML_PROVIDER, CPU_PROVIDER],
            "gpu_name": gpu_name,
            "gpu_vendor": vendor,
            "all_gpus": all_gpus,
            "model_file": fp32_model_path,
            "use_int8": False,
            "baseline_cpu_sec": round(baseline, 4),
            "engine_sec": round(dml_sec, 4),
            "speedup": round(speedup, 1),
            "headline": f"检测到 {gpu_name}，已启用 GPU（DirectML）加速",
            "detail": f"预计比纯 CPU 快约 {speedup:.1f} 倍",
        }

    # CPU path: INT8 model if available.
    int8_path = _int8_path_for(fp32_model_path)
    use_int8 = int8_path != fp32_model_path
    try:
        engine_sec = _bench(int8_path, [CPU_PROVIDER])
    except Exception:
        engine_sec = 0.0
    # Compare against the original cv2.dnn engine (the real "old version").
    legacy = 0.0
    if use_int8 and os.path.isfile(fp32_model_path):
        try:
            legacy = _bench_legacy_cv2(fp32_model_path)
        except Exception:
            legacy = 0.0
    if engine_sec > 0 and legacy > 0:
        speedup = max(1.0, legacy / engine_sec)
    elif engine_sec > 0:
        speedup = max(1.0, baseline / engine_sec)
    else:
        speedup = 2.0 if use_int8 else 1.0
    if use_int8:
        headline = "未检测到独立显卡，已启用 CPU 多线程 + INT8 量化"
        detail = f"预计比旧版纯 CPU 快约 {speedup:.1f} 倍"
    else:
        headline = "未检测到独立显卡，已启用 CPU 多线程加速"
        detail = "推理已用多线程优化"
    return {
        "ready": True,
        "engine": "cpu",
        "device_kind": "cpu",
        "provider": CPU_PROVIDER,
        "providers": [CPU_PROVIDER],
        "gpu_name": None,
        "gpu_vendor": None,
        "all_gpus": all_gpus,
        "model_file": int8_path,
        "use_int8": use_int8,
        "baseline_cpu_sec": round(baseline, 4),
        "legacy_cpu_sec": round(legacy, 4),
        "engine_sec": round(engine_sec, 4),
        "speedup": round(speedup, 1),
        "headline": headline,
        "detail": detail,
    }


class AccelManager:
    """Holds the one-shot probe result, computed off the startup thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread = None  # type: Optional[threading.Thread]
        self._info = {"ready": False}  # type: Dict[str, object]

    def start(self, fp32_model_path: str) -> None:
        with self._lock:
            if self._thread is not None:
                return
            t = threading.Thread(target=self._run,
                                 args=(fp32_model_path,), daemon=True)
            self._thread = t
            t.start()

    def _run(self, fp32_model_path: str) -> None:
        try:
            info = probe(fp32_model_path)
        except Exception as exc:  # never break startup if the probe fails
            info = {
                "ready": True, "engine": "cpu", "device_kind": "cpu",
                "provider": CPU_PROVIDER, "providers": [CPU_PROVIDER],
                "gpu_name": None, "gpu_vendor": None, "all_gpus": [],
                "model_file": fp32_model_path, "use_int8": False,
                "baseline_cpu_sec": 0.0, "engine_sec": 0.0,
                "speedup": 1.0,
                "headline": "已启用 CPU 加速",
                "detail": str(exc)[:120],
            }
        with self._lock:
            self._info = info

    @property
    def info(self) -> Dict[str, object]:
        with self._lock:
            return dict(self._info)

    def wait(self, timeout: float = 20.0) -> Dict[str, object]:
        t = self._thread
        if t is not None:
            t.join(timeout)
        return self.info


_manager = AccelManager()


def start_probe(fp32_model_path: str) -> None:
    _manager.start(fp32_model_path)


def get_info() -> Dict[str, object]:
    return _manager.info


def wait_for_info(timeout: float = 20.0) -> Dict[str, object]:
    return _manager.wait(timeout)
