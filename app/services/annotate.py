"""Annotation drawing shared by the batch pipeline and online detect tools."""
from typing import Optional, Sequence

import cv2

from .cuvette_detector import Detection

#: Distinct BGR colours for annotation boxes, cycled by class order.
ANNOTATE_COLORS = (
    (0, 0, 255),      # red
    (255, 128, 0),    # orange
    (0, 255, 0),      # green
    (255, 0, 255),    # magenta
    (0, 255, 255),    # yellow
    (255, 255, 0),    # cyan
    (128, 0, 255),    # purple
    (0, 128, 255),    # sky
)


def draw_detections(bgr, detections: Sequence[Detection],
                    classes: Optional[Sequence[str]] = None,
                    line: int = 3, font_scale: float = 0.8) -> "cv2.Mat":
    """Copy the image and draw every detection's box + label.

    ``classes`` limits drawing to those class names (empty/None draws all).
    Colours are assigned per class name, stable across frames.
    """
    allowed = set(classes) if classes else None
    order = {c: i for i, c in enumerate(dict.fromkeys(
        [d.class_name for d in detections] + list(allowed or [])))}
    canvas = bgr.copy()
    for d in detections:
        if allowed is not None and d.class_name not in allowed:
            continue
        color = ANNOTATE_COLORS[order.get(d.class_name, 0)
                                % len(ANNOTATE_COLORS)]
        bx1, by1, bx2, by2 = (int(round(v)) for v in d.box)
        cv2.rectangle(canvas, (bx1, by1), (bx2, by2), color, line)
        cv2.putText(canvas, f'{d.class_name} {d.conf:.2f}',
                    (bx1, max(0, by1 - 8)),
                    cv2.FONT_HERSHEY_SIMPLEX, font_scale, color, 2,
                    cv2.LINE_AA)
    return canvas
