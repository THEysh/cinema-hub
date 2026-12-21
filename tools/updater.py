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
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_VERSION = "2.5.5"
GITHUB_REPO = (os.environ.get("FINDER_GITHUB_REPO") or "THEysh/cinema-hub").strip()
IMAGE_REPO = (os.environ.get("FINDER_IMAGE") or f"ghcr.io/{GITHUB_REPO.lower()}").strip()
GHCR_MIRRORS: Tuple[str, ...] = tuple(
    m.strip().rstrip("/")
    for m in (os.environ.get("GHCR_MIRRORS") or "ghcr.nju.edu.cn,ghcr.m.daocloud.io").split(",")
    if m.strip()
)
DOCKER_SOCK = (os.environ.get("DOCKER_SOCK") or "/var/run/docker.sock").strip()

_CACHE_TTL_SEC = 3600.0
_LOCK = threading.RLock()
_CHECK_CACHE: Dict[str, Any] = {}
_JOB_SEQ = 0
_CANCEL_EV = threading.Event()
_ACTIVE_PULL_CONN: Optional[Any] = None
_UPDATE_JOB: Dict[str, Any] = {
    "state": "idle",       # idle | pulling | recreating | done | error | cancelled
    "stage": "",           # 拉取镜像 | 解压镜像 | 重建容器 | 等待重启
    "target_version": "",
    "progress": 0,         # 0 ~ 100
    "downloaded_bytes": 0,
    "total_bytes": 0,
    "layers_done": 0,
    "layers_total": 0,
    "message": "",
    "error": "",
    "started_at": 0,
    "updated_at": 0,
}

_SEMVER_RE = re.compile(r"^\s*v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$")


def current_version() -> str:
    """获取当前运行版本号：优先读代码包内置 tools/VERSION（防止重建容器继承旧 ENV），其次 APP_VERSION。"""
    env_v = (os.environ.get("APP_VERSION") or "").strip().lstrip("vV")
    vf = Path(__file__).resolve().parent / "VERSION"
    file_v = ""
    try:
        file_v = vf.read_text(encoding="utf-8").strip().lstrip("vV")
    except OSError:
        pass
    if env_v and (not file_v or os.environ.get("APP_VERSION_OVERRIDE") == "1"):
        return env_v
    if file_v:
        return file_v
    return env_v or DEFAULT_VERSION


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
        d = dict(_UPDATE_JOB)
    if d.get("started_at") and d.get("state") in ("pulling", "recreating"):
        d["elapsed_sec"] = max(0, int(time.time()) - int(d["started_at"]))
    else:
        d["elapsed_sec"] = 0
    return d


def _set_job(
    state: str,
    message: str = "",
    error: str = "",
    target_version: Optional[str] = None,
    *,
    stage: Optional[str] = None,
    progress: Optional[int] = None,
    downloaded_bytes: Optional[int] = None,
    total_bytes: Optional[int] = None,
    layers_done: Optional[int] = None,
    layers_total: Optional[int] = None,
    job_seq: Optional[int] = None,
) -> None:
    now = int(time.time())
    with _LOCK:
        if job_seq is not None and job_seq != _JOB_SEQ:
            return
        _UPDATE_JOB["state"] = state
        _UPDATE_JOB["message"] = message
        _UPDATE_JOB["error"] = error
        if target_version is not None:
            _UPDATE_JOB["target_version"] = target_version
        if stage is not None:
            _UPDATE_JOB["stage"] = stage
        if progress is not None:
            _UPDATE_JOB["progress"] = max(0, min(100, int(progress)))
        if downloaded_bytes is not None:
            _UPDATE_JOB["downloaded_bytes"] = int(downloaded_bytes)
        if total_bytes is not None:
            _UPDATE_JOB["total_bytes"] = int(total_bytes)
        if layers_done is not None:
            _UPDATE_JOB["layers_done"] = int(layers_done)
        if layers_total is not None:
            _UPDATE_JOB["layers_total"] = int(layers_total)
        if state == "pulling" and not _UPDATE_JOB.get("started_at"):
            _UPDATE_JOB["started_at"] = now
        if state in ("idle", "done", "error", "cancelled"):
            _UPDATE_JOB["started_at"] = _UPDATE_JOB.get("started_at") or now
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
# 移除旧镜像的 APP_VERSION 环境变量，确保新容器生效新镜像自带的版本号
if isinstance(cfg.get("Env"), list):
    cfg["Env"] = [e for e in cfg["Env"] if not str(e).startswith("APP_VERSION=")]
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

# 启动后持续确认新容器稳定运行至少 3 秒（最长等 15 秒），若新镜像启动即崩溃则自动回滚旧容器
stable_ok = 0
for _ in range(15):
    time.sleep(1.0)
    st_chk, raw_chk = api("GET", f"/containers/{urllib.parse.quote(new_id)}/json")
    if st_chk != 200:
        break
    st_obj = (json.loads(raw_chk.decode("utf-8", "replace")).get("State") or {})
    if st_obj.get("Running") and not st_obj.get("Restarting"):
        stable_ok += 1
        if stable_ok >= 3:
            break
    else:
        stable_ok = 0
        if st_obj.get("Status") in ("exited", "dead"):
            break

if stable_ok < 3:
    api("DELETE", f"/containers/{urllib.parse.quote(new_id)}?force=1")
    api("POST", f"/containers/{urllib.parse.quote(rollback_name)}/rename?name={urllib.parse.quote(name)}")
    api("POST", f"/containers/{urllib.parse.quote(name)}/start")
    sys.exit("new container crashed on startup, rolled back")

api("DELETE", f"/containers/{urllib.parse.quote(rollback_name)}?force=1")
""".strip()


def _fmt_mb(n: int) -> str:
    return f"{n / (1024 * 1024):.1f} MB"


def _fmt_speed(bps: float) -> str:
    if bps <= 0:
        return ""
    if bps >= 1024 * 1024:
        return f"{bps / (1024 * 1024):.1f} MB/s"
    return f"{bps / 1024:.0f} KB/s"


class _SlowPullError(RuntimeError):
    """镜像拉取持续龟速，主动中断以切换更快的备用镜像源。"""


class _UpdateCancelled(RuntimeError):
    """用户主动取消了镜像拉取更新。"""


def _check_cancelled(job_seq: Optional[int] = None) -> None:
    if _CANCEL_EV.is_set() or (job_seq is not None and job_seq != _JOB_SEQ):
        raise _UpdateCancelled("已取消更新")


# 龟速熔断阈值：持续下载满 15 秒且窗口均速 < 150 KB/s 且剩余 > 3 MB 时触发切源
_SLOW_PULL_MIN_SEC = 15.0
_SLOW_PULL_MIN_BPS = 150 * 1024
_SLOW_PULL_MIN_REMAIN = 3 * 1024 * 1024


def _docker_pull_with_progress(
    image_repo: str,
    tag: str,
    timeout: float = 600.0,
    source_label: str = "",
    allow_slow_abort: bool = False,
    job_seq: Optional[int] = None,
) -> None:
    """流式调用 Docker Engine POST /images/create 并实时更新 _UPDATE_JOB 进度条。"""
    global _ACTIVE_PULL_CONN
    _check_cancelled(job_seq)
    q_from = urllib.parse.quote(image_repo, safe="")
    q_tag = urllib.parse.quote(tag, safe="")
    conn = _UnixHTTPConnection(DOCKER_SOCK, timeout=timeout)
    with _LOCK:
        _ACTIVE_PULL_CONN = conn
    layers: Dict[str, Dict[str, Any]] = {}
    last_emit = 0.0
    dl_start_ts = 0.0
    dl_start_bytes = 0
    prev_ts = 0.0
    prev_bytes = 0
    smooth_bps = 0.0
    src_tag = f"[{source_label}] " if source_label else ""
    try:
        conn.request("POST", f"/images/create?fromImage={q_from}&tag={q_tag}", headers={"Host": "docker"})
        resp = conn.getresponse()
        if resp.status != 200:
            raw = resp.read(512).decode("utf-8", "replace")
            raise RuntimeError(f"拉取镜像失败（HTTP {resp.status}）：{raw[:200]}")

        while True:
            _check_cancelled(job_seq)
            try:
                line = resp.readline()
            except OSError:
                _check_cancelled(job_seq)
                raise
            if not line:
                _check_cancelled(job_seq)
                break
            try:
                ev = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            if ev.get("error"):
                raise RuntimeError(str(ev["error"]))

            lid = str(ev.get("id") or "").strip()
            status = str(ev.get("status") or "").strip()
            pd = ev.get("progressDetail") if isinstance(ev.get("progressDetail"), dict) else {}
            if lid and status not in ("", "Pulling from " + image_repo):
                info = layers.setdefault(lid, {"done": False, "dl_cur": 0, "dl_tot": 0, "status": status})
                info["status"] = status
                sl = status.lower()
                if sl in ("pull complete", "already exists"):
                    info["done"] = True
                    if info["dl_tot"] > 0:
                        info["dl_cur"] = info["dl_tot"]
                elif sl == "downloading":
                    cur = int(pd.get("current") or 0)
                    tot = int(pd.get("total") or 0)
                    if tot > 0:
                        info["dl_tot"] = max(info["dl_tot"], tot)
                    if cur > 0:
                        info["dl_cur"] = max(info["dl_cur"], cur)
                elif sl == "download complete":
                    if info["dl_tot"] > 0:
                        info["dl_cur"] = info["dl_tot"]

            now = time.time()
            if now - last_emit >= 0.35:
                last_emit = now
                total_layers = len(layers)
                done_layers = sum(1 for x in layers.values() if x["done"])
                dl_cur = sum(int(x["dl_cur"]) for x in layers.values())
                dl_tot = sum(int(x["dl_tot"]) for x in layers.values())
                extracting = any("extract" in str(x["status"]).lower() for x in layers.values() if not x["done"])
                stage = "解压镜像" if extracting else "拉取镜像"

                # 计算实时速度与龟速检测
                if dl_tot > 0 and not extracting:
                    if dl_start_ts <= 0:
                        dl_start_ts = now
                        dl_start_bytes = dl_cur
                        prev_ts = now
                        prev_bytes = dl_cur
                    elif now - prev_ts >= 0.8:
                        inst_bps = max(0.0, (dl_cur - prev_bytes) / max(0.001, now - prev_ts))
                        smooth_bps = inst_bps if smooth_bps <= 0 else (smooth_bps * 0.5 + inst_bps * 0.5)
                        prev_ts = now
                        prev_bytes = dl_cur

                    if allow_slow_abort and (now - dl_start_ts) >= _SLOW_PULL_MIN_SEC:
                        avg_bps = max(0.0, (dl_cur - dl_start_bytes) / max(1.0, now - dl_start_ts))
                        remain = max(0, dl_tot - dl_cur)
                        if avg_bps < _SLOW_PULL_MIN_BPS and remain > _SLOW_PULL_MIN_REMAIN:
                            raise _SlowPullError(
                                f"{source_label or image_repo} 下载过慢（{_fmt_speed(avg_bps)}），切换更快镜像源"
                            )

                if dl_tot > 0:
                    ratio = min(1.0, dl_cur / dl_tot)
                    pct = 5 + int(ratio * 70) + (int((done_layers / max(1, total_layers)) * 10))
                elif total_layers > 0:
                    pct = 10 + int((done_layers / total_layers) * 75)
                else:
                    pct = 8
                spd_txt = f" · {_fmt_speed(smooth_bps)}" if (smooth_bps > 0 and not extracting) else ""
                msg = (
                    f"{stage} {src_tag}{_fmt_mb(dl_cur)} / {_fmt_mb(dl_tot)}{spd_txt}（{done_layers}/{total_layers} 层）"
                    if dl_tot > 0
                    else f"{stage} {src_tag}（{done_layers}/{total_layers} 层）"
                )
                _set_job(
                    "pulling",
                    msg,
                    "",
                    stage=stage,
                    progress=min(85, pct),
                    downloaded_bytes=dl_cur,
                    total_bytes=dl_tot,
                    layers_done=done_layers,
                    layers_total=total_layers,
                    job_seq=job_seq,
                )
    finally:
        with _LOCK:
            if _ACTIVE_PULL_CONN is conn:
                _ACTIVE_PULL_CONN = None
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


_TRANSIENT_PULL_HINTS = (
    "eof",
    "httpreadseeker",
    "timeout",
    "connection reset",
    "broken pipe",
    "tls handshake",
    "temporary failure",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
)


def _is_transient_pull_error(err: str) -> bool:
    low = (err or "").lower()
    return any(h in low for h in _TRANSIENT_PULL_HINTS)


def _probe_registry_rtt(host: str, timeout: float = 2.5) -> Optional[float]:
    """轻量探测容器镜像源 /v2/ 握手与响应延迟（秒）；200/401 均视为可达，不可达返回 None。"""
    url = f"https://{host}/v2/"
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "CinemaHub-Updater/2.6"})
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout):
            return time.monotonic() - t0
    except urllib.error.HTTPError as he:
        # Docker Registry v2 标准对未认证 /v2/ 返回 401 Unauthorized，代表服务完全可达
        if he.code in (200, 401, 403):
            return time.monotonic() - t0
        return None
    except Exception:  # noqa: BLE001
        return None


def _candidate_pull_repos(image_repo: str) -> List[Tuple[str, str]]:
    """生成镜像拉取候选列表：[(repo, 展示名), ...]，ghcr.io 自动追加国内加速镜像。"""
    cands: List[Tuple[str, str]] = [(image_repo, "ghcr.io 官方源")]
    if image_repo.startswith("ghcr.io/"):
        suffix = image_repo[len("ghcr.io/"):]
        for mirror in GHCR_MIRRORS:
            if mirror and mirror != "ghcr.io":
                cands.append((f"{mirror}/{suffix}", mirror))
    return cands


def _rank_pull_candidates(image_repo: str) -> List[Tuple[str, str]]:
    """根据当前网络实时并发测速排序镜像源：
    - GHCR_MIRROR_MODE=official：官方源优先
    - GHCR_MIRROR_MODE=mirror：国内加速源优先
    - 默认 auto：并发探测各源 /v2/ RTT（2.5s 超时），自动选择当前网络最快的源，其余源按延迟做备用
    """
    cands = _candidate_pull_repos(image_repo)
    if len(cands) <= 1:
        return cands
    mode = (os.environ.get("GHCR_MIRROR_MODE") or "auto").strip().lower()
    if mode == "official":
        return cands
    if mode == "mirror":
        return cands[1:] + cands[:1]

    # auto：并发测速
    rtts: Dict[str, Optional[float]] = {}
    threads: List[threading.Thread] = []

    def _probe_one(repo_str: str) -> None:
        host = repo_str.split("/", 1)[0]
        rtts[repo_str] = _probe_registry_rtt(host, timeout=2.5)

    for repo_str, _ in cands:
        t = threading.Thread(target=_probe_one, args=(repo_str,), daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join(timeout=2.8)

    # 可达源按 RTT 升序；国内环境下若官方源 RTT 仅略低于镜像或不可达，天然按实测排序；
    # 不可达源放最后保底（避免误杀走 Docker Desktop 宿主机代理的官方源）
    reachable = [(rtts[r], idx, r, lbl) for idx, (r, lbl) in enumerate(cands) if rtts.get(r) is not None]
    unreachable = [(idx, r, lbl) for idx, (r, lbl) in enumerate(cands) if rtts.get(r) is None]
    reachable.sort(key=lambda x: (x[0], x[1]))
    ranked: List[Tuple[str, str]] = [(r, f"{lbl} ({int(rtt * 1000)}ms)") for rtt, _, r, lbl in reachable]
    ranked.extend((r, lbl) for _, r, lbl in unreachable)
    return ranked


def _retag_image(src_ref: str, dest_repo: str, dest_tag: str) -> bool:
    """将加速镜像拉下的镜像重新打上官方仓库标签，保持容器镜像名与 compose 一致。"""
    q_src = urllib.parse.quote(src_ref, safe="")
    q_repo = urllib.parse.quote(dest_repo, safe="")
    q_tag = urllib.parse.quote(dest_tag, safe="")
    try:
        st, _ = _docker_api("POST", f"/images/{q_src}/tag?repo={q_repo}&tag={q_tag}", timeout=15.0)
        return st in (200, 201, 204)
    except Exception:  # noqa: BLE001
        return False


def _pull_with_retry(
    image_repo: str,
    tag: str,
    attempts: int = 2,
    timeout: float = 600.0,
    job_seq: Optional[int] = None,
) -> str:
    """智能测速选源拉取镜像：优先使用当前网络最快的源，遇断流或持续龟速自动切换备用源并 retag 回官方名。"""
    _check_cancelled(job_seq)
    _set_job("pulling", "正在测速选择最快的镜像源...", "", stage="测速选源", progress=4, job_seq=job_seq)
    cands = _rank_pull_candidates(image_repo)
    _check_cancelled(job_seq)
    canonical_ref = f"{image_repo}:{tag}"
    last_exc: Optional[Exception] = None

    for idx, (cand_repo, label) in enumerate(cands):
        _check_cancelled(job_seq)
        has_fallback = idx + 1 < len(cands)
        tries = max(1, attempts) if idx == 0 else 2
        for i in range(1, tries + 1):
            _check_cancelled(job_seq)
            try:
                if i == 1:
                    _set_job(
                        "pulling",
                        f"已选择镜像源 {label}，开始拉取 {tag} ..."
                        if idx == 0
                        else f"自动切换备用镜像源 {label} 拉取 {tag} ...",
                        "",
                        stage="拉取镜像",
                        progress=6,
                        job_seq=job_seq,
                    )
                _docker_pull_with_progress(
                    cand_repo,
                    tag,
                    timeout=timeout,
                    source_label=label,
                    allow_slow_abort=has_fallback,
                    job_seq=job_seq,
                )
                _check_cancelled(job_seq)
                if cand_repo != image_repo:
                    mirror_ref = f"{cand_repo}:{tag}"
                    if _retag_image(mirror_ref, image_repo, tag):
                        return canonical_ref
                    return mirror_ref
                return canonical_ref
            except _UpdateCancelled:
                raise
            except _SlowPullError as exc:
                last_exc = exc
                # 当前源过慢，直接跳到下一个更快的镜像源，不再原地重试
                break
            except Exception as exc:  # noqa: BLE001
                _check_cancelled(job_seq)
                last_exc = exc
                msg = str(exc)
                low = msg.lower()
                # 404 / manifest unknown：若是加速镜像尚未同步新 tag，继续尝试下一源（含官方源）；
                # 只有所有源都 404 才报尚未就绪
                if "not found" in low or "manifest unknown" in low:
                    if cand_repo != image_repo and has_fallback:
                        break
                    raise RuntimeError(
                        f"镜像 {canonical_ref} 尚未就绪（GitHub Actions 可能仍在构建中，请 1~2 分钟后再试）"
                    ) from exc
                if not _is_transient_pull_error(msg):
                    break
                if i < tries:
                    wait_s = i * 2
                    _set_job(
                        "pulling",
                        f"{label} 传输抖动（EOF/重置），{wait_s} 秒后重试（第 {i + 1}/{tries} 次）...",
                        "",
                        stage="重试拉取",
                        job_seq=job_seq,
                    )
                    if _CANCEL_EV.wait(wait_s):
                        raise _UpdateCancelled("已取消更新")

    if last_exc is not None:
        raw = str(last_exc)
        if _is_transient_pull_error(raw):
            short = re.sub(r"\?[^\s\"]+", "?...", raw)[:240]
            tried_labels = " / ".join(lbl for _, lbl in cands)
            raise RuntimeError(
                f"已尝试 {tried_labels} 均遇到网络中断（EOF/超时），请检查宿主机代理或稍后重试：{short}"
            ) from last_exc
        raise last_exc
    return canonical_ref


def _run_self_update_worker(target_version: str, job_seq: Optional[int] = None) -> None:
    tag = (target_version or "latest").strip().lstrip("vV") or "latest"
    if not re.fullmatch(r"(latest|[0-9A-Za-z][0-9A-Za-z._-]{0,63})", tag):
        _set_job("error", "无效的目标版本号格式", f"非法版本标签: {tag[:64]}", stage="参数校验失败", progress=0, job_seq=job_seq)
        return
    image_ref = f"{IMAGE_REPO}:{tag}"
    try:
        _check_cancelled(job_seq)
        with _LOCK:
            if job_seq is not None and job_seq != _JOB_SEQ:
                return
            _UPDATE_JOB["started_at"] = int(time.time())
        _set_job(
            "pulling",
            f"正在连接镜像源拉取 {image_ref} ...",
            "",
            target_version=tag,
            stage="拉取镜像",
            progress=5,
            downloaded_bytes=0,
            total_bytes=0,
            layers_done=0,
            layers_total=0,
            job_seq=job_seq,
        )
        image_ref = _pull_with_retry(IMAGE_REPO, tag, attempts=2, timeout=600.0, job_seq=job_seq)

        # 关键护栏：进入容器重建前最后一次核对是否已取消，绝不启动被取消的切换
        _check_cancelled(job_seq)
        _set_job(
            "recreating",
            "镜像拉取完成，正在安全重建 finder 容器...",
            "",
            stage="重建容器",
            progress=90,
            job_seq=job_seq,
        )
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
            try:
                _docker_api("DELETE", f"/containers/{urllib.parse.quote(hid)}?force=1", timeout=15.0)
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(f"启动更新辅助容器失败（HTTP {st_s}）：{raw_s.decode('utf-8', 'replace')[:200]}")
        _set_job(
            "done",
            f"已触发切换至 v{tag}，等待新容器上线...",
            "",
            stage="等待重启",
            progress=95,
            job_seq=job_seq,
        )
    except _UpdateCancelled:
        _set_job("cancelled", "已取消更新，可重新检查并选择最新版本", "", stage="已取消", progress=0, job_seq=job_seq)
    except Exception as exc:  # noqa: BLE001
        _set_job("error", "更新失败", str(exc), stage="更新失败", job_seq=job_seq)


def cancel_update() -> Dict[str, Any]:
    """取消正在拉取中的更新任务（仅 pulling 阶段可安全取消；已进入 recreating 切换容器阶段拒绝取消）。"""
    global _JOB_SEQ, _ACTIVE_PULL_CONN
    conn_to_close = None
    with _LOCK:
        cur_state = _UPDATE_JOB.get("state")
        if cur_state == "recreating":
            return {
                "ok": False,
                "error": "已进入容器切换重建阶段，为避免服务中断无法取消，请等待几秒完成",
                "job": get_update_status(),
            }
        if cur_state != "pulling":
            return {
                "ok": False,
                "error": "当前没有正在拉取中的更新任务",
                "job": get_update_status(),
            }
        _CANCEL_EV.set()
        _JOB_SEQ += 1
        conn_to_close = _ACTIVE_PULL_CONN
        _ACTIVE_PULL_CONN = None
        _set_job("cancelled", "已取消更新，可重新检查并选择最新版本", "", stage="已取消", progress=0)

    if conn_to_close is not None:
        try:
            sock = getattr(conn_to_close, "sock", None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            conn_to_close.close()
        except Exception:  # noqa: BLE001
            pass

    return {
        "ok": True,
        "message": "已取消当前更新任务，现在可以重新选择最新版本更新",
        "job": get_update_status(),
    }


def trigger_update(target_version: Optional[str] = None) -> Dict[str, Any]:
    """手动触发 finder 容器更新。"""
    global _JOB_SEQ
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
        _CANCEL_EV.clear()
        _JOB_SEQ += 1
        my_seq = _JOB_SEQ
        _set_job("pulling", f"准备拉取版本 {ver} ...", "", target_version=ver, progress=3, job_seq=my_seq)

    t = threading.Thread(
        target=_run_self_update_worker,
        args=(ver, my_seq),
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
