"""
Model registry: manage user-uploaded YOLO ONNX weights (data/models).

The built-in cuvette model (app/models/cuvette.onnx) is always available
as ``builtin_cuvette``.  Users may upload their own trained weights:

- ``.onnx`` is used directly (YOLOv8/v9/v11- or YOLOv5-style export, see
  cuvette_detector module docstring);
- ``.pt`` is converted to ONNX on the fly with a bundled CPU-only
  ultralytics/torch, so the frozen exe accepts raw ``.pt`` checkpoints
  directly. Class labels embedded in the checkpoint are auto-recognised.

Every upload is probed with one forward pass so the manifest stores the
true output layout, class count and letterbox size.
"""
import json
import os
import shutil
import threading
import time
import uuid
from typing import Dict, List, Optional, Sequence

import numpy as np

from ..config import Settings
from . import accel
from .cuvette_detector import (
    CuvetteDetector, ModelFormatError, infer_input_size,
)
from .ort_detector import ORTDetector

BUILTIN_MODEL_ID = 'builtin_cuvette'
ALLOWED_EXTS = ('.onnx', '.pt')


class ModelRegistryError(RuntimeError):
    """User-facing error from the model registry."""


def probe_model(path: str, input_size: int = 640) -> Dict[str, object]:
    """Run one forward pass and report (layout, class count, input size).

    The returned input size is recovered from the anchor count whenever it
    maps to an integer multiple of 32 (both layouts), else ``input_size``.
    """
    det = CuvetteDetector(path, class_names=['probe'], input_size=input_size)
    try:
        det._ensure_loaded()
        blob = np.zeros((1, 3, input_size, input_size), np.float32)
        det._net.setInput(blob)
        raw = np.asarray(det._net.forward())[0]
        if raw.shape[0] > raw.shape[1]:
            fmt, nc, anchors = 'v5', raw.shape[1] - 5, raw.shape[0]
        else:
            fmt, nc, anchors = 'v8', raw.shape[0] - 4, raw.shape[1]
        if nc < 1:
            raise ModelFormatError(
                f'model output has no class channels (cols={raw.shape[1]})')
        detected = infer_input_size(anchors, fmt)
        return {'format': fmt, 'n_classes': int(nc),
                'imgsz': detected or int(input_size), 'n_anchors': int(anchors)}
    finally:
        det.close()


def _atomic_write_json(path: str, data: dict) -> None:
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


class ModelRegistry:
    """Thread-safe registry of YOLO models backed by data/models/."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.dir = settings.model_folder
        self.manifest_path = os.path.join(self.dir, 'manifest.json')
        # Reentrant: _save() is called from inside other locked sections.
        self._lock = threading.RLock()
        self._records = {}  # type: Dict[str, dict]
        # One lazily-loaded detector per model. cv2.dnn.Net is expensive to
        # construct (12 MB model copy + readNetFromONNX) and is not
        # thread-safe; CuvetteDetector serialises inference internally and
        # accepts per-call confidence thresholds, so a single cached
        # instance serves every request. Keyed by model id only.
        self._detectors = {}  # type: Dict[str, CuvetteDetector]
        self._detector_lock = threading.Lock()
        self._load()

    # ------------------------------------------------------------------
    # persistence
    # ------------------------------------------------------------------

    def _load(self) -> None:
        os.makedirs(self.dir, exist_ok=True)
        self._records = {}
        if os.path.isfile(self.manifest_path):
            try:
                with open(self.manifest_path, encoding='utf-8') as f:
                    data = json.load(f)
                for rec in data.get('models', []):
                    if isinstance(rec, dict) and rec.get('id'):
                        self._records[rec['id']] = rec
            except (ValueError, OSError):
                pass  # corrupted manifest -> rebuild from scratch
        self._ensure_builtin()
        # drop records whose files vanished
        for rid in list(self._records):
            rec = self._records[rid]
            if not rec.get('is_builtin') and not os.path.isfile(rec.get('path', '')):
                del self._records[rid]
        self._save()

    def _ensure_builtin(self) -> None:
        now = _now_iso()
        builtin = {
            'id': BUILTIN_MODEL_ID,
            'name': '内置默认模型 (item.onnx)',
            'is_builtin': True,
            'path': self.settings.cuvette_model_path,
            'class_names': list(self.settings.cuvette_class_names),
            'imgsz': 640,
            'format': 'v8',
            'created_at': now,
            'default': False,
            'warning': None,
        }
        old = self._records.get(BUILTIN_MODEL_ID)
        if old:
            old.update({k: v for k, v in builtin.items()
                        if k not in ('default', 'created_at')})
            builtin = old
        self._records[BUILTIN_MODEL_ID] = builtin
        if not any(r.get('default') for r in self._records.values()):
            self._records[BUILTIN_MODEL_ID]['default'] = True

    def _save(self) -> None:
        with self._lock:
            _atomic_write_json(self.manifest_path,
                               {'models': list(self._records.values())})

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------

    @staticmethod
    def _public(rec: dict) -> dict:
        return {
            'id': rec['id'],
            'name': rec.get('name') or rec['id'],
            'is_builtin': bool(rec.get('is_builtin')),
            'class_names': list(rec.get('class_names', [])),
            'imgsz': int(rec.get('imgsz', 640)),
            'format': rec.get('format', 'v8'),
            'size_mb': rec.get('size_mb'),
            'created_at': rec.get('created_at'),
            'default': bool(rec.get('default')),
            'warning': rec.get('warning'),
            'n_classes': len(rec.get('class_names', [])),
        }

    def list(self) -> List[dict]:
        recs = sorted(self._records.values(),
                      key=lambda r: (not r.get('is_builtin'), r['id']))
        return [self._public(r) for r in recs]

    @staticmethod
    def pt_supported() -> bool:
        """Whether raw ``.pt`` checkpoints can be converted in this build.

        The conversion needs torch + ultralytics; the small pure-CPU
        distribution ships without them to stay small.
        """
        try:
            import torch  # noqa: F401
            import ultralytics  # noqa: F401
            return True
        except Exception:
            return False

    def get(self, model_id: str) -> dict:
        rec = self._records.get(model_id)
        if not rec:
            raise ModelRegistryError(f'未知模型: {model_id}')
        return rec

    def get_default(self) -> dict:
        for rec in self._records.values():
            if rec.get('default'):
                return rec
        return self.get(BUILTIN_MODEL_ID)

    def detector(self, model_id: Optional[str] = None,
                 conf_thres: Optional[float] = None,
                 iou_thres: Optional[float] = None):
        """Return the cached detector for a model (lazily loaded once).

        The detector is shared and keyed only by the model; pass the desired
        confidence/IoU to ``detect(...)`` per call instead of rebuilding the
        network for every threshold or request.
        """
        rec = self.get(model_id) if model_id else self.get_default()
        rid = rec['id']
        with self._detector_lock:
            det = self._detectors.get(rid)
            if det is None:
                det = self._build_detector(rec)
                self._detectors[rid] = det
            return det

    def _build_detector(self, rec: dict):
        """ONNX Runtime engine (GPU/CPU chosen by accel), cv2.dnn fallback."""
        common = dict(
            conf_thres=self.settings.crop_conf_threshold,
            iou_thres=self.settings.crop_iou_threshold,
            class_names=rec.get('class_names'),
            input_size=int(rec.get('imgsz', 640)),
        )
        try:
            info = accel.get_info()
            if not info.get('ready'):
                info = accel.wait_for_info(timeout=15)
            if not accel.is_available() or info.get('provider') == 'cv2.dnn':
                return CuvetteDetector(rec['path'], **common)
            providers = info.get('providers') or ['CPUExecutionProvider']
            path = ((info.get('model_file') if rec.get('is_builtin')
                     else rec['path']) or rec['path'])
            if not os.path.isfile(path):
                path = rec['path']
            return ORTDetector(path, providers=providers, **common)
        except Exception:
            return CuvetteDetector(rec['path'], **common)

    def _drop_detector(self, model_id: str) -> None:
        """Release and remove a cached detector (called on model delete)."""
        with self._detector_lock:
            det = self._detectors.pop(model_id, None)
        if det is not None:
            det.close()

    # ------------------------------------------------------------------
    # mutations
    # ------------------------------------------------------------------

    def add(self, *, filename: str, file_path: str,
            name: Optional[str] = None,
            class_names: Optional[Sequence[str]] = None,
            imgsz: int = 640) -> dict:
        ext = os.path.splitext(filename)[1].lower()
        if ext not in ALLOWED_EXTS:
            raise ModelRegistryError(
                f'仅支持 .onnx / .pt 权重文件（收到 {ext or "未知格式"}）')
        model_id = uuid.uuid4().hex[:12]
        rec_dir = os.path.join(self.dir, model_id)
        os.makedirs(rec_dir, exist_ok=True)
        try:
            stored = os.path.join(rec_dir, 'model' + ext)
            shutil.copy2(file_path, stored)

            pt_names = []  # class labels embedded in the .pt checkpoint
            if ext == '.pt':
                stored, pt_names = self._convert_pt(stored, int(imgsz))
            probe = probe_model(stored, int(imgsz))
            fmt = probe['format']
            nc = int(probe['n_classes'])
            probed_size = int(probe['imgsz'])

            # Class-name priority: explicitly supplied names > the labels
            # stored inside the .pt checkpoint > generic class0..classN.
            names = [str(c).strip() for c in (class_names or []) if str(c).strip()]
            if not names and pt_names:
                names = [str(c).strip() for c in pt_names if str(c).strip()]
            warning = None
            if names and len(names) != nc:
                warning = f'类别名数量({len(names)})与模型输出类别数({nc})不一致'
                if len(names) < nc:
                    names = names + [f'class{i}' for i in range(len(names), nc)]
                else:
                    names = names[:nc]
                warning += f'，已按 {nc} 个处理。'
            elif not names:
                names = [f'class{i}' for i in range(nc)]

            rec = {
                'id': model_id,
                'name': (name or os.path.splitext(filename)[0]).strip()[:80]
                or f'model-{model_id}',
                'is_builtin': False,
                'path': stored,
                'class_names': names,
                'imgsz': int(probed_size),
                'format': fmt,
                'created_at': _now_iso(),
                'default': False,
                'warning': (warning or '').strip() or None,
                'size_mb': round(os.path.getsize(stored) / (1024 * 1024), 2),
            }
            with self._lock:
                self._records[model_id] = rec
                self._save()
            return rec
        except ModelFormatError as e:
            shutil.rmtree(rec_dir, ignore_errors=True)
            raise ModelRegistryError(f'模型格式无法识别: {e}') from e
        except ModelRegistryError:
            shutil.rmtree(rec_dir, ignore_errors=True)
            raise
        except Exception as e:  # defensive: never leave half-registered files
            shutil.rmtree(rec_dir, ignore_errors=True)
            raise ModelRegistryError(f'模型注册失败: {e}') from e

    @staticmethod
    def _convert_pt(pt_path: str, imgsz: int = 640):
        """Convert a .pt to .onnx with ultralytics (CPU only).

        Returns ``(onnx_path, class_names)`` where ``class_names`` is the
        ordered label list stored inside the checkpoint (``model.names``),
        used to auto-recognise classes when the user does not type them.

        Works inside the frozen exe, which ships a CPU-only torch build
        (CUDA/cuDNN are absent). Export is forced onto CPU -- it only runs
        one trace, so no GPU is needed.
        """
        # Never let ultralytics auto pip-install anything inside the frozen
        # exe (there is no pip; it would spawn the GUI executable and hang).
        # Missing optional packages (onnxruntime/lap) are only warnings;
        # the ONNX export itself needs just torch/onnx/onnxslim.
        os.environ.setdefault('YOLO_AUTOINSTALL', 'false')
        try:
            from ultralytics import YOLO  # noqa: PLC0415
        except ImportError as e:
            raise ModelRegistryError(
                '当前环境缺少 ultralytics/torch，无法把 .pt 转为 .onnx。'
                '请改用已导出的 .onnx 模型，或在完整环境重新打包。') from e
        model = YOLO(pt_path)
        # Read labels from the checkpoint before exporting. model.names is a
        # {class_index: label} dict (indices may be ints or numeric strings).
        pt_names = []
        try:
            raw_names = getattr(model, 'names', None) or {}
            if isinstance(raw_names, dict):
                indexed = []
                for k, v in raw_names.items():
                    try:
                        indexed.append((int(k), str(v)))
                    except (TypeError, ValueError):
                        continue
                indexed.sort(key=lambda kv: kv[0])
                pt_names = [v for _, v in indexed]
        except Exception:  # noqa: BLE001 - labels are optional
            pt_names = []
        out = model.export(format='onnx', imgsz=imgsz, opset=12,
                          device='cpu', simplify=True)
        onnx_path = str(out)
        if not os.path.isfile(onnx_path):
            raise ModelRegistryError('ultralytics 导出 ONNX 失败：未生成文件')
        dst = os.path.join(os.path.dirname(pt_path), 'model.onnx')
        os.replace(onnx_path, dst)
        return dst, pt_names

    def delete(self, model_id: str) -> None:
        with self._lock:
            rec = self._records.get(model_id)
            if not rec:
                raise ModelRegistryError(f'未知模型: {model_id}')
            if rec.get('is_builtin'):
                raise ModelRegistryError('内置模型不可删除')
            was_default = rec.get('default')
            del self._records[model_id]
            self._drop_detector(model_id)
            shutil.rmtree(os.path.join(self.dir, model_id), ignore_errors=True)
            if was_default:
                self._ensure_builtin()
            self._save()

    def set_default(self, model_id: str) -> None:
        with self._lock:
            if model_id not in self._records:
                raise ModelRegistryError(f'未知模型: {model_id}')
            for rid, rec in self._records.items():
                rec['default'] = (rid == model_id)
            self._save()


def _now_iso() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime())
