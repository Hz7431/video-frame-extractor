import os
from app.utils.transaction import (
    FileTransaction, atomic_text_write, atomic_bytes_write,
)


def test_atomic_text_write_replaces(tmp_path):
    p = tmp_path / 'a.json'
    atomic_text_write(str(p), 'hello')
    assert p.read_text(encoding='utf-8') == 'hello'
    assert not (tmp_path / 'a.json.tmp').exists()


def test_atomic_text_write_no_half_file_on_error(tmp_path, monkeypatch):
    p = tmp_path / 'b.json'
    p.write_text('old', encoding='utf-8')
    import app.utils.transaction as txmod
    orig_replace = txmod.os.replace

    def boom(*a, **k):
        raise OSError('disk full')
    monkeypatch.setattr(txmod.os, 'replace', boom)
    try:
        atomic_text_write(str(p), 'new')
        assert False, 'expected OSError'
    except OSError:
        pass
    assert p.read_text(encoding='utf-8') == 'old'
    assert not (tmp_path / 'b.json.tmp').exists()
    monkeypatch.setattr(txmod.os, 'replace', orig_replace)


def test_atomic_bytes_write(tmp_path):
    p = tmp_path / 'c.bin'
    atomic_bytes_write(str(p), b'\x00\x01')
    assert p.read_bytes() == b'\x00\x01'


def test_transaction_rollback_removes_files_and_dirs(tmp_path):
    f = tmp_path / 'x.txt'
    d = tmp_path / 'sub'
    try:
        with FileTransaction() as tx:
            tx.add_temp_file(str(f))
            tx.add_temp_dir(str(d))
            f.write_text('a', encoding='utf-8')
            d.mkdir()
            (d / 'inner.txt').write_text('b', encoding='utf-8')
            raise RuntimeError('boom')
    except RuntimeError:
        pass  # __exit__ re-raises after cleanup
    assert not f.exists()
    assert not d.exists()


def test_transaction_commit_keeps_everything(tmp_path):
    f = tmp_path / 'keep.txt'
    with FileTransaction() as tx:
        tx.add_temp_file(str(f))
        f.write_text('yes', encoding='utf-8')
        tx.commit()
    assert f.read_text(encoding='utf-8') == 'yes'


def test_cleanup_handler_runs_on_rollback(tmp_path):
    marker = tmp_path / 'm'
    try:
        with FileTransaction() as tx:
            tx.add_cleanup_handler(lambda: marker.write_text('ran', encoding='utf-8'))
            raise RuntimeError('boom')
    except RuntimeError:
        pass
    assert marker.read_text(encoding='utf-8') == 'ran'
