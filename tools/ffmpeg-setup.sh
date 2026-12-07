#!/bin/sh
# Jellyfin 启动前置：
# 1) 同步宿主机 /config/fonts 里的中文字体到系统字体目录，解决服务端烧录中文字幕变框框（□□□）；
# 2) 把 ffmpeg 换成包装脚本（降探测体积，治拖动卡顿）。
# 由 entrypoint 在 `exec /init` 之前调用，必须幂等（容器可能重启）。

if [ -d /config/fonts ]; then
    mkdir -p /usr/share/fonts/truetype/zh
    for f in /config/fonts/*.ttf /config/fonts/*.ttc /config/fonts/*.otf; do
        [ -f "$f" ] || continue
        ln -sf "$f" "/usr/share/fonts/truetype/zh/$(basename "$f")"
    done
    command -v fc-cache >/dev/null 2>&1 && fc-cache -f >/dev/null 2>&1 || true
    echo "[ffmpeg-setup] 已同步中文字体到 /usr/share/fonts/truetype/zh"
fi

SRC=/usr/lib/jellyfin-ffmpeg/ffmpeg
REAL=/usr/lib/jellyfin-ffmpeg/ffmpeg.real

# WRAP 的实际挂载点由 compose 决定（见 docker-compose.yml 的挂载）。
# 这里从环境变量读，避免硬编码；compose 会传 FFMPEG_WRAPPER 路径。
WRAP=${FFMPEG_WRAPPER:-/ffmpeg-wrapper.sh}

# 幂等：已经替换过就跳过
if [ -x "$REAL" ]; then
    echo "[ffmpeg-setup] 已替换过（$REAL 存在），跳过"
    exit 0
fi

# 包装脚本必须已挂载
if [ ! -f "$WRAP" ]; then
    echo "[ffmpeg-setup] 找不到包装脚本 $WRAP，放弃替换（保持原 ffmpeg）"
    exit 0
fi

# 改名原二进制 → 放包装脚本
if mv "$SRC" "$REAL"; then
    cp "$WRAP" "$SRC"
    chmod +x "$SRC"
    echo "[ffmpeg-setup] 已替换 $SRC → 包装脚本（REAL=$REAL）"
else
    echo "[ffmpeg-setup] 改名失败，放弃替换"
fi
