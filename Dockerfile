# Multi-stage production image for Cinema Hub (finder + React frontend)
FROM --platform=$BUILDPLATFORM node:22-alpine AS web-builder
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.13-alpine
WORKDIR /app

ARG APP_VERSION=2.6.0
ENV APP_VERSION=${APP_VERSION}

# ffprobe/ffmpeg：用于内嵌字幕轨探测与成人 8x8 缩略图生成
RUN apk add --no-cache ffmpeg

COPY tools/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY tools/*.py tools/sw.js tools/VERSION /app/
COPY tools/pt_sites /app/pt_sites
COPY tools/streamerlib /app/streamerlib
COPY tools/static /app/static
COPY --from=web-builder /tools/web-dist /app/web-dist

EXPOSE 8899
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8899/api/ping', timeout=3)" || exit 1
CMD ["python", "-u", "server.py"]
