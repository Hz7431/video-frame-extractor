"""Server startup helpers: free-port search and PORT parsing."""
import socket

from app.utils.server import parse_port, resolve_server_port


def bind(port=0):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(('127.0.0.1', port))
    s.listen(1)
    return s


def test_preferred_port_returned_when_free():
    s = bind(0)
    port = s.getsockname()[1]
    s.close()
    assert resolve_server_port(port) == port


def test_occupied_preferred_port_is_skipped():
    holder = bind(0)
    port = holder.getsockname()[1]
    try:
        got = resolve_server_port(port, max_tries=3)
        assert got != port
        probe = bind(got)
        probe.close()  # returned port must actually be bindable
    finally:
        holder.close()


def test_ephemeral_fallback_when_whole_range_occupied():
    for _ in range(30):
        s1 = bind(0)
        p = s1.getsockname()[1]
        try:
            s2 = bind(p + 1)
        except OSError:
            s1.close()
            continue
        break
    else:
        raise RuntimeError('could not find an adjacent free port pair')
    try:
        got = resolve_server_port(p, max_tries=2)
        assert got not in (p, p + 1)
    finally:
        s1.close()
        s2.close()


def test_parse_port_valid_and_invalid():
    assert parse_port('5000') == 5000
    assert parse_port('8080', default=5000) == 8080
    assert parse_port('not-a-port', default=5000) == 5000
    assert parse_port('', default=5000) == 5000
    assert parse_port(None, default=5000) == 5000
    assert parse_port('-3', default=5000) == 5000
    assert parse_port('99999999', default=5000) == 5000
