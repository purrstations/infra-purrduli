"""Deteksi kucing dengan YOLO (ONNX, output format YOLOv8/YOLO11: [1, 4+80, N]).

Fungsi di sini murni numpy (tanpa model) supaya bisa dites tanpa onnxruntime:
letterbox, postprocess (filter kelas kucing + NMS), dan kotak crop.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

COCO_CAT = 15  # indeks kelas "cat" di COCO 80 kelas


@dataclass(frozen=True)
class Box:
    x1: float
    y1: float
    x2: float
    y2: float
    conf: float

    @property
    def area(self) -> float:
        return max(0.0, self.x2 - self.x1) * max(0.0, self.y2 - self.y1)


@dataclass(frozen=True)
class Letterbox:
    ratio: float
    pad_x: float
    pad_y: float


def letterbox_params(width: int, height: int, size: int = 640) -> Letterbox:
    ratio = min(size / width, size / height)
    new_w, new_h = round(width * ratio), round(height * ratio)
    return Letterbox(ratio=ratio, pad_x=(size - new_w) / 2, pad_y=(size - new_h) / 2)


def letterbox(img: np.ndarray, size: int = 640) -> tuple[np.ndarray, Letterbox]:
    """BGR HxWx3 -> tensor float32 1x3xSxS (RGB, 0..1) + parameter untuk balik ke koordinat asli."""
    import cv2  # impor lambat: tes postprocess tidak butuh opencv

    h, w = img.shape[:2]
    lb = letterbox_params(w, h, size)
    new_w, new_h = round(w * lb.ratio), round(h * lb.ratio)
    resized = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    top, left = int(round(lb.pad_y - 0.1)), int(round(lb.pad_x - 0.1))
    canvas[top : top + new_h, left : left + new_w] = resized
    tensor = canvas[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0
    return np.ascontiguousarray(tensor), lb


def _iou(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    x1 = np.maximum(a[0], b[:, 0])
    y1 = np.maximum(a[1], b[:, 1])
    x2 = np.minimum(a[2], b[:, 2])
    y2 = np.minimum(a[3], b[:, 3])
    inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    return inter / np.maximum(area_a + area_b - inter, 1e-9)


def nms(boxes: np.ndarray, scores: np.ndarray, iou_thr: float) -> list[int]:
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        ious = _iou(boxes[i], boxes[order[1:]])
        order = order[1:][ious < iou_thr]
    return keep


def postprocess(
    output: np.ndarray,
    lb: Letterbox,
    width: int,
    height: int,
    conf_thr: float = 0.45,
    iou_thr: float = 0.5,
    cls: int = COCO_CAT,
) -> list[Box]:
    """output [1, 4+C, N] (cx, cy, w, h di ruang letterbox, lalu skor per kelas)."""
    pred = output[0].T  # N x (4+C)
    scores = pred[:, 4 + cls]
    mask = scores >= conf_thr
    if not mask.any():
        return []
    pred, scores = pred[mask], scores[mask]
    cx, cy, bw, bh = pred[:, 0], pred[:, 1], pred[:, 2], pred[:, 3]
    xyxy = np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], axis=1)
    keep = nms(xyxy, scores, iou_thr)
    out: list[Box] = []
    for i in keep:
        x1, y1, x2, y2 = xyxy[i]
        x1 = float(np.clip((x1 - lb.pad_x) / lb.ratio, 0, width))
        x2 = float(np.clip((x2 - lb.pad_x) / lb.ratio, 0, width))
        y1 = float(np.clip((y1 - lb.pad_y) / lb.ratio, 0, height))
        y2 = float(np.clip((y2 - lb.pad_y) / lb.ratio, 0, height))
        if x2 - x1 < 2 or y2 - y1 < 2:
            continue
        out.append(Box(x1, y1, x2, y2, float(scores[i])))
    return out


def crop_box(box: Box, width: int, height: int, margin: float = 0.15) -> tuple[int, int, int, int]:
    """Kotak crop (dengan margin) yang dijepit ke batas frame: (x1, y1, x2, y2) int."""
    mw, mh = (box.x2 - box.x1) * margin, (box.y2 - box.y1) * margin
    return (
        int(max(0, box.x1 - mw)),
        int(max(0, box.y1 - mh)),
        int(min(width, box.x2 + mw)),
        int(min(height, box.y2 + mh)),
    )


class CatDetector:
    """Pembungkus onnxruntime. Satu thread intra-op supaya tidak merebut CPU VPS."""

    def __init__(self, model_path: str, conf_thr: float = 0.45, threads: int = 1):
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(model_path, opts, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        self.size = int(self.session.get_inputs()[0].shape[2])
        self.conf_thr = conf_thr

    def detect(self, frame: np.ndarray) -> list[Box]:
        h, w = frame.shape[:2]
        tensor, lb = letterbox(frame, self.size)
        output = self.session.run(None, {self.input_name: tensor})[0]
        return postprocess(output, lb, w, h, self.conf_thr)
