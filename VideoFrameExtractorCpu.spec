# -*- mode: python ; coding: utf-8 -*-
# Small PURE-CPU build: no torch / torchvision / ultralytics (no in-app
# .pt -> .onnx conversion), no DirectML GPU support. The .onnx models are
# run through ONNX Runtime's CPU execution provider (with the INT8 model
# preferred for speed); cv2.dnn remains the last-resort fallback.
#
# Build:  .venv_build\Scripts\python.exe -m PyInstaller VideoFrameExtractorCpu.spec --noconfirm --clean
import os

from PyInstaller.utils.hooks import collect_submodules, collect_data_files

hiddenimports = []
hiddenimports += collect_submodules('app')
# ONNX Runtime (CPU path only): keep the package so the CPU EP works.
hiddenimports += collect_submodules('onnxruntime')

datas = [('app/templates', 'app/templates'),
         ('app/static', 'app/static'),
         ('app/models', 'app/models'),
         ('docs', 'docs')]
datas += collect_data_files('onnxruntime')


a = Analysis(
    ['run.py'],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Heavy stacks that only exist to convert .pt files, or that nothing in
    # the app imports: drop them to keep the package small.
    excludes=[
        # .pt conversion stack
        'torch', 'torchvision', 'ultralytics', 'onnx', 'onnxslim',
        # scientific extras not used by the app
        'scipy', 'numpy.libs',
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
# Strip GPU/DirectML artifacts (DirectML.dll, DML onnxruntime state).
# The DirectML build of onnxruntime still works on CPU after this: the
# accel probe falls back to the CPU execution provider automatically.
# --------------------------------------------------------------------
DML_PATTERNS = ('directml', 'dml_', '.dml', 'dmlprovider')


def _is_dml(item):
    base = os.path.basename(item[0].replace('\\', '/')).lower()
    return any(p in base for p in DML_PATTERNS)


before = len(a.binaries) + len(a.datas)
a.binaries = [x for x in a.binaries if not _is_dml(x)]
a.datas = [x for x in a.datas if not _is_dml(x)]
print(f'[cpu-spec] removed {before - len(a.binaries) - len(a.datas)} '
      f'DirectML artifacts (pure-CPU build)')

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='VideoFrameExtractorCpu',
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
    name='VideoFrameExtractorCpu',
)
