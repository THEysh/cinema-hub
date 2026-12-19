#!/usr/bin/env bash
set -euo pipefail

VERSION="${1:-latest}"
TAG="${VERSION#v}"
TAG="${TAG#V}"
TAG="${TAG:-latest}"

export FINDER_VERSION="$TAG"
echo "[Cinema Hub] 准备更新 finder 容器至版本: $TAG"

echo "[1/2] 拉取镜像..."
docker compose pull finder

echo "[2/2] 重建 finder 容器..."
docker compose up -d --no-deps finder

echo "[Cinema Hub] finder 已更新并重启完成！"
