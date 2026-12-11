# 用户隔离、批量压缩与阿里云部署 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给现有视频帧提取器增加邀请制用户体系与数据隔离、上传配额、批量视频压缩，并提供可在阿里云 2C2G Ubuntu 服务器上一键部署的产物。

**Architecture:** 保留现有 Flask + JSON 任务存储，仅新增 SQLite 用户库；在任务/识别/压缩/打包记录上增加 `user_id` 并在统一入口校验归属；新增 ffmpeg 压缩服务与页面；部署采用 gunicorn 单 worker + systemd + Nginx。

**Tech Stack:** Python 3.10+、Flask、sqlite3、ffmpeg/ffprobe、onnxruntime CPU、gunicorn、Nginx、pytest。

**Spec:** `docs/superpowers/specs/2026-10-21-multiuser-compression-deploy-design.md`

## Global Constraints

- `init_app()` 默认 `auth_enabled=False`；`create_app()` 独立运行时默认 `True`，`AUTH_ENABLED=0` 可覆盖。
- 生产默认单文件 500MB（服务器示例 300MB）；每用户默认配额 5120MB；磁盘预留 5120MB。
- 服务器部署 gunicorn **1 worker**，提取与压缩并发各 1。
- 所有跨用户资源访问返回 404，不泄露存在性。
- 既有 pytest 必须全绿；旧任务/识别记录启动时补 `user_id`（管理员或 `local`）。
- 不引入 SQLAlchemy、Flask-Login、Flask-WTF；使用标准库 sqlite3 与 Flask session。
- 压缩只支持 mp4/avi/mov/mkv/webm/flv/wmv 输入，输出统一 `.mp4`（H.264/AAC）。

---

### Task 1: 配置项与环境变量

**Files:**
- Modify: `app/config.py`
- Modify: `app/extensions.py`
- Test: `tests/test_config_env.py`

**Interfaces:**
- Produces: `Settings.auth_enabled/registration_code/admin_username/admin_password/session_days/session_cookie_secure/user_quota_mb/disk_reserve_mb/keep_source_video/compress_enabled/compress_folder/compress_threads/compress_max_items/compress_retention_days/ffmpeg_bin/ffprobe_bin`
- Produces: `Settings.from_overrides()` 读取 `MAX_VIDEO_MB`、`AUTH_ENABLED` 等环境变量。

- [ ] **Step 1: 写失败测试**

```python
import os
from app.config import Settings


def test_env_video_limit_and_auth(monkeypatch, tmp_path):
    monkeypatch.setenv('MAX_VIDEO_MB', '300')
    monkeypatch.setenv('AUTH_ENABLED', '1')
    monkeypatch.setenv('USER_QUOTA_MB', '2048')
    s = Settings(data_folder=str(tmp_path / 'data'))
    assert s.max_content_length == 300 * 1024 * 1024
    assert s.auth_enabled is True
    assert s.user_quota_mb == 2048


def test_create_app_turns_auth_on_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv('AUTH_ENABLED', raising=False)
    from app import create_app
    app = create_app({'data_folder': str(tmp_path / 'data')})
    assert app.extensions['frame_extractor'].settings.auth_enabled is True
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/Scripts/python.exe -m pytest tests/test_config_env.py -q`
Expected: FAIL（字段不存在 / auth 为 False）

- [ ] **Step 3: 实现 Settings 字段与 env 解析**

在 `Settings` 增加字段（布尔/整数/字符串），`__post_init__` 增加：

```python
self.compress_folder = os.path.join(self.data_folder, 'compress')
self.user_db_path = os.path.join(self.data_folder, 'app.db')
```

在 `from_overrides()` 中按别名读取环境变量：

```python
_ENV_ALIASES = {
    'max_content_length': ('MAX_VIDEO_MB', 'mb'),
    'auth_enabled': ('AUTH_ENABLED', 'bool'),
    'registration_code': ('REGISTRATION_CODE', 'str'),
    'admin_username': ('ADMIN_USERNAME', 'str'),
    'admin_password': ('ADMIN_PASSWORD', 'str'),
    'session_days': ('SESSION_DAYS', 'int'),
    'session_cookie_secure': ('SESSION_COOKIE_SECURE', 'bool'),
    'user_quota_mb': ('USER_QUOTA_MB', 'int'),
    'disk_reserve_mb': ('DISK_RESERVE_MB', 'int'),
    'keep_source_video': ('KEEP_SOURCE_VIDEO', 'bool'),
    'compress_enabled': ('COMPRESS_ENABLED', 'bool'),
    'compress_threads': ('COMPRESS_THREADS', 'int'),
    'compress_max_items': ('COMPRESS_MAX_ITEMS', 'int'),
    'compress_retention_days': ('COMPRESS_RETENTION_DAYS', 'int'),
    'ffmpeg_bin': ('FFMPEG_BIN', 'str'),
    'ffprobe_bin': ('FFPROBE_BIN', 'str'),
    'max_concurrent_tasks': ('MAX_CONCURRENT_TASKS', 'int'),
}
```

`init_folders()` 增加 `compress_folder`。

`create_app()` 中，若调用方未显式传 `auth_enabled` 且环境变量未设置，则设为 `True`。

在 `init_app()` 中补：

```python
app.secret_key = app.secret_key or settings.secret_key
app.config.setdefault('MAX_CONTENT_LENGTH', settings.max_content_length)
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = settings.session_cookie_secure
```

- [ ] **Step 4: 运行测试**

Run: `.venv/Scripts/python.exe -m pytest tests/test_config_env.py -q`
Expected: PASS

- [ ] **Step 5: 运行既有配置相关测试**

Run: `.venv/Scripts/python.exe -m pytest tests/test_frozen_paths.py tests/test_task_manager.py -q`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add app/config.py app/extensions.py tests/test_config_env.py
git commit -m "feat: add auth, quota, compression settings and env overrides"
```

---

### Task 2: SQLite 用户库

**Files:**
- Create: `app/services/user_store.py`
- Test: `tests/test_user_store.py`

**Interfaces:**
- Produces: `UserStore(settings)`，方法 `create_user(username, password, is_admin=None, quota_mb=None) -> dict`、`authenticate(username, password) -> dict|None`、`get(uid)`、`get_by_username(name)`、`list_users()`、`count()`、`set_password(uid, password)`、`set_active(uid, active)`、`set_quota(uid, quota_mb)`、`delete(uid)`、`first_admin()`、`validate_credentials(username, password)`。
- 用户 dict 字段：`id, username, password_hash, is_admin, is_active, quota_mb, created_at, last_login_at`。

- [ ] **Step 1: 写失败测试**

```python
import pytest
from app.config import Settings
from app.services.user_store import UserStore, UserStoreError


@pytest.fixture
def store(tmp_path):
    return UserStore(Settings(data_folder=str(tmp_path / 'data')))


def test_first_user_is_admin(store):
    u = store.create_user('alice', 'password123')
    assert u['is_admin'] is True
    assert store.create_user('bob', 'password123')['is_admin'] is False


def test_authenticate_and_disable(store):
    u = store.create_user('alice', 'password123')
    assert store.authenticate('alice', 'password123')['id'] == u['id']
    assert store.authenticate('alice', 'wrong-pass') is None
    store.set_active(u['id'], False)
    assert store.authenticate('alice', 'password123') is None


def test_duplicate_username_rejected(store):
    store.create_user('alice', 'password123')
    with pytest.raises(UserStoreError):
        store.create_user('ALICE', 'password123')


def test_username_and_password_validation(store):
    with pytest.raises(UserStoreError):
        store.create_user('a b', 'password123')
    with pytest.raises(UserStoreError):
        store.create_user('alice', 'short')
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/Scripts/python.exe -m pytest tests/test_user_store.py -q`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现 UserStore**

要求：

- `sqlite3.connect(self.path, timeout=10)`，`row_factory=sqlite3.Row`，`PRAGMA journal_mode=WAL`。
- 建表 SQL 与规格一致；`is_admin/is_active` 转 bool 返回。
- `create_user`：首用户强制管理员；用户名正则 `^[A-Za-z0-9_.-]{3,32}$`；密码 ≥8；`generate_password_hash(password, method='scrypt')`；`quota_mb` 默认 `settings.user_quota_mb`。
- `authenticate`：用户存在、启用、`check_password_hash` 通过；成功后更新 `last_login_at`。
- `delete` 前由调用方检查最后一个管理员，store 内只删记录。
- `_bootstrap()`：无用户且 `ADMIN_USERNAME/ADMIN_PASSWORD` 均非空时创建管理员。
- 所有异常转 `UserStoreError`（用户可见中文消息）。

- [ ] **Step 4: 运行测试**

Run: `.venv/Scripts/python.exe -m pytest tests/test_user_store.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/user_store.py tests/test_user_store.py
git commit -m "feat: add sqlite user store with bootstrap admin"
```

---

### Task 3: 认证路由、页面与旧数据迁移

**Files:**
- Create: `app/routes/auth.py`
- Create: `app/templates/auth_base.html`
- Create: `app/templates/login.html`
- Create: `app/templates/register.html`
- Create: `app/templates/account.html`
- Create: `app/templates/admin_users.html`
- Modify: `app/routes/__init__.py`
- Modify: `app/extensions.py`
- Modify: `app/templates/base.html`（用户菜单 + 压缩入口占位）
- Modify: `app/services/task_manager.py`（`migrate_owner`）
- Modify: `app/services/detect_jobs.py`（`migrate_owner`）
- Test: `tests/test_auth.py`

**Interfaces:**
- Produces: `current_user() -> dict|None`、`current_user_id() -> str`、`admin_required(fn)`、`owned_task_or_404(task_id)`、`auth_enabled()`。
- Produces: `FrameExtractorExtension.users`、`.storage`（Task 6 注入，可先留 None）。
- Produces: `TaskManager.migrate_owner(uid)`、`DetectJobStore.migrate_owner(uid)`。

- [ ] **Step 1: 写失败测试**

```python
import re
from flask import Flask
import pytest
from app.config import Settings
from app.extensions import init_app


@pytest.fixture
def auth_app(tmp_path):
    settings = Settings(data_folder=str(tmp_path / 'data'), auth_enabled=True,
                        registration_code='invite-123', max_concurrent_tasks=1)
    app = Flask(__name__)
    init_app(app, settings)
    return app


def register(client, username, password='password123', code='invite-123'):
    return client.post('/register', data={
        'username': username, 'password': password,
        'confirm': password, 'invite_code': code,
    }, follow_redirects=False)


def test_first_user_becomes_admin_and_can_login(auth_app):
    c = auth_app.test_client()
    assert register(c, 'alice').status_code == 302
    ext = auth_app.extensions['frame_extractor']
    u = ext.users.get_by_username('alice')
    assert u['is_admin'] is True
    c.post('/logout')
    r = c.post('/login', data={'username': 'alice', 'password': 'password123'})
    assert r.status_code == 302


def test_register_requires_invite_after_first_user(auth_app):
    c = auth_app.test_client()
    register(c, 'alice')
    bad = c.post('/register', data={
        'username': 'bob', 'password': 'password123',
        'confirm': 'password123', 'invite_code': 'wrong',
    })
    assert bad.status_code == 400
    assert b'\xe9\x82\x80\xe8\xaf\xb7\xe7\xa0\x81' in bad.data


def test_api_requires_login(auth_app):
    c = auth_app.test_client()
    r = c.get('/api/history')
    assert r.status_code == 401
    assert r.get_json()['error']


def test_disabled_user_is_logged_out(auth_app):
    c = auth_app.test_client()
    register(c, 'alice')
    ext = auth_app.extensions['frame_extractor']
    uid = ext.users.get_by_username('alice')['id']
    ext.users.set_active(uid, False)
    assert c.get('/api/history').status_code == 401


def test_admin_can_create_user(auth_app):
    c = auth_app.test_client()
    register(c, 'alice')
    ext = auth_app.extensions['frame_extractor']
    r = c.post('/admin/users/create', data={
        'username': 'bob', 'password': 'password123', 'quota_mb': '1024',
    })
    assert r.status_code == 302
    assert ext.users.get_by_username('bob')['quota_mb'] == 1024
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/Scripts/python.exe -m pytest tests/test_auth.py -q`
Expected: FAIL（路由不存在）

- [ ] **Step 3: 实现认证基础**

`app/routes/auth.py` 关键逻辑：

```python
_PUBLIC_ENDPOINTS = {
    'frame_extractor.login_page', 'frame_extractor.register_page',
    'frame_extractor.healthz', 'frame_extractor.favicon',
}


def current_user():
    ext = get_extension()
    if not ext.settings.auth_enabled:
        return None
    return g.get('user')


def current_user_id():
    user = current_user()
    return user['id'] if user else 'local'


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if get_extension().settings.auth_enabled:
            user = current_user()
            if not user or not user['is_admin']:
                abort(403)
        return fn(*args, **kwargs)
    return wrapper
```

`before_request` 加载 `g.user`，停用/删除即 `session.clear()`；未登录页面 302 到
`/login?next=...`，API 401 JSON。非 GET 请求若带 Origin/Referer，必须与
`request.host` 同源，否则 403。

登录限速用模块级 `{key: [fails, reset_ts]}` + `threading.Lock`，5 次失败锁 600 秒。

路由：

- `GET/POST /login`
- `GET/POST /register`
- `POST /logout`
- `GET /account`
- `POST /account/password`
- `GET /admin/users`
- `POST /admin/users/create`
- `POST /admin/users/<uid>/password`
- `POST /admin/users/<uid>/active`
- `POST /admin/users/<uid>/quota`
- `POST /admin/users/<uid>/delete`

注册成功后：

```python
if ext.users.count() == 1:
    ext.users.migrate_owner(user['id'])  # 实际由 extensions 调用两个 store
```

在 `init_app()` 中创建 `UserStore`，并：

```python
admin = users.first_admin()
if not settings.auth_enabled:
    task_manager.migrate_owner('local')
    detect_jobs.migrate_owner('local')
elif admin:
    task_manager.migrate_owner(admin['id'])
    detect_jobs.migrate_owner(admin['id'])
```

首个用户注册后再次调用两个 `migrate_owner`。

页面模板：`auth_base.html` 独立布局；`login.html/register.html` 表单；
`account.html` 显示用户名、角色、配额进度、分类用量、改密表单；
`admin_users.html` 表格列出用户与操作表单（删除需 `onclick="return confirm(...)"`）。

`base.html` 导航右侧：

```jinja
{% if g.user %}
  <span class="text-sm">{{ g.user.username }}</span>
  <a href="{{ url_for('frame_extractor.account_page') }}">账户</a>
  {% if g.user.is_admin %}
    <a href="{{ url_for('frame_extractor.admin_users_page') }}">管理</a>
  {% endif %}
  <form method="post" action="{{ url_for('frame_extractor.logout') }}">
    <button type="submit">退出</button>
  </form>
{% endif %}
```

- [ ] **Step 4: 运行认证测试**

Run: `.venv/Scripts/python.exe -m pytest tests/test_auth.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/routes/auth.py app/routes/__init__.py app/extensions.py app/templates tests/test_auth.py
git commit -m "feat: add session auth, invite registration and admin user pages"
```

---

### Task 4: 任务归属与历史隔离

**Files:**
- Modify: `app/services/task_manager.py`
- Modify: `app/routes/tasks.py`
- Modify: `app/routes/history.py`
- Modify: `app/routes/main.py`
- Test: `tests/test_isolation_tasks.py`

**Interfaces:**
- Consumes: `current_user_id()`。
- Produces: `TaskManager.create_task(video_filename, frame_count, user_id='local', source_bytes=0)`、`get_task(task_id, user_id=None)`、`query_tasks(..., user_id=None)`、`iter_tasks(user_id=None)`、`set_source_bytes(task_id, n)`、`set_storage_bytes(task_id, n)`、`migrate_owner(uid)`。
- Produces: `owned_task_or_404(task_id) -> (ext, task)` 替换 `tasks._get_task_or_404`。

- [ ] **Step 1: 写失败测试**

```python
import io
from flask import Flask
import pytest
from app.config import Settings
from app.extensions import init_app


@pytest.fixture
def app(tmp_path):
    settings = Settings(data_folder=str(tmp_path / 'data'), auth_enabled=True,
                        registration_code='invite', max_concurrent_tasks=1)
    app = Flask(__name__)
    init_app(app, settings)
    return app


def login(app, username='alice'):
    c = app.test_client()
    c.post('/register', data={'username': username, 'password': 'password123',
                              'confirm': 'password123', 'invite_code': 'invite'})
    return c


def test_task_owner_isolation(app):
    c1 = login(app, 'alice')
    c2 = login(app, 'bob')
    ext = app.extensions['frame_extractor']
    a = ext.users.get_by_username('alice')
    b = ext.users.get_by_username('bob')
    tid = ext.task_manager.create_task('a.mp4', 5, user_id=a['id'])

    assert c1.get(f'/api/task/{tid}').status_code == 200
    assert c2.get(f'/api/task/{tid}').status_code == 404
    assert c2.delete(f'/api/task/{tid}').status_code == 404
    assert c2.get(f'/api/task/{tid}/download').status_code == 404

    h1 = c1.get('/api/history').get_json()
    h2 = c2.get('/api/history').get_json()
    assert any(t['task_id'] == tid for t in h1['tasks'])
    assert all(t['task_id'] != tid for t in h2['tasks'])


def test_upload_records_owner(app):
    c = login(app, 'alice')
    ext = app.extensions['frame_extractor']
    r = c.post('/api/upload', data={
        'video': (io.BytesIO(b'not-a-video'), 'x.mp4'),
        'frame_count': '5',
    }, content_type='multipart/form-data')
    tid = r.get_json()['task_id']
    task = ext.task_manager.get_task(tid)
    assert task['user_id'] == ext.users.get_by_username('alice')['id']
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/Scripts/python.exe -m pytest tests/test_isolation_tasks.py -q`
Expected: FAIL（任务无 user_id / 跨用户可见）

- [ ] **Step 3: 实现归属**

- `create_task` 增加参数并写入记录；`get_task/query_tasks/list_terminal_tasks`
  增加可选 `user_id` 过滤；新增 `iter_tasks` 返回所有记录副本。
- `migrate_owner(uid)`：只给缺失 `user_id` 的记录补字段并 `_save(force=True)`。
- `tasks._get_task_or_404` 改为读取 `current_user_id()` 并 `get_task(tid, user_id=uid)`；
  `main.py` 与 `detect.py` 复用它。
- `history.py` 所有 `query_tasks` 传 `user_id=current_user_id()`；
  `_delete_task_files` 前先用归属校验；批量删除跳过不属于自己的 ID。
- `main.upload`：`uid = current_user_id()`；创建任务传 `user_id=uid`；
  保存后 `tm.set_source_bytes(task_id, actual_size)`。

- [ ] **Step 4: 运行隔离测试与既有 API 测试**

Run: `.venv/Scripts/python.exe -m pytest tests/test_isolation_tasks.py tests/test_api.py tests/test_task_manager.py -q`
Expected: PASS（既有测试因 auth 关闭不受影响）

- [ ] **Step 5: Commit**

```bash
git add app/services/task_manager.py app/routes/tasks.py app/routes/history.py app/routes/main.py tests/test_isolation_tasks.py
git commit -m "feat: enforce task ownership across history and downloads"
```

---

### Task 5: 在线识别、打包、模型、备份与临时媒体归属

**Files:**
- Modify: `app/services/detect_jobs.py`
- Modify: `app/services/batch_packager.py`
- Modify: `app/routes/detect.py`
- Modify: `app/routes/tasks.py`（批量打包传 uid）
- Modify: `app/routes/models.py`
- Modify: `app/routes/backup.py`
- Test: `tests/test_isolation_jobs.py`

**Interfaces:**
- Consumes: `current_user_id()`、`admin_required`。
- Produces: `DetectJobStore.create(..., user_id='local')`、`get(job_id, user_id=None)`、`query(..., user_id=None)`、`stats(..., user_id=None)`、`finalize(job_id, user_id=None)`、`update_note(job_id, note, user_id=None)`、`delete(job_id, user_id=None)`、`migrate_owner(uid)`、`storage_bytes` 字段。
- Produces: `BatchPackager.submit(..., user_id=None)`、`status/path/download_name(job_id, user_id=None)`。

- [ ] **Step 1: 写失败测试**

```python
import io
from flask import Flask
import pytest
from app.config import Settings
from app.extensions import init_app


@pytest.fixture
def app(tmp_path):
    settings = Settings(data_folder=str(tmp_path / 'data'), auth_enabled=True,
                        registration_code='invite', max_concurrent_tasks=1)
    app = Flask(__name__)
    init_app(app, settings)
    return app


def login(app, name):
    c = app.test_client()
    c.post('/register', data={'username': name, 'password': 'password123',
                              'confirm': 'password123', 'invite_code': 'invite'})
    return c


def make_job(app, uid):
    store = app.extensions['frame_extractor'].detect_jobs
    return store.create(model_id=None, model_name='m', model_format='v8',
                        params={}, user_id=uid)


def test_detect_job_isolation(app):
    c1, c2 = login(app, 'alice'), login(app, 'bob')
    uid = app.extensions['frame_extractor'].users.get_by_username('alice')['id']
    job = make_job(app, uid)
    jid = job['job_id']
    assert c1.get(f'/api/detect/jobs/{jid}').status_code == 200
    assert c2.get(f'/api/detect/jobs/{jid}').status_code == 404
    assert c2.delete(f'/api/detect/jobs/{jid}').status_code == 404
    assert all(j['job_id'] != jid for j in c2.get('/api/detect/jobs').get_json()['jobs'])


def test_batch_pack_job_isolation(app):
    c1, c2 = login(app, 'alice'), login(app, 'bob')
    ext = app.extensions['frame_extractor']
    uid = ext.users.get_by_username('alice')['id']
    tid = ext.task_manager.create_task('a.mp4', 3, user_id=uid)
    ext.task_manager.complete_task(tid, {'frames': {'count': 0}, 'archive': {}})
    r = c1.post('/api/batch/pack', data={'task_ids': tid})
    assert r.status_code in (202, 409)
    jid = r.get_json()['job_id']
    assert c2.get(f'/api/batch/pack/{jid}').status_code == 404
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/Scripts/python.exe -m pytest tests/test_isolation_jobs.py -q`
Expected: FAIL

- [ ] **Step 3: 实现**

- `DetectJobStore` 所有读写入口加 `user_id` 过滤；`create` 写 `user_id`；
  `finalize` 计算 job 目录实际大小写入 `storage_bytes`；
  `migrate_owner` 补字段。
- `detect.py`：`_store().get(job_id, user_id=current_user_id())` 统一替换；
  列表/CSV/统计传 uid；批量删除只处理自己的；
  每张图片记录写 `size=len(data)`；上传图片前做配额检查（Task 6 接线）。
- 一次性 `/api/detect`：在 `tool_media/<id>/meta.json` 写 `{'user_id': uid}`；
  `/api/tool-media/...` 读取 meta 校验，缺失且 auth 开启时 404。
- `BatchPackager`：job 增加 `user_id`，去重 key 加 uid；
  `status/path/download_name` 接收可选 uid，不匹配抛 `BatchPackError('打包任务不存在')`。
  `tasks.py` 三个打包接口传 `current_user_id()`。
- `models.py` 的上传/设默认/删除加 `@admin_required`；列表保持登录可见。
- `backup.py` 所有路由加 `@admin_required`。

- [ ] **Step 4: 运行测试**

Run: `.venv/Scripts/python.exe -m pytest tests/test_isolation_jobs.py tests/test_detect_jobs.py tests/test_batch_packager.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/detect_jobs.py app/services/batch_packager.py app/routes tests/test_isolation_jobs.py
git commit -m "feat: enforce ownership for detect jobs, batch packs, models and backups"
```

---

### Task 6: 存储用量、配额、磁盘保护与源视频清理

**Files:**
- Create: `app/services/storage.py`
- Modify: `app/extensions.py`
- Modify: `app/routes/main.py`
- Modify: `app/routes/detect.py`
- Modify: `app/services/video_processor.py`
- Modify: `app/routes/auth.py`（account 页注入用量）
- Test: `tests/test_quota.py`

**Interfaces:**
- Produces: `StorageService(settings, task_manager, detect_jobs, compressor=None)`，
  `usage(user_id) -> {'tasks','detect','compress','total'}`，
  `check_upload(user_id, incoming_bytes)`，异常 `QuotaExceeded`（413）、`DiskFull`（507）。
- Produces: `FrameExtractorExtension.storage`。
- Produces: task 记录的 `source_bytes`、`result.storage_bytes`。

- [ ] **Step 1: 写失败测试**

```python
import io
from flask import Flask
import pytest
from app.config import Settings
from app.extensions import init_app


def make_app(tmp_path, **kw):
    settings = Settings(data_folder=str(tmp_path / 'data'), auth_enabled=True,
                        registration_code='invite', max_concurrent_tasks=1, **kw)
    app = Flask(__name__)
    init_app(app, settings)
    return app


def register(app, name):
    c = app.test_client()
    c.post('/register', data={'username': name, 'password': 'password123',
                              'confirm': 'password123', 'invite_code': 'invite'})
    return c


def test_user_quota_blocks_upload(tmp_path):
    app = make_app(tmp_path, user_quota_mb=1)
    c = register(app, 'alice')
    ext = app.extensions['frame_extractor']
    uid = ext.users.get_by_username('alice')['id']
    ext.users.set_quota(uid, 1)
    big = io.BytesIO(b'x' * (2 * 1024 * 1024))
    r = c.post('/api/upload', data={'video': (big, 'x.mp4')},
               content_type='multipart/form-data')
    assert r.status_code == 413
    assert '配额' in r.get_json()['error']


def test_disk_reserve_blocks_upload(tmp_path, monkeypatch):
    app = make_app(tmp_path, disk_reserve_mb=10**9)
    c = register(app, 'alice')
    r = c.post('/api/upload', data={'video': (io.BytesIO(b'x'), 'x.mp4')},
               content_type='multipart/form-data')
    assert r.status_code == 507


def test_usage_counts_task_source(tmp_path):
    app = make_app(tmp_path)
    c = register(app, 'alice')
    ext = app.extensions['frame_extractor']
    uid = ext.users.get_by_username('alice')['id']
    tid = ext.task_manager.create_task('a.mp4', 1, user_id=uid, source_bytes=1234)
    usage = ext.storage.usage(uid)
    assert usage['tasks'] >= 1234
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/Scripts/python.exe -m pytest tests/test_quota.py -q`
Expected: FAIL

- [ ] **Step 3: 实现 StorageService**

- 任务用量：终态且有 `result.storage_bytes` 直接用；否则实际统计
  `frames/<tid>`、`videos/<tid>`、`uploads/<tid>` 与归档文件，并回写
  `task['result']['storage_bytes']`（无 result 时写顶层 `storage_bytes`）。
- 识别用量：`storage_bytes` 或运行中图片 `size` 之和。
- 压缩用量：`compressor.usage_bytes(uid)`（Task 7 提供，可先返回 0）。
- `check_upload`：配额不足抛 `QuotaExceeded`；磁盘剩余 < reserve 抛 `DiskFull`。
- 在 `extensions.init_app` 创建并挂到 `ext.storage`。
- 全局错误处理：

```python
@app.errorhandler(413)
def file_too_large(_e):
    mb = settings.max_content_length // (1024 * 1024)
    return jsonify({'error': f'文件过大，单文件最大 {mb}MB'}), 413
```

- `main.upload`：读取 `request.content_length` 预检；超限/配额/磁盘分别
  `ext.storage.check_upload`；保存后复核实际大小。
- `detect.add_detect_job_image`：读取前按 `request.content_length` 预检配额，
  读取后按 `len(data)` 再检查。
- `video_processor`：成功时计算 `frame_dir + archive` 实际大小写入
  `result['storage_bytes']`；`keep_source_video=False` 时删除
  `videos/<task_id>`，删除后不计源视频。

- [ ] **Step 4: 运行配额与既有上传测试**

Run: `.venv/Scripts/python.exe -m pytest tests/test_quota.py tests/test_api.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/storage.py app/extensions.py app/routes/main.py app/routes/detect.py app/services/video_processor.py app/routes/auth.py tests/test_quota.py
git commit -m "feat: add per-user storage quota, upload limits and disk protection"
```

---

### Task 7: 视频压缩服务与 API

**Files:**
- Create: `app/services/compressor.py`
- Create: `app/routes/compress.py`
- Modify: `app/routes/__init__.py`
- Modify: `app/extensions.py`
- Test: `tests/test_compressor.py`

**Interfaces:**
- Produces: `VideoCompressor(settings)`：`available()`、`create_job(user_id, preset)`、
  `add_video(job_id, filename, temp_path, user_id)`、`start(job_id)`、
  `get(job_id, user_id=None)`、`query(user_id=None)`、`cancel(job_id, user_id=None)`、
  `delete(job_id, user_id=None)`、`output_path(job_id, index, user_id=None)`、
  `zip_path(job_id, user_id=None)`、`usage_bytes(user_id)`、`cleanup_expired()`、
  `create_task_from_item(job_id, index, user_id)`（由路由实现）。
- Produces: `build_ffmpeg_args(preset, src, dst, threads, src_w, src_h, src_fps) -> list[str]`。
- Produces: `PRESETS` 字典（tiny/balanced/quality/shrink）。

- [ ] **Step 1: 写失败测试**

```python
from app.services.compressor import build_ffmpeg_args, PRESETS


def test_presets_exist():
    assert set(PRESETS) == {'tiny', 'balanced', 'quality', 'shrink'}


def test_ffmpeg_args_scale_only_when_needed():
    args = build_ffmpeg_args('balanced', 'in.mp4', 'out.mp4', 2,
                             src_w=1920, src_h=1080, src_fps=30)
    assert 'libx264' in args and 'veryfast' in args
    vf = args[args.index('-vf') + 1]
    assert 'min(1280,iw)' in vf


def test_ffmpeg_args_no_upscale_for_small_video():
    args = build_ffmpeg_args('balanced', 'in.mp4', 'out.mp4', 2,
                             src_w=640, src_h=480, src_fps=15)
    assert '-vf' not in args


def test_ffmpeg_args_fps_cap_for_tiny():
    args = build_ffmpeg_args('tiny', 'in.mp4', 'out.mp4', 2,
                             src_w=1280, src_h=720, src_fps=60)
    vf = args[args.index('-vf') + 1]
    assert 'fps=24' in vf
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/Scripts/python.exe -m pytest tests/test_compressor.py -q`
Expected: FAIL

- [ ] **Step 3: 实现 compressor**

- `PRESETS`：

```python
PRESETS = {
    'tiny':     {'max_side': 640,  'crf': 30, 'fps': 24},
    'balanced': {'max_side': 1280, 'crf': 26, 'fps': None},
    'quality':  {'max_side': 1920, 'crf': 22, 'fps': None},
    'shrink':   {'max_side': None, 'crf': 28, 'fps': None},
}
```

- `build_ffmpeg_args` 生成 `-vf` 链：仅当 `max_side` 且源宽更大时加
  `scale='min(N,iw)':-2`；`tiny` 且源 fps>24 时加 `fps=24`。
- 持久化 job（`data/compress/<id>/job.json`），输入保存在
  `items/001/input.mp4`，输出 `items/001/output.mp4`。
- 队列线程逐个执行；`Popen(..., stdout=PIPE, stderr=PIPE)`，子线程 drain stderr；
  解析 `out_time_ms` 计算百分比；取消用 `terminate()`。
- `ffprobe` 解析时长/宽高/fps；失败标记 item failed。
- `available()` 用 `shutil.which` + `-version` 缓存结果。
- `cleanup_expired()` 启动时与每日线程执行。
- 输出名 `safe_video_stem(name) + '_compressed.mp4'`。

- [ ] **Step 4: 实现路由**

`app/routes/compress.py`：

```python
@frame_extractor_bp.route('/compress')
def compress_page(): ...

@frame_extractor_bp.route('/api/compress/jobs', methods=['POST'])
def create_compress_job(): ...

@frame_extractor_bp.route('/api/compress/jobs', methods=['GET'])
def list_compress_jobs(): ...

@frame_extractor_bp.route('/api/compress/jobs/<job_id>/videos', methods=['POST'])
def add_compress_video(job_id): ...

@frame_extractor_bp.route('/api/compress/jobs/<job_id>', methods=['GET'])
def compress_job_status(job_id): ...

@frame_extractor_bp.route('/api/compress/jobs/<job_id>', methods=['DELETE'])
def delete_compress_job(job_id): ...

@frame_extractor_bp.route('/api/compress/jobs/<job_id>/cancel', methods=['POST'])
def cancel_compress_job(job_id): ...

@frame_extractor_bp.route('/api/compress/jobs/<job_id>/download')
def download_all_compressed(job_id): ...

@frame_extractor_bp.route('/api/compress/jobs/<job_id>/items/<int:index>/download')
def download_compressed_item(job_id, index): ...

@frame_extractor_bp.route('/api/compress/jobs/<job_id>/items/<int:index>/extract',
                          methods=['POST'])
def extract_from_compressed(job_id, index): ...
```

所有接口 `job = ext.compressor.get(job_id, user_id=current_user_id())`，
`None -> 404`。上传前 `check_upload`；保存到 item 目录；限制
`compress_max_items`；`ffmpeg` 不可用返回 503。

`extract_from_compressed`：复制输出到 `uploads/<new_task_id>/<safe_name>`，
创建任务（20 帧、smart、不裁剪）并 `processor.start_processing`。

- [ ] **Step 5: 运行压缩单测**

Run: `.venv/Scripts/python.exe -m pytest tests/test_compressor.py -q`
Expected: PASS

- [ ] **Step 6: 真实 ffmpeg 冒烟（有 ffmpeg 时）**

Run: `ffmpeg -version`
若可用，手工生成 2 秒视频并调用 `VideoCompressor` 跑通；否则在测试中 `skip`。

- [ ] **Step 7: Commit**

```bash
git add app/services/compressor.py app/routes/compress.py app/routes/__init__.py app/extensions.py tests/test_compressor.py
git commit -m "feat: add batch video compression service and api"
```

---

### Task 8: 压缩页、账户/管理页与前端集成

**Files:**
- Create: `app/templates/compress.html`
- Create: `app/static/js/compress.js`
- Modify: `app/templates/base.html`（压缩入口 + 用户菜单最终版）
- Modify: `app/templates/index.html`（动态上限提示）
- Modify: `app/templates/help.html`（账号/配额/压缩说明）
- Modify: `app/static/js/common.js`（401 跳登录）
- Modify: `app/templates/account.html`、`admin_users.html`（Task 3 已建，补样式/数据）
- Test: `tests/test_ui_routes.py`

**Interfaces:**
- Consumes: Task 3/7 的路由与模板变量。
- Produces: `/compress` 页面可批量上传、轮询、下载、删除、去提取。

- [ ] **Step 1: 写失败测试**

```python
def test_pages_render_for_logged_in_user(auth_app):
    c = auth_app.test_client()
    c.post('/register', data={'username': 'alice', 'password': 'password123',
                              'confirm': 'password123', 'invite_code': 'invite'})
    for path in ('/', '/compress', '/history', '/detect', '/models', '/help',
                 '/account', '/admin/users'):
        r = c.get(path)
        assert r.status_code == 200, path
```

- [ ] **Step 2: 实现页面**

`compress.html` 复用现有卡片/拖拽样式：

- 预设选择（4 张卡片，radio）。
- 文件选择（multiple，accept 视频扩展）。
- 上传队列：每个文件独立进度条、状态、结果大小与节省比例。
- 顶部 ffmpeg 不可用时显示安装提示。
- 结果操作：下载、去提取、删除任务、全部 ZIP。
- 会话过期由 `apiFetch` 统一跳登录。

`compress.js`：

```javascript
async function createJob(preset) {
  return apiFetch('/api/compress/jobs', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({preset})
  });
}

function uploadVideo(jobId, file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', apiUrl(`/api/compress/jobs/${jobId}/videos`));
    xhr.upload.onprogress = (e) => e.lengthComputable
      && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      if (xhr.status === 401) { location.href = apiUrl('/login'); return; }
      const data = JSON.parse(xhr.responseText || '{}');
      xhr.status >= 200 && xhr.status < 300 ? resolve(data) : reject(new Error(data.error));
    };
    const fd = new FormData();
    fd.append('video', file);
    xhr.send(fd);
  });
}
```

轮询 `GET /api/compress/jobs/<id>` 每 1.5 秒，更新所有 item。

`common.js` 的 `apiFetch`：401 时 `location.href = apiUrl('/login')` 并抛出。

- [ ] **Step 3: 运行页面测试**

Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_routes.py -q`
Expected: PASS

- [ ] **Step 4: 手工浏览器冒烟**

启动 `python run.py`，注册登录，打开 `/compress`，上传 1 个视频，
观察进度/结果/下载；确认移动端导航不溢出。

- [ ] **Step 5: Commit**

```bash
git add app/templates app/static/js tests/test_ui_routes.py
git commit -m "feat: add compression page and user navigation"
```

---

### Task 9: 服务器依赖、部署脚本与健康检查

**Files:**
- Create: `requirements-server.txt`
- Create: `wsgi.py`
- Create: `deploy/gunicorn.conf.py`
- Create: `deploy/video-frame-extractor.service`
- Create: `deploy/nginx-video-frame-extractor.conf`
- Create: `deploy/install_ubuntu.sh`
- Create: `deploy/env.example`
- Create: `deploy/README.md`
- Modify: `app/routes/main.py`（`/healthz`）
- Modify: `app/templates/help.html`（服务器限制说明）
- Test: `tests/test_health.py`

**Interfaces:**
- Produces: `GET /healthz` JSON：`status, version, auth_enabled, ffmpeg, disk_free_mb, users`。
- Produces: 一键安装脚本与两套访问说明（IP / 域名+HTTPS）。

- [ ] **Step 1: 写健康检查测试**

```python
def test_healthz_public(auth_app):
    r = auth_app.test_client().get('/healthz')
    assert r.status_code == 200
    data = r.get_json()
    assert data['status'] == 'ok'
    assert 'disk_free_mb' in data
```

- [ ] **Step 2: 实现 /healthz**

放在 `main.py`，不要求登录（加入 auth 放行名单）：

```python
@frame_extractor_bp.route('/healthz')
def healthz():
    ext = get_extension()
    usage = shutil.disk_usage(ext.settings.data_folder)
    return jsonify({
        'status': 'ok',
        'version': APP_VERSION,
        'auth_enabled': ext.settings.auth_enabled,
        'ffmpeg': bool(ext.compressor and ext.compressor.available()),
        'disk_free_mb': usage.free // (1024 * 1024),
        'users': ext.users.count() if ext.users else 0,
    })
```

- [ ] **Step 3: 写部署产物**

`requirements-server.txt`（不含 torch/ultralytics/DirectML）：

```
Flask==3.1.3
Werkzeug>=3.0
Jinja2>=3.1
itsdangerous>=2.2
click>=8.1
numpy==1.26.4
opencv-python-headless==4.10.0.84
scipy==1.13.1
pandas==2.3.3
matplotlib==3.9.4
seaborn==0.13.2
pillow==11.3.0
PyYAML==6.0.3
onnxruntime==1.19.2
onnx==1.19.1
requests==2.32.5
psutil==7.2.2
gunicorn==23.0.0
```

`wsgi.py`：

```python
from app import create_app
app = create_app()
```

`deploy/gunicorn.conf.py`：

```python
bind = '127.0.0.1:8000'
workers = 1          # task state / background threads live in-process
threads = 4
timeout = 600
graceful_timeout = 30
accesslog = '-'
errorlog = '-'
```

systemd 服务、Nginx 配置、安装脚本按规格实现；脚本必须
`set -euo pipefail`、幂等、生成随机 `SECRET_KEY` 与邀请码、创建
`vfe` 系统用户、安装 ffmpeg/nginx、`pip install`、启用服务。

`deploy/env.example` 至少包含：

```
SECRET_KEY=please-generate
DATA_FOLDER=/opt/video-frame-extractor/data
AUTH_ENABLED=1
REGISTRATION_CODE=change-me
MAX_VIDEO_MB=300
USER_QUOTA_MB=5120
DISK_RESERVE_MB=5120
MAX_CONCURRENT_TASKS=1
KEEP_SOURCE_VIDEO=0
COMPRESS_THREADS=2
COMPRESS_RETENTION_DAYS=7
SESSION_COOKIE_SECURE=0
```

`deploy/README.md` 覆盖：服务器选型、端口、上传代码、运行脚本、
IP 访问、域名 + ICP 备案 + certbot、日志、备份、常见问题
（ffmpeg 缺失、内存不足、上传 413、带宽慢）。

- [ ] **Step 4: 语法检查**

Run: `bash -n deploy/install_ubuntu.sh`
Expected: 无输出

Run: `.venv/Scripts/python.exe -m pytest tests/test_health.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add requirements-server.txt wsgi.py deploy app/routes/main.py app/templates/help.html tests/test_health.py
git commit -m "feat: add aliyun deployment artifacts and health check"
```

---

### Task 10: 全量回归、修复与交付

**Files:**
- Modify: 按失败测试实际需要
- Test: 全部 `tests/`

- [ ] **Step 1: 跑全量测试**

Run: `.venv/Scripts/python.exe -m pytest -q`
Expected: 全部 PASS

- [ ] **Step 2: 修复回归**

逐项修复失败；不得通过删除测试或跳过（除真实环境依赖如 ffmpeg 可用性）来“通过”。

- [ ] **Step 3: 本地手工冒烟**

启动 `python run.py`，验证：

1. 未登录访问 `/` 跳转登录。
2. 注册管理员 → 登录 → 上传视频 → 提取完成 → 下载。
3. 创建第二个用户 → 登录 → 历史为空 → 直接访问第一个用户 task 返回 404。
4. `/compress` 上传 2 个视频 → 进度 → 下载 ZIP → “去提取”。
5. 账号页配额条与用量正确；管理员页可停用/调配额。
6. 超过单文件上限返回 413 且提示正确。

- [ ] **Step 4: 更新 README**

在 README 顶部功能列表补充：用户与数据隔离、配额、批量压缩；
新增“服务器部署”链接到 `deploy/README.md`；说明服务器仅支持 `.onnx`。

- [ ] **Step 5: 最终提交**

```bash
git add README.md app tests deploy requirements-server.txt wsgi.py docs
git commit -m "docs: document multiuser, compression and aliyun deployment"
```

---

## 自检

**规格覆盖：**

- 用户模块/邀请码/管理员/迁移 → Task 2、3、4、5
- 数据隔离（任务/识别/打包/模型/备份/临时媒体） → Task 4、5
- 上传限制/配额/磁盘/源视频清理 → Task 6
- 批量压缩（服务/API/页面/去提取） → Task 7、8
- 阿里云部署（依赖/脚本/文档/健康检查） → Task 9
- 安全（Cookie/Origin/限速/响应头） → Task 3
- 测试与回归 → 各任务 + Task 10

**占位符扫描：** 无 TBD/TODO；所有任务包含文件、接口、测试与命令。

**类型一致性：** `user_id` 统一字符串；`StorageService.check_upload` 在 Task 6
定义并在 Task 7 复用；`VideoCompressor.get/query/...` 的 `user_id` 可选参数与
检测存储保持一致。
