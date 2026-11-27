#!/bin/sh
# Jellyfin 启动前置：把 ffmpeg 换成包装脚本（降探测体积，治拖动卡顿）。
# 由 entrypoint 在 `exec /init` 之前调用，必须幂等（容器可能重启）。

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
