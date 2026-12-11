"""Rebuild the distributable ZIP for the frozen onedir build.

Mirrors the existing convention: entries are ``VideoFrameExtractor/...``
(the folder the user extracts), no compression (the payload is mostly
DLLs/ONNX/torch binaries that do not compress), and the runtime ``data/``
folder is excluded because it is created next to the exe on first run.
"""
import os
import shutil
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, 'VideoFrameExtractor')
DST = os.path.join(ROOT, 'VideoFrameExtractor.zip')
ARC_ROOT = 'VideoFrameExtractor'
SKIP_TOP = {'data'}
HELPER_NAME = '使用说明.txt'
README = os.path.join(ROOT, 'tools', 'pack_readme.txt')


def iter_files():
    for root, dirs, files in os.walk(SRC):
        rel = os.path.relpath(root, SRC)
        if rel == '.':
            dirs[:] = [d for d in dirs if d not in SKIP_TOP]
            # 顶层《使用说明.txt》由 writestr 统一写入（见 main），
            # 这样即使分发目录里没有这个文件也能保证带上。
            files = [f for f in files if f != HELPER_NAME]
        for name in files:
            full = os.path.join(root, name)
            arc = (ARC_ROOT if rel == '.' else
                   f'{ARC_ROOT}/' + rel.replace(os.sep, '/'))
            yield full, f'{arc}/{name}'


def main():
    if not os.path.isdir(SRC):
        sys.exit(f'missing folder: {SRC}')
    if os.path.exists(DST):
        os.remove(DST)         # single-file delete, replaces the old archive

    files = list(iter_files())
    total_bytes = sum(os.path.getsize(p) for p, _ in files)
    print(f'archiving {len(files)} files ({total_bytes / 1048576:.1f} MB)...')

    started = time.time()
    written = 0
    with zipfile.ZipFile(DST, 'w', zipfile.ZIP_STORED,
                         allowZip64=True) as zf:
        if os.path.isfile(README):
            with open(README, encoding='utf-8') as fh:
                zf.writestr(f'{ARC_ROOT}/{HELPER_NAME}', fh.read(),
                            compress_type=zipfile.ZIP_DEFLATED)
        for full, arc in files:
            zf.write(full, arc)
            written += 1
            if written % 400 == 0:
                print(f'  {written}/{len(files)} ...')

    size = os.path.getsize(DST)
    print(f'done: {written} files -> {DST} '
          f'({size / 1048576:.1f} MB, {time.time() - started:.0f}s)')
    with zipfile.ZipFile(DST) as zf:
        names = zf.namelist()
    print('entries:', len(names))
    print('top dirs:', sorted({n.split("/")[0] for n in names}))
    print('has data/:', any(n.startswith(f'{ARC_ROOT}/data') for n in names))
    print('has vendor/:', any('static/vendor' in n for n in names))
    print('has helper pages:',
          all(any(n.endswith(f) for n in names) for f in
              ('help.html', 'detect-history.js', HELPER_NAME)))
    print('readme entries:',
          [n for n in names if n.endswith(HELPER_NAME)])


if __name__ == '__main__':
    main()
