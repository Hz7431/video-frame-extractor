import os
from app.config import Settings


def test_default_folders_under_data_folder(tmp_path):
    s = Settings(data_folder=str(tmp_path / 'data'))
    assert s.upload_folder == os.path.join(str(tmp_path / 'data'), 'uploads')
    assert s.frame_folder.endswith('frames')
    assert s.archive_folder.endswith('archives')
    assert s.task_folder.endswith('tasks')


def test_init_folders_creates_all(tmp_path):
    s = Settings(data_folder=str(tmp_path / 'data'))
    s.init_folders()
    for p in (s.upload_folder, s.video_folder, s.frame_folder,
              s.archive_folder, s.task_folder):
        assert os.path.isdir(p)


def test_from_overrides_uppercase_and_unknown_keys():
    s = Settings.from_overrides({'DATA_FOLDER': '/tmp/x', 'BOGUS_KEY': 1,
                                 'max_frames': 99})
    assert s.data_folder == '/tmp/x'
    assert s.frame_folder == os.path.join('/tmp/x', 'frames')
    assert s.max_frames == 99


def test_from_overrides_none_uses_env(monkeypatch, tmp_path):
    monkeypatch.setenv('DATA_FOLDER', str(tmp_path / 'envdata'))
    s = Settings.from_overrides()
    assert s.data_folder == str(tmp_path / 'envdata')
