"""
Custom exception classes for robust error handling
"""

class VideoProcessingError(Exception):
    """Base exception for video processing errors"""
    def __init__(self, message, error_code=None):
        self.message = message
        self.error_code = error_code
        super().__init__(self.message)


class VideoUploadError(VideoProcessingError):
    """Error during video upload"""
    pass


class VideoCorruptError(VideoProcessingError):
    """Video file is corrupted or unreadable"""
    pass


class FrameExtractionError(VideoProcessingError):
    """Error during frame extraction"""
    pass


class InsufficientFramesError(VideoProcessingError):
    """Not enough valid frames found"""
    pass


class TaskNotFoundError(VideoProcessingError):
    """Task ID not found"""
    pass


class FileCleanupError(VideoProcessingError):
    """Error during file cleanup"""
    pass


class TaskCancelled(Exception):
    """Internal control-flow signal raised at cancel checkpoints."""
