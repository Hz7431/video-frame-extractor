"""Routes package - exposes a Blueprint for easy integration."""
from flask import Blueprint

# ``../templates`` keeps the blueprint self-contained when a host app is
# created with its own (unrelated) template folder.
frame_extractor_bp = Blueprint('frame_extractor', __name__,
                               template_folder='../templates')

from . import auth  # noqa: E402,F401  (registers the blueprint-wide auth hook)
from . import (main, tasks, history, models, detect, accel, backup,  # noqa: E402,F401
               compress, gradient)
