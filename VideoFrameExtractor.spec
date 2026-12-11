# -*- mode: python ; coding: utf-8 -*-
# Onedir build: dist/VideoFrameExtractor/VideoFrameExtractor.exe + deps.
# Faster and far more robust than onefile on machines with slow
# AV scanning; double-click VideoFrameExtractor.exe to run.
import os

from PyInstaller.utils.hooks import collect_submodules, collect_data_files

hiddenimports = []
hiddenimports += collect_submodules('app')
# ultralytics is imported lazily and resolves many modules / configs at
# runtime, so collect it (and its YAML configs/assets) explicitly. This
# enables in-app .pt -> .onnx conversion with a CPU-only torch.
hiddenimports += collect_submodules('ultralytics')
# torchvision is a hard import of ultralytics (it reads its version at
# import time and uses _C/image ops); collect it fully in the CPU build.
hiddenimports += collect_submodules('torchvision')
# ONNX Runtime (DirectML build): ensure the DML execution provider and
# DirectML.dll are collected so the GPU engine works off the frozen exe.
hiddenimports += collect_submodules('onnxruntime')

datas = [('app/templates', 'app/templates'),
         ('app/static', 'app/static'),
         ('app/models', 'app/models'),
         ('docs', 'docs')]
datas += collect_data_files('onnxruntime')
datas += collect_data_files('ultralytics')
datas += collect_data_files('torchvision')


a = Analysis(
    ['run.py'],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Built in an isolated CPU venv (.venv_build): torch, torchvision and
    # ultralytics are kept (CPU-only wheels). Only exclude clearly-unrelated
    # heavy/desktop stacks that ship with the scientific Python stack.
    excludes=[
        'torchaudio',
        'dask', 'distributed', 'partd', 'cloudpickle',
        'shapely', 'pygeos', 'geopandas', 'fiona', 'pyproj', 'rtree',
        'bokeh', 'pyarrow', 'fastparquet', 'xarray',
        'numba', 'llvmlite', 'sklearn', 'skimage',
        'PyQt5', 'PyQt6', 'PySide2', 'PySide6', 'tkinter', '_tkinter',
        'IPython', 'jupyter', 'notebook', 'jupyterlab',
        'jupyter_client', 'jupyter_core', 'nbformat', 'nbconvert',
        'ipykernel', 'ipywidgets', 'zmq', 'tornado',
        'sqlalchemy', 'cryptography',
        'pytest', 'setuptools', 'pip', 'wheel', 'Cython',
        'spyder', 'win32com', 'pythoncom', 'pywintypes',
    ],
    noarchive=False,
    optimize=0,
)

# --------------------------------------------------------------------
# Safety net: if the build is ever run against a CUDA-enabled torch,
# strip its large NVIDIA binaries (torch_cuda_cu, cuDNN, cuBLAS,
# cuSOLVER, cuFFT, cuSPARSE ...). The isolated .venv_build uses a
# CPU-only torch where none of these exist, so this is a no-op there.
# Do NOT match "caffe2" generically: the CPU build ships CPU-only
# caffe2_detectron_ops / caffe2_observers / *_module_test_dynamic DLLs.
# --------------------------------------------------------------------
GPU_PATTERNS = (
    'cublas', 'cublaslt', 'cudnn', 'cufft', 'cufftw', 'curand',
    'cusolver', 'cusolvermg', 'cusparse', 'cudart', 'nvrtc',
    'nvtool', 'nccl', 'nvfuser', 'nvinfer', 'libdevice',
    'torch_cuda', 'c10_cuda',
)


def _is_gpu(item):
    base = os.path.basename(item[0].replace('\\', '/')).lower()
    return any(p in base for p in GPU_PATTERNS)


before = len(a.binaries)
a.binaries = [x for x in a.binaries if not _is_gpu(x)]
a.datas = [x for x in a.datas if not _is_gpu(x)]
print(f'[spec] removed {before - len(a.binaries)} GPU binaries '
      f'(CPU-only torch build)')

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='VideoFrameExtractor',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='VideoFrameExtractor',
)
