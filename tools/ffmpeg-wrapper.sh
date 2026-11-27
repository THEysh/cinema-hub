#!/bin/sh
# Jellyfin ffmpeg 包装脚本：把「巨型探测」改成小值，治拖动卡顿。
# 详见 README「硬件转码」小节。
#
# 为什么：Jellyfin 转码固定带 -analyzeduration 200M -probesize 1G，
#   每次 seek 都要从 USB 机械盘冷读最多 1GB 探测 → 首片等 ~60 秒。
#   降到 32M 后探测量缩 32 倍，首片 ~2 秒，画质/识别无影响。
#
# 机制：linuxserver 镜像里 Jellyfin 硬编码调 /usr/lib/jellyfin-ffmpeg/ffmpeg，
#   不能靠 PATH 劫持或 EncoderAppPathDisplay（那只是 UI 显示）。entrypoint 启动
#   主程序前把原二进制改名 ffmpeg.real、本脚本放原位，Jellyfin 调的即是本脚本。

REAL=/usr/lib/jellyfin-ffmpeg/ffmpeg.real
# 探测体积（字节）。Jellyfin 默认 -analyzeduration 200M -probesize 1G 在 USB
# 机械盘上每次 seek 都要冷读最多 1GB，首片能等 60 秒。32M 是实测折中。
# 想在 SSD / 内置盘上放大（识别更稳）就在 .env 里调 JF_FFMPEG_PROBESIZE。
WANT=${JF_FFMPEG_PROBESIZE:-33554432}

if [ ! -x "$REAL" ]; then
    # 真身不在（镜像升级 / entrypoint 没跑成），退化直调原路径，别把转码搞挂
    exec /usr/lib/jellyfin-ffmpeg/ffmpeg "$@"
fi

# 用临时文件逐行存参数（参数内部不可能含换行符），据此重建位置参数。
# 这样 -filter_complex "xxx yyy" 这种带空格的单参数也能完整保真。
TMP=$(mktemp)
for a in "$@"; do
    printf '%s\n' "$a" >> "$TMP"
done

# 清空位置参数，再按文件逐行读回，跳过探测选项及其值
set --
skip=
while IFS= read -r line; do
    if [ "$skip" = 1 ]; then
        skip=        # 上一行是探测选项，这一行是它的值 → 丢
        continue
    fi
    if [ "$line" = "-analyzeduration" ] || [ "$line" = "-probesize" ]; then
        skip=1
        continue
    fi
    set -- "$@" "$line"
done < "$TMP"
rm -f "$TMP"

# 末尾补上小值（ffmpeg 同名选项后者覆盖前者）
set -- "$@" "-analyzeduration" "$WANT" "-probesize" "$WANT"

exec "$REAL" "$@"
