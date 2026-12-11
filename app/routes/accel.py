# -*- coding: utf-8 -*-
"""Acceleration status endpoint: GPU/CPU engine, device and measured speedup."""
from flask import jsonify

from ..services import accel as accel_svc
from . import frame_extractor_bp


@frame_extractor_bp.get('/api/accel')
def get_accel():
    """Return the cached acceleration info (probed once at startup)."""
    return jsonify(accel_svc.get_info())
