"""
Server startup helpers: PORT parsing and free-port search.

Used by ``run.py`` so a double-clicked frozen exe never dies with
"Address already in use" just because port 5000 happens to be taken.
"""
import socket
from typing import Optional


def parse_port(value: Optional[str], default: int = 5000) -> int:
    """Parse a PORT-like env value; fall back to default on junk."""
    try:
        port = int(value)
    except (TypeError, ValueError):
        return default
    if 1 <= port <= 65535:
        return port
    return default


def _port_available(port: int, host: str = '127.0.0.1') -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def resolve_server_port(preferred: int = 5000, max_tries: int = 10) -> int:
    """
    Return a bindable port at or after ``preferred``.

    Scans ``preferred .. preferred + max_tries - 1``; if every one of
    them is occupied, returns an OS-assigned ephemeral port instead of
    raising.
    """
    if not 1 <= preferred <= 65535:
        preferred = 5000
    for port in range(preferred, min(preferred + max_tries, 65536)):
        if _port_available(port):
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]
