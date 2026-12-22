# 影视助手（Cinema Hub）镜像：在 python:3.13-alpine 基础上装第三方依赖（tortitle）。
# 用 Dockerfile 而非裸 image + 运行时 pip install，保证重启容器后依赖不丢。
FROM python:3.13-alpine

WORKDIR /app

ARG APP_VERSION=2.5.5
ENV APP_VERSION=${APP_VERSION}

# ffprobe：用于本地探测视频内嵌字幕轨（语言 + 标题），不再依赖 Jellyfin 索引延迟。
# 只装 ffmpeg 包（含 ffprobe），不装 ffmpeg-dev（编解码库）——alpine 包约 +90 MB。
RUN apk add --no-cache ffmpeg

# 先装依赖（利用 Docker 层缓存：requirements 不变就不重装）
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# server.py / index.html / organizer.py 通过 compose 的 ./tools:/app:ro 挂载进来，
# 不 COPY 进镜像，保持热更新（改代码后 restart 即可，无需 rebuild）。

CMD ["python", "-u", "server.py"]
