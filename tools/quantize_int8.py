# -*- coding: utf-8 -*-
"""Quantize the YOLOv8 ONNX model to a mixed-precision INT8 (QDQ) model.

The final Detect-head logits convolution and the DFL stay at FP32 (quantizing
them collapses the class confidence and all detections are lost); the head 3x3
convolutions are quantized together with the backbone / neck. On real images
the resulting boxes match FP32 (IoU >= 0.98) while the model is ~3x smaller.

Run from the project root (paths are made root-relative automatically):
    python tools/quantize_int8.py [val_image_dir]
Requires: onnx, onnxruntime, opencv, numpy.
"""
import glob
import os
import sys

import cv2
import numpy as np
import onnx
import onnxruntime as ort
from onnxruntime.quantization import (CalibrationDataReader, CalibrationMethod,
                                      QuantFormat, QuantType, quantize_static)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
os.chdir(_ROOT)
from app.services.cuvette_detector import letterbox  # noqa: E402

FP32 = "app/models/item.onnx"
INT8 = "app/models/item_int8.onnx"
VAL_DIR = (sys.argv[1] if len(sys.argv) > 1
           else r"E:\cuvette_training_server\data\unified_data\images\val")
N_CAL = 24
SIZE = 640
# Keep the final logits conv (cv2.2 box, cv3.2 class) + DFL at FP32;
# head 3x3 convs (cv2.0/1, cv3.0/1) are quantized like the neck.
HEAD_FP32_PREFIXES = ("model.22.cv2.2.", "model.22.cv3.2.",
                      "model.22.dfl.")


def build_head_exclude(path):
    model = onnx.load(path)
    g = model.graph
    head_inits = set(i.name for i in g.initializer
                     if any(i.name.startswith(p)
                            for p in HEAD_FP32_PREFIXES))
    consumers = {}
    for node in g.node:
        for inp in node.input:
            consumers.setdefault(inp, []).append(node)
    head_names = set()
    out_frontier = []
    for node in g.node:
        if node.op_type == "Conv" and any(
                inp in head_inits for inp in node.input):
            head_names.add(node.name)
            out_frontier.extend(node.output)
    q = list(out_frontier)
    seen = set(q)
    while q:
        t = q.pop()
        for node in consumers.get(t, []):
            if node.name not in head_names:
                head_names.add(node.name)
                for o in node.output:
                    if o not in seen:
                        seen.add(o)
                        q.append(o)
    return sorted(head_names)


def preprocess(path):
    img = cv2.imread(path)
    if img is None:
        return None
    canvas, _, _, _ = letterbox(img, SIZE)
    rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
    blob = rgb.astype(np.float32).transpose(2, 0, 1)[None] / 255.0
    return np.ascontiguousarray(blob)


class Reader(CalibrationDataReader):
    def __init__(self, paths, input_name):
        self.input_name = input_name
        self._it = iter(paths)

    def get_next(self):
        for path in self._it:
            blob = preprocess(path)
            if blob is not None:
                return {self.input_name: blob}
        return None


def main():
    exclude = build_head_exclude(FP32)
    print("head nodes excluded:", len(exclude))
    all_paths = sorted(glob.glob(os.path.join(VAL_DIR, "*.jpg")))
    if not all_paths:
        raise SystemExit(f"no calibration images found in {VAL_DIR}")
    step = max(1, len(all_paths) // N_CAL)
    paths = all_paths[::step][:N_CAL]
    print("calibration images:", len(paths))
    sess = ort.InferenceSession(FP32, providers=["CPUExecutionProvider"])
    input_name = sess.get_inputs()[0].name
    reader = Reader(paths, input_name)
    quantize_static(
        model_input=FP32,
        model_output=INT8,
        calibration_data_reader=reader,
        quant_format=QuantFormat.QDQ,
        per_channel=True,
        weight_type=QuantType.QInt8,
        activation_type=QuantType.QUInt8,
        calibrate_method=CalibrationMethod.MinMax,
        nodes_to_exclude=exclude,
    )
    print("INT8 size MB:", round(os.path.getsize(INT8) / 1048576.0, 2))
    print("QUANT_DONE")


if __name__ == "__main__":
    main()
