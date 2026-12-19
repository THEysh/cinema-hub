#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

echo "========================================================"
echo "  Cinema Hub 一键初始化向导 (Linux / macOS / NAS)"
echo "========================================================"
echo ""
echo "建议先安装宿主机/NAS 原生 qBittorrent 并开启 Web UI："
echo "  https://github.com/qbittorrent/qBittorrent/releases"
echo ""

read -r -p "请输入大容量数据盘路径（例如 /mnt/disk1/media，回车默认 ./data）: " DATA_DIR
DATA_DIR="${DATA_DIR:-./data}"
DATA_DIR="${DATA_DIR%/}"

echo ""
echo "请选择部署模式："
echo "  [1] 模式一：基础 (finder + streamer) + Jellyfin（3 容器，默认）"
echo "  [2] 模式二：基础轻量 (finder + streamer)（2 容器，适合已有 Jellyfin）"
read -r -p "请输入 1 或 2（回车默认 1）: " MODE
MODE="${MODE:-1}"

echo ""
echo "[1/3] 正在创建数据盘目录骨架：$DATA_DIR"
mkdir -p "$DATA_DIR/downloads" "$DATA_DIR/media/movies" "$DATA_DIR/media/tv" "$DATA_DIR/media/adult"

echo "[2/3] 正在写入 .env 配置..."
if [ ! -f .env ]; then
  cat > .env <<EOF
D1_ROOT=${DATA_DIR}
QB_URL=http://host.docker.internal:8080
TZ=Asia/Shanghai
EOF
else
  if grep -q '^D1_ROOT=' .env; then
    sed -i.bak "s|^D1_ROOT=.*|D1_ROOT=${DATA_DIR}|" .env && rm -f .env.bak
  else
    echo "D1_ROOT=${DATA_DIR}" >> .env
  fi
fi

echo "[3/3] 正在拉取最新镜像并启动容器..."
if [ "$MODE" = "2" ]; then
  docker compose -f docker-compose.lite.yml pull
  docker compose -f docker-compose.lite.yml up -d
  WEB_URL="http://<主机IP>:44881"
else
  docker compose pull
  docker compose up -d
  WEB_URL="http://<主机IP>:8899"
fi

echo ""
echo "========================================================"
echo "  Cinema Hub 已启动！"
echo "  数据盘根目录：${DATA_DIR}（downloads / media / .seed_vault 均在此盘）"
echo "  请打开浏览器访问：${WEB_URL}"
echo "  首次打开会自动弹出配置向导，点击「自动检测端口」即可对接 qB！"
echo "========================================================"
