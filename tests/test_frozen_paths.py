"""Base-directory resolution must survive PyInstaller freezing.

When frozen (onefile), module __file__ points into the temporary
_MEIPASS extraction dir; user data must instead live next to the exe.
"""
import os
import sys

from app.config import resolve_base_dir


def test_base_dir_unfrozen_is_project_root():
    base = resolve_base_dir(frozen=False)
    assert os.path.isfile(os.path.join(base, 'run.py'))
    assert os.path.isdir(os.path.join(base, 'app'))
    assert os.path.isdir(os.path.join(base, 'tests'))


def test_base_dir_frozen_uses_executable_dir(tmp_path):
    exe = tmp_path / 'VideoFrameExtractor.exe'
    exe.write_bytes(b'x')
    assert resolve_base_dir(frozen=True, executable=str(exe)) == str(tmp_path)


def test_base_dir_frozen_defaults_to_sys_executable(tmp_path, monkeypatch):
    exe = tmp_path / 'anything.exe'
    exe.write_bytes(b'x')
    monkeypatch.setattr(sys, 'executable', str(exe))
    assert resolve_base_dir(frozen=True) == str(tmp_path)
