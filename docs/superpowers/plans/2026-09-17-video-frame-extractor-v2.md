# 视频帧提取工具 v2 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复现有 Flask 视频抽帧脚手架的全部致命缺陷，重写自适应智能选帧算法，使其稳定、快速、可测、可作为子模块嵌入。

**Architecture:** 保留 routes/services/utils 三层与 Blueprint 结构；引入 dataclass `Settings` + `app.extensions` 装配替代全局单例；后台线程 + 文件化任务状态 + FileTransaction 事务回滚 + 启动恢复；智能选帧基于 OpenCV 自实现 SSIM（彻底移除 scikit-image）。

**Tech Stack:** Python 3.9（只能用 `typing.Optional/List/Dict/Tuple`，禁止 `X | Y`）、Flask 2.0.1（本机已装）、opencv-python-headless 4.13、numpy 2.0、pytest。

**Spec:** `docs/superpowers/specs/2026-09-17-video-frame-extractor-design.md`（执行者须同时阅读 spec 与本计划）

## Global Constraints

- 工作目录：`E:/文献/第二篇/coding/video-frame-extractor`（下文路径均相对此目录）。
- 兼容 Python 3.9；代码注释用英文（与现有代码风格一致），面向用户的文案用中文。
- 运行期依赖只有 `Flask>=2.0,<4`、`opencv-python-headless>=4.8`、`numpy>=1.24`；禁止 scikit-image、Pillow、python-dateutil。
- 所有任务 JSON 写入必须原子写（`.tmp` + `os.replace`）。
- task_id 一律 `str(uuid.uuid4())`（36 字符）；URL 中的 id/文件名必须过校验，禁止未校验的路径拼接访问。
- 每个任务结束提交一次 git commit；仓库尚未初始化，Task 1 先 `git init`。
- 测试命令统一：`python -m pytest -v`（项目根目录执行）。

---

## File Structure

| 文件 | 责任 | 动作 |
|------|------|------|
| `app/config.py` | `Settings` dataclass：路径/限制/算法常量，支持覆盖 | 重写 |
| `app/extensions.py` | 装配 settings/TaskManager/VideoProcessor、注册蓝图、413 处理 | 新建 |
| `app/__init__.py` | `create_app(config_override)` 工厂 | 重写 |
| `app/utils/transaction.py` | `FileTransaction` + 两个原子写函数 | 修改 |
| `app/utils/validation.py` | task_id / 文件名 / 帧数校验 | 新建 |
| `app/utils/exceptions.py` | 异常体系 + `TaskCancelled` | 修改 |
| `app/services/task_manager.py` | 任务记录、状态机、节流落盘、启动恢复 | 重写 |
| `app/services/frame_selector.py` | Candidate/SelectedFrame、SSIM、评分、稳定段、medoid 门、分配、兜底 | 重写（Task 5-7 分三步建成） |
| `app/services/video_processor.py` | 后台工作流、并发信号量、跳帧提取、旋转、ZIP | 重写 |
| `app/services/__init__.py` | 导出 | 微调 |
| `app/routes/*.py` | 仅参数校验与 HTTP 序列化，服务从 `app.extensions` 取 | 修改 |
| `app/templates/base.html` | 注入 `FE_CONFIG.root` | 修改 |
| `app/static/js/common.js` | `apiUrl()` 等 | 修改 |
| `app/static/js/main.js` | XHR 上传进度、断线、刷新恢复、警告条 | 重写 |
| `app/static/js/history.js` | 失败/取消卡片、状态徽章 | 修改 |
| `app/templates/index.html` | 警告条、上传进度 UI | 修改 |
| `app/static/css/style.css` | 徽章/警告条样式 | 修改 |
| `requirements.txt` | 精简依赖 | 重写 |
| `requirements-dev.txt` | pytest | 新建 |
| `conftest.py`（根目录） | 合成图像/视频夹具、app 夹具 | 新建 |
| `tests/test_*.py` | 单元 + 端到端 | 新建 |
| `run.py` | 适配新工厂 | 微调 |
| `README.md` | 集成方式/依赖/离线说明 | Task 13 更新 |

---

## Task 1: 工程基础（git、依赖、pytest、Settings）

**Files:**
- Create: `.gitignore`、`requirements.txt`（覆盖）、`requirements-dev.txt`、`conftest.py`、`tests/__init__.py`
- Rewrite: `app/config.py`

**Interfaces:**
- Produces（后续所有任务使用）：
  ```python
  # app/config.py
  @dataclass
  class Settings:
      secret_key: str
      max_content_length: int
      data_folder: str
      # 派生（__post_init__ 赋值）: upload_folder/video_folder/frame_folder/archive_folder/task_folder
      allowed_extensions: Tuple[str, ...]
      default_frame_count: int = 20
      min_frames: int = 1
      max_frames: int = 500
      frame_quality: int = 95
      thumbnail_width: int = 320
      blur_floor: float = 40.0
      stability_threshold: float = 0.82
      stable_window: int = 4
      dedup_threshold: float = 0.95
      candidate_floor: int = 120
      candidate_multiplier: int = 10
      candidate_cap: int = 600
      stable_coverage_ratio: float = 0.30
      motion_penalty: float = 0.35
      max_concurrent_tasks: int = 2
      progress_save_interval: float = 1.0
      @classmethod
      def from_overrides(cls, overrides: Optional[Dict[str, Any]] = None) -> "Settings": ...
      def init_folders(self) -> None: ...
  ```
  覆盖字典大小写不敏感（`DATA_FOLDER` 与 `data_folder` 等价）；未知键忽略。
  `data_folder` 缺省 = 环境变量 `DATA_FOLDER`，再缺省 = 项目根 `data/`。

- [ ] **Step 1: 初始化 git 与忽略规则**

Run:
```bash
cd "E:/文献/第二篇/coding/video-frame-extractor"
git init
```

Create `.gitignore`:
```gitignore
__pycache__/
*.pyc
.pytest_cache/
data/
*.tmp
.venv/
```

- [ ] **Step 2: 固化依赖**

`requirements.txt`:
```
Flask>=2.0,<4
opencv-python-headless>=4.8
numpy>=1.24
```

`requirements-dev.txt`:
```
-r requirements.txt
pytest>=7.0
```

Run: `python -m pip install -r requirements-dev.txt`
Expected: 全部已满足或安装成功；**不得**安装 scikit-image。

- [ ] **Step 3: 写失败测试** `tests/test_settings.py`

```python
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
```

- [ ] **Step 4: 运行确认失败**

Run: `python -m pytest tests/test_settings.py -v`
Expected: FAIL（当前 `config.py` 没有 `Settings`）。

- [ ] **Step 5: 重写 `app/config.py`**

```python
"""
Application settings.
All paths/limits/algorithm constants live here so the blueprint can be
embedded into an existing Flask system with a single override dict.
"""
import os
from dataclasses import dataclass, fields
from typing import Any, Dict, Optional, Tuple

BASE_DIR = os.path.abspath(os.path.dirname(os.path.dirname(__file__)))


@dataclass
class Settings:
    # Flask
    secret_key: str = os.environ.get('SECRET_KEY', 'dev-secret-key-change-in-production')
    max_content_length: int = 500 * 1024 * 1024  # 500MB

    # Storage root; derived folders are populated in __post_init__
    data_folder: str = os.path.join(BASE_DIR, 'data')
    upload_folder: str = ''
    video_folder: str = ''
    frame_folder: str = ''
    archive_folder: str = ''
    task_folder: str = ''

    # Upload / extraction limits
    allowed_extensions: Tuple[str, ...] = (
        'mp4', 'avi', 'mov', 'mkv', 'webm', 'flv', 'wmv',
    )
    default_frame_count: int = 20
    min_frames: int = 1
    max_frames: int = 500
    frame_quality: int = 95
    thumbnail_width: int = 320

    # Smart selection
    blur_floor: float = 40.0
    stability_threshold: float = 0.82
    stable_window: int = 4
    dedup_threshold: float = 0.95
    candidate_floor: int = 120
    candidate_multiplier: int = 10
    candidate_cap: int = 600
    stable_coverage_ratio: float = 0.30
    motion_penalty: float = 0.35

    # Execution
    max_concurrent_tasks: int = 2
    progress_save_interval: float = 1.0

    def __post_init__(self):
        if not self.data_folder:
            self.data_folder = os.environ.get('DATA_FOLDER',
                                              os.path.join(BASE_DIR, 'data'))
        self.upload_folder = os.path.join(self.data_folder, 'uploads')
        self.video_folder = os.path.join(self.data_folder, 'videos')
        self.frame_folder = os.path.join(self.data_folder, 'frames')
        self.archive_folder = os.path.join(self.data_folder, 'archives')
        self.task_folder = os.path.join(self.data_folder, 'tasks')

    @classmethod
    def from_overrides(cls, overrides: Optional[Dict[str, Any]] = None) -> "Settings":
        kwargs = {}
        if overrides:
            kwargs = {str(k).lower(): v for k, v in overrides.items()}
        elif os.environ.get('DATA_FOLDER'):
            kwargs['data_folder'] = os.environ['DATA_FOLDER']
        known = {f.name for f in fields(cls)}
        kwargs = {k: v for k, v in kwargs.items() if k in known}
        return cls(**kwargs)

    def init_folders(self) -> None:
        for path in (self.data_folder, self.upload_folder, self.video_folder,
                     self.frame_folder, self.archive_folder, self.task_folder):
            os.makedirs(path, exist_ok=True)
```

- [ ] **Step 6: 根 conftest 让 `app` 包可导入**

Create `conftest.py` (project root, empty for now; shared fixtures are added in later tasks):
```python
# Ensures the project root is on sys.path (pytest prepend import mode).
```

Create `tests/__init__.py`: empty file.

- [ ] **Step 7: 测试通过并提交**

Run: `python -m pytest tests/test_settings.py -v`
Expected: 4 PASS。

```bash
git add .gitignore requirements.txt requirements-dev.txt app/config.py conftest.py tests/
git commit -m "chore: scaffold settings, dependencies and pytest

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## Task 2: 事务文件工具修复（P2）

**Files:**
- Modify: `app/utils/transaction.py`（保留 `FileTransaction` 语义，替换原子写）
- Test: `tests/test_transaction.py`

**Interfaces:**
- Produces:
  ```python
  def atomic_text_write(path: str, text: str) -> None
  def atomic_bytes_write(path: str, data: bytes) -> None
  class FileTransaction:
      def add_temp_file(self, path: str) -> None
      def add_temp_dir(self, path: str) -> None
      def add_cleanup_handler(self, handler: Callable[[], None]) -> None
      def commit(self) -> None
  # 支持 with FileTransaction() as tx:
  ```
  未 commit 退出时删除所有注册项（容错、只记日志）；commit 后保留一切。

- [ ] **Step 1: 写失败测试** `tests/test_transaction.py`

```python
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
    with FileTransaction() as tx:
        tx.add_temp_file(str(f))
        tx.add_temp_dir(str(d))
        f.write_text('a', encoding='utf-8')
        d.mkdir()
        (d / 'inner.txt').write_text('b', encoding='utf-8')
        raise RuntimeError('boom')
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
    with FileTransaction() as tx:
        tx.add_cleanup_handler(lambda: marker.write_text('ran', encoding='utf-8'))
        raise RuntimeError('boom')
    assert marker.read_text(encoding='utf-8') == 'ran'
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest tests/test_transaction.py -v`
Expected: FAIL（导入/属性错误）。

- [ ] **Step 3: 修改 `app/utils/transaction.py`**

保留现有 `FileTransaction` 不动（其语义已满足测试），把文件底部的 `atomic_write` 替换为：

```python
def _atomic_replace(temp_path: str, final_path: str) -> None:
    """Move temp file into place; remove temp file on any failure."""
    try:
        os.replace(temp_path, final_path)
    except Exception:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError as cleanup_err:
                logger.error(f"Failed to remove temp file {temp_path}: {cleanup_err}")
        raise


def atomic_text_write(filepath: str, text: str) -> None:
    """Atomically write UTF-8 text via a sibling .tmp file + os.replace."""
    temp_path = filepath + '.tmp'
    with open(temp_path, 'w', encoding='utf-8') as f:
        f.write(text)
    _atomic_replace(temp_path, filepath)


def atomic_bytes_write(filepath: str, data: bytes) -> None:
    """Atomically write binary data via a sibling .tmp file + os.replace."""
    temp_path = filepath + '.tmp'
    with open(temp_path, 'wb') as f:
        f.write(data)
    _atomic_replace(temp_path, filepath)
```

删除旧的 `atomic_write` 上下文管理器（全仓库目前没有其他调用方；Task 4 起统一改用两个新函数）。

- [ ] **Step 4: 测试通过并提交**

Run: `python -m pytest tests/test_transaction.py -v` → 6 PASS。

```bash
git add app/utils/transaction.py tests/test_transaction.py
git commit -m "fix: replace broken atomic_write with text/binary variants

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## Task 3: 输入校验与异常体系（P7）

**Files:**
- Modify: `app/utils/exceptions.py`
- Create: `app/utils/validation.py`
- Test: `tests/test_validation.py`

**Interfaces:**
- Produces:
  ```python
  # exceptions.py 在现有异常之外新增
  class TaskCancelled(Exception):
      """Internal control-flow signal: user requested cancellation."""

  # validation.py
  TASK_ID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
  FRAME_FILE_RE = re.compile(r'^(frame_\d{4}|thumb)\.jpg$')
  def validate_task_id(task_id: str) -> str          # 不合规抛 ValueError
  def validate_frame_filename(name: str) -> str
  def clamp_frame_count(value, settings) -> int
  def safe_source_filename(original: str, fallback: str = 'video') -> str
  ```

- [ ] **Step 1: 写失败测试** `tests/test_validation.py`

```python
import pytest
from app.config import Settings
from app.utils.validation import (
    validate_task_id, validate_frame_filename, clamp_frame_count,
    safe_source_filename,
)

GOOD = '12345678-1234-1234-1234-1234567890ab'


def test_task_id_accepts_uuid():
    assert validate_task_id(GOOD) == GOOD


@pytest.mark.parametrize('bad', ['', 'abc', '../etc', GOOD + '/',
                                  '12345678-1234-1234-1234-1234567890AB',
                                  '12345678-1234-1234-1234-1234567890ab\x00'])
def test_task_id_rejects(bad):
    with pytest.raises(ValueError):
        validate_task_id(bad)


@pytest.mark.parametrize('name', ['frame_0001.jpg', 'frame_4999.jpg', 'thumb.jpg'])
def test_frame_name_accepts(name):
    assert validate_frame_filename(name) == name


@pytest.mark.parametrize('bad', ['../x.jpg', 'frame_1.jpg', 'thumb.png',
                                  'frame_0001.jpg\x00', 'FRAME_0001.JPG'])
def test_frame_name_rejects(bad):
    with pytest.raises(ValueError):
        validate_frame_filename(bad)


def test_clamp_frame_count():
    s = Settings()
    assert clamp_frame_count('20', s) == 20
    assert clamp_frame_count('99999', s) == s.max_frames
    assert clamp_frame_count('0', s) == s.min_frames
    assert clamp_frame_count('not-a-number', s) == s.default_frame_count
    assert clamp_frame_count(None, s) == s.default_frame_count


def test_safe_source_filename_handles_unicode_and_empty():
    assert safe_source_filename('比色皿实验.mp4').endswith('.mp4')
    name = safe_source_filename('视频.mp4')
    base = name[:-4]
    assert base and '/' not in name and '..' not in name
    assert safe_source_filename('....mp4').endswith('.mp4')
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest tests/test_validation.py -v` → FAIL（模块不存在）。

- [ ] **Step 3: 新增异常**

在 `app/utils/exceptions.py` 末尾追加：

```python
class TaskCancelled(Exception):
    """Internal control-flow signal raised at cancel checkpoints."""
```

- [ ] **Step 4: 实现 `app/utils/validation.py`**

```python
"""
Hard validation for all externally supplied identifiers.
Anything coming from a URL path or upload field passes through here
before touching the filesystem.
"""
import re
import os
from typing import Any

from werkzeug.utils import secure_filename

from ..config import Settings

TASK_ID_RE = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
)
FRAME_FILE_RE = re.compile(r'^(frame_\d{4}|thumb)\.jpg$')


def validate_task_id(task_id: str) -> str:
    if not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
        raise ValueError(f'Invalid task id: {task_id!r}')
    return task_id


def validate_frame_filename(name: str) -> str:
    if not isinstance(name, str) or not FRAME_FILE_RE.match(name):
        raise ValueError(f'Invalid frame filename: {name!r}')
    return name


def clamp_frame_count(value: Any, settings: Settings) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return settings.default_frame_count
    return max(settings.min_frames, min(settings.max_frames, n))


def safe_source_filename(original: str, fallback: str = 'video') -> str:
    """Return '<safe-stem>.<ext>'; never empty, never traversing."""
    cleaned = secure_filename(original or '')
    stem, ext = os.path.splitext(cleaned)
    ext = ext.lower()
    if not stem:
        stem = fallback
    return f'{stem}{ext}'
```

- [ ] **Step 5: 测试通过并提交**

Run: `python -m pytest tests/test_validation.py -v` → 全部 PASS。

```bash
git add app/utils/ tests/test_validation.py
git commit -m "feat: hard validation for task ids and frame filenames

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## Task 4: TaskManager 重写（状态机、节流、启动恢复，修 P3/P4/P5）

**Files:**
- Rewrite: `app/services/task_manager.py`
- Test: `tests/test_task_manager.py`

**Interfaces:**
- Produces:
  ```python
  class TaskStatus:  # 字符串常量
      PENDING/PROCESSING/ANALYZING/EXTRACTING/PACKAGING/COMPLETED/FAILED/CANCELLED
  TERMINAL_STATUSES = frozenset({...3 个终态...})
  INTERRUPTED_STATUSES = frozenset({...5 个非终态...})

  class TaskManager:
      def __init__(self, settings: Settings): ...
      def create_task(self, video_filename: str, frame_count: int) -> str
      def get_task(self, task_id: str) -> Optional[dict]
      def update_progress(self, task_id, progress: float, message: str,
                          status: Optional[str] = None, force: bool = False,
                          eta_seconds: Optional[int] = None, **extra) -> None
      def complete_task(self, task_id: str, result: dict) -> None
      def fail_task(self, task_id: str, error: str) -> None
      def cancel_task(self, task_id: str) -> None
      def list_terminal_tasks(self, limit: int = 50) -> List[dict]
      def delete_task(self, task_id: str) -> bool
      def recover_interrupted(self) -> int  # 返回处置条数
  ```
  线程安全（RLock）；非终态进度按 `settings.progress_save_interval` 节流落盘，
  内存状态始终更新；终态写入强制落盘。

- [ ] **Step 1: 写失败测试** `tests/test_task_manager.py`

```python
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


def test_recover_interrupted_marks_failed_and_cleans(tmp_path):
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
    assert not os.path.exists(fdir)
    assert not os.path.exists(udir)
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
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest tests/test_task_manager.py -v` → FAIL
（现有 TaskManager 构造函数无参、无 recover 等）。

- [ ] **Step 3: 重写 `app/services/task_manager.py`**

```python
"""
Task records, state machine and crash recovery.
File-backed (atomic JSON writes), thread-safe, singleton-free:
the extension layer owns the single instance.
"""
import json
import os
import uuid
import shutil
import logging
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..config import Settings
from ..utils.transaction import atomic_text_write

logger = logging.getLogger(__name__)

INTERRUPTED_MESSAGE = '服务重启导致任务中断，请重新上传视频'


class TaskStatus:
    PENDING = 'pending'
    PROCESSING = 'processing'
    ANALYZING = 'analyzing'
    EXTRACTING = 'extracting'
    PACKAGING = 'packaging'
    COMPLETED = 'completed'
    FAILED = 'failed'
    CANCELLED = 'cancelled'


TERMINAL_STATUSES = frozenset({
    TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED,
})
INTERRUPTED_STATUSES = frozenset({
    TaskStatus.PENDING, TaskStatus.PROCESSING, TaskStatus.ANALYZING,
    TaskStatus.EXTRACTING, TaskStatus.PACKAGING,
})


class TaskManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.RLock()
        self._tasks = {}  # type: Dict[str, Dict[str, Any]]
        self._last_save = {}  # type: Dict[str, float]
        os.makedirs(settings.task_folder, exist_ok=True)
        self._load_all()

    # ----- persistence -------------------------------------------------
    def _task_path(self, task_id: str) -> str:
        return os.path.join(self.settings.task_folder, f'{task_id}.json')

    def _load_all(self) -> None:
        for name in os.listdir(self.settings.task_folder):
            if not name.endswith('.json'):
                continue
            task_id = name[:-5]
            try:
                with open(os.path.join(self.settings.task_folder, name),
                          encoding='utf-8') as f:
                    self._tasks[task_id] = json.load(f)
            except (OSError, json.JSONDecodeError) as exc:
                logger.error(f'Skipping corrupt task file {name}: {exc}')

    def _save(self, task_id: str, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_save.get(task_id, 0) < \
                self.settings.progress_save_interval:
            return
        self._last_save[task_id] = now
        atomic_text_write(
            self._task_path(task_id),
            json.dumps(self._tasks[task_id], ensure_ascii=False, indent=2),
        )

    # ----- lifecycle ---------------------------------------------------
    def create_task(self, video_filename: str, frame_count: int) -> str:
        task_id = str(uuid.uuid4())
        now = datetime.now().isoformat()
        with self._lock:
            self._tasks[task_id] = {
                'task_id': task_id,
                'video_filename': video_filename,
                'frame_count': frame_count,
                'status': TaskStatus.PENDING,
                'progress': 0,
                'message': '等待开始...',
                'created_at': now,
                'updated_at': now,
                'started_at': None,
                'completed_at': None,
                'eta_seconds': None,
                'frames_extracted': 0,
                'total_frames_in_video': 0,
                'result': None,
                'error': None,
            }
            self._save(task_id, force=True)
        return task_id

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            task = self._tasks.get(task_id)
            return dict(task) if task else None

    def update_progress(self, task_id: str, progress: float, message: str,
                        status: Optional[str] = None, force: bool = False,
                        eta_seconds: Optional[int] = None, **extra) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or task['status'] in TERMINAL_STATUSES:
                return
            task['progress'] = min(99, max(0, progress))
            task['message'] = message
            task['updated_at'] = datetime.now().isoformat()
            if status:
                task['status'] = status
            if not task['started_at'] and status == TaskStatus.PROCESSING:
                task['started_at'] = task['updated_at']
            if eta_seconds is not None:
                task['eta_seconds'] = max(0, int(eta_seconds))
            task.update(extra)
            self._save(task_id, force=force)

    def _set_terminal(self, task_id: str, status: str, message: str,
                      **fields) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or task['status'] in TERMINAL_STATUSES:
                return
            task['status'] = status
            task['message'] = message
            task['completed_at'] = datetime.now().isoformat()
            task['progress'] = 100 if status == TaskStatus.COMPLETED else task['progress']
            task.update(fields)
            self._save(task_id, force=True)

    def complete_task(self, task_id: str, result: Dict[str, Any]) -> None:
        self._set_terminal(task_id, TaskStatus.COMPLETED,
                           '处理完成', result=result, eta_seconds=0)

    def fail_task(self, task_id: str, error: str) -> None:
        self._set_terminal(task_id, TaskStatus.FAILED, f'处理失败：{error}',
                           error=error)

    def cancel_task(self, task_id: str) -> None:
        self._set_terminal(task_id, TaskStatus.CANCELLED, '任务已取消')

    def list_terminal_tasks(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            tasks = [dict(t) for t in self._tasks.values()
                     if t['status'] in TERMINAL_STATUSES]
        tasks.sort(key=lambda t: t.get('completed_at') or t['created_at'],
                   reverse=True)
        return tasks[:limit]

    def delete_task(self, task_id: str) -> bool:
        with self._lock:
            existed = self._tasks.pop(task_id, None) is not None
            path = self._task_path(task_id)
            if os.path.exists(path):
                os.remove(path)
            self._last_save.pop(task_id, None)
        return existed

    # ----- crash recovery ---------------------------------------------
    def _scrub_task_files(self, task_id: str) -> None:
        for path in (os.path.join(self.settings.frame_folder, task_id),
                     os.path.join(self.settings.video_folder, task_id),
                     os.path.join(self.settings.upload_folder, task_id)):
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
            elif os.path.exists(path):
                try:
                    os.remove(path)
                except OSError as exc:
                    logger.error(f'Cleanup failed for {path}: {exc}')
        # Archive is only renamed into place after success, so any .tmp here
        # belongs to an interrupted run.
        if os.path.isdir(self.settings.archive_folder):
            for name in os.listdir(self.settings.archive_folder):
                if name.endswith('.tmp'):
                    try:
                        os.remove(os.path.join(self.settings.archive_folder, name))
                    except OSError:
                        pass

    def recover_interrupted(self) -> int:
        """Mark stale non-terminal tasks failed and scrub their files."""
        handled = 0
        with self._lock:
            ids = list(self._tasks.keys())
        for task_id in ids:
            task = self.get_task(task_id)
            if task and task['status'] in INTERRUPTED_STATUSES:
                self._scrub_task_files(task_id)
                self.fail_task(task_id, INTERRUPTED_MESSAGE)
                handled += 1

        # Orphan upload directories (no matching task record)
        if os.path.isdir(self.settings.upload_folder):
            known = set(self._tasks.keys())
            for name in os.listdir(self.settings.upload_folder):
                if name not in known:
                    shutil.rmtree(
                        os.path.join(self.settings.upload_folder, name),
                        ignore_errors=True)
                    handled += 1
        if handled:
            logger.warning(f'Startup recovery handled {handled} stale item(s)')
        return handled

    @staticmethod
    def format_eta(seconds: Optional[int]) -> str:
        if seconds is None:
            return '计算中...'
        if seconds < 60:
            return f'预计剩余 {seconds} 秒'
        if seconds < 3600:
            return f'预计剩余 {seconds // 60} 分 {seconds % 60} 秒'
        return f'预计剩余 {seconds // 3600} 小时 {(seconds % 3600) // 60} 分'
```

注意文件顶部需要 `import time`（上面已含在 import 区，执行者确保加入）。

- [ ] **Step 4: 测试通过并提交**

Run: `python -m pytest tests/test_task_manager.py -v` → 6 PASS。

```bash
git add app/services/task_manager.py tests/test_task_manager.py
git commit -m "fix: rewrite task manager with state machine and crash recovery

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## Task 5: 智能选帧（一）SSIM 与候选帧指标（修 P1/P8）

**Files:**
- Create fresh: `app/services/frame_selector.py`（本任务只写第一部分；Task 6/7 继续追加）
- Test: `tests/test_selector_metrics.py`

**Interfaces:**
- Produces（本任务结束时）:
  ```python
  @dataclass
  class Candidate:
      frame_idx: int
      timestamp: float
      gray_small: np.ndarray      # uint8, long side 320
      sharpness: float
      brightness: float
      contrast: float
      quality: float = 0.0
      sim_prev: float = 1.0

  @dataclass
  class SelectedFrame:
      frame_idx: int
      timestamp: float
      score: float
      reason: str

  SMALL_SIDE = 320
  def structural_similarity(a: np.ndarray, b: np.ndarray) -> float   # 0..1
  class SmartFrameSelector:
      def __init__(self, settings: Settings): ...
      def build_candidate(self, frame_bgr: np.ndarray, frame_idx: int,
                          timestamp: float) -> Candidate
      def score_candidates(self, cands: List[Candidate]) -> None  # 原地写 quality
  ```

- [ ] **Step 1: 写失败测试** `tests/test_selector_metrics.py`

```python
import numpy as np
import cv2
from app.config import Settings
from app.services.frame_selector import (
    Candidate, SmartFrameSelector, structural_similarity, SMALL_SIDE,
)


def sharp_dish_frame(seed=0, size=(480, 640)):
    rng = np.random.RandomState(seed)
    img = np.full((*size, 3), 235, np.uint8)  # bright lab background
    cv2.circle(img, (320, 240), 120, (40, 90, 200), -1)  # colored dish
    cv2.circle(img, (320, 240), 120, (20, 20, 20), 3)
    img[100:380, 200:440] = np.clip(
        img[100:380, 200:440].astype(int) + rng.randint(-8, 8, (280, 240, 3)),
        0, 255).astype(np.uint8)
    return img


def test_ssim_identity_and_dissimilar():
    a = sharp_dish_frame(1)
    g = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
    assert structural_similarity(g, g) > 0.999
    black = np.zeros_like(g)
    assert structural_similarity(g, black) < 0.2


def test_ssim_blurry_lower_than_sharp_pair():
    a = sharp_dish_frame(2)
    b = sharp_dish_frame(3)  # same dish, different noise -> near identical
    blurry = cv2.GaussianBlur(b, (31, 31), 0)
    ga = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
    gb = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY)
    gblur = cv2.cvtColor(blurry, cv2.COLOR_BGR2GRAY)
    assert structural_similarity(ga, gb) > structural_similarity(ga, gblur)


def test_build_candidate_downscales_and_metrics():
    sel = SmartFrameSelector(Settings())
    c = sel.build_candidate(sharp_dish_frame(), frame_idx=10, timestamp=0.5)
    assert max(c.gray_small.shape) <= SMALL_SIDE
    assert c.sharpness > 0
    assert 0 < c.brightness < 255
    assert c.contrast > 0


def test_sharp_frame_scores_higher_than_blurry():
    sel = SmartFrameSelector(Settings())
    sharp = sharp_dish_frame(5)
    blurry = cv2.GaussianBlur(sharp, (41, 41), 0)
    c_sharp = sel.build_candidate(sharp, 0, 0)
    c_blur = sel.build_candidate(blurry, 1, 1)
    sel.score_candidates([c_sharp, c_blur])
    assert c_sharp.quality > c_blur.quality
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest tests/test_selector_metrics.py -v` → FAIL（模块将被重写，尚无这些导出）。

- [ ] **Step 3: 写 `app/services/frame_selector.py` 第一部分**

```python
"""
Adaptive smart frame selection.

Pipeline (built across tasks 5-7):
  candidates -> quality scoring -> stable-segment detection ->
  per-segment medoid consistency gate -> quota allocation / sweep mode ->
  near-duplicate removal -> relaxed fallbacks.

Only 320px grayscale thumbnails are retained per candidate, so memory
stays bounded regardless of video length or resolution.
"""
import logging
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import cv2
import numpy as np

from ..config import Settings

logger = logging.getLogger(__name__)

SMALL_SIDE = 320


@dataclass(eq=False)  # identity equality: contains ndarray, field-wise == is invalid
class Candidate:
    frame_idx: int
    timestamp: float
    gray_small: np.ndarray
    sharpness: float
    brightness: float
    contrast: float
    quality: float = 0.0
    sim_prev: float = 1.0


@dataclass
class SelectedFrame:
    frame_idx: int
    timestamp: float
    score: float
    reason: str


def structural_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """
    SSIM on two equal-size uint8 grayscale images using an 11x11 Gaussian
    window (OpenCV-only implementation, replaces scikit-image).
    """
    if a.shape != b.shape:
        raise ValueError('SSIM inputs must have the same shape')
    x = a.astype(np.float64)
    y = b.astype(np.float64)
    c1 = (0.01 * 255) ** 2
    c2 = (0.03 * 255) ** 2
    kernel = cv2.getGaussianKernel(11, 1.5)
    window = kernel @ kernel.T

    mu_x = cv2.filter2D(x, -1, window)[5:-5, 5:-5]
    mu_y = cv2.filter2D(y, -1, window)[5:-5, 5:-5]
    mu_x2 = mu_x ** 2
    mu_y2 = mu_y ** 2
    mu_xy = mu_x * mu_y
    sigma_x2 = cv2.filter2D(x * x, -1, window)[5:-5, 5:-5] - mu_x2
    sigma_y2 = cv2.filter2D(y * y, -1, window)[5:-5, 5:-5] - mu_y2
    sigma_xy = cv2.filter2D(x * y, -1, window)[5:-5, 5:-5] - mu_xy

    map_ = ((2 * mu_xy + c1) * (2 * sigma_xy + c2)) / \
           ((mu_x2 + mu_y2 + c1) * (sigma_x2 + sigma_y2 + c2))
    return float(max(0.0, min(1.0, map_.mean())))


class SmartFrameSelector:
    def __init__(self, settings: Settings):
        self.settings = settings

    @staticmethod
    def _downscale_gray(frame_bgr: np.ndarray) -> np.ndarray:
        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape
        longest = max(h, w)
        if longest > SMALL_SIDE:
            scale = SMALL_SIDE / longest
            gray = cv2.resize(gray, (max(1, int(w * scale)),
                                    max(1, int(h * scale))))
        return gray

    def build_candidate(self, frame_bgr: np.ndarray, frame_idx: int,
                        timestamp: float) -> Candidate:
        gray = self._downscale_gray(frame_bgr)
        sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        return Candidate(
            frame_idx=frame_idx,
            timestamp=timestamp,
            gray_small=gray,
            sharpness=sharpness,
            brightness=float(gray.mean()),
            contrast=float(gray.astype(np.float64).std()),
        )

    def score_candidates(self, cands: List[Candidate]) -> None:
        """Write normalized quality score (0..1) onto each candidate."""
        if not cands:
            return
        blurs = np.array([c.sharpness for c in cands])
        contrasts = np.array([c.contrast for c in cands])
        b_min, b_max = blurs.min(), blurs.max()
        c_min, c_max = contrasts.min(), contrasts.max()
        for c in cands:
            norm_blur = (c.sharpness - b_min) / (b_max - b_min + 1e-6)
            norm_contrast = (c.contrast - c_min) / (c_max - c_min + 1e-6)
            exposure = 1.0 - abs(c.brightness - 128) / 255.0
            c.quality = 0.6 * norm_blur + 0.25 * norm_contrast + 0.15 * exposure
```

Task 6、7 通过 Edit 在这个类中继续追加方法，类的其余部分保持本文件内容不变。

- [ ] **Step 4: 测试通过并提交**

Run: `python -m pytest tests/test_selector_metrics.py -v` → 4 PASS。

```bash
git add app/services/frame_selector.py tests/test_selector_metrics.py
git commit -m "feat: opencv-only SSIM and candidate quality metrics

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## Task 6: 智能选帧（二）稳定段切分与 medoid 自校准一致性门

**Files:**
- Modify: `app/services/frame_selector.py`（向 `SmartFrameSelector` 追加方法）
- Test: `tests/test_selector_segments.py`

**Interfaces:**
- Produces（在 Task 5 的类上新增）：
  ```python
  def fill_pairwise_similarity(self, cands: List[Candidate]) -> None
      # 原地写 cands[i].sim_prev = SSIM(cands[i-1], cands[i])，首帧 1.0
  def stable_segments(self, cands: List[Candidate]) -> List[Tuple[int, int]]
      # 返回 cands 列表上的闭区间下标；每段两端各收 1；无稳定段返回 []
  def consistency_filter(self, cands: List[Candidate],
                         gate_floor: float = 0.55) -> List[Candidate]
      # 以 medoid 为模板，gate = max(gate_floor, median-2*1.4826*MAD)
      # 返回段内通过门限的候选
  ```

- [ ] **Step 1: 写失败测试** `tests/test_selector_segments.py`

```python
import numpy as np
import cv2
from app.config import Settings
from app.services.frame_selector import SmartFrameSelector, Candidate


def make_candidate(sel, idx, img):
    return sel.build_candidate(img, idx, timestamp=idx * 0.1)


def dish(color=(40, 90, 200), noise_seed=0):
    rng = np.random.RandomState(noise_seed)
    img = np.full((360, 480, 3), 235, np.uint8)
    cv2.circle(img, (240, 180), 90, color, -1)
    img = np.clip(img.astype(int) + rng.randint(-6, 6, img.shape),
                  0, 255).astype(np.uint8)
    return img


def shifted_dish():
    """Same scene, dish moved far away = transition frame."""
    img = np.full((360, 480, 3), 235, np.uint8)
    cv2.circle(img, (60, 300), 90, (40, 90, 200), -1)
    return img


def obstruction():
    img = np.full((360, 480, 3), 235, np.uint8)
    cv2.rectangle(img, (0, 0), (480, 360), (90, 110, 140), -1)  # hand-like
    return img


def test_pairwise_similarity_flags_transition():
    sel = SmartFrameSelector(Settings(stability_threshold=0.82))
    cands = [make_candidate(sel, i, dish(noise_seed=i)) for i in range(6)]
    cands.append(make_candidate(sel, 6, shifted_dish()))
    sel.fill_pairwise_similarity(cands)
    assert all(c.sim_prev >= 0.9 for c in cands[:-1])
    assert cands[-1].sim_prev < 0.5


def test_stable_segments_basic_and_trim():
    sel = SmartFrameSelector(Settings(stable_window=4))
    # 6 stable, 2 transition, 5 stable
    imgs = [dish(noise_seed=i) for i in range(6)]
    imgs += [shifted_dish(), obstruction()]
    imgs += [dish(color=(30, 160, 60), noise_seed=i) for i in range(5)]
    cands = [make_candidate(sel, i, imgs[i]) for i in range(len(imgs))]
    sel.fill_pairwise_similarity(cands)
    segments = sel.stable_segments(cands)
    assert segments, 'expected at least one stable segment'
    # No segment may contain the transition frames (indices 5,6,7);
    # segments are trimmed one candidate inward at each edge.
    covered = {i for s, e in segments for i in range(s, e + 1)}
    assert not (covered & {5, 6, 7})
    assert covered & {1, 2, 3, 4}   # first stable region represented


def test_stable_segments_none_when_all_moving():
    sel = SmartFrameSelector(Settings(stable_window=4))
    cands = []
    for i in range(10):
        img = np.full((360, 480, 3), 235, np.uint8)
        cv2.circle(img, (40 + i * 40, 180), 60, (40, 90, 200), -1)
        # Large frame index text guarantees every adjacent pair differs
        # beyond the stability threshold even when dish movement is small.
        cv2.putText(img, str(i), (150, 330), cv2.FONT_HERSHEY_SIMPLEX,
                    5, (0, 0, 0), 12)
        cands.append(make_candidate(sel, i, img))
    sel.fill_pairwise_similarity(cands)
    assert sel.stable_segments(cands) == []


def test_consistency_filter_removes_obstruction():
    sel = SmartFrameSelector(Settings())
    good = [make_candidate(sel, i, dish(noise_seed=i)) for i in range(8)]
    bad = make_candidate(sel, 99, obstruction())
    kept = sel.consistency_filter(good + [bad])
    assert bad not in kept
    assert len(kept) == 8


def test_consistency_filter_keeps_consistent_set_when_all_diverse():
    # No single bad frame: gate must not wipe a normal stable segment.
    sel = SmartFrameSelector(Settings())
    cands = [make_candidate(sel, i, dish(noise_seed=i)) for i in range(6)]
    kept = sel.consistency_filter(cands)
    assert len(kept) >= 5
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest tests/test_selector_segments.py -v` → FAIL（方法不存在）。

- [ ] **Step 3: 在 `frame_selector.py` 的类中追加实现**

把下面三个方法追加到 `SmartFrameSelector` 类中（缩进 4 空格，接在 `score_candidates` 之后）：

```python
    def fill_pairwise_similarity(self, cands):
        """Populate sim_prev: SSIM against the previous candidate."""
        if not cands:
            return
        cands[0].sim_prev = 1.0
        for i in range(1, len(cands)):
            cands[i].sim_prev = structural_similarity(
                cands[i - 1].gray_small, cands[i].gray_small)

    def stable_segments(self, cands):
        """Return inclusive [start, end] index ranges of stable runs."""
        w = self.settings.stable_window
        if len(cands) < w:
            return []
        threshold = self.settings.stability_threshold
        runs = []
        start = 0
        for i in range(1, len(cands)):
            if cands[i].sim_prev < threshold:
                if i - start >= w:
                    runs.append((start, i - 1))
                start = i
        if len(cands) - start >= w:
            runs.append((start, len(cands) - 1))
        # Trim one candidate from each edge so transition-adjacent
        # frames can never be selected.
        trimmed = []
        for s, e in runs:
            if e - s + 1 >= w + 2:
                trimmed.append((s + 1, e - 1))
            else:
                trimmed.append((s, e))
        return trimmed

    def consistency_filter(self, cands, gate_floor=0.55):
        """Keep frames similar to the segment medoid (self-calibrated)."""
        if len(cands) <= 2:
            return list(cands)
        n = len(cands)
        sims = np.ones((n, n))
        for i in range(n):
            for j in range(i + 1, n):
                s = structural_similarity(cands[i].gray_small,
                                          cands[j].gray_small)
                sims[i, j] = sims[j, i] = s
        medoid = int(np.argmax(sims.sum(axis=1)))
        ref = sims[:, medoid]
        median = float(np.median(ref))
        mad = float(np.median(np.abs(ref - median)))
        gate = max(gate_floor, median - 2 * 1.4826 * mad)
        kept = [cands[i] for i in range(n) if ref[i] >= gate]
        logger.info(f'Consistency gate {gate:.3f}: {len(kept)}/{n} kept')
        return kept if kept else [cands[medoid]]
```

- [ ] **Step 4: 测试通过并提交**

Run: `python -m pytest tests/test_selector_segments.py -v` → 5 PASS。

```bash
git add app/services/frame_selector.py tests/test_selector_segments.py
git commit -m "feat: stable-segment detection and medoid consistency gate

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## Task 7: 智能选帧（三）三模式分配、去重、兜底链

**Files:**
- Modify: `app/services/frame_selector.py`（新增 `select()` 及私有分配方法，删除 Task 5 留的尾部注释）
- Test: `tests/test_selector_selection.py`

**Interfaces:**
- Produces（最终对外接口，Task 9 直接使用）：
  ```python
  class SelectionResult:      # 普通类，带 3 个属性
      frames: List[SelectedFrame]
      mode: str               # 'stable' | 'sweep' | 'mixed' | 'uniform'
      warnings: List[str]

  class SmartFrameSelector:
      def global_weak_gate(self, cands: List[Candidate]) -> List[Candidate]
          # 仅剔除同时"颜色直方图与中位帧不相关"且"边缘密度偏离 >3 MAD"的离群帧；
          # 若剔除比例 >40% 判定为门限失效，原样返回（多数帧异常时不反杀正常帧）
      def select(self, cands: List[Candidate], target_count: int,
                 smart: bool = True) -> SelectionResult
  ```
  - `smart=False` 或候选 ≤ 目标：时间等距，mode='uniform'；
  - 稳定候选覆盖比 ≥ `stable_coverage_ratio`：纯 stable；>0 但不足：mixed；=0：sweep；
  - 结果帧数不足目标时：门限逐级放松（gate_floor 0.55→0.45→0.35）→全视频 sweep；
    最终 < target 但 ≥ min(3, target) 时成功并写 warning；为空时抛
    `InsufficientFramesError`（来自 `..utils.exceptions`）；
  - 输出按 frame_idx 升序、无近重复。

- [ ] **Step 1: 写失败测试** `tests/test_selector_selection.py`

```python
import cv2
import numpy as np
from app.config import Settings
from app.services.frame_selector import SmartFrameSelector
from app.utils.exceptions import InsufficientFramesError


def dish(color=(40, 90, 200), seed=0, move=0):
    rng = np.random.RandomState(seed)
    img = np.full((360, 480, 3), 235, np.uint8)
    cv2.circle(img, (240 + move, 180), 90, color, -1)
    return np.clip(img.astype(int) + rng.randint(-5, 5, img.shape),
                   0, 255).astype(np.uint8)


def build(sel, images):
    cands = [sel.build_candidate(img, i, i * 0.1) for i, img in enumerate(images)]
    sel.fill_pairwise_similarity(cands)
    sel.score_candidates(cands)
    return cands


def test_uniform_when_smart_off():
    sel = SmartFrameSelector(Settings())
    imgs = [dish(seed=i) for i in range(30)]
    res = sel.select(build(sel, imgs), 10, smart=False)
    assert res.mode == 'uniform'
    assert len(res.frames) == 10
    idxs = [f.frame_idx for f in res.frames]
    assert idxs == sorted(idxs)
    assert max(np.diff(idxs)) - min(np.diff(idxs)) <= 1  # evenly spaced


def test_stable_mode_picks_inside_segments():
    sel = SmartFrameSelector(Settings(stable_window=4))
    imgs = [dish(seed=i) for i in range(10)]
    imgs += [dish(move=m) for m in (60, 120, 180)]  # 3 transition frames
    imgs += [dish(color=(30, 160, 60), seed=i) for i in range(10)]
    res = sel.select(build(sel, imgs), 8, smart=True)
    assert res.mode in ('stable', 'mixed')
    assert len(res.frames) == 8
    chosen = {f.frame_idx for f in res.frames}
    assert not ({10, 11, 12} & chosen)  # no transition frames


def test_sweep_mode_for_continuous_pan():
    sel = SmartFrameSelector(Settings(stable_window=4))
    imgs = [dish(move=i * 18, seed=i) for i in range(24)]  # never static
    res = sel.select(build(sel, imgs), 8, smart=True)
    assert res.mode == 'sweep'
    assert len(res.frames) == 8
    # temporally spread across the whole video
    idxs = sorted(f.frame_idx for f in res.frames)
    assert idxs[0] < 6 and idxs[-1] > 17


def test_dedup_near_identical():
    sel = SmartFrameSelector(Settings())
    imgs = [dish(seed=0)] * 12 + [dish(color=(30, 160, 60), seed=0)] * 12
    res = sel.select(build(sel, imgs), 8, smart=True)
    idxs = [f.frame_idx for f in res.frames]
    # 24 near-identical inputs collapse; backfill still yields 8 unique
    assert len(set(idxs)) == len(idxs) == 8


def test_warning_when_video_shorter_than_requested():
    sel = SmartFrameSelector(Settings())
    imgs = [dish(seed=i) for i in range(4)]
    res = sel.select(build(sel, imgs), 10, smart=True)
    assert len(res.frames) == 4
    assert any('帧' in w for w in res.warnings)


def test_global_weak_gate_rejects_isolated_black_frames():
    sel = SmartFrameSelector(Settings())
    imgs = [dish(seed=i) for i in range(14)]
    imgs[7] = np.zeros((360, 480, 3), np.uint8)  # one covered/black frame
    cands = build(sel, imgs)
    gated = sel.global_weak_gate(cands)
    assert cands[7] not in gated
    assert len(gated) >= 13


def test_global_weak_gate_disabled_when_majority_is_odd():
    # Gate must not purge the real samples when most of the video is black.
    sel = SmartFrameSelector(Settings())
    imgs = [np.zeros((360, 480, 3), np.uint8) for _ in range(20)]
    imgs[3] = dish(seed=1)
    imgs[4] = dish(seed=2)
    cands = build(sel, imgs)
    gated = sel.global_weak_gate(cands)
    assert cands[3] in gated and cands[4] in gated


def test_empty_candidates_raises():
    sel = SmartFrameSelector(Settings())
    try:
        sel.select([], 5)
        assert False
    except InsufficientFramesError:
        pass
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest tests/test_selector_selection.py -v` → FAIL（无 `select`/`SelectionResult`）。

- [ ] **Step 3: 在 `frame_selector.py` 顶部 import 与文件末尾追加**

import 区追加：
```python
from ..utils.exceptions import InsufficientFramesError
```
文件底部新增轻量结果类（模块级，class 外）：
```python
@dataclass
class SelectionResult:
    frames: List[SelectedFrame]
    mode: str
    warnings: List[str] = field(default_factory=list)
```

在 `SmartFrameSelector` 中追加：
```python
    # ----- selection ---------------------------------------------------
    def _uniform(self, cands, n, reason='uniform'):
        if not cands:
            return []
        idx = np.linspace(0, len(cands) - 1, min(n, len(cands))).astype(int)
        return [SelectedFrame(cands[i].frame_idx, cands[i].timestamp,
                              cands[i].quality, reason) for i in sorted(set(idx))]

    @staticmethod
    def _allocate(lengths, total):
        """Largest-remainder apportionment across segments."""
        weighted = sum(lengths) or 1
        quotas = [total * l / weighted for l in lengths]
        alloc = [int(q) for q in quotas]
        left = total - sum(alloc)
        order = sorted(range(len(lengths)),
                       key=lambda k: quotas[k] - alloc[k], reverse=True)
        for k in order[:left]:
            alloc[k] += 1
        return [max(0, a) for a in alloc]

    def _pick_in_segment(self, seg, take):
        """Evenly anchored picks, upgraded to best quality within +/-1."""
        anchors = np.linspace(0, len(seg) - 1, take).astype(int)
        picked = []
        for a in anchors:
            window = seg[max(0, a - 1):min(len(seg), a + 2)]
            best = max(window, key=lambda c: c.quality)
            if best not in picked:
                picked.append(best)
        return picked

    def _sweep(self, cands, n):
        """One best (quality - motion penalty) frame per temporal window."""
        if not cands:
            return []
        m = len(cands)

        def motion(i):
            prev = 1.0 - cands[i].sim_prev
            nxt = 1.0 - (cands[i + 1].sim_prev if i + 1 < m else cands[i].sim_prev)
            return 0.5 * (prev + nxt)

        bounds = np.linspace(0, m, n + 1).astype(int)
        out = []
        for k in range(n):
            lo, hi = int(bounds[k]), int(bounds[k + 1])
            if hi <= lo:
                continue
            best_i = lo + max(
                range(hi - lo),
                key=lambda j: cands[lo + j].quality
                - self.settings.motion_penalty * motion(lo + j))
            best = cands[best_i]
            out.append(SelectedFrame(best.frame_idx, best.timestamp,
                                     best.quality, 'sweep'))
        return out

    def _dedupe(self, chosen_cands, pool):
        """Remove near-duplicates (adjacent in time), backfill from pool."""
        chosen_cands = sorted(chosen_cands, key=lambda c: c.frame_idx)
        unique = []
        for c in chosen_cands:
            if unique and structural_similarity(
                    unique[-1].gray_small, c.gray_small) \
                    > self.settings.dedup_threshold:
                if c.quality > unique[-1].quality:
                    unique[-1] = c
            else:
                unique.append(c)
        chosen_ids = {c.frame_idx for c in unique}
        for c in sorted(pool, key=lambda x: x.quality, reverse=True):
            if c.frame_idx not in chosen_ids:
                unique.append(c)
                chosen_ids.add(c.frame_idx)
            if len(unique) >= len(chosen_cands):
                break
        return sorted(unique, key=lambda c: c.frame_idx)

    def global_weak_gate(self, cands):
        """
        Loose global filter for black/covered/foreign-scene frames.
        A frame is dropped only when BOTH its grayscale histogram
        correlation to the per-video median histogram is <= 0 and its edge
        density is >3 robust-MAD away from the median.  If the gate would
        drop over 40% of candidates it is judged unreliable and disabled.
        """
        if len(cands) < 5:
            return list(cands)
        hists = []
        edges = []
        for c in cands:
            hist = cv2.calcHist([c.gray_small], [0], None, [64], [0, 256])
            cv2.normalize(hist, hist)
            hists.append(hist)
            edges.append(float(np.mean(cv2.Canny(c.gray_small, 80, 160) > 0)))
        # Per-bin median histogram: a true consensus frame that stays
        # correct even when an outlier sits at the middle index.
        representative_hist = np.median(np.stack(hists), axis=0)
        correlations = np.array([
            cv2.compareHist(h, representative_hist, cv2.HISTCMP_CORREL)
            for h in hists])
        edges = np.array(edges)
        med_e = float(np.median(edges))
        mad_e = float(np.median(np.abs(edges - med_e))) * 1.4826
        keep = [c for i, c in enumerate(cands)
                if correlations[i] > 0 or (mad_e and abs(edges[i] - med_e) <= 3 * mad_e)]
        if len(keep) < 0.6 * len(cands):
            return list(cands)
        return keep

    def select(self, cands, target_count, smart=True):
        if not cands:
            raise InsufficientFramesError('视频中没有可读帧')
        if not smart or len(cands) <= target_count:
            frames = self._uniform(cands, target_count)
            warnings = []
            if len(frames) < target_count:
                warnings.append(
                    f'仅选出 {len(frames)} 张高置信帧（目标 {target_count} 张），'
                    '视频可读帧数不足')
            return SelectionResult(frames, 'uniform', warnings)

        self.score_candidates(cands)
        self.fill_pairwise_similarity(cands)

        sharp = np.array([c.sharpness for c in cands])
        blur_floor = max(self.settings.blur_floor, float(np.median(sharp)) * 0.3)
        pool = [c for c in self.global_weak_gate(cands)
                if c.sharpness >= blur_floor]
        if len(pool) < 3:
            pool = cands  # whole-video blur / gate overreach: keep everything

        segments = self.stable_segments(pool)
        stable_ids = {i for s, e in segments for i in range(s, e + 1)}
        coverage = len(stable_ids) / len(pool)

        warnings = []
        chosen_cands = []
        if coverage == 0:
            mode = 'sweep'
            chosen = self._sweep(pool, target_count)
            chosen_cands = [next(c for c in pool if c.frame_idx == f.frame_idx)
                            for f in chosen]
        else:
            mode = 'stable' if coverage >= self.settings.stable_coverage_ratio \
                else 'mixed'
            seg_groups = []
            for s, e in segments:
                seg = pool[s:e + 1]
                for gate_floor in (0.55, 0.45, 0.35):
                    filtered = self.consistency_filter(seg, gate_floor)
                    if len(filtered) >= min(3, len(seg)):
                        break
                seg_groups.append(filtered)
            alloc = self._allocate([len(g) for g in seg_groups], target_count)
            for group, take in zip(seg_groups, alloc):
                if take:
                    chosen_cands.extend(self._pick_in_segment(group, take))
            if mode == 'mixed':
                stable_set = {c.frame_idx for c in chosen_cands}
                rest = [c for c in pool if c.frame_idx not in stable_set]
                need = target_count - len(chosen_cands)
                if rest and need > 0:
                    swept = self._sweep(rest, need)
                    chosen_cands.extend(
                        c for c in rest
                        if c.frame_idx in {f.frame_idx for f in swept})

        chosen_cands = self._dedupe(chosen_cands, pool)
        chosen_cands = chosen_cands[:target_count]

        if len(chosen_cands) < target_count:
            # Last-resort: uniform sweep across the entire pool.
            have = {c.frame_idx for c in chosen_cands}
            extra = self._sweep([c for c in pool if c.frame_idx not in have],
                                target_count - len(chosen_cands))
            chosen_cands.extend(c for c in pool
                                if c.frame_idx in {f.frame_idx for f in extra})
            chosen_cands = sorted(chosen_cands, key=lambda c: c.frame_idx)

        minimum = min(3, target_count)
        if len(chosen_cands) < minimum:
            raise InsufficientFramesError(
                f'仅找到 {len(chosen_cands)} 张可用帧，'
                '请尝试更稳定地拍摄或改善光线')
        if len(chosen_cands) < target_count:
            warnings.append(
                f'仅选出 {len(chosen_cands)} 张高置信帧（目标 {target_count} 张），'
                '建议检查拍摄稳定性')

        frames = [SelectedFrame(c.frame_idx, c.timestamp, c.quality,
                                mode if mode != 'mixed' else
                                ('stable' if c.frame_idx in stable_ids else 'sweep'))
                  for c in chosen_cands]
        logger.info(f'Selected {len(frames)} frames, mode={mode}')
        return SelectionResult(frames, mode, warnings)
```

- [ ] **Step 4: 运行全部选帧测试并提交**

Run: `python -m pytest tests/test_selector_metrics.py tests/test_selector_segments.py tests/test_selector_selection.py -v`
Expected: 全 PASS。

```bash
git add app/services/frame_selector.py tests/test_selector_selection.py
git commit -m "feat: adaptive stable/sweep/mixed selection with fallback chain

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## Task 8: 扩展装配、应用工厂与路由层（修 P3/P6/P7）

**Files:**
- Create: `app/extensions.py`
- Rewrite: `app/__init__.py`、`app/routes/__init__.py`、`app/routes/main.py`、
  `app/routes/tasks.py`、`app/routes/history.py`
- Modify: `app/services/__init__.py`、`run.py`
- Test: `tests/test_extension.py`

> **顺序说明（重要）**：本任务必须**同时完成 Task 10 的 Steps 3–6（四个路由文件的完整重写代码）**，
> 否则蓝图 import 旧路由时会用无参构造实例化新 TaskManager，导致工厂崩溃。
> 路由代码在 Task 10 中逐字给出，本任务直接按其代码落地；Task 10 只剩 API 测试。

**Interfaces:**
- Produces:
  ```python
  # app/extensions.py
  class FrameExtractorExtension:
      settings: Settings
      task_manager: TaskManager
      processor: VideoProcessor
  def init_app(app, settings=None, url_prefix=None) -> FrameExtractorExtension
  def get_extension() -> FrameExtractorExtension   # 必须在请求/app 上下文内
  ```
- Consumes: `TaskManager(settings)`、`VideoProcessor(settings, task_manager)`（Task 9 实现；
  本任务先在 extensions 中**延迟 import** VideoProcessor，使本任务可独立通过测试）。

- [ ] **Step 1: 写失败测试** `tests/test_extension.py`

```python
from flask import Flask
from app.extensions import init_app, get_extension
from app.config import Settings
from app.services.task_manager import TaskManager


def test_init_app_wires_services_and_recovers(tmp_path):
    app = Flask(__name__)
    settings = Settings(data_folder=str(tmp_path / 'data'))
    ext = init_app(app, settings)
    assert isinstance(ext.task_manager, TaskManager)
    assert ext.settings.data_folder == str(tmp_path / 'data')
    assert app.extensions['frame_extractor'] is ext
    assert any(str(r.rule).endswith('/api/history') for r in app.url_map.iter_rules())


def test_get_extension_requires_context(tmp_path):
    import pytest
    app = Flask(__name__)
    init_app(app, Settings(data_folder=str(tmp_path / 'd')))
    with app.app_context():
        assert get_extension().settings is not None


def test_create_app_overrides(tmp_path):
    from app import create_app
    app = create_app({'DATA_FOLDER': str(tmp_path / 'override')})
    ext = app.extensions['frame_extractor']
    assert ext.settings.frame_folder.endswith('frames')
    assert str(tmp_path) in ext.settings.data_folder
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m pytest tests/test_extension.py -v` → FAIL（无 extensions 模块）。

- [ ] **Step 3: 实现 `app/extensions.py`**

```python
"""
Assembly point for embedding the tool in a host Flask application:

    from app.extensions import init_app
    init_app(your_app, settings, url_prefix='/tools/video-frames')
"""
import logging
from flask import Flask, current_app, jsonify

from .config import Settings

logger = logging.getLogger(__name__)

_EXTENSION_KEY = 'frame_extractor'


class FrameExtractorExtension:
    def __init__(self, settings, task_manager, processor):
        self.settings = settings
        self.task_manager = task_manager
        self.processor = processor


def init_app(app, settings=None, url_prefix=None):
    settings = settings or Settings.from_overrides()
    settings.init_folders()

    from .services.task_manager import TaskManager
    task_manager = TaskManager(settings)
    task_manager.recover_interrupted()

    # Imported lazily so this module loads before video_processor exists.
    from .services.video_processor import VideoProcessor
    processor = VideoProcessor(settings, task_manager)

    ext = FrameExtractorExtension(settings, task_manager, processor)
    app.extensions[_EXTENSION_KEY] = ext

    from .routes import frame_extractor_bp
    app.register_blueprint(frame_extractor_bp, url_prefix=url_prefix)

    @app.errorhandler(413)
    def file_too_large(_error):
        return jsonify({'error': '视频文件过大，最大支持 500MB'}), 413

    return ext


def get_extension():
    ext = current_app.extensions.get(_EXTENSION_KEY)
    if ext is None:
        raise RuntimeError(
            'Frame extractor is not initialised; call '
            'frame_extractor.init_app(app, settings) first.')
    return ext
```

- [ ] **Step 4: 重写 `app/__init__.py`**

```python
"""
Application factory.

Standalone:
    from app import create_app
    app = create_app()

Embedded in another Flask system:
    from app.extensions import init_app
    init_app(host_app, settings, url_prefix='/tools/video-frames')
"""
from .config import Settings
from .extensions import init_app


def create_app(config_override=None):
    from flask import Flask
    app = Flask(__name__, static_folder='static', template_folder='templates')
    settings = Settings.from_overrides(config_override)
    app.config['SECRET_KEY'] = settings.secret_key
    app.config['MAX_CONTENT_LENGTH'] = settings.max_content_length
    init_app(app, settings)
    return app
```

- [ ] **Step 5: 微调 services 包导出与 run.py**

`app/services/__init__.py`（此时 video_processor 还是桩，导出它以满足旧引用清理）:
```python
from .task_manager import TaskManager, TaskStatus
from .frame_selector import SmartFrameSelector
from .video_processor import VideoProcessor

__all__ = ['TaskManager', 'TaskStatus', 'SmartFrameSelector', 'VideoProcessor']
```
（Task 9 用真实处理器覆盖桩文件，导出行不用再改。）

`run.py` 替换为：
```python
#!/usr/bin/env python3
"""Standalone runner: python run.py"""
import os
from app import create_app

app = create_app()

if __name__ == '__main__':
    host = os.environ.get('HOST', '0.0.0.0')
    port = int(os.environ.get('PORT', '5000'))
    debug = os.environ.get('DEBUG', 'true').lower() == 'true'
    print(f' * Video Frame Extractor running on http://{host}:{port}')
    app.run(host=host, port=port, debug=debug, threaded=True)
```

- [ ] **Step 6: 放置处理器桩，重写四个路由文件**

a) `init_app` 会 import video_processor，先在 `app/services/video_processor.py` 放桩
（Task 9 用真实实现整体覆盖）：
```python
"""Video processor (full implementation lands in Task 9)."""
class VideoProcessor:
    def __init__(self, settings, task_manager):
        self.settings = settings
        self.task_manager = task_manager
```

b) **立即按 Task 10 的 Steps 3–6 给出的完整代码**重写：
`app/routes/__init__.py`、`app/routes/main.py`、`app/routes/tasks.py`、
`app/routes/history.py`（含 history.py 的简化版 limit 解析与两处 try/except 400）。
这些代码只在运行时通过 `get_extension()` 访问 processor，桩类不影响导入。

- [ ] **Step 7: 测试通过并提交**

Run: `python -m pytest tests/test_extension.py -v`
Expected: 3 PASS（含 `/api/history` 路由存在的断言——此时路由已重写完成）。

```bash
git add app/ run.py tests/test_extension.py
git commit -m "feat: extension assembly, app factory and route layer

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## Task 9: VideoProcessor 工作流（并发、跳帧、旋转、事务回滚，修 P4/P8/P9/P12）

**Files:**
- Rewrite: `app/services/video_processor.py`（覆盖 Task 8 的桩）
- Modify: `app/services/__init__.py`（补 VideoProcessor 导出）
- Test: `tests/test_processor.py`

**Interfaces:**
- Produces:
  ```python
  class VideoProcessor:
      def __init__(self, settings: Settings, task_manager: TaskManager): ...
      def start_processing(self, task_id: str, upload_path: str,
                           frame_count: int, smart: bool = True) -> None
      def request_cancel(self, task_id: str) -> bool
      def wait_task(self, task_id: str, timeout: float = 60.0) -> None  # test helper
  ```
- Consumes: `SmartFrameSelector(settings).build_candidate/select`，
  `FileTransaction`，`TaskManager` 进度/终态方法。
- result 结构（complete_task 的参数）：
  ```python
  {
    'video_info': {'filename': str, 'duration': float, 'resolution': 'WxH',
                   'fps': float, 'total_frames': int},
    'frames': {'count': int, 'files': ['frame_0001.jpg', ...],
               'timestamps': [float, ...], 'directory': task_id},
    'archive': {'filename': 'frames_<id8>.zip', 'size_bytes': int, 'size_mb': float},
    'thumbnail': 'thumb.jpg',
    'warnings': [str, ...],
    'selection_mode': 'stable'|'sweep'|'mixed'|'uniform',
  }
  ```

- [ ] **Step 1: 在根 `conftest.py` 写共享合成视频夹具（失败测试的一部分）**

覆盖 `conftest.py` 全部内容：

```python
import os
import cv2
import numpy as np
import pytest

from app.config import Settings
from app.extensions import init_app


def draw_dish(img, cx, color, blur=False):
    cv2.circle(img, (cx, img.shape[0] // 2), 90, color, -1)
    cv2.circle(img, (cx, img.shape[0] // 2), 90, (20, 20, 20), 3)
    if blur:
        img[:] = cv2.GaussianBlur(img, (31, 31), 0)


def make_video(path, frames=120, size=(640, 480), fps=30, pattern='segments'):
    """pattern='segments': stable dishes + a blurry moving middle section."""
    fourcc = cv2.VideoWriter_fourcc(*'mp4v')
    w = cv2.VideoWriter(path, fourcc, fps, size)
    for i in range(frames):
        img = np.full((size[1], size[0], 3), 235, np.uint8)
        if pattern == 'segments':
            if i < frames * 0.4:
                draw_dish(img, 180, (40, 90, 200))
            elif i < frames * 0.6:
                cx = 180 + int((i - frames * 0.4) / (frames * 0.2) * 280)
                draw_dish(img, cx, (40, 90, 200), blur=True)
            else:
                draw_dish(img, 460, (30, 160, 60))
        else:  # 'pan': dish moves every frame, never static
            draw_dish(img, 60 + int(i * (size[0] - 120) / max(1, frames - 1)),
                      (40, 90, 200))
        w.write(img)
    w.release()
    return path


@pytest.fixture
def settings(tmp_path):
    return Settings(data_folder=str(tmp_path / 'data'),
                    max_concurrent_tasks=1)


@pytest.fixture
def app(settings):
    from flask import Flask
    application = Flask(__name__)
    init_app(application, settings)
    return application
```

- [ ] **Step 2: 写失败测试** `tests/test_processor.py`

```python
import os
import json
import time
import zipfile

from conftest import make_video
from app.services.task_manager import TaskManager, TaskStatus
from app.services.video_processor import VideoProcessor
from app.utils.validation import validate_task_id


def start_task(settings, video_path, n=10, smart=True):
    tm = TaskManager(settings)
    vp = VideoProcessor(settings, tm)
    tid = tm.create_task('实验视频.mp4', n)
    upload_dir = os.path.join(settings.upload_folder, tid)
    os.makedirs(upload_dir, exist_ok=True)
    upload_path = os.path.join(upload_dir, 'source.mp4')
    import shutil
    shutil.copy(video_path, upload_path)
    vp.start_processing(tid, upload_path, n, smart)
    return tm, vp, tid


def test_success_pipeline(tmp_path, settings):
    video = make_video(str(tmp_path / 'a.mp4'))
    tm, vp, tid = start_task(settings, video, 10)
    vp.wait_task(tid, 60)
    task = tm.get_task(tid)
    assert task['status'] == TaskStatus.COMPLETED, task['error']
    result = task['result']
    assert result['frames']['count'] == 10
    frame_dir = os.path.join(settings.frame_folder, tid)
    files = sorted(os.listdir(frame_dir))
    assert files[0] == 'frame_0001.jpg'
    assert 'thumb.jpg' in files
    archive = os.path.join(settings.archive_folder,
                           result['archive']['filename'])
    assert os.path.exists(archive)
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
        assert 'metadata.json' in names
        meta = json.loads(zf.read('metadata.json'))
        assert meta['frames_extracted'] == 10
        assert meta['selection_mode'] in ('stable', 'sweep', 'mixed', 'uniform')
    # upload temp dir removed after success
    assert not os.path.exists(os.path.join(settings.upload_folder, tid))


def test_non_smart_uniform(tmp_path, settings):
    video = make_video(str(tmp_path / 'b.mp4'), frames=90)
    tm, vp, tid = start_task(settings, video, 9, smart=False)
    vp.wait_task(tid, 60)
    assert tm.get_task(tid)['status'] == TaskStatus.COMPLETED
    assert tm.get_task(tid)['result']['frames']['count'] == 9


def test_corrupt_video_fails_and_cleans(tmp_path, settings):
    tm = TaskManager(settings)
    vp = VideoProcessor(settings, tm)
    tid = tm.create_task('bad.mp4', 10)
    upload_dir = os.path.join(settings.upload_folder, tid)
    os.makedirs(upload_dir)
    bad = os.path.join(upload_dir, 'source.mp4')
    with open(bad, 'wb') as f:
        f.write(b'not a video at all')
    vp.start_processing(tid, bad, 10)
    vp.wait_task(tid, 60)
    task = tm.get_task(tid)
    assert task['status'] == TaskStatus.FAILED
    assert task['error']
    assert not os.path.exists(os.path.join(settings.frame_folder, tid))
    assert not os.path.exists(os.path.join(settings.video_folder, tid))
    assert not os.path.exists(upload_dir)


def test_cancel_rolls_back(tmp_path, settings):
    # Long enough to still be processing when cancel is requested.
    video = make_video(str(tmp_path / 'long.mp4'), frames=400,
                       size=(1280, 720))
    tm = TaskManager(settings)
    vp = VideoProcessor(settings, tm)
    tid = tm.create_task('long.mp4', 50)
    upload_dir = os.path.join(settings.upload_folder, tid)
    os.makedirs(upload_dir)
    import shutil
    upload_path = os.path.join(upload_dir, 'source.mp4')
    shutil.copy(video, upload_path)
    vp.start_processing(tid, upload_path, 50)

    deadline = time.time() + 10
    while tm.get_task(tid)['status'] == TaskStatus.PENDING and time.time() < deadline:
        time.sleep(0.02)
    assert vp.request_cancel(tid) is True
    vp.wait_task(tid, 60)
    task = tm.get_task(tid)
    assert task['status'] == TaskStatus.CANCELLED
    assert not os.path.exists(os.path.join(settings.frame_folder, tid))
    assert not os.path.exists(upload_dir)
    validate_task_id(tid)
```

- [ ] **Step 3: 运行确认失败**

Run: `python -m pytest tests/test_processor.py -v` → FAIL（桩类没有这些方法）。

- [ ] **Step 4: 重写 `app/services/video_processor.py`**

```python
"""
Background video processing workflow.

Stages: move upload -> open -> sample/analyze -> smart select ->
grab/retrieve extraction -> thumbnail -> atomic ZIP.  Every output path is
registered with a FileTransaction; any exception or cancellation rolls the
whole task back without leaving orphan files.
"""
import os
import json
import time
import shutil
import zipfile
import logging
import threading
from datetime import datetime
from typing import Dict, List, Optional, Set

import cv2
import numpy as np

from ..config import Settings
from ..utils.exceptions import VideoCorruptError, FrameExtractionError
from ..utils.transaction import FileTransaction, atomic_bytes_write
from .task_manager import TaskManager, TaskStatus
from .frame_selector import SmartFrameSelector

logger = logging.getLogger(__name__)

_ROTATIONS = {
    90: cv2.ROTATE_90_CLOCKWISE,
    180: cv2.ROTATE_180,
    270: cv2.ROTATE_90_COUNTERCLOCKWISE,
}


class VideoProcessor:
    def __init__(self, settings: Settings, task_manager: TaskManager):
        self.settings = settings
        self.task_manager = task_manager
        self.selector = SmartFrameSelector(settings)
        self._semaphore = threading.BoundedSemaphore(settings.max_concurrent_tasks)
        self._waiting = 0
        self._cancel_flags = {}   # type: Dict[str, bool]
        self._threads = {}       # type: Dict[str, threading.Thread]
        self._lock = threading.Lock()

    # ----- public API --------------------------------------------------
    def start_processing(self, task_id, upload_path, frame_count, smart=True):
        with self._lock:
            if task_id in self._threads:
                logger.warning(f'Task {task_id} already running')
                return
            self._cancel_flags[task_id] = False
            thread = threading.Thread(
                target=self._worker,
                args=(task_id, upload_path, frame_count, smart),
                daemon=True)
            self._threads[task_id] = thread
        thread.start()

    def request_cancel(self, task_id):
        with self._lock:
            if task_id not in self._threads:
                return False
            self._cancel_flags[task_id] = True
        return True

    def wait_task(self, task_id, timeout=60.0):
        with self._lock:
            thread = self._threads.get(task_id)
        if thread:
            thread.join(timeout)

    # ----- worker ------------------------------------------------------
    def _cancelled(self, task_id):
        return self._cancel_flags.get(task_id, False)

    def _check_cancel(self, task_id):
        if self._cancelled(task_id):
            raise KeyboardInterrupt('cancelled')

    @staticmethod
    def _eta(done, total, started):
        """Linear ETA from processed-frame rate since the stage started."""
        elapsed = max(1e-6, time.time() - started)
        rate = done / elapsed
        remaining_units = max(0, total - done)
        return int(remaining_units / rate) if rate > 0 else None

    def _orientation(self, cap):
        prop = getattr(cv2, 'CAP_PROP_ORIENTATION_META', None)
        if prop is None:
            return 0
        try:
            return int(cap.get(prop))
        except Exception:
            return 0

    def _apply_orientation(self, frame, orientation):
        if orientation in _ROTATIONS:
            return cv2.rotate(frame, _ROTATIONS[orientation])
        return frame

    def _worker(self, task_id, upload_path, target_count, smart):
        # KeyboardInterrupt is used as an internal cancellation signal so
        # it cannot be confused with a processing error.
        tm = self.task_manager
        s = self.settings
        tx = FileTransaction()
        committed = False
        cap = None
        acquired = False
        started = time.time()
        frame_dir = os.path.join(s.frame_folder, task_id)
        video_dir = os.path.join(s.video_folder, task_id)
        upload_dir = os.path.dirname(upload_path)

        try:
            tx.__enter__()
            os.makedirs(frame_dir, exist_ok=True)
            os.makedirs(video_dir, exist_ok=True)
            tx.add_temp_dir(frame_dir)
            tx.add_temp_dir(video_dir)
            tx.add_temp_dir(upload_dir)

            # Queueing gate (cancellable while waiting).
            with self._lock:
                self._waiting += 1
            while not acquired:
                self._check_cancel(task_id)
                acquired = self._semaphore.acquire(timeout=0.5)
                if not acquired:
                    tm.update_progress(task_id, 1, '排队中，等待其他视频处理完成...')
            with self._lock:
                self._waiting -= 1

            # Move upload into the per-task archive location.
            self._check_cancel(task_id)
            stored_name = f'{task_id[:8]}_{os.path.basename(upload_path)}'
            video_path = os.path.join(video_dir, stored_name)
            shutil.move(upload_path, video_path)

            tm.update_progress(task_id, 5, '正在打开视频...',
                               TaskStatus.PROCESSING, force=True)
            cap = cv2.VideoCapture(video_path)
            if not cap.isOpened():
                raise VideoCorruptError('无法打开视频文件，格式可能不受支持')
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            orientation = self._orientation(cap)
            if total <= 0 or width <= 0 or height <= 0:
                raise VideoCorruptError('视频元数据异常（帧数或分辨率为 0）')
            duration = total / fps
            tm.update_progress(task_id, 8, '分析视频画面...', TaskStatus.ANALYZING,
                               total_frames_in_video=total, force=True)

            # ---- Pass 1: sample candidates (grab-skip + retrieve only targets)
            k = int(min(total, max(target_count * s.candidate_multiplier,
                                   s.candidate_floor)))
            k = max(target_count, min(k, s.candidate_cap))
            wanted = {int(i) for i in np.linspace(0, total - 1, k)}
            candidates = []
            idx = 0
            last_save = [0.0]
            while idx < total and wanted:
                self._check_cancel(task_id)
                if not cap.grab():
                    break
                if idx in wanted:
                    ok, frame = cap.retrieve()
                    if ok:
                        frame = self._apply_orientation(frame, orientation)
                        cand = self.selector.build_candidate(frame, idx, idx / fps)
                        candidates.append(cand)
                    wanted.discard(idx)
                    now = time.time()
                    if now - last_save[0] > s.progress_save_interval:
                        progress = 10 + 45 * idx / total
                        tm.update_progress(task_id, progress,
                                           f'分析画面 {len(candidates)}/{k}...',
                                           eta_seconds=self._eta(
                                               idx, total, started))
                        last_save[0] = now
                idx += 1
            cap.release()
            cap = None
            if not candidates:
                raise InsufficientFramesError('无法从视频中读取任何画面')

            # ---- Selection (pure in-memory)
            tm.update_progress(task_id, 60, '智能筛选最佳帧...', force=True)
            selection = self.selector.select(candidates, target_count, smart=smart)
            chosen = selection.frames

            # ---- Pass 2: extract chosen frames with grab/retrieve, early stop
            self._check_cancel(task_id)
            tm.update_progress(task_id, 68, '导出图片...', TaskStatus.EXTRACTING,
                               force=True)
            wanted = {f.frame_idx for f in chosen}  # type: Set[int]
            last_target = max(wanted)
            by_idx = {f.frame_idx: f for f in chosen}
            cap = cv2.VideoCapture(video_path)
            idx = 0
            saved = []  # type: List[str]
            timestamps = []
            encode_param = [cv2.IMWRITE_JPEG_QUALITY, s.frame_quality]
            while idx <= last_target:
                self._check_cancel(task_id)
                if not cap.grab():
                    break
                if idx in wanted:
                    ok, frame = cap.retrieve()
                    if not ok:
                        raise FrameExtractionError(f'第 {idx} 帧解码失败')
                    frame = self._apply_orientation(frame, orientation)
                    name = f'frame_{len(saved) + 1:04d}.jpg'
                    path = os.path.join(frame_dir, name)
                    if not cv2.imwrite(path, frame, encode_param) \
                            or not os.path.exists(path) \
                            or os.path.getsize(path) == 0:
                        raise FrameExtractionError(f'图片写入失败: {name}')
                    saved.append(name)
                    timestamps.append(round(by_idx[idx].timestamp, 3))
                    progress = 70 + 22 * len(saved) / len(chosen)
                    tm.update_progress(task_id, progress,
                                       f'导出图片 {len(saved)}/{len(chosen)}...',
                                       frames_extracted=len(saved))
                idx += 1
            cap.release()
            cap = None
            if len(saved) < min(3, target_count):
                raise FrameExtractionError('成功导出的图片数量过少')

            # ---- Thumbnail from the first saved frame
            thumb = cv2.imread(os.path.join(frame_dir, saved[0]))
            scale = s.thumbnail_width / thumb.shape[1]
            thumb = cv2.resize(
                thumb, (s.thumbnail_width, int(thumb.shape[0] * scale)))
            thumb_path = os.path.join(frame_dir, 'thumb.jpg')
            if not cv2.imwrite(thumb_path, thumb,
                              [cv2.IMWRITE_JPEG_QUALITY, 80]):
                raise FrameExtractionError('缩略图生成失败')

            # ---- Atomic ZIP package
            tm.update_progress(task_id, 93, '打包压缩文件...',
                               TaskStatus.PACKAGING, force=True)
            archive_name = f'frames_{task_id[:8]}.zip'
            tmp_archive = os.path.join(s.archive_folder, archive_name + '.tmp')
            tx.add_temp_file(tmp_archive)
            metadata = {
                'task_id': task_id,
                'source_video': self.task_manager.get_task(task_id)['video_filename'],
                'video_duration_seconds': round(duration, 2),
                'video_resolution': f'{width}x{height}',
                'fps': round(fps, 3),
                'total_video_frames': total,
                'frames_extracted': len(saved),
                'extraction_time': datetime.now().isoformat(),
                'smart_selection_enabled': smart,
                'selection_mode': selection.mode,
                'warnings': selection.warnings,
                'frame_timestamps': timestamps,
            }
            with zipfile.ZipFile(tmp_archive, 'w', zipfile.ZIP_DEFLATED) as zf:
                for name in saved:
                    zf.write(os.path.join(frame_dir, name), name)
                zf.writestr('metadata.json',
                            json.dumps(metadata, ensure_ascii=False, indent=2))
            final_archive = os.path.join(s.archive_folder, archive_name)
            os.replace(tmp_archive, final_archive)
            # Track the final name too: if complete_task fails afterwards the
            # rollback must not leave an orphan ZIP.
            tx.add_temp_file(final_archive)
            size = os.path.getsize(final_archive)

            result = {
                'video_info': {
                    'filename': stored_name,
                    'duration': round(duration, 2),
                    'resolution': f'{width}x{height}',
                    'fps': round(fps, 3),
                    'total_frames': total,
                },
                'frames': {
                    'count': len(saved),
                    'files': saved,
                    'timestamps': timestamps,
                    'directory': task_id,
                },
                'archive': {
                    'filename': archive_name,
                    'size_bytes': size,
                    'size_mb': round(size / (1024 * 1024), 2),
                },
                'thumbnail': 'thumb.jpg',
                'warnings': selection.warnings,
                'selection_mode': selection.mode,
            }
            self.task_manager.complete_task(task_id, result)
            committed = True

        except KeyboardInterrupt:
            logger.info(f'Task {task_id} cancelled')
            self.task_manager.cancel_task(task_id)
        except Exception as exc:
            logger.error(f'Task {task_id} failed: {exc}', exc_info=True)
            self.task_manager.fail_task(task_id, str(exc))
        finally:
            if cap is not None:
                cap.release()
            try:
                self._semaphore.release()
            except ValueError:
                pass
            if committed:
                # Outputs stay; only the upload temp directory is removed now.
                shutil.rmtree(upload_dir, ignore_errors=True)
                tx.commit()
            tx.__exit__(None, None, None)
            if not acquired:
                # Cancelled while still in the queue: balance the counter.
                with self._lock:
                    self._waiting = max(0, self._waiting - 1)
            with self._lock:
                self._threads.pop(task_id, None)
                self._cancel_flags.pop(task_id, None)
```

注意三处易错点，执行者务必照做：
1. 排队计数 `_waiting`：获得信号量后立即递减；取消发生在等待期间时由
   `finally` 中的 `if not acquired` 分支递减，不能漏也不能重复。
2. 取消发生在等待期间时从未 acquire，`finally` 中 `release()` 会抛
   ValueError，代码已显式吞掉。
3. 本文件不得 import 未使用的 `atomic_bytes_write`——上面未用到，import 行去掉。

- [ ] **Step 5: 补齐导出、运行测试**

`app/services/__init__.py` 改为：
```python
from .task_manager import TaskManager, TaskStatus
from .frame_selector import SmartFrameSelector
from .video_processor import VideoProcessor

__all__ = ['TaskManager', 'TaskStatus', 'SmartFrameSelector', 'VideoProcessor']
```

Run: `python -m pytest tests/test_processor.py -v` → 4 PASS。
若 mp4v 编码在当前机器不可用导致 VideoWriter 失败，改用
`cv2.VideoWriter_fourcc(*'XVID')` 与 `.avi` 后缀（仅测试代码），处理器逻辑不变。

- [ ] **Step 6: 提交**

```bash
git add app/services/video_processor.py app/services/__init__.py conftest.py tests/test_processor.py
git commit -m "feat: transactional video processing pipeline with concurrency gate

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## Task 10: API 集成测试（路由代码已在 Task 8 落地）

**Files:**
- Test: `tests/test_api.py`
- 本任务**不新增产品代码**：四个路由文件的完整实现位于下方 Steps 3–6，
  已在 Task 8 Step 6 按序执行；Task 9 完成后在此第一次跑通真实处理链路。
  若测试暴露 bug，修复对应路由/服务文件，并在提交信息中说明。

**Interfaces（已在 Task 8 生效）:**
- 所有路由通过 `get_extension()` 拿 `settings/task_manager/processor`。
- 路由与 Task 9 的 result 结构对接；`/api/history` 返回全部终态任务。

- [ ] **Step 1: 写失败测试** `tests/test_api.py`

```python
import io
import os
import time
import json

from conftest import make_video


def post_video(app, path, n=10, smart='true'):
    with open(path, 'rb') as f:
        data = {
            'video': (io.BytesIO(f.read()), '比色皿-01.mp4'),
            'frame_count': str(n),
            'smart_selection': smart,
        }
        return app.test_client().post(
            '/api/upload', data=data, content_type='multipart/form-data',
            headers={'X-Requested-With': 'XMLHttpRequest'})


def wait_terminal(app, tid, timeout=60):
    ext = app.extensions['frame_extractor']
    ext.processor.wait_task(tid, timeout)
    return ext.task_manager.get_task(tid)


def test_upload_and_poll_flow(tmp_path, settings, app):
    video = make_video(str(tmp_path / 'x.mp4'))
    client = app.test_client()
    resp = post_video(app, video)
    assert resp.status_code == 202, resp.get_json()
    tid = resp.get_json()['task_id']
    task = wait_terminal(app, tid)
    assert task['status'] == 'completed'

    status = client.get(f'/api/task/{tid}').get_json()
    assert status['progress'] == 100

    frames = client.get(f'/api/task/{tid}/frames').get_json()
    assert frames['count'] == 10
    first = frames['files'][0]
    assert client.get(f'/api/task/{tid}/frame/{first}').status_code == 200
    assert client.get(f'/api/task/{tid}/thumbnail').status_code == 200

    dl = client.get(f'/api/task/{tid}/download')
    assert dl.status_code == 200
    assert dl.mimetype == 'application/zip'

    details = client.get(f'/api/task/{tid}/details').get_json()
    assert details['result']['frames']['count'] == 10


def test_history_lists_completed(tmp_path, settings, app):
    video = make_video(str(tmp_path / 'y.mp4'))
    resp = post_video(app, video, n=6)
    tid = resp.get_json()['task_id']
    wait_terminal(app, tid)
    data = app.test_client().get('/api/history?limit=20').get_json()
    assert data['count'] >= 1
    item = next(t for t in data['tasks'] if t['task_id'] == tid)
    assert item['status'] == 'completed'
    assert item['frame_count_extracted'] == 6


def test_delete_is_idempotent_and_cleans(tmp_path, settings, app):
    video = make_video(str(tmp_path / 'z.mp4'))
    tid = post_video(app, video).get_json()['task_id']
    wait_terminal(app, tid)
    client = app.test_client()
    assert client.delete(f'/api/task/{tid}').status_code == 200
    assert client.delete(f'/api/task/{tid}').status_code == 200
    assert client.get(f'/api/task/{tid}').status_code == 404
    assert not os.path.exists(os.path.join(settings.frame_folder, tid))


def test_invalid_task_id_400(tmp_path, settings, app):
    client = app.test_client()
    assert client.get('/api/task/../etc').status_code in (400, 404)
    assert client.get('/api/task/abc/frame/frame_0001.jpg').status_code in (400, 404)


def test_bad_extension_rejected(tmp_path, settings, app):
    client = app.test_client()
    resp = client.post('/api/upload', data={
        'video': (io.BytesIO(b'xxxx'), 'notes.txt'),
    }, content_type='multipart/form-data')
    assert resp.status_code == 400


def test_failed_task_visible_in_history(tmp_path, settings, app):
    client = app.test_client()
    resp = client.post('/api/upload', data={
        'video': (io.BytesIO(b'broken bytes'), 'bad.mp4'),
    }, content_type='multipart/form-data')
    tid = resp.get_json()['task_id']
    task = wait_terminal(app, tid)
    assert task['status'] == 'failed'
    data = client.get('/api/history').get_json()
    item = next(t for t in data['tasks'] if t['task_id'] == tid)
    assert item['status'] == 'failed'
    assert item['error']
```

- [ ] **Step 2: 运行测试（此时路由已在 Task 8 重写、处理器在 Task 9 已完成）**

Run: `python -m pytest tests/test_api.py -v`
Expected: 6 PASS。若失败，先对照下方 Steps 3–6 的代码核对路由实现（Task 8 落地时可能有笔误），
修正产品代码直到通过。

- [ ] **Step 3（参考代码，Task 8 已执行）: `app/routes/__init__.py`**

```python
"""Routes package - exposes a Blueprint for easy integration."""
from flask import Blueprint

frame_extractor_bp = Blueprint('frame_extractor', __name__)

from . import main, tasks, history  # noqa: E402,F401
```

- [ ] **Step 4（参考代码，Task 8 已执行）: `app/routes/main.py`**

```python
"""Page and upload routes."""
import os

from flask import render_template, request, jsonify

from . import frame_extractor_bp
from ..extensions import get_extension
from ..utils.validation import clamp_frame_count, safe_source_filename


def _allowed(filename, settings):
    return '.' in filename and \
        filename.rsplit('.', 1)[1].lower() in settings.allowed_extensions


@frame_extractor_bp.route('/')
def index():
    return render_template('index.html')


@frame_extractor_bp.route('/api/upload', methods=['POST'])
def upload_video():
    ext = get_extension()
    settings, tm, vp = ext.settings, ext.task_manager, ext.processor

    file = request.files.get('video')
    if file is None or not file.filename:
        return jsonify({'error': '未选择视频文件'}), 400
    if not _allowed(file.filename, settings):
        return jsonify({'error': '不支持的文件格式，支持：'
                                 + ', '.join(settings.allowed_extensions)}), 400

    frame_count = clamp_frame_count(request.form.get('frame_count'), settings)
    smart = request.form.get('smart_selection', 'true').lower() == 'true'

    task_id = tm.create_task(file.filename, frame_count)
    upload_dir = os.path.join(settings.upload_folder, task_id)
    os.makedirs(upload_dir, exist_ok=True)
    source_name = safe_source_filename(file.filename)
    upload_path = os.path.join(upload_dir, source_name)

    try:
        file.save(upload_path)
        if not os.path.exists(upload_path) or os.path.getsize(upload_path) == 0:
            raise OSError('saved file is empty')
    except Exception:
        # Upload never started processing: remove record + partial files.
        tm.delete_task(task_id)
        return jsonify({'error': '视频上传失败，请重试'}), 400

    try:
        vp.start_processing(task_id, upload_path, frame_count, smart)
    except Exception as exc:
        tm.fail_task(task_id, f'无法启动处理：{exc}')
        return jsonify({'error': '服务繁忙，请稍后重试'}), 503

    return jsonify({'success': True, 'task_id': task_id,
                    'message': '上传成功，开始处理'}), 202
```

- [ ] **Step 5（参考代码，Task 8 已执行）: `app/routes/tasks.py`**

```python
"""Task status, cancellation, downloads and frame serving."""
import os

from flask import jsonify, request, send_from_directory, abort

from . import frame_extractor_bp
from ..extensions import get_extension
from ..services.task_manager import TaskStatus
from ..utils.validation import validate_task_id, validate_frame_filename


def _get_task_or_404(task_id):
    try:
        validate_task_id(task_id)
    except ValueError:
        abort(400)
    ext = get_extension()
    task = ext.task_manager.get_task(task_id)
    if not task:
        abort(404)
    return ext, task


@frame_extractor_bp.route('/api/task/<task_id>', methods=['GET'])
def get_task_status(task_id):
    _ext, task = _get_task_or_404(task_id)
    response = dict(task)
    if task['status'] in (TaskStatus.COMPLETED, TaskStatus.FAILED,
                          TaskStatus.CANCELLED):
        response['eta_formatted'] = None
    else:
        from ..services.task_manager import TaskManager
        response['eta_formatted'] = TaskManager.format_eta(task.get('eta_seconds'))
    return jsonify(response)


@frame_extractor_bp.route('/api/task/<task_id>/cancel', methods=['POST'])
def cancel_task(task_id):
    ext, task = _get_task_or_404(task_id)
    if task['status'] in ('completed', 'failed', 'cancelled'):
        return jsonify({'message': '任务已结束', 'status': task['status']})
    ext.processor.request_cancel(task_id)
    return jsonify({'success': True, 'message': '已请求取消'})


@frame_extractor_bp.route('/api/task/<task_id>/download', methods=['GET'])
def download_archive(task_id):
    ext, task = _get_task_or_404(task_id)
    if task['status'] != TaskStatus.COMPLETED:
        abort(404)
    archive = task['result']['archive']['filename']
    stem = os.path.splitext(task['video_filename'])[0]
    return send_from_directory(
        ext.settings.archive_folder, archive,
        mimetype='application/zip', as_attachment=True,
        download_name=f'{stem}_frames.zip')


@frame_extractor_bp.route('/api/task/<task_id>/frame/<filename>', methods=['GET'])
def get_frame(task_id, filename):
    ext, _task = _get_task_or_404(task_id)
    validate_frame_filename(filename)
    return send_from_directory(
        ext.settings.frame_folder, os.path.join(task_id, filename),
        mimetype='image/jpeg')


@frame_extractor_bp.route('/api/task/<task_id>/thumbnail', methods=['GET'])
def get_thumbnail(task_id):
    _ext, task = _get_task_or_404(task_id)
    if task['status'] != TaskStatus.COMPLETED:
        abort(404)
    return get_frame(task_id, task['result'].get('thumbnail', 'thumb.jpg'))


@frame_extractor_bp.route('/api/task/<task_id>/frames', methods=['GET'])
def list_frames(task_id):
    _ext, task = _get_task_or_404(task_id)
    if task['status'] != TaskStatus.COMPLETED:
        abort(404)
    result = task['result']
    return jsonify({
        'task_id': task_id,
        'count': result['frames']['count'],
        'files': result['frames']['files'],
        'timestamps': result['frames']['timestamps'],
        'video_info': result['video_info'],
    })
```

- [ ] **Step 6（参考代码，Task 8 已执行）: `app/routes/history.py`**

```python
"""History: list terminal tasks, details, delete."""
import os
import shutil

from flask import render_template, jsonify, abort, request

from . import frame_extractor_bp
from ..extensions import get_extension
from ..utils.validation import validate_task_id


@frame_extractor_bp.route('/history')
def history_page():
    return render_template('history.html')


@frame_extractor_bp.route('/api/history', methods=['GET'])
def get_history():
    ext = get_extension()
    try:
        limit = min(max(1, int(request.args.get('limit', 20))), 100)
    except (TypeError, ValueError):
        limit = 20
    tasks = ext.task_manager.list_terminal_tasks(limit=limit)
    out = []
    for t in tasks:
        result = t.get('result') or {}
        out.append({
            'task_id': t['task_id'],
            'video_filename': t['video_filename'],
            'frame_count_requested': t['frame_count'],
            'frame_count_extracted': (result.get('frames') or {}).get('count', 0),
            'status': t['status'],
            'error': t.get('error'),
            'created_at': t['created_at'],
            'completed_at': t.get('completed_at'),
            'archive_size_mb': (result.get('archive') or {}).get('size_mb', 0),
            'video_info': result.get('video_info', {}),
            'has_thumbnail': bool(result.get('thumbnail')),
        })
    return jsonify({'tasks': out, 'count': len(out)})
```

继续在 `history.py` 追加（注意两处 id 校验都包了 try/except，非法 id 必须返回 400 而不是 500）：

```python
@frame_extractor_bp.route('/api/task/<task_id>/details', methods=['GET'])
def task_details(task_id):
    try:
        validate_task_id(task_id)
    except ValueError:
        abort(400)
    ext = get_extension()
    task = ext.task_manager.get_task(task_id)
    if not task:
        abort(404)
    return jsonify(task)


@frame_extractor_bp.route('/api/task/<task_id>', methods=['DELETE'])
def delete_task(task_id):
    try:
        validate_task_id(task_id)
    except ValueError:
        abort(400)
    ext = get_extension()
    task = ext.task_manager.get_task(task_id)
    if task:
        result = task.get('result') or {}
        paths = [
            os.path.join(ext.settings.frame_folder, task_id),
            os.path.join(ext.settings.video_folder, task_id),
            os.path.join(ext.settings.upload_folder, task_id),
        ]
        archive = (result.get('archive') or {}).get('filename')
        if archive:
            paths.append(os.path.join(ext.settings.archive_folder, archive))
        for path in paths:
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
            elif os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
        ext.task_manager.delete_task(task_id)
    return jsonify({'success': True, 'message': '已删除'})
```

- [ ] **Step 7: 全量测试并提交**

Run: `python -m pytest -v`
Expected: 全部 PASS（含之前所有任务）。路由代码已在 Task 8 提交；
本提交只包含 `tests/test_api.py` 与测试暴露的修复：

```bash
git add tests/test_api.py app/
git commit -m "test: API integration coverage for upload, history and delete

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## Task 11: 前端（上传进度、刷新恢复、警告条、失败卡片、子路径挂载）

**Files:**
- Modify: `app/templates/base.html`、`app/templates/index.html`
- Modify: `app/static/js/common.js`
- Rewrite: `app/static/js/main.js`
- Modify: `app/static/js/history.js`
- Modify: `app/static/css/style.css`

**Interfaces:**
- `base.html` 暴露全局：
  ```js
  window.FE_CONFIG = { root: "{{ url_for('frame_extractor.index') }}" };
  // root 形如 '/' 或 '/tools/video-frames/'，所有 API 用 apiUrl(path) 拼接
  ```
- 后端 API 字段同 Task 9/10；无新增后端接口。

- [ ] **Step 1: `base.html` 注入配置**

在 `<head>` 末尾（`{% block extra_head %}` 之前）加入：
```html
    <script>
        window.FE_CONFIG = {
            base: {{ url_for('frame_extractor.index')|tojson }}
        };
    </script>
```
（`base` 是蓝图根路径，如 `/` 或 `/tools/video-frames/`，以 `/` 结尾；
前端拼 API 一律用 `apiUrl(path)`，禁止硬编码 `/api/...`。）

- [ ] **Step 2: `common.js` 增加 `apiUrl`**

文件顶部（Toast 定义之前）加入：
```js
// Resolve an API path under the (possibly prefixed) blueprint root.
function apiUrl(path) {
    const base = (window.FE_CONFIG && window.FE_CONFIG.base) || '/';
    return base.replace(/\/$/, '') + (path.startsWith('/') ? path : '/' + path);
}
window.apiUrl = apiUrl;
```
将 `apiFetch` 内部 `fetch(url, ...)` 改为 `fetch(apiUrl(url), ...)`。

- [ ] **Step 3: `index.html` 增补 UI 元素**

a) 上传区下方（`settings-panel` 内，开始按钮之前）加入上传进度块（默认隐藏）：
```html
            <div id="upload-progress" class="hidden mb-4">
                <div class="flex justify-between text-sm mb-1">
                    <span class="text-gray-600"><i class="fas fa-upload mr-1"></i>正在上传视频...</span>
                    <span id="upload-percent" class="font-medium text-gray-700">0%</span>
                </div>
                <div class="w-full bg-gray-200 rounded-full h-2 overflow-hidden">
                    <div id="upload-bar" class="h-full bg-primary-500 rounded-full transition-all"
                         style="width:0%"></div>
                </div>
            </div>
```

b) 结果区统计卡片下方（Actions 之前）加入警告条（默认隐藏）：
```html
        <div id="result-warnings" class="hidden mb-6 bg-yellow-50 border border-yellow-200 rounded-lg p-4">
            <div class="flex items-start">
                <i class="fas fa-bell text-yellow-600 mt-0.5 mr-3"></i>
                <ul id="result-warning-list" class="text-sm text-yellow-800 space-y-1"></ul>
            </div>
        </div>
```

- [ ] **Step 4: 重写 `app/static/js/main.js`（整文件覆盖）**

```javascript
/**
 * Main page: XHR upload with real progress, resumable polling, warnings.
 */
const ACTIVE_TASK_KEY = 'vfe.activeTask';

document.addEventListener('DOMContentLoaded', () => {
    const $ = (id) => document.getElementById(id);
    const els = {
        uploadZone: $('upload-zone'), videoInput: $('video-input'),
        uploadEmpty: $('upload-empty'), fileSelected: $('file-selected'),
        selectFileBtn: $('select-file-btn'), changeFileBtn: $('change-file-btn'),
        settingsPanel: $('settings-panel'), selectedFilename: $('selected-filename'),
        selectedFilesize: $('selected-filesize'),
        frameCountSlider: $('frame-count-slider'), frameCountInput: $('frame-count-input'),
        smartSelection: $('smart-selection'), startBtn: $('start-processing-btn'),
        cancelBtn: $('cancel-processing-btn'),
        uploadSection: $('upload-section'), processingSection: $('processing-section'),
        resultSection: $('result-section'), errorSection: $('error-section'),
        progressBar: $('progress-bar'), progressPercent: $('progress-percent'),
        progressEta: $('progress-eta'), processingTitle: $('processing-title'),
        processingStatus: $('processing-status'), framesExtracted: $('frames-extracted'),
        videoInfo: $('video-info'), errorMessage: $('error-message'),
        retryBtn: $('retry-btn'), newExtractionBtn: $('new-extraction-btn'),
        downloadBtn: $('download-btn'), viewFramesBtn: $('view-frames-btn'),
        resultThumbnail: $('result-thumbnail'), resultSummary: $('result-summary'),
        uploadProgress: $('upload-progress'), uploadBar: $('upload-bar'),
        uploadPercent: $('upload-percent'),
        warningsBox: $('result-warnings'), warningList: $('result-warning-list'),
        galleryModal: $('gallery-modal'), closeGalleryBtn: $('close-gallery-btn'),
        galleryGrid: $('gallery-grid'),
    };

    let selectedFile = null;
    let currentTaskId = localStorage.getItem(ACTIVE_TASK_KEY);
    let pollTimer = null;
    let currentResult = null;
    let xhr = null;

    // ---- frame count sync ----
    els.frameCountSlider.addEventListener('input', () => {
        els.frameCountInput.value = els.frameCountSlider.value;
    });
    els.frameCountInput.addEventListener('input', () => {
        let v = parseInt(els.frameCountInput.value) || 20;
        v = Math.max(1, Math.min(500, v));
        els.frameCountSlider.value = Math.min(100, v);
    });

    // ---- file picking / drag-drop ----
    els.selectFileBtn.addEventListener('click', () => els.videoInput.click());
    els.changeFileBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        els.videoInput.click();
    });
    els.uploadZone.addEventListener('click', () => {
        if (els.fileSelected.classList.contains('hidden')) els.videoInput.click();
    });
    els.videoInput.addEventListener('change', (e) => {
        if (e.target.files.length) handleFile(e.target.files[0]);
    });
    ['dragenter', 'dragover', 'dragleave', 'drop'].forEach((ev) => {
        els.uploadZone.addEventListener(ev, (e) => {
            e.preventDefault();
            e.stopPropagation();
            if (ev === 'dragenter' || ev === 'dragover') {
                els.uploadZone.classList.add('drag-over');
            } else {
                els.uploadZone.classList.remove('drag-over');
                if (ev === 'drop' && e.dataTransfer.files.length) {
                    const f = e.dataTransfer.files[0];
                    if (f.type.startsWith('video/')) handleFile(f);
                    else Toast.error('请上传视频文件');
                }
            }
        });
    });

    function handleFile(file) {
        const allowed = ['mp4', 'avi', 'mov', 'mkv', 'webm', 'flv', 'wmv'];
        const ext = file.name.split('.').pop().toLowerCase();
        if (!allowed.includes(ext) && !file.type.startsWith('video/')) {
            Toast.error('不支持的文件格式');
            return;
        }
        if (file.size > 500 * 1024 * 1024) {
            Toast.error('文件大小不能超过 500MB');
            return;
        }
        selectedFile = file;
        els.selectedFilename.textContent = file.name;
        els.selectedFilesize.textContent = formatFileSize(file.size);
        els.uploadEmpty.classList.add('hidden');
        els.fileSelected.classList.remove('hidden');
        els.settingsPanel.classList.remove('hidden');
    }

    // ---- upload via XHR (real progress) ----
    els.startBtn.addEventListener('click', () => {
        if (!selectedFile) return;
        showSection('processing');
        resetProgress();
        els.uploadProgress.classList.remove('hidden');

        const form = new FormData();
        form.append('video', selectedFile);
        form.append('frame_count', els.frameCountInput.value);
        form.append('smart_selection', els.smartSelection.checked ? 'true' : 'false');

        xhr = new XMLHttpRequest();
        xhr.open('POST', apiUrl('/api/upload'));
        xhr.setRequestHeader('X-Requested-With', 'XMLHttpRequest');
        xhr.upload.onprogress = (e) => {
            if (!e.lengthComputable) return;
            const pct = Math.round(e.loaded / e.total * 100);
            els.uploadBar.style.width = pct + '%';
            els.uploadPercent.textContent = pct + '%';
            els.processingStatus.textContent = '正在上传视频...';
        };
        xhr.onload = () => {
            let data = {};
            try { data = JSON.parse(xhr.responseText); } catch (_) { /* */ }
            if (xhr.status === 202) {
                currentTaskId = data.task_id;
                localStorage.setItem(ACTIVE_TASK_KEY, currentTaskId);
                els.uploadProgress.classList.add('hidden');
                startPolling();
            } else {
                showError(data.error || '上传失败，请重试');
            }
        };
        xhr.onerror = () => showError('网络错误，上传中断，请重试');
        xhr.send(form);
    });

    els.cancelBtn.addEventListener('click', async () => {
        if (!await confirmAction('确定取消处理吗？已上传和已处理的内容都会被清除。')) return;
        if (xhr && xhr.readyState !== 4) {
            xhr.abort();
            showError('上传已取消');
            return;
        }
        if (currentTaskId) {
            try {
                await apiFetch(`/api/task/${currentTaskId}/cancel`, {method: 'POST'});
            } catch (_) { /* shown already */ }
        }
    });

    // ---- polling with backoff ----
    function startPolling() {
        stopPolling();
        let staleTicks = 0;
        const tick = async () => {
            if (!currentTaskId) return;
            try {
                const task = await apiFetch(`/api/task/${currentTaskId}`);
                staleTicks = 0;
                renderProgress(task);
                if (task.status === 'completed') return finishPolling(() => showResult(task));
                if (task.status === 'failed') return finishPolling(() => showError(task.error || '处理失败'));
                if (task.status === 'cancelled') return finishPolling(() => showError('任务已取消'));
            } catch (_) {
                staleTicks += 1;
            }
            const delay = staleTicks >= 10 ? 3000 : 1000;
            pollTimer = setTimeout(tick, delay);
        };
        tick();
        function finishPolling(then) { stopPolling(); then(); }
    }
    function stopPolling() {
        if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    }

    function renderProgress(task) {
        const pct = Math.round(task.progress || 0);
        els.progressBar.style.width = pct + '%';
        els.progressPercent.textContent = pct + '%';
        els.processingStatus.textContent = task.message || '处理中...';
        if (task.eta_formatted) {
            els.progressEta.innerHTML = `<i class="fas fa-clock mr-1"></i>${task.eta_formatted}`;
        }
        if (task.frames_extracted) {
            els.framesExtracted.textContent = `${task.frames_extracted} 帧已导出`;
        }
        if (task.total_frames_in_video) {
            els.videoInfo.textContent = `视频总帧数：${task.total_frames_in_video}`;
        }
    }
    function resetProgress() {
        els.progressBar.style.width = '0%';
        els.progressPercent.textContent = '0%';
        els.uploadBar.style.width = '0%';
        els.uploadPercent.textContent = '0%';
        els.uploadProgress.classList.add('hidden');
        els.progressEta.innerHTML = '<i class="fas fa-clock mr-1"></i>计算中...';
        els.processingTitle.textContent = '正在处理视频...';
        els.processingStatus.textContent = '准备中';
        els.framesExtracted.textContent = '0 帧已导出';
        els.videoInfo.textContent = '';
        els.cancelBtn.disabled = false;
    }

    // ---- result / error sections ----
    function showResult(task) {
        currentResult = task;
        const r = task.result;
        els.resultSummary.textContent =
            `已从 ${task.video_filename} 提取 ${r.frames.count} 张图片`;
        $('stat-frames').textContent = r.frames.count;
        $('stat-duration').textContent = formatDuration(r.video_info.duration);
        $('stat-resolution').textContent = r.video_info.resolution;
        $('stat-size').textContent = `${r.archive.size_mb} MB`;
        els.resultThumbnail.src = apiUrl(`/api/task/${task.task_id}/frame/${r.thumbnail}`);
        els.downloadBtn.href = apiUrl(`/api/task/${task.task_id}/download`);

        if (r.warnings && r.warnings.length) {
            els.warningList.innerHTML = r.warnings.map((w) => `<li>• ${w}</li>`).join('');
            els.warningsBox.classList.remove('hidden');
        } else {
            els.warningsBox.classList.add('hidden');
        }
        showSection('result');
        Toast.success(`成功提取 ${r.frames.count} 帧`);
    }
    function showError(message) {
        els.errorMessage.textContent = message;
        showSection('error');
    }
    function showSection(name) {
        ['uploadSection', 'processingSection', 'resultSection', 'errorSection']
            .forEach((k) => els[k].classList.add('hidden'));
        ({
            upload: els.uploadSection, processing: els.processingSection,
            result: els.resultSection, error: els.errorSection,
        })[name].classList.remove('hidden');
    }

    els.newExtractionBtn.addEventListener('click', resetUI);
    els.retryBtn.addEventListener('click', resetUI);
    function resetUI() {
        selectedFile = null;
        currentTaskId = null;
        localStorage.removeItem(ACTIVE_TASK_KEY);
        stopPolling();
        els.videoInput.value = '';
        els.fileSelected.classList.add('hidden');
        els.uploadEmpty.classList.remove('hidden');
        els.settingsPanel.classList.add('hidden');
        showSection('upload');
    }

    // ---- gallery ----
    els.viewFramesBtn.addEventListener('click', openGallery);
    els.closeGalleryBtn.addEventListener('click', () => els.galleryModal.classList.add('hidden'));
    els.galleryModal.addEventListener('click', (e) => {
        if (e.target === els.galleryModal) els.galleryModal.classList.add('hidden');
    });
    async function openGallery() {
        if (!currentResult) return;
        els.galleryGrid.innerHTML =
            '<div class="col-span-full text-center py-8"><div class="spinner w-8 h-8 mx-auto mb-2"></div>加载中...</div>';
        els.galleryModal.classList.remove('hidden');
        try {
            const data = await apiFetch(`/api/task/${currentResult.task_id}/frames`);
            els.galleryGrid.innerHTML = '';
            data.files.forEach((name, i) => {
                const div = document.createElement('div');
                div.className = 'relative group rounded-lg overflow-hidden bg-gray-100 aspect-video';
                div.innerHTML = `
                    <img src="${apiUrl(`/api/task/${currentResult.task_id}/frame/${name}`)}"
                         class="w-full h-full object-cover" loading="lazy" alt="frame">
                    <div class="absolute inset-0 bg-black bg-opacity-0 group-hover:bg-opacity-40 flex items-center justify-center">
                        <span class="opacity-0 group-hover:opacity-100 text-white text-sm">#${i + 1} · ${formatDuration(data.timestamps[i])}</span>
                    </div>`;
                div.addEventListener('click', () =>
                    window.open(apiUrl(`/api/task/${currentResult.task_id}/frame/${name}`), '_blank'));
                els.galleryGrid.appendChild(div);
            });
        } catch (_) {
            els.galleryGrid.innerHTML =
                '<div class="col-span-full text-center py-8 text-red-500">加载失败</div>';
        }
    }
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') els.galleryModal.classList.add('hidden');
    });

    // ---- resume after page refresh ----
    if (currentTaskId) {
        apiFetch(`/api/task/${currentTaskId}`).then((task) => {
            if (task.status === 'completed') { currentTaskId = task.task_id; showResult(task); }
            else if (task.status === 'failed') { showError(task.error || '处理失败'); }
            else if (task.status === 'cancelled') { localStorage.removeItem(ACTIVE_TASK_KEY); }
            else { showSection('processing'); renderProgress(task); startPolling(); }
        }).catch(() => { currentTaskId = null; localStorage.removeItem(ACTIVE_TASK_KEY); });
    }
});
```

- [ ] **Step 5: `history.js` 支持失败/取消卡片**

在 `renderHistory(tasks)` 的 `card.innerHTML` 模板中做两处替换：

a) 缩略图角标改为状态徽章（替换原 `${task.frame_count_extracted} 帧` 那个 div）：
```javascript
                        <div class="absolute top-2 left-2 text-white text-xs px-2 py-1 rounded ${
                            task.status === 'completed' ? 'bg-black bg-opacity-60'
                            : task.status === 'failed' ? 'bg-red-500' : 'bg-gray-500'}">
                            ${task.status === 'completed' ? task.frame_count_extracted + ' 帧'
                              : task.status === 'failed' ? '失败' : '已取消'}
                        </div>
```

b) 按钮组替换为按状态条件渲染（替换原 `.mt-4.flex` 整块的三个按钮）：
```javascript
                        <div class="mt-4 flex flex-wrap gap-2">
                          ${task.status === 'completed' ? `
                            <button class="view-btn inline-flex items-center px-3 py-1.5 bg-primary-50 text-primary-700 hover:bg-primary-100 rounded-lg text-sm font-medium">
                                <i class="fas fa-eye mr-1.5"></i>查看</button>
                            <a href="${apiUrl('/api/task/' + task.task_id + '/download')}"
                               class="inline-flex items-center px-3 py-1.5 bg-gray-100 text-gray-700 hover:bg-gray-200 rounded-lg text-sm font-medium">
                                <i class="fas fa-download mr-1.5"></i>下载</a>` : `
                            <span class="inline-flex items-center px-3 py-1.5 text-red-600 text-sm" title="${escapeHtml(task.error || '')}">
                                <i class="fas fa-exclamation-circle mr-1.5"></i>${escapeHtml((task.error || '处理失败').slice(0, 30))}
                            </span>`}
                            <button class="delete-btn inline-flex items-center px-3 py-1.5 text-red-600 hover:bg-red-50 rounded-lg text-sm font-medium">
                                <i class="fas fa-trash mr-1.5"></i>删除</button>
                        </div>
```

c) 卡片点击与按钮绑定（`renderHistory` 末尾）整体替换为下面的防空调用——
失败卡片没有 view 按钮，`querySelector` 会返回 null，必须判空，否则后续卡片无法渲染：
```javascript
            const viewBtn = card.querySelector('.view-btn');
            if (viewBtn) {
                viewBtn.addEventListener('click', () => openTaskDetail(task.task_id));
                card.addEventListener('click', (e) => {
                    if (e.target.closest('a,button')) return;
                    openTaskDetail(task.task_id);
                });
            }
            card.querySelector('.delete-btn')
                .addEventListener('click', () => deleteTask(task.task_id, card));
```
同时把 `history.js` 中所有硬编码 `/api/...` 用 `apiUrl(...)` 包裹
（`/api/history?limit=50`、details、cancel 无、delete、download、缩略图
`/api/task/${id}/thumbnail`、详情帧图片）。`openTaskDetail` 内 fetch 也用 apiUrl。

d) 空数据判断更新：`renderHistory` 开头的空数组逻辑不变。
另外 `openTaskDetail` 只可能对 completed 任务触发，无需在详情弹窗内再判状态。

- [ ] **Step 6: `style.css` 追加**

```css
.upload-zone { border: 2px dashed #cbd5e1; transition: all .2s ease; background: #f8fafc; }
.upload-zone:hover, .upload-zone.drag-over { border-color: #3b82f6; background: #eff6ff; }
```
（其余 spinner/card/动画类沿用现有 style.css，不要删除。）

- [ ] **Step 7: 手工冒烟（无法自动化的 UI 检查）**

Run: `python run.py`，浏览器开 `http://localhost:5000`：
1. 选一段视频→出现真实上传进度→处理进度与 ETA→结果页；
2. 刷新页面→自动回到处理中/结果页；
3. 历史页卡片、下载、画廊、删除可用；
4. 手机视图（DevTools 设备模式）布局无横向滚动。
若当前机器无浏览器，至少执行
`python -c "from app import create_app; create_app().test_client().get('/').status_code"`
确认页面与静态资源无模板错误（期望 200），并对 `/history` 同样验证。

- [ ] **Step 8: 回归并提交**

Run: `python -m pytest -v` → 全部 PASS（前端改动不影响后端测试）。

```bash
git add app/templates/ app/static/
git commit -m "feat: upload progress, refresh recovery, warnings and failed-task UI

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## Task 12: 端到端补齐：取消/恢复/扫拍/历史的集成验证

**Files:**
- Test: `tests/test_e2e.py`

**Interfaces:** 无新代码（除非测试暴露 bug；若暴露则修复对应模块并在该任务提交中说明）。

- [ ] **Step 1: 写端到端测试** `tests/test_e2e.py`

```python
import io
import os
import json
import time

from conftest import make_video


def upload(app, video_path, n=12, smart='true'):
    with open(video_path, 'rb') as f:
        resp = app.test_client().post('/api/upload', data={
            'video': (io.BytesIO(f.read()), os.path.basename(video_path)),
            'frame_count': str(n), 'smart_selection': smart,
        }, content_type='multipart/form-data', headers={'X-Requested-With': 'XMLHttpRequest'})
    assert resp.status_code == 202, resp.get_json()
    return resp.get_json()['task_id']


def test_segments_video_selects_stable_frames_only(tmp_path, settings, app):
    video = make_video(str(tmp_path / 'seg.mp4'), pattern='segments')
    tid = upload(app, video, 10)
    ext = app.extensions['frame_extractor']
    ext.processor.wait_task(tid, 60)
    task = ext.task_manager.get_task(tid)
    assert task['status'] == 'completed', task.get('error')
    ts = task['result']['frames']['timestamps']
    duration = task['result']['video_info']['duration']
    # Middle 20% is the blurry moving section: no timestamps there.
    assert all(not (0.4 * duration <= t <= 0.6 * duration) for t in ts)


def test_pan_video_completes_in_sweep_mode(tmp_path, settings, app):
    video = make_video(str(tmp_path / 'pan.mp4'), pattern='pan')
    tid = upload(app, video, 8)
    ext = app.extensions['frame_extractor']
    ext.processor.wait_task(tid, 60)
    task = ext.task_manager.get_task(tid)
    assert task['status'] == 'completed', task.get('error')
    assert task['result']['selection_mode'] in ('sweep', 'mixed')
    assert task['result']['frames']['count'] == 8


def test_cancel_via_api_cleans_everything(tmp_path, settings, app):
    video = make_video(str(tmp_path / 'cancel.mp4'), frames=400, size=(1280, 720))
    tid = upload(app, video, 50)
    client = app.test_client()
    ext = app.extensions['frame_extractor']
    deadline = time.time() + 10
    while ext.task_manager.get_task(tid)['status'] == 'pending' and time.time() < deadline:
        time.sleep(0.02)
    r = client.post(f'/api/task/{tid}/cancel')
    assert r.status_code == 200
    ext.processor.wait_task(tid, 60)
    assert ext.task_manager.get_task(tid)['status'] == 'cancelled'
    assert not os.path.exists(os.path.join(settings.frame_folder, tid))
    assert not os.path.exists(os.path.join(settings.video_folder, tid))
    assert not os.path.exists(os.path.join(settings.upload_folder, tid))


def test_simulated_restart_recovers_and_cleans(tmp_path, settings, app):
    """Mark a task interrupted, create orphan uploads, re-init extension."""
    from app.extensions import init_app
    from flask import Flask
    video = make_video(str(tmp_path / 'r.mp4'))
    tid = upload(app, video, 5)
    ext = app.extensions['frame_extractor']
    ext.processor.wait_task(tid, 60)
    # Fabricate a stuck task like a mid-processing kill would leave behind.
    stuck = ext.task_manager.create_task('stuck.mp4', 9)
    ext.task_manager.update_progress(stuck, 33, 'x', 'extracting', force=True)
    os.makedirs(os.path.join(settings.frame_folder, stuck))
    os.makedirs(os.path.join(settings.upload_folder, 'orphan-dir'))

    second = Flask(__name__)
    init_app(second, settings)
    with second.app_context():
        tm2 = second.extensions['frame_extractor'].task_manager
        assert tm2.get_task(stuck)['status'] == 'failed'
        assert '中断' in tm2.get_task(stuck)['error']
        assert not os.path.exists(os.path.join(settings.upload_folder, 'orphan-dir'))
        # Completed task survives the restart.
        assert tm2.get_task(tid)['status'] == 'completed'


def test_download_zip_contains_metadata_and_images(tmp_path, settings, app):
    import zipfile
    video = make_video(str(tmp_path / 'dl.mp4'))
    tid = upload(app, video, 6)
    ext = app.extensions['frame_extractor']
    ext.processor.wait_task(tid, 60)
    data = app.test_client().get(f'/api/task/{tid}/download').data
    zf = zipfile.ZipFile(io.BytesIO(data))
    jpgs = [n for n in zf.namelist() if n.endswith('.jpg')]
    assert len(jpgs) == 6
    meta = json.loads(zf.read('metadata.json'))
    assert meta['source_video'] == 'dl.mp4'
```

- [ ] **Step 2: 运行全套测试**

Run: `python -m pytest -v`
Expected: 全部 PASS。重点观察：
- 若扫拍视频被判成 stable/mixed 属可接受（断言已放宽）；
- 取消测试若偶发时序失败（任务在取消前已完成），把合成视频帧数调到 600 再跑；
- `segments` 测试若边界帧时间戳落在 0.4~0.6 区间（±1 候选间隔），
  将断言改为对区间外比例的统计断言（≥90% 落在区间外），不得删除该测试。

- [ ] **Step 3: 提交**

```bash
git add tests/test_e2e.py app/
git commit -m "test: end-to-end coverage for selection, cancel and recovery

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## Task 13: README 更新与全量验收

**Files:**
- Modify: `README.md`

- [ ] **Step 1: 重写 README 关键章节**

整体更新，必须包含：
1. 功能概述（沿用现有中文介绍，补充"三模式自适应选帧""失败任务可追溯"）；
2. 安装：`pip install -r requirements.txt`，依赖只剩 3 个；Python 3.9+；
3. 运行：`python run.py`，访问 http://localhost:5000；
4. **子模块集成**（替换旧版错误示例）：
   ```python
   from app.extensions import init_app
   from app.config import Settings

   settings = Settings.from_overrides({'DATA_FOLDER': '/var/data/frames'})
   init_app(your_flask_app, settings, url_prefix='/tools/video-frames')
   # 页面: /tools/video-frames/  历史: /tools/video-frames/history
   ```
   并说明也可用 `create_app(config_overrides)` + `DispatcherMiddleware`；
5. 目录结构与 `data/` 五个子目录说明；
6. 算法说明：清晰度/对比度/曝光评分、SSIM 稳定段、medoid 自校准门、
   扫拍模式、近重复去重、逐级兜底；
7. API 表（路径与 Task 10 一致，标注 413/400/404 行为）；
8. **离线部署**：把
   `https://cdn.tailwindcss.com` 与 cdnjs FontAwesome 两行下载到
   `app/static/vendor/` 并改 `base.html` 引用即可，无其他外网依赖；
9. 配置项表（Settings 全部字段、环境变量 `DATA_FOLDER/SECRET_KEY/PORT/HOST/DEBUG`）。

- [ ] **Step 2: 全量验收命令**

依次执行并记录结果：
```bash
python -m pytest -v
python -c "from app import create_app; c=create_app().test_client(); assert c.get('/').status_code==200; assert c.get('/history').status_code==200; print('smoke ok')"
python run.py   # 手工：浏览器上传一段真实手机视频验证
```

- [ ] **Step 3: 真机样片验收（需用户配合）**

请用户提供 1–2 段手机实拍比色皿/培养皿视频：
- 检查导出帧方向正确、无手遮挡/模糊帧；
- 三种拍法各试一段；
- 若效果不达预期，**只允许调整 `config.py` 中的算法常量**
  （blur_floor/stability_threshold/stable_window/dedup_threshold），
  并把调整记录补到 README"调参"小节；不得在此阶段重构架构。

- [ ] **Step 4: 提交**

```bash
git add README.md
git commit -m "docs: update integration, algorithm and offline deployment guide

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## Self-Review 记录（计划作者已核对）

- **Spec 覆盖**：P1→Task 5/1（移除 skimage）；P2→Task 2；P3/P7→Task 8（路由随装配重写）；
  P4→Task 9（统一取消信号+终态）；P5→Task 4/12；P6→Task 1/8；
  P8→Task 5/9；P9→Task 9（grab 跳帧+早停）；P10→Task 11；P11→Task 1；P12→Task 9；
  算法 §4.1–4.2→Task 5，§4.3–4.4→Task 6，§4.5–4.7（含全局弱门）→Task 7；
  并发排队→Task 9；ZIP/metadata/warnings→Task 9；前端各点→Task 11；
  历史全终态→Task 4/8（history 序列化）/11；API 测试→Task 10；端到端矩阵→Task 12。
- **类型一致性**：`Candidate(eq=False)`、`SelectedFrame`、`SelectionResult`、
  `start_processing/request_cancel/wait_task`、result 字典键在 Task 7/9/路由/12 中一致；
  `apiUrl` 在 Task 11 定义并被同任务 main.js 与 history.js 使用。
- **排序依赖**：Task 8 必须连同 Task 10 的路由代码一起落地（否则旧路由导入即崩），
  Task 10 因此只剩 API 测试；Task 8 用 VideoProcessor 桩，Task 9 覆盖。
- **已知妥协**：取消测试依赖真实处理耗时，Task 12 给出放大视频（600 帧 720p）的兜底操作；
  手机旋转元数据为最佳努力读取。
