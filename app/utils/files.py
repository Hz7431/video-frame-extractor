"""Small filesystem helpers shared by storage accounting and the processor."""
import os


def dir_size(path: str) -> int:
    """Total bytes of a file or directory tree; unreadable files count as 0."""
    if not path:
        return 0
    if os.path.isfile(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total
