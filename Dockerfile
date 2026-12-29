# Multi-stage production image for Cinema Hub (finder + React frontend)
FROM --platform=$BUILDPLATFORM node:22-alpine AS web-builder
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.13-alpine
WORKDIR /app

# ffprobe/ffmpeg 与 Python 依赖放在最前，确保跨版本更新 100% 复用本地镜像层（仅拉 ~1~2MB 增量代码层）
RUN apk add --no-cache ffmpeg

COPY tools/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY tools/*.py tools/sw.js tools/VERSION /app/
COPY tools/routes /app/routes
COPY tools/pt_sites /app/pt_sites
COPY tools/streamerlib /app/streamerlib
COPY tools/static /app/static
COPY --from=web-builder /tools/web-dist /app/web-dist

# APP_VERSION 放在所有 COPY 之后，避免每次发版破坏前面 60MB+ 依赖层缓存
ARG APP_VERSION=2.10.10
ENV APP_VERSION=${APP_VERSION}

EXPOSE 8899
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request, urllib.error; \
try: urllib.request.urlopen('http://127.0.0.1:8899/api/ping', timeout=3); \
except urllib.error.HTTPError as e: exit(0 if e.code in (200, 401) else 1)" || exit 1
CMD ["python", "-u", "server.py"]
