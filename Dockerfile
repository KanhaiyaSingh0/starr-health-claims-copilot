FROM node:22-alpine AS frontend-build

WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_ENV=production \
    FRONTEND_DIST_DIR=/app/frontend/dist

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install -r requirements.txt
RUN python -c "from io import BytesIO; import cv2, importlib.metadata, onnxruntime, pymupdf; from PIL import Image, ImageDraw; import rapidocr_onnxruntime.utils as rapidocr_utils; from rapidocr_onnxruntime import RapidOCR; assert importlib.metadata.version('rapidocr-onnxruntime') == '1.2.3'; assert callable(rapidocr_utils.SessionOptions); image = Image.new('RGB', (640, 120), 'white'); ImageDraw.Draw(image).text((12, 40), 'OCR BUILD CHECK 123', fill='black'); image_bytes = BytesIO(); image.save(image_bytes, format='PNG'); result, _ = RapidOCR()(image_bytes.getvalue()); assert result and any('CHECK' in str(item[1]).upper() for item in result if len(item) > 1), 'RapidOCR synthetic OCR failed; verify the locally bundled model files and OCR runtime'"
COPY backend/ ./backend/
COPY --from=frontend-build /build/frontend/dist ./frontend/dist/
COPY docker-entrypoint.sh ./
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin app \
    && chmod 755 /app/docker-entrypoint.sh

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.getenv('PORT', '8000')}/readyz\", timeout=4)"]

USER app
ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["sh", "-c", "exec uvicorn backend.app.main:app --host 0.0.0.0 --port \"${PORT:-8000}\" --workers 1 --no-access-log --proxy-headers --forwarded-allow-ips '*'"]
