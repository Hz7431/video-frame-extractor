"""Concentration helpers for concentration-gradient figures.

The concentration of a video is normally encoded in its file name
(``7.5.mp4`` / ``06b74004_8.mp4`` -> 7.5 / 8).  ``parse_concentration``
extracts the LAST number in the stem so ids that contain digits
(``06b74004_8``) do not shadow the real value; the UI always lets the
user override the parsed value, and the override is persisted on the task
record.
"""
import os
import re
from typing import Optional

_NUMBER_RE = re.compile(r'\d+(?:\.\d+)?')


def parse_concentration(name: str) -> Optional[float]:
    """Return the trailing number of a file name as a concentration.

    ``None`` when the name carries no number at all.  Never raises.
    """
    if not isinstance(name, str) or not name.strip():
        return None
    stem = os.path.splitext(os.path.basename(name.strip()))[0]
    found = _NUMBER_RE.findall(stem)
    if not found:
        return None
    try:
        value = float(found[-1])
    except ValueError:
        return None
    if value != value or value in (float('inf'), float('-inf')):
        return None
    return value


def normalize_concentration(value) -> Optional[float]:
    """Coerce user input to a non-negative float, or ``None``.

    ``None`` clears the value; negative numbers and non-numeric input are
    rejected with ``ValueError`` so callers can answer 400.
    """
    if value is None or value == '':
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError('浓度必须是数字') from exc
    if number != number or number in (float('inf'), float('-inf')):
        raise ValueError('浓度必须是有限数字')
    if number < 0:
        raise ValueError('浓度不能为负数')
    return number


def format_concentration(value: Optional[float]) -> str:
    """Human label for a concentration (``7.5`` -> ``'7.5'``, ``8.0`` -> ``'8'``)."""
    if value is None:
        return ''
    try:
        return f'{float(value):g}'
    except (TypeError, ValueError):
        return ''
