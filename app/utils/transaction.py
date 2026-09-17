"""
Transaction-like file operations for atomic processing
Ensures that if any step fails, all intermediate files are cleaned up
"""
import os
import shutil
import logging
from contextlib import contextmanager
from typing import List, Callable

logger = logging.getLogger(__name__)


class FileTransaction:
    """
    Context manager for atomic file operations.
    All registered files/directories will be cleaned up if an exception occurs.
    On success, files can be committed to their final location.
    """

    def __init__(self):
        self._temp_files: List[str] = []
        self._temp_dirs: List[str] = []
        self._cleanup_handlers: List[Callable] = []
        self._committed = False

    def add_temp_file(self, filepath: str) -> str:
        """Register a temporary file for cleanup on failure"""
        self._temp_files.append(filepath)
        return filepath

    def add_temp_dir(self, dirpath: str) -> str:
        """Register a temporary directory for cleanup on failure"""
        self._temp_dirs.append(dirpath)
        return dirpath

    def add_cleanup_handler(self, handler: Callable):
        """Add a custom cleanup function"""
        self._cleanup_handlers.append(handler)

    def commit(self):
        """Mark transaction as successful - prevents cleanup"""
        self._committed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._committed:
            return False

        # Clean up on failure
        logger.warning(f"Transaction failed, cleaning up {len(self._temp_files)} files, {len(self._temp_dirs)} dirs")

        # Run custom cleanup handlers first
        for handler in reversed(self._cleanup_handlers):
            try:
                handler()
            except Exception as e:
                logger.error(f"Cleanup handler failed: {e}")

        # Clean up directories
        for dirpath in reversed(self._temp_dirs):
            try:
                if os.path.exists(dirpath):
                    shutil.rmtree(dirpath)
            except Exception as e:
                logger.error(f"Failed to remove directory {dirpath}: {e}")

        # Clean up files
        for filepath in self._temp_files:
            try:
                if os.path.exists(filepath):
                    os.remove(filepath)
            except Exception as e:
                logger.error(f"Failed to remove file {filepath}: {e}")

        return False  # Re-raise the exception


@contextmanager
def atomic_write(filepath: str, mode: str = 'w'):
    """
    Write to a file atomically using a temporary file.
    File is only created at the target path if writing completes successfully.
    """
    temp_path = filepath + '.tmp'
    try:
        with open(temp_path, mode) as f:
            yield f
        os.replace(temp_path, filepath)
    except Exception:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        raise
