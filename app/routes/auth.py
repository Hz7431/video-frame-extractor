"""Session auth, invite registration and the small admin console."""
import hmac
import threading
import time
from functools import wraps
from urllib.parse import urlsplit

from flask import (
    abort, flash, g, jsonify, redirect, render_template, request, session,
    url_for,
)

from . import frame_extractor_bp
from ..extensions import get_extension
from ..services.user_store import (
    MIN_PASSWORD_LEN, UserStoreError, validate_credentials,
)

#: Self-registration has no password length / complexity policy: any
#: non-empty password is accepted.  Change-password and admin reset keep
#: MIN_PASSWORD_LEN.
REGISTER_MIN_PASSWORD_LEN = 1
from ..utils.validation import validate_task_id

_PUBLIC_ENDPOINTS = {
    'frame_extractor.login_page',
    'frame_extractor.register_page',
    'frame_extractor.healthz',
    'frame_extractor.favicon',
}

_LOGIN_MAX_FAILS = 5
_LOGIN_LOCK_SECONDS = 600
_login_fails = {}
_login_lock = threading.Lock()


@frame_extractor_bp.app_template_global()
def filesize(num):
    try:
        value = float(num or 0)
    except (TypeError, ValueError):
        return '-'
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if value < 1024 or unit == 'TB':
            return f'{value:.0f} {unit}' if unit == 'B' else f'{value:.1f} {unit}'
        value /= 1024
    return f'{value:.1f} TB'


def auth_enabled():
    return bool(get_extension().settings.auth_enabled)


def current_user():
    if not auth_enabled():
        return None
    return g.get('user')


def current_user_id():
    user = current_user()
    return user['id'] if user else 'local'


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if auth_enabled():
            user = current_user()
            if not user or not user['is_admin']:
                abort(403)
        return fn(*args, **kwargs)
    return wrapper


def owned_task_or_404(task_id):
    try:
        validate_task_id(task_id)
    except ValueError:
        abort(400)
    ext = get_extension()
    task = ext.task_manager.get_task(task_id,
                                     user_id=current_user_id())
    if not task:
        abort(404)
    return ext, task


def _is_api(path):
    return path.startswith('/api/') or '/api/' in path


def _same_origin():
    source = request.headers.get('Origin') or request.headers.get('Referer')
    if not source:
        return True
    try:
        return urlsplit(source).netloc.lower() == request.host.lower()
    except ValueError:
        return False


def _safe_next(target):
    if not target or not target.startswith('/') or target.startswith('//'):
        return None
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc:
        return None
    return target


@frame_extractor_bp.before_request
def _load_user():
    if not auth_enabled():
        g.user = None
        return None
    g.user = None
    uid = session.get('uid')
    if uid:
        user = get_extension().users.get(uid)
        if user and user['is_active']:
            g.user = user
        else:
            session.clear()

    if not _same_origin():
        if _is_api(request.path):
            return jsonify({'error': '请求来源不合法，请刷新页面重试'}), 403
        abort(403)

    if request.endpoint in _PUBLIC_ENDPOINTS:
        return None
    if g.user is None:
        if _is_api(request.path):
            return jsonify({'error': '请先登录', 'login_required': True}), 401
        return redirect(url_for('frame_extractor.login_page',
                                next=request.full_path.rstrip('?')))
    return None


def _login_key(username):
    return f'{request.remote_addr or "-"}|{(username or "").lower()}'


def _login_retry_after(key):
    now = time.time()
    with _login_lock:
        entry = _login_fails.get(key)
        if not entry:
            return 0
        fails, reset_at = entry
        if reset_at <= now:
            _login_fails.pop(key, None)
            return 0
        if fails < _LOGIN_MAX_FAILS:
            return 0
        return int(reset_at - now) + 1


def _record_login_failure(key):
    now = time.time()
    with _login_lock:
        fails, reset_at = _login_fails.get(key, (0, now))
        if reset_at <= now:
            fails, reset_at = 0, now + _LOGIN_LOCK_SECONDS
        _login_fails[key] = (fails + 1, reset_at)
        if len(_login_fails) > 2000:
            for k, (_, expires) in list(_login_fails.items()):
                if expires <= now:
                    _login_fails.pop(k, None)


def _clear_login_failures(key):
    with _login_lock:
        _login_fails.pop(key, None)


@frame_extractor_bp.route('/login', methods=['GET', 'POST'])
def login_page():
    ext = get_extension()
    if not ext.settings.auth_enabled or g.get('user'):
        return redirect(url_for('frame_extractor.index'))

    next_url = _safe_next(request.values.get('next'))
    if request.method == 'GET':
        return render_template('login.html', next_url=next_url,
                               has_users=ext.users.count() > 0)

    username = (request.form.get('username') or '').strip()
    password = request.form.get('password') or ''
    key = _login_key(username)
    wait = _login_retry_after(key)
    if wait:
        return render_template(
            'login.html', next_url=next_url, username=username,
            has_users=True,
            error=f'尝试次数过多，请 {wait // 60 + 1} 分钟后再试'), 429

    user = ext.users.authenticate(username, password)
    if not user:
        _record_login_failure(key)
        return render_template(
            'login.html', next_url=next_url, username=username,
            has_users=ext.users.count() > 0,
            error='用户名或密码错误'), 401

    _clear_login_failures(key)
    session.clear()
    session.permanent = True
    session['uid'] = user['id']
    return redirect(next_url or url_for('frame_extractor.index'))


@frame_extractor_bp.route('/register', methods=['GET', 'POST'])
def register_page():
    ext = get_extension()
    if not ext.settings.auth_enabled or g.get('user'):
        return redirect(url_for('frame_extractor.index'))

    first_user = ext.users.count() == 0
    invite_required = not first_user
    if request.method == 'GET':
        return render_template('register.html', first_user=first_user,
                               invite_required=invite_required)

    username = (request.form.get('username') or '').strip()
    password = request.form.get('password') or ''
    confirm = request.form.get('confirm') or ''
    invite = (request.form.get('invite_code') or '').strip()

    def fail(message, status=400):
        return render_template(
            'register.html', first_user=first_user,
            invite_required=invite_required, username=username,
            error=message), status

    if invite_required:
        expected = ext.settings.registration_code or ''
        if not expected:
            return fail('管理员尚未配置邀请码，请联系管理员开通账号')
        if not hmac.compare_digest(invite, expected):
            return fail('邀请码不正确')
    if password != confirm:
        return fail('两次输入的密码不一致')
    # Self-registration accepts any non-empty password: no minimum length
    # and no complexity rule (REGISTER_MIN_PASSWORD_LEN = 1).
    try:
        validate_credentials(username, password, REGISTER_MIN_PASSWORD_LEN)
    except UserStoreError as exc:
        return fail(str(exc))

    try:
        # is_admin is decided inside the store's transaction, so two
        # simultaneous first registrations cannot both become admin.
        user = ext.users.create_user(
            username, password,
            min_password_len=REGISTER_MIN_PASSWORD_LEN)
    except UserStoreError as exc:
        return fail(str(exc))

    if first_user and not user['is_admin']:
        ext.users.delete(user['id'])
        return fail('请使用邀请码注册')

    if user['is_admin'] and ext.users.count() == 1:
        ext.migrate_owner(user['id'])

    session.clear()
    session.permanent = True
    session['uid'] = user['id']
    flash('账号创建成功，已自动登录', 'success')
    return redirect(url_for('frame_extractor.index'))


@frame_extractor_bp.route('/logout', methods=['POST'])
def logout():
    session.clear()
    if auth_enabled():
        return redirect(url_for('frame_extractor.login_page'))
    return redirect(url_for('frame_extractor.index'))


def _usage_for(uid):
    ext = get_extension()
    if ext.storage is None:
        return None
    try:
        user = ext.users.get(uid)
        return {'usage': ext.storage.usage(uid),
                'quota_mb': user['quota_mb'] if user else 0,
                'server': ext.storage.disk_summary()}
    except Exception:  # noqa: BLE001 - account page must never 500
        return None


@frame_extractor_bp.route('/account')
def account_page():
    user = current_user()
    if user is None:
        return redirect(url_for('frame_extractor.index'))
    return render_template('account.html', user=user,
                           usage_info=_usage_for(user['id']))


@frame_extractor_bp.route('/account/password', methods=['POST'])
def change_password():
    user = current_user()
    if user is None:
        return redirect(url_for('frame_extractor.login_page'))
    ext = get_extension()
    current = request.form.get('current_password') or ''
    new = request.form.get('new_password') or ''
    confirm = request.form.get('confirm') or ''
    if not ext.users.authenticate(user['username'], current):
        flash('当前密码不正确', 'error')
    elif new != confirm:
        flash('两次输入的新密码不一致', 'error')
    elif len(new) < MIN_PASSWORD_LEN:
        flash(f'新密码至少 {MIN_PASSWORD_LEN} 位', 'error')
    else:
        try:
            ext.users.set_password(user['id'], new)
            flash('密码已更新，请使用新密码登录', 'success')
        except UserStoreError as exc:
            flash(str(exc), 'error')
    return redirect(url_for('frame_extractor.account_page'))


def _admin_users():
    ext = get_extension()
    users = []
    for user in ext.users.list_users():
        item = {k: v for k, v in user.items() if k != 'password_hash'}
        if ext.storage is not None:
            try:
                item['usage_bytes'] = ext.storage.usage(user['id'])['total']
            except Exception:  # noqa: BLE001
                item['usage_bytes'] = None
        users.append(item)
    return users


@frame_extractor_bp.route('/admin/users')
@admin_required
def admin_users_page():
    ext = get_extension()
    users = _admin_users()
    capacity = None
    if ext.storage is not None:
        capacity = ext.storage.disk_summary()
        capacity['account_bytes'] = sum(
            u.get('usage_bytes') or 0 for u in users)
    return render_template('admin_users.html', users=users,
                           min_password=MIN_PASSWORD_LEN,
                           default_quota=ext.settings.user_quota_mb,
                           invite_code=ext.settings.registration_code,
                           capacity=capacity)


def _redirect_admin(message=None, category='success'):
    if message:
        flash(message, category)
    return redirect(url_for('frame_extractor.admin_users_page'))


@frame_extractor_bp.route('/admin/users/create', methods=['POST'])
@admin_required
def admin_create_user():
    ext = get_extension()
    username = (request.form.get('username') or '').strip()
    password = request.form.get('password') or ''
    try:
        quota = int(request.form.get('quota_mb')
                    or ext.settings.user_quota_mb)
    except (TypeError, ValueError):
        return _redirect_admin('配额必须是整数', 'error')
    try:
        ext.users.create_user(username, password, is_admin=False,
                              quota_mb=max(0, quota))
    except UserStoreError as exc:
        return _redirect_admin(str(exc), 'error')
    return _redirect_admin(f'用户 {username} 已创建')


@frame_extractor_bp.route('/admin/users/<uid>/password', methods=['POST'])
@admin_required
def admin_set_password(uid):
    ext = get_extension()
    user = ext.users.get(uid)
    if not user:
        return _redirect_admin('用户不存在', 'error')
    try:
        ext.users.set_password(uid, request.form.get('password') or '')
    except UserStoreError as exc:
        return _redirect_admin(str(exc), 'error')
    return _redirect_admin(f'{user["username"]} 的密码已重置')


@frame_extractor_bp.route('/admin/users/<uid>/active', methods=['POST'])
@admin_required
def admin_set_active(uid):
    ext = get_extension()
    me = current_user()
    user = ext.users.get(uid)
    if not user:
        return _redirect_admin('用户不存在', 'error')
    active = request.form.get('active', 'true').lower() == 'true'
    if user['id'] == me['id'] and not active:
        return _redirect_admin('不能停用当前登录账号', 'error')
    if not active and user['is_admin'] and user['is_active'] \
            and ext.users.admins_count(active_only=True) <= 1:
        return _redirect_admin('至少保留一名启用中的管理员', 'error')
    ext.users.set_active(uid, active)
    return _redirect_admin(
        f'{user["username"]} 已{"启用" if active else "停用"}')


@frame_extractor_bp.route('/admin/users/<uid>/quota', methods=['POST'])
@admin_required
def admin_set_quota(uid):
    ext = get_extension()
    user = ext.users.get(uid)
    if not user:
        return _redirect_admin('用户不存在', 'error')
    try:
        quota = max(0, int(request.form.get('quota_mb') or 0))
    except (TypeError, ValueError):
        return _redirect_admin('配额必须是整数', 'error')
    ext.users.set_quota(uid, quota)
    label = '不限额' if quota == 0 else f'{quota} MB'
    return _redirect_admin(f'{user["username"]} 的配额已更新为 {label}')


@frame_extractor_bp.route('/admin/users/quota-all', methods=['POST'])
@admin_required
def admin_set_all_quota():
    ext = get_extension()
    try:
        quota = max(0, int(request.form.get('quota_mb') or 0))
    except (TypeError, ValueError):
        return _redirect_admin('配额必须是整数', 'error')
    users = ext.users.list_users()
    for user in users:
        ext.users.set_quota(user['id'], quota)
    label = '不限额' if quota == 0 else f'{quota} MB'
    return _redirect_admin(f'已将 {len(users)} 个账号的配额设为 {label}')


@frame_extractor_bp.route('/admin/users/<uid>/delete', methods=['POST'])
@admin_required
def admin_delete_user(uid):
    ext = get_extension()
    me = current_user()
    user = ext.users.get(uid)
    if not user:
        return _redirect_admin('用户不存在', 'error')
    if user['id'] == me['id']:
        return _redirect_admin('不能删除当前登录账号', 'error')
    if user['is_admin'] and user['is_active'] \
            and ext.users.admins_count(active_only=True) <= 1:
        return _redirect_admin('至少保留一名启用中的管理员', 'error')
    result = ext.purge_user_data(uid)
    ext.users.delete(uid)
    return _redirect_admin(
        f'用户 {user["username"]} 已删除，'
        f'同时清理 {result["tasks"]} 个提取任务、'
        f'{result["detect_jobs"]} 个识别记录')
