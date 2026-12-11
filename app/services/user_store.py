"""SQLite-backed user accounts.

Deliberately small: the app only needs login, quiet roles (admin/member),
per-user quota and a stable id for record ownership.  Task/job metadata
stays in the existing JSON stores; this database owns users only.
"""
import logging
import os
import re
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime
from typing import Dict, List, Optional

from werkzeug.security import check_password_hash, generate_password_hash

from ..config import Settings

logger = logging.getLogger(__name__)

USERNAME_RE = re.compile(r'^[A-Za-z0-9_.-]{3,32}$')
MIN_PASSWORD_LEN = 8


class UserStoreError(RuntimeError):
    """User-facing account error (Chinese message)."""


def validate_credentials(username: str, password: str,
                         min_password_len: int = MIN_PASSWORD_LEN) -> None:
    """Validate a username / password pair.

    ``min_password_len`` lets a caller relax the length rule (self
    registration passes ``1`` = any non-empty password, no complexity
    rule).  Other entry points keep the default ``MIN_PASSWORD_LEN``.
    """
    if not isinstance(username, str) or not USERNAME_RE.match(username):
        raise UserStoreError('用户名需为 3-32 位字母、数字、下划线、点或短横线')
    if not isinstance(password, str) or not password:
        raise UserStoreError('密码不能为空')
    if len(password) < min_password_len:
        raise UserStoreError(f'密码至少 {min_password_len} 位')


class UserStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        os.makedirs(os.path.dirname(settings.user_db_path), exist_ok=True)
        self.path = settings.user_db_path
        self._lock = threading.RLock()
        self._init_db()
        self._bootstrap()

    # ----- plumbing ----------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id            TEXT PRIMARY KEY,
                    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    password_hash TEXT NOT NULL,
                    is_admin      INTEGER NOT NULL DEFAULT 0,
                    is_active     INTEGER NOT NULL DEFAULT 1,
                    quota_mb      INTEGER NOT NULL,
                    created_at    TEXT NOT NULL,
                    last_login_at TEXT
                )
                """
            )

    @staticmethod
    def _row(row: Optional[sqlite3.Row]) -> Optional[Dict]:
        if row is None:
            return None
        data = dict(row)
        data['is_admin'] = bool(data.get('is_admin'))
        data['is_active'] = bool(data.get('is_active'))
        return data

    def _bootstrap(self) -> None:
        if self.count() > 0:
            return
        username = (self.settings.admin_username or '').strip()
        password = self.settings.admin_password or ''
        if not username or not password:
            return
        try:
            self.create_user(username, password, is_admin=True)
            logger.info('Bootstrap admin %s created', username)
        except UserStoreError as exc:
            logger.error('Cannot create bootstrap admin: %s', exc)

    # ----- lifecycle ---------------------------------------------------
    def create_user(self, username: str, password: str,
                    is_admin: Optional[bool] = None,
                    quota_mb: Optional[int] = None,
                    min_password_len: int = MIN_PASSWORD_LEN) -> Dict:
        username = (username or '').strip()
        validate_credentials(username, password, min_password_len)
        now = datetime.now().isoformat(timespec='seconds')
        with self._lock, closing(self._connect()) as conn, conn:
            if is_admin is None:
                is_admin = conn.execute(
                    'SELECT COUNT(*) FROM users').fetchone()[0] == 0
            uid = uuid.uuid4().hex
            quota = int(quota_mb if quota_mb is not None
                        else self.settings.user_quota_mb)
            try:
                conn.execute(
                    'INSERT INTO users (id, username, password_hash, is_admin,'
                    ' is_active, quota_mb, created_at) VALUES (?,?,?,?,?,?,?)',
                    (uid, username,
                     generate_password_hash(password, method='scrypt'),
                     1 if is_admin else 0, 1, quota, now),
                )
            except sqlite3.IntegrityError as exc:
                raise UserStoreError('用户名已存在') from exc
        return self.get(uid)

    def authenticate(self, username: str, password: str) -> Optional[Dict]:
        user = self.get_by_username(username)
        if not user or not user['is_active']:
            return None
        if not check_password_hash(user['password_hash'], password or ''):
            return None
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute('UPDATE users SET last_login_at=? WHERE id=?',
                         (datetime.now().isoformat(timespec='seconds'),
                          user['id']))
        user = self.get(user['id'])
        return user

    def get(self, uid: str) -> Optional[Dict]:
        with closing(self._connect()) as conn:
            row = conn.execute('SELECT * FROM users WHERE id=?',
                               (uid,)).fetchone()
        return self._row(row)

    def get_by_username(self, username: str) -> Optional[Dict]:
        with closing(self._connect()) as conn:
            row = conn.execute('SELECT * FROM users WHERE username=?',
                               ((username or '').strip(),)).fetchone()
        return self._row(row)

    def list_users(self) -> List[Dict]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                'SELECT * FROM users ORDER BY created_at ASC').fetchall()
        return [self._row(r) for r in rows]

    def count(self) -> int:
        with closing(self._connect()) as conn:
            return int(conn.execute('SELECT COUNT(*) FROM users').fetchone()[0])

    def admins_count(self, active_only: bool = False) -> int:
        sql = 'SELECT COUNT(*) FROM users WHERE is_admin=1'
        if active_only:
            sql += ' AND is_active=1'
        with closing(self._connect()) as conn:
            return int(conn.execute(sql).fetchone()[0])

    def first_admin(self) -> Optional[Dict]:
        with closing(self._connect()) as conn:
            row = conn.execute(
                'SELECT * FROM users WHERE is_admin=1 AND is_active=1'
                ' ORDER BY created_at ASC LIMIT 1').fetchone()
        return self._row(row)

    def set_password(self, uid: str, password: str) -> bool:
        if not isinstance(password, str) or len(password) < MIN_PASSWORD_LEN:
            raise UserStoreError(f'密码至少 {MIN_PASSWORD_LEN} 位')
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute(
                'UPDATE users SET password_hash=? WHERE id=?',
                (generate_password_hash(password, method='scrypt'), uid))
        return cur.rowcount > 0

    def set_active(self, uid: str, active: bool) -> bool:
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute('UPDATE users SET is_active=? WHERE id=?',
                               (1 if active else 0, uid))
        return cur.rowcount > 0

    def set_quota(self, uid: str, quota_mb: int) -> bool:
        quota = max(0, int(quota_mb))
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute('UPDATE users SET quota_mb=? WHERE id=?',
                               (quota, uid))
        return cur.rowcount > 0

    def delete(self, uid: str) -> bool:
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute('DELETE FROM users WHERE id=?', (uid,))
        return cur.rowcount > 0
