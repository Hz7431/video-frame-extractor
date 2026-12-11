# -*- coding: utf-8 -*-
"""Package the small pure-CPU build (dist/VideoFrameExtractorCpu) into a
distributable ZIP.

Rules:
  * JPEGs are stored (already compressed), everything else deflated at 6;
  * arc names use forward slashes;
  * runtime folders (``data/``) and scratch material (``testData/``) are
    excluded so a distributed ZIP never carries the author's own uploads,
    tasks or models;
  * 《使用说明.txt》(tools/pack_readme.txt) is injected at the top level.
"""
import os
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, 'dist', 'VideoFrameExtractorCpu')
OUT = os.path.join(ROOT, 'dist', 'VideoFrameExtractorCpu.zip')

JPEG_EXTS = ('.jpg', '.jpeg')
EXE_NAME = 'VideoFrameExtractorCpu.exe'

# 顶层目录：运行期数据与临时素材不进发行包
SKIP_TOP_DIRS = {'data', 'testData'}
# 任意层级都跳过的目录 / 文件
SKIP_DIRS = {'__pycache__', '.pytest_cache', '.git', '.idea'}
SKIP_FILES = {'Thumbs.db', '.DS_Store', 'desktop.ini'}
SKIP_EXTS = ('.pyc', '.pyo', '.log', '.tmp')

HELPER_NAME = '使用说明.txt'
HELPER_SRC = os.path.join(ROOT, 'tools', 'pack_readme.txt')


def iter_files():
    """Yield (src_path, arc_name); skips runtime data and cache junk."""
    skipped = 0
    for dirpath, dirnames, filenames in os.walk(SRC):
        rel = os.path.relpath(dirpath, SRC)
        if rel == '.':
            dirnames[:] = [d for d in dirnames if d not in SKIP_TOP_DIRS]
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if fn in SKIP_FILES or fn.lower().endswith(SKIP_EXTS):
                skipped += 1
                continue
            src = os.path.join(dirpath, fn)
            yield src, os.path.relpath(src, SRC).replace('\\', '/')
    if skipped:
        print(f'[pack] skipped {skipped} runtime/cache files')


def main() -> int:
    if not os.path.isfile(os.path.join(SRC, EXE_NAME)):
        print(f'[pack] 未找到 {EXE_NAME}，请先运行 PyInstaller 构建')
        return 1
    count = 0
    with zipfile.ZipFile(OUT, 'w', allowZip64=True) as zf:
        if os.path.isfile(HELPER_SRC):
            with open(HELPER_SRC, encoding='utf-8') as fh:
                zf.writestr(HELPER_NAME, fh.read(),
                            compress_type=zipfile.ZIP_DEFLATED)
        for src, arc in iter_files():
            ext = os.path.splitext(arc)[1].lower()
            if ext in JPEG_EXTS:
                zf.write(src, arc, zipfile.ZIP_STORED)
            else:
                zf.write(src, arc, zipfile.ZIP_DEFLATED, compresslevel=6)
            count += 1
    size = os.path.getsize(OUT)
    print(f'[pack] {OUT}')
    print(f'[pack] {count} files, {round(size / 1048576, 1)} MB')
    with zipfile.ZipFile(OUT) as zf:
        names = zf.namelist()
    print(f'[pack] top-level entries: {sorted({n.split("/")[0] for n in names})}')
    leaked = [n for n in names
              if n.startswith('data/') or n.startswith('testData/')]
    print(f'[pack] runtime data leaked: {leaked[:3] or "none"}')
    return 0 if not leaked else 2


if __name__ == '__main__':
    raise SystemExit(main())
