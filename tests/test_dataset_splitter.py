"""Tests for the labelImg -> YOLO dataset splitter."""
import json
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / 'tools' / 'dataset_splitter'
sys.path.insert(0, str(TOOLS))

from project_gen import write_project            # noqa: E402
from splitter import (                           # noqa: E402
    Frame, SplitError, assign_groups, build_plan, collect_frames,
    find_label, materialize, read_classes, write_split_report,
)


def _make_video(root, name, n, labeled=True, cls=0):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        (d / f'{name}_{i:05d}.jpg').write_bytes(b'\xff\xd8\xff')
        if labeled:
            (d / f'{name}_{i:05d}.txt').write_text(
                f'{cls} 0.5 0.5 0.2 0.5\n', encoding='utf-8')
    return d


# ------------------------------------------------------------- discovery

def test_collect_finds_images_and_labels(tmp_path):
    _make_video(tmp_path, 'clipA', 3)
    frames = collect_frames(tmp_path)
    assert len(frames) == 3
    assert all(f.labeled for f in frames)
    assert {f.group for f in frames} == {'clipA'}


def test_collect_raises_on_missing_dir(tmp_path):
    with pytest.raises(SplitError, match='不存在'):
        collect_frames(tmp_path / 'nope')


def test_collect_raises_on_empty_dir(tmp_path):
    with pytest.raises(SplitError, match='没有找到图片'):
        collect_frames(tmp_path)


def test_unlabeled_frame_is_detected(tmp_path):
    d = _make_video(tmp_path, 'clipA', 2, labeled=False)
    frames = collect_frames(tmp_path)
    assert len(frames) == 2
    assert not any(f.labeled for f in frames)


def test_empty_label_file_counts_as_unlabeled(tmp_path):
    d = _make_video(tmp_path, 'clipA', 1)
    (d / 'clipA_00000.txt').write_text('', encoding='utf-8')
    frames = collect_frames(tmp_path)
    assert not frames[0].labeled


def test_label_with_only_blank_lines_is_unlabeled(tmp_path):
    d = _make_video(tmp_path, 'clipA', 1)
    (d / 'clipA_00000.txt').write_text('\n\n', encoding='utf-8')
    assert not collect_frames(tmp_path)[0].labeled


def test_finds_labels_in_sibling_labels_tree(tmp_path):
    """The standard YOLO layout: <root>/images/*.jpg + <root>/labels/*.txt.

    Regression: this used to report "0 annotated images" for the project's
    own yolo_data folder, because labels were only looked for beside the
    image or in an explicit --labels-dir.
    """
    (tmp_path / 'images').mkdir()
    (tmp_path / 'labels').mkdir()
    for i in range(3):
        (tmp_path / 'images' / f'{i}.jpg').write_bytes(b'\xff\xd8\xff')
        (tmp_path / 'labels' / f'{i}.txt').write_text(
            '0 0.5 0.5 0.2 0.4\n', encoding='utf-8')
    frames = collect_frames(tmp_path)
    assert len(frames) == 3
    assert all(f.labeled for f in frames)
    plan = build_plan(frames, val_ratio=0.34)
    assert len(plan.train) + len(plan.val) == 3


def test_sibling_labels_tree_found_one_level_deeper(tmp_path):
    (tmp_path / 'images' / 'clipA').mkdir(parents=True)
    (tmp_path / 'labels' / 'clipA').mkdir(parents=True)
    (tmp_path / 'images' / 'clipA' / 'a.jpg').write_bytes(b'\xff\xd8\xff')
    (tmp_path / 'labels' / 'clipA' / 'a.txt').write_text(
        '0 0.5 0.5 0.2 0.4\n', encoding='utf-8')
    frames = collect_frames(tmp_path)
    assert len(frames) == 1 and frames[0].labeled


def test_explicit_labels_dir_wins_over_sibling(tmp_path):
    (tmp_path / 'images').mkdir()
    (tmp_path / 'labels').mkdir()
    (tmp_path / 'other').mkdir()
    (tmp_path / 'images' / 'a.jpg').write_bytes(b'\xff\xd8\xff')
    (tmp_path / 'labels' / 'a.txt').write_text('', encoding='utf-8')
    (tmp_path / 'other' / 'a.txt').write_text('0 0.5 0.5 0.2 0.4\n',
                                              encoding='utf-8')
    frame = collect_frames(tmp_path / 'images',
                           labels_dir=tmp_path / 'other')[0]
    assert frame.label.parent == tmp_path / 'other'


def test_find_label_supports_parallel_labels_dir(tmp_path):
    img_dir = tmp_path / 'imgs'
    lbl_dir = tmp_path / 'labels'
    img_dir.mkdir()
    lbl_dir.mkdir()
    (img_dir / 'a.jpg').write_bytes(b'\xff\xd8\xff')
    (lbl_dir / 'a.txt').write_text('0 0.5 0.5 0.2 0.2\n', encoding='utf-8')
    frame = collect_frames(tmp_path / 'imgs', labels_dir=lbl_dir)[0]
    assert frame.labeled
    assert frame.label.parent == lbl_dir


def test_skips_existing_yolo_output_dirs(tmp_path):
    _make_video(tmp_path, 'clipA', 1)
    out = tmp_path / 'out'
    # a previously generated project must not be re-ingested
    _make_video(out / 'images', 'train', 2)
    _make_video(out / 'labels', 'train', 2, labeled=False)
    frames = collect_frames(tmp_path)
    assert len(frames) == 1
    assert frames[0].group == 'clipA'


# ------------------------------------------------------------- grouping

def test_group_comes_from_batch_summary(tmp_path):
    _make_video(tmp_path, 'clipA', 2)
    (tmp_path / 'batch_summary.json').write_text(json.dumps({
        'tasks': [{'folder': 'clipA', 'source_video': 'clipA.mp4',
                   'frame_files': ['clipA_00000.jpg', 'clipA_00001.jpg']}],
    }), encoding='utf-8')
    frames = collect_frames(tmp_path)
    assert {f.group for f in frames} == {'clipA'}


def test_group_from_metadata_uses_source_video_name(tmp_path):
    d = _make_video(tmp_path, 'x', 1)
    (d / 'metadata.json').write_text(json.dumps({
        'source_video': 'experiment_run3.avi',
        'frame_files': ['x_00000.jpg'],
    }), encoding='utf-8')
    frames = collect_frames(tmp_path)
    assert {f.group for f in frames} == {'experiment_run3'}


def test_group_falls_back_to_filename_stem(tmp_path):
    root = tmp_path / 'loose'
    root.mkdir()
    (root / 'clip7_000123.jpg').write_bytes(b'\xff\xd8\xff')
    (root / 'clip7_000123.txt').write_text('0 0.5 0.5 0.2 0.2\n',
                                           encoding='utf-8')
    frames = collect_frames(root)
    assert frames[0].group == 'clip7'


# ------------------------------------------------------------- splitting

def _labeled(root, n_videos=4, per=5):
    for i in range(n_videos):
        _make_video(root, f'clip{i}', per)
    return collect_frames(root)


def test_groups_never_straddle_train_and_val(tmp_path):
    frames = _labeled(tmp_path)
    plan = build_plan(frames, val_ratio=0.25, seed=1)
    train_groups = {f.group for f in plan.train}
    val_groups = {f.group for f in plan.val}
    assert train_groups and val_groups
    assert not (train_groups & val_groups)


def test_single_group_is_chunked_not_dropped(tmp_path):
    """A one-group dataset must still get a non-empty val split.

    Returning train-only here is what produced ``train == val == images`` and a
    meaningless 0.995 mAP in the original project.
    """
    d = tmp_path / 'images'
    d.mkdir()
    (tmp_path / 'labels').mkdir()
    for i in range(10):
        (d / f'{i}.jpg').write_bytes(b'\xff\xd8\xff')
        (tmp_path / 'labels' / f'{i}.txt').write_text(
            '0 0.5 0.5 0.2 0.4\n', encoding='utf-8')
    plan = build_plan(collect_frames(tmp_path), val_ratio=0.2)
    assert plan.val, 'val must not be empty'
    assert plan.train, 'train must not be empty'
    assert len(plan.train) + len(plan.val) == 10
    assert abs(len(plan.val) / 10 - 0.2) <= 0.15


def test_chunked_split_keeps_neighbouring_frames_together(tmp_path):
    d = tmp_path / 'images'
    d.mkdir()
    (tmp_path / 'labels').mkdir()
    for i in range(20):
        (d / f'{i}.jpg').write_bytes(b'\xff\xd8\xff')
        (tmp_path / 'labels' / f'{i}.txt').write_text(
            '0 0.5 0.5 0.2 0.4\n', encoding='utf-8')
    plan = build_plan(collect_frames(tmp_path), val_ratio=0.2)
    # consecutive indices must not alternate between splits
    for a, b in zip(plan.train + plan.val, (plan.train + plan.val)[1:]):
        ia, ib = int(a.stem), int(b.stem)
        if abs(ia - ib) == 1:
            assert (a in plan.train) == (b in plan.train)


def test_all_labeled_frames_are_used(tmp_path):
    frames = _labeled(tmp_path, n_videos=5, per=4)
    plan = build_plan(frames, val_ratio=0.2, seed=3)
    assert len(plan.train) + len(plan.val) == len(frames)


def test_split_is_reproducible_for_a_seed(tmp_path):
    frames = _labeled(tmp_path, n_videos=6, per=4)
    a = build_plan(frames, val_ratio=0.2, seed=7)
    b = build_plan(frames, val_ratio=0.2, seed=7)
    assert {f.group for f in a.val} == {f.group for f in b.val}


def test_different_seed_can_change_the_split(tmp_path):
    frames = _labeled(tmp_path, n_videos=8, per=4)
    seen = {frozenset(build_plan(frames, val_ratio=0.2, seed=s).groups.items())
            for s in range(12)}
    assert len(seen) > 1


def test_unlabeled_frames_all_go_to_test(tmp_path):
    _make_video(tmp_path, 'clip0', 5)
    _make_video(tmp_path, 'clip1', 5, labeled=False)
    plan = build_plan(collect_frames(tmp_path), val_ratio=0.2, seed=0)
    assert len(plan.test) == 5
    assert all(not f.labeled for f in plan.test)


def test_invalid_val_ratio_rejected(tmp_path):
    frames = _labeled(tmp_path, n_videos=3, per=2)
    with pytest.raises(SplitError, match='val_ratio'):
        build_plan(frames, val_ratio=1.0)


def test_no_labeled_frames_raises(tmp_path):
    _make_video(tmp_path, 'clip0', 3, labeled=False)
    with pytest.raises(SplitError, match='没有任何已标注'):
        build_plan(collect_frames(tmp_path))


def test_val_ratio_is_roughly_respected(tmp_path):
    frames = _labeled(tmp_path, n_videos=10, per=10)
    plan = build_plan(frames, val_ratio=0.2, seed=5)
    ratio = len(plan.val) / (len(plan.train) + len(plan.val))
    assert 0.1 <= ratio <= 0.35


# ------------------------------------------------------------- execution

def test_dry_run_moves_nothing(tmp_path):
    _make_video(tmp_path, 'clip0', 3)
    out = tmp_path / 'ds'
    plan = build_plan(collect_frames(tmp_path), val_ratio=0.2)
    materialize(plan, out, dry_run=True)
    assert len(list((tmp_path / 'clip0').glob('*.jpg'))) == 3
    assert not out.exists() or not list(out.rglob('*.jpg'))


def test_apply_moves_images_and_labels(tmp_path):
    _make_video(tmp_path, 'clip0', 3)
    _make_video(tmp_path, 'clip1', 3)
    out = tmp_path / 'ds'
    plan = build_plan(collect_frames(tmp_path), val_ratio=0.5, seed=0)
    stats = materialize(plan, out, dry_run=False)
    assert stats['train'] + stats['val'] == 6
    assert list((out / 'images' / 'train').glob('*.jpg'))
    assert list((out / 'labels' / 'train').glob('*.txt'))
    # source is left clean
    assert not list(tmp_path.rglob('clip0/*.jpg'))


def test_test_split_images_are_moved_without_labels(tmp_path):
    _make_video(tmp_path, 'clip0', 3)
    _make_video(tmp_path, 'clip1', 3, labeled=False)
    out = tmp_path / 'ds'
    plan = build_plan(collect_frames(tmp_path), val_ratio=0.2)
    assert len(plan.test) == 3
    materialize(plan, out, dry_run=False)
    assert len(list((out / 'images' / 'test').glob('*.jpg'))) == 3
    assert not list((out / 'labels' / 'test').glob('*.txt'))


def test_name_collision_gets_a_suffix(tmp_path):
    from splitter import SplitPlan
    a = tmp_path / 'a'
    b = tmp_path / 'b'
    a.mkdir()
    b.mkdir()
    (a / 'frame.jpg').write_bytes(b'\xff\xd8\xff')
    (b / 'frame.jpg').write_bytes(b'\xff\xd8\xff')
    plan = SplitPlan(train=[
        Frame(image=a / 'frame.jpg', label=None, group='a'),
        Frame(image=b / 'frame.jpg', label=None, group='b'),
    ])
    out = tmp_path / 'ds'
    materialize(plan, out, dry_run=False)
    names = sorted(p.name for p in (out / 'images' / 'train').glob('*.jpg'))
    assert names == ['frame.jpg', 'frame_1.jpg']


def test_split_report_is_written(tmp_path):
    _make_video(tmp_path, 'clip0', 2)
    out = tmp_path / 'ds'
    plan = build_plan(collect_frames(tmp_path), val_ratio=0.2)
    materialize(plan, out, dry_run=False)
    path = write_split_report(plan, out)
    data = json.loads(path.read_text(encoding='utf-8'))
    assert data['counts']['train'] + data['counts']['val'] == 2
    assert any(k.startswith('clip0') for k in data['groups'])


# ------------------------------------------------------------- classes

def test_read_classes_finds_used_ids(tmp_path):
    d = _make_video(tmp_path, 'clip0', 2, cls=1)
    (d / 'clip0_00001.txt').write_text(
        '0 0.5 0.5 0.2 0.2\n1 0.4 0.4 0.1 0.1\n', encoding='utf-8')
    _make_video(tmp_path, 'clip1', 1, cls=0)
    plan = build_plan(collect_frames(tmp_path), val_ratio=0.2)
    assert read_classes(plan) == [0, 1]


def test_read_classes_ignores_garbage_lines(tmp_path):
    d = _make_video(tmp_path, 'clip0', 1)
    (d / 'clip0_00000.txt').write_text(
        '# comment\nnot-a-number 1 2 3 4\n0 0.5 0.5 0.2 0.2\n', encoding='utf-8')
    plan = build_plan(collect_frames(tmp_path), val_ratio=0.2)
    assert read_classes(plan) == [0]


# ------------------------------------------------------------- project

def test_write_project_creates_trainable_files(tmp_path):
    yaml_path = write_project(tmp_path, ['cuvette', 'solution'])
    for name in ('dataset.yaml', 'train.py', 'val.py', 'predict.py',
                 'requirements.txt', 'README.md'):
        assert (tmp_path / name).is_file()
    text = yaml_path.read_text(encoding='utf-8')
    assert '0: cuvette' in text and '1: solution' in text
    assert 'train: images/train' in text
    assert 'val: images/val' in text
    assert 'test: images/test' in text


def test_train_script_uses_rotation_augmentation(tmp_path):
    write_project(tmp_path, ['cuvette'])
    train = (tmp_path / 'train.py').read_text(encoding='utf-8')
    assert 'degrees=180.0' in train
    assert 'imgsz=960' in train


def test_predict_script_supports_multi_angle_tta(tmp_path):
    write_project(tmp_path, ['cuvette'])
    pred = (tmp_path / 'predict.py').read_text(encoding='utf-8')
    assert '--rotations' in pred
    assert '0,90,180,270' in pred


def test_yaml_is_valid_yaml(tmp_path):
    yaml = pytest.importorskip('yaml')
    path = write_project(tmp_path, ['cuvette', 'solution'])
    data = yaml.safe_load(path.read_text(encoding='utf-8'))
    assert data['names'] == {0: 'cuvette', 1: 'solution'}
    assert data['train'] == 'images/train'


# ------------------------------------------------------------- CLI

def test_cli_dry_run_reports_and_changes_nothing(tmp_path, capsys):
    _make_video(tmp_path, 'clip0', 4)
    _make_video(tmp_path, 'clip1', 4)
    out = tmp_path / 'ds'
    rc = main(['-i', str(tmp_path), '-o', str(out)])
    assert rc == 0
    printed = capsys.readouterr().out
    assert 'DRY RUN' in printed
    assert 'train / val' in printed
    assert len(list(tmp_path.rglob('*.jpg'))) == 8


def test_cli_apply_generates_project(tmp_path, capsys):
    _make_video(tmp_path, 'clip0', 4)
    _make_video(tmp_path, 'clip1', 4)
    out = tmp_path / 'ds'
    rc = main(['-i', str(tmp_path), '-o', str(out), '--apply',
               '--classes', 'cuvette', 'solution'])
    assert rc == 0
    assert (out / 'dataset.yaml').is_file()
    assert '0: cuvette' in (out / 'dataset.yaml').read_text(encoding='utf-8')
    assert 'python train.py' in capsys.readouterr().out


def test_cli_errors_when_nothing_annotated(tmp_path, capsys):
    _make_video(tmp_path, 'clip0', 3, labeled=False)
    rc = main(['-i', str(tmp_path), '-o', str(tmp_path / 'ds'), '--apply'])
    assert rc == 3
    assert 'labelImg' in capsys.readouterr().err


def test_cli_missing_input_returns_error_code(tmp_path, capsys):
    rc = main(['-i', str(tmp_path / 'nope'), '-o', str(tmp_path / 'ds')])
    assert rc == 2
    assert 'error' in capsys.readouterr().err


from split_cli import main  # noqa: E402
