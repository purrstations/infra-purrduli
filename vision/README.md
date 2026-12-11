# vision: deteksi kucing (YOLO11n)

Layanan kecil yang memastikan "ada kucing di mangkuk" dari stream feeder.

## Alur
1. Sensor IR FC-51 di mangkuk (firmware, IO27) mengirim MQTT `events/motion`.
2. Backend (`VISION_ENABLED=true`) menyalakan stream on-demand kalau belum jalan, lalu publish
   Redis `vision:watch` `{device_code, seconds, warmup_s, trigger}`. Penonton pertama juga memicu.
3. Layanan ini membaca `rtsp://mediamtx:8554/<device_code>` lewat ffmpeg (keyframe saja, ~1 fps),
   menjalankan YOLO11n (ONNX, 1 thread CPU, ~200 ms/frame) dan mencari kelas COCO `cat`.
4. Di akhir jendela: simpan maksimal 5 crop kucing (bukan frame penuh) ke volume `vision_crops`,
   lalu `POST /api/v1/internal/vision/sightings` dengan header `x-vision-token`.
5. Backend menyimpan `cat_sightings`, `devices.last_cat_seen_at`, dan emit socket `cat:detected`.

Crop berumur lebih dari `CROP_KEEP_DAYS` (default 60) dihapus otomatis. Crop ini bahan dataset
tahap 2 (mengenali kucing tertentu).

## Menyalakan di VPS
1. Isi `VISION_TOKEN` (acak, `openssl rand -hex 24`) di `.env` infra, nilainya sama dipakai backend.
2. Set `VISION_ENABLED=true` (dan sebaiknya `STREAM_ON_DEMAND=true`) di `.env` backend.
3. `docker compose up -d --build vision backend`.

Endpoint `/api/v1/internal/` diblok nginx dari internet; vision memanggil backend langsung di
jaringan docker.

## Variabel
| Nama | Default | Arti |
|---|---|---|
| `VISION_TOKEN` | kosong | wajib, sama dengan backend |
| `VISION_CONF` | 0.45 | ambang keyakinan kelas kucing |
| `VISION_ROTATE` | -90 | rotasi frame sebelum YOLO (sama dengan web), 0 kalau kamera tegak |
| `VISION_CROP_KEEP_DAYS` | 60 | umur crop sebelum dihapus |
| `MAX_CONCURRENT_WATCHES` | 2 | feeder yang diamati bersamaan |

## Tes
```
pip install numpy pytest redis requests
python -m pytest -q tests
```

## Lisensi model
Bobot YOLO11 dan paket `ultralytics` berlisensi AGPL-3.0. Untuk layanan yang dipakai publik,
perlu keputusan: buka kode layanan ini (repo infra sudah publik), beli Ultralytics Enterprise
License, atau ganti ke model berlisensi longgar (mis. RT-DETR / YOLOX Apache-2.0).
