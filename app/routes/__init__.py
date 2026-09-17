"""Routes package - exposes a Blueprint for easy integration."""
from flask import Blueprint

frame_extractor_bp = Blueprint('frame_extractor', __name__)

from . import main, tasks, history  # noqa: E402,F401
