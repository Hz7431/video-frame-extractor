"""Shared crop-statistics summariser.

The batch pipeline (video_processor) and the online detect / re-process
tools both collect the same aggregates; this module owns the shape of the
``crop_stats`` dict so every consumer agrees on its fields.
"""


def summarize_crop_stats(*, n_frames, n_detected_frames, n_crops,
                         class_counts, class_frames,
                         confs, area_ratios, widths, heights,
                         mode, model_name, classes):
    """Build the crop_stats dict from per-frame aggregates."""
    stats = {
        'frames_processed': n_frames,
        'frames_detected': n_detected_frames,
        'frames_missed': n_frames - n_detected_frames,
        'detection_rate': round(n_detected_frames / n_frames, 4)
        if n_frames else 0.0,
        'total_crops': n_crops,
        'avg_crops_per_frame': round(n_crops / n_frames, 3)
        if n_frames else 0.0,
        'per_class': {
            c: {'count': int(class_counts.get(c, 0)),
                'frames': int(class_frames.get(c, 0))}
            for c in classes
        },
    }
    if confs:
        stats['conf'] = {
            'min': round(min(confs), 3),
            'max': round(max(confs), 3),
            'mean': round(sum(confs) / len(confs), 3),
        }
        stats['box_area_ratio'] = {
            'min': round(min(area_ratios), 4),
            'max': round(max(area_ratios), 4),
            'mean': round(sum(area_ratios) / len(area_ratios), 4),
        }
        stats['box_size_px'] = {
            'mean_w': round(sum(widths) / len(widths), 1),
            'mean_h': round(sum(heights) / len(heights), 1),
            'min_w': min(widths), 'max_w': max(widths),
            'min_h': min(heights), 'max_h': max(heights),
        }
    stats['mode'] = mode
    stats['model'] = model_name
    stats['classes'] = list(classes)
    return stats
