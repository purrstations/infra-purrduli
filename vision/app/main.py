"""Layanan vision: amati stream feeder sebentar dan laporkan kucing yang terlihat.

Alur:
  backend publish Redis "vision:watch" {device_code, seconds, warmup_s, trigger}
  -> baca keyframe RTSP mediamtx lewat ffmpeg (-skip_frame nokey: decode murah, ~1 fps)
  -> YOLO (ONNX, CPU 1 thread) cari kelas "cat"
  -> akhir jendela: simpan beberapa crop kucing (bahan dataset tahap 2), POST ke backend.
Hanya crop kucing yang disimpan, bukan frame penuh (orang bisa ikut terekam).
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import redis
import requests

from .detect import Box, CatDetector, crop_box

log = logging.getLogger("vision")

REDIS_URL = os.environ.get("REDIS_URL", "redis://redis:6379")
CHANNEL = os.environ.get("VISION_CHANNEL", "vision:watch")
BACKEND_URL = os.environ.get("BACKEND_URL", "http://backend:4000/api/v1")
VISION_TOKEN = os.environ.get("VISION_TOKEN", "")
RTSP_BASE = os.environ.get("RTSP_BASE", "rtsp://mediamtx:8554")
MODEL_PATH = os.environ.get("MODEL_PATH", "/models/yolo11n.onnx")
CONF = float(os.environ.get("VISION_CONF", "0.45"))
CROPS_DIR = Path(os.environ.get("CROPS_DIR", "/data/crops"))
CROP_KEEP_DAYS = int(os.environ.get("CROP_KEEP_DAYS", "60"))
MAX_CROPS = int(os.environ.get("MAX_CROPS_PER_WINDOW", "5"))
MAX_WATCHES = int(os.environ.get("MAX_CONCURRENT_WATCHES", "2"))
FRAME_W, FRAME_H = 1280, 960  # OV5647 firmware (4:3); ffmpeg menskalakan ke ukuran ini
# Kamera produksi terpasang miring; web memutar -90 derajat (CSS). Vision memutar dengan
# cara yang sama supaya YOLO dan crop dataset melihat gambar tegak. 0 kalau kamera tegak.
ROTATE = int(os.environ.get("VISION_ROTATE", "-90"))
MIN_INTERVAL_S = 1.0          # maksimal 1 inferensi per detik per feeder

DEVICE_RE = re.compile(r"^feeder-[0-9]+$")


def frame_filter(rotate: int, width: int = FRAME_W, height: int = FRAME_H) -> tuple[str, int, int]:
    """Filter ffmpeg (-vf) + ukuran frame keluaran untuk rotasi tampilan (derajat, searah CSS)."""
    rot = rotate % 360
    scale = f"scale={width}:{height}"
    if rot == 270:  # -90: berlawanan arah jarum jam
        return f"{scale},transpose=2", height, width
    if rot == 90:
        return f"{scale},transpose=1", height, width
    if rot == 180:
        return f"{scale},hflip,vflip", width, height
    return scale, width, height


@dataclass
class WindowResult:
    first_at: datetime | None = None
    max_count: int = 0
    max_conf: float = 0.0
    crops: list[tuple[float, float, np.ndarray]] = field(default_factory=list)  # (conf, t, img)

    def add(self, frame: np.ndarray, boxes: list[Box], t: float) -> None:
        if not boxes:
            return
        if self.first_at is None:
            self.first_at = datetime.now(timezone.utc)
        self.max_count = max(self.max_count, len(boxes))
        self.max_conf = max(self.max_conf, max(b.conf for b in boxes))
        # Simpan crop terbaik, berjarak >= 3 dtk supaya tidak 5 crop yang identik.
        if any(abs(t - ct) < 3 for _, ct, _ in self.crops):
            return
        best = max(boxes, key=lambda b: b.conf)
        x1, y1, x2, y2 = crop_box(best, frame.shape[1], frame.shape[0])
        self.crops.append((best.conf, t, frame[y1:y2, x1:x2].copy()))
        self.crops.sort(key=lambda c: c[0], reverse=True)
        del self.crops[MAX_CROPS:]


class Watcher:
    def __init__(self, detector: CatDetector):
        self.detector = detector
        self.lock = threading.Lock()
        self.active: dict[str, float] = {}  # device_code -> deadline (monotonic)
        self.infer_lock = threading.Lock()   # satu inferensi sekaligus (CPU VPS terbatas)

    def request(self, msg: dict) -> None:
        code = str(msg.get("device_code", ""))
        if not DEVICE_RE.match(code):
            log.warning("permintaan diabaikan: device_code tidak valid")
            return
        seconds = int(min(max(int(msg.get("seconds", 45)), 10), 300))
        warmup = int(min(max(int(msg.get("warmup_s", 25)), 0), 60))
        trigger = "viewer" if msg.get("trigger") == "viewer" else "motion"
        with self.lock:
            if code in self.active:
                # Sudah diamati: cukup perpanjang.
                self.active[code] = max(self.active[code], time.monotonic() + warmup + seconds)
                return
            if len(self.active) >= MAX_WATCHES:
                log.info("lewati %s: %d pengamatan sedang jalan", code, len(self.active))
                return
            self.active[code] = time.monotonic() + warmup + seconds
        threading.Thread(target=self._watch, args=(code, seconds, trigger), daemon=True).start()

    def _deadline(self, code: str) -> float:
        with self.lock:
            return self.active.get(code, 0.0)

    def _watch(self, code: str, seconds: int, trigger: str) -> None:
        result = WindowResult()
        try:
            self._read_frames(code, seconds, result)
        except Exception:  # noqa: BLE001 — jangan matikan layanan karena satu feeder
            log.exception("pengamatan %s gagal", code)
        finally:
            with self.lock:
                self.active.pop(code, None)
        if result.max_count > 0:
            self._report(code, trigger, result)
        else:
            log.info("%s: tidak ada kucing terlihat", code)

    def _read_frames(self, code: str, seconds: int, result: WindowResult) -> None:
        url = f"{RTSP_BASE}/{code}"
        vf, out_w, out_h = frame_filter(ROTATE)
        frame_bytes = out_w * out_h * 3
        window_end: float | None = None
        last_infer = 0.0
        while time.monotonic() < self._deadline(code):
            proc = subprocess.Popen(
                [
                    "ffmpeg", "-nostdin", "-loglevel", "error",
                    "-rtsp_transport", "tcp", "-skip_frame", "nokey",
                    "-i", url,
                    "-vf", vf, "-fps_mode", "vfr",
                    "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            try:
                assert proc.stdout is not None
                while True:
                    now = time.monotonic()
                    if now >= self._deadline(code) or (window_end is not None and now >= window_end):
                        return
                    buf = proc.stdout.read(frame_bytes)
                    if len(buf) < frame_bytes:
                        break  # stream belum ada / putus: coba lagi selama masih dalam deadline
                    if window_end is None:
                        # Frame pertama: jendela pengamatan mulai dihitung dari sini.
                        window_end = time.monotonic() + seconds
                        log.info("%s: stream terbaca, amati %ds", code, seconds)
                    if now - last_infer < MIN_INTERVAL_S:
                        continue
                    last_infer = now
                    frame = np.frombuffer(buf, dtype=np.uint8).reshape(out_h, out_w, 3)
                    with self.infer_lock:
                        boxes = self.detector.detect(frame)
                    result.add(frame, boxes, now)
            finally:
                proc.kill()
                proc.wait(timeout=5)
            time.sleep(3)

    def _report(self, code: str, trigger: str, result: WindowResult) -> None:
        import cv2

        at = result.first_at or datetime.now(timezone.utc)
        day_dir = CROPS_DIR / code / at.strftime("%Y-%m-%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        rel_paths: list[str] = []
        for i, (conf, _, img) in enumerate(result.crops):
            name = f"{at.strftime('%H%M%S')}_{i}_{int(conf * 100)}.jpg"
            cv2.imwrite(str(day_dir / name), img, [cv2.IMWRITE_JPEG_QUALITY, 88])
            rel_paths.append(f"{code}/{at.strftime('%Y-%m-%d')}/{name}")
        body = {
            "device_code": code,
            "detected_at": at.isoformat().replace("+00:00", "Z"),
            "cat_count": result.max_count,
            "confidence": round(result.max_conf, 3),
            "trigger": trigger,
            "crops": rel_paths,
        }
        try:
            r = requests.post(
                f"{BACKEND_URL}/internal/vision/sightings",
                json=body,
                headers={"x-vision-token": VISION_TOKEN},
                timeout=10,
            )
            log.info("%s: %d kucing (conf %.2f) -> backend %s", code, result.max_count, result.max_conf, r.status_code)
        except requests.RequestException:
            log.exception("gagal kirim hasil %s", code)


def cleanup_crops(root: Path, keep_days: int, now: datetime | None = None) -> int:
    """Hapus folder hari (<feeder>/<YYYY-MM-DD>) yang lebih tua dari keep_days."""
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=keep_days)).date()
    removed = 0
    if not root.exists():
        return 0
    for feeder in root.iterdir():
        if not feeder.is_dir():
            continue
        for day in feeder.iterdir():
            try:
                d = datetime.strptime(day.name, "%Y-%m-%d").date()
            except ValueError:
                continue
            if d < cutoff:
                shutil.rmtree(day, ignore_errors=True)
                removed += 1
    return removed


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if not VISION_TOKEN:
        log.warning("VISION_TOKEN kosong: backend akan menolak hasil deteksi")
    detector = CatDetector(MODEL_PATH, CONF)
    watcher = Watcher(detector)
    r = redis.Redis.from_url(REDIS_URL)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())

    def janitor() -> None:
        while not stop.wait(6 * 3600):
            n = cleanup_crops(CROPS_DIR, CROP_KEEP_DAYS)
            if n:
                log.info("hapus %d folder crop lama", n)

    threading.Thread(target=janitor, daemon=True).start()
    log.info("vision siap: model=%s conf=%.2f channel=%s", MODEL_PATH, CONF, CHANNEL)

    while not stop.is_set():
        try:
            pubsub = r.pubsub(ignore_subscribe_messages=True)
            pubsub.subscribe(CHANNEL)
            for msg in pubsub.listen():
                if stop.is_set():
                    break
                try:
                    watcher.request(json.loads(msg["data"]))
                except (ValueError, TypeError):
                    log.warning("pesan vision:watch tidak valid")
        except redis.RedisError:
            log.exception("redis terputus, coba lagi 5 dtk")
            time.sleep(5)


if __name__ == "__main__":
    main()
