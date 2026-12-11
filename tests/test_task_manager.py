import json
import os
import time
from app.config import Settings
from app.services.task_manager import TaskManager, TaskStatus, TERMINAL_STATUSES


def make_manager(tmp_path):
    return TaskManager(Settings(data_folder=str(tmp_path / 'data')))


def test_create_and_persist(tmp_path):
    tm = make_manager(tmp_path)
    tid = tm.create_task('a.mp4', 10)
    assert tm.get_task(tid)['status'] == TaskStatus.PENDING
    with open(os.path.join(tm.settings.task_folder, f'{tid}.json'),
              encoding='utf-8') as f:
        assert json.load(f)['task_id'] == tid


def test_progress_throttled_disk_but_immediate_memory(tmp_path):
    tm = make_manager(tmp_path)
    tid = tm.create_task('a.mp4', 10)
    json_path = os.path.join(tm.settings.task_folder, f'{tid}.json')
    mtime = os.path.getmtime(json_path)
    tm.update_progress(tid, 10, 'slow')
    assert tm.get_task(tid)['message'] == 'slow'
    assert os.path.getmtime(json_path) == mtime  # throttled
    tm.update_progress(tid, 11, 'forced', force=True)
    assert os.path.getmtime(json_path) >= mtime


def test_terminal_state_machine(tmp_path):
    tm = make_manager(tmp_path)
    tid = tm.create_task('a.mp4', 10)
    tm.complete_task(tid, {'ok': True})
    tm.cancel_task(tid)  # must be ignored
    assert tm.get_task(tid)['status'] == TaskStatus.COMPLETED
    assert TaskStatus.COMPLETED in TERMINAL_STATUSES


def test_cancel_marks_cancelled(tmp_path):
    tm = make_manager(tmp_path)
    tid = tm.create_task('a.mp4', 10)
    tm.update_progress(tid, 5, 'x', TaskStatus.PROCESSING)
    tm.cancel_task(tid)
    assert tm.get_task(tid)['status'] == TaskStatus.CANCELLED
    assert tm.get_task(tid)['completed_at']


def test_recover_interrupted_marks_failed_and_keeps_source(tmp_path):
    tm = make_manager(tmp_path)
    stuck = tm.create_task('a.mp4', 10)
    tm.update_progress(stuck, 40, 'working', TaskStatus.EXTRACTING, force=True)
    # Simulate half-written outputs
    fdir = os.path.join(tm.settings.frame_folder, stuck)
    os.makedirs(fdir)
    open(os.path.join(fdir, 'frame_0001.jpg'), 'wb').write(b'x')
    udir = os.path.join(tm.settings.upload_folder, stuck)
    os.makedirs(udir)
    open(os.path.join(udir, 'source.mp4'), 'wb').write(b'x')
    # Orphan upload with no task record
    orphan = os.path.join(tm.settings.upload_folder, 'no-such-task')
    os.makedirs(orphan)
    # Completed task must be untouched
    done = tm.create_task('b.mp4', 5)
    tm.complete_task(done, {'frames': {'count': 5}})

    # New manager instance = fresh process restart
    tm2 = make_manager(tmp_path)
    handled = tm2.recover_interrupted()
    assert handled >= 1
    assert tm2.get_task(stuck)['status'] == TaskStatus.FAILED
    assert '中断' in tm2.get_task(stuck)['error']
    assert tm2.get_task(stuck)['interrupted'] is True
    # partial outputs are dropped ...
    assert not os.path.exists(fdir)
    # ... the uploaded video is kept so the task can be retried ...
    assert os.path.exists(os.path.join(udir, 'source.mp4'))
    assert tm2.source_video_path(stuck) is not None
    # ... and uploads without a task record are still garbage
    assert not os.path.exists(orphan)
    assert tm2.get_task(done)['status'] == TaskStatus.COMPLETED


def test_list_terminal_includes_failed(tmp_path):
    tm = make_manager(tmp_path)
    ok = tm.create_task('a.mp4', 5)
    bad = tm.create_task('b.mp4', 5)
    tm.complete_task(ok, {})
    tm.fail_task(bad, 'corrupt')
    ids = {t['task_id'] for t in tm.list_terminal_tasks()}
    assert {ok, bad} <= ids
