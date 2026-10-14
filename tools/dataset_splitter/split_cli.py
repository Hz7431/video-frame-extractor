#!/usr/bin/env python
"""Split labelImg-annotated frames into a trainable YOLO project.

Usage
-----
    # 1. preview (nothing is moved)
    python split_cli.py --input D:/frames/annotated --output D:/yolo_cuvette

    # 2. actually do it
    python split_cli.py --input D:/frames/annotated --output D:/yolo_cuvette --apply

    # tune the validation share / repeatability
    ... --val-ratio 0.25 --seed 42

    # real class names instead of class0 / class1
    ... --classes cuvette solution

Rules
-----
* Frames of the same video (metadata.json / batch_summary.json, else the
  parent folder, else the filename prefix) always land in the same split.
* Annotated frames -> train + val (group-aware).
* Un-annotated frames -> test (held out, never trained on).
* Files are MOVED, not copied. Always run without --apply first.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from project_gen import write_project          # noqa: E402
from splitter import (                          # noqa: E402
    SplitError, build_plan, collect_class_names, collect_frames, materialize,
    read_classes, write_split_report,
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description='Split labelImg-annotated frames into a YOLO dataset',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__)
    p.add_argument('--input', '-i', required=True,
                   help='folder holding the annotated images and .txt labels')
    p.add_argument('--output', '-o', required=True,
                   help='destination for the generated YOLO project')
    p.add_argument('--val-ratio', type=float, default=0.2,
                   help='share of annotated frames used for validation (0.2)')
    p.add_argument('--seed', type=int, default=0,
                   help='random seed for the group split (reproducible)')
    p.add_argument('--labels-dir', default=None,
                   help='separate labels folder, if not next to the images')
    p.add_argument('--classes', nargs='*', default=None,
                   help='class names in labelImg order, e.g. cuvette solution')
    p.add_argument('--apply', action='store_true',
                   help='actually move the files (default: dry run)')
    p.add_argument('--no-project', action='store_true',
                   help='only move files, do not write the YOLO project files')
    p.add_argument('--no-recursive', action='store_true',
                   help='do not walk sub-folders of --input')
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    dry_run = not args.apply

    src = Path(args.input).expanduser()
    out = Path(args.output).expanduser()
    labels_dir = Path(args.labels_dir).expanduser() if args.labels_dir else None

    try:
        frames = collect_frames(src, labels_dir,
                                recursive=not args.no_recursive)
    except SplitError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2

    labeled_total = sum(1 for f in frames if f.labeled)
    if labeled_total == 0:
        print(f'error: 在 {src} 里没有找到任何已标注的图片'
              f'（共 {len(frames)} 张，均缺少非空 .txt 标注）。', file=sys.stderr)
        print('       请先用 labelImg 标注，再重新运行本脚本。', file=sys.stderr)
        return 3

    try:
        plan = build_plan(frames, val_ratio=args.val_ratio, seed=args.seed)
    except SplitError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2

    counts = plan.counts()
    labeled = len(plan.train) + len(plan.val)
    print('=' * 58)
    print(f'input       : {src}')
    print(f'output      : {out}{"  (dry run)" if dry_run else ""}')
    print(f'images found: {len(frames)}')
    print(f'annotated   : {labeled}   un-annotated -> test: {counts["test"]}')
    print(f'train / val : {counts["train"]} / {counts["val"]}'
          f'   (val_ratio={args.val_ratio}, seed={args.seed})')
    print('-' * 58)
    groups = plan.group_counts()
    for name in sorted(groups):
        info = groups[name]
        print(f'  {info["split"]:<9} {info["frames"]:>5}  {name}')
    print('=' * 58)

    if labeled == 0:
        print('error: nothing is annotated yet, so there is no train/val data.',
              file=sys.stderr)
        print('       annotate with labelImg first, then re-run.', file=sys.stderr)
        return 3

    stats = materialize(plan, out, dry_run=dry_run)
    write_split_report(plan, out, dry_run=dry_run)

    if not args.no_project:
        names = args.classes
        if not names:
            width = max(len(read_classes(plan)), 2)
            names = collect_class_names(src, default=width)
            if any(n.startswith('class') for n in names):
                print(f'\nnote: class names unknown, will write placeholders '
                      f'{names}. Pass --classes to name them '
                      f'(e.g. --classes cuvette solution), or edit '
                      f'dataset.yaml directly.')
        if dry_run:
            print(f'\n(dry run: {out / "dataset.yaml"} not written yet)')
        else:
            yaml_path = write_project(out, names)
            print(f'\nwrote YOLO project -> {yaml_path}')

    print(f'\nmoved: {stats}')
    if dry_run:
        print('\nDRY RUN - nothing was changed. Re-run with --apply to commit.')
    else:
        print('\nDone. Next:')
        print(f'  cd {out}')
        print('  pip install -r requirements.txt')
        print('  python train.py')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
