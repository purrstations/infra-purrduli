import numpy as np

from app.detect import COCO_CAT, Box, crop_box, letterbox_params, nms, postprocess


def make_output(dets, n=8400, classes=80):
    """dets: list of (cx, cy, w, h, cls, score) di ruang letterbox 640."""
    out = np.zeros((1, 4 + classes, n), dtype=np.float32)
    for i, (cx, cy, w, h, cls, score) in enumerate(dets):
        out[0, 0:4, i] = [cx, cy, w, h]
        out[0, 4 + cls, i] = score
    return out


def test_letterbox_params_4_3():
    lb = letterbox_params(1280, 960, 640)
    assert lb.ratio == 0.5
    assert lb.pad_x == 0 and lb.pad_y == 80


def test_only_cats_above_threshold_are_kept():
    out = make_output([
        (320, 320, 100, 100, COCO_CAT, 0.9),
        (100, 200, 50, 50, 16, 0.95),      # anjing: diabaikan
        (500, 300, 60, 60, COCO_CAT, 0.2),  # skor rendah
    ])
    boxes = postprocess(out, letterbox_params(1280, 960), 1280, 960, conf_thr=0.45)
    assert len(boxes) == 1
    b = boxes[0]
    # (320-50)/0.5 = 540 ; y: (270-80)/0.5 = 380
    assert round(b.x1) == 540 and round(b.y1) == 380
    assert round(b.x2) == 740 and round(b.y2) == 580


def test_nms_merges_overlapping_boxes_but_keeps_two_cats():
    out = make_output([
        (200, 300, 100, 100, COCO_CAT, 0.9),
        (205, 302, 100, 100, COCO_CAT, 0.8),  # duplikat kucing pertama
        (450, 300, 100, 100, COCO_CAT, 0.7),  # kucing kedua
    ])
    boxes = postprocess(out, letterbox_params(1280, 960), 1280, 960)
    assert len(boxes) == 2
    assert boxes[0].conf > boxes[1].conf


def test_boxes_are_clamped_to_frame():
    out = make_output([(5, 85, 40, 40, COCO_CAT, 0.9)])
    b = postprocess(out, letterbox_params(1280, 960), 1280, 960)[0]
    assert b.x1 == 0 and b.y1 == 0


def test_nms_empty_and_single():
    assert nms(np.zeros((1, 4)), np.array([0.5]), 0.5) == [0]


def test_crop_box_adds_margin_within_frame():
    x1, y1, x2, y2 = crop_box(Box(10, 10, 110, 110, 0.9), 120, 120, margin=0.15)
    assert (x1, y1) == (0, 0)
    assert (x2, y2) == (120, 120)
