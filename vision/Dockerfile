# Layanan vision (deteksi kucing, YOLO11n ONNX). Lihat vision/README.md.
#
# Tahap 1: export model ke ONNX. torch/ultralytics hanya ada di tahap ini,
# image akhir cuma onnxruntime + opencv (~400 MB, bukan ~2 GB).
FROM python:3.12-slim AS model
RUN pip install --no-cache-dir torch==2.7.1 torchvision==0.22.1 --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir ultralytics==8.3.253 onnx==1.18.0 \
 && apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*
WORKDIR /export
RUN python -c "from ultralytics import YOLO; YOLO('yolo11n.pt').export(format='onnx', imgsz=640, opset=12, simplify=False, dynamic=False)"

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 vision && mkdir -p /data/crops && chown vision /data/crops
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --from=model /export/yolo11n.onnx /models/yolo11n.onnx
COPY app ./app
USER vision
ENV PYTHONUNBUFFERED=1
CMD ["python", "-m", "app.main"]
