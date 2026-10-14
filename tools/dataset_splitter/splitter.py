"""Core logic for turning a folder of labelImg-annotated frames into a
trainable YOLO dataset.

Design rules that matter:

* **Group-aware splitting.** Frames coming from the same video are highly
  correlated. Splitting them at the image level leaks near-duplicates into
  validation and inflates the score. We therefore split by *group* (video),
  never by image.
* **Unlabeled frames become the test set.** A frame with no ``.txt`` (or an
  empty one) is by definition not annotated yet, so it is reserved as the
  final held-out test set and never touched by the train/val split.
* **Move, not copy.** Files are relocated (with a dry-run mode) so the source
  folder is left clean and a re-run is cheap.
"""
from __future__ import annotations

import json
import random
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.webp'}

# Metadata files written by the frame extractor.
_METADATA_NAMES = ('batch_summary.json', 'metadata.json')
_SUMMARY_FOLDERS = {'folder', 'source_video', 'video_filename', 'task_id'}


class SplitError(Exception):
    """Raised for user-fixable problems (bad paths, empty input, ...)."""


# ---------------------------------------------------------------- data model

@dataclass
class Frame:
    """One image and its (optional) YOLO label file."""
    image: Path
    label: Optional[Path]
    group: str

    @property
    def stem(self) -> str:
        return self.image.stem

    @property
    def labeled(self) -> bool:
        """True only if the ``.txt`` holds at least one real annotation line.

        labelImg happily saves an empty file when you open an image and click
        away, so file size alone is not enough - blank lines must not count.
        """
        if self.label is None:
            return False
        try:
            text = self.label.read_text(encoding='utf-8', errors='ignore')
        except OSError:
            return False
        return any(line.strip() for line in text.splitlines())

    def key(self) -> Tuple[str, str]:
        return (self.image.name, str(self.image.parent))


@dataclass
class SplitPlan:
    train: List[Frame] = field(default_factory=list)
    val: List[Frame] = field(default_factory=list)
    test: List[Frame] = field(default_factory=list)
    groups: Dict[str, str] = field(default_factory=dict)  # group -> split
    unlabeled: List[Frame] = field(default_factory=list)

    def counts(self) -> Dict[str, int]:
        return {'train': len(self.train), 'val': len(self.val),
                'test': len(self.test)}

    def group_counts(self) -> Dict[str, Dict[str, object]]:
        out: Dict[str, Dict[str, object]] = {
            g: {'split': split, 'frames': 0} for g, split in self.groups.items()}
        for f in self.train:
            self._bump(out, f, 'train')
        for f in self.val:
            self._bump(out, f, 'val')
        for f in self.test:
            # A group made only of un-annotated frames never got a split
            # assignment, so register it as a test-only group here.
            self._bump(out, f, 'test')
        return out

    @staticmethod
    def _bump(table: Dict[str, Dict[str, object]], frame: 'Frame',
              split: str) -> None:
        entry = table.setdefault(frame.group, {'split': split, 'frames': 0})
        entry['frames'] = int(entry['frames']) + 1


# ---------------------------------------------------------------- discovery

_GENERATED_DIRS = {'images', 'labels'}
_SPLIT_DIRS = {'train', 'val', 'test'}


def _in_generated_layout(parts: Sequence[str]) -> bool:
    """True for paths that a previously generated project owns.

    Matches ``<root>/images/<split>/x.jpg`` and ``<root>/labels/<split>/x.txt``
    by looking only at the *relative* parts, so an input folder that happens to
    be named ``images`` is still ingested when it sits at the root.
    """
    pairs = list(zip(parts, parts[1:]))
    return any(a in _GENERATED_DIRS and b in _SPLIT_DIRS for a, b in pairs)


def find_label(image: Path, labels_dir: Optional[Path] = None) -> Optional[Path]:
    """Locate the YOLO ``.txt`` for ``image``.

    Three layouts are supported, in priority order:

    1. an explicit ``labels_dir``;
    2. a sibling ``labels/`` tree -- the standard YOLO convention, e.g.
       ``<root>/images/a.jpg`` next to ``<root>/labels/a.txt``.  This is what
       ``yolo_data`` from the training project looks like, and getting it wrong
       silently reports "0 annotated images";
    3. the ``.txt`` sitting right next to the image (labelImg default).
    """
    if labels_dir is not None:
        candidate = labels_dir / (image.stem + '.txt')
        if candidate.is_file():
            return candidate
    # sibling labels/ tree, mirroring the image's path under it so that
    # images/clipA/a.jpg resolves to labels/clipA/a.txt
    for base in (image.parent.parent, image.parent):
        root = base.parent
        try:
            rel = image.relative_to(root / 'images')
        except ValueError:
            rel = None
        if rel is not None:
            candidate = root / 'labels' / rel.with_suffix('.txt')
            if candidate.is_file():
                return candidate
        candidate = base / 'labels' / (image.stem + '.txt')
        if candidate.is_file():
            return candidate
    sibling = image.with_suffix('.txt')
    if sibling.is_file():
        return sibling
    return None


def _group_from_metadata(root: Path) -> Dict[str, str]:
    """Map ``relative/folder/name.jpg`` -> group name using extractor output.

    Understands both layouts produced by the frame extractor:
    ``batch_summary.json`` (flat) and per-folder ``metadata.json`` (grouped).
    """
    mapping: Dict[str, str] = {}

    def _norm(video: str) -> str:
        return re.sub(r'\.[A-Za-z0-9]{2,4}$', '', Path(video).stem)

    for summary in root.rglob('batch_summary.json'):
        try:
            data = json.loads(summary.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        for task in data.get('tasks', []):
            folder = task.get('folder') or ''
            video = (task.get('source_video') or task.get('task_id') or folder)
            group = _norm(str(video))
            if not folder:
                continue
            for name in _frame_names(task):
                mapping[f'{folder}/{name}'] = group
            mapping[f'{folder}/'] = group

    for meta in root.rglob('metadata.json'):
        try:
            data = json.loads(meta.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        folder = meta.parent.name
        group = _norm(str(data.get('source_video') or folder))
        for name in _frame_names(data):
            mapping[f'{folder}/{name}'] = group
        mapping[f'{folder}/'] = group
    return mapping


def _frame_names(data: dict) -> Iterable[str]:
    frames = data.get('frame_files')
    if isinstance(frames, list):
        return [str(x) for x in frames]
    frames = (data.get('frames') or {}).get('files')
    if isinstance(frames, list):
        return [str(x) for x in frames]
    return []


def _group_from_name(image: Path) -> str:
    """Fallback grouping: ``clip01_000123.jpg`` -> ``clip01``."""
    stem = image.stem
    # strip a trailing frame counter such as _000123 or _123
    stripped = re.sub(r'[_-]?\d{3,}$', '', stem)
    return stripped or stem


def collect_frames(root: Path,
                   labels_dir: Optional[Path] = None,
                   recursive: bool = True) -> List[Frame]:
    """Walk ``root`` and build a :class:`Frame` per image.

    Grouping priority: extractor metadata > parent folder name > filename stem.
    """
    root = Path(root)
    if not root.is_dir():
        raise SplitError(f'输入目录不存在: {root}')

    meta_map = _group_from_metadata(root)
    globber = root.rglob('*') if recursive else root.glob('*')
    frames: List[Frame] = []
    for path in sorted(globber):
        if not path.is_file() or path.suffix.lower() not in IMAGE_EXTS:
            continue
        if _in_generated_layout(path.relative_to(root).parts):
            continue
        rel = path.relative_to(root).as_posix()
        folder = path.parent.name if path.parent != root else ''
        group = meta_map.get(rel) or meta_map.get(f'{folder}/') or folder
        if not group:
            group = _group_from_name(path)
        frames.append(Frame(image=path, label=find_label(path, labels_dir),
                            group=str(group)))
    if not frames:
        raise SplitError(f'目录中没有找到图片: {root}')
    return frames


# ---------------------------------------------------------------- splitting

def assign_groups(frames: Sequence[Frame], val_ratio: float = 0.2,
                  seed: int = 0, min_val_groups: int = 1) -> Dict[str, str]:
    """Decide which *groups* go to validation; the rest go to train.

    Groups are shuffled with a fixed seed and then greedily accumulated into
    validation until the frame budget is met. Whole groups stay together, so no
    two frames of the same video ever straddle the train/val boundary.

    A dataset whose frames all share one group cannot be split this way;
    :func:`build_plan` handles that case with contiguous pseudo-groups rather
    than returning an empty validation set.
    """
    if not 0.0 <= val_ratio < 1.0:
        raise SplitError(f'val_ratio 必须在 [0, 1) 之间，收到 {val_ratio}')

    labeled = [f for f in frames if f.labeled]
    if not labeled:
        raise SplitError('没有任何已标注的图片（缺少非空 .txt 标注文件）')

    sizes: Dict[str, int] = {}
    for f in labeled:
        sizes[f.group] = sizes.get(f.group, 0) + 1
    total = sum(sizes.values())
    groups = sorted(sizes)
    rng = random.Random(seed)
    rng.shuffle(groups)

    # Single group -> train only, otherwise validation would be empty.
    if len(groups) == 1:
        return {groups[0]: 'train'}

    target = total * val_ratio
    val_groups: List[str] = []
    acc = 0
    for g in groups:
        if len(val_groups) >= min_val_groups and acc >= target:
            break
        val_groups.append(g)
        acc += sizes[g]

    val_set = set(val_groups)
    return {g: ('val' if g in val_set else 'train') for g in groups}


def _chunk_frames(labeled: Sequence[Frame], val_ratio: float
                  ) -> Tuple[Dict[str, str], List[str]]:
    """Split a single-group dataset into contiguous pseudo-groups.

    Returns ``(chunk -> 'train'|'val', per-frame chunk name in sorted order)``.
    Frames are cut into contiguous blocks so that neighbouring (most
    correlated) frames stay together -- the best available when the dataset
    carries no session metadata.
    """
    total = len(labeled)
    # never create more chunks than there are frames to fill them
    n_chunks = max(2, min(10, int(round(1.0 / max(val_ratio, 0.05))), total))
    ordered = sorted(labeled, key=lambda f: f.key())
    base, extra = divmod(total, n_chunks)
    names: List[str] = []
    for i in range(n_chunks):
        size = base + (1 if i < extra else 0)
        names.extend([f'chunk{i:02d}'] * size)
    # never take chunk 0: that keeps a full block in train
    n_val = max(1, min(n_chunks - 1, int(round(n_chunks * val_ratio))))
    val_idx = {i for i in range(1, n_val + 1)}
    groups = {f'chunk{i:02d}': ('val' if i in val_idx else 'train')
              for i in range(n_chunks)}
    return groups, names


def build_plan(frames: Sequence[Frame], val_ratio: float = 0.2,
               seed: int = 0) -> SplitPlan:
    """Group-aware train/val split; unlabeled frames all go to test."""
    plan = SplitPlan()
    labeled = [f for f in frames if f.labeled]

    if len({f.group for f in labeled}) == 1 and len(labeled) > 1:
        # No session information: fall back to contiguous pseudo-groups.
        chunks, per_frame = _chunk_frames(labeled, val_ratio)
        base = labeled[0].group
        for f, chunk in zip(sorted(labeled, key=lambda x: x.key()), per_frame):
            f.group = f'{base}::{chunk}'
        plan.groups = {f'{base}::{c}': s for c, s in chunks.items()}
    else:
        plan.groups = assign_groups(frames, val_ratio=val_ratio, seed=seed)

    for f in frames:
        if not f.labeled:
            plan.test.append(f)
            continue
        split = plan.groups.get(f.group, 'train')
        (plan.val if split == 'val' else plan.train).append(f)
    plan.test.sort(key=lambda f: f.key())
    plan.train.sort(key=lambda f: f.key())
    plan.val.sort(key=lambda f: f.key())
    return plan


# ---------------------------------------------------------------- execution

def _safe_move(src: Path, dst: Path, dry_run: bool) -> Path:
    """Move ``src`` to ``dst``, never overwriting an existing file."""
    if dst.exists():
        stem, suffix, counter = dst.stem, dst.suffix, 1
        while dst.exists():
            dst = dst.with_name(f'{stem}_{counter}{suffix}')
            counter += 1
    if dry_run:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return dst


def materialize(plan: SplitPlan, out_root: Path,
                dry_run: bool = False) -> Dict[str, int]:
    """Copy/move frames into the YOLO folder layout under ``out_root``."""
    out_root = Path(out_root)
    stats = {'train': 0, 'val': 0, 'test': 0, 'labels': 0}
    for split in ('train', 'val', 'test'):
        for f in getattr(plan, split):
            img_dst = out_root / 'images' / split / f.image.name
            _safe_move(f.image, img_dst, dry_run)
            stats[split] += 1
            if f.label is not None and split != 'test':
                lbl_dst = out_root / 'labels' / split / (f.stem + '.txt')
                _safe_move(f.label, lbl_dst, dry_run)
                stats['labels'] += 1
    if not dry_run:
        (out_root / 'images').mkdir(parents=True, exist_ok=True)
        (out_root / 'labels').mkdir(parents=True, exist_ok=True)
        for split in ('train', 'val', 'test'):
            (out_root / 'images' / split).mkdir(parents=True, exist_ok=True)
            (out_root / 'labels' / split).mkdir(parents=True, exist_ok=True)
    return stats


def read_classes(plan: SplitPlan) -> List[int]:
    """Sorted unique class ids actually used in the train/val labels."""
    ids = set()
    for split in ('train', 'val'):
        for f in getattr(plan, split):
            if f.label is None:
                continue
            for line in f.label.read_text(encoding='utf-8',
                                         errors='ignore').splitlines():
                line = line.strip()
                if not line:
                    continue
                head = line.split()[0]
                try:
                    ids.add(int(float(head)))
                except ValueError:
                    continue
    return sorted(ids)


def write_split_report(plan: SplitPlan, out_root: Path,
                       dry_run: bool = False) -> Path:
    """Write ``splits.json`` describing what went where (audit trail)."""
    out_root = Path(out_root)
    if not dry_run:
        out_root.mkdir(parents=True, exist_ok=True)
    report = {
        'counts': plan.counts(),
        'groups': plan.group_counts(),
        'train': [f.image.name for f in plan.train],
        'val': [f.image.name for f in plan.val],
        'test': [f.image.name for f in plan.test],
    }
    path = out_root / 'splits.json'
    if dry_run:
        return path
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                    encoding='utf-8')
    return path


def collect_class_names(src: Path, default: int = 2) -> List[str]:
    """Read class names from ``data.yaml``/``dataset.yaml`` if present."""
    for name in ('data.yaml', 'dataset.yaml', 'data.yml', 'dataset.yml'):
        path = Path(src) / name
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding='utf-8')) \
                if path.suffix == '.json' else None
        except ValueError:
            data = None
        if data:
            return [str(x) for x in data.get('names', [])]
        try:
            import yaml  # type: ignore
            loaded = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
            names = loaded.get('names')
            if isinstance(names, dict):
                return [str(names[k]) for k in sorted(names)]
            if isinstance(names, list):
                return [str(x) for x in names]
        except Exception:  # noqa: BLE001 - yaml optional
            pass
    return [f'class{i}' for i in range(default)]
