"""Data backup & restore.

The whole ``data/`` folder (uploads, videos, frames, archives, tasks,
models, detect_jobs) is zipped into ``data/backups/backup_<ts>.zip`` by
default.  The user can download it anywhere they like (browser save-as), or
restore a backup to roll back accidental deletions.

Restore is defensive: before overwriting anything the current data folder is
automatically snapshotted into ``pre_restore_<ts>.zip`` inside ``backups/``,
so a wrong restore can always be undone.
"""
import os
import re
import shutil
import threading
import time
import zipfile

from flask import jsonify, request, send_file

from . import frame_extractor_bp
from .auth import admin_required
from ..extensions import get_extension

_NAME_RE = re.compile(r'^[A-Za-z0-9_.\-]+\.zip$')

# Single background backup job; the data folder can be multi-GB, so the
# archive is built on a worker thread and the UI polls /api/backup/status.
_backup_lock = threading.Lock()
_backup_state = {
    'running': False, 'name': None, 'done': False,
    'files': 0, 'error': None,
}


def _backup_dir(settings) -> str:
    path = os.path.join(settings.data_folder, 'backups')
    os.makedirs(path, exist_ok=True)
    return path


def _zip_data(settings, dest: str, skip_backups: bool = True) -> int:
    """Zip the data folder; returns the number of files written."""
    root = settings.data_folder
    count = 0
    with zipfile.ZipFile(dest, 'w', zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(root):
            rel = os.path.relpath(dirpath, root).replace('\\', '/')
            if skip_backups and (rel == 'backups'
                                 or rel.startswith('backups/')):
                dirnames[:] = []
                continue
            for fn in filenames:
                src = os.path.join(dirpath, fn)
                arc = os.path.relpath(src, root).replace('\\', '/')
                try:
                    zf.write(src, arc)
                    count += 1
                except OSError:
                    continue
    return count


def _meta(name: str, size: int) -> dict:
    return {
        'name': name,
        'size_mb': round(size / 1048576, 2),
        'created_at': time.strftime('%Y-%m-%d %H:%M:%S',
                                    time.localtime(os.path.getmtime(name))),
    }


def _run_backup(settings, dest: str) -> None:
    part = dest + '.part'
    with _backup_lock:
        _backup_state.update(running=True, name=os.path.basename(dest),
                             done=False, files=0, error=None)
    try:
        count = _zip_data(settings, part)
        os.replace(part, dest)
        with _backup_lock:
            _backup_state.update(running=False, done=True, files=count)
    except Exception as exc:  # noqa: BLE001 - surfaced to the UI
        with _backup_lock:
            _backup_state.update(running=False, done=False, error=str(exc))
        try:
            os.remove(part)
        except OSError:
            pass


@frame_extractor_bp.route('/api/backup', methods=['POST'])
@admin_required
def create_backup():
    """Create a timestamped backup of the whole data folder (async)."""
    ext = get_extension()
    settings = ext.settings
    with _backup_lock:
        if _backup_state['running']:
            return jsonify({'error': '已有备份正在创建，请稍候再试'}), 409
    dest = os.path.join(_backup_dir(settings),
                        f"backup_{time.strftime('%Y%m%d_%H%M%S')}.zip")
    threading.Thread(target=_run_backup, args=(settings, dest),
                     daemon=True).start()
    return jsonify({'success': True, 'running': True,
                    'name': os.path.basename(dest)})


@frame_extractor_bp.route('/api/backup/status', methods=['GET'])
@admin_required
def backup_status():
    with _backup_lock:
        return jsonify(dict(_backup_state))


@frame_extractor_bp.route('/api/backup/list', methods=['GET'])
@admin_required
def list_backups():
    ext = get_extension()
    folder = _backup_dir(ext.settings)
    out = []
    for name in sorted(os.listdir(folder), reverse=True):
        if not _NAME_RE.match(name):
            continue
        path = os.path.join(folder, name)
        try:
            out.append(_meta(path, os.path.getsize(path)))
        except OSError:
            continue
    return jsonify({'backups': out})


def _resolve_backup(settings, name):
    if not _NAME_RE.match(name):
        return None
    path = os.path.join(_backup_dir(settings), name)
    if not os.path.isfile(path):
        return None
    return path


@frame_extractor_bp.route('/api/backup/<name>/download', methods=['GET'])
@admin_required
def download_backup(name):
    ext = get_extension()
    path = _resolve_backup(ext.settings, name)
    if not path:
        return jsonify({'error': '备份文件不存在'}), 404
    return send_file(path, mimetype='application/zip', as_attachment=True,
                     download_name=name, conditional=True)


@frame_extractor_bp.route('/api/backup/<name>', methods=['DELETE'])
@admin_required
def delete_backup(name):
    ext = get_extension()
    path = _resolve_backup(ext.settings, name)
    if not path:
        return jsonify({'error': '备份文件不存在'}), 404
    try:
        os.remove(path)
    except OSError as exc:
        return jsonify({'error': f'删除失败：{exc}'}), 500
    return jsonify({'success': True})


@frame_extractor_bp.route('/api/backup/<name>/restore', methods=['POST'])
@admin_required
def restore_backup(name):
    """Restore a backup over the current data folder.

    The current data folder is automatically snapshotted first, so a wrong
    restore is recoverable from ``pre_restore_*.zip``.
    """
    ext = get_extension()
    settings = ext.settings
    path = _resolve_backup(settings, name)
    if not path:
        return jsonify({'error': '备份文件不存在'}), 404

    backup_dir = _backup_dir(settings)
    pre = os.path.join(backup_dir,
                       f"pre_restore_{time.strftime('%Y%m%d_%H%M%S')}.zip")
    try:
        _zip_data(settings, pre)
    except OSError as exc:
        return jsonify({'error': f'恢复前的自动备份失败：{exc}'}), 500

    root = os.path.abspath(settings.data_folder)
    restored = 0
    try:
        with zipfile.ZipFile(path, 'r') as zf:
            for n in zf.namelist():
                if n.endswith('/') or n.startswith('backups/'):
                    continue
                norm = n.replace('\\', '/')
                target = os.path.abspath(os.path.join(root, norm))
                if not target.startswith(root + os.sep):
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(n) as src, open(target, 'wb') as dst:
                    shutil.copyfileobj(src, dst)
                restored += 1
    except (OSError, zipfile.BadZipFile) as exc:
        return jsonify({'error': f'恢复失败：{exc}'}), 500
    return jsonify({
        'success': True,
        'restored': restored,
        'snapshot': os.path.basename(pre),
        'message': f'已恢复 {restored} 个文件；恢复前的数据已自动备份为 '
                   f'pre_restore_{os.path.basename(pre)}，如不满意可再恢复它。',
    })
