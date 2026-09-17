# Services package
# NOTE: video_processor / frame_selector exports are re-added by later
# tasks (Task 8/9) once those modules no longer reference the removed
# Config class.
from .task_manager import TaskManager, TaskStatus

__all__ = ['TaskManager', 'TaskStatus']
