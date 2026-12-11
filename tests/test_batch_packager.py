"""Unit tests for the batch packager (zip layout planning + dedup).

Covers the new "flat vs grouped" export option and the single-flight
job registry that prevents duplicate ZIP creation.
"""
import json
import os
import os
import threading
import time

import pytest

from app.services.batch_packager import (
    BatchPackager, BatchPackError, build_folder_names, count_total_files,
    normalize_flat, normalize_crop_classify, plan_arcnames, plan_crop_arcnames,
)


def _task(tid, filename, files):
    return {'task_id': tid, 'video_filename': filename,
            'frames': {'files': files}}


# ---- normalize_flat -------------------------------------------------

@pytest.mark.parametrize('value', ['1', 'true', 'TRUE', 'yes', 'flat',
                                   'all', 'single', 'one'])
def test_normalize_flat_truthy(value):
    assert normalize_flat(value) is True


@pytest.mark.parametrize('value', ['0', 'false', 'FALSE', 'no', 'group',
                                   'folders', 'folder', 'grouped'])
def test_normalize_flat_falsy(value):
    assert normalize_flat(value) is False


def test_normalize_flat_default_is_grouped():
    assert normalize_flat(None) is False
    assert normalize_flat('') is False


def test_normalize_flat_unknown_falls_back_to_grouped():
    # Unknown values must not crash; grouped (safer) is the default.
    assert normalize_flat('banana') is False


# ---- build_folder_names ---------------------------------------------

def test_build_folder_names_unique_per_video():
    tasks = [_task('t1', 'a.mp4', []), _task('t2', 'b.mp4', [])]
    names = build_folder_names(tasks)
    assert names == {'t1': 'a', 't2': 'b'}


def test_build_folder_names_dedupes_collisions():
    # Same stem uploaded twice -> second gets a task-id suffix.
    tasks = [_task('t1', 'dup.mp4', []), _task('t2', 'dup.mp4', [])]
    names = build_folder_names(tasks)
    assert names['t1'] == 'dup'
    assert names['t2'] != 'dup'
    assert len(set(names.values())) == 2


def test_build_folder_names_ascii_fallback():
    # A non-ASCII filename yields no usable stem -> fallback prefix.
    names = build_folder_names([_task('t1', '测试视频.mp4', [])])
    assert names['t1'] and names['t1'].isascii()


# ---- plan_arcnames --------------------------------------------------

def test_plan_arcnames_grouped_keeps_subfolders():
    folders = {'t1': 'a'}
    pairs = [('a', 'x.jpg'), ('a', 'y.jpg')]
    assert plan_arcnames(folders, {'t1': ['x.jpg', 'y.jpg']}, flat=False) \
        == [('a', 'x.jpg'), ('a', 'y.jpg')]


def test_plan_arcnames_flat_puts_everything_in_one_folder():
    folders = {'t1': 'a', 't2': 'b'}
    files = {'t1': ['x.jpg'], 't2': ['y.jpg']}
    out = plan_arcnames(folders, files, flat=True)
    assert out == [('', 'x.jpg'), ('', 'y.jpg')]


def test_plan_arcnames_flat_dedupes_identical_filenames():
    # Two videos whose frames share a name must not overwrite each other.
    folders = {'t1': 'a', 't2': 'b'}
    files = {'t1': ['same.jpg'], 't2': ['same.jpg']}
    out = plan_arcnames(folders, files, flat=True)
    names = [n for _, n in out]
    assert len(set(names)) == 2, f'collision: {names}'


def test_plan_arcnames_flat_preserves_order():
    folders = {'t1': 'a', 't2': 'b'}
    files = {'t1': ['1.jpg', '2.jpg'], 't2': ['3.jpg']}
    out = plan_arcnames(folders, files, flat=True)
    assert [n for _, n in out] == ['1.jpg', '2.jpg', '3.jpg']


def test_plan_arcnames_grouped_dedupes_too():
    # Grouped mode still must not overwrite across same-stem videos.
    folders = {'t1': 'dup', 't2': 'dup_abcd1234'}
    files = {'t1': ['same.jpg'], 't2': ['same.jpg']}
    out = plan_arcnames(folders, files, flat=False)
    assert [f'{f}/{n}' if f else n for f, n in out] == \
        ['dup/same.jpg', 'dup_abcd1234/same.jpg']


# ---- count_total_files ----------------------------------------------

def test_count_total_files():
    files = {'t1': ['a.jpg', 'b.jpg'], 't2': ['c.jpg']}
    assert count_total_files(files) == 3


# ---- BatchPackager (job registry) ----------------------------------

def _write_frames(root, tid, names):
    d = os.path.join(root, tid)
    os.makedirs(d, exist_ok=True)
    for n in names:
        with open(os.path.join(d, n), 'wb') as f:
            f.write(b'\xff\xd8\xff\xd9')   # minimal JPEG-ish bytes
    return d


def _fake_task(tid, filename, names, status='completed'):
    return {
        'task_id': tid, 'video_filename': filename, 'status': status,
        'frame_count': len(names),
        'result': {'frames': {'files': list(names), 'count': len(names),
                              'timestamps': [0.0] * len(names)},
                   'selection_mode': 'stable', 'warnings': [],
                   'source_frames': list(range(len(names)))},
    }


def _packager(tmp_path, tasks):
    root = str(tmp_path / 'frames')
    os.makedirs(root, exist_ok=True)
    for t in tasks.values():
        _write_frames(root, t['task_id'], t['result']['frames']['files'])
    provider = lambda tid: tasks.get(tid)  # noqa: E731
    arch = str(tmp_path / 'arch')
    return BatchPackager(archive_dir=arch, frame_root=root,
                         task_provider=provider)


def test_packager_builds_grouped_zip(tmp_path):
    tasks = {'t1': _fake_task('t1', 'a.mp4', ['x.jpg', 'y.jpg']),
             't2': _fake_task('t2', 'b.mp4', ['z.jpg'])}
    pack = _packager(tmp_path, tasks)
    job = pack.submit(['t1', 't2'])
    assert pack.wait(job, 20)
    st = pack.status(job)
    assert st['status'] == 'done', st
    assert st['percent'] == 100
    assert st['total'] == 3
    import zipfile
    with zipfile.ZipFile(pack.path(job)) as zf:
        names = zf.namelist()
    assert 'a/x.jpg' in names and 'a/y.jpg' in names and 'b/z.jpg' in names
    assert 'a/metadata.json' in names
    assert 'batch_summary.json' in names


def test_packager_flat_puts_all_frames_in_one_folder(tmp_path):
    tasks = {'t1': _fake_task('t1', 'a.mp4', ['x.jpg']),
             't2': _fake_task('t2', 'b.mp4', ['y.jpg'])}
    pack = _packager(tmp_path, tasks)
    job = pack.submit(['t1', 't2'], flat=True)
    assert pack.wait(job, 20)
    import zipfile
    with zipfile.ZipFile(pack.path(job)) as zf:
        names = zf.namelist()
    # frames live at the ZIP root, no per-video subfolders
    assert 'x.jpg' in names and 'y.jpg' in names
    assert not any(n.startswith('a/') or n.startswith('b/') for n in names)
    # metadata is still present, flattened with a unique prefix
    assert 'batch_summary.json' in names
    assert any(n.startswith('_meta_') for n in names)


def test_packager_reuses_running_job_for_same_ids(tmp_path):
    """Same set of task ids must reuse one job, not spawn duplicates."""
    tasks = {'t1': _fake_task('t1', 'a.mp4', ['x.jpg']),
             't2': _fake_task('t2', 'b.mp4', ['y.jpg'])}
    pack = _packager(tmp_path, tasks)

    started = threading.Event()
    release = threading.Event()

    original = pack._build

    def slow_build(job_id, job_tasks, flat=False, crop_classify=True):
        started.set()
        release.wait(5)
        return original(job_id, job_tasks, flat, crop_classify)

    pack._build = slow_build
    j1 = pack.submit(['t1', 't2'])
    started.wait(2)
    j2 = pack.submit(['t2', 't1'])       # order-independent
    assert j1 == j2, 'same ids must map to the same job'
    j3 = pack.submit(['t1', 't2', 't3'])
    assert j3 != j1, 'different ids must be a different job'
    release.set()
    pack.wait(j1, 10)


def test_packager_status_reports_progress(tmp_path):
    tasks = {'t1': _fake_task('t1', 'a.mp4', ['x.jpg'])}
    pack = _packager(tmp_path, tasks)
    job = pack.submit(['t1'])
    st = pack.status(job)
    assert st['job_id'] == job
    assert st['total'] >= 1
    assert 0 <= st['percent'] <= 100
    assert st['status'] in ('running', 'done', 'error', 'cancelled')


def test_packager_rejects_empty_ids(tmp_path):
    pack = _packager(tmp_path, {})
    with pytest.raises(BatchPackError):
        pack.submit([])


def test_packager_unknown_job_raises(tmp_path):
    pack = _packager(tmp_path, {})
    with pytest.raises(BatchPackError):
        pack.status('nope')
    with pytest.raises(BatchPackError):
        pack.path('nope')


def test_packager_incomplete_task_errors(tmp_path):
    tasks = {'t1': _fake_task('t1', 'a.mp4', ['x.jpg'], status='processing')}
    pack = _packager(tmp_path, tasks)
    job = pack.submit(['t1'])
    pack.wait(job, 10)
    st = pack.status(job)
    assert st['status'] == 'error'
    assert '未完成' in (st['error'] or '')


# ---- normalize_crop_classify ---------------------------------------

@pytest.mark.parametrize('value', ['1', 'true', 'yes', 'on', 'classify',
                                   'classified', 'grouped', 'folders'])
def test_normalize_crop_classify_truthy(value):
    assert normalize_crop_classify(value) is True


@pytest.mark.parametrize('value', ['0', 'false', 'no', 'off', 'flat',
                                   'single', 'together', 'none'])
def test_normalize_crop_classify_falsy(value):
    assert normalize_crop_classify(value) is False


def test_normalize_crop_classify_default_is_classified():
    assert normalize_crop_classify(None) is True
    assert normalize_crop_classify('banana') is True  # unknown -> classified


# ---- plan_crop_arcnames ---------------------------------------------

def _crop_task(tid, filename, crop_files, cls='item', classes=None):
    return {
        'task_id': tid, 'video_filename': filename, 'status': 'completed',
        'result': {
            'frames': {'files': [], 'count': 0, 'timestamps': []},
            'crops': {'files': list(crop_files), 'class': cls,
                      'classes': classes or [cls], 'count': len(crop_files)},
        },
    }


def test_plan_crop_classified_grouped_adds_class_for_legacy_flat():
    # legacy flat crop -> <video>/crops/<class>/<file>
    tasks = [_crop_task('t1', 'a.mp4', ['x.jpg'])]
    out = plan_crop_arcnames({'t1': 'a'}, tasks, flat=False,
                             crop_classify=True)
    assert out == [('t1', 'x.jpg', 'a/crops/item/x.jpg')]


def test_plan_crop_classified_overall_flat():
    tasks = [_crop_task('t1', 'a.mp4', ['x.jpg'])]
    out = plan_crop_arcnames({'t1': 'a'}, tasks, flat=True,
                             crop_classify=True)
    assert out == [('t1', 'x.jpg', 'crops/item/x.jpg')]


def test_plan_crop_flat_drops_class_grouped():
    tasks = [_crop_task('t1', 'a.mp4', ['x.jpg', 'y.jpg'])]
    out = plan_crop_arcnames({'t1': 'a'}, tasks, flat=False,
                             crop_classify=False)
    assert out == [('t1', 'x.jpg', 'a/crops/x.jpg'),
                   ('t1', 'y.jpg', 'a/crops/y.jpg')]


def test_plan_crop_flat_drops_class_overall():
    tasks = [_crop_task('t1', 'a.mp4', ['x.jpg'])]
    out = plan_crop_arcnames({'t1': 'a'}, tasks, flat=True,
                             crop_classify=False)
    assert out == [('t1', 'x.jpg', 'crops/x.jpg')]


def test_plan_crop_keeps_existing_class_arc():
    tasks = [_crop_task('t1', 'a.mp4', ['item/x.jpg'])]
    out = plan_crop_arcnames({'t1': 'a'}, tasks, flat=True,
                             crop_classify=True)
    assert out == [('t1', 'item/x.jpg', 'crops/item/x.jpg')]


def test_plan_crop_dedupes_identical_arcs():
    tasks = [_crop_task('t1', 'a.mp4', ['x.jpg']),
             _crop_task('t2', 'b.mp4', ['x.jpg'])]
    out = plan_crop_arcnames({'t1': 'a', 't2': 'b'}, tasks, flat=True,
                             crop_classify=True)
    arcs = [z for _, _, z in out]
    assert arcs == ['crops/item/x.jpg', 'crops/item/x_1.jpg']


def test_plan_crop_skips_tasks_without_crops():
    tasks = [_crop_task('t1', 'a.mp4', ['x.jpg']),
             {'task_id': 't2', 'status': 'completed',
              'result': {'frames': {'files': []}}}]
    out = plan_crop_arcnames({'t1': 'a', 't2': 'b'}, tasks, flat=True,
                             crop_classify=True)
    assert len(out) == 1


# ---- packager end-to-end with crops --------------------------------

def _write_crops(root, tid, arcs):
    for arc in arcs:
        p = os.path.join(root, tid, 'crops', *arc.split('/'))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'wb') as f:
            f.write(b'\xff\xd8\xff\xd9')


def _task_with_crops(tid, filename, frame_names, crop_arcs, cls='item'):
    task = _fake_task(tid, filename, frame_names)
    task['result']['crops'] = {
        'files': list(crop_arcs), 'class': cls, 'classes': [cls],
        'count': len(crop_arcs), 'mode': 'single', 'model': 'item.onnx',
        'stats': {'detection_rate': 1.0, 'class_counts': {cls: len(crop_arcs)}},
    }
    return task


def _packager_with_crops(tmp_path, tasks):
    root = str(tmp_path / 'frames')
    os.makedirs(root, exist_ok=True)
    for tid, task in tasks.items():
        _write_frames(root, tid, task['result']['frames']['files'])
        crops = task['result'].get('crops')
        if crops:
            _write_crops(root, tid, crops['files'])
    provider = lambda tid: tasks.get(tid)  # noqa: E731
    return BatchPackager(str(tmp_path / 'arch'), root, task_provider=provider)


def test_packager_includes_crops_classified_grouped(tmp_path):
    tasks = {'t1': _task_with_crops('t1', 'a.mp4', ['x.jpg'],
                                    ['item/x.jpg'])}
    pack = _packager_with_crops(tmp_path, tasks)
    job = pack.submit(['t1'], crop_classify=True)
    assert pack.wait(job, 20)
    st = pack.status(job)
    assert st['status'] == 'done'
    assert st['total'] == 2            # 1 frame + 1 crop
    import zipfile
    with zipfile.ZipFile(pack.path(job)) as zf:
        names = zf.namelist()
        assert 'a/x.jpg' in names
        assert 'a/crops/item/x.jpg' in names
        meta = json.loads(zf.read('a/metadata.json'))
        summary = json.loads(zf.read('batch_summary.json'))
    assert meta['crop']['class'] == 'item'
    assert summary['crop_layout'] == 'classified'
    assert summary['crops_total'] == 1


def test_packager_includes_crops_flat_overall(tmp_path):
    tasks = {'t1': _task_with_crops('t1', 'a.mp4', ['x.jpg'], ['x.jpg'])}
    pack = _packager_with_crops(tmp_path, tasks)
    job = pack.submit(['t1'], flat=True, crop_classify=False)
    assert pack.wait(job, 20)
    import zipfile
    with zipfile.ZipFile(pack.path(job)) as zf:
        names = zf.namelist()
        assert 'x.jpg' in names
        assert 'crops/x.jpg' in names
        assert not any(n.startswith('crops/item/') for n in names)
        summary = json.loads(zf.read('batch_summary.json'))
    assert summary['crop_layout'] == 'flat'