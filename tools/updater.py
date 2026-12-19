#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Cinema Hub (finder) 版本检测与手动更新模块。

职责：
  1. 统一读取当前运行版本（APP_VERSION 环境变量 > tools/VERSION > 默认 "2.2.0"）；
  2. 通过 GitHub Releases API（无 Release 时回落 Tags API）检测新版本，内存缓存防限流；
  3. 当容器挂载了 /var/run/docker.sock 时，支持在 Web 端一键拉取最新 GHCR 镜像并
     通过短命 helper 容器安全替换重建 finder（失败自动回滚旧容器）；
  4. 未挂载 docker.sock 时，返回清晰的宿主机更新命令（支持配合 update-finder.ps1 / .sh）。
"""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

DEFAULT_VERSION = "2.2.1"
GITHUB_REPO = (os.environ.get("FINDER_GITHUB_REPO") or "THEysh/cinema-hub").strip()
IMAGE_REPO = (os.environ.get("FINDER_IMAGE") or f"ghcr.io/{GITHUB_REPO.lower()}").strip()
DOCKER_SOCK = (os.environ.get("DOCKER_SOCK") or "/var/run/docker.sock").strip()

_CACHE_TTL_SEC = 3600.0
_LOCK = threading.RLock()
_CHECK_CACHE: Dict[str, Any] = {}
_UPDATE_JOB: Dict[str, Any] = {
    "state": "idle",       # idle | pulling | recreating | done | error
    "target_version": "",
    "message": "",
    "error": "",
    "started_at": 0,
    "updated_at": 0,
}

_SEMVER_RE = re.compile(r"^\s*v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$")


def current_version() -> str:
    """获取当前运行版本号：APP_VERSION 环境变量 > tools/VERSION 文件 > DEFAULT_VERSION。"""
    env_v = (os.environ.get("APP_VERSION") or "").strip().lstrip("vV")
    if env_v:
        return env_v
    vf = Path(__file__).resolve().parent / "VERSION"
    try:
        txt = vf.read_text(encoding="utf-8").strip().lstrip("vV")
        if txt:
            return txt
    except OSError:
        pass
    return DEFAULT_VERSION


def parse_semver(ver: str) -> Optional[Tuple[int, int, int]]:
    m = _SEMVER_RE.match(str(ver or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def is_newer(latest: str, current: str) -> bool:
    """严格 SemVer 比较：仅当 latest > current 时返回 True。"""
    lv = parse_semver(latest)
    cv = parse_semver(current)
    if lv is None or cv is None:
        return False
    return lv > cv


def docker_sock_available() -> bool:
    """检测容器内是否挂载了可访问的 Docker Engine Unix Socket。"""
    if os.name == "nt":
        return False
    try:
        return os.path.exists(DOCKER_SOCK) and os.access(DOCKER_SOCK, os.R_OK | os.W_OK)
    except OSError:
        return False


def _manual_update_cmd(target_version: str = "") -> str:
    tag = (target_version or "latest").strip().lstrip("vV")
    if tag and tag != "latest":
        return f"FINDER_VERSION={tag} docker compose pull finder && FINDER_VERSION={tag} docker compose up -d --no-deps finder"
    return "docker compose pull finder && docker compose up -d --no-deps finder"


def _github_get_json(url: str, timeout: float = 10.0) -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"CinemaHub/{current_version()}",
    }
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    proxy = (os.environ.get("TMDB_PROXY") or os.environ.get("SUBTITLE_PROXY") or "").strip()
    handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else [urllib.request.ProxyHandler({})]
    opener = urllib.request.build_opener(*handlers)
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _fetch_latest_from_github(repo: str) -> Dict[str, Any]:
    """优先读 GitHub Releases latest；若仓库尚未创建 Release 则回落到 Tags 列表。"""
    rel_url = f"https://api.github.com/repos/{repo}/releases/latest"
    try:
        data = _github_get_json(rel_url)
        if isinstance(data, dict) and data.get("tag_name"):
            tag = str(data["tag_name"]).strip()
            return {
                "latest_version": tag.lstrip("vV"),
                "latest_tag": tag,
                "release_name": str(data.get("name") or tag),
                "release_notes": str(data.get("body") or "").strip(),
                "release_url": str(data.get("html_url") or f"https://github.com/{repo}/releases/tag/{tag}"),
                "published_at": str(data.get("published_at") or ""),
                "source": "release",
            }
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise

    tags_url = f"https://api.github.com/repos/{repo}/tags?per_page=20"
    tags = _github_get_json(tags_url)
    best_tag = ""
    best_sv: Optional[Tuple[int, int, int]] = None
    if isinstance(tags, list):
        for t in tags:
            name = str((t or {}).get("name") or "").strip()
            sv = parse_semver(name)
            if sv is not None and (best_sv is None or sv > best_sv):
                best_sv = sv
                best_tag = name
    if not best_tag:
        return {
            "latest_version": current_version(),
            "latest_tag": f"v{current_version()}",
            "release_name": "",
            "release_notes": "",
            "release_url": f"https://github.com/{repo}/releases",
            "published_at": "",
            "source": "none",
        }
    return {
        "latest_version": best_tag.lstrip("vV"),
        "latest_tag": best_tag,
        "release_name": best_tag,
        "release_notes": "",
        "release_url": f"https://github.com/{repo}/releases/tag/{best_tag}",
        "published_at": "",
        "source": "tag",
    }


def version_info(check_if_stale: bool = False) -> Dict[str, Any]:
    """返回当前版本与最近一次更新检测摘要（不主动阻塞发网，除非 check_if_stale=True）。"""
    cur = current_version()
    now = time.time()
    with _LOCK:
        cached = dict(_CHECK_CACHE) if _CHECK_CACHE else {}
    if check_if_stale and (not cached or now - float(cached.get("checked_at") or 0) > _CACHE_TTL_SEC):
        return check_update(force=False)
    latest = str(cached.get("latest_version") or "")
    has_upd = is_newer(latest, cur) if latest else False
    return {
        "ok": True,
        "current_version": cur,
        "latest_version": latest,
        "latest_tag": str(cached.get("latest_tag") or ""),
        "has_update": has_upd,
        "release_name": str(cached.get("release_name") or ""),
        "release_notes": str(cached.get("release_notes") or ""),
        "release_url": str(cached.get("release_url") or f"https://github.com/{GITHUB_REPO}/releases"),
        "published_at": str(cached.get("published_at") or ""),
        "source": str(cached.get("source") or ""),
        "checked_at": int(cached.get("checked_at") or 0),
        "repo": GITHUB_REPO,
        "image_repo": IMAGE_REPO,
        "can_self_update": docker_sock_available(),
        "update_cmd": _manual_update_cmd(latest if has_upd else ""),
        "job": get_update_status(),
    }


def check_update(force: bool = True, repo: Optional[str] = None) -> Dict[str, Any]:
    """查询 GitHub 最新版本并更新内存缓存。"""
    target_repo = (repo or GITHUB_REPO).strip()
    cur = current_version()
    now = time.time()
    if not force:
        with _LOCK:
            if _CHECK_CACHE and now - float(_CHECK_CACHE.get("checked_at") or 0) < _CACHE_TTL_SEC:
                return version_info(check_if_stale=False)
    try:
        info = _fetch_latest_from_github(target_repo)
        info["checked_at"] = int(now)
        with _LOCK:
            _CHECK_CACHE.clear()
            _CHECK_CACHE.update(info)
        res = version_info(check_if_stale=False)
        return res
    except Exception as exc:  # noqa: BLE001
        res = version_info(check_if_stale=False)
        res["ok"] = False
        res["error"] = f"检测 GitHub 更新失败：{type(exc).__name__}: {exc}"
        return res


def get_update_status() -> Dict[str, Any]:
    with _LOCK:
        return dict(_UPDATE_JOB)


def _set_job(state: str, message: str = "", error: str = "", target_version: Optional[str] = None) -> None:
    now = int(time.time())
    with _LOCK:
        _UPDATE_JOB["state"] = state
        _UPDATE_JOB["message"] = message
        _UPDATE_JOB["error"] = error
        if target_version is not None:
            _UPDATE_JOB["target_version"] = target_version
        if state == "pulling":
            _UPDATE_JOB["started_at"] = now
        _UPDATE_JOB["updated_at"] = now


# ---- Docker Engine Unix Socket 轻量客户端（零第三方依赖） ----

class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, sock_path: str, timeout: float = 30.0):
        super().__init__("localhost", timeout=timeout)
        self._sock_path = sock_path

    def connect(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._sock_path)
        self.sock = s


def _docker_api(method: str, path: str, body: Any = None, timeout: float = 60.0) -> Tuple[int, bytes]:
    conn = _UnixHTTPConnection(DOCKER_SOCK, timeout=timeout)
    try:
        headers = {"Host": "docker"}
        raw_body = None
        if body is not None:
            raw_body = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(raw_body))
        conn.request(method, path, body=raw_body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, data
    finally:
        conn.close()


def _detect_self_container_id() -> str:
    """优先使用容器 hostname（默认即短容器 ID），兼容常见容器名。"""
    hn = (socket.gethostname() or "").strip()
    for cand in (hn, "finder", "cinema-hub"):
        if not cand:
            continue
        code, _ = _docker_api("GET", f"/containers/{urllib.parse.quote(cand)}/json", timeout=10.0)
        if code == 200:
            return cand
    raise RuntimeError("无法在 Docker Engine 中定位当前 finder 容器")


_HELPER_SCRIPT = r"""
import http.client, json, socket, sys, time, urllib.parse

SOCK = "/var/run/docker.sock"

class UnixConn(http.client.HTTPConnection):
    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(60)
        s.connect(SOCK)
        self.sock = s

def api(method, path, body=None):
    c = UnixConn("localhost", timeout=60)
    try:
        h = {"Host": "docker"}
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
            h["Content-Length"] = str(len(raw))
        c.request(method, path, body=raw, headers=h)
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()

old_id, new_image = sys.argv[1], sys.argv[2]
time.sleep(1.5)
st, raw = api("GET", f"/containers/{urllib.parse.quote(old_id)}/json")
if st != 200:
    sys.exit(f"inspect failed: {st}")
info = json.loads(raw.decode("utf-8", "replace"))
name = (info.get("Name") or "").lstrip("/") or "finder"
rollback_name = f"{name}-rollback-{int(time.time())}"

cfg = dict(info.get("Config") or {})
cfg["Image"] = new_image
cfg.pop("Hostname", None)
host_cfg = dict(info.get("HostConfig") or {})
nets = ((info.get("NetworkSettings") or {}).get("Networks") or {})
net_cfg = {"EndpointsConfig": {}}
for nname, ndata in nets.items():
    ep = {}
    if isinstance(ndata, dict) and ndata.get("Aliases"):
        ep["Aliases"] = [a for a in ndata["Aliases"] if a != old_id[:12]]
    net_cfg["EndpointsConfig"][nname] = ep

api("POST", f"/containers/{urllib.parse.quote(old_id)}/stop?t=15")
st_ren, _ = api("POST", f"/containers/{urllib.parse.quote(old_id)}/rename?name={urllib.parse.quote(rollback_name)}")
if st_ren not in (200, 204):
    api("POST", f"/containers/{urllib.parse.quote(old_id)}/start")
    sys.exit(f"rename failed: {st_ren}")

payload = dict(cfg)
payload["HostConfig"] = host_cfg
payload["NetworkingConfig"] = net_cfg
st_cr, raw_cr = api("POST", f"/containers/create?name={urllib.parse.quote(name)}", payload)
if st_cr not in (200, 201):
    api("POST", f"/containers/{urllib.parse.quote(rollback_name)}/rename?name={urllib.parse.quote(name)}")
    api("POST", f"/containers/{urllib.parse.quote(name)}/start")
    sys.exit(f"create failed: {st_cr} {raw_cr[:200]!r}")

new_id = json.loads(raw_cr.decode("utf-8", "replace")).get("Id")
st_st, raw_st = api("POST", f"/containers/{urllib.parse.quote(new_id)}/start")
if st_st not in (200, 204):
    api("DELETE", f"/containers/{urllib.parse.quote(new_id)}?force=1")
    api("POST", f"/containers/{urllib.parse.quote(rollback_name)}/rename?name={urllib.parse.quote(name)}")
    api("POST", f"/containers/{urllib.parse.quote(name)}/start")
    sys.exit(f"start failed: {st_st} {raw_st[:200]!r}")

api("DELETE", f"/containers/{urllib.parse.quote(rollback_name)}?force=1")
""".strip()


def _run_self_update_worker(target_version: str) -> None:
    tag = (target_version or "latest").strip().lstrip("vV") or "latest"
    image_ref = f"{IMAGE_REPO}:{tag}"
    try:
        _set_job("pulling", f"正在拉取镜像 {image_ref} ...", "", target_version=tag)
        q_from = urllib.parse.quote(IMAGE_REPO, safe="")
        q_tag = urllib.parse.quote(tag, safe="")
        st, raw = _docker_api("POST", f"/images/create?fromImage={q_from}&tag={q_tag}", timeout=600.0)
        if st != 200:
            raise RuntimeError(f"拉取镜像失败（HTTP {st}）：{raw.decode('utf-8', 'replace')[:200]}")

        _set_job("recreating", "镜像拉取完成，正在安全重建 finder 容器（页面将在数秒后自动重连）...", "")
        self_id = _detect_self_container_id()

        helper_name = f"cinema-hub-updater-{int(time.time())}"
        helper_body = {
            "Image": image_ref,
            "Cmd": ["python3", "-c", _HELPER_SCRIPT, self_id, image_ref],
            "HostConfig": {
                "AutoRemove": True,
                "Binds": [f"{DOCKER_SOCK}:/var/run/docker.sock"],
            },
        }
        st_c, raw_c = _docker_api("POST", f"/containers/create?name={urllib.parse.quote(helper_name)}", helper_body, timeout=30.0)
        if st_c not in (200, 201):
            raise RuntimeError(f"创建更新辅助容器失败（HTTP {st_c}）：{raw_c.decode('utf-8', 'replace')[:200]}")
        hid = json.loads(raw_c.decode("utf-8", "replace")).get("Id")
        st_s, raw_s = _docker_api("POST", f"/containers/{urllib.parse.quote(hid)}/start", timeout=30.0)
        if st_s not in (200, 204):
            raise RuntimeError(f"启动更新辅助容器失败（HTTP {st_s}）：{raw_s.decode('utf-8', 'replace')[:200]}")
        _set_job("done", f"已触发切换至 {image_ref}，正在重启容器...", "")
    except Exception as exc:  # noqa: BLE001
        _set_job("error", "更新失败", str(exc))


def trigger_update(target_version: Optional[str] = None) -> Dict[str, Any]:
    """手动触发 finder 容器更新。"""
    ver = (target_version or "").strip().lstrip("vV")
    if not ver:
        info = version_info(check_if_stale=False)
        ver = info.get("latest_version") or "latest"

    if not docker_sock_available():
        return {
            "ok": False,
            "mode": "manual",
            "target_version": ver,
            "error": "当前容器未挂载 /var/run/docker.sock，无法在容器内直接重建自身。请叠加 compose/docker-compose.updater.yml 或在宿主机执行更新命令。",
            "update_cmd": _manual_update_cmd(ver),
        }

    with _LOCK:
        if _UPDATE_JOB.get("state") in ("pulling", "recreating"):
            return {
                "ok": True,
                "mode": "self_update",
                "already_running": True,
                "job": dict(_UPDATE_JOB),
            }
        _set_job("pulling", f"准备拉取版本 {ver} ...", "", target_version=ver)

    t = threading.Thread(
        target=_run_self_update_worker,
        args=(ver,),
        name="finder-self-update",
        daemon=True,
    )
    t.start()
    return {
        "ok": True,
        "mode": "self_update",
        "target_version": ver,
        "job": get_update_status(),
    }
