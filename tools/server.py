#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Cinema Hub（影视助手）—— PT 源搜索 + 一键推送到 qBittorrent + 自动整理入库 + 自动刷流

搜索经由 Prowlarr 聚合（TPB / Nyaa / YTS / dmhy / ACG.RIP / Anibt / Mikan /
comicat / MioBT / Bangumi Moe），一次中文输入同时用中文、日文、英文三路并发
检索，按 infoHash 去重后返回；Prowlarr 不可用时回落直连 dmhy 单源。
私有站馒头（M-Team）不在 Prowlarr 里，直接用官方 API 单开一路（需配置
MTEAM_API_KEY，留空即关闭）。

无需任何站点账号（馒头除外，它要一把 API 存取令牌）：
  /           Web 界面（支持 ?q=关键词 直接开搜）
  /api/search/stream?q=关键词   流式搜索（SSE，逐源推进，前端主用）
  /api/search?q=关键词   一次性聚合搜索（保留兼容）
  /api/sources   Prowlarr 里启用中的索引器名单（前端「全部源」下拉用）
  /api/add    POST {url, cat_key}  推送到 qBittorrent，按分类落到 /data/downloads/<分类>/
  /api/jobs   下载进度
  /api/organized  入库记录
  /api/organize   立即执行一次整理
  /api/delete   POST {src} 删除入库项（同时删除媒体库硬链接）
  /api/reidentify  POST {src} 重新识别已入库条目（重跑识别、修正目录与 nfo，不动下载文件）
  /api/ping   健康检查

分类来自索引器的 categories 字段，下载时就分好目录；入库器（organizer.py）
只按目录把文件硬链接进对应的媒体库，不改名、不猜类型，再通知 Jellyfin 刷新。
"""

import atexit
import difflib
import hashlib
import hmac
import gzip
import http.client
import ipaddress
import json
import math
import os
import base64
import collections
import re
import secrets
import select
import shutil
import signal
import socket
import subprocess
import sys
import ssl
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import (ThreadPoolExecutor, as_completed, wait,
                                FIRST_COMPLETED, TimeoutError as FuturesTimeout)
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import adult_poster
import brush
import disk_manager
import doctor
import jav_meta
import qb_importer
import mteam_cards
import mteam_login
import organizer
import ledger_events
import pt_stats                    # 站方统计交叉验证
from pt_sites import (
    EDGE_IP_HEALTH,
    MTeamAdapter,
    PT_REGISTRY,
    create_tls_context as pt_create_tls_context,
    read_http_response as pt_read_http_response,
)
import resource_ledger
import resource_sync
import resumer
import seedguard
import settings_store
import state_backup
import storage_health
import subscribe
import tracker_heal
import updater

# tortitle：中文种子命名（[片名][第N集]、[国漫][片名][01-11]）解析最强。
# 作为片名解析的第三路兜底（episode_info / parse_title 之后）。安装失败时降级，
# 不影响其余逻辑。
try:
    from tortitle import TorTitle as _TorTitle
except Exception:  # noqa: BLE001
    _TorTitle = None

# ---------------------------------------------------------------- 配置
QB_URL = os.environ.get("QB_URL", "http://qbittorrent:8080").rstrip("/")
QB_USER = os.environ.get("QB_USER", "admin")
# ★ 不给默认口令。以前默认是 "adminadmin"，结果「忘了配 .env」的表现是
#   「页面能开、搜索能出结果、点下载全失败」，比启动时报错难查得多。
QB_PASS = os.environ.get("QB_PASS") or ""
SAVE_PATH = os.environ.get("SAVE_PATH", "/data/downloads")
# 状态目录（与入库器同一个卷）：缓存落盘放这里，容器重启不丢。
STATE_DIR = os.environ.get("STATE_DIR", "/data/.finder")

# 宿主机 data 目录绝对路径（单盘时代的写法，现在只当 d1 的兜底）。
# Windows 传反斜杠路径，如 F:\\dir\\data；留空则原样返回容器内路径。
HOST_DATA_DIR = (os.environ.get("HOST_DATA_DIR") or "").rstrip("/\\")

# ★ 多盘之后单值 HOST_DATA_DIR 不够用：容器内 /data 和 /data/d2 在宿主机上是
#   两块不同的物理盘（如 H:\lib 与 I:\lib）。按「/data 前缀替换」一刀切，会把
#   d2 的文件拼成 <d1宿主根>\d2\...，复制出来的路径在宿主机上压根不存在。
#   这里按 FINDER_DISKS 的**顺序**给每块盘一个宿主机根，逗号分隔。
#   （2026-11-03 换盘后 HOST_DATA_DIR 仍指着退役的 F:\...\data，就是这个 bug：
#    路径按钮能复制、有 toast，但粘到资源管理器里打不开。）
#
# ★ 2026-11-09：真相改成 .env 的 D1_ROOT / D2_ROOT —— compose 的挂载也用它们，
#   两处必须一致，所以不能再让人手抄一份 HOST_DISK_ROOTS（抄漏就是"能复制、
#   打不开"的老 bug）。HOST_DISK_ROOTS 只当覆盖项：媒体目录不在盘根下
#   （比如 H:/lib/media 被挪到 H:/media）时才需要显式写。
def _disk_roots_from_env():
    raw = os.environ.get("HOST_DISK_ROOTS") or ""
    roots = [s.strip().rstrip("/\\") for s in raw.split(",") if s.strip()]
    if roots:
        return roots
    out = []
    for idx in range(1, 17):
        v = (os.environ.get(f"D{idx}_ROOT") or "").strip().rstrip("/\\")
        if v:
            out.append(v)
    return out


HOST_DISK_ROOTS = _disk_roots_from_env()


def to_host_path(container_path):
    """把容器内路径映射成宿主机路径，供前端「打开文件位置」展示/复制。

    优先级：
      1. HOST_DISK_ROOTS —— 与 FINDER_DISKS 一一对应，按盘做**最长前缀**匹配。
         `/data/d2` 必须排在 `/data` 前面，否则 d2 的文件会被拼到 d1 的盘根下。
      2. HOST_DATA_DIR —— 单盘时代的兜底，只映射 `/data` 前缀。
      3. 都没配就原样返回容器内路径（仍可复制，只是要按容器视角用）。
    """
    if not container_path:
        return ""
    p = container_path
    pairs = [(d["root"].rstrip("/"), HOST_DISK_ROOTS[i])
             for i, d in enumerate(organizer.DISKS) if i < len(HOST_DISK_ROOTS)]
    for root, host_root in sorted(pairs, key=lambda x: -len(x[0])):
        if p == root or p.startswith(root + "/"):
            rel = p[len(root):].lstrip("/")
            return os.path.join(host_root, rel).replace("/", "\\")
    if HOST_DATA_DIR and (p.startswith("/data/") or p == "/data"):
        rel = p[len("/data"):].lstrip("/")
        return os.path.join(HOST_DATA_DIR, rel).replace("/", "\\")
    return p

DEFAULT_CAT = ("other", "其他")
_BUILTIN_CAT_KEYS = {"movies", "tv", "books", "music", "adult", "other"}


def cat_keys():
    try:
        keys = set(organizer.cats())
    except Exception:  # noqa: BLE001  分类表不可用时退回内置粗类，不阻断下载
        keys = set(_BUILTIN_CAT_KEYS)
    return keys | {"other"}


try:
    PORT = int(os.environ.get("FINDER_PORT", "8899"))
except (TypeError, ValueError):
    raise SystemExit("[find-helper] FINDER_PORT 必须是整数（跟 compose 的端口映射有关，"
                     "配错页面会打不开，直接退出而不是悄悄换端口）")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _host_port(env, default):
    """宿主机发布端口（.env 里的 JELLYFIN_PORT / QB_WEBUI_PORT / STREAMER_PORT）。

    ★ 这里只用于**页面上的外链跳转**（顶栏那三个按钮 + 截图里的地址）。
      容器间调用永远走服务名 + 容器内端口（QB_URL / PROWLARR_URL /
      JELLYFIN_URL），跟这些数字无关 —— 别把它们混用。
      没传（老 compose）就退回历史默认值，页面不至于点出 404。
    """
    try:
        return int(os.environ.get(env) or default)
    except ValueError:
        return default


HOST_PORT_JELLYFIN = _host_port("HOST_PORT_JELLYFIN", 8096)
HOST_PORT_QB = _host_port("HOST_PORT_QB", 8080)
HOST_PORT_STREAMER = _host_port("HOST_PORT_STREAMER", 8900)

# 外网（经域名 / 反代进来）时顶栏那两个按钮该指向哪。
#
# ★ 为什么要它：按钮原来一律拼成「当前域名 + 容器端口」，从
#   `https://finder.example.com` 点出去会变成 `http://finder.example.com:26296`
#   —— 那个端口只在局域网开着，浏览器只会转圈到超时。
#   配了 *_PUBLIC_URL 就按它跳；没配就**把按钮藏起来**（宁可少一个按钮，
#   也不给一个点了必然失败的链接）。
JELLYFIN_PUBLIC_URL = ""
QB_PUBLIC_URL = ""

# ★ 域名派生：三个子域名通常只是**最左一段**不同
#     finder.example.com  →  jellyfin.example.com
#     finder.abc.cn     →  jellyfin.abc.cn
#   所以默认「拿访客进来的 Host，把最左一段换掉」就够了，换域名不用改 .env。
#   显式 JELLYFIN_PUBLIC_URL / QB_PUBLIC_URL 永远优先（派生不出来时也靠它兜底）。
#   写 `LINK_DOMAIN_SWAP=` 可整条关掉派生；写 `a:b` 可换前缀。
LINK_SWAP = (os.environ.get("LINK_DOMAIN_SWAP") or "finder:jellyfin").strip()
LINK_SWAP_QB = (os.environ.get("LINK_DOMAIN_SWAP_QB") or "").strip()


def _swap_pair(spec):
    """`finder:jellyfin` → `("finder", "jellyfin")`；写坏了返回两个空串（= 不派生）。"""
    parts = [x.strip().lower() for x in (spec or "").split(":")]
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return "", ""
    bad = set(" /\\?#@")
    if any(c in x for x in parts for c in bad):
        return "", ""
    return parts[0], parts[1]


def _split_host(raw):
    """拆 Host 头 → `(主机名小写, 端口串)`；IPv6 原样带方括号、端口为空。"""
    h = (raw or "").strip()
    if not h:
        return "", ""
    if h.startswith("["):                       # [::1]:44881
        name = h.split("]", 1)[0] + "]"
        rest = h[len(name):].lstrip(":")
        return name.lower(), rest if rest.isdigit() else ""
    if h.count(":") == 1:
        name, _, port = h.partition(":")
        return name.strip().lower(), port if port.isdigit() else ""
    return h.lower(), ""


_LAN_IP_CACHE = {"ip": "", "ts": 0.0}
_LAN_IFACE_SKIP_KW = (
    "tun", "singbox", "wintun", "vethernet", "wsl", "default switch",
    "loopback", "蓝牙", "bluetooth", "本地连接*", "virtual", "vmware",
    "docker", "tailscale", "zerotier", "clash", "mihomo", "hyper-v",
)


def _rfc1918_priority(ip_str):
    """返回 RFC1918 私有 IPv4 的优先级（越小越优先：192.168=0, 10.x=1, 172.16-31=2；非私有返回 None）。"""
    s = (ip_str or "").strip()
    if not s or ":" in s:
        return None
    try:
        addr = ipaddress.ip_address(s)
    except ValueError:
        return None
    if addr.version != 4 or addr.is_loopback or addr.is_link_local:
        return None
    if not addr.is_private:
        return None
    parts = s.split(".")
    if parts[0] == "192" and parts[1] == "168":
        return 0
    if parts[0] == "10":
        return 1
    return 2


def _detect_host_lan_ip(force=False):
    """探测宿主机真实的局域网 IPv4（供手机/电视同一 Wi-Fi 打开，带 60s 缓存）。"""
    now = time.time()
    if not force and _LAN_IP_CACHE["ip"] and (now - _LAN_IP_CACHE["ts"]) < 60.0:
        return _LAN_IP_CACHE["ip"]
    # 1. 显式环境变量优先
    for env_k in ("HOST_LAN_IP", "LAN_IP"):
        cand = (os.environ.get(env_k) or "").strip()
        if _rfc1918_priority(cand) is not None:
            _LAN_IP_CACHE.update({"ip": cand, "ts": now})
            return cand
    # 2. 宿主机 qBittorrent 网卡列表（Docker Desktop 下最准：直接拿到 Windows/Mac 物理网卡 IP）
    qb_host = (urllib.parse.urlparse(QB_URL or "").hostname or "").lower()
    if QB_CLIENT and qb_host and qb_host != "qbittorrent":
        try:
            raw_if = QB_CLIENT.call("/api/v2/app/networkInterfaceList")
            ifaces = json.loads(raw_if) if isinstance(raw_if, str) else (raw_if or [])
            picks = []
            for item in (ifaces or []):
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                val = str(item.get("value") or "").strip()
                if not val:
                    continue
                low = (name + " " + val).lower()
                if any(k in low for k in _LAN_IFACE_SKIP_KW):
                    continue
                raw_a = QB_CLIENT.call(
                    "/api/v2/app/networkInterfaceAddressList?iface=" + urllib.parse.quote(val)
                )
                addrs = json.loads(raw_a) if isinstance(raw_a, str) else (raw_a or [])
                is_eth = 0 if ("以太网" in name or "ethernet" in low) else 1
                for a in (addrs or []):
                    prio = _rfc1918_priority(str(a))
                    if prio is not None:
                        picks.append((prio, is_eth, str(a).strip()))
            if picks:
                picks.sort()
                best = picks[0][2]
                _LAN_IP_CACHE.update({"ip": best, "ts": now})
                return best
        except Exception:      # noqa: BLE001
            pass
    # 3. 若 QB_URL 本身填的是局域网 IP（如 http://192.168.1.50:8080）
    if _rfc1918_priority(qb_host) is not None:
        _LAN_IP_CACHE.update({"ip": qb_host, "ts": now})
        return qb_host
    # 4. 本机 UDP 路由探测（宿主机直跑 / host 网络模式；容器桥接 172.16-31 忽略）
    in_docker = os.path.exists("/.dockerenv")
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("223.5.5.5", 53))
            lip = sock.getsockname()[0]
        finally:
            sock.close()
        prio = _rfc1918_priority(lip)
        if prio is not None and (not in_docker or prio < 2):
            _LAN_IP_CACHE.update({"ip": lip, "ts": now})
            return lip
    except Exception:      # noqa: BLE001
        pass
    _LAN_IP_CACHE["ts"] = now
    return _LAN_IP_CACHE["ip"]


def _build_lan_url(raw_host):
    """根据请求 Host 与宿主机局域网 IP 拼出可分享的局域网访问地址 (lan_ip, lan_url)。"""
    req_host, req_port = _split_host(raw_host)
    if _rfc1918_priority(req_host) is not None:
        lan_ip = req_host
    else:
        lan_ip = _detect_host_lan_ip()
    if not lan_ip:
        return "", ""
    port = req_port or (os.environ.get("FINDER_PORT") or "").strip() or str(PORT)
    if port == "80":
        return lan_ip, f"http://{lan_ip}"
    return lan_ip, f"http://{lan_ip}:{port}"


def _is_ip_literal(host):
    """IPv4 / IPv6 就不派生（IP 上没有「子域名」这回事）。"""
    h = (host or "").strip("[]")
    if not h:
        return True
    if ":" in h:
        return True
    bits = h.split(".")
    return len(bits) == 4 and all(b.isdigit() for b in bits)


def public_from_host(raw_host, proto="https", spec=None):
    """按访客的 Host 推出「同域的另一棵子域名」的公网地址。

    `finder.example.com` + `finder:jellyfin` → `https://jellyfin.example.com`。
    推不出来（IP、localhost、单段主机名、最左一段不匹配、派生结果不合法）→ `""`，
    调用方据此退回显式配置或干脆隐藏按钮 —— **宁可不给，也不给一个点了必然失败的链接**。
    """
    src, dst = _swap_pair(LINK_SWAP if spec is None else spec)
    if not src:
        return ""
    host, port = _split_host(raw_host)
    host = host.rstrip(".")
    if not host or _is_ip_literal(host):
        return ""
    if "." not in host:                         # localhost / 单段内网名
        return ""
    if not re.match(r"^[a-z0-9](?:[a-z0-9.\-]{0,251})$", host):
        return ""
    head, _, rest = host.partition(".")
    if head != src or not rest:
        return ""
    new_host = dst + "." + rest
    if not re.match(r"^[a-z0-9](?:[a-z0-9.\-]{0,251})$", new_host):
        return ""
    scheme = proto if proto in ("http", "https") else "https"
    if scheme == "https" or not port:
        return "%s://%s" % (scheme, new_host)
    return "%s://%s:%s" % (scheme, new_host, port)


def _forwarded_proto(handler):
    """可信反代声明的协议；不可信或没声明 → `""`（调用方按 https 处理）。"""
    if handler is None:
        return ""
    try:
        peer = (handler.client_address or ("", 0))[0]
    except (AttributeError, IndexError):
        return ""
    if not _is_trusted_proxy(peer):
        return ""
    return (handler.headers.get("X-Forwarded-Proto") or "").strip().lower()

# ================================================================ 边下边播反代（P0）
# 「边下边播」原来是独立容器 + 独立端口：页面里的播放链接是
#   http://<当前主机名>:<STREAMER_PORT>/play/<hash>/<idx>
# 三个问题，都是设计层面的：
#   1) 对外开放要再发布一个端口、再配一条反代规则；
#   2) streamer 自己**没有鉴权**（它只会用 qB 凭据），端口一通就是裸奔；
#   3) 链接里的主机名靠前端拼，手机用局域网 IP、电脑用 localhost，换网络就点不开。
# 现在统一从 finder 走：同源、同一套登录态，streamer 只在内网被代理访问。
#
# ★ 只代理「播放器真正会用到的路径」，**绝不 /api/* 通配** —— finder 自己也有
#   /api/files（选集弹窗用的），通配会把它一口吃掉。下面这张白名单就是全部。
STREAM_VIA_FINDER = ((os.environ.get("STREAM_VIA_FINDER") or "1").strip().lower()
                     not in ("0", "false", "no", "off"))
STREAM_INTERNAL = (os.environ.get("STREAM_INTERNAL") or "http://streamer:8900").rstrip("/")
# 传输超时按「一个 4GB 文件慢慢传」定，不能用 REQ_TIMEOUT(20s) —— 那个是 JSON 接口的
try:
    STREAM_PROXY_TIMEOUT = float(os.environ.get("STREAM_PROXY_TIMEOUT") or "600")
except ValueError:
    STREAM_PROXY_TIMEOUT = 600.0
# 每块拷多大：64KB 时实测反代比直连慢 33%（200MB 2.9s vs 1.9s，纯 Python 循环
# 的 syscall 开销），1MB 之后差距基本消失。这个值只影响吞吐，不影响首字节太多
# （一块 1MB 在 USB 盘上 ~10ms）。
try:
    STREAM_PROXY_CHUNK = max(64 << 10, int(os.environ.get("STREAM_PROXY_CHUNK") or (1024 << 10)))
except ValueError:
    STREAM_PROXY_CHUNK = 1024 << 10
_STREAM_PREFIXES = ("/play/", "/s/", "/hls/", "/b/", "/sub/", "/prio/", "/sv/",
                    # DELETE /api/sessions/<sid>：会话路径带 sid 后缀，精确匹配不到
                    "/api/sessions/")
_STREAM_EXACT = ("/api/playable", "/api/list", "/api/head", "/api/ver",
                 "/api/probe", "/api/sessions", "/api/sids", "/api/caps", "/healthz",
                 # P4：续播记忆与连播（这两个是 streamer 的，finder 自己没有同名接口）
                 "/api/resume", "/api/resumes", "/api/next")
# /stream/… = 「整站」入口：把 streamer 自己的首页和以后新增的任何路径都挂到
# finder 命名空间下（/stream/ → 上游 /）。前端顶栏那颗「边下边播」按钮走这里，
# 就再也不需要在浏览器侧知道 streamer 的端口了。
_STREAM_NS = "/stream"
_STREAM_FWD_REQ = ("range", "if-range", "if-none-match", "if-modified-since",
                   "accept", "accept-encoding", "user-agent")
_STREAM_FWD_RES = ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges",
                   "Cache-Control", "Last-Modified", "ETag", "Content-Disposition",
                   "X-Accel-Buffering", "Location")


def is_stream_path(path):
    """这个请求该转给 streamer 吗（白名单，不含 finder 自己的任何接口）。"""
    if not STREAM_VIA_FINDER or not path:
        return False
    if path in _STREAM_EXACT:
        return True
    if path.startswith(_STREAM_PREFIXES):
        return True
    return path == _STREAM_NS or path.startswith(_STREAM_NS + "/")


def stream_upstream(path_qs):
    """finder 上的路径 → streamer 上的路径（只剥掉 /stream 命名空间）。"""
    if path_qs == _STREAM_NS or path_qs.startswith(_STREAM_NS + "/") or \
            path_qs.startswith(_STREAM_NS + "?"):
        rest = path_qs[len(_STREAM_NS):]
        return rest if rest.startswith("/") else "/" + rest
    return path_qs


def stream_target():
    """(host, port) —— 从 STREAM_INTERNAL 解出来，配错也不会把请求发到别处。"""
    u = urllib.parse.urlparse(STREAM_INTERNAL)
    host = u.hostname or "streamer"
    try:
        port = u.port or 8900
    except ValueError:
        port = 8900
    return host, port

# 源名 → 是否中文/日文源（供后续扩展多 PT 站时的语言路由参考）
ZH_SOURCES = {"馒头", "馒头·成人"}
JA_SOURCES = set()

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

# ---------------------------------------------------------------- 网络（纯直连）
# 境外媒体站的连通性交给宿主机 v2rayN 系统代理在 Windows 层兜底，容器内一律
# 直连、不显式走代理（曾用双 opener 按 host 分流，现已回滚，避免依赖一个可能
# 关闭的代理端口）。ProxyHandler({}) 空字典 = 忽略环境变量里的 HTTP_PROXY。
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# ---------------------------------------------------------------- 慢请求日志
# ★ 为什么要这个：这个服务以前一行访问日志都没有（`log_message` 是 pass）。
#   2026-11-09 排查「页面偶尔卡 2~3 秒」时，只能自己在容器里写循环打时间戳，
#   绕了一大圈才定位到「organizer 的锁把读接口挡住了」。以后任何「某接口慢」
#   都能直接从 docker logs 看到：
#       [slow] GET /api/jobs 2784ms 200
#   同一个接口 30 秒内只报一次 —— 下载进度每 3 秒轮询一次，不做节流会被刷爆。
#   阈值用 .env 的 SLOW_LOG_MS 调（默认 1000 毫秒；设 0 = 全部记录，调大 = 只报真慢的）。
# ---------------------------------------------------------------- 登录鉴权
# ★ 为什么要有：这个服务原来**零鉴权**，局域网里任何人都能删片、改配置、加种。
#   一旦把端口放到公网（0.0.0.0 + 路由器映射），等于把整个媒体库和 qB 交出去。
#   HANDOVER §10 把它列为 P0。
#
# ★ 只有一种登录方式：**账户 + 密码**（.env 的 FINDER_USER / FINDER_PASS）。
#   以前还有一行 43 位的「访问令牌」，人能记住的方案才是好方案，令牌只服务脚本，
#   而脚本这条路（Bearer）又要求密码进 header、被各级日志记下来 —— 直接砍掉。
#   三个状态（见 _auth_mode）：
#     两个都填   → 账户密码登录
#     两个都空   → 不鉴权（只在局域网用就这样，行为与以前完全一致）
#     只填一个   → **拒绝服务**（503），页面上写清楚怎么修
#   ★ 半套配置故意「失败关闭」：对外开放时最坏的结果不是打不开，而是配错了却照常
#     开放 —— 后者没人会发现。
#
# 凭据怎么带：登录页表单 POST → HttpOnly + SameSite=Lax 的 Cookie（30 天）。
#   同源 SSE 会自动带 Cookie，EventSource 带不了自定义 header 也没关系。
# ★ **不认查询参数**：URL 会进浏览器历史 / 代理日志 / Referer，等于把凭据泄出去。
# ★ Cookie 里放的既不是密码也不是用户名，而是「凭据指纹」（_session_sig）：改密
#   即刻失效；反过来重启容器不用重新登录（无状态、不占内存会话表）。
FINDER_USER = (os.environ.get("FINDER_USER") or "").strip()
FINDER_PASS = (os.environ.get("FINDER_PASS") or "").strip()
JAV_SCRAPE = (os.environ.get("JAV_SCRAPE") or "1").strip()
AUTH_COOKIE = "mpj_token"
AUTH_COOKIE_MAX = 30 * 24 * 3600          # 30 天
# 这些路径不需要登录：PWA 图标/清单要在装到桌面时被系统直接取，登录页/退出本身
# 更不能要登录（会话过期时点「退出」也要能把旧 Cookie 清掉）。
_AUTH_OPEN = ("/favicon.ico", "/manifest.webmanifest", "/sw.js", "/login", "/logout",
              "/icon-192.png", "/icon-512.png", "/icon-maskable-512.png",
              "/apple-touch-icon.png")

# 连错几次开始锁：公网暴露时登录页就是唯一的暴力破解入口。锁是**全局**的 ——
# 反代后面所有请求都是同一个 127.0.0.1，按 IP 限流等于不限流。
AUTH_MAX_FAIL = 5
AUTH_LOCK_FIRST = 30                      # 第一次锁 30 秒
AUTH_LOCK_MAX = 300                       # 之后翻倍，最多 5 分钟
_AUTH_FAIL = {"n": 0, "until": 0.0}
_AUTH_LOCK = threading.Lock()

_LOGIN_HTML = """<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>登录 · cinema-hub</title>
<style>
:root{color-scheme:dark}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
  background:#0d1117;color:#e6edf3;font:15px/1.6 system-ui,-apple-system,sans-serif}
form{width:min(92vw,340px);background:#161b22;border:1px solid #30363d;border-radius:12px;
  padding:22px 20px}
h1{margin:0 0 4px;font-size:16px}
p{margin:0 0 16px;color:#8b949e;font-size:12.5px}
input{width:100%;box-sizing:border-box;background:#0d1117;border:1px solid #30363d;
  color:#e6edf3;border-radius:8px;padding:10px 12px;font:inherit;font-size:16px}
input+input{margin-top:8px}
button{width:100%;margin-top:10px;padding:10px;border-radius:8px;border:0;font:inherit;
  font-weight:600;background:#4f8cff;color:#fff;cursor:pointer}
.err{color:#f85149;font-size:12.5px;margin:10px 0 0}
code{background:#0d1117;border:1px solid #30363d;border-radius:5px;padding:0 4px;
  font-size:11.5px;color:#e6edf3}
</style>
<form method=post action=/login>
  <h1>cinema-hub</h1>
  <p>%%HINT%%</p>
  %%FIELDS%%
  <button type=submit>进入</button>
  %%ERR%%
</form>"""

# 两个框：账户 + 密码。输入框一律 16px —— iOS 上小于 16px 的输入框聚焦时会把
# 整个页面放大（见 README「iOS 输入框」）。
_FIELDS_ACCOUNT = (
    '<input name=user autofocus autocomplete=username maxlength=200 '
    'placeholder="账户">'
    '<input type=password name=pass autocomplete=current-password maxlength=200 '
    'placeholder="密码">')
_BROKEN_HTML = """<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>配置错误 · cinema-hub</title>
<style>
:root{color-scheme:dark}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
  background:#0d1117;color:#e6edf3;font:15px/1.6 system-ui,-apple-system,sans-serif}
div{width:min(92vw,440px);background:#161b22;border:1px solid #30363d;border-radius:12px;
  padding:22px 20px}
h1{margin:0 0 8px;font-size:16px;color:#f85149}
p{margin:0 0 10px;color:#8b949e;font-size:13px}
code{background:#0d1117;border:1px solid #30363d;border-radius:5px;padding:0 4px;
  font-size:12px;color:#e6edf3}
</style>
<div>
  <h1>鉴权配置不完整，服务已停用</h1>
  <p><code>FINDER_USER</code> 和 <code>FINDER_PASS</code> 只填了一个 —— 登录用不了。</p>
  <p>修法：两个都填（自己定账户名和密码），或者两个都留空（仅局域网开放访问）。</p>
  <p>改完 <code>.env</code> 后执行 <code>docker compose up -d --no-deps finder</code>。</p>
</div>"""


def _auth_mode():
    """返回 account / broken / ""（空 = 不鉴权）。

    每次调用现算、不缓存：改模块变量（测试、热修）能立刻生效，也不会在导入期钉死。
    """
    if FINDER_USER and FINDER_PASS:
        return "account"
    if FINDER_USER or FINDER_PASS:
        # 半套配置：登录用不了 → 拒绝服务（不是「悄悄放开」）
        return "broken"
    return ""


if _auth_mode() == "broken":
    print("[find-helper] 鉴权配置不完整：FINDER_USER / FINDER_PASS 只填了一个，"
          "已按「拒绝服务」处理（所有请求 503）。两个都填，或两个都留空。", flush=True)


def _same(a, b):
    """常数时间比较：先各自 sha256 成定长摘要，长度差异不会从耗时里漏出去。"""
    return hmac.compare_digest(
        hashlib.sha256((a or "").encode("utf-8", "ignore")).digest(),
        hashlib.sha256((b or "").encode("utf-8", "ignore")).digest())


def _session_sig():
    """Cookie 的值：当前凭据的指纹。改用户名或密码 → 旧 Cookie 立刻失效。"""
    h = hashlib.sha256(b"mpj-auth-v2\x00")
    h.update(hashlib.sha256(FINDER_USER.encode("utf-8")).digest())
    h.update(hashlib.sha256(FINDER_PASS.encode("utf-8")).digest())
    return h.hexdigest()


def _cookie_ok(val):
    return bool(val) and _same(val, _session_sig())


def _auth_ok(handler):
    """这份请求是否通过了登录校验（没配鉴权时恒 True，行为与以前完全一致）。"""
    mode = _auth_mode()
    if mode != "account":
        return not mode
    for part in (handler.headers.get("Cookie") or "").split(";"):
        k, _eq, v = part.strip().partition("=")
        if k == AUTH_COOKIE and _cookie_ok(v.strip()):
            return True
    return False


# 短时外部播放器票据（供 iOS Infuse / VidHub / SenPlayer / VLC 免 Cookie 直连流媒体，
# 严格绑定单一路径或 Jellyfin Item ID，默认 6 小时有效，绝不泄露登录态或 Jellyfin API Key）
_PLAY_TICKETS = {}
_PLAY_TICKET_LOCK = threading.Lock()
_PLAY_TICKET_TTL = 6 * 3600


def _issue_play_ticket(kind, target, ttl=_PLAY_TICKET_TTL):
    now = time.time()
    tok = secrets.token_hex(16)
    with _PLAY_TICKET_LOCK:
        if len(_PLAY_TICKETS) > 400:
            expired = [k for k, v in _PLAY_TICKETS.items() if v[2] <= now]
            for k in expired:
                _PLAY_TICKETS.pop(k, None)
            if len(_PLAY_TICKETS) > 400:
                # 按过期时间淘汰最旧票据，绝不 .clear() 踢断正在播放的外置播放器
                oldest = sorted(_PLAY_TICKETS.items(), key=lambda kv: kv[1][2])[: len(_PLAY_TICKETS) - 300]
                for k, _ in oldest:
                    _PLAY_TICKETS.pop(k, None)
        _PLAY_TICKETS[tok] = (str(kind), str(target), now + ttl)
    return tok


def _play_ticket_ok(path, qs):
    pt = (qs.get("pt") or [""])[0].strip()
    if not pt:
        return False
    now = time.time()
    with _PLAY_TICKET_LOCK:
        rec = _PLAY_TICKETS.get(pt)
    if not rec or rec[2] <= now:
        return False
    kind, target, _exp = rec
    if kind == "adult" and (path == "/api/adult/file" or path.startswith("/api/adult/file/")):
        rel = (qs.get("rel") or [""])[0]
        return bool(rel) and rel == target
    if kind == "jf" and (path == "/api/jf/stream" or path.startswith("/api/jf/stream/")):
        jid = (qs.get("id") or [""])[0].strip()
        if not jid and path.startswith("/api/jf/stream/"):
            rest = path[len("/api/jf/stream/"):].strip("/")
            jid = rest.split("/", 1)[0].strip()
        return bool(jid) and jid == target
    if kind == "sub" and path.startswith("/api/jf/sub/"):
        return bool(target) and os.path.isfile(target)
    return False


_SIDECAR_SUB_EXTS = (".srt", ".ass", ".ssa", ".vtt")
_SIDECAR_ZH_RE = re.compile(r"(?i)\.(zh(?:-cn|-hans|-tw|-hant|-hk)?|chs|cht|chi|zho|sc|tc)\.")


def _find_sidecar_sub_for_video(video_local_path):
    """查找视频同目录下最匹配的文本外挂字幕（优先中文字幕与最新下载的文件）。"""
    if not video_local_path:
        return ""
    try:
        if os.path.isdir(video_local_path):
            folder = video_local_path
            stem_l = os.path.basename(video_local_path.rstrip("/\\")).lower()
        elif os.path.isfile(video_local_path):
            folder = os.path.dirname(video_local_path)
            stem_l = os.path.splitext(os.path.basename(video_local_path))[0].lower()
        else:
            return ""
        if not folder or not stem_l:
            return ""
        cands = []
        for name in os.listdir(folder):
            ext = os.path.splitext(name)[1].lower()
            if ext not in _SIDECAR_SUB_EXTS:
                continue
            nl = name.lower()
            if not (nl == stem_l + ext or nl.startswith(stem_l + ".")):
                continue
            full = os.path.join(folder, name)
            try:
                st = os.stat(full)
                if st.st_size < 32:
                    continue
            except OSError:
                continue
            m_zh = _SIDECAR_ZH_RE.search(nl)
            zh_score = 0
            if m_zh:
                tag = m_zh.group(1).lower()
                zh_score = 110 if tag in ("zh", "zh-cn", "zh-hans", "chs", "sc") else 105
            cands.append((zh_score, st.st_mtime, full))
        if not cands:
            return ""
        cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return cands[0][2]
    except OSError:
        return ""


def _login_wait():
    """还要等几秒才能再试（0 = 现在可以试）。"""
    with _AUTH_LOCK:
        return max(0.0, _AUTH_FAIL["until"] - time.time())


def _login_fail():
    """记一次失败；连错 AUTH_MAX_FAIL 次开始锁，之后每次翻倍，封顶 AUTH_LOCK_MAX。"""
    with _AUTH_LOCK:
        n = _AUTH_FAIL["n"] = _AUTH_FAIL["n"] + 1
        if n >= AUTH_MAX_FAIL:
            wait = min(AUTH_LOCK_MAX, AUTH_LOCK_FIRST * (2 ** (n - AUTH_MAX_FAIL)))
            _AUTH_FAIL["until"] = time.time() + wait


def _login_ok():
    with _AUTH_LOCK:
        _AUTH_FAIL["n"] = 0
        _AUTH_FAIL["until"] = 0.0


def _login_check(form):
    """校验登录表单，返回 (是否通过, 要写进 Cookie 的值)。

    表单是 urllib.parse.parse_qs 的结果（每个字段一个 list）。
    """
    mode = _auth_mode()
    user = (form.get("user") or [""])[0].strip()
    pw = (form.get("pass") or [""])[0]
    if mode != "account":
        return False, ""
    if len(user) > 200 or len(pw) > 400:      # 超长输入直接判错，别拿它去算哈希
        return False, ""
    ok = _same(user, FINDER_USER) and _same(pw, FINDER_PASS)
    return (True, _session_sig()) if ok else (False, "")


def _login_html(err="", mode=None):
    mode = mode or _auth_mode()
    if mode == "broken":
        return _BROKEN_HTML
    return (_LOGIN_HTML
            .replace("%%HINT%%", "用 .env 里的 <code>FINDER_USER</code> / "
                                  "<code>FINDER_PASS</code> 登录。")
            .replace("%%FIELDS%%", _FIELDS_ACCOUNT)
            .replace("%%ERR%%", '<p class=err>' + err + '</p>' if err else ""))


# ===== 访客身份：真实 IP 与「内网 / 外网」 =====
#
# 为什么需要这一层：finder 跑在 Docker 里，宿主上的端口映射让**所有**外部连接
# 进容器后源地址都变成 Docker 网关（172.17.0.1）。于是：
#   * 日志里所有人都是同一个 IP；
#   * 判不出这次访问是家里局域网还是走了 frp；
#   * 反代塞进来的 `X-Forwarded-For` 也没人看。
# 这里只解决「认清来客」，不改任何鉴权策略（登录锁仍是全局的，另议）。
#
# 安全底线：**只有对端是可信代理时才读转发头**。否则任何人自己加一个
#   `X-Forwarded-For: 192.168.1.5` 就能把自己伪装成局域网。
TRUST_PROXY = (os.environ.get("TRUST_PROXY") or "1").strip().lower() not in (
    "0", "false", "no", "off")
_TRUSTED_PROXIES = [x.strip() for x in
                    (os.environ.get("TRUSTED_PROXIES") or "").split(",") if x.strip()]
# 内网网段：这些来源算「局域网」，其余算「外网」。可用 LAN_CIDRS 覆盖（逗号分隔）。
_DEFAULT_LAN_CIDRS = ("127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12",
                      "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10")
LAN_CIDRS = [x.strip() for x in
             (os.environ.get("LAN_CIDRS") or "").split(",") if x.strip()] or \
            list(_DEFAULT_LAN_CIDRS)
_LAN_NETS = None
_GW_CACHE = {"ip": None}


def _lan_nets():
    """把 LAN_CIDRS 解析成网段列表（解析失败的条目忽略，不让配置错误炸掉服务）。"""
    global _LAN_NETS
    if _LAN_NETS is None:
        nets = []
        for c in LAN_CIDRS:
            try:
                nets.append(ipaddress.ip_network(c, strict=False))
            except ValueError:
                print(f"[net] LAN_CIDRS 里的「{c}」不是合法网段，已忽略", flush=True)
        _LAN_NETS = nets
    return _LAN_NETS


def _host_gateway():
    """容器里的默认网关（也就是 Docker 宿主）。读一次就缓存。

    没有 /proc/net/route（Windows 上跑单测）时返回 None，靠 loopback 兜底。
    """
    if _GW_CACHE["ip"] is not None:
        return _GW_CACHE["ip"]
    ip = None
    try:
        with open("/proc/net/route", "r", encoding="utf-8") as fh:
            for line in fh.readlines()[1:]:
                cols = line.split()
                if len(cols) >= 3 and cols[1] == "00000000":
                    # 网关是十六进制小端
                    ip = ".".join(str(int(cols[2][i:i + 2], 16))
                                  for i in (6, 4, 2, 0))
                    break
    except OSError:
        ip = None
    _GW_CACHE["ip"] = ip
    return ip


def _is_trusted_proxy(ip):
    """这个对端算不算「反代 / Docker 宿主」——只有它们给的转发头才可信。"""
    if not TRUST_PROXY or not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.is_loopback:
        return True
    if ip in _TRUSTED_PROXIES:
        return True
    gw = _host_gateway()
    if gw and ip == gw:
        return True
    # ★ 不做「网段里的 .1 就算反代」这种猜测：192.168.1.1 是路由器，它后面
    #   就是全家设备，一旦把它当代理，局域网上任何人都能伪造转发头。
    #   要信任别的反代就显式写进 TRUSTED_PROXIES。
    return False


def _xff_client(headers):
    """从 X-Forwarded-For 里取真实访客：从右往左找第一个「不可信」的地址。

    nginx 的 `$proxy_add_x_forwarded_for` 是「客户端给的 + 真实对端」，攻击者
    可以往左边随便加，所以**从右往左**才是对的（和主流框架一致）。
    """
    raw = headers.get("X-Forwarded-For") or ""
    hops = [h.strip() for h in raw.split(",") if h.strip()]
    for hop in reversed(hops):
        if not _is_trusted_proxy(hop):
            return hop
    return hops[0] if hops else ""


def client_ip(handler):
    """这次请求的真实访客 IP。拿不到就返回对端地址（绝不返回空串）。"""
    peer = ""
    try:
        peer = (handler.client_address or ("", 0))[0]
    except (AttributeError, IndexError):
        peer = ""
    if _is_trusted_proxy(peer):
        real = _xff_client(handler.headers)
        if real:
            return real
    return peer or "?"


def _ip_scope(ip):
    """"lan" / "wan" / "unknown"：只按 IP 判。"""
    try:
        addr = ipaddress.ip_address(str(ip or ""))
    except ValueError:
        return "unknown"
    for net in _lan_nets():
        if addr in net:
            return "lan"
    return "wan"


def _local_names():
    """本机名字（判断「用主机名访问」算不算内网）。"""
    names = {"localhost"}
    try:
        names.add((socket.gethostname() or "").strip().lower())
    except OSError:
        pass
    return {n for n in names if n}


def host_is_lan(handler):
    """看访问用的 Host 头：内网地址 → True，公网 IP/域名 → False，看不出来 → None。

    ★ 为什么需要它：**frp / nginx 这类反代把「访客是谁」抹掉了** —— frpc 就在
      本机，连到 127.0.0.1:44881 的对端永远是回环地址。这时按对端 IP 判会把
      「从公网 203.0.113.10:44881 进来」也写成「局域网」。既然连接本身不告诉你访客在哪，就看**你是用哪个地址访问的**：
      用 localhost / 私网 IP / 本机名 → 内网；用公网 IP / 域名 → 外网。
      这条判据不如 X-Forwarded-For 准（域名也可能内网解析），但比「一律内网」
      诚实得多，而且不会影响直连局域网的老路径（那时的对端 IP 本来就可靠）。
    """
    raw = (handler.headers.get("Host") or "").strip().lower()
    if not raw:
        return None
    host = raw
    if host.startswith("["):                    # [::1]:44881
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:
        name, _, port = host.partition(":")
        if port.isdigit():
            host = name
    if not host:
        return None
    sc = _ip_scope(host)
    if sc != "unknown":
        return sc == "lan"
    if host in _local_names() or host.endswith(".local") or host.endswith(".lan") \
            or host.endswith(".home") or host.endswith(".localdomain"):
        return True
    return False


def client_scope_detail(handler):
    """(scope, 依据)。依据 ∈ "xff" / "host" / "peer"，用于页面提示与排查。"""
    peer = ""
    try:
        peer = (handler.client_address or ("", 0))[0]
    except (AttributeError, IndexError):
        peer = ""
    if _is_trusted_proxy(peer):
        real = _xff_client(handler.headers)
        if real:
            return _ip_scope(real), "xff"
        # 没有 X-Forwarded-For：说明这条路上没人告诉我们访客是谁（frp 的 TCP
        # 转发就是这样）。这时「对端=本机」不代表「访客在本机」，改看 Host。
        hl = host_is_lan(handler)
        if hl is not None:
            return ("lan" if hl else "wan"), "host"
    return _ip_scope(peer), "peer"


def client_scope(handler):
    """这次访问算「内网」还是「外网」。

    返回 "lan" / "wan" / "unknown"（判不出来时才 unknown —— 不许瞎判）。
    判定顺序：可信反代的 X-Forwarded-For → Host 头 → 对端 IP（详见
    `client_scope_detail`）。
    """
    return client_scope_detail(handler)[0]


def _scope_tag(handler):
    return {"lan": "[lan]", "wan": "[wan]"}.get(client_scope(handler), "[net?]")


def _cookie_secure(handler=None):
    """Cookie 要不要加 Secure。

    ★ 纯 HTTP 局域网访问时**不能**加：浏览器会直接丢掉这个 Cookie，
      表现成「登录成功又被弹回登录页」，极难查。
    反代会带 X-Forwarded-Proto: https；也可以用 FINDER_COOKIE_SECURE=1 强制打开。
    """
    if (os.environ.get("FINDER_COOKIE_SECURE") or "").strip().lower() in (
            "1", "true", "yes", "on"):
        return True
    if handler is not None:
        try:
            peer = (handler.client_address or ("", 0))[0]
        except (AttributeError, IndexError):
            peer = ""
        # ★ 只信反代给的协议头：否则任何人自己发一个 X-Forwarded-Proto: https
        #   就能把自己的 Cookie 变成 Secure（或反过来关掉），属于可被利用的伪装。
        if _is_trusted_proxy(peer):
            return (handler.headers.get("X-Forwarded-Proto") or "").strip().lower() == "https"
    return False


def _cookie_header(value, handler=None):
    attrs = "Path=/; Max-Age=%d; HttpOnly; SameSite=Lax" % AUTH_COOKIE_MAX
    if _cookie_secure(handler):
        attrs += "; Secure"
    return AUTH_COOKIE + "=" + value + "; " + attrs


# 压缩：整页 HTML 现在 450 KB、内联 JS 260 KB，走公网/被 BT 占满的家宽时
# 这 700 KB 就是「登录要等一分钟」的主要原因。文本类超过 1 KB 一律 gzip，
# 浏览器侧 5~6 倍压缩，代价是几十微秒的 CPU。只压文本，图片/字体不碰。
GZIP_MIN = int(os.environ.get("GZIP_MIN") or "1024")
_GZIP_TYPES = ("text/", "application/json", "application/javascript",
               "application/x-ndjson", "application/xml", "image/svg+xml")


def _gzip_types(ctype):
    c = (ctype or "").split(";")[0].strip().lower()
    return any(c.startswith(t) for t in _GZIP_TYPES)


def _gzip_ok(handler):
    return "gzip" in (handler.headers.get("Accept-Encoding") or "").lower()


# 回收站 30 秒内存缓存：避免切页/筛选重复走 9P 扫 .trash（实测每次 ~787ms）
_TRASH_CACHE = {"ts": 0.0, "data": None}
_TRASH_CACHE_LOCK = threading.Lock()
_TRASH_CACHE_TTL = 30.0


def _trash_cache_clear():
    with _TRASH_CACHE_LOCK:
        _TRASH_CACHE["ts"] = 0.0
        _TRASH_CACHE["data"] = None


def _trash_cached(force=False):
    now = time.time()
    if not force:
        with _TRASH_CACHE_LOCK:
            if _TRASH_CACHE["data"] is not None and (now - _TRASH_CACHE["ts"]) < _TRASH_CACHE_TTL:
                return _TRASH_CACHE["data"]
    bs = organizer.trash_batches()
    roots = organizer.trash_roots_state()
    offline = [r for r in roots if not r.get("online")]
    data = {
        "ok": True,
        "batches": bs,
        "keep_days": organizer.TRASH_KEEP_DAYS,
        "files": sum(b["files"] for b in bs),
        "bytes": sum(b["bytes"] for b in bs),
        "unknown": sum(int(b.get("unknown") or 0) for b in bs),
        "roots": roots,
        "offline": len(offline),
        "offline_roots": [r["root"] for r in offline],
    }
    with _TRASH_CACHE_LOCK:
        _TRASH_CACHE["ts"] = time.time()
        _TRASH_CACHE["data"] = data
    return data


SLOW_LOG_MS = float(os.environ.get("SLOW_LOG_MS") or 1000)


def _fnum(v, default=0.0):
    """把「可能是任何东西」的字段变成一个有限 float。

    ★ 2026-11-21（第五十四轮）：`library_payload()` 里 `float(r.get("ts") or 0)` ——
    记录里的 `ts` 一旦是 `"昨天"` 这种，整张入库页 500（`ValueError: could not
    convert string to float`）。organizer 的 `_clean_rec()` 会归一快照里的 ts，
    但只要有一条路径没走那道清洗（换实现、新字段、测试替身），页面就整块打不开。
    读取处自己也要有一层「读不懂就当 0」，NaN/inf 同样归默认值（json 里它们会
    写出 `NaN` 字面量，浏览器 `JSON.parse` 直接失败）。
    """
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x or x in (float("inf"), float("-inf")):
        return default
    return x


SLOW_LOG_GAP = 30.0
_SLOW_LOCK = threading.Lock()
_SLOW_LAST = {}


def _slow_should_log(path, ms):
    """这个请求要不要打一条慢日志（同一 path 在 SLOW_LOG_GAP 秒内只报一次）。"""
    if ms < SLOW_LOG_MS:
        return False
    now = time.time()
    with _SLOW_LOCK:
        if now - _SLOW_LAST.get(path, 0.0) < SLOW_LOG_GAP:
            return False
        if len(_SLOW_LAST) > 200:          # 路径数量有限，兜底防涨
            _SLOW_LAST.clear()
        _SLOW_LAST[path] = now
    return True

# ★ TMDB 在国内是 **DNS 污染** 而不是 IP 封锁：域名解析到 face:b00c /
#   104.244.x.x（Facebook / Twitter 段），直连必然超时。2026-10-31 实测：
#   指到真实 CloudFront IP 直连 0.7~1.2 秒回 200。所以交给 tmdb_net 做进程内
#   DNS 绕过 + 多 IP 健康探测，不再依赖代理（代理坏一次全链断，且难排查）。
#   要改回代理只需填 TMDB_PROXY，两者互斥（代理优先）。
try:
    import tmdb_net
except Exception:                    # noqa: BLE001
    tmdb_net = None

TMDB_PROXY = os.environ.get("TMDB_PROXY", "").strip()
if TMDB_PROXY:
    TMDB_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler(
        {"http": TMDB_PROXY, "https": TMDB_PROXY}))
    print(f"[find-helper] TMDB 走代理 {TMDB_PROXY}（DNS 绕过未启用）", flush=True)
else:
    if tmdb_net is not None:
        tmdb_net.install()
    TMDB_OPENER = OPENER


def fetch(url, timeout=15, retries=3, extra_headers=None, opener=None):
    """带重试的 GET，默认直连；TMDB 相关调用传 opener=TMDB_OPENER 走代理。"""
    last = None
    for attempt in range(retries):
        try:
            headers = {
                "User-Agent": UA,
                "Accept": "*/*",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            }
            if extra_headers:
                headers.update(extra_headers)
            req = urllib.request.Request(url, headers=headers)
            with (opener or OPENER).open(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001 —— 单次失败继续重试
            last = exc
            if attempt < retries - 1:
                # 详情卡这类交互场景不值得为一次失败等太久：
                # 把退避压到 0.4s 量级，避免多个 TMDB 请求叠加成十几秒的卡顿。
                time.sleep(0.4 * (attempt + 1))
    raise last


def human_size(num):
    try:
        num = float(num)
    except (TypeError, ValueError):
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return f"{num:.1f} {unit}" if unit != "B" else f"{int(num)} B"
        num /= 1024
    return "-"


# ---------------------------------------------------------------- 源：馒头（M-Team，官方 API）
# 私有站，Prowlarr 里那 24 个全是公开站（加馒头要账号，加不进去），所以这里
# 单独直连它的官方 API。API 只认一把「存取令牌」（站内 控制面板 → 实验室 →
# 存取令牌），账号密码在官方 API 里用不上——M-Team 没有「密码换 token」的
# 公开接口，网页登录还要过 TOTP，所以 MTEAM_USER / MTEAM_PASS 只是占位变量，
# 当前不参与任何请求。留空 MTEAM_API_KEY 即整个源关闭（其余源不受影响）。
#
# 三条硬约束，都是实测踩出来的：
#   1. genDlToken 必须用 **form-urlencoded** 提交 {id}。同一请求改成 JSON 会
#      返回 {"code":1,"message":"參數錯誤"} —— 馒头把表单入口和 JSON 入口分开，
#      搜索接口用 JSON、取种接口用表单，混用就报参数错。
#   2. genDlToken 返回的是**一整条带签名的下载地址**（api/rss/dlv2?sign=…），
#      不是 token 字符串。该地址不带任何请求头就能下到 .torrent（实测 21KB，
#      announce 里已内置 passkey），所以直接交给 qB 去抓最稳。
#      签名有时效（约 16h）且不保证可重放，因此**每次入队时现取**，
#      绝不在搜索结果里预生成。
#   3. 搜索结果里的 infoHash 实测恒为 null（100 条 0 条有值），拿不到磁力。
#      所以结果行的 url 用 "mteam:<id>" 占位：点下载时 finder 自己取种（带重试）
#      再把 .torrent 字节上传给 qB，前端也据此不提供「复制磁力」。
def _mteam_host_list(raw):
    """「https://a,b,https://c」→ ['a', 'b', 'c']，保序去重。

    ★ 2026-10-31：`api.m-team.cc` 这个入口当天起不可用——请求被源站 nginx
      302 跳到 https://www.google.com/（完整响应里 Location 明确写着），
      同时它的边缘 IP 握手大量超时（实测 6/6 全挂）。而 `api2.m-team.cc`
      与 `api.m-team.io` 同时刻完全正常，且快得多：**1.2~1.4 秒**
      （api.m-team.cc 要 3~12 秒）。这就是「馒头搜不到了」的真因，
      不是限速、不是密钥失效、也不是 UA 被拦（UA 本来就在发）。
    """
    out = []
    for piece in (raw or "").split(","):
        h = piece.strip().split("://", 1)[-1].split("/")[0]
        if h and h not in out:
            out.append(h)
    return out


# 主域名优先，挂了自动轮到备用的（串行，正常时只打第一个，不会多耗配额）。
# .env 的 MTEAM_BASE 可以覆盖顺序，例如 MTEAM_BASE=https://api2.m-team.cc
MTEAM_HOSTS = _mteam_host_list(os.environ.get("MTEAM_BASE")) or ["api2.m-team.cc"]
for _h in ("api2.m-team.cc", "api.m-team.io", "api.m-team.cc"):
    if _h not in MTEAM_HOSTS:
        MTEAM_HOSTS.append(_h)
MTEAM_BASE = "https://" + MTEAM_HOSTS[0]
MTEAM_API_KEY = (os.environ.get("MTEAM_API_KEY") or "").strip()
MTEAM_USER = os.environ.get("MTEAM_USER") or ""      # 占位，未参与请求
MTEAM_PASS = os.environ.get("MTEAM_PASS") or ""      # 占位，未参与请求
# 每页条数上限（2026-10-31 实测）：100 有效、**200 有效**、300/500/1000 一律
# `code=1 參數錯誤`。所以 200 就是能要到的最多数量，**没有「一次返回全部」的参数**。
#
# 普通搜索也用满 200：实测 100 条只覆盖最近 4~5 集，200 条覆盖 9 集，而请求数
# 完全相同、耗时只多 0.14s（1.12s → 1.26s）。限速是按**请求次数**算的，加条数
# 不花配额，等于白得一页的深度。
MTEAM_PAGE_SIZE = 200
# 200 被站方拒收时退化到的档位（见 MteamBadParam）。
MTEAM_PAGE_FALLBACK = 100
# 「原词直搜」认为够用的最小命中数。低于它就走回退翻页：
# 实测凡人修仙传 185 回 20 条（够），海贼王 500 只回 1 条（那是 401–500 的包，
# 用户可能想要单集，值得再翻几页找找）。2 条以下一律当「没找准」。
MTEAM_EXACT_MIN_HIT = 3
# 区间翻页的收手线：目标集覆盖到六成就停，不再翻满。
# 追更场景（185-197）第 1 页就 100% 覆盖，省掉两页；老区间才继续往下翻。
MTEAM_RANGE_ENOUGH = 0.6

# 馒头 API 的**频率限制**（2026-10-31 首次实测，2026-11-08 补长期行为）。
#
# 阈值：连续 8~9 次请求后开始返回 `code!=0 / message="請求過於頻繁"`；
# 首次冷却窗口 2~3 分钟（等 60 秒仍限、150 秒恢复）；**限速期间继续打一直不恢复**。
#
# ★ 2026-11-08 现场实测：这不是偶发，是**我们自己把站方窗口无限续期**。
#   finder 日志里「馒头触发频率限制」从 00:34 到 02:01 共 29 条，间隔**精确 180.0 秒**，
#   90 分钟不恢复。链路是：页面每 90 秒拉一次候选池 → 固定 120 秒冷却到点后那一轮
#   必然真发请求 → 站方窗口远长于 120 秒、于是必然再被限 → 再静默 120 秒 →
#   180 秒后又撞一次。只要有人开着刷流页，就永远恢复不了。
#   修法：冷却**指数退避**（120→240→480…封顶 30 分钟），成功一次才清零；
#   落盘持久化，容器重启不再从「刚限完」退回「可以打了」。
#
# 为什么必须单独区分限速：它是确定性失败，和「握手超时/读超时」完全不同。
# 旧逻辑只把 `HTTP xxx` 当确定性失败，于是限速会走 `tries=2` 的立即重试——
# 每重试一次就又把冷却窗口往后推，用户看到的是「越搜越搜不到」。
MTEAM_THROTTLE_HINTS = ("頻繁", "频繁", "too frequent", "too many requests")
MTEAM_THROTTLE_COOLDOWN = 120.0      # 首次命中的静默秒数
# ★ 退避上限（2026-11-10 实测后从 30 分钟提到 2 小时）：
#   之前按「每 30 分钟探一次」处理，但实测**静默 10 分钟后发 1 个请求仍然被限**
#   （请求数已降到 1，不是我们的频率问题，是站方的惩罚窗口还没过）。
#   窗口没过去就每隔 30 分钟戳一下，很可能把窗口续期 —— 这正是「永远恢复不了」的成因。
#   现在按 120→240→480→960→1920→3840→7200 退，最长 2 小时一次，当天还能恢复。
MTEAM_THROTTLE_MAX = 7200.0
# ★ 档位清零的冷静期（2026-11-10）：以前「任意一次成功」就把档位清零，于是
#   两个分区里只要有一个查成功，退避永远停在 120 秒，升不到 240/480 ——
#   「撞限流 → 静默 120s → 再撞」可以无限循环（实测每 180 秒一次，持续一小时）。
#   现在必须「距上次限流超过这个秒数」才清零，让退避真正生效。
MTEAM_THROTTLE_RESET = 600.0

# ★ 两次**逻辑请求**之间的最小间隔（秒）。站方按请求数限速
#   （第三方站点定义：1 req/s、突发 3），而刷流每轮要查「综合 + 成人」两个分区，
#   再叠加手动加种（取种地址 genDlToken 也是一次请求）。不加间隔时它们会挤在
#   同一秒里。0 = 不限制（调试用）。
MTEAM_MIN_GAP = float(os.environ.get("MTEAM_MIN_GAP") or 1.2)
_mteam_gap_lock = threading.Lock()
_mteam_gap_at = 0.0                  # 上一次逻辑请求真正发出的时间

# 最近发出的馒头请求（时间、路径、耗时、结果）。只保留最近 300 条，
# 供 /api/brush/status 算「过去 10 分钟发了几个请求」——排查限流时，
# 靠猜不如直接看数。防的是「一次逻辑调用被放大成 N 个请求」这类问题复发。
_MT_REQ = collections.deque(maxlen=300)
_MT_REQ_LOCK = threading.Lock()


def _mt_note(path, ms, ok):
    with _MT_REQ_LOCK:
        _MT_REQ.append((time.time(), str(path), int(ms), bool(ok)))


def mteam_req_stats(window=600.0):
    """过去 window 秒内真实发出的馒头请求：数量 + 最近几条。"""
    window = float(window or 0)
    now = time.time()
    with _MT_REQ_LOCK:
        rows = [r for r in _MT_REQ if now - r[0] <= window] if window > 0 else []
    per_min = round(len(rows) / (window / 60.0), 2) if window > 0 else 0.0
    return {
        "window_sec": window,
        "n": len(rows),
        "per_min": per_min,
        "last": [{"ago": round(now - r[0]), "path": r[1], "ms": r[2],
                  "ok": r[3]} for r in rows[-8:]],
    }


class MteamThrottled(RuntimeError):
    """馒头 API 限速。确定性失败：绝不重试，冷却期内连请求都不发。"""


# pageSize 被拒（`code=1 參數錯誤`）。200 是实测上限但不在官方文档里，哪天站方收紧
# 就会整源报错。单独识别出来，让调用方把 pageSize 降一档重试 —— 关键是不能走
# `tries` 的立即重试：同样的参数重试一次只是白烧一个配额。
MTEAM_BAD_PARAM_HINTS = ("參數", "参数", "param")


class MteamBadParam(RuntimeError):
    """馒头认为请求参数非法。确定性失败：不重试，改参数由调用方负责。"""


_mteam_throttle_until = 0.0          # epoch 秒；> now 表示还在本地冷却
_mteam_throttle_level = 0            # 连续命中次数，驱动指数退避（冷静期后清零）
_mteam_last_throttle_at = 0.0        # 最近一次真的撞上限流的时间
_THROTTLE_FILE = os.path.join(STATE_DIR, "mteam_throttle.json")


def _throttle_load():
    """启动时恢复限速档位。容器重启不该让我们退回「可以打了」再去撞一次。"""
    global _mteam_throttle_until, _mteam_throttle_level, _mteam_last_throttle_at
    try:
        with open(_THROTTLE_FILE, encoding="utf-8") as f:
            d = json.load(f)
        until = float(d.get("until") or 0)
        level = int(d.get("level") or 0)
        last = float(d.get("at") or 0)
    except Exception:      # noqa: BLE001  没这个文件就是没被限过
        return
    _mteam_last_throttle_at = last
    if level > 0 and until > time.time():
        _mteam_throttle_until, _mteam_throttle_level = until, level


def _throttle_save():
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = _THROTTLE_FILE + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"until": _mteam_throttle_until,
                       "level": _mteam_throttle_level,
                       "at": _mteam_last_throttle_at}, f)
        os.replace(tmp, _THROTTLE_FILE)
    except Exception:      # noqa: BLE001  落盘失败不影响内存里的状态
        pass


def _human_sec(sec):
    """秒数说人话：90 → 「1 分 30 秒」，1800 → 「30 分钟」。"""
    n = int(round(float(sec or 0)))
    if n < 60:
        return "%d 秒" % n
    m, s = divmod(n, 60)
    if m < 60:
        return "%d 分 %d 秒" % (m, s) if s and m < 10 else "%d 分钟" % m
    h, m = divmod(m, 60)
    return "%d 小时 %d 分" % (h, m) if m else "%d 小时" % h


def mteam_throttle_left():
    """距本地冷却结束还有几秒（0 = 没被限速）。前端据此显示「约 N 秒后恢复」。"""
    return max(0.0, _mteam_throttle_until - time.time())


def mteam_throttle_state():
    """(剩余秒数, 连续命中档位)。刷流页据此判断「是在限流，还是真出错」。"""
    return mteam_throttle_left(), _mteam_throttle_level


_throttle_load()


def _is_throttle_msg(msg):
    m = str(msg or "").lower()
    return any(h.lower() in m for h in MTEAM_THROTTLE_HINTS)


def _mteam_gap_wait(limit=10.0):
    """让两次**逻辑请求**至少隔 MTEAM_MIN_GAP 秒（并发调用会被串行化排队）。

    站方按请求数限速，刷流一轮要查两个分区、加种还要取种地址，不加间隔就会挤在
    同一秒里。这里用一把锁把「发出时间」串起来：第 N 个请求等够间隔再发。
    """
    global _mteam_gap_at
    gap = MTEAM_MIN_GAP
    if gap <= 0:
        return
    with _mteam_gap_lock:
        now = time.time()
        wait_s = gap - (now - _mteam_gap_at)
        if wait_s > 0:
            time.sleep(min(wait_s, limit))
        _mteam_gap_at = time.time()


def _is_bad_param_msg(msg):
    """站方在说「这个参数我不认」——降 pageSize 能救，重试同样参数救不了。"""
    m = str(msg or "")
    return any(h in m for h in MTEAM_BAD_PARAM_HINTS)


# M-Team 站内分类 id → (下载落点 key, 显示名, kind)。
# 分类号取自馒头（M-Team）的索引器定义（movie/tv/music 三组）再按 finder 的五类补齐：
#   405 动漫跟 Prowlarr 的 5070 TV/Anime 一样归 tv（剧场版也进剧集库，这是现状）；
#   404 纪录片跟 Prowlarr 的 5040 TV/Documentary 一样归 tv，两者保持一致；
#   403 综艺、410 电子书、其余（体育/软件/游戏/资料…）→ 各自大类或 other。
MTEAM_CATS = {
    "401": ("movies", "电影", "movie"),
    "419": ("movies", "电影", "movie"),
    "420": ("movies", "电影", "movie"),
    "421": ("movies", "电影", "movie"),
    "439": ("movies", "电影", "movie"),
    "402": ("tv", "剧集", "tv"),
    "403": ("tv", "综艺", "tv"),
    "435": ("tv", "剧集", "tv"),
    "438": ("tv", "剧集", "tv"),
    "404": ("tv", "纪录片", "tv"),
    "405": ("tv", "动漫", "anime"),
    "406": ("music", "音乐", "music"),
    "434": ("music", "无损音乐", "music"),
    "410": ("books", "电子书", "other"),
}

# 促销标签：私有站下载会算分享率，免费/半价是选种的重要依据
MTEAM_DISCOUNT = {
    "FREE": "免费",
    "_2X_FREE": "免费 2x",
    "PERCENT_50": "50%",
    "_2X_PERCENT_50": "50% 2x",
    "PERCENT_70": "30%",
    "_2X": "2x",
}

# ---------------------------------------------------------------- 馒头成人分区
# 馒头站的「综合」和「成人」是两个**独立分区**，分类号也是**两套独立命名空间**
# （实测交集为空：综合区 401~453，成人区 410/425/429/432/433）。同一个 410 在两区
# 指完全不同的东西，所以绝不能拿 MTEAM_CATS 去查成人区的行。
#
# 开关在请求体：`"mode": "normal"` = 综合（缺省就是这个），`"mode": "adult"` = 成人。
# 实测 `mode` 取值非法时接口直接回「參數錯誤或媒體類型不匹配」，不会静默当综合，
# 所以传错会立刻暴露，不用担心「以为搜了成人其实搜的是综合」。
#
# 成人一律进 media/adult（独立库根），不细分题材：成人区的分类号在站内有自己的
# 含义，但没有对应的叶子分类可对齐，细分只会让落点猜错。
# 未登记的分类号也归 adult —— 宁可粗，也不能落 other（Jellyfin 看不见）或 movies
# （和正常电影混排）。
MTEAM_ADULT_CAT = ("adult", "成人", "adult")
MTEAM_ADULT_CATS = {cid: MTEAM_ADULT_CAT for cid in ("410", "411", "412", "413", "424", "425", "426", "429", "430", "431", "432", "433", "436", "437", "440")}
# 馒头成人区官方细分标签（与站点前端徽标一致：有码 / 无码 / 动漫 / 写真等）
MTEAM_ADULT_SUBLABELS = {
    "410": "有码", "424": "有码", "431": "有码", "437": "有码",
    "429": "无码", "430": "无码", "432": "无码", "426": "无码",
    "436": "0Day", "425": "写真影集", "433": "写真图集",
    "411": "H-游戏", "412": "H-动漫", "413": "H-漫画", "440": "Gay",
}


def _mteam_call(path, payload=None, form=None, timeout=12, tries=1, budget=None):
    """调馒头官方 API，返回 data；失败抛 RuntimeError（消息可直接给用户看）。

    form 给定时按表单提交（取种接口只认表单），否则按 JSON 提交（搜索接口）。

    `tries>1` 只对**没拿到 HTTP 响应**的失败重试（握手被掐 / 读超时 / 连不上）；
    接口本身报错（code!=0，如密钥失效、触发限速）重试没有意义，直接抛。

    ★ 限速（`MteamThrottled`）是**绝对不能重试**的一类：重试会延长冷却窗口。
    命中后本地记 120 秒静默期，期间连请求都不发，直接抛给调用方去显示原因。

    `budget` 是这条请求的**总时间预算**：api.m-team.cc 单次耗时实测 3~12 秒随机
    （落在 Cloudflare 后面，TCP+TLS 就要 3 秒），固定每轮 12 秒会把慢但正常的请求
    误判失败。所以按预算派，每轮用「剩余时间」当 timeout，剩余不足就放弃——
    源列表里的搜索因此有一个可预期的上界，不会因为重试把整次搜索拖到半分钟。
    """
    left_cool = mteam_throttle_left()
    if left_cool > 0:
        # 冷却期内不发请求：发了也是「請求過於頻繁」，只会把窗口再推后。
        raise MteamThrottled(f"馒头接口限流中，本地暂停请求，约 {_human_sec(left_cool)}后自动恢复")
    tries = max(1, int(tries))
    deadline = time.time() + float(budget if budget else timeout * tries)
    last = None
    for attempt in range(tries):
        left = deadline - time.time()
        if left < 3:
            break
        try:
            return _mteam_call_once(path, payload, form, min(timeout, left))
        except MteamThrottled:
            raise                      # 限速：不重试、不 sleep，直接交出去
        except MteamBadParam:
            raise                      # 参数错：同样的参数再打一次也是错
        except MteamBizError:
            # ★ 站方明确的业务错误（密钥失效 / 资源下架 / 账号受限）：确定性失败，
            #   重试只会把「同一 tid 每天 10 次」的额度继续烧掉，还可能把限速窗口推后。
            #   以前这类错误是普通 RuntimeError，被当成网络抖动重试 tries-1 次。
            raise
        except RuntimeError as exc:
            # 带「HTTP xxx」的属于确定性失败，不重试
            if str(exc).startswith("HTTP ") or attempt + 1 >= tries:
                raise
            last = exc
        except Exception as exc:  # noqa: BLE001  网络层抖动，重试
            if attempt + 1 >= tries:
                raise RuntimeError(f"{type(exc).__name__}: {exc}") from exc
            last = exc
        time.sleep(min(0.8 + attempt * 0.4, max(0.0, deadline - time.time() - 1)))
    raise RuntimeError(str(last or "请求超时"))


_MT_GOOD = [""]          # 上次成功的馒头入口（进程内记忆，重启后重新探）


def _mteam_post(hosts, path, body, headers, budget_left):
    """按域名列表**串行**试探；每个域名内部再**并发**试它的所有边缘 IP。

    两层策略是分开的，别合并：
      · 域名之间串行 —— 主域名正常时只打主域名（实测 1.2~1.4s 回来），
        不能把 3 个域名同时打，那等于把一个请求变成三个，白白三倍消耗配额。
      · 同一域名下的 IP 并发 —— 单个边缘 IP 的 TLS 握手成功率只有约一半，
        并发才能保证总耗时 = 最快的那个 IP，而不是最慢的那个（串行实测被
        一个 15 秒的慢 IP 吃光 45 秒预算）。
    """
    if isinstance(hosts, str):
        hosts = [hosts]
    # ★ 上次成功的入口排到最前面（2026-11-17）：api2 现在对本机出口回 403 地区拦截，
    #   每次调用都先撞一次 403 再换下一个 = 白付一次超时（实测 0.3~2s）。
    good = _MT_GOOD[0]
    if good and good in hosts:
        hosts = [good] + [h for h in hosts if h != good]
    last = None
    left = float(budget_left)
    for i, host in enumerate(hosts):
        # 末位域名吃掉全部剩余预算；前面的按份分，避免一个死域名把预算耗光。
        share = left if i == len(hosts) - 1 else max(6.0, left * 0.55)
        try:
            raw = _mteam_post_one(host, path, body, headers, share)
            if _MT_GOOD[0] != host:      # 记住这个入口，下次直接用它
                _MT_GOOD[0] = host
            return raw
        except Exception as exc:  # noqa: BLE001  这个域名不可用，换下一个
            last = exc
            left -= share * 0.9
            print(f"[find-helper] 馒头入口 {host} 不可用（{type(exc).__name__}: "
                  f"{str(exc)[:80]}），换下一个", flush=True)
            if left < 5:
                break
    raise RuntimeError(str(last or "馒头连接失败（所有入口都不可用）"))


def _mteam_resolve(host):
    """域名 → 去重后的 A 记录；解析失败退回域名本身（交给 socket 再试一次）。"""
    try:
        infos = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        return [host]
    ips = []
    for i in infos:
        if i[4][0] not in ips:
            ips.append(i[4][0])
    return ips or [host]


def _mteam_connect(ip, host, ctx, per):
    """只做 TCP → TLS 握手，**不发请求**。

    ★ 为什么把「握手」和「发请求」拆开（2026-11-10）：以前是每个 IP 都跑完整的
      POST，4 个边缘 IP 并发 = 站方收到 4 份一模一样的请求。而馒头按**请求数**
      限速（第三方站点定义 1 req/s、突发 3），刷流每轮拉 2 个分区就是 8 个请求，
      必然触发「請求過於頻繁」，然后进入「静默 120s → 再撞」的死循环。
      现在只赛握手（慢的确实是握手：单 IP 成功率约一半），请求只发一次。
    """
    sock = socket.create_connection((ip, 443), timeout=per)
    try:
        sock.settimeout(max(10.0, per * 2))
        return ctx.wrap_socket(sock, server_hostname=host)
    except (ssl.SSLError, OSError):
        try:
            sock.close()
        except OSError:
            pass
        raise


def _mteam_exchange(tls, host, path, body, headers, ip=""):
    """在已握手的连接上发一次 POST 并读完响应（Connection: close）。

    使用 pt_sites.http_client.read_http_response：
      - 按 Content-Length / chunked 结束块提前收尾，不等对端 close_notify；
      - 若触发 OpenSSL 3.x SSLEOFError 但响应体已收齐，经 _parse_http 严格校验通过后直接成功返回。
    """
    head = [f"POST {path} HTTP/1.1", f"Host: {host}",
            f"Content-Length: {len(body)}", "Connection: close",
            "Accept-Encoding: identity"]
    for k, v in headers.items():
        if k.lower() in ("host", "content-length", "connection",
                         "accept-encoding"):
            continue
        head.append(f"{k}: {v}")
    t0 = time.time()
    try:
        tls.sendall(("\r\n".join(head) + "\r\n\r\n").encode() + body)
        buf = pt_read_http_response(tls)
        out = _parse_http(buf, ip)
    except Exception:
        _mt_note(path, (time.time() - t0) * 1000, False)
        raise
    _mt_note(path, (time.time() - t0) * 1000, True)
    return out


def _close_quietly(sock):
    try:
        sock.close()
    except OSError:
        pass


def _reap_late(futs):
    """把「我们走了之后才握手完成」的连接关掉 —— 否则每次调用泄漏几个 fd。"""
    for f in futs:
        try:
            tls = f.result(timeout=30)
        except Exception:      # noqa: BLE001  握手失败/取消：没有连接要关
            continue
        _close_quietly(tls)


def _mteam_post_one(host, path, body, headers, budget_left):
    """单个域名：多个边缘 IP **并发握手**，谁先握上就用谁发请求。

    为什么不用 urllib：馒头在 Cloudflare 后面，实测单个 IP 的 TLS 握手成功率只有
    约一半（1.7s 成功 / 6s 卡死交替出现），串行时一个慢 IP 会把预算吃光。urllib 只在
    TCP 阶段换地址，握手被丢包就直接抛 `_ssl.c:1015`——用户看到的就是「馒头搜不到了」。

    ★ 必须并发（否则慢 IP 吃光预算），但**只能并发到握手为止**：请求只发一次。
      这是 2026-11-10 那轮「馒头限流」的主因 —— 之前 4 个 IP 各发一份 POST，
      一次逻辑调用在站方那边算 4 次。
    """
    ips = EDGE_IP_HEALTH.sort_ips(host, _mteam_resolve(host))
    ctx = pt_create_tls_context()
    per = min(9.0, max(5.0, budget_left / 2))     # 每个 IP 的 TCP 握手窗口
    deadline = time.time() + max(10.0, budget_left)
    pool = ThreadPoolExecutor(max_workers=len(ips), thread_name_prefix="mteam")
    futs = {pool.submit(_mteam_connect, ip, host, ctx, per): ip for ip in ips}
    pending = set(futs)
    conns = []                  # [(ip, tls)] 已握手的连接，按完成先后
    last = None
    try:
        for _attempt in range(2):      # 第一条连接发请求失败才换第二条
            # 取一条已握手的连接；还没有就等（只等到下一条握手完成，不等全部）
            while not conns and pending:
                left = deadline - time.time()
                if left <= 0:
                    break
                done, pending = wait(pending, timeout=left,
                                     return_when=FIRST_COMPLETED)
                for f in done:
                    ip = futs[f]
                    try:
                        conns.append((ip, f.result()))
                    except Exception as exc:  # noqa: BLE001 单个 IP 失败不影响其他
                        EDGE_IP_HEALTH.mark_bad(host, ip)
                        last = exc
            if not conns:
                break
            ip, tls = conns.pop(0)
            try:
                res = _mteam_exchange(tls, host, path, body, headers, ip)
                EDGE_IP_HEALTH.mark_good(host, ip)
                return res
            except Exception as exc:  # noqa: BLE001 响应被掐断：换下一条连接重发一次
                EDGE_IP_HEALTH.mark_bad(host, ip)
                last = exc
            finally:
                _close_quietly(tls)
        raise RuntimeError(f"{type(last).__name__}: {last}" if last
                           else "馒头连接失败（所有边缘 IP 都握手失败）")
    finally:
        pool.shutdown(wait=False)
        for _ip, tls in conns:     # 没用上的握手连接必须关掉，别泄漏 fd
            _close_quietly(tls)
        if pending:                # 还在握手中的：完成后由回收线程关掉
            threading.Thread(target=_reap_late, args=(list(pending),),
                             name="mteam-reap", daemon=True).start()


def _http_parts(buf, ip):
    """把裸 HTTP 响应拆成 (status, headers, body)。

    Connection: close，所以读到 EOF 就是全部。3xx 不在这里抛错——取种那头要
    拿 Location 跟着跳（馒头 dlv2 会 302 到文件源），抛掉就没法跳了。
    """
    sep = buf.find(b"\r\n\r\n")
    if sep < 0:
        raise RuntimeError(f"响应头不完整（{ip}）")
    head = buf[:sep].decode("iso-8859-1", "ignore").split("\r\n")
    if not head or " " not in head[0]:
        raise RuntimeError(f"响应状态行异常（{ip}）")
    try:
        status = int(head[0].split(" ")[1])
    except (IndexError, ValueError):
        raise RuntimeError(f"响应状态码异常（{ip}）")
    hdrs = {}
    for ln in head[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            hdrs[k.strip().lower()] = v.strip()
    body = buf[sep + 4:]
    # ★ 用 in 判断：「gzip, chunked」这种组合值用 == 会掉进 else 分支，把 chunk
    #   帧原样当 body 返回。chunked 分支同样要做截断检测——以前这里三个 break
    #   出口都不区分「正常结束」和「数据被掐断」，只剩 Content-Length 那边有校验，
    #   于是半截 JSON / 半截 bencode 会以「解析失败」的形式冒出去，看不出是网络问题，
    #   并发层还会把它当成功、不再换 IP 重试。
    if "chunked" in hdrs.get("transfer-encoding", "").lower():
        out, rest = b"", body
        while True:
            i = rest.find(b"\r\n")
            if i < 0:
                raise RuntimeError(f"响应被截断（{ip}：chunked 缺长度行）")
            try:
                size = int(rest[:i].split(b";")[0], 16)
            except ValueError:
                raise RuntimeError(f"chunked 长度行异常（{ip}）")
            if size == 0:
                break
            end = i + 2 + size
            if len(rest) < end + 2:
                raise RuntimeError(
                    f"响应被截断（{ip}：chunk 还差 {end + 2 - len(rest)} 字节）")
            out += rest[i + 2:end]
            rest = rest[end + 2:]
        body = out
    else:
        # ★ 截断检测：`UNEXPECTED_EOF_WHILE_READING` 的常见形态就是「头发了、
        #   正文没发完连接就断」。裸 socket 读到 EOF 会静默返回半截，若不校验，
        #   半截 bencode 会以「解析失败」的形式冒出去，看不出是网络问题，
        #   而且并发层会误把这条当成功、不再换 IP 重试。
        cl = hdrs.get("content-length", "")
        if cl.isdigit() and len(body) != int(cl):
            raise RuntimeError(f"响应被截断（{ip}：{len(body)}/{cl} 字节）")
    return status, hdrs, body


def _parse_http(buf, ip):
    """解析裸 HTTP 响应，只要 body；>=400 当失败。

    ★ 403 要把站方原文带出来（2026-11-17）：`api2.m-team.cc` 对本机出口回的是
      `403 Forbidden / The region has been denied.`（CDN 地区拦截），不是限流、
      也不是密钥问题。只报「HTTP 403」时人会以为是风控，然后在错的方向上查半天。
    """
    status, _hdrs, body = _http_parts(buf, ip)
    if status >= 400:
        text = body.decode("utf-8", "replace")[:400].lower() if body else ""
        if status == 403 and ("region has been denied" in text
                             or "the region" in text):
            raise RuntimeError(f"HTTP 403 地区被拒（{ip} 这个出口被馒头 CDN 拦了）")
        raise RuntimeError(f"HTTP {status}")
    return body


# ---- 取种（dlv2）的 GET：必须多 IP 并发 ------------------------------------
# 和搜索接口同一个坑，但更疼：`OPENER.open()`（urllib）只在 **TCP** 阶段换地址，
# TLS 握手/读响应被 Cloudflare 掐了就一路抛到底。用户看到的就是
#   取种失败：<urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING] EOF ...>
# 实测 api2.m-team.cc 解析出 4 个边缘 IP，其中个别 IP 会「握手成功但响应读到一半
# 直接 EOF」；urllib 只用第一个，运气不好就是必失败。改成 4 个 IP 并发、谁先
# 拿到完整响应用谁，总耗时还是最快那个（实测 2~3 秒）。
def _mteam_get_ip(ip, host, path, ctx, per, abort=None):
    """对单个 IP 发一次 GET，返回 (status, headers, body)。失败抛异常由并发层挑赢家。"""
    sock = socket.create_connection((ip, 443), timeout=per)
    try:
        sock.settimeout(max(10.0, per * 2))
        tls = ctx.wrap_socket(sock, server_hostname=host)
    except (ssl.SSLError, OSError):
        try:
            sock.close()
        except OSError:
            pass
        raise
    try:
        # 别的 IP 已经拿到响应了就别再发：这一次 GET 会真的占用馒头当天的下载额度
        if abort is not None and abort.is_set():
            raise RuntimeError(f"{ip} 已被更快的 IP 抢先，未发请求")
        head = [f"GET {path} HTTP/1.1", f"Host: {host}",
                f"User-Agent: {UA}", "Accept: */*",
                "Accept-Encoding: identity", "Connection: close"]
        tls.sendall(("\r\n".join(head) + "\r\n\r\n").encode())
        buf = pt_read_http_response(tls, max_bytes=64 * 1024 * 1024)
    finally:
        try:
            tls.close()
        except OSError:
            pass
    return _http_parts(buf, ip)


def _mteam_get(url, per=8.0):
    """对 url 的 host 并发试所有边缘 IP，返回 (status, headers, body)。不跟跳转。"""
    p = urllib.parse.urlparse(url)
    host = p.hostname or ""
    if not host:
        raise RuntimeError("下载地址无效")
    path = (p.path or "/") + (("?" + p.query) if p.query else "")
    if p.scheme != "https":       # 馒头走 https；万一不是就退回 urllib 一次
        with OPENER.open(urllib.request.Request(url, headers={"User-Agent": UA}),
                         timeout=per) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    try:
        infos = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
        ips = []
        for i in infos:
            if i[4][0] not in ips:
                ips.append(i[4][0])
    except OSError:
        ips = []
    ips = EDGE_IP_HEALTH.sort_ips(host, ips or [host])
    ctx = pt_create_tls_context()
    pool = ThreadPoolExecutor(max_workers=len(ips), thread_name_prefix="mtget")
    # ★ f.cancel() 在这里是空操作：max_workers == len(ips)，提交即启动，
    #   只能取消「还没开始」的 future。于是「已经有赢家了」之后，其余 IP 仍会
    #   把同一份 GET 发给馒头 —— 而 dlv2 的每一次成功都计入「同种子当天 10 次」。
    #   用 Event 在发送前拦一道，能拦掉还没发出请求的那几个。
    abort = threading.Event()
    futs = [pool.submit(_mteam_get_ip, ip, host, path, ctx, per, abort)
            for ip in ips]
    last = None
    try:
        for f in as_completed(futs, timeout=max(per * 2, 10.0)):
            try:
                return f.result()
            except Exception as exc:  # noqa: BLE001  单个 IP 失败不影响其他
                last = exc
    except TimeoutError:
        pass
    finally:
        abort.set()
        for f in futs:      # 已经有赢家了，剩下的别再白等 10 秒，直接叫停
            f.cancel()
        pool.shutdown(wait=False)
    raise RuntimeError(f"{type(last).__name__}: {last}" if last
                       else "所有边缘 IP 都没取到")


def _mteam_dl_fetch(url, timeout=10, hops=3):
    """取 .torrent 字节，跟着 302 走（dlv2 会跳到文件源，域名可能不同）。"""
    for _ in range(hops):
        status, hdrs, body = _mteam_get(url, per=min(8.0, max(5.0, timeout / 2)))
        if status in (301, 302, 303, 307, 308) and hdrs.get("location"):
            nxt = urllib.parse.urljoin(url, hdrs["location"])
            if nxt == url:
                raise RuntimeError(f"跳转成环（{status}）")
            url = nxt
            continue
        if status >= 400:
            raise RuntimeError(f"HTTP {status}")
        return body
    raise RuntimeError("跳转次数过多")


def _mteam_call_once(path, payload=None, form=None, timeout=12):
    """单次请求（不重试），供 _mteam_call 包一层重试。"""
    global _mteam_throttle_until, _mteam_throttle_level, _mteam_last_throttle_at
    if not MTEAM_API_KEY:
        raise RuntimeError("未配置馒头 API 密钥")
    headers = {
        "x-api-key": MTEAM_API_KEY,
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*",
    }
    if form is not None:
        body = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    else:
        body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    # 传域名列表而不是单个 host：主入口挂了自动轮到备用（见 MTEAM_HOSTS）
    _mteam_gap_wait(limit=max(1.0, min(10.0, timeout)))
    raw = _mteam_post(MTEAM_HOSTS, path, body, headers, timeout)
    try:
        d = json.loads(raw.decode("utf-8", "ignore"))
    except ValueError as exc:
        raise RuntimeError("接口返回不是 JSON") from exc
    if not isinstance(d, dict):
        raise RuntimeError("接口返回格式异常")
    if str(d.get("code")) != "0":
        msg = str(d.get("message") or f"code={d.get('code')}")
        if _is_throttle_msg(msg):
            # ★ 指数退避，不能是固定时长：固定 120 秒 + 页面上有 90 秒轮询，
            #   等于每 180 秒必然在「冷却刚过」时真发一次请求、必然再被限，
            #   站方窗口被我们自己无限续期（实测 90 分钟不恢复，间隔精确 180.0 秒）。
            #   档位只在「真的又撞上了」时才 +1，成功一次立刻清零。
            _mteam_throttle_level += 1
            _mteam_last_throttle_at = time.time()
            cool = min(MTEAM_THROTTLE_COOLDOWN * (2 ** (_mteam_throttle_level - 1)),
                       MTEAM_THROTTLE_MAX)
            _mteam_throttle_until = time.time() + cool
            _throttle_save()
            print(f"[find-helper] 馒头限流第 {_mteam_throttle_level} 次命中，"
                  f"本地静默 {int(cool)}s（站方原文：{msg}）", flush=True)
            raise MteamThrottled(
                f"馒头接口限流（连续第 {_mteam_throttle_level} 次），"
                f"本地暂停请求 {_human_sec(cool)}")
        if _is_bad_param_msg(msg):
            raise MteamBadParam(msg)
        # 其余 code!=0 都是站方给出的确定性结论（密钥失效、资源下架、账号受限…），
        # 用专门的类型抛出去，_mteam_call 才不会再拿它去重试。
        raise MteamBizError(msg)
    # 成功一次就把冷却解除；但**档位只在冷静期之后才清零**（见 MTEAM_THROTTLE_RESET）：
    # 否则两个分区里任意一个查成功，退避就永远停在 120 秒，升不到 240/480。
    _mteam_throttle_until = 0.0
    if _mteam_throttle_level and (
            time.time() - _mteam_last_throttle_at >= MTEAM_THROTTLE_RESET):
        _mteam_throttle_level = 0
        _mteam_last_throttle_at = 0.0
        _throttle_save()
    return d.get("data")


# 「剧名 + 集号」输入：搜「海贼王 500」「海贼王 1000-1020」时把剧名和集号拆开。
#
# 区间用「找尾巴」而不是整串 match：`死神（1-50）`、`海贼王 1000 - 1020` 这类
# 括号/空格包着的写法，整串 match 会把括号和多余空格算进剧名。从右往左找
# 贴在末尾的集号区间，前面的部分才是剧名。
#
# 单集（没有区间符）仍用整串 match 且要求剧名与集号之间有空格 —— 「海贼王2」
# 「高达00」这类不加空格的多半是作品名本身，拆了就错。
_EP_RANGE_TAIL_RE = re.compile(
    r"(?:第\s*)?(?:(?<![A-Za-z])E(?:P)?\s*\.?\s*)?(?P<a>\d{1,4})"
    r"\s*[-~–—至到]\s*"
    r"(?:第\s*|(?<![A-Za-z])E(?:P)?\s*\.?\s*)?(?P<b>\d{1,4})"
    r"\s*[集话話]?",
    re.I)

_EP_ONE_Q_RE = re.compile(
    r"^(?P<title>.+?)\s+"
    r"(?:第\s*(?P<e1>\d{1,4})"
    r"|(?:S\d{1,2}\s*)?E(?:P)?\s*(?P<e2>\d{1,4})(?![0-9])"
    r"|(?P<e3>\d{1,4}))"
    r"\s*[集话話]?$",
    re.I)

# 剧名末尾可能残留的左括号 / 分隔符（从「死神（1-50）」切出来的是「死神（」）
_TITLE_TAIL_JUNK = " \t（(【[「『<〈《-_·:："

EP_MAX = 2000          # 集号上限：海贼王 2026 年也就 1100 出头，留一倍余量
EP_SPAN_MAX = 1200     # 单次区间最多跨多少集（防止「死神 1-9999」这种误输）


_QUERY_SPEC_PATTERNS = [
    (re.compile(r"(?:^|\s)(?:4k|2160p|uhd)(?=$|\s)", re.I), "4K"),
    (re.compile(r"(?:^|\s)1080p(?=$|\s)", re.I), "1080P"),
    (re.compile(r"(?:^|\s)(?:hdr10\+?|hdr)(?=$|\s)", re.I), "HDR"),
    (re.compile(r"(?:^|\s)(?:dovi|dolby\s*vision|dv|杜比视界)(?=$|\s)", re.I), "DV"),
    (re.compile(r"(?:^|\s)60\s*fps(?=$|\s)", re.I), "60fps"),
    (re.compile(r"(?:^|\s)remux(?=$|\s)", re.I), "REMUX"),
    (re.compile(r"(?:^|\s)(?:免费|free)(?=$|\s)", re.I), "free"),
    (re.compile(r"(?:^|\s)(?:中字|中文字幕|简繁|双语字幕)(?=$|\s)", re.I), "sub"),
]


def split_query_specs(q):
    """从搜片词中温和剥离独立画质/属性偏好词（如 `凡人修仙传 180-202 4K HDR` → `凡人修仙传 180-202`, ['4K', 'HDR']）。
    只有剥离后主体词长度 >= 2 才生效，避免把片名本身误拆。
    """
    s = (q or "").strip()
    if not s:
        return s, []
    found = []
    cur = s
    for pat, tag in _QUERY_SPEC_PATTERNS:
        if pat.search(cur):
            cand = re.sub(r"\s+", " ", pat.sub(" ", cur)).strip()
            if len(cand) >= 2:
                cur = cand
                if tag not in found:
                    found.append(tag)
    return cur, found


def split_ep_query(q):
    """把「剧名 + 集号/区间」拆成 (剧名, (起, 止))；拆不出来返回 (q, None)。

    为什么需要：一部分站点的关键词搜索不做集号定位。实测结论（2026-10-31）是
    **分剧种、分站点，不能一概而论**：
      · 馒头对「凡人修仙传 185」能回 20 条、全部覆盖 185（它做的是覆盖判断），
        但对「海贼王 500」只回 1 条（那个 401–500 合集包），并不稳定；
      · 馒头对区间完全不认：「凡人修仙传 185-197」回 0 条（只认单个数字）；
      · 公开站（Nyaa/dmhy…）只做标题全文匹配，原词一定搜不到。
    所以拆开的目的是**给每条源各挑一个合适的词**：馒头单集用原词直搜（最省），
    区间和公开站仍用剧名搜全量、再按集号求交集（覆盖该区间的合集包也算命中）。

    单集时返回 (n, n)，调用方用 lo == hi 判断即可，不必区分两种形态。

    支持的写法（实测覆盖）：
        海贼王 500        海贼王 第500集     海贼王 500集    海贼王 E500
        海贼王 1000-1020  海贼王 1000~1020   海贼王 第1000-1020集
        死神 1到50        死神（1-50）        海贼王1000-1020  （区间不要求空格）

    不拆的情况：年份（「沙丘 2021」会是第 2021 集），年份区间（「沙丘 1990-1999」），
    集号超过 2000，跨度超过 1200 集，剧名不足 2 字。
    """
    s = (q or "").strip()
    if not s:
        return s, None

    # ---- 区间优先：找贴在末尾的那段集号区间（后面最多跟一个右括号）----
    hit = None
    for m in _EP_RANGE_TAIL_RE.finditer(s):
        if s[m.end():].strip(" \t）)】]〉>") == "":
            hit = m                      # 取最靠右的那个，别被剧名里的数字骗到
    if hit:
        title = s[:hit.start()].rstrip(_TITLE_TAIL_JUNK).strip()
        lo, hi = int(hit.group("a")), int(hit.group("b"))
        if len(title) >= 2:
            if lo > hi:                  # 「50-1」当 1-50 处理，不报错
                lo, hi = hi, lo
            is_year = 1900 <= lo <= 2100 and 1900 <= hi <= 2100
            if 1 <= lo and hi <= EP_MAX and hi - lo + 1 <= EP_SPAN_MAX and not is_year:
                return title, (lo, hi)

    # ---- 单集 ----
    m = _EP_ONE_Q_RE.match(s)
    if not m:
        return s, None
    title = (m.group("title") or "").strip()
    raw = m.group("e1") or m.group("e2") or m.group("e3")
    if not raw or len(title) < 2:
        return s, None
    ep = int(raw)
    if not (1 <= ep <= EP_MAX) or 1900 <= ep <= 2100:
        return s, None
    return title, (ep, ep)


def _rng_label(rng):
    """(1000, 1020) → 「第 1000 集」/「第 1000–1020 集」，只用于日志和提示。"""
    if not rng:
        return ""
    lo, hi = rng
    return f"第 {lo} 集" if lo == hi else f"第 {lo}–{hi} 集"


def _ep_hit(ep_start, ep_end, rng):
    """判断一个资源覆盖区间的哪一段，返回 (起, 止) 交集，完全不相交返回 None。

    合集包也算命中：401–500 的包对「第 480 集」是命中，对 1000–1020 不是。
    没有集号信息（整季包、认不出命名）返回 None —— 这类由调用方决定留不留。
    """
    if rng is None or ep_start is None:
        return None
    lo, hi = rng
    a = int(ep_start)
    b = int(ep_end) if ep_end else a
    if b < a:                     # 「S01E05-E03」这种写反的，按单集处理
        b = a
    if b < lo or a > hi:
        return None
    return max(a, lo), min(b, hi)


def _compress_ranges(nums):
    """[1005,1006,1007,1010] → 「1005-1007, 1010」，用于缺集提示。"""
    if not nums:
        return ""
    nums = sorted(nums)
    out, a, b = [], nums[0], nums[0]
    for n in nums[1:]:
        if n == b + 1:
            b = n
        else:
            out.append(str(a) if a == b else f"{a}-{b}")
            a = b = n
    out.append(str(a) if a == b else f"{a}-{b}")
    return ", ".join(out)


def search_mteam(q, limit=100, mode="normal", pages=1, want_rng=None, stats=None,
                 alt_query=None, imdb=None):
    """搜馒头，返回 finder 统一结构。未配置密钥时返回空列表（不算错误）。

    **三种策略，由入参决定**（2026-10-31 实测后确定）：

    `plain`（无集号）：只发 1 页 200 条。馒头按上传时间倒序，200 条刚好覆盖最近
    约 9 集；请求数和 100 条时完全一样，耗时只多 0.14s。

    `exact`（单集）：**直接用原词搜**。实测馒头会做「剧名 + 集号」的覆盖判断——
    `凡人修仙传 185` 回 20 条、20 条全是 185（0.86s），而拆成剧名去翻页要 3 页。
    命中够（`MTEAM_EXACT_MIN_HIT`）就一页收手，这是最省的一条路。

    `paged`（区间）：原词这条路走不通（实测 `凡人修仙传 185-197` 回 0 条，馒头
    只认单个数字），所以用剧名翻页，但**页数自适应**：每页记录本批最小的集号，
    够到区间起点 `lo` 就停，不再按固定页数翻满。

    `fallback`：`exact` 原词命中不足时，自动换成 `alt_query`（剧名）重打第 1 页
    再翻页。这条路必须留着——馒头对集号的理解并不稳定（`海贼王 500` 原词只回
    1 条），没有它就等于把「搜得到」变成「一条都没有」。注意**只在「请求成功但
    命中不足」时回退**：超时、限速直接抛错，回退只会把最坏情况拖成十几秒。

    `stats` 传一个 dict 进来会被填上统计（policy/requests/hit/total/rows/
    truncated），调用方据此告诉用户「没找全是因为只翻了 N 页」而不是「网站没有」。

    `mode` 选分区：`normal` = 综合（缺省），`adult` = 成人。分区之间是两套分类号，
    见 MTEAM_ADULT_CATS 上面那段说明。
    """
    if not MTEAM_API_KEY:
        return []
    adult = str(mode).lower() == "adult"
    size = min(int(limit or MTEAM_PAGE_SIZE), MTEAM_PAGE_SIZE)
    exact = bool(want_rng and want_rng[0] == want_rng[1])
    if want_rng is None:
        policy = "plain"
    else:
        policy = "exact" if exact else "paged"

    term = q
    rows, total, page = [], None, 1
    max_pages = max(1, int(pages or 1))
    reqs, hit_n = 0, 0
    first_hit = None       # 回退前原词的命中数，只用于日志（回退后会继续累加）
    found = set()          # 本批资源真正覆盖到的集号（合集包会一下子覆盖一大片）
    downgraded = False
    t0 = time.time()

    def fetch(pg_no):
        """打一页。pageSize 被站方拒收时降一档重试一次（同样的参数重试没意义）。"""
        nonlocal size, downgraded, reqs
        payload = {
            "keyword": term,
            "categories": [],          # 空 = 不限制分类，与前端「全部源」一致
            "pageNumber": pg_no,
            "pageSize": size,
            "visible": 1,
            "mode": "adult" if adult else "normal",
        }
        if imdb:
            payload["imdb"] = str(imdb).strip()
            if not term:
                payload["sortField"] = "CREATED_DATE"
                payload["sortDirection"] = "DESC"
        # ★ 预算 20s→45s。实测馒头在 Cloudflare 后面，TCP 0.3~15s 抖动、TLS 1~5s，
        # 一次搜索要 9~11 秒；20 秒预算等于只给一次机会，撞上慢 IP 就整源报
        # 「handshake timeout」（用户看到的就是「馒头搜不到了」）。45 秒够
        # 「慢但成功」的一次 + 一次重试，又不会无限拖。
        reqs += 1
        try:
            return _mteam_call("/api/torrent/search", payload,
                               timeout=18, tries=2, budget=45)
        except MteamBadParam:
            if downgraded or size <= MTEAM_PAGE_FALLBACK:
                raise
            print(f"[find-helper] 馒头不接受 pageSize={size}，"
                  f"降到 {MTEAM_PAGE_FALLBACK} 重试", flush=True)
            size, downgraded = MTEAM_PAGE_FALLBACK, True
            payload["pageSize"] = size
            reqs += 1
            return _mteam_call("/api/torrent/search", payload,
                               timeout=18, tries=2, budget=45)

    while page <= max_pages:
        data = fetch(page)
        chunk = (data or {}).get("data") if isinstance(data, dict) else None
        if not chunk:
            # 原词一条都没有 —— 馒头不认识「剧名 + 集号」时就是这种表现（冷门剧、
            # 集号写法不常见）。这里必须换成剧名再打一次，否则整源会被判成
            # 「没资源」，比不优化前更差。
            if policy == "exact" and page == 1 and alt_query and alt_query != term:
                term = alt_query
                policy = "fallback"
                first_hit = hit_n
                total = None
                continue               # page 不 ++，用剧名重打第 1 页
            break
        rows.extend(chunk)
        if isinstance(data, dict):
            try:
                total = int(data.get("total") or 0)
            except (TypeError, ValueError):
                total = None

        if policy == "plain":
            break                      # 普通搜索只取第一页

        # 逐条算「覆盖了目标区间的哪一段」：既用于命中计数，也用于判断
        # 「这 11 集还差哪几集」——自适应翻页就靠它。
        # ★ 试过两种更省事的判据，都被馒头的数据形态否掉：
        #   ① 看「本批最小 ep_start」——合集包 EP01-EP197 的 ep_start 恒为 1，
        #      一进来就把「已经够到目标集」判成真，区间永远只翻 1 页；
        #   ② 看「本批最小单集号」——馒头结果里混着单独重发的老集（第 1 页就
        #      冒出 S01E13 / S01E18），照样误判成「已经翻过头了」。
        # 只有「目标集真的被覆盖了几成」这一件事是可靠的。
        for r in chunk:
            if not isinstance(r, dict):
                continue
            ep = episode_info(r.get("name") or "")
            hit = _ep_hit(ep["ep_start"], ep["ep_end"], want_rng)
            if hit:
                hit_n += 1
                found.update(range(hit[0], hit[1] + 1))

        # 单集：原词命中了就直接收手（实测 20 条全命中，一页 0.86s）
        if policy == "exact" and hit_n >= MTEAM_EXACT_MIN_HIT:
            break

        # 单集但原词命中不足 → 换剧名重打第 1 页。不清空已有结果：那几条可能是
        # 唯一覆盖该集的资源（海贼王 500 只回 1 条 401–500 的包），留着还有用，
        # harvest 会按种子 id 去重。
        if policy == "exact" and page == 1 and alt_query and alt_query != term:
            term = alt_query
            policy = "fallback"
            first_hit = hit_n
            total = None
            continue                   # page 不 ++，用新词重打第 1 页

        # 区间/回退：目标那几集覆盖到六成就停，不按固定页数翻满。
        # 追更场景（185-197）第 1 页就 100% 覆盖，省掉两页；老区间才会往下翻。
        if policy in ("paged", "fallback"):
            need = want_rng[1] - want_rng[0] + 1
            cov = len([e for e in found if want_rng[0] <= e <= want_rng[1]])
            if cov >= need * MTEAM_RANGE_ENOUGH:
                break
        # 用「已拿到的行数」判断翻完，不用 page*size：站方实际返回可能少于
        # pageSize（末页、或过滤掉不可见种子），乘出来的数会提前把翻页掐掉。
        if total and len(rows) >= total:
            break
        if time.time() - t0 > 40:
            print(f"[find-helper] 馒头翻页到第 {page} 页用了 "
                  f"{int(time.time() - t0)}s，剩余页跳过（共 {total} 条）", flush=True)
            break
        page += 1

    secs = int(time.time() - t0)
    if policy == "exact":
        print(f"[find-helper] 馒头原词直搜「{q}」{_rng_label(want_rng)}："
              f"{reqs} 次 / {len(rows)} 条 / {secs}s", flush=True)
    elif policy == "fallback":
        print(f"[find-helper] 馒头原词只命中 {first_hit or 0} 条（不够用）→ "
              f"回退剧名「{term}」翻页{_rng_label(want_rng)}："
              f"{reqs} 次 / {len(rows)} 条 / {secs}s", flush=True)
    elif policy == "paged":
        print(f"[find-helper] 馒头定向搜「{term}」{_rng_label(want_rng)}："
              f"翻 {reqs} 页 / {len(rows)} 条 / {secs}s", flush=True)

    if stats is not None:
        # 「结果可能不全」只在**真的缺集**时才提示。不能用 `total > len(rows)` 一刀切：
        # 站点上常有几百条不相干资源（凡人修仙传 total=1075，我们只取 200 条），
        # 但目标那 13 集已经全在里面了，还报「可能不全」就是误报。
        covered_all = bool(want_rng) and all(
            e in found for e in range(want_rng[0], want_rng[1] + 1))
        truncated = bool(total and total > len(rows)) and not covered_all
        stats.update({"pages": reqs, "total": total, "rows": len(rows),
                      "truncated": truncated, "policy": policy,
                      "requests": reqs, "hit": hit_n,
                      "covered": len([e for e in found
                                      if want_rng and want_rng[0] <= e <= want_rng[1]])})
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        title = (r.get("name") or "").strip()
        tid = str(r.get("id") or "").strip()
        if not title or not tid:
            continue
        st = r.get("status") or {}
        cid = str(r.get("category") or "")
        if adult:
            cat_key, cat_label, kind = MTEAM_ADULT_CATS.get(cid, MTEAM_ADULT_CAT)
        else:
            cat_key, cat_label, kind = MTEAM_CATS.get(cid, DEFAULT_CAT + ("other",))
        # 站内已经标过「中字」（labelsNew 是新版数组，老站给 labels 数字串，这里
        # 只看新版数组 + hasChineseSubtitle 布尔）。标题里没写中字时用它补一个，
        # 免得用户以为这条没字幕。
        sub = sub_info(title)
        labs = [str(x) for x in (r.get("labelsNew") or [])]
        sub_official = ("中字" in labs or "中文字幕" in labs or bool(r.get("hasChineseSubtitle")))
        if not sub["zh"] and sub_official:
            sub = {"zh": "chs", "hard": False, "label": "中字（站内标）"}
        discount = str(st.get("discount") or "")
        promo = st.get("promotionRule") or {}
        if promo.get("discount"):
            discount = str(promo.get("discount"))
        # 免费商城（mallSingleFree）：有人花魔力给这个种子买了 N 天全站免费。免费
        # 写在这个独立字段里，status.discount 不会变 —— 网页显示「免费」而我们
        # 显示 50% 的差异就是它。生效中（ONGOING）就当免费；时间解析失败也信
        # 站方的 ONGOING 状态，别因为本地时钟问题把免费标没了。
        msf = st.get("mallSingleFree")
        if isinstance(msf, dict) and msf.get("status") == "ONGOING":
            try:
                e = time.mktime(time.strptime(msf["endDate"], "%Y-%m-%d %H:%M:%S"))
                if e >= time.time():
                    discount = "FREE"
            except (KeyError, TypeError, ValueError):
                discount = "FREE"
        ep = episode_info(title)
        # 定向搜集：算出这条覆盖目标区间的哪一段（合集包 401–500 对第 480 集算命中，
        # 对 1000–1020 不算）。hit=None 表示不覆盖或没标集号，由前端区分展示。
        hit = _ep_hit(ep["ep_start"], ep["ep_end"], want_rng)
        try:
            size_bytes = int(r.get("size") or 0)
        except (TypeError, ValueError):
            size_bytes = 0
        adult_tag = MTEAM_ADULT_SUBLABELS.get(cid, "") if adult else ""
        # 过滤掉已单独用 sub_label 展示的「中字」，保留「AI破解」「无码」「流出」「自购」等官方站标签
        extra_labels = [lb for lb in labs if lb and lb not in ("中字", "中文字幕")]
        small_descr = str(r.get("smallDescr") or "").strip()
        # 成人资源在搜索阶段即按番号/站内分类推荐到具体二级目录（adult/movies、adult/里番等）
        if adult:
            _adult_leaf = organizer.classify_adult_leaf(title, adult_tag or cat_label)
            _cat_path = f"adult/{_adult_leaf}" if _adult_leaf else "adult"
        else:
            _cat_path = organizer.leaf_of(cat_key, None)
        out.append({
            "source": "馒头·成人" if adult else "馒头",
            "kind": kind,
            "group": cat_key,
            "category": cat_label,
            "adult_tag": adult_tag,
            "labels": extra_labels,
            "small_descr": small_descr,
            "cat_path": _cat_path,
            "cat_name": cat_label,
            "cat_key": cat_key,
            "adult": adult,
            "title": title,
            "size": human_size(size_bytes) if size_bytes else "-",
            "size_bytes": size_bytes,
            "seeders": int(st.get("seeders") or 0),
            "leechers": int(st.get("leechers") or 0),
            # 占位：点下载时才由 mteam_torrent 取种并上传 qB（见上面约束 2/3）
            "url": "mteam:" + tid,
            "page": f"https://kp.m-team.cc/detail/{tid}",
            "uploader": (r.get("team") or ""),
            "info_hash": "",
            # 去重键：没有 infoHash 时不能退回标题，否则同名的公开站种子会把这条
            # 顶掉（harvest 按 key 去重，先到先得）
            "key": "mt:" + tid,
            "discount": MTEAM_DISCOUNT.get(discount, ""),
            "free": discount in ("FREE", "_2X_FREE"),
            "show": ep["show"],
            "season": ep["season"],
            "ep_start": ep["ep_start"],
            "ep_end": ep["ep_end"],
            "is_pack": ep["is_pack"],
            # 定向搜集时前端据此标「覆盖 1000–1003（4 集）」：合集包也算命中
            "hit_ep": hit is not None,
            "hit_lo": hit[0] if hit else None,
            "hit_hi": hit[1] if hit else None,
            "hit_n": (hit[1] - hit[0] + 1) if hit else 0,
            "sub_zh": sub["zh"],
            "sub_label": sub["label"],
            "sub_hard": sub["hard"],
            "sub_official": sub_official,
            "standard": str(r.get("standard") or ""),
            "imdb": str(r.get("imdb") or "").strip(),
        })
    return out


def mteam_dl_url(tid, timeout=12):
    """按种子 id 换一条带签名的 .torrent 下载地址（每次现取，不退避不缓存）。"""
    # 取种只认表单；同样受 Cloudflare 握手抖动影响，给一次重试。
    # 预算 18s：内部已按边缘 IP 并发，正常 1.2~1.4s 就回，别留 35s 让失败时干等。
    data = _mteam_call("/api/torrent/genDlToken", form={"id": str(tid)},
                       timeout=timeout, tries=2, budget=18)
    if isinstance(data, str) and data.strip():
        u = data.strip()
        return u if u.startswith("http") else f"{MTEAM_BASE}/api/rss/dlv2?token={urllib.parse.quote(u)}"
    raise RuntimeError("取种接口没有返回下载地址")


# ---- 自己读 .torrent（选集用）------------------------------------------------
# qB 的 fetchMetadata 只认磁力，喂它 http 直链会返回 {}（实测 qB 5.3.0），
# 所以馒头这条路的文件列表我们自己解析：把 .torrent 抓下来读 info 段就够了，
# 顺带拿到 infoHash（入队后按它精确定位，不必靠「前后 hash 差集」猜）。
_MT_CACHE = {}       # tid -> {t, url, info_hash, name, files}
_MT_TTL = 120        # 签名地址有时效，缓存只用来接住「列表→选集」这一下

# ---- .torrent 落盘缓存 --------------------------------------------------------
# ★ 2026-11-01 实测：馒头对**同一个种子**有硬配额 ——
#     `{"code":"1","data":null,"message":"相同种子当天最多下载10次"}`
#   （HTTP 200 + 72 字节 JSON，所以会被当成「返回的不是 .torrent」）。
#   而「解析中… 取种失败」这条路上，一次点击就消耗 3 次（原来重试 3 轮），
#   点两下就把当天的额度烧完，之后无论怎么重试都只能失败。
#   解法：**只要成功拿到过一次，就永久存到磁盘**。同一个 tid 第二次起完全
#   不碰馒头，配额只花一次；重装容器也不丢（在 /data/.finder 下）。
_MT_SEED_DIR = os.path.join(organizer.STATE_DIR, "torrents")

# 配额/权限类拒绝：换签名重试没有任何意义，只会把额度继续烧掉
_MT_BIZ_HINTS = ("相同种子", "最多下载", "次数已达", "次數已達", "無權限", "无权限",
                 "已下架", "已删除", "不存在")


class MteamBizError(RuntimeError):
    """馒头业务层拒绝（配额/权限/审核）——重试无用，必须原样告诉用户。"""


def _mt_seed_path(tid):
    return os.path.join(_MT_SEED_DIR, "%s.torrent" % str(tid))


def _mt_seed_read(tid):
    """读落盘的 .torrent；没有或损坏返回 b""。"""
    p = _mt_seed_path(tid)
    try:
        if os.path.isfile(p):
            with open(p, "rb") as fh:
                raw = fh.read()
            return raw if raw[:1] == b"d" else b""
    except OSError:
        pass
    return b""


def _mt_seed_write(tid, raw):
    try:
        os.makedirs(_MT_SEED_DIR, exist_ok=True)
        tmp = _mt_seed_path(tid) + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(raw)
        os.replace(tmp, _mt_seed_path(tid))   # 原子替换，半截文件不会被读到
    except OSError as exc:
        print(f"[find-helper] 种子缓存落盘失败 tid={tid}：{exc}", flush=True)


def _mt_body_error(raw):
    """dlv2 返回的不是种子时，尽量把馒头给的中文原因挖出来。

    馒头无论成功失败都回 HTTP 200，靠 body 区分：bencode 是种子，
    JSON 就是错误。原文形如
        {"code":"1","data":null,"message":"相同种子当天最多下载10次"}
    """
    txt = raw[:800].decode("utf-8", "ignore").strip()
    if not txt.startswith("{"):
        return ""
    try:
        d = json.loads(txt)
    except ValueError:
        return ""
    if not isinstance(d, dict):
        return ""
    return str(d.get("message") or "").strip()


def _benc_end(buf, i):
    """跳过一个 bencode 值，返回它的结束位置（不构造对象）。"""
    c = buf[i:i + 1]
    if c == b"i":
        return buf.index(b"e", i) + 1
    if c in (b"l", b"d"):
        i += 1
        while buf[i:i + 1] != b"e":
            i = _benc_end(buf, i)
        return i + 1
    j = buf.index(b":", i)
    return j + 1 + int(buf[i:j])


def _benc_decode(buf, i):
    """最小 bencode 解码：只处理我们需要的 dict/list/str/int。"""
    c = buf[i:i + 1]
    if c == b"i":
        j = buf.index(b"e", i)
        return int(buf[i + 1:j]), j + 1
    if c == b"l":
        i += 1
        out = []
        while buf[i:i + 1] != b"e":
            v, i = _benc_decode(buf, i)
            out.append(v)
        return out, i + 1
    if c == b"d":
        i += 1
        out = {}
        while buf[i:i + 1] != b"e":
            k, i = _benc_decode(buf, i)
            v, i = _benc_decode(buf, i)
            out[k] = v
        return out, i + 1
    j = buf.index(b":", i)
    return buf[j + 1:j + 1 + int(buf[i:j])], j + 1 + int(buf[i:j])


def torrent_meta(raw):
    """从 .torrent 读出 (infoHash, name, files)。

    infoHash 必须对 **info 段的原始字节** 求 sha1 —— 解码再编码会因为键序/
    整数写法不同算出另一个 hash，qB 就找不到这个种子。
    """
    i = 1 if raw[:1] == b"d" else 0
    info_raw = None
    info = {}
    while i < len(raw) and raw[i:i + 1] != b"e":
        k, i = _benc_decode(raw, i)
        start = i
        end = _benc_end(raw, i)
        if k == b"info":
            info_raw = raw[start:end]
            info, _ = _benc_decode(raw, start)
        i = end
    ih = hashlib.sha1(info_raw).hexdigest() if info_raw else ""
    if not isinstance(info, dict):
        info = {}
    # 注意：bencode 的 dict 键是 **bytes**，用 str 取会静默拿到 None
    raw_name = info.get(b"name")
    name = raw_name.decode("utf-8", "ignore") if isinstance(raw_name, bytes) else ""
    files = []
    fl = info.get(b"files")
    if isinstance(fl, list):
        for idx, f in enumerate(fl):
            if not isinstance(f, dict):
                continue
            path = f.get(b"path") or []
            pname = "/".join(p.decode("utf-8", "ignore") if isinstance(p, bytes) else str(p)
                             for p in path)
            files.append({"index": idx, "name": pname or name,
                          "size": int(f.get(b"length") or 0)})
    elif info.get(b"length"):
        files.append({"index": 0, "name": name, "size": int(info[b"length"])})
    return ih, name, files


# ---------------------------------------------------------------- 刷流支撑
# brush.py 只认「原始行」，字段解析/打分都在它那儿做，这里负责两件事：
# 把「最新免费种」拿回来、把账号总账拿回来。
def mteam_torrent_detail(tid, timeout=10):
    """查询单颗馒头种子详情（含 status.discount / discountEndTime / mallSingleFree / promotionRule）。"""
    tid_s = str(tid or "").strip()
    if not tid_s.isdigit() or not MTEAM_API_KEY:
        return None
    data = _mteam_call("/api/torrent/detail", {"id": tid_s}, timeout=timeout, tries=2, budget=20)
    return data if isinstance(data, dict) else None


def mteam_brush_search(mode="normal", page=1, size=100, sort_field="CREATED_DATE", sort_dir="DESC"):
    """按指定排序取一页免费种。mode=normal/adult 两个分区各算一页。

    ★ 三个参数是实测出来的，缺一不可：
      · `discount=FREE` 服务端过滤（不传就得自己翻几百条再筛）
      · `sortField=CREATED_DATE` + `sortDirection=DESC`（抢上传：最新发布）
        或 `sortField=SEEDERS` + `sortDirection=ASC`（刷时魔：冷门少做种免费老种）
      · `mode` 不传永远只搜综合区（成人区是独立分区）
    返回原始行列表；接口报错/限速直接抛给 brush，由它记进错误栏。
    """
    sf = str(sort_field or "CREATED_DATE").strip().upper()
    sd = str(sort_dir or "DESC").strip().upper()
    if sf not in ("CREATED_DATE", "SEEDERS", "LEECHERS", "SIZE"):
        sf = "CREATED_DATE"
    if sd not in ("ASC", "DESC"):
        sd = "DESC"
    payload = {
        "keyword": "", "categories": [], "pageNumber": int(page or 1),
        "pageSize": int(size or 100), "visible": 1, "mode": mode,
        "discount": "FREE",
        "sortField": sf, "sortDirection": sd,
    }
    data = _mteam_call("/api/torrent/search", payload, timeout=20, tries=2, budget=45)
    rows = (data or {}).get("data") or []
    return rows if isinstance(rows, list) else []


def mteam_latest_search(mode="normal", page=1, size=100):
    """订阅「最新列表」通道专用：按发布时间倒序取最新种子，**不带 discount=FREE 过滤**。

    与 mteam_brush_search 独立：刷流只要免费种，订阅需要覆盖所有新发资源。
    返回归一化后的标准行列表（含 imdb / standard / sub_official / small_descr）。
    """
    if not MTEAM_API_KEY:
        return []
    adult = str(mode).lower() == "adult"
    payload = {
        "keyword": "", "categories": [], "pageNumber": int(page or 1),
        "pageSize": int(size or 100), "visible": 1,
        "mode": "adult" if adult else "normal",
        "sortField": "CREATED_DATE", "sortDirection": "DESC",
    }
    data = _mteam_call("/api/torrent/search", payload, timeout=20, tries=2, budget=40)
    rows = (data or {}).get("data") or []
    if not isinstance(rows, list):
        return []
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        title = (r.get("name") or "").strip()
        tid = str(r.get("id") or "").strip()
        if not title or not tid:
            continue
        st = r.get("status") or {}
        cid = str(r.get("category") or "")
        if adult:
            cat_key, cat_label, kind = MTEAM_ADULT_CATS.get(cid, MTEAM_ADULT_CAT)
        else:
            cat_key, cat_label, kind = MTEAM_CATS.get(cid, DEFAULT_CAT + ("other",))
        sub = sub_info(title)
        labs = [str(x) for x in (r.get("labelsNew") or [])]
        sub_official = ("中字" in labs or "中文字幕" in labs or bool(r.get("hasChineseSubtitle")))
        if not sub["zh"] and sub_official:
            sub = {"zh": "chs", "hard": False, "label": "中字（站内标）"}
        discount = str(st.get("discount") or "")
        promo = st.get("promotionRule") or {}
        if promo.get("discount"):
            discount = str(promo.get("discount"))
        msf = st.get("mallSingleFree")
        if isinstance(msf, dict) and msf.get("status") == "ONGOING":
            try:
                e = time.mktime(time.strptime(msf["endDate"], "%Y-%m-%d %H:%M:%S"))
                if e >= time.time():
                    discount = "FREE"
            except (KeyError, TypeError, ValueError):
                discount = "FREE"
        ep = episode_info(title)
        try:
            size_bytes = int(r.get("size") or 0)
        except (TypeError, ValueError):
            size_bytes = 0
        out.append({
            "source": "馒头·成人" if adult else "馒头",
            "kind": kind,
            "cat_key": cat_key,
            "adult": adult,
            "title": title,
            "small_descr": str(r.get("smallDescr") or "").strip(),
            "size": human_size(size_bytes) if size_bytes else "-",
            "size_bytes": size_bytes,
            "seeders": int(st.get("seeders") or 0),
            "leechers": int(st.get("leechers") or 0),
            "url": "mteam:" + tid,
            "page": f"https://kp.m-team.cc/detail/{tid}",
            "info_hash": "",
            "key": "mt:" + tid,
            "discount": MTEAM_DISCOUNT.get(discount, ""),
            "free": discount in ("FREE", "_2X_FREE"),
            "show": ep["show"],
            "season": ep["season"],
            "ep_start": ep["ep_start"],
            "ep_end": ep["ep_end"],
            "is_pack": ep["is_pack"],
            "sub_zh": sub["zh"],
            "sub_label": sub["label"],
            "sub_hard": sub["hard"],
            "sub_official": sub_official,
            "standard": str(r.get("standard") or ""),
            "imdb": str(r.get("imdb") or "").strip(),
        })
    return out


def _sub_search_source(src_id, query, imdb=None):
    """订阅单源搜索适配：通过 PT_REGISTRY 动态路由到对应 PT 站点适配器（内置馒头 / 馒头·成人）。"""
    sid = str(src_id or "").strip()
    if not sid:
        return []
    hit = PT_REGISTRY.resolve_source(sid)
    if hit is None:
        return []
    adapter, entry = hit
    if not adapter.is_enabled():
        return []
    return adapter.search(
        query,
        source_id=entry.id,
        imdb_id=str(imdb or ""),
        mode="adult" if entry.adult else "normal",
        page_size=MTEAM_PAGE_SIZE,
    )


# 注册内置 M-Team（馒头）PT 站点适配器（后续新增其他 PT 站直接在此或插件加载点注册）
PT_REGISTRY.register(
    MTeamAdapter(
        is_enabled_fn=lambda: bool(MTEAM_API_KEY),
        search_fn=lambda q, mode="normal", imdb="", page_size=MTEAM_PAGE_SIZE: search_mteam(
            q, page_size, mode=mode, imdb=imdb
        ),
    )
)


_SUB_QB_CACHE = {"ts": 0.0, "torrents": None, "inflight": False}
_SUB_QB_LOCK = threading.Lock()
_SUB_QB_TTL = 15.0


def _sub_qb_fetch_sync():
    """同步拉取 qB 种子精简快照：hash -> {progress, state, dlspeed}。失败返回 None。"""
    try:
        raw = QB_CLIENT.call("/api/v2/torrents/info")
        if raw is None:
            return None
        items = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
        if not isinstance(items, list):
            return None
        out = {}
        for t in items:
            if not isinstance(t, dict) or not t.get("hash"):
                continue
            h = str(t["hash"]).lower()
            try:
                prog = float(t.get("progress") or 0.0)
            except (TypeError, ValueError):
                prog = 0.0
            out[h] = {
                "progress": max(0.0, min(1.0, prog)),
                "state": str(t.get("state") or ""),
                "dlspeed": int(t.get("dlspeed") or 0),
            }
        return out
    except Exception:          # noqa: BLE001
        return None


def _sub_qb_refresh_async():
    with _SUB_QB_LOCK:
        if _SUB_QB_CACHE["inflight"]:
            return
        _SUB_QB_CACHE["inflight"] = True

    def _run():
        try:
            info = _sub_qb_fetch_sync()
            with _SUB_QB_LOCK:
                if info is not None:
                    _SUB_QB_CACHE["torrents"] = info
                    _SUB_QB_CACHE["ts"] = time.time()
        finally:
            with _SUB_QB_LOCK:
                _SUB_QB_CACHE["inflight"] = False

    threading.Thread(target=_run, name="sub-qb-sync", daemon=True).start()


def _sub_qb_info():
    """非阻塞返回 qB 种子精简状态表：hash -> {progress, state, dlspeed}（15s SWR 缓存）。"""
    now = time.time()
    with _SUB_QB_LOCK:
        info = _SUB_QB_CACHE["torrents"]
        stale = (now - _SUB_QB_CACHE["ts"]) >= _SUB_QB_TTL
    if stale:
        _sub_qb_refresh_async()
    return dict(info) if info is not None else None


def _sub_qb_hashes():
    """兼容接口：返回 qB 当前所有种子 hash 集合。"""
    info = _sub_qb_info()
    return set(info.keys()) if info is not None else None


def _sub_ledger_hashes():
    try:
        ledger = resource_ledger.get_default_ledger()
        rows = ledger.list_resources(limit=5000) or []
        out = set()
        for r in rows:
            if not isinstance(r, dict):
                continue
            h = str(r.get("qb_hash") or r.get("info_hash") or "").strip().lower()
            if h:
                out.add(h)
        return out
    except Exception:          # noqa: BLE001
        return set()


def _sub_tmdb_enrich(tmdb_id, kind="movie", season=None):
    """订阅创建时补齐 IMDb ID、原名、别名、总集数、已播集数、播出日期与完结状态。"""
    out = {}
    mt = "tv" if str(kind).lower() in ("tv", "series", "anime") else "movie"
    tid = str(tmdb_id or "").strip()
    if not tid or not tid.isdigit() or not organizer.TMDB_API_KEY:
        return out
    try:
        d, _ = organizer._tmdb_get_json(
            f"/{mt}/{tid}?{organizer._tmdb_qs({'append_to_response': 'external_ids,alternative_titles'})}"
        )
        if isinstance(d, dict):
            ext = d.get("external_ids") or {}
            if ext.get("imdb_id"):
                out["imdb_id"] = str(ext["imdb_id"]).strip()
            orig = d.get("original_name") or d.get("original_title") or ""
            if orig:
                out["original_title"] = str(orig).strip()
            if d.get("poster_path"):
                out["poster"] = "/t/p/w342" + str(d["poster_path"])
            dt = d.get("first_air_date") or d.get("release_date") or ""
            if dt and len(dt) >= 4:
                out["year"] = dt[:4]
            if d.get("status"):
                out["tv_status"] = str(d["status"])
            alts = []
            alt_box = d.get("alternative_titles") or {}
            _ok_regions = {"CN", "TW", "HK", "SG", "US", "GB", "JP", ""}
            for it in (alt_box.get("results") or alt_box.get("titles") or []):
                if not isinstance(it, dict) or not it.get("title"):
                    continue
                reg = str(it.get("iso_3166_1") or "").upper()
                t0 = str(it["title"]).strip()
                if reg not in _ok_regions:
                    continue
                # 仅保留中/日/英字符构成的常用别名，剔除阿拉伯/西里尔等无关译名
                if not re.fullmatch(r"[\u0020-\u007e\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff·：:！!？?]+", t0):
                    continue
                if t0 and t0 not in alts:
                    alts.append(t0)
                if len(alts) >= 10:
                    break
            if alts:
                out["aliases"] = alts
    except Exception:          # noqa: BLE001
        pass

    if mt == "tv":
        sn_list = []
        if season not in (None, "") and int(season) > 0:
            sn_list = [int(season)]
        else:
            # 不限季模式：总集数取 TMDB number_of_episodes，并拉取最新一季的分集日期用于热/温档判定
            if isinstance(d, dict):
                if d.get("number_of_episodes"):
                    out["total_episodes"] = int(d["number_of_episodes"])
                raw_seasons = [
                    int(s.get("season_number") or 0)
                    for s in (d.get("seasons") or [])
                    if isinstance(s, dict) and int(s.get("season_number") or 0) > 0
                ]
                if raw_seasons:
                    sn_list = [max(raw_seasons)]
            if not sn_list:
                sn_list = [1]

        try:
            sres = organizer.tmdb_season(tid, sn_list[0]) or {}
            eps = (sres.get("season") or {}).get("episodes") or []
            if eps:
                today_s = time.strftime("%Y-%m-%d")
                air_dates = {}
                aired = 0
                max_aired_ep = 0
                for e in eps:
                    en = int(e.get("e") or 0)
                    ed = str(e.get("d") or "").strip()
                    if en > 0:
                        if ed:
                            air_dates[str(en)] = ed
                            if ed <= today_s:
                                aired += 1
                                if en > max_aired_ep:
                                    max_aired_ep = en
                if season not in (None, "") and int(season) > 0:
                    out["total_episodes"] = len(eps)
                    out["aired_episodes"] = aired
                else:
                    out["total_episodes"] = max(int(out.get("total_episodes") or 0), max((int(e.get("e") or 0) for e in eps), default=0))
                    out["aired_episodes"] = max_aired_ep or aired
                out["air_dates"] = air_dates
        except Exception:      # noqa: BLE001
            pass
    return out


_SUB_LOCAL_CACHE = {"ts": 0.0, "index": None, "inflight": False}
_SUB_LOCAL_LOCK = threading.Lock()
_SUB_LOCAL_TTL = 15.0


def _sub_local_build_index():
    """把 organizer._state['organized'] 预索引为 O(1) 查询结构。

    在后台线程执行，绝不让 GET /api/subs 在 HTTP 线程里苦等 organizer._lock（盘扫描时可持锁 5~10 秒）。
    """
    try:
        with organizer._lock:
            items = list((organizer._state.get("organized") or {}).items())
    except Exception:          # noqa: BLE001
        return None

    by_tmdb = {}   # (mt, tid) -> {"owned": bool, "seasons": {sn: set}, "all_eps": set}
    by_name = {}   # (mt, norm_name) -> same

    def _slot(table, key):
        s = table.get(key)
        if s is None:
            s = {"owned": False, "seasons": {}, "all_eps": set()}
            table[key] = s
        return s

    for _k, v in items:
        if not isinstance(v, dict):
            continue
        m = v.get("meta") if isinstance(v.get("meta"), dict) else {}
        rec_tid = str(m.get("tmdb_id") or "").strip()
        rec_kind = str(m.get("kind") or v.get("kind") or "").lower()
        if rec_kind in ("tv", "series", "anime"):
            mt = "tv"
        elif rec_kind in ("movie", "movies"):
            mt = "movie"
        else:
            continue

        files = v.get("files") or []
        active_files = [
            f for f in files
            if isinstance(f, dict) and str(f.get("state") or "").lower() not in ("deleted", "missing", "removed")
        ]
        targets = []
        if rec_tid:
            targets.append(_slot(by_tmdb, (mt, rec_tid)))
        for nm in (m.get("title"), m.get("original")):
            nn = _norm(nm)
            if len(nn) >= 2:
                targets.append(_slot(by_name, (mt, nn)))
        if not targets:
            continue

        if mt == "movie":
            if active_files or not files:
                for slot in targets:
                    slot["owned"] = True
            continue

        for f in active_files:
            to_p = str(f.get("to") or "")
            from_p = str(f.get("from") or "")
            base_to = os.path.basename(to_p)
            ep = episode_info(base_to) if base_to else {}
            if ep.get("ep_start") is None and from_p:
                ep = episode_info(os.path.basename(from_p))
            fs = ep.get("season")
            if fs is None and to_p:
                ms = re.search(r"Season\s*(\d+)", to_p, re.I)
                if ms:
                    fs = int(ms.group(1))
            e1 = ep.get("ep_start")
            e2 = ep.get("ep_end") if ep.get("ep_end") is not None else e1
            if e1 is not None:
                rng = range(int(e1), min(int(e2), int(e1) + 500) + 1)
                for slot in targets:
                    slot["owned"] = True
                    slot["all_eps"].update(rng)
                    if fs is not None:
                        slot["seasons"].setdefault(int(fs), set()).update(rng)
    return {"by_tmdb": by_tmdb, "by_name": by_name}


def _sub_local_refresh_async():
    with _SUB_LOCAL_LOCK:
        if _SUB_LOCAL_CACHE["inflight"]:
            return
        _SUB_LOCAL_CACHE["inflight"] = True

    def _run():
        try:
            idx = _sub_local_build_index()
            with _SUB_LOCAL_LOCK:
                if idx is not None:
                    _SUB_LOCAL_CACHE["index"] = idx
                    _SUB_LOCAL_CACHE["ts"] = time.time()
        finally:
            with _SUB_LOCAL_LOCK:
                _SUB_LOCAL_CACHE["inflight"] = False

    threading.Thread(target=_run, name="sub-local-sync", daemon=True).start()


def _sub_local_owned(tmdb_id=None, kind="movie", season=None, title="", aliases=None):
    """非阻塞 O(1) 查询本地片库已入库影片或剧集集号（15s SWR 预索引缓存）。"""
    now = time.time()
    with _SUB_LOCAL_LOCK:
        idx = _SUB_LOCAL_CACHE["index"]
        stale = (now - _SUB_LOCAL_CACHE["ts"]) >= _SUB_LOCAL_TTL
    if idx is None:
        # 仅首次冷启动未预热时同步构建一次
        idx = _sub_local_build_index()
        if idx is not None:
            with _SUB_LOCAL_LOCK:
                _SUB_LOCAL_CACHE["index"] = idx
                _SUB_LOCAL_CACHE["ts"] = time.time()
    elif stale:
        _sub_local_refresh_async()

    if not idx:
        return {"owned": False, "episodes": []}

    mt = "tv" if str(kind or "movie").lower() in ("tv", "series", "anime") else "movie"
    tid_str = str(tmdb_id).strip() if tmdb_id not in (None, "") else ""
    want_season = None
    if mt == "tv" and season not in (None, ""):
        try:
            sv = int(season)
            want_season = sv if sv > 0 else None
        except (TypeError, ValueError):
            want_season = None

    slot = None
    if tid_str:
        slot = idx["by_tmdb"].get((mt, tid_str))
    if slot is None:
        for nm in [title] + list(aliases or []):
            nn = _norm(nm)
            if len(nn) >= 2 and (mt, nn) in idx["by_name"]:
                slot = idx["by_name"][(mt, nn)]
                break
    if not slot:
        return {"owned": False, "episodes": []}
    if mt == "movie":
        return {"owned": bool(slot["owned"]), "episodes": []}
    eps = slot["seasons"].get(want_season, set()) if want_season is not None else slot["all_eps"]
    return {"owned": len(eps) > 0, "episodes": sorted(eps)}


def _check_mteam_ratio_guard(tid, is_free_hint=None):
    """M-Team 低分享率防封号保护：
    - 仅作用于 M-Team 收费（非 FREE / 非 2XFREE）资源；免费种与刷流永久放行；
    - 新号（downloaded <= 0）、保护线 <= 0、或站方接口异常时不误杀；
    - 触发拦截返回结构化 dict（含 code='ratio_guard_blocked'、ratio、min_ratio），放行返回 None。
    """
    try:
        min_ratio = float((brush.config() or {}).get("min_share_ratio") or 0.0)
    except (TypeError, ValueError):
        min_ratio = 0.3
    if min_ratio <= 0:
        return None
    try:
        acc = mteam_account(max_age=120)
    except Exception:      # noqa: BLE001
        return None
    if not isinstance(acc, dict) or acc.get("error"):
        return None
    try:
        downloaded = int(acc.get("downloaded") or 0)
        cur_ratio = float(acc.get("ratio") or 0.0)
    except (TypeError, ValueError):
        return None
    if downloaded <= 0 or cur_ratio >= min_ratio:
        return None
    # 分享率低于保护线：免费种无条件放行（用于涨上传/时魔救号）
    if is_free_hint is True:
        return None
    if tid:
        try:
            detail = mteam_torrent_detail(tid)
            if isinstance(detail, dict) and brush._extract_free_info(detail).get("is_free"):
                return None
        except Exception:      # noqa: BLE001
            pass
    return {
        "ok": False,
        "code": "ratio_guard_blocked",
        "ratio": round(cur_ratio, 3),
        "min_ratio": round(min_ratio, 2),
        "error": (
            f"当前馒头分享率 {cur_ratio:.2f} 低于防封号保护线 {min_ratio:.2f}，"
            "已禁止下载收费资源（免费种与刷流不受影响）"
        ),
    }


def _sub_add_torrent(payload):
    """订阅共用加种入口：复用 /api/add 的落盘缓存、qB 上传与 pending_meta。"""
    url = (payload.get("url") or "").strip()
    if not url:
        return {"ok": False, "error": "缺少链接"}
    bad = link_problem(url)
    if bad:
        return {"ok": False, "error": bad}
    cat_key = (payload.get("cat_key") or "other").strip()
    if cat_key not in cat_keys():
        cat_key = "other"
    meta = payload.get("meta") or {}
    name_hint = (payload.get("name") or "").strip()
    cls_name = name_hint if cat_key == "adult" else (meta.get("title") or "").strip()
    if not cls_name and name_hint:
        try:
            cls_name = (episode_info(name_hint).get("show") or "").strip() or name_hint
        except Exception:      # noqa: BLE001
            cls_name = name_hint
    target = organizer.dl_target(cat_key, payload.get("cat_path"), cls_name)
    disk_id = (payload.get("disk") or "").strip() or None
    ih = ""
    try:
        if url.startswith("mteam:"):
            tid = url[len("mteam:"):]
            blocked = _check_mteam_ratio_guard(tid, is_free_hint=payload.get("free"))
            if blocked:
                return blocked
            try:
                mt = mteam_torrent(tid)
                ih = str(mt.get("info_hash") or "").lower()
                _preview_clear_hash(ih)
                ok = QB_CLIENT.add_file(mt["raw"], mt["name"] + ".torrent",
                                        target, info_hash=ih, disk_id=disk_id)
            except MteamBizError as exc:
                return {"ok": False, "error": f"馒头接口限流/拒绝：{exc}"}
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": f"馒头取种失败：{exc}"}
        else:
            ih = str(btih_of(url) or "").lower()
            if ih:
                _preview_clear_hash(ih)
            ok = QB_CLIENT.add(url, target, disk_id=disk_id)
        if ok and meta.get("title"):
            organizer.set_pending_meta(name_hint, {
                "title": meta.get("title"),
                "year": meta.get("year") or "",
                "tmdb_id": meta.get("tmdb_id"),
                "season": meta.get("season"),
                "episode": meta.get("episode"),
                "kind": meta.get("kind") or "movie",
            })
        if ok and ih:
            with _SUB_QB_LOCK:
                if isinstance(_SUB_QB_CACHE.get("torrents"), dict):
                    _SUB_QB_CACHE["torrents"].setdefault(ih, {"progress": 0.0, "state": "downloading", "dlspeed": 0})
        jobs_invalidate()
        return {"ok": bool(ok), "hash": ih, "cat_key": target,
                "error": "" if ok else "qBittorrent 拒绝了任务"}
    except Exception as exc:     # noqa: BLE001
        return {"ok": False, "error": str(exc)}


_MT_ACC = {"ts": 0.0, "data": {}}


_MT_ACC_SWR_LOCK = threading.Lock()
_MT_ACC_SWR_BUSY = False


def mteam_account(max_age=120):
    """账号总账（上传量/下载量/分享率/魔力/等级/警告状态）。默认缓存 2 分钟，过期时采用 SWR 旧值秒回+后台刷新。"""
    global _MT_ACC_SWR_BUSY
    now = time.time()
    if _MT_ACC["data"] and now - _MT_ACC["ts"] < max_age:
        return _MT_ACC["data"]
    if _MT_ACC["data"] and max_age > 0:
        # Stale-While-Revalidate：有旧数据时 1ms 秒回前端，后台单飞线程异步拉最新，杜绝切页卡顿 3~5 秒
        with _MT_ACC_SWR_LOCK:
            if not _MT_ACC_SWR_BUSY:
                _MT_ACC_SWR_BUSY = True

                def _bg_acc():
                    global _MT_ACC_SWR_BUSY
                    try:
                        mteam_account(max_age=0)
                    except Exception:      # noqa: BLE001
                        pass
                    finally:
                        with _MT_ACC_SWR_LOCK:
                            _MT_ACC_SWR_BUSY = False

                threading.Thread(target=_bg_acc, name="mteam-acc-swr", daemon=True).start()
        return _MT_ACC["data"]
    if not MTEAM_API_KEY:
        return {"error": "未配置 MTEAM_API_KEY"}
    d = _mteam_call("/api/member/profile", {}, timeout=15, tries=1, budget=20)
    # ★ 2026-11-20（第十九轮）：馒头回的不是对象（列表/字符串/数字）时，
    #   下面 `d.get(...)` 直接 AttributeError → `/api/mteam/account` 500 →
    #   刷流页那张账号卡整块空白。只认对象，认不出就明说。
    if not isinstance(d, dict):
        return {"error": "馒头返回的不是对象（%s）" % type(d).__name__}
    cnt, st = d.get("memberCount"), d.get("memberStatus")
    if isinstance(cnt, str):
        try:
            cnt = json.loads(cnt)
        except ValueError:
            cnt = {}
    if isinstance(st, str):
        try:
            st = json.loads(st)
        except ValueError:
            st = {}
    cnt = cnt if isinstance(cnt, dict) else {}
    st = st if isinstance(st, dict) else {}

    def _num(v):
        """把站方给的任何东西变成一个**有限**的 float。

        ★ `int(float("1e400"))` 抛的是 OverflowError（不是 ValueError），
          以前那圈 except 接不住 → /api/mteam/account 500。NaN/inf 还会让
          json.dumps 写出 `NaN` 字面量，浏览器的 JSON.parse 直接失败。
        """
        try:
            x = float(v)
        except (TypeError, ValueError):
            return 0.0
        if x != x or x in (float("inf"), float("-inf")):
            return 0.0
        return x

    up = int(_num(cnt.get("uploaded")))
    down = int(_num(cnt.get("downloaded")))

    # 拉取站方真实时魔（/api/tracker/mybonus → formulaParams.finalBs）；失败不影响账号主数据
    bonus_per_hour = None
    bonus_a = None
    try:
        mb = _mteam_call("/api/tracker/mybonus", {}, timeout=12, tries=1, budget=15)
    except Exception:            # noqa: BLE001
        mb = None
    if not isinstance(mb, dict) or not (mb.get("formulaParams") or mb.get("finalBs") is not None):
        # API Key 若无 mybonus 权限，静默回退网页保活 JWT
        try:
            import mteam_login as _ml
            _tok = _ml.current_token()
            if _tok:
                _h, _resp = _ml._post("/api/tracker/mybonus", {}, token=_tok, timeout=12)
                if isinstance(_resp, dict) and int(_resp.get("code") or 0) == 0 and isinstance(_resp.get("data"), dict):
                    mb = _resp["data"]
        except Exception:        # noqa: BLE001
            pass
    if isinstance(mb, dict):
        fp = mb.get("formulaParams")
        if isinstance(fp, str):
            try:
                fp = json.loads(fp)
            except ValueError:
                fp = {}
        fp = fp if isinstance(fp, dict) else {}
        for _cand in (fp.get("finalBs"), fp.get("b"), mb.get("finalBs"),
                      mb.get("bonusPerHour"), mb.get("per_hour")):
            if _cand is not None and str(_cand).strip() != "":
                _v = _num(_cand)
                if _v >= 0:
                    bonus_per_hour = round(_v, 2)
                    break
        for _cand in (fp.get("a"), mb.get("a")):
            if _cand is not None and str(_cand).strip() != "":
                _v = _num(_cand)
                if _v >= 0:
                    bonus_a = round(_v, 2)
                    break

    out = {
        "username": d.get("username") or "",
        "uploaded": up,
        "downloaded": down,
        "ratio": _num(cnt.get("shareRate")),
        "bonus": _num(cnt.get("bonus")),
        "bonus_per_hour": bonus_per_hour,
        "bonus_a": bonus_a,
        "created": d.get("createdDate") or "",
        "status": d.get("status") or "",
        "warned": bool(st.get("warned")),
        "leech_warn": bool(st.get("leechWarn")),
        "donor": bool(st.get("donor")),
        "vip": bool(st.get("vip")),
        # 这一份数字是**什么时候从站方读到的**：前端要显示「读取于 10:31」，
        # 否则站方计数本身有延迟时，用户分不清是页面没刷新还是站点没更新。
        "ts": int(now),
    }
    _MT_ACC.update({"ts": now, "data": out})
    return out


def mteam_torrent(tid, timeout=10, tries=3):
    """抓一次馒头的 .torrent 并解析：{url, info_hash, name, files, raw}。带 2 分钟缓存。

    dlv2 这条链路实测不稳：api2.m-team.cc 走 Cloudflare，握手本身 1~7 秒随机，
    取种地址还会 302 到文件源，于是正常 2~9 秒、差的时候 TLS 直接被掐
    （RECORD_LAYER_FAILURE / UNEXPECTED_EOF）或读超时。搜索接口同一时刻都是
    1 秒内返回，所以慢的只是取种这一段，不是本地网络或 IPv6（实测 AF_UNSPEC
    比强推 IPv4 更快，别去改解析）。

    ★ 2026-10-31：这里原来用 `OPENER.open()`，而 urllib 只在 **TCP** 阶段换地址，
      域名解析出的 4 个边缘 IP 里只要第一个「握手成功但读响应被 EOF」就必失败
      ——这就是「正在获取种子文件列表…」经常报 `SSL: UNEXPECTED_EOF_WHILE_READING`
      的真因。改走 `_mteam_dl_fetch()`（多 IP 并发 + 跟 302），单轮 2~3 秒。
      重试仍然是必要的：签名是现取的，且个别轮次所有 IP 同时抖。

    再失败由调用方降级成「把地址交给 qB 自己抓」。

    ★ 2026-11-01「相同种子当天最多下载10次」：馒头对**同一个 tid** 有下载额度，
      额度用完 dlv2 回 HTTP 200 + 72 字节 JSON。原来这种情况被当成「取种失败」
      并重试 3 轮，一次点击烧 3 次额度 —— 两下就把当天烧光，之后永远失败。
      现在：① 业务错误立即停手（MteamBizError，不重试）；② 成功的 .torrent
      落盘到 `data/.finder/torrents/<tid>.torrent`，之后同一个种子**零请求**，
      容器重建也不丢。真撞上配额时用户看到的是
      「馒头：相同种子当天最多下载10次」而不是「返回的不是 .torrent」。
    """
    now = time.time()
    hit = _MT_CACHE.get(str(tid))
    if hit and now - hit["t"] < _MT_TTL:
        return hit
    # 磁盘缓存优先：馒头对同一 tid 当天只有 10 次下载额度，拿到过一次就够用一辈子。
    # 命中时连 genDlToken 都不发 —— 省下的是额度，不只是时间。
    raw = _mt_seed_read(tid)
    url = ""
    last = None
    if raw:
        # ★ 落盘缓存必须**能解析**才算命中。以前只校验首字节 d：Cloudflare 中途
        #   掐断连接时响应体是以 `d` 开头的半截 bencode，会被当成合法种子写进
        #   .finder/torrents/<tid>.torrent，且写盘发生在解析之前。之后这个 tid
        #   每次都命中坏缓存、每次都解析抛错，只能人工删文件才能恢复。
        try:
            torrent_meta(raw)
        except Exception:       # noqa: BLE001
            print(f"[find-helper] 馒头本地种子缓存已损坏，删除重取 tid={tid}",
                  flush=True)
            try:
                os.remove(_mt_seed_path(tid))
            except OSError:
                pass
            raw = b""
    if raw:
        print(f"[find-helper] 馒头种子命中本地缓存 tid={tid}（{len(raw)} 字节，不消耗配额）",
              flush=True)
    _rate_hints = ("請求過於頻繁", "请求过于频繁", "too many", "rate limit", "頻率")
    for attempt in range(tries if not raw else 0):
        try:
            url = mteam_dl_url(tid)
            raw = _mteam_dl_fetch(url, timeout=timeout)
            if raw[:1] == b"d":
                # 先解析、成功才落盘。顺序反了就会把截断的 bencode 钉成永久缓存。
                torrent_meta(raw)
                _mt_seed_write(tid, raw)
                break
            msg = _mt_body_error(raw)
            nbytes = len(raw)
            raw = b""
            if msg and any(h in msg.lower() for h in _rate_hints):
                # 临时限流：退避等待再试，避免雪上加霜
                last = MteamBizError(msg)
                if attempt + 1 < tries:
                    wait_s = 2.5 * (attempt + 1)
                    print(f"[find-helper] 馒头取种触发限流 tid={tid}，{wait_s:.1f}s 后重试（{attempt + 1}/{tries}）", flush=True)
                    time.sleep(wait_s)
                    continue
                raise last
            if msg and any(h in msg for h in _MT_BIZ_HINTS):
                # 配额/权限类：再换签名重试只会把当天额度继续烧完，立刻停手
                raise MteamBizError(msg)
            last = MteamBizError(msg) if msg else RuntimeError(
                f"馒头返回的不是 .torrent（{nbytes} 字节）")
            if msg:
                break                      # 其它业务错误也不需要重试
        except MteamBizError as exc:
            if any(h in str(exc).lower() for h in _rate_hints) and attempt + 1 < tries:
                last = exc
                raw = b""
                wait_s = 2.5 * (attempt + 1)
                print(f"[find-helper] 馒头接口限流 tid={tid}（{exc}），{wait_s:.1f}s 后重试（{attempt + 1}/{tries}）", flush=True)
                time.sleep(wait_s)
                continue
            raise
        except Exception as exc:  # noqa: BLE001  网络抖动，换签名重试
            last = exc
            raw = b""
            time.sleep(0.6 * (attempt + 1))
    if not raw:
        print(f"[find-helper] 馒头取种失败 tid={tid}：{last}", flush=True)
        raise last or RuntimeError("取种失败")
    ih, name, files = torrent_meta(raw)
    meta = {"t": now, "url": url, "info_hash": ih, "name": name,
            "files": files, "raw": raw}
    if len(_MT_CACHE) > 40:          # 简单限长，避免长期开着内存里堆种子
        for k in sorted(_MT_CACHE, key=lambda x: _MT_CACHE[x]["t"])[:20]:
            _MT_CACHE.pop(k, None)
    _MT_CACHE[str(tid)] = meta
    if ih:
        _torrent_map_record(f"mt:{tid}", ih)
    return meta


_TORRENT_MAP_LOCK = threading.Lock()
_TORRENT_MAP_MEM = None  # dict[str, str]: "mt:<tid>" -> info_hash_lower


def _torrent_map_path():
    return os.path.join(organizer.STATE_DIR, "torrent_map.json")


def _torrent_map_load():
    global _TORRENT_MAP_MEM
    with _TORRENT_MAP_LOCK:
        if _TORRENT_MAP_MEM is not None:
            return dict(_TORRENT_MAP_MEM)
        p = _torrent_map_path()
        data = {}
        try:
            if os.path.isfile(p):
                raw = json.load(open(p, encoding="utf-8"))
                if isinstance(raw, dict):
                    data = {str(k).lower(): str(v).lower() for k, v in raw.items() if k and v}
        except Exception:  # noqa: BLE001
            data = {}
        _TORRENT_MAP_MEM = data
        return dict(data)


def _torrent_map_record(key, info_hash):
    global _TORRENT_MAP_MEM
    k = str(key or "").strip().lower()
    ih = str(info_hash or "").strip().lower()
    if not k or not ih or not re.match(r"^[0-9a-f]{32,64}$", ih):
        return
    with _TORRENT_MAP_LOCK:
        if _TORRENT_MAP_MEM is None:
            _loaded = {}
            p0 = _torrent_map_path()
            try:
                if os.path.isfile(p0):
                    raw = json.load(open(p0, encoding="utf-8"))
                    if isinstance(raw, dict):
                        _loaded = {str(x).lower(): str(y).lower() for x, y in raw.items() if x and y}
            except Exception:  # noqa: BLE001
                pass
            _TORRENT_MAP_MEM = _loaded
        if _TORRENT_MAP_MEM.get(k) == ih:
            return
        _TORRENT_MAP_MEM[k] = ih
        if len(_TORRENT_MAP_MEM) > 5000:
            ks = list(_TORRENT_MAP_MEM.keys())[-4000:]
            _TORRENT_MAP_MEM = {x: _TORRENT_MAP_MEM[x] for x in ks}
        p = _torrent_map_path()
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(_TORRENT_MAP_MEM, fh, ensure_ascii=False)
            os.replace(tmp, p)
        except OSError:
            pass


# ---------------------------------------------------------------- TMDB 片名解析
# 中文片名在 TPB 上搜不到，先用 TMDB 把中文名解析成英文原名/原始名。
# ★ 不再给硬编码默认值：那把 Key 随代码进过 git 历史，且轮换后默认值会让
#   「TMDB 全部 401」看起来像网络问题。值只能来自 .env（compose 注入）。
# ★ key 池在 organizer 里（TMDB_KEYS / tmdb_key_next）：多把 key 轮换、401/429
#   自动换人、注入点在 _tmdb_get_json 一处。这里**不再自己存一份** —— 存一份就会
#   出现「server 还在用旧 key、organizer 已经切走」的对不上。
TMDB_DOMAIN = os.environ.get("TMDB_API_DOMAIN", "api.themoviedb.org")
if not organizer.TMDB_API_KEY:
    print("[find-helper] 未配置 TMDB_API_KEY：海报/简介识别会全部失败", flush=True)


def _tmdb_key():
    """当前该用的 key（每次现读：轮换会改 organizer.TMDB_API_KEY）。"""
    return organizer.TMDB_API_KEY


CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def has_cjk(text):
    return bool(CJK.search(text or ""))


def _sim(a, b):
    """两个名字的相似度，0~1（归一化后比较）。"""
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.92
    return difflib.SequenceMatcher(None, a, b).ratio()


# TMDB 查询走固定小线程池：双语搜索 + 几个详情请求互相独立，串行会让详情卡
# 等上 10 秒，并行后基本等于单次请求的耗时。
# ★ 4 个 worker 不够用（2026-11-03 实测）：单个 meta_lookup 一次要占 4~5 个任务
#   （alts 1 + 中英双语 search 2 + 详情 1~2），池子只有 4 个 → 自己跟自己抢；
#   而 warm_top_meta 还会一次丢 6 个 meta_lookup（≈30 个任务）进来。
#   实测冷请求 无主之地 3.1s / 沙丘 13.4s，大半时间是在排队而不是在等网络。
#   这些都是纯网络等待任务，16 个线程毫无压力；底层 organizer 只有 8 条
#   keep-alive 连接，借不到就新建、用完即关，不会把 TMDB 打爆。
_TMDB_POOL = ThreadPoolExecutor(max_workers=16, thread_name_prefix="tmdb")

# 后台预热池：搜索一回来就把 Top 命中片的识别结果算好塞进缓存，
# 用户点开详情卡时直接命中缓存、秒出海报/简介，不用再现场等 TMDB。
_WARM_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="warm")
# 预热开关：TMDB 共享 key 有频率上限，极端情况下可设 FINDER_WARM=0 关掉。
_WARM_ON = os.environ.get("FINDER_WARM", "1") not in ("0", "false", "no")


def tmdb_lookup(q, timeout=12, retries=3, year_hint=None, need_ja=True, probe=None):
    """返回最佳匹配：{zh, en, ja, year, kind, tmdb_id, overview, vote_average}；失败返回 None。

    timeout/retries 可调：流式搜索里 TMDB 只用来补英/日文扩展词，不该为它等太久。

    ja 通过 alternative_titles 的 JP 别名获取，供日文源（Nyaa）检索，
    能命中大量以日文原名命名的生肉/字幕资源。

    不再盲取 results[0]：先按与查询词的相似度挑条目，相似度过低直接放弃。
    否则像「空枪」这种 TMDB 数据里英文名只有一个字母的片子，会拿 "V"
    去搜出一堆 VisionQuest，把真正相关的结果全冲掉。

    year_hint：片名解析出的年份，用于在候选里优先挑同年的（同名电影/剧集区分）。

    中英双语各搜一次再按 (media_type, id) 合并后才打分，这点很关键：
    TMDB 上 original_language=zh 的条目（国产剧/国漫、如「凡人修仙传」），
    无论 language 参数是 zh-CN 还是 en-US，name/original_name 回来的都可能是中文，
    而英文源给出的种子名是 "A Record of a Mortal's Journey to Immortality"。
    只搜单一语言时二者归一化了毫无重叠、相似度为 0，会被当成「不相关」直接放弃
    ——这就是「海报/简介识别不出来」的主因。
    """
    base = f"https://{TMDB_DOMAIN}/3"
    # 阶段 1：中英双语搜索并行发出，再合并结果
    search_futs = {lang: _TMDB_POOL.submit(_tmdb_multi, q, lang, timeout, retries)
                   for lang in ("en-US", "zh-CN")}
    merged, answered = {}, False
    zh_results = []                 # zh-CN 原始结果，用来出「不是这部？」候选
    for lang, fut in search_futs.items():
        try:
            res = fut.result()
        except Exception:       # noqa: BLE001
            res = None
        if res is None:
            continue
        answered = True
        if lang == "zh-CN":
            zh_results = res
        for r in res[:10]:
            mt = r.get("media_type")
            if mt not in ("movie", "tv") or not r.get("id"):
                continue
            slot = merged.setdefault((mt, r["id"]), {"item": r, "names": [], "by_lang": {}})
            slot["by_lang"].setdefault(lang, r)
            for f in ("title", "name", "original_title", "original_name"):
                v = (r.get(f) or "").strip()
                if v and v not in slot["names"]:
                    slot["names"].append(v)
    if not answered:            # 两种语言都请求失败
        # probe 用来把「网络失败」和「确实没有这部片」区分开：前者绝不能写进
        # 负缓存，否则一次跨境抖动就让这个片名永久钉成「未识别」（见 meta_lookup）。
        # 这里**只**标 answered，不动 definitive —— 同一片名会连查几轮，
        # 后面某一轮网络抖一下不该抹掉前面已经拿到的结论。
        if probe is not None:
            probe["answered"] = False
        return None

    if probe is not None:
        probe["answered"] = True     # 网络通了，后面的 Conclusion 都算「有结论」
        probe["definitive"] = True
    best, best_sim, best_slot = None, 0.0, {}
    for slot in merged.values():
        r = slot["item"]
        s = max((_sim(q, n) for n in slot["names"]), default=0.0)
        # 年份匹配的候选额外加分，确保同名片能选对年份
        if year_hint:
            ry = (r.get("release_date") or r.get("first_air_date") or "")[:4]
            if ry == year_hint:
                s += 0.2
        if s > best_sim:
            best, best_sim, best_slot = r, s, slot
    if not best or best_sim < 0.55:
        return None

    tmdb_id, kind = best.get("id"), best.get("media_type")
    # 标题按来源语言挑：zh-CN 那次命中就直接用它的名字，省掉一次详情请求
    zh_item = best_slot.get("by_lang", {}).get("zh-CN") or {}
    en_item = best_slot.get("by_lang", {}).get("en-US") or {}
    zh = zh_item.get("title") or zh_item.get("name") or best.get("title") or best.get("name") or q
    en = (en_item.get("title") or en_item.get("name")
          or best.get("original_title") or best.get("original_name") or "")
    ja = ""
    year = (best.get("release_date") or best.get("first_air_date") or "")[:4]
    overview = best.get("overview") or ""
    vote_average = best.get("vote_average")
    # ★ 用 w342 而非 w200：和发现页列表（organizer 里同用 w342）共用同一个
    #   _POSTER_CACHE key。以前是 w200，同一张海报在发现页缓存过，搜索卡还要
    #   再拉一遍 —— 尺寸不同 = 缓存完全不复用。多 16KB 换「第二次秒出」值得。
    poster = (f"https://image.tmdb.org/t/p/w342{best['poster_path']}"
              if best.get("poster_path") else "")
    seasons = episodes = None

    # 阶段 2：详情请求并行（都只依赖 tmdb_id：中文详情、英文名、日文别名）
    # need_ja 为 False 时（详情卡场景）省掉 alternative_titles 这一次请求。
    #
    # ★ 中文详情不是无条件要的：搜索结果已经带了 title/overview/poster/
    #   vote_average/media_type，详情卡要展示的字段一个不缺；详情只多出
    #   「剧集的季集数」和「zh-CN 没命中时的中文名」。以前无条件请求，
    #   等于每点开一张卡都白付一个跨境往返（0.5s 起，网络差时 2~3s）。
    jobs = {}
    if kind == "tv" or not zh_item.get("title") or not overview:
        jobs["zh"] = _TMDB_POOL.submit(
            _tmdb_get, f"{kind}/{tmdb_id}?language=zh-CN", timeout)
    if not en or has_cjk(en):
        jobs["en"] = _TMDB_POOL.submit(
            _tmdb_get, f"{kind}/{tmdb_id}?language=en-US", timeout)
    if need_ja:
        jobs["ja"] = _TMDB_POOL.submit(
            _tmdb_get, f"{kind}/{tmdb_id}/alternative_titles", timeout)

    def _done(k):
        fut = jobs.get(k)
        if fut is None:
            return None
        try:
            return fut.result()
        except Exception:       # noqa: BLE001
            return None

    alt = _done("zh")
    if alt:
        zh = alt.get("title") or alt.get("name") or zh
        overview = alt.get("overview") or overview
        if not poster and alt.get("poster_path"):
            poster = f"https://image.tmdb.org/t/p/w342{alt['poster_path']}"
        if kind == "tv":
            seasons = alt.get("number_of_seasons")
            episodes = alt.get("number_of_episodes")
    alt_en = _done("en")
    if alt_en:                  # 原名可能仍是中文（国产片），需要有英文检索别名
        en = alt_en.get("title") or alt_en.get("name") or en
    at = _done("ja")
    for t in ((at or {}).get("titles") or (at or {}).get("results") or []):
        if t.get("iso_3166_1") == "JP" and t.get("title"):
            ja = t["title"]
            break

    # 「不是这部？」的候选直接复用上面 zh-CN 那次搜索的结果。
    # ★ 以前详情卡另外发一次 _meta_alts()，查询词和语言跟这里**一模一样**，
    #   纯重复请求；一次 meta_lookup 因此要打 3 个 search/multi，
    #   而总耗时取决于最慢那个 —— 白付了 1/3 的等待。
    cands = []
    for r in zh_results[:8]:
        if r.get("media_type") not in ("movie", "tv"):
            continue
        _z = r.get("title") or r.get("name") or ""
        if not _z:
            continue
        cands.append({
            "tmdb_id": r.get("id"),
            "kind": r.get("media_type"),
            "title": _z,
            "year": (r.get("release_date") or r.get("first_air_date") or "")[:4],
            "poster": (f"https://image.tmdb.org/t/p/w200{r['poster_path']}"
                       if r.get("poster_path") else ""),
        })
        if len(cands) >= 4:
            break

    return {"zh": zh, "en": en or zh, "ja": ja, "year": year,
            "overview": overview, "vote_average": vote_average,
            "kind": "movie" if kind == "movie" else "tv",
            "tmdb_id": tmdb_id, "poster": poster,
            "seasons": seasons, "episodes": episodes,
            "candidates": cands}


# ★ 详情卡为什么慢（2026-11-03 实测定位）：
#   发现页走 organizer._tmdb_get_json（8 条 keep-alive + gzip），单请求 ~0.5s；
#   而这一段原来用 fetch(opener=TMDB_OPENER)，urllib 不复用连接，**每次请求都重新
#   TCP+TLS 握手**，单请求 2.6s。详情卡一次要打 4~5 个 TMDB 请求（alts 1 + 双语搜索 2
#   + 详情 1~2），冷启动实测 无主之地 3.1s / 沙丘 13.4s / 奥本海默 5.3s。
#   同一条 TMDB 链路不该有两套速度，统一到 organizer 的池子。
def _tmdb_pool_json(path, timeout, retries=1):
    """把 "tv/123?language=zh-CN" 这类 path 交给 organizer 的连接池通道取 JSON。

    organizer 不可用时（未配 key）返回 None，调用方自行降级。
    """
    try:
        if not organizer.TMDB_API_KEY:
            return None
        p, _, qs = path.partition("?")
        params = dict(urllib.parse.parse_qsl(qs)) if qs else {}
        d, _err = organizer._tmdb_get_json(
            p + "?" + organizer._tmdb_qs(params),
            timeout=timeout, retries=max(1, retries))
        return d if isinstance(d, dict) else None
    except Exception:           # noqa: BLE001 —— 池子这条路不通就交给上层降级
        return None


def _tmdb_get(path, timeout, retries=1):
    """TMDB 单个 GET（path 形如 "tv/123?language=zh-CN"）；失败返回 None。"""
    d = _tmdb_pool_json(path, timeout, retries)
    if d is not None:
        return d
    # 兜底：organizer 通道不可用时仍走原 urllib（慢但能通）
    sep = "&" if "?" in path else "?"
    url = f"https://{TMDB_DOMAIN}/3/{path}{sep}api_key={_tmdb_key()}"
    try:
        return json.loads(fetch(url, timeout=timeout, retries=retries,
                                opener=TMDB_OPENER).decode("utf-8", "ignore"))
    except Exception:           # noqa: BLE001
        return None


def _tmdb_multi(q, lang, timeout, retries):
    """search/multi 单次请求；网络失败返回 None（区别于「搜到了但 0 条」）。"""
    d = _tmdb_pool_json(
        "search/multi?" + urllib.parse.urlencode(
            {"query": q, "language": lang, "include_adult": "false"}),
        timeout, retries)
    if d is not None:
        return d.get("results") or []
    url = (f"https://{TMDB_DOMAIN}/3/search/multi?api_key={_tmdb_key()}&language={lang}"
           f"&include_adult=false&query={urllib.parse.quote(q)}")
    try:
        data = json.loads(fetch(url, timeout=timeout, retries=retries,
                                opener=TMDB_OPENER).decode("utf-8", "ignore"))
    except Exception:           # noqa: BLE001
        return None
    return data.get("results") or []


# ---------------------------------------------------------------- 种子名解析（详情卡用）
# 目标不是「完整解析出每一段」，而是「截一刀」：找到质量锚点词 / 年份，把左边
# 那截当片名，右边当技术参数。认错不要紧，用户看一眼海报就知道对不对。
_QUALS = [
    "2160p", "1080p", "720p", "480p", "4K", "4k", "UHD", "8K", "8k",
    "BluRay", "Blu-Ray", "BDRip", "BRRip", "BDREMUX", "REMUX", "HDR", "DV",
    "WEB-DL", "WEBRip", "WEB", "HDTV", "HDTVRip", "DVDRip", "DVD", "HDrip",
    "x264", "x265", "H264", "H265", "HEVC", "AVC", "AAC", "XviD", "10bit", "10-bit",
    "DDP", "Atmos", "TrueHD", "FLAC", "DTS", "AC3", "AAC",
    "HDR10", "Dolby", "Vision", "DoVi",
]
_QUALS_RE = re.compile(
    r"(?:^|[\s._\[\]【】()\-])(2160p|1080p|720p|480p|4K|UHD|8K|BluRay|Blu-Ray|"
    r"BDRip|BRRip|BDREMUX|REMUX|HDR|DV|WEB-DL|WEBRip|WEB|HDTV|HDTVRip|DVDRip|DVD|HDrip|"
    r"x264|x265|H264|H265|HEVC|AVC|XviD|10bit|10-bit|DDP|Atmos|TrueHD|FLAC|DTS|AC3|"
    r"AAC|HDR10|Dolby|Vision|DoVi)"
    r"(?=[\s._\[\]【】()\-]|$)", re.IGNORECASE)
_YEAR_RE = re.compile(r"(?:^|[\s._\[\]【】()\-])((?:19|20)\d{2})(?:[\s._\[\]【】()\-]|$)")
# Episode 185 这种英文完整单词要排在 E/EP 缩写前面；
# 缩写分支的 \bE(?:P)?…\d 不会误吃 "Episode"（后面是字母不是数字），顺序只为可读性。
_EP_RE = re.compile(
    r"(?i)(?:S(\d{1,2})[\s._-]?E(?:P)?(\d{1,4})"
    r"|第\s?(\d{1,4})\s?[集话話]"
    r"|\bEpisode\s*[\s._-]?(\d{1,4})\b"
    r"|\bE(?:P)?[\s._-]?(\d{1,4})\b)")
# 日漫常见「 - 03 [」这种单独集数（后面必须跟 [ 【 或结尾）。
# 放宽到 4 位以支持海贼王/火影这类早已破千的长番；年份由 _YEAR_RE 单独识别，
# 命中后在取值处排除 1900~2100，避免把年份当集数。
_EP_ANIME_RE = re.compile(r"[\s\-—]+(\d{1,4})\s*(?=\[|【|$)")
_GRP_RE = re.compile(
    r"[\s._-]+([-@]?(?:[A-Za-z0-9]{2,16}))$")  # 末尾发布组，仅做展示
_CODEC_SET = {c.lower() for c in _QUALS}

# ---------------------------------------------------------------- 集数解析（分组用）
# 只服务「看得清、点得准」，不参与下载决策：认不出来就归到「未识别」，照常可下。
# 中文源写法太杂，按优先级逐个试，命中即止。
_EP_PATTERNS = [
    # S01E05 / S01E05-E12 / S01E05-12
    (re.compile(r"(?i)S(\d{1,2})\s*[._-]?\s*E(?:P)?\s*(\d{1,4})"
                r"(?:\s*[-~–—]\s*(?:E(?:P)?\s*)?(\d{1,4}))?"), "s"),
    # 第132集 / 第125-126集 / 第125話 / 第 1000 到 1020 集（中文「到」也是常用写法）
    (re.compile(r"第\s*(\d{1,4})(?:\s*[-~–—至到]\s*(\d{1,4}))?\s*[集话話期]"), "cjk"),
    # ★ 2026-11-21（第六十五轮）：「第一话」「第十二话」—— 中文数字集号。
    #   这份表必须和 organizer._EP_PATTERNS 保持一致（test_consistency 会逐条比对）。
    (re.compile(r"第\s*([零〇一二三四五六七八九十百两]{1,6})"
                r"(?:\s*[-~–—至到]\s*([零〇一二三四五六七八九十百两]{1,6}))?\s*[集话話期]"),
     "cjkc"),
    # 全12集 / 共12集（明确是整季合集，按 1–12 处理）
    (re.compile(r"(?:全|共)\s*(\d{1,4})\s*[集话話]"), "all"),
    # [01-12] / (01-12) / 【1-12】
    (re.compile(r"[\[\(【]\s*(\d{1,4})\s*[-~–—]\s*(\d{1,4})\s*(?:[集话話])?\s*[\]\)】]"), "br"),
    # EP05 / E05，带可选区间 E0401-E0500（馒头等站的合辑大量用这种，
    # 没有 S 前缀所以走不到上面那条，区间会整个丢掉、只剩起始集）
    (re.compile(r"(?i)(?<![a-z0-9])E(?:P)?\s*\.?\s*(\d{1,4})(?![0-9])"
                r"(?:\s*[-~–—]\s*(?:E(?:P)?\s*)?(\d{1,4})(?![0-9]))?"), "e"),
    # ★ 英文完整单词 Episode 185 / Episode 185-186（FSP DN 等源常用）。
    #   这份表必须和 organizer._EP_PATTERNS 保持一致：organizer 有这条而这里没有时，
    #   面板解析不出集号、organizer 却写进了正确的 SxxExx —— 用户看到「显示的集号
    #   和入库的对不上」，再去手动改集号就会改错。
    (re.compile(r"(?i)\bEpisode\s*\.?\s*(\d{1,4})"
                r"(?:\s*[-~–—]\s*(?:Episode\s*)?(\d{1,4}))?"), "e"),
    # 单独的方括号数字 [1091]（长篇番集数会超过三位）
    (re.compile(r"[\[\(【]\s*(\d{1,4})\s*[\]\)】]"), "brsingle"),
    # 区间 + 中文后缀：「One Piece 001-1122 合集」这种既没括号也没「集」字，
    # 单集模式（数字后必须紧跟括号/结尾）认不出来；只在「确实是区间」时放行
    # 集/话/合集后缀，避免把「1920x1080」里的 1080 当集号。
    (re.compile(r"(?:^|[\s\-–—_\[（(【])(\d{1,4})\s*[-~–—]\s*(\d{1,4})"
                r"(?=\s*[集话話]|\s*(?:合集|全集|完结|batch|complete)"
                r"|\s*[\]\)）】\[\(【]|\s*$)"), "anr"),
    # 日漫「 - 03 」「[03]」：后面必须跟括号/结尾，且不能是 5.1 声道、2160p、10bit。
    # 上限放到 4 位：「One Piece - 1163」这种长篇集数以前认不出（实测漏掉 191/275 条）。
    # 区间「 - 1000-1020 [1080p]」也要认出来，否则区间搜索看不见这种包。
    (re.compile(r"(?:^|[\s\-–—_\[（(【])(\d{1,4})"
                r"(?:\s*[-~–—]\s*(\d{1,4}))?"
                r"(?=\s*[\]\)）】\[\(【]|\s*$|\s+(?=\d{3,4}p\b))"), "an"),
    # 只有季没有集：S02 / 第2季 → 整季合集（集数未知，但能归到作品下）
    (re.compile(r"(?i)(?<![a-z0-9])S(\d{1,2})(?![0-9a-z])"), "season"),
]
_PACK_RE = re.compile(r"(?i)(合集|全集|完结|全\s*\d{1,4}\s*[集话話]|batch|complete)")
# 这些是标签而不是片名，抽作品名时不能当候选
_SHOW_JUNK = ("国语", "粤语", "日语", "英语", "中字", "中文字幕", "字幕", "简繁", "简繁内封",
              "简繁字幕", "内封", "内嵌", "外挂", "双语", "高清", "超清", "蓝光", "首发",
              "合集", "全集", "完结", "更新", "连载", "下载", "电影", "剧集", "动画", "动漫",
              "国产", "欧美", "日本", "韩国", "无删减", "未删减", "修复版", "重制版")
_JUNK_CONCAT = "".join(_SHOW_JUNK)
_BR_SPLIT = re.compile(r"[\[【（(]([^\[\]【】（）()]*)[\]】）)]")


def _chunks(title):
    """把标题切成 (文本, 起, 止) 片段，括号里的内容算独立片段。"""
    out, pos = [], 0
    for m in _BR_SPLIT.finditer(title or ""):
        if m.start() > pos:
            out.append((title[pos:m.start()], pos, m.start()))
        out.append((m.group(1), m.start(1), m.end(1)))
        pos = m.end()
    if pos < len(title or ""):
        out.append((title[pos:], pos, len(title)))
    return out


def _clean_show(s):
    s = re.sub(r"[\._]+", " ", s or "")
    s = re.sub(r"^[\s\-–—·:：\[\]【】()（）]+", "", s)
    s = re.sub(r"[\s\-–—·:：\[\]【】()（）]+$", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    # 「凡人修仙传 / A Record of...」这种双语标题只留中文那一半，
    # 否则同一部剧会被拆成「中文名」和「中文名 / 英文名」两个组
    if " / " in s or "／" in s:
        parts = [p.strip() for p in re.split(r"\s*[/／]\s*", s) if p.strip()]
        cjk = [p for p in parts if has_cjk(p)]
        if cjk and len(cjk) < len(parts):
            s = cjk[0]
    # 尾巴上的年份（《凡人修仙传.2020》→《凡人修仙传》），年份不适合当片名一部分
    s = re.sub(r"[\s\-–—]+(?:19|20)\d{2}$", "", s).strip()
    return s


def _ok_show(s):
    t = (s or "").strip()
    if not t:
        return False
    n = _norm(t)
    if len(n) < 2 or n.isdigit():
        return False
    if n in _JUNK_CONCAT:                       # 「国语中字」「简繁内封」这类纯标签
        return False
    if _QUALS_RE.fullmatch(t.lower().strip()):  # 整段就是一个技术词
        return False
    return True


def _show_name(title, span):
    """作品名 = 含集数那一段里、集数左边的文字；左边是空的就往前找一段像名字的。

    [凡人修仙传][第132集][国语中字]        → 集数段左边为空 → 回退上一段 → 凡人修仙传
    [喵萌奶茶屋] 葬送的芙莉莲 - 03 [WebRip] → 集数段左边是片名       → 葬送的芙莉莲
    """
    if not span:
        return ""
    s, e = span
    chunks = _chunks(title)
    ci = None
    for i, (t, a, b) in enumerate(chunks):
        if a <= s < b:
            ci = i
            break
    if ci is None:
        return ""
    left = chunks[ci][0][:max(s - chunks[ci][1], 0)]
    cand = _clean_show(left)
    if _ok_show(cand):
        return cand
    # 往前找：取最近几段里像片名的。有中文时优先中文——
    # 「[凡人修仙传][Fan Ren Xiu Xian Zhuan][第125集]」这种，最近的是拼音名，
    # 不优先中文就会把同一部剧拆成中文名和拼音名两个组。
    cands = []
    for j in range(ci - 1, max(ci - 4, -1), -1):
        c = _clean_show(chunks[j][0])
        if _ok_show(c):
            cands.append(c)
    if cands:
        cjk = [c for c in cands if has_cjk(c)]
        return cjk[0] if cjk else cands[0]
    return ""


# 中文字幕标记：发布组在标题里自标的规范，比猜更可靠。
#   GB / BIG5    GM-Team 的简繁约定（[GB] 简体、[BIG5] 繁体）
#   CHS / CHT    简体 / 繁体（Nekomoe、LoliHouse 等常用）
#   简中/繁中/简体/繁体/简繁/双语   国产组与陆港澳台组的中文写法
#   GB 必须带方括号：裸 GB 会和 "8GB" 这类体积单位撞车（如 2160p.GB-Group）。
_BOTH_PAT = re.compile(r"简繁|双语|简日繁")
_CHS_PAT = re.compile(
    r"\[(?:GB|CHS|SC)\]|(?<![0-9A-Za-z])(?:CHS|SC)(?![0-9A-Za-z])"
    r"|简中|简体|简体中文|简日")
_CHT_PAT = re.compile(
    r"\[(?:BIG5|CHT|TC)\]|(?<![0-9A-Za-z])(?:BIG5|CHT|TC)(?![0-9A-Za-z])"
    r"|繁中|繁体|繁体中文|繁日|正体")
# 「中字」这类只表明有中文字幕、分不出简繁（国语中字、中文字幕）
_ZH_PAT = re.compile(r"中字|中文字幕|国语中字|中英字幕")
# 内嵌/内封/硬字幕：字幕烧在画面里或封在容器里，Jellyfin 一定能播
_HARD_PAT = re.compile(r"内嵌|内封|硬字幕|硬字|Hardsub", re.I)


def sub_info(title):
    """从种子标题判断中文字幕情况。纯正则，无网络。

    返回 {"zh": "chs"|"cht"|"both"|"zh"|"", "hard": bool, "label": str}
    zh 为空表示标题里没有任何中文字幕标记（不代表一定没有中字，只是没标）。
    """
    t = title or ""
    both = bool(_BOTH_PAT.search(t))
    chs = both or bool(_CHS_PAT.search(t))
    cht = both or bool(_CHT_PAT.search(t))
    hard = bool(_HARD_PAT.search(t))
    if chs and cht:
        zh, label = "both", "简繁"
    elif chs:
        zh, label = "chs", "简中"
    elif cht:
        zh, label = "cht", "繁中"
    elif _ZH_PAT.search(t):
        zh, label = "zh", "中字"
    else:
        zh, label = "", ""
    if zh and hard:
        label += "内嵌"
    return {"zh": zh, "hard": hard, "label": label}


def episode_info(title):
    """从一个种子名里抽 {季, 起集, 止集, 是否合集, 作品名}。纯正则，无网络。"""
    t = (title or "").strip()
    season = start = end = None
    span = None
    for rx, kind in _EP_PATTERNS:
        m = rx.search(t)
        if not m:
            continue
        g = m.groups()
        if kind == "s":
            season, start = int(g[0]), int(g[1])
            end = int(g[2]) if g[2] else start
        elif kind == "cjk":
            start = int(g[0])
            end = int(g[1]) if g[1] else start
        elif kind == "cjkc":
            v = organizer.cn_number(g[0])
            if v is None:
                continue
            start = v
            e = organizer.cn_number(g[1]) if g[1] else None
            end = e if e is not None else start
        elif kind == "br":
            a, b = int(g[0]), int(g[1])
            # [2023-2024] 这种是年份区间，不是集数
            if 1900 <= a <= 2100 and 1900 <= b <= 2100:
                continue
            start, end = a, b
        elif kind == "all":
            start, end = 1, int(g[0])
        elif kind == "season":
            season = int(g[0])      # 只有季，没有集 → 整季合集
        elif kind == "brsingle":
            v = int(g[0])
            if 1900 <= v <= 2100:   # [2023] 是年份
                continue
            start = end = v
        else:
            v = int(g[0])
            # `(2026)` 这种括号里的年份不是集号。br/brsingle 早就在挡了，
            # 但 an（括号纯数字）和 e（EP 号）之前没挡，会把电影标成「第 2026 集」。
            if 1900 <= v <= 2100:
                continue
            end = int(g[1]) if len(g) > 1 and g[1] else v
            if end < v:
                v, end = end, v
            start = v
        # 取位置给「集数左边是不是片名」用：
        # 括号型（[01-12]）和「- 03」必须取数字本身，否则起点落在分隔符/括号上会跨出片段；
        # 其它取整段起点，才能把 S01、第、全 这些标记一起切掉，不留残渣。
        span = m.span(1) if kind in ("br", "an", "anr", "brsingle") else (m.start(), m.end())
        break
    if start is not None and end is not None:
        if end < start:
            start, end = end, start
        if end - start > 2000:      # 明显不是集数区间
            end = start
    pack = (bool(_PACK_RE.search(t))
            or (start is not None and end is not None and end - start >= 3)
            or (start is None and season is not None))   # 只标了季 = 整季合集
    return {"season": season, "ep_start": start, "ep_end": end,
            "is_pack": pack, "show": _show_name(t, span)}



def _norm(text):
    """归一化用于匹配打分：小写、去掉所有非字母数字（保留中日韩）。"""
    return re.sub(r"[^0-9a-z\u3400-\u9fff\uf900-\ufaff]+", "", (text or "").lower())


def match_score(query, title):
    """标题与查询词的匹配程度，0~1。用于「越匹配越靠前」的排序。

    命中优先：标题里原样包含查询词的分数最高，且出现位置越靠前分越高
    （发布组习惯把片名放开头，后面跟一堆参数）。
    不包含时退化为字符覆盖率 + 序列相似度，整体打八折，永远排不到命中前面。
    """
    q, t = _norm(query), _norm(title)
    if not q or not t:
        return 0.0
    if q == t:
        return 1.0
    pos = t.find(q)
    if pos >= 0:
        # 开头命中 0.95，越靠后衰减，最低 0.80
        return max(0.95 - pos * 0.0025, 0.80)
    chars = set(q)
    cover = sum(1 for ch in chars if ch in t) / max(len(chars), 1)
    ratio = difflib.SequenceMatcher(None, q, t).ratio()
    return max(cover * 0.55, ratio * 0.6) * 0.8


def _clean_title(left):
    """把截出来的片名片段洗成干净标题：剥括号/发布组、点/下划线换空格、去空白。"""
    s = (left or "").strip()
    # 剥掉成对的前缀标签：[喵萌奶茶屋]【高清影视】等
    s = re.sub(r"^[\[【〔][^\]]{1,40}?[\]】〕]\s*", "", s)
    s = re.sub(r"^[\[【〔][^\]]{1,40}?[\]】〕]\s*", "", s)
    # 去掉尾部悬空的分隔符与半截括号（"片名 (2026)" 截到年份时左边会留下 "("）
    s = re.sub(r"[\s._\-(\[【]+$", "", s)
    # 点/下划线 → 空格（scene 命名 Title.2010 这种）
    s = re.sub(r"[._]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def parse_title(raw):
    """把一条种子名解析成 {title, year, season, episode, group, params}。

    策略：找质量锚点词（1080p/BluRay/x264/…）或年份，把**左边一截**当片名，
    右边当作技术参数。解析失败时 title 退回原词，由前端提示用户自行改。

    params 是从整串里抽出的技术信息，纯粹用于展示，不影响片名判断。
    """
    s = (raw or "").strip()
    if not s:
        return {"title": "", "year": "", "season": None, "episode": None,
                "group": "", "params": {}}

    # 1) 年份
    year = ""
    ym = _YEAR_RE.search(s)
    if ym:
        y = int(ym.group(1))
        if 1900 <= y <= 2030:
            year = str(y)

    # 2) 分集
    season = episode = None
    em = _EP_RE.search(s)
    if em:
        if em.group(1) is not None:
            season = int(em.group(1))
        if em.group(2) is not None:
            episode = int(em.group(2))
        elif em.group(3) is not None:
            episode = int(em.group(3))
        elif em.group(4) is not None:
            episode = int(em.group(4))
        elif em.group(5) is not None:
            episode = int(em.group(5))
    if episode is None:
        am = _EP_ANIME_RE.search(s)
        if am:
            v = int(am.group(1))
            if not 1900 <= v <= 2100:      # 排除 2020 这类年份
                episode = v

    # 3) 技术参数（从整串抽，展示用）
    params = {}
    low = s.lower()
    for q in _QUALS:
        if q.lower() in low:
            params[q.lower()] = True

    # 4) 发布组（末尾 token；跳过纯编码名如 AAC，避免把 AAC 当发布组）
    group = ""
    gm = _GRP_RE.search(s)
    if gm:
        g = gm.group(1).strip("-")
        if g.lower() not in _CODEC_SET:
            group = g

    # 5) 截一刀：找最早的锚点词 / 季集标记 / 年份，保留左边当片名。
    #    必须把「季集标记」也算进切点，否则像
    #    "MobLand S02E06 A Different Corner 1080p ..." 这种，只按质量词切会把
    #    S02E06 和集标题一起留在片名里，TMDB 直接搜空 → 识别不出来。
    cut = None
    # 5a) 季集标记（SxxExx / 第x集 / Episode x / E05 / 1x05 / 单独 Sxx 季 / "- 03"）
    #      → 片名到此为止。覆盖英文点分（Cyberpunk.Edgerunners.S02）、1x05 等写法，
    #        否则这些残留会让 TMDB 搜空。
    # 按 kind 取名再引用，**不要用索引** —— 以前是 _EP_PATTERNS[0/1/2/4/7][0]，
    # 加一条 anr 就整体错位（[7] 从 season 变成 an，片名会被多切一截）。
    _PAT = {k: rx for rx, k in _EP_PATTERNS}
    _EP_CUT_RES = (
        _EP_RE,
        _PAT["s"],           # SxxExx[-Exx]
        _PAT["cjk"],         # 第x集
        _PAT["all"],         # 全x集 / 共x集
        _PAT["e"],           # EPxx / Exx
        _PAT["season"],      # 单独 Sxx 季号
        re.compile(r"(?<![a-z0-9])\d{1,2}\s*[xX×]\s*\d{1,4}"),  # 1x05 / 1×05
    )
    for rx in _EP_CUT_RES:
        m = rx.search(s)
        if m:
            p = m.start()
            if p > 0 and (cut is None or p < cut):
                cut = p
    # 5b) 质量锚点词（1080p / BluRay / x264 / …）
    qm = _QUALS_RE.search(s)
    if qm:
        if cut is None or qm.start() < cut:
            cut = qm.start()
    # 5c) 年份（只在位置 > 0 时才算切点；片名本身是数字年份如《1917》不能切）
    if year:
        ypos = s.find(year)
        if ypos > 0 and (cut is None or ypos < cut):
            cut = ypos
    if cut is not None and cut > 0:
        left = s[:cut]
    else:
        left = s

    title = _clean_title(left)
    # 去掉片名尾巴上残留的集数/季数（"One Piece E1091" → "One Piece"），
    # 否则 TMDB 搜不准；分集信息已经单独抽出来了。
    # 依次剥：尾部方括号标签 → Episode 185 / S01E05 / E05 / - 03 / 第125集
    # （顺序由长到短；中文集数放宽到 4 位以支持早已破千的长番）
    title = re.sub(r"\s*[\[【][^\]】]{1,8}[\]】]\s*$", "", title).strip()
    title = re.sub(r"(?i)[\s._-]+episode\s*0*\d{1,4}$", "", title).strip()
    title = re.sub(r"(?i)[\s._-]+s\d{1,2}\s*[._-]?\s*e(?:p)?\s*0*\d{1,4}$",
                   "", title).strip()
    title = re.sub(r"[\s._-]+[Ee][Pp]?\s*0*\d{1,4}$", "", title).strip()
    title = re.sub(r"[\s\-—]+0*\d{1,4}$", "", title).strip()
    title = re.sub(r"\s*第\s*0*\d{1,4}\s*[季集话話]\s*$", "", title).strip()

    # 片名还是太脏（比如就剩数字/单个字母）就退回原词
    if not title or len(re.sub(r"[^0-9a-zA-Z\u3400-\u9fff\uf900-\ufaff]", "", title)) < 2:
        title = _clean_title(s)

    return {"title": title, "year": year, "season": season, "episode": episode,
            "group": group, "params": params}


# ---------------------------------------------------------------- 片名解析（统一入口）
# 三路融合择优，覆盖中英文电影/剧集、单集/区间、字幕组命名：
#   episode_info —— 中文剧集最强（[片名][第125-126集]、[国漫][片名][01-11]）
#   parse_title  —— 英文最强（Inception 2010、Episode 183、S01E02）
#   tortitle     —— 兜底第三路（「第二季」这类前两路都解不出的中文命名）
def parse_release(raw):
    """把一条种子名解析成 {title, year, season, episode, group, params}。

    与 parse_title 输出契约完全一致，但内部融合三路解析结果择优：
      1. episode_info 给的 show + ep_start/ep_end（中文剧集最可靠）
      2. parse_title 给的 title/year/episode（英文最可靠）
      3. tortitle 给的 title/season/episode（前两路都失败时的兜底）

    择优规则：片名取「有效字符最多」的那一路（越完整越优先）；
    季/集取「任一解出」者，优先 season+episode 都齐全的结果。
    """
    s = (raw or "").strip()
    if not s:
        return {"title": "", "year": "", "season": None, "episode": None,
                "group": "", "params": {}}

    # 三路并行计算（各自独立、无副作用）
    ep = episode_info(s)          # {season, ep_start, ep_end, is_pack, show}
    pt = parse_title(s)           # {title, year, season, episode, group, params}
    tt = None
    if _TorTitle is not None:
        try:
            d = _TorTitle(s).to_dict()
            tt = {
                "title": (d.get("title") or "").strip(),
                "year": (d.get("year") or "").strip(),
                "season": None,
                "episode": None,
                "group": (d.get("group") or "").strip(),
            }
            # tortitle 的 season 可能是 'S01'/'S1'，episode 可能是 'E01'/'E01-E11'
            seas = d.get("season")
            if seas:
                m = re.search(r"(\d+)", str(seas))
                if m:
                    tt["season"] = int(m.group(1))
            eps = d.get("episodes") or d.get("episode") or []
            if eps:
                nums = [int(x) for x in re.findall(r"\d+", str(eps))]
                if nums:
                    tt["episode"] = nums[0]
        except Exception:  # noqa: BLE001
            tt = None

    # 片名择优：按可靠性排序，不用字符数（脏结果往往更长）。
    #   episode_info.show  — 专门做片名抽取（中文剧集/英文 Episode N），非空即最高优先
    #   parse_title.title — 英文电影/剧集最可靠（Inception、Breaking Bad）
    #   tortitle.title   — 兜底（「第二季」这类前两路都空/脏时）
    title = ""
    year = pt.get("year") or ""
    season = None
    episode = None
    group = ""

    ep_show = (ep.get("show") or "").strip()
    pt_title = (pt.get("title") or "").strip()
    tt_title = (tt.get("title") or "").strip() if tt else ""

    def _ok(t):
        t = (t or "").strip()
        if not t:
            return False
        if len(re.sub(r"[^0-9a-zA-Z\u3400-\u9fff\uf900-\ufaff]", "", t)) < 2:
            return False
        if t in _SHOW_JUNK:
            return False
        return True

    if _ok(ep_show):
        title = ep_show
    elif _ok(pt_title):
        title = pt_title
    elif _ok(tt_title):
        title = tt_title

    # 统一清理片名尾巴上残留的季/集标记（"葬送的芙莉莲 第二季"、"A Record... Episode 183"）
    if title:
        title = re.sub(r"\s*\.[a-z0-9]{2,4}$", "", title, flags=re.IGNORECASE).strip()
        title = re.sub(r"\s*(?:第[一二三四五六七八九十百\d]+\s*[季期]|season\s*\d+)\s*$",
                       "", title, flags=re.IGNORECASE).strip()
        title = re.sub(r"(?i)\s*episode\s*0*\d{1,4}\s*$", "", title).strip()
        title = re.sub(r"\s*(?:第\s*\d{1,4}\s*[季集话話期]|[Ss]\d{1,2}\s*[Ee]\s*\d{1,4})\s*$",
                       "", title).strip()

    # 年份：parse_title 优先，tortitle 兜底
    if not year and tt and tt.get("year"):
        year = tt["year"]

    # 季：episode_info 优先（ep_start 时 season 常缺省为 1），否则 parse_title / tortitle
    season = ep.get("season")
    if season is None:
        season = pt.get("season")
    if season is None and tt:
        season = tt.get("season")

    # 集：episode_info 的 ep_start 优先（含中文区间第125-126集的起始）
    if ep.get("ep_start") is not None:
        episode = ep["ep_start"]
    elif pt.get("episode") is not None:
        episode = pt["episode"]
    elif tt and tt.get("episode") is not None:
        episode = tt["episode"]

    # 发布组：parse_title 优先，tortitle 兜底
    group = pt.get("group") or ""
    if not group and tt and tt.get("group"):
        group = tt["group"]

    params = pt.get("params") or {}

    return {"title": title, "year": year, "season": season, "episode": episode,
            "group": group, "params": params}


_META_CACHE = {}
_META_CACHE_MAX = 500
# 「没识别出来」的负缓存存活多久。命中结果永久有效，但否定结论必须能过期：
# 片子后来上架了、查询词被改对了、TMDB 一时抽风，都不能让它永远钉成「未识别」。
_META_NEG_TTL = 6 * 3600
# 落盘文件放在 finder 自己的状态目录下，但**必须是独立文件**：
# organizer 那几个 json 是入库进程的内存快照，外部写入会被判成「外部删除」
# 直接删种子（见 README 红线），不能混用。
_META_CACHE_FILE = os.path.join(organizer.STATE_DIR, "meta_cache.json")
_META_SAVE_LOCK = threading.Lock()
_META_FILE_LOCK = threading.Lock()
_META_SAVE_TS = {"at": 0.0, "timer": None}


def _meta_cache_load():
    """启动时把上次的识别结果读回来。重启后第一次点开卡片也是 0 秒。"""
    try:
        with open(_META_CACHE_FILE, "r", encoding="utf-8") as fh:
            d = json.load(fh)
    except FileNotFoundError:
        return
    except Exception as exc:        # noqa: BLE001 —— 缓存坏了就当没有，不能拦启动
        print(f"[find-helper] 详情识别缓存读取失败（忽略）：{exc}")
        return
    if not isinstance(d, dict):
        return
    for k, v in list(d.items())[-_META_CACHE_MAX:]:
        if isinstance(v, dict) and "match" in v:
            _META_CACHE[k] = v
    print(f"[find-helper] 详情识别缓存已载入 {len(_META_CACHE)} 条"
          f"（重启后点开这些片不再等 TMDB）")


def _meta_cache_flush():
    """把当前快照原子写盘。调用方负责放进后台线程 —— 数据盘是 USB 外置的，
    写 500KB 可能几十毫秒，绝不能挂在用户那次请求上。

    ★ 写文件本身也必须串起来：以前只锁了「取快照」那一步，真正的 I/O 在锁外，
    而且所有 flush 共用 `meta_cache.json.tmp` 这一个路径。定时器补写和直接
    触发撞在一起时，两个线程会同时 open 同一个 tmp、各自从偏移 0 写 ——
    os.replace 之后文件里是两次快照的交叉内容，下次启动读到非法 JSON 就
    整份缓存丢掉（而 except 又把错误吞了，完全无声）。"""
    with _META_SAVE_LOCK:
        _META_SAVE_TS["timer"] = None
        _META_SAVE_TS["at"] = time.time()
        snap = dict(_META_CACHE)
    if not _META_FILE_LOCK.acquire(blocking=False):
        return                  # 已经有一次写盘在跑，这次的快照下次还会写
    tmp = None
    try:
        os.makedirs(os.path.dirname(_META_CACHE_FILE), exist_ok=True)
        tmp = "%s.%d.tmp" % (_META_CACHE_FILE, threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(snap, fh, ensure_ascii=False)
        os.replace(tmp, _META_CACHE_FILE)      # 原子替换，写一半断电也不会坏
        tmp = None
    except Exception:           # noqa: BLE001
        pass
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass
        _META_FILE_LOCK.release()


def _meta_cache_save_later():
    """节流落盘：距上次写盘不足 15 秒就先排一个补写定时器。

    ★ 定时器这一步不能省。只做「15 秒内跳过」的话，一批识别全挤在同一窗口里，
    只有第一条被写进去，后面几条再没有新请求来触发 —— 增量永远丢在内存里。
    实测落盘文件只有 1077 字节就是这么来的。
    """
    now = time.time()
    fire = False
    with _META_SAVE_LOCK:
        if now - _META_SAVE_TS["at"] >= 15:
            _META_SAVE_TS["at"] = now
            fire = True
        elif _META_SAVE_TS["timer"] is None:
            t = threading.Timer(20, _meta_cache_flush)
            t.daemon = True
            _META_SAVE_TS["timer"] = t
            t.start()
            return
    if fire:
        threading.Thread(target=_meta_cache_flush, daemon=True).start()


def meta_cache_flush(timeout=3.0):
    """把当前快照**同步**写盘（进程退出前 / 测试里）。

    ★ 2026-11-21（第五十三轮）：`_meta_cache_save_later()` 是「15 秒内不重复写、
    否则排一个 20 秒定时器」。进程在定时器到点前退出（改代码 restart 最频繁的
    就是这种），那批识别结果全丢 —— 实测内存里 40 条、盘上只有 10 条，
    重启后 30 个片名再问一遍 TMDB（共享 key 的额度）。
    `lib_poster` 第四十四轮就有 atexit 收尾，这里当时漏了，同一份代码里两套节流
    一套有收尾一套没有。定时器要先撤掉，不然它会跟这次写盘抢同一份文件。
    """
    with _META_SAVE_LOCK:
        t = _META_SAVE_TS.get("timer")
        _META_SAVE_TS["timer"] = None
    if t is not None:
        try:
            t.cancel()
        except Exception:          # noqa: BLE001
            pass
    if not _META_FILE_LOCK.acquire(timeout=max(0.05, timeout)):
        # 另一次写盘还没结束：它写的快照一定比现在这份旧，但宁可先放着也不再排队
        return False
    tmp = None
    try:
        snap = dict(_META_CACHE)
        # 落盘也守一次上限：正常路径由 meta_lookup() 的「满了先 pop 最旧」维持，
        # 但谁都能往 _META_CACHE 里塞（读回、测试、将来新入口），文件不该跟着涨。
        if len(snap) > _META_CACHE_MAX:
            snap = dict(list(snap.items())[-_META_CACHE_MAX:])
        os.makedirs(os.path.dirname(_META_CACHE_FILE), exist_ok=True)
        tmp = "%s.%d.tmp" % (_META_CACHE_FILE, threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(snap, fh, ensure_ascii=False)
        os.replace(tmp, _META_CACHE_FILE)
        tmp = None
        _META_SAVE_TS["at"] = time.time()
        return True
    except Exception:              # noqa: BLE001
        return False
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass
        _META_FILE_LOCK.release()


def _meta_cache_atexit():
    if sys.is_finalizing():
        # 解释器已经在收尾：这时写盘会碰到已经拆掉的模块/锁，宁可丢掉这几条缓存。
        return
    _flush_on_exit("atexit")


atexit.register(_meta_cache_atexit)


def _flush_on_exit(why="atexit"):
    """退出前把两份「节流落盘」的缓存各写一次。

    ★ 2026-11-21（第五十三轮）：`atexit` 只在**正常结束**时跑。`docker restart` /
    `docker stop` 发的是 SIGTERM，默认动作是原地终止 —— atexit 根本不执行，
    两份缓存的窗口增量（实测 30 条识别）每次都丢。所以除了注册 atexit，
    还要把同一段收尾挂到信号上（见 `_on_signal_shutdown`）。
    """
    # 先把后台线程叫停，再写盘：tmdb-net 的刷新线程会一边跑一边 print，
    # 与解释器收尾赛跑时能让退出码变成 0xC0000409（第六十八轮的坑）。
    try:
        _tn = sys.modules.get("tmdb_net")
        stop = getattr(_tn, "_shutdown", None) if _tn is not None else None
        if callable(stop):
            stop()
    except Exception:              # noqa: BLE001
        pass
    try:
        meta_cache_flush(timeout=2.0)
    except Exception:              # noqa: BLE001
        pass
    try:
        lib_poster_flush()
    except Exception:              # noqa: BLE001
        pass


def _on_signal_shutdown(signum, frame=None):
    """SIGTERM / SIGINT：先落盘再退出（容器 restart 走的就是这条路）。"""
    try:
        print(f"[find-helper] 收到信号 {signum}，先把缓存落盘再退出", flush=True)
    except Exception:              # noqa: BLE001
        pass
    _flush_on_exit("signal")
    raise SystemExit(0)


def install_signal_handlers():
    """挂 SIGTERM/SIGINT。Windows 上 SIGTERM 无法捕获（os.kill 直接 TerminateProcess），
    那边只对 Ctrl+C 有效 —— 所以两套收尾都要有：atexit 管正常结束，信号管容器重启。"""
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _on_signal_shutdown)
        except (ValueError, OSError, RuntimeError):
            pass



def _meta_alts(t):
    """同名歧义候选（前 4 个），供前端「不是这部？」切换。失败返回 []。"""
    try:
        res = _tmdb_multi(t, "zh-CN", 5, 1)
        if res is None:
            return []
        out = []
        for r in res[:4]:
            if r.get("media_type") not in ("movie", "tv"):
                continue
            zh_ = r.get("title") or r.get("name") or ""
            if not zh_:
                continue
            out.append({
                "tmdb_id": r.get("id"),
                "kind": r.get("media_type"),
                "title": zh_,
                "year": (r.get("release_date") or r.get("first_air_date") or "")[:4],
                # 候选缩略图只显示 72px，w200 足够；主海报走 w342 与发现页共享缓存
                "poster": (f"https://image.tmdb.org/t/p/w200{r['poster_path']}"
                           if r.get("poster_path") else ""),
            })
        return out
    except Exception:  # noqa: BLE001
        return []


# ★ 2026-11-21（第五十二轮）：同一个片名的「正在查」也要排队（single-flight）。
#   以前只有 _META_CACHE：一台设备刚点开、请求还没回来时，第二、三台设备各查一遍。
#   实测 3 台设备预取同样 8 个片名 → TMDB 被打了 14 次（单台只要 8 次），
#   共享 key 的额度按设备数翻倍烧。排队键与缓存键一致（片名+年份，小写）。
_META_FLIGHT = {}
_META_FLIGHT_LOCK = threading.Lock()
# 等多久就自己算：领飞那条要是卡在超时上，排队的人不能跟着一起卡死。
_META_FLIGHT_WAIT = 25.0


def _meta_key(title, year):
    return (title + "|" + (year or "")).lower()


def _meta_cached(key):
    """命中且可用才返回（负缓存要过期，见 _meta_lookup_impl 里那段注释）。"""
    cached = _META_CACHE.get(key)
    if not cached:
        return None
    if cached.get("match") or (time.time() - (cached.get("ts") or 0) < _META_NEG_TTL):
        return cached
    return None


def _jav_match(raw, parsed):
    """识别番号并返回 JavBus match 字典；非番号/未命中返回 None。

    只在 JavBus 确认番号存在（get_meta 返回非空且带 title）时才接管，
    误判或抓取失败一律回落 TMDB，绝不影响普通片名。
    """
    if JAV_SCRAPE != "1":
        return None
    code = jav_meta.extract_code(raw) or jav_meta.extract_code(parsed.get("title") or "")
    if not code:
        return None
    try:
        meta = jav_meta.get_meta(code)
    except Exception:  # noqa: BLE001
        return None
    if not meta or not meta.get("title"):
        return None

    acts = meta.get("actresses") or []
    genres = meta.get("genres") or []
    parts = []
    if acts:
        parts.append("出演：" + " / ".join(acts))
    if genres:
        parts.append("分类：" + " / ".join(genres))
    return {
        "zh": meta.get("title") or code,
        "en": "",
        "ja": "",
        "year": (meta.get("date") or "")[:4],
        "kind": "movie",
        "overview": "\n".join(parts),
        "poster": "/api/jav/poster?code=" + urllib.parse.quote(code),
        "jav_code": code,
        "actresses": acts,
        "genres": genres,
    }


def meta_lookup(raw, jav=False):
    """点击单条结果或批量预取时调用：解析片名 → 识别元数据。

    - 成人上下文（jav=True）：**只**做「番号 → JavBus」识别；提取不到番号或 JavBus
      未命中直接返回空，绝不回落 TMDB（防止写真集 / SiteRip / 合集等无番号成人资源
      被 TMDB 模糊撞车成无关老电影，同时节省 TMDB 额度）。
    - 普通上下文（jav=False）：走 TMDB 识别（带内存缓存与单飞去重）。
    """
    parsed = parse_release(raw)

    if jav:
        jav_res = _jav_match(raw, parsed)
        return {"parsed": parsed, "match": jav_res, "alts": []}

    t = (parsed.get("title") or "").strip()
    if not t:
        return {"parsed": parsed, "match": None, "alts": []}

    key = _meta_key(t, parsed.get("year"))
    cached = _meta_cached(key)
    if cached is not None:
        return {"parsed": parsed, "match": cached["match"], "alts": cached["alts"]}

    # 单飞：领飞的人建 Event，后来的人在它上面等；等到就直接吃缓存，等不到
    # （领飞失败/超时/只是网络抖动没写缓存）自己补一次 —— 不排队到天荒地老。
    waiter = None
    me = None
    with _META_FLIGHT_LOCK:
        waiter = _META_FLIGHT.get(key)
        if waiter is None:
            me = threading.Event()
            _META_FLIGHT[key] = me
    if waiter is not None:
        waiter.wait(_META_FLIGHT_WAIT)
        cached = _meta_cached(key)
        if cached is not None:
            return {"parsed": parsed, "match": cached["match"], "alts": cached["alts"]}
        return _meta_lookup_impl(parsed, t, key)
    try:
        return _meta_lookup_impl(parsed, t, key)
    finally:
        with _META_FLIGHT_LOCK:
            _META_FLIGHT.pop(key, None)
        if me is not None:
            me.set()


def _meta_lookup_impl(parsed, t, key):
    """真去查 TMDB（含失败降级与写缓存）。只由 `meta_lookup()` 调用。"""
    if key in _META_CACHE:
        cached = _META_CACHE[key]
        # ★ 负缓存要过期。命中（match 有值）永久有效，但「没识别出来」必须能自愈：
        #   以前这里不看时间，一次 TMDB 抖动写进去的 None 会跟着 meta_cache.json
        #   一路重启，只有等攒够 500 条把它挤出去才恢复 —— 用户看到的就是
        #   「某几部片的海报简介永远出不来，其它都正常」，极难归因。
        if cached.get("match") or (time.time() - (cached.get("ts") or 0)
                                   < _META_NEG_TTL):
            return {"parsed": parsed, "match": cached["match"], "alts": cached["alts"]}

    match = None
    probe = {}          # tmdb_lookup 往里写「这次到底是网络失败还是确实没有」
    try:
        # 年份**不拼进查询词**（"Inception 2010" 会搜出 0 条），只作为打分加分传进去。
        # ★ 以前第一次不传 year_hint，match 为空时再拿同一个词原样查第二遍 ——
        #   两轮的查询词和语言完全相同，前两个 search 请求是纯重复。实测
        #   「教父」「泰坦尼克号」这类常落在重试路径上，白多付一轮 1~2s。
        match = tmdb_lookup(t, timeout=4, retries=1,
                            year_hint=parsed.get("year"), need_ja=False,
                            probe=probe)
    except Exception:
        match = None
    # 失败降级：去掉末尾 1~2 个词再搜（治 "The Office US" 这类国家后缀）
    if match is None:
        words = t.split()
        for drop in (1, 2):
            if len(words) <= drop:
                break
            try:
                match = tmdb_lookup(" ".join(words[:-drop]),
                                    timeout=4, retries=1, need_ja=False,
                                    probe=probe)
            except Exception:
                match = None
            if match:
                break

    # 「不是这部？」候选：识别成功时直接复用 tmdb_lookup 顺带带回来的 zh-CN
    # 搜索结果（同一批数据，零额外请求）。只有彻底没识别出来时才补查一次 ——
    # 那条路径本来就已经慢了，多这一个请求无所谓。
    alts = (match or {}).get("candidates") or []
    if match:
        match.pop("candidates", None)   # 候选已单独放进 alts，别让 match 冗余
    if not alts:
        alts = _meta_alts(t)

    result = {"match": match, "alts": alts, "ts": time.time()}
    # ★ 只有「确定没匹配上」才允许写缓存。网络失败（一个响应都没拿到）时写进去
    #   就成了永久负缓存：网络恢复后这个片名照样秒回「未能识别」，而
    #   warm_top_meta 每次搜索还会主动预热 6 条，TMDB 一抖就是批量生产。
    if match is None and not probe.get("definitive"):
        return {"parsed": parsed, "match": None, "alts": alts}
    if len(_META_CACHE) >= _META_CACHE_MAX:
        _META_CACHE.pop(next(iter(_META_CACHE)))
    _META_CACHE[key] = result
    _meta_cache_save_later()
    return {"parsed": parsed, "match": match, "alts": alts}


def _warm_one(title, delay):
    """延迟预热一个片名。★ 延迟不是偷懒：搜索结果一回来用户往往立刻点开第一张卡，
    这 6 个预热任务若马上开跑，会占满 _TMDB_POOL 把用户的请求排在后面 ——
    预热本该是「提前做好」，不能变成「抢先插队」。"""
    try:
        if delay > 0:
            time.sleep(delay)
        meta_lookup(title)
    except Exception:  # noqa: BLE001
        pass


def warm_top_meta(rows):
    """后台预热：把匹配度最高的几部片提前识别并塞进 _META_CACHE。

    用户点开详情卡时直接命中缓存，免去现场等 TMDB 的延迟。纯尽力而为，
    失败/超时都不影响主流程；同一片名多次搜索也只算一次（命中缓存即跳过）。
    """
    if not _WARM_ON:
        return
    strong = sorted(rows, key=lambda x: -x.get("score", 0))[:6]
    for i, r in enumerate(strong):
        title = (r.get("title") or "").strip()
        if not title:
            continue
        # meta_lookup 内部按解析后的「片名|年份」做缓存键，这里直接传种子名，
        # 复用同一套解析+缓存逻辑，保证用户点击时的 key 能对上。
        # 延迟 1.2s 起步、逐个后错开，确保用户点开卡片时池子是空的。
        try:
            _WARM_POOL.submit(_warm_one, title, 1.2 + 0.6 * i)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- 批量预取
# 发现页点开影片、搜索页点开结果卡，原本都要「点了才现场打 TMDB」，一次 0.3~1.9 秒，
# 用户看到的就是「等一会儿才完整」。
# 现在改成：卡片一出现就在后台把数据算好。但**不能让前端并发几十个 fetch** ——
# 浏览器对同源（HTTP/1.1）只有 6 条连接，40 个预取请求会把用户真正点击的那一条
# 挤到队尾，越预取越慢。所以统一由服务端开**一条** NDJSON 流逐条写回：
#   浏览器只占 1 条连接；服务端用小池控并发；谁先算完谁先回（先到先得）。
_DETAIL_BATCH_MAX = 60      # 一屏 40 张卡 + 热门条 8 张，留点余量
_META_BATCH_MAX = 24

# 详情池：一条 detail 请求 = 1 个 TMDB GET。6 条并发正好压在 organizer 的
# 8 条 keep-alive 连接之内，不会为了预取频繁新建 TLS。
_DETAIL_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="dpref")
# 识别池：**不能**用 _TMDB_POOL。meta_lookup → tmdb_lookup 会把子任务提交到
# _TMDB_POOL 并阻塞等结果，父任务若也在同一个池里，16 个 worker 全在等自己
# 排队的子任务 —— 直接死锁。所以另开一个池。
# 8 路 × 每路 1~3 个 tmdb 请求 ≈ 8~24，贴着 _TMDB_POOL(16) 但不至于把它占满 ——
# 用户自己点开详情卡那次请求还能插得进去。原来是 4 路：搜索页一次预取前 40 行，
# 4 路要 5~10 秒才排完，用户点第 5 行时它多半还在队尾（实测切排序后前 40 行 0 行就绪）。
_META_BATCH_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="mpref")
# 流式搜索的「识别」也要单独一个池，理由同上：_resolve_for_stream → tmdb_lookup
# 会把子任务提交进 _TMDB_POOL 并阻塞等。以前这里直接 submit 到 _TMDB_POOL，
# 十几次并发中文搜索就能让 16 个 worker 全在等自己排队的子任务 —— 死锁，
# 而且 tmdb_lookup 里的 fut.result() 没有超时，HTTP 线程会一直堆着，
# 表现为「用一会儿之后海报/简介全都转圈，重启才好」。
_STREAM_META_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="smeta")


def detail_stream(pairs, cancel=None):
    """把一批 (kind, tid) 的详情并发取回，**按完成顺序**逐条 yield。

    每个 item 就是一行 NDJSON，由 HTTP handler 负责写 socket。单条失败只吐
    {"k":..,"err":..}，不让整批挂掉 —— 预取是尽力而为，缺几条前端会回落成
    单条请求，用户完全无感。

    ★ 2026-11-21（第七十一轮）：和 `meta_batch_stream` 一样接 `cancel`。这条链一次
      最多 60 个 id、每个一次 TMDB 请求，前端换页/关标签之后照旧算完就是白烧额度
      （第 68 轮只补了种子名那条，这里漏了 —— 同一类问题的另一半）。
    """
    futs = {}
    for kind, tid in pairs:
        if cancel is not None and cancel.is_set():
            break
        try:
            futs[_DETAIL_POOL.submit(organizer.tmdb_detail, tid, kind)] = f"{kind}:{tid}"
        except RuntimeError:        # 解释器正在退出
            break
    try:
        for fut in as_completed(futs):
            k = futs[fut]
            try:
                r = fut.result()
            except Exception as exc:    # noqa: BLE001
                r = {"error": f"{type(exc).__name__}: {exc}"}
            if isinstance(r, dict) and r.get("detail"):
                yield {"k": k, "d": r["detail"]}
            else:
                yield {"k": k, "err": str((r or {}).get("error") or "取不到详情")}
            if cancel is not None and cancel.is_set():
                break
    finally:
        if cancel is not None and cancel.is_set():
            dropped = sum(1 for f in futs if f.cancel())
            if dropped:
                print(f"[find-helper] 详情预取被取消，撤掉 {dropped} 条还没开始的请求")
    yield {"done": True, "n": len(futs)}


def meta_batch_stream(titles, cancel=None, jav=True):
    """按完成顺序逐条 yield 种子名的识别结果（结构同 /api/meta）。

    ★ 2026-11-21（第六十八轮）：`cancel` 置位（前端换页/关标签）之后**不再等剩下的**，
      并且把还没开跑的 future `cancel()` 掉。以前这里一律等满 24 条：一轮预取每条
      要一次 TMDB 请求，用户 1 秒就划走了，剩下的 23 次照打 —— 白烧共享 key 的额度，
      馒头/公开站的额度和 TMDB 的限流是两条独立的坑。
      `cancel()` 只能撤掉「还在队列里没被 worker 拿走」的那些；已经发出去的 HTTP
      请求撤不回（和搜索那条链一样，换异步栈不值）。
    """
    # ★ 第五十二轮：一次请求里重复的片名只查一次，结果再分发给每一行。
    #   前端「预取」是按卡片来的，同一部片的多个种子会各带一行；以前一行一次
    #   TMDB 请求（实测同一条重复 2 次 → 2 次调用）。
    futs = {}
    seen = {}
    dups = []
    for t in titles:
        if cancel is not None and cancel.is_set():
            break
        k = (t or "").strip().lower()
        if not k:
            continue
        if k in seen:
            dups.append((k, t))
            continue
        seen[k] = t
        try:
            futs[_META_BATCH_POOL.submit(meta_lookup, t, jav)] = t
        except RuntimeError:
            break
    got = {}
    try:
        for fut in as_completed(futs):
            t = futs[fut]
            try:
                r = fut.result()
            except Exception as exc:    # noqa: BLE001
                r = {"parsed": {}, "match": None, "alts": [],
                     "error": f"{type(exc).__name__}: {exc}"}
            got[(t or "").strip().lower()] = r
            yield {"t": t, "meta": r}
            if cancel is not None and cancel.is_set():
                break
        for k, t in dups:
            if k in got:
                yield {"t": t, "meta": got[k]}
    finally:
        if cancel is not None and cancel.is_set():
            dropped = sum(1 for f in futs if f.cancel())
            if dropped:
                print(f"[find-helper] 预取被取消，撤掉 {dropped} 条还没开始的识别")
    yield {"done": True, "n": len(futs)}


# ---------------------------------------------------------------- 海报代理
# 直连 image.tmdb.org 在境内经常慢/被墙，浏览器直接 <img src> 会一直转圈。
# 改成经服务端转发：带超时 + 内存缓存（同一张图只拉一次），拉不到就秒回一张
# 透明占位图，UI 立刻稳定，不会卡在加载中。
_POSTER_CACHE = {}
_POSTER_CACHE_MAX = 300
# ★ 必须落盘：TMDB 图片 CDN（Bunny）单张实测 1.2~1.8 秒，而浏览器同源只有 6 条
#   连接 —— 40 张卡片光拉图就要 13 秒。内存缓存只在进程活着时有效，容器一重启
#   （改代码重启最频繁）就全冷，每次重付一遍。落盘后重启/换浏览器/清缓存都只是
#   本地读盘（USB 盘 5~20ms）。
_POSTER_DISK = os.path.join(STATE_DIR, "poster")
_POSTER_DISK_MAX = 300 * 1024 * 1024      # 300MB ≈ 数千张 w185/w342
_POSTER_DISK_FLOOR = int(_POSTER_DISK_MAX * 0.8)
_POSTER_INDEX = None                      # {文件名: (字节, mtime)}，懒加载一次
_POSTER_INDEX_LOCK = threading.Lock()
_POSTER_DISK_BYTES = 0
_POSTER_FLIGHT = {}                       # url -> Event：同一张图只打一次 CDN
_POSTER_FLIGHT_LOCK = threading.Lock()
_POSTER_WARM_POOL = None
_POSTER_WARM_LOCK = threading.Lock()
# 1×1 透明 PNG，作为拉取失败时的兜底占位（体积已压到最小）。
_PLACEHOLDER_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def _sniff_image_type(data):
    """按魔数探测图片 content-type（JPEG/PNG/WebP/GIF/AVIF），认不出回 application/octet-stream。"""
    if data[:2] == b"\xff\xd8":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis"):
        return "image/avif"
    return "application/octet-stream"


def _poster_name(u):
    """URL → 磁盘文件名。用 sha1 定长命名：URL 里的 `/` 和 `?` 不能进文件名。"""
    return hashlib.sha1(u.encode("utf-8")).hexdigest() + ".img"


def _poster_index_get():
    """首次调用扫一遍目录建立「文件名 → 大小/mtime」索引，之后只增量维护。

    ★ 不能每次淘汰都 listdir：目录里几千个文件、又是 USB 盘，扫一次要几百毫秒。
      索引只在进程内维护，进程重启后重扫一次（几千次 stat，约 0.2~0.5 秒，只跑一次）。
    """
    global _POSTER_INDEX, _POSTER_DISK_BYTES
    if _POSTER_INDEX is not None:
        return _POSTER_INDEX
    idx, total = {}, 0
    try:
        with os.scandir(_POSTER_DISK) as it:
            for e in it:
                try:
                    if not e.is_file():
                        continue
                    st = e.stat()
                except OSError:
                    continue
                idx[e.name] = (st.st_size, st.st_mtime)
                total += st.st_size
    except OSError:
        pass                                   # 目录还不存在 = 空缓存
    _POSTER_INDEX = idx
    _POSTER_DISK_BYTES = total
    return idx


def _poster_disk_get(u):
    p = os.path.join(_POSTER_DISK, _poster_name(u))
    try:
        with open(p, "rb") as f:
            data = f.read()
    except OSError:
        return None
    if not data:
        return None
    # ★ 刷 mtime 只改了磁盘，_POSTER_INDEX 里存的还是写入那一刻的时间；而淘汰
    #   恰恰是按索引里的 mtime 升序删。于是「最近反复被打开」的热门海报在索引里
    #   仍是最旧的，容量超限时第一个被删，下次又要回源 —— 越热越容易被淘汰。
    #   两边一起更新，索引才是真的 LRU。
    stamp = time.time()
    name = _poster_name(u)
    try:
        os.utime(p)
    except OSError:
        pass
    try:
        with _POSTER_INDEX_LOCK:
            idx = _poster_index_get()
            if name in idx:
                idx[name] = (idx[name][0], stamp)
    except Exception:          # noqa: BLE001 —— 索引维护失败不影响返回图片
        pass
    return data


def _poster_prune():
    """超上限时按 mtime 从旧到新删到 80%，避免每写一张就淘汰一次。"""
    global _POSTER_DISK_BYTES
    with _POSTER_INDEX_LOCK:
        idx = _poster_index_get()
        items = sorted(idx.items(), key=lambda kv: kv[1][1])
        total = _POSTER_DISK_BYTES
        for name, (size, _mt) in items:
            if total <= _POSTER_DISK_FLOOR:
                break
            path_i = os.path.join(_POSTER_DISK, name)
            try:
                os.remove(path_i)
                gone = True
            except OSError:
                # ★ 2026-11-21（第 74 轮）：删不掉时**不能**当成已删。
                #   以前这里一律 pop + 减字节，于是 Windows 上「文件正被另一个线程
                #   打开」的那一刻，记账会比磁盘少 4KB，索引也把这张图忘掉了 ——
                #   之后既不再淘汰它，容量上限也就形同虚设，越攒越多。
                #   只有确认文件真的不在了（别人先删掉了）才记账。
                gone = not os.path.exists(path_i)
            if not gone:
                continue
            idx.pop(name, None)
            total -= size
        _POSTER_DISK_BYTES = max(0, total)


def _poster_disk_put(u, data):
    global _POSTER_DISK_BYTES
    name = _poster_name(u)
    tmp = None
    try:
        os.makedirs(_POSTER_DISK, exist_ok=True)
        tmp = os.path.join(_POSTER_DISK, name + ".tmp")
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, os.path.join(_POSTER_DISK, name))
    except OSError:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass
        return
    over = False
    with _POSTER_INDEX_LOCK:
        idx = _poster_index_get()
        old = idx.get(name)
        _POSTER_DISK_BYTES += len(data) - (old[0] if old else 0)
        idx[name] = (len(data), time.time())
        over = _POSTER_DISK_BYTES > _POSTER_DISK_MAX
    if over:
        try:
            _poster_prune()
        except OSError:
            pass


# ---- 图片 CDN 的连接复用 ----
# ★ 为什么单独做一套：每张图走 urllib 都是「新建 TLS → 取 40KB → 关」，握手占大头，
#   而 image.tmdb.org 是多边缘 IP，握手阶段恰好最容易碰上坏 IP（TLS EOF）。
#   实测同一批 8 张 w185 顺序取：每次新建 5.67s / 成功 5/8；复用连接 2.40s / 成功 8/8。
#   这直接决定「全冷」时整面海报墙是 19 秒还是 6 秒。
_POSTER_KA_HOST = "image.tmdb.org"
_POSTER_KA_IDLE = []               # [(conn, 归还时间)]
_POSTER_KA_MAX = 8                 # 预热 6 + 零星请求，再多就是白占连接
_POSTER_KA_TTL = 60.0              # CloudFront 会静默掐空闲连接，超过就重连
_POSTER_KA_LOCK = threading.Lock()
_POSTER_KA_SSL = ssl.create_default_context()


def _poster_conn_get():
    """借一条空闲连接；没有可用就返回 None（调用方新建）。借出即独占。"""
    now = time.time()
    while True:
        with _POSTER_KA_LOCK:
            if not _POSTER_KA_IDLE:
                return None
            conn, ts = _POSTER_KA_IDLE.pop()
        sock = conn.sock
        dead = sock is None or sock.fileno() == -1 or now - ts > _POSTER_KA_TTL
        if not dead:
            try:
                # 可读 = 对端已发 FIN 或有脏数据。不探这一下，直接发请求会一直
                # 阻塞到 socket 超时（实测偶发卡 6~10 秒），比重新握手还亏。
                dead = bool(select.select([sock], [], [], 0)[0])
            except Exception:          # noqa: BLE001
                dead = True
        if dead:
            try:
                conn.close()
            except Exception:          # noqa: BLE001
                pass
            continue
        return conn


def _poster_conn_put(conn):
    with _POSTER_KA_LOCK:
        if len(_POSTER_KA_IDLE) < _POSTER_KA_MAX:
            _POSTER_KA_IDLE.append((conn, time.time()))
            return
    try:
        conn.close()
    except Exception:                  # noqa: BLE001
        pass


def _poster_conn_drop():
    """清空空闲连接：失败后同一 IP 上剩下的多半也坏了。"""
    with _POSTER_KA_LOCK:
        items = _POSTER_KA_IDLE[:]
        _POSTER_KA_IDLE.clear()
    for conn, _ts in items:
        try:
            conn.close()
        except Exception:              # noqa: BLE001
            pass


def _poster_http_get(u, timeout=5, retries=3):
    """复用连接取一张图，返回 bytes 或 None。4xx 不重试（图不存在，重试一样）。"""
    path = u[len("https://" + _POSTER_KA_HOST):] or "/"
    for attempt in range(max(1, retries)):
        conn = _poster_conn_get()
        try:
            if conn is None:
                conn = http.client.HTTPSConnection(
                    _POSTER_KA_HOST, timeout=timeout, context=_POSTER_KA_SSL)
                conn.connect()             # 走 tmdb_net 打过补丁的 getaddrinfo
            else:
                try:
                    conn.sock.settimeout(timeout)
                except Exception:          # noqa: BLE001
                    pass
            conn.request("GET", path, headers={"User-Agent": UA, "Accept": "image/*"})
            resp = conn.getresponse()
            data = resp.read()
            status = resp.status
            if status == 200 and data:
                _poster_conn_put(conn)
                return data
            _poster_conn_put(conn)         # 4xx 也说明连接是活的，留着还能用
            if 400 <= status < 500:
                return None
        except Exception:                  # noqa: BLE001
            try:
                conn.close()
            except Exception:              # noqa: BLE001
                pass
            _poster_conn_drop()
        if attempt + 1 < max(1, retries):
            time.sleep(0.15 * (attempt + 1))
    return None


def _poster_download(u):
    """同一 URL 只真正下载一次：已在途就等它，别让浏览器 6 条连接各打一遍 CDN。

    返回 (data, owner)。owner=False 表示「等的是别人的结果」，调用方拿到 None
    时应该回缓存里再查一次，查不到才回落占位图。
    """
    with _POSTER_FLIGHT_LOCK:
        ev = _POSTER_FLIGHT.get(u)
        owner = ev is None
        if owner:
            ev = threading.Event()
            _POSTER_FLIGHT[u] = ev
    if not owner:
        ev.wait(timeout=15)
        return None, False
    data = None
    try:
        if TMDB_PROXY:
            # 配了代理就走代理（代理优先，此时容器内没法直连，复用连接也没意义）
            data = fetch(u, timeout=5, retries=4, opener=TMDB_OPENER)
        else:
            # ★ 2026-11-26：3 次不够。image.tmdb.org 的可用边缘 IP 常常只剩
            #   一两个（探测时另一个正抽风），而每次重连会轮换到下一个 IP ——
            #   实测同一张图「这次失败、下次成功」各占一半，失败的那些 0.7 秒
            #   就跑完了 3 次（TLS EOF 是瞬时的，不是超时）。重试到 6 次，
            #   把「连续 6 次都抽到坏 IP」的概率压到很低，代价只是坏情况下多
            #   花 1 秒左右；本来这条路径就是后台预热/懒加载，用户看不到。
            data = _poster_http_get(u, timeout=5, retries=6)
    except Exception:                          # noqa: BLE001
        data = None
    finally:
        with _POSTER_FLIGHT_LOCK:
            _POSTER_FLIGHT.pop(u, None)
        ev.set()
    return data, True


def poster_proxy(u):
    """转发 TMDB 图片，返回 (bytes, from_cache, content_type, ok)。只放行 image.tmdb.org，防 SSRF。

    ★ 失败**不写缓存**。image.tmdb.org 走 Bunny CDN，单个 IP 会被间歇性干扰
      （实测同一个 IP 一次 200、下一次 TLS EOF，成功率约 50%），所以：
      ① 重试 3 次（每次 tmdb_net 会换一个 IP 试）；
      ② 真拿不到就只返回占位图、不进缓存 —— 否则这张海报会被永久钉死成占位图，
        刷新多少次都出不来。
    ★ ok=False（占位图）时调用方必须回 `no-store`：浏览器要是把占位图按一周缓存，
      那张海报就真的永远出不来了。
    """
    if u in _POSTER_CACHE:
        data = _POSTER_CACHE[u]
        return data, True, _sniff_image_type(data), True

    data = _poster_disk_get(u)
    if data:
        if len(_POSTER_CACHE) >= _POSTER_CACHE_MAX:
            _POSTER_CACHE.pop(next(iter(_POSTER_CACHE)))
        _POSTER_CACHE[u] = data
        return data, True, _sniff_image_type(data), True

    data, owner = _poster_download(u)
    if not owner:                              # 等别人下完，回缓存补一次
        data = _POSTER_CACHE.get(u) or _poster_disk_get(u)
    if not data:
        return _PLACEHOLDER_PNG, False, "image/png", False

    if len(_POSTER_CACHE) >= _POSTER_CACHE_MAX:
        _POSTER_CACHE.pop(next(iter(_POSTER_CACHE)))
    _POSTER_CACHE[u] = data
    _poster_disk_put(u, data)
    return data, False, _sniff_image_type(data), True


def _warm_posters(items, limit=8):
    """列表已经回给前端了，这里在后台把前几张图拉进磁盘缓存。

    只为「首屏会立刻显示的那几张」干活（`loading=lazy` 只加载进视野的）：
    预热多了是白打 CDN，也白占 USB 盘的写带宽。已缓存/在途的自动跳过。

    ★ 并发必须 ≥ 浏览器同源连接数（6）：预热和浏览器抢的是同一批 URL，
      poster_proxy 里做了单飞去重（谁先到谁下、另一个等结果），所以预热的并发
      一旦比浏览器小，反而会把整面墙的下载速度压到预热那个宽度。
    """
    global _POSTER_WARM_POOL
    urls = []
    for it in (items or [])[:limit]:
        if not isinstance(it, dict):
            continue
        for k in ("poster", "backdrop"):
            u = it.get(k) or ""
            if u.startswith("https://image.tmdb.org/"):
                urls.append(u)
    urls = [u for u in dict.fromkeys(urls)
            if u not in _POSTER_CACHE and _POSTER_FLIGHT.get(u) is None]
    if not urls:
        return

    def one(u):
        try:
            poster_proxy(u)
        except Exception:                      # noqa: BLE001
            pass

    with _POSTER_WARM_LOCK:
        if _POSTER_WARM_POOL is None:
            _POSTER_WARM_POOL = ThreadPoolExecutor(max_workers=6,
                                                   thread_name_prefix="poster-warm")
        pool = _POSTER_WARM_POOL
    for u in urls:
        try:
            pool.submit(one, u)
        except RuntimeError:                   # 解释器在退出
            return



# ---------------------------------------------------------------- 入库页（/api/library）
# 入库记录原来是搜索页侧栏里的一棵树：一条种子一行，58 条记录就是 58 行文字。
# 现在独立成页，按「一部片」聚合：
#   · 有 TMDB id 的按 id 合 —— 同一部剧的不同季、同一部片的不同版本归到一张卡；
#   · 没有 id 的按媒体库目录合；
#   · 成人**不做 TMDB 识别**（番号/合集名 TMDB 里根本没有，硬认只会认错），
#     改用它自己目录里的 folder.jpg 当封面（adult_poster.py 会维护这张图）。
# 卡面海报不在这里解析：前端直接 `<img src="/api/library/poster?...">`，
# 由图片请求懒加载 —— 34 张卡一次性等着 TMDB 回 JSON 会把首屏拖到十几秒。
_LIB_POSTER_FILE = os.path.join(STATE_DIR, "lib_poster.json")
_LIB_POSTER = {}                       # "movie:603" -> {"p": "/x.jpg", "t": 1762...}
_LIB_POSTER_READY = False
_LIB_POSTER_LOCK = threading.Lock()
_LIB_POSTER_TTL = 30 * 86400           # 「TMDB 没有图」这个结论 30 天后重查一次
# ★ 2026-11-21（第 44 轮）：这张表以前**每来一个新条目就整份重写一次文件**。
#   实测冷页面 30 部片 = 30 次全文件写；灌 3000 条 = 3000 次（文件长到 179 KB，
#   累计写 500 MB 上下）。它只是「别重复问 TMDB」的性能缓存 —— 丢几条完全无害，
#   所以改成：①记脏 + 最多每 LIB_POSTER_SAVE_GAP 秒落一次；②条目数有上限，
#   超了按写入时间丢最旧的一半（原来完全没有上限，只增不减）。
_LIB_POSTER_MAX = max(100, int(os.environ.get("LIB_POSTER_MAX") or "2000"))
_LIB_POSTER_GAP = max(0.0, float(os.environ.get("LIB_POSTER_SAVE_GAP") or "3"))
_LIB_POSTER_ST = {"dirty": False, "at": 0.0}
_LIB_MAX_ROWS = 4000                   # 入库记录上限（远大于实际条目，等于不截断）
_ADULT_COVER_NAMES = ("folder.jpg", "poster.jpg", "cover.jpg", "fanart.jpg")


def _lib_poster_load_locked():
    """读磁盘上的海报路径表（调用方已持锁）。文件坏了就当空表，不影响出页面。"""
    global _LIB_POSTER, _LIB_POSTER_READY
    if _LIB_POSTER_READY:
        return
    _LIB_POSTER_READY = True
    try:
        with open(_LIB_POSTER_FILE, encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict):
            # 逐条归一：`p` 不是字符串就当「没图」，`t` 不是数字就当 0。
            # （第 44 轮实测：文件里写成 {"p": 7} 时，函数会把 7 当路径返回出去。）
            _LIB_POSTER = {}
            for k, v in d.items():
                if not isinstance(v, dict):
                    continue
                pv = v.get("p")
                try:
                    tv = _fnum(v.get("t"))
                except (TypeError, ValueError):
                    tv = 0.0
                _LIB_POSTER[str(k)] = {"p": pv if isinstance(pv, str) else "", "t": tv}
    except Exception:                  # noqa: BLE001 —— 首次运行/文件损坏都走这里
        _LIB_POSTER = {}


def _lib_poster_save_locked():
    """原子落盘（tmp + replace）。调用方已持锁。

    这张表就是「重启后不用再问 TMDB 一遍」的全部意义：34 部片 = 34 次跨境请求，
    每次 0.5s 起，落在首屏上就是肉眼可见的转圈。
    """
    try:
        os.makedirs(os.path.dirname(_LIB_POSTER_FILE) or ".", exist_ok=True)
        tmp = _LIB_POSTER_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(_LIB_POSTER, fh, ensure_ascii=False)
        os.replace(tmp, _LIB_POSTER_FILE)
    except Exception:                  # noqa: BLE001
        pass


def _lib_poster_cap_locked():
    """条目超上限时按写入时间丢最旧的一半（调用方已持锁）。纯缓存，丢了无影响。"""
    if len(_LIB_POSTER) <= _LIB_POSTER_MAX:
        return 0
    rows = sorted(_LIB_POSTER.items(), key=lambda kv: _fnum((kv[1] or {}).get("t")))
    drop = rows[: max(1, len(rows) // 2)]
    for k, _v in drop:
        _LIB_POSTER.pop(k, None)
    return len(drop)


def _lib_poster_flush_locked(now=None):
    """把脏标记落盘（调用方已持锁）。返回是否真写了。"""
    if not _LIB_POSTER_ST["dirty"]:
        return False
    _lib_poster_save_locked()
    _LIB_POSTER_ST["dirty"] = False
    _LIB_POSTER_ST["at"] = time.time() if now is None else now
    return True


def _lib_poster_touch_locked(now=None):
    """标脏，并最多每 LIB_POSTER_SAVE_GAP 秒落一次盘（调用方已持锁）。"""
    now = time.time() if now is None else now
    _LIB_POSTER_ST["dirty"] = True
    if _LIB_POSTER_GAP <= 0 or now - _LIB_POSTER_ST["at"] >= _LIB_POSTER_GAP:
        _lib_poster_flush_locked(now)


def lib_poster_flush():
    """外部显式落盘（进程退出前 / 测试里）。"""
    with _LIB_POSTER_LOCK:
        return _lib_poster_flush_locked()


def _lib_poster_atexit():
    # 节流最多丢最后几秒的缓存（纯性能缓存，无害），但正常退出时把脏标记带走。
    try:
        lib_poster_flush()
    except Exception:                  # noqa: BLE001
        pass


atexit.register(_lib_poster_atexit)


def lib_poster_path(kind, tid, timeout=6):
    """TMDB 海报路径（形如 "/abc.jpg"）；没有海报或拉不到返回 ""。"""
    key = "%s:%s" % (kind, tid)
    now = time.time()
    with _LIB_POSTER_LOCK:
        _lib_poster_load_locked()
        hit = _LIB_POSTER.get(key)
    if isinstance(hit, dict):
        p = hit.get("p")
        p = p if isinstance(p, str) else ""      # 表被手改坏时不许把数字当路径
        # 有图 = 永久有效；没图 = 只信 30 天，TMDB 后来补了海报还能补上
        if p or (now - _fnum(hit.get("t"))) < _LIB_POSTER_TTL:
            return p
    d = _tmdb_get(f"{kind}/{tid}?language=zh-CN", timeout)
    if d is None:
        return ""                      # 网络失败：不写缓存，下次还试
    p = d.get("poster_path") or ""
    with _LIB_POSTER_LOCK:
        _LIB_POSTER[key] = {"p": p, "t": now}
        capped = _lib_poster_cap_locked()
        _lib_poster_touch_locked(now)
        if capped:
            print(f"[server] 海报路径表超过上限 {_LIB_POSTER_MAX}，丢掉了最旧的 {capped} 条", flush=True)
    return p


def adult_cover_path(rel):
    """成人条目在媒体库里的本地封面（合集根里的 folder.jpg 等），没有返回 ""。

    ★ 只认这四个文件名，且必须 realpath 落在成人库根之内 —— 这个接口的参数
      来自 URL，不夹紧就是一个「随便读宿主机文件」的口子。
    """
    rel = (rel or "").replace("\\", "/").strip("/")
    if not rel or any(s in ("", ".", "..") for s in rel.split("/")):
        return ""
    try:
        for root in organizer.kind_dirs("adult"):
            base = os.path.realpath(root)
            p = os.path.realpath(os.path.join(base, rel))
            if p == base or not p.startswith(base + os.sep):
                continue
            # ★ 2026-11-21（第六十六轮）：以前按固定小写名字 isfile 逐个试。
            #   媒体库在 NTFS 上、但容器经 9p 读，**查找是大小写敏感的** ——
            #   `Folder.jpg`、`Poster.JPG`、`Cover.PNG` 一律认不到，成人卡片就没封面。
            #   改成列一次目录、按小写比（listdir 反而比 4 次 isfile 便宜）。
            #   顺带支持 .jpeg/.png（很多合集的封面是 png）。
            want = {n.rsplit(".", 1)[0] for n in _ADULT_COVER_NAMES}   # 只比「去后缀的名字」
            try:
                names = os.listdir(p)
            except OSError:
                names = []
            hits = {}
            for nm in names:
                stem, dot, ext = nm.rpartition(".")
                if not dot or stem.lower() not in want:
                    continue
                if ext.lower() not in ("jpg", "jpeg", "png"):
                    continue
                f = os.path.join(p, nm)
                if os.path.isfile(f):
                    hits.setdefault(stem.lower(), f)
            for nm in _ADULT_COVER_NAMES:      # 固定优先级：folder > poster > cover > fanart
                k = nm.rsplit(".", 1)[0]       # hits 的键是「去后缀的小写名」
                if k in hits:
                    return hits[k]
    except (ValueError, OSError):
        # ★ `%00` 这种带 NUL 的参数会让 realpath 抛 ValueError（不是 OSError）。
        #   以前它一路冲出 handler，客户端只看到「连接被重置」，日志里一条也没留。
        return ""
    return ""


# ---------------------------------------------------------------- 成人真实目录浏览与媒体/截帧
_ADULT_VIDEO_EXTS = {
    ".mp4", ".mkv", ".avi", ".wmv", ".mov", ".m4v", ".flv", ".webm",
    ".ts", ".m2ts", ".rmvb", ".rm", ".mpg", ".mpeg", ".3gp", ".vob",
    ".f4v", ".asf", ".ogv",
}
_ADULT_NATIVE_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v"}
_ADULT_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif"}
_ADULT_FOLDER_COVER_STEMS = ("folder", "poster", "cover", "fanart", "目录", "封面", "index")
_ADULT_VIDEO_CTYPES = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm",
    ".mov": "video/quicktime", ".mkv": "video/x-matroska",
    ".wmv": "video/x-ms-wmv", ".avi": "video/x-msvideo",
    ".flv": "video/x-flv", ".ts": "video/mp2t", ".m2ts": "video/mp2t",
    ".mpg": "video/mpeg", ".mpeg": "video/mpeg", ".ogv": "video/ogg",
}
_ADULT_THUMB_LOCK = threading.Lock()
_ADULT_THUMB_INFLIGHT = {}   # cache_key -> threading.Event
_ADULT_THUMB_FAIL = {}       # cache_key -> ts（5 分钟负缓存，避免坏文件反复截帧）
_ADULT_THUMB_FAIL_TTL = 300


def _nat_key(name):
    """自然排序键：让 1 (2).jpg 排在 1 (10).jpg 前面。"""
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", name or "")]


def _adult_clean_rel(rel):
    """校验并返回干净的相对路径（空串代表根目录）；非法路径返回 None。"""
    if rel is None:
        return ""
    if "\x00" in rel:
        return None
    s = str(rel).replace("\\", "/").strip("/")
    if not s:
        return ""
    segs = s.split("/")
    if any(seg in ("", ".", "..") for seg in segs):
        return None
    return "/".join(segs)


def _adult_resolve_file(rel):
    """将相对路径解析为成人库根内的真实文件路径；越界或不存在返回 ""。"""
    clean = _adult_clean_rel(rel)
    if not clean:
        return ""
    try:
        for root in organizer.kind_dirs("adult"):
            if not os.path.isdir(root):
                continue
            base = os.path.realpath(root)
            p = os.path.realpath(os.path.join(base, clean))
            if p != base and p.startswith(base + os.sep) and os.path.isfile(p):
                return p
    except (ValueError, OSError):
        return ""
    return ""


def _adult_resolve_dirs(rel):
    """返回所有盘上对应相对路径的真实成人目录列表（支持多盘同名目录合并浏览）。"""
    clean = _adult_clean_rel(rel)
    if clean is None:
        return []
    out = []
    seen = set()
    try:
        for root in organizer.kind_dirs("adult"):
            if not os.path.isdir(root):
                continue
            base = os.path.realpath(root)
            target = base if not clean else os.path.realpath(os.path.join(base, clean))
            if (target == base or target.startswith(base + os.sep)) and os.path.isdir(target):
                if target not in seen:
                    seen.add(target)
                    out.append(target)
    except (ValueError, OSError):
        return []
    return out


def _match_video_covers(video_names, image_names):
    """在同一目录内，把与视频同名（或同前缀附属图）的图片匹配为该视频封面。

    返回 (video_to_cover: dict[vid_name, img_name], paired_images: set[img_name])。
    规则覆盖：
      1. 精确同名：SAMPLE-108.wmv <-> SAMPLE-108.jpg / .png / .webp
      2. 常见媒体后缀：foo-poster.jpg / foo-cover.jpg / foo-thumb.jpg / foo-fanart.jpg
      3. 带原扩展名或二次后缀的缩略图：SAMPLE-119.wmv.M.JPG / SAMPLE-108.jpg.S.JPG
    """
    img_info = []
    for nm in image_names:
        low = nm.lower()
        stem, _ext = os.path.splitext(low)
        img_info.append((nm, low, stem))

    video_to_cover = {}
    paired_images = set()

    for vnm in video_names:
        vlow = vnm.lower()
        vstem, _vext = os.path.splitext(vlow)
        if not vstem:
            continue
        cands = []  # (priority, name)
        suffix_stems = {
            vstem + "-poster", vstem + "_poster",
            vstem + "-cover", vstem + "_cover",
            vstem + "-thumb", vstem + "_thumb",
            vstem + "-fanart", vstem + "_fanart",
        }
        for inm, ilow, istem in img_info:
            if istem == vstem:
                # 精确同名优先，jpg/png/webp 略高于 gif
                pri = 1 if not ilow.endswith(".gif") else 2
                cands.append((pri, inm))
            elif istem in suffix_stems:
                cands.append((3, inm))
            elif ilow.startswith(vlow + "."):
                # 例如 SAMPLE-119.wmv.M.JPG
                cands.append((4, inm))
            elif ilow.startswith(vstem + ".") and "." in istem[len(vstem) + 1:]:
                # 例如 SAMPLE-108.jpg.S.JPG（stem 为 sample-108.jpg.s）
                cands.append((5, inm))
            elif istem.startswith(vstem + ".") and istem[len(vstem) + 1:] in ("jpg", "jpeg", "png", "webp", "s", "m", "l"):
                cands.append((5, inm))
        if cands:
            cands.sort(key=lambda x: (x[0], _nat_key(x[1])))
            video_to_cover[vnm] = cands[0][1]
            for _pri, inm in cands:
                paired_images.add(inm)
    return video_to_cover, paired_images


def _adult_folder_summary(dir_path, rel_prefix):
    """单层快扫子目录：统计直属子目录/视频/图片数，并挑选最合适的目录封面 URL。"""
    sub_n = 0
    vids = []
    imgs = []
    try:
        with os.scandir(dir_path) as it:
            for entry in it:
                nm = entry.name
                if nm.startswith("."):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        sub_n += 1
                    elif entry.is_file(follow_symlinks=True):
                        ext = os.path.splitext(nm)[1].lower()
                        if ext in _ADULT_VIDEO_EXTS:
                            vids.append(nm)
                        elif ext in _ADULT_IMAGE_EXTS:
                            imgs.append(nm)
                except OSError:
                    continue
    except OSError:
        return {"subfolder_count": 0, "video_count": 0, "image_count": 0, "cover_url": ""}

    cover_url = ""
    if imgs:
        # 优先目录封面：folder > poster > cover > fanart > 目录 > 封面 > index
        by_stem = {}
        for nm in sorted(imgs, key=_nat_key):
            st = os.path.splitext(nm)[0].lower()
            by_stem.setdefault(st, nm)
        picked = ""
        for want in _ADULT_FOLDER_COVER_STEMS:
            if want in by_stem:
                picked = by_stem[want]
                break
        if not picked:
            # 退回第一张非二次缩略图（如 .S.JPG / .M.JPG）的图片，没有就取第一张
            sorted_imgs = sorted(imgs, key=_nat_key)
            normal_imgs = [x for x in sorted_imgs if not re.search(r"\.(s|m)\.(jpg|jpeg|png)$", x, re.I)]
            picked = normal_imgs[0] if normal_imgs else sorted_imgs[0]
        cover_rel = (rel_prefix + "/" + picked).strip("/")
        try:
            _cov_v = int(os.path.getmtime(os.path.join(dir_path, picked)))
        except OSError:
            _cov_v = 0
        cover_url = "/api/adult/file?rel=" + urllib.parse.quote(cover_rel, safe="/") + (f"&v={_cov_v}" if _cov_v else "")
    elif vids:
        first_vid = sorted(vids, key=_nat_key)[0]
        vid_rel = (rel_prefix + "/" + first_vid).strip("/")
        cover_url = "/api/adult/thumb?rel=" + urllib.parse.quote(vid_rel, safe="/")

    jav_info = None
    nfo_p = os.path.join(dir_path, "movie.nfo")
    if os.path.isfile(nfo_p):
        jav_info = jav_meta.parse_nfo(nfo_p)

    return {
        "subfolder_count": sub_n,
        "video_count": len(vids),
        "image_count": len(imgs),
        "cover_url": cover_url,
        "jav": jav_info,
    }


_ADULT_CODE_EXTRACT_RE = re.compile(r"\b([A-Za-z]{2,6})[-_ ]?(\d{3,5})\b")


def _adult_orig_name_index():
    """从 organizer._state['organized'] 与 resources.db 构建原始种子/文件名索引。

    organizer 整理成人片时会把文件重命名为干净的 `CODE.mp4`，导致磁盘文件名丢失
    `-UC / -U / -C / 4K / restored` 等规格后缀；此索引把目标目录、目标文件与番号
    反查回原始入库名，供片库前端解析「无码破解 / 中字 / 4K」等标签。
    """
    by_dir = {}   # norm_dir -> list[str]
    by_file = {}  # norm_file -> list[str]
    by_code = {}  # UPPER_CODE -> list[str]

    def _add(bucket, key, val):
        if not key or not val:
            return
        lst = bucket.setdefault(key, [])
        if val not in lst:
            lst.append(val)

    def _norm(p):
        if not p:
            return ""
        return os.path.normpath(str(p)).replace("\\", "/").rstrip("/")

    try:
        org_dict = organizer._state.get("organized") or {}
        if not org_dict and os.path.isfile(organizer.STATE_FILE):
            with open(organizer.STATE_FILE, "r", encoding="utf-8") as _fp:
                org_dict = (json.load(_fp) or {}).get("organized") or {}
        org_items = list(org_dict.items())
    except Exception:
        org_items = []

    for src_path, rec in org_items:
        if not isinstance(rec, dict):
            continue
        names = []
        src_name = str(rec.get("src") or os.path.basename(str(src_path or ""))).strip()
        if src_name:
            names.append(src_name)
        files = rec.get("files") or []
        for f in files:
            if not isinstance(f, dict):
                continue
            fr = str(f.get("from") or "").strip()
            to = _norm(f.get("to") or "")
            if fr and fr not in names:
                names.append(fr)
            if to:
                tdir = _norm(os.path.dirname(to))
                for nm in (fr, src_name):
                    if nm:
                        _add(by_file, to, nm)
                        _add(by_dir, tdir, nm)
        tgt = _norm(rec.get("target") or "")
        if tgt:
            tdir = _norm(os.path.dirname(tgt)) if os.path.splitext(tgt)[1] else tgt
            for nm in names:
                _add(by_dir, tdir, nm)
        for nm in names:
            m = _ADULT_CODE_EXTRACT_RE.search(nm)
            if m:
                code = f"{m.group(1).upper()}-{m.group(2)}"
                _add(by_code, code, nm)

    # 补充从 resources.db 读取种子原名（覆盖手动整理或已从 organized 清理的记录）
    try:
        import sqlite3
        db_path = os.path.join(os.path.dirname(organizer.STATE_FILE), "resources.db")
        if os.path.isfile(db_path):
            conn = sqlite3.connect(db_path, timeout=1.0)
            try:
                for (rname,) in conn.execute("SELECT name FROM resources WHERE name IS NOT NULL AND name != ''"):
                    m = _ADULT_CODE_EXTRACT_RE.search(rname)
                    if m:
                        code = f"{m.group(1).upper()}-{m.group(2)}"
                        _add(by_code, code, rname)
            finally:
                conn.close()
    except Exception:
        pass

    return by_dir, by_file, by_code


def adult_fs_list(rel="", q="", show_all=False):
    """按真实磁盘目录结构列出成人库内容（不依赖 organized.json，完整呈现每个文件与子目录）。"""
    clean = _adult_clean_rel(rel)
    if clean is None:
        return {"ok": False, "error": "路径非法"}
    dirs = _adult_resolve_dirs(clean)
    if clean and not dirs:
        return {"ok": False, "error": "目录不存在"}

    kw = (q or "").strip().lower()
    folder_map = {}   # name -> dict
    video_map = {}    # name -> (full_path, stat)
    image_map = {}    # name -> (full_path, stat)
    other_map = {}    # name -> (full_path, stat)
    orig_by_dir, orig_by_file, orig_by_code = _adult_orig_name_index()

    def _lookup_orig_names(full_path, name_hint="", is_file=False):
        norm_p = os.path.normpath(full_path).replace("\\", "/").rstrip("/")
        out = []
        for nm in (orig_by_file.get(norm_p, []) if is_file else orig_by_dir.get(norm_p, [])):
            if nm not in out:
                out.append(nm)
        m = _ADULT_CODE_EXTRACT_RE.search(name_hint or os.path.basename(norm_p))
        if m:
            c = f"{m.group(1).upper()}-{m.group(2)}"
            for nm in orig_by_code.get(c, []):
                if nm not in out:
                    out.append(nm)
        return out

    for d in dirs:
        try:
            with os.scandir(d) as it:
                for entry in it:
                    nm = entry.name
                    if nm.startswith(".") or nm.lower() in ("thumbs.db", "desktop.ini"):
                        continue
                    try:
                        st = entry.stat(follow_symlinks=True)
                    except OSError:
                        continue
                    full_p = entry.path
                    child_rel = (clean + "/" + nm).strip("/")
                    if entry.is_dir(follow_symlinks=False):
                        summ = _adult_folder_summary(full_p, child_rel)
                        cur = folder_map.get(nm)
                        if not cur:
                            folder_map[nm] = {
                                "name": nm,
                                "rel": child_rel,
                                "host_path": to_host_path(full_p),
                                "mtime": int(st.st_mtime),
                                "orig_names": _lookup_orig_names(full_p, nm, is_file=False),
                                **summ,
                            }
                        else:
                            cur["subfolder_count"] += summ["subfolder_count"]
                            cur["video_count"] += summ["video_count"]
                            cur["image_count"] += summ["image_count"]
                            if not cur["cover_url"] and summ["cover_url"]:
                                cur["cover_url"] = summ["cover_url"]
                            if not cur.get("jav") and summ.get("jav"):
                                cur["jav"] = summ["jav"]
                            cur["mtime"] = max(cur["mtime"], int(st.st_mtime))
                    elif entry.is_file(follow_symlinks=True):
                        ext = os.path.splitext(nm)[1].lower()
                        if ext in _ADULT_VIDEO_EXTS:
                            video_map.setdefault(nm, (full_p, st, child_rel, ext))
                        elif ext in _ADULT_IMAGE_EXTS:
                            image_map.setdefault(nm, (full_p, st, child_rel, ext))
                        else:
                            other_map.setdefault(nm, (full_p, st, child_rel, ext))
        except OSError:
            continue

    video_to_cover, paired_images = _match_video_covers(list(video_map.keys()), list(image_map.keys()))

    folders = sorted(folder_map.values(), key=lambda x: _nat_key(x["name"]))
    videos = []
    for nm in sorted(video_map.keys(), key=_nat_key):
        full_p, st, child_rel, ext = video_map[nm]
        cov_name = video_to_cover.get(nm)
        if cov_name and cov_name in image_map:
            cov_rel = image_map[cov_name][2]
            cover_url = "/api/adult/file?rel=" + urllib.parse.quote(cov_rel, safe="/")
            cover_type = "sidecar"
        else:
            cov_rel = ""
            cover_url = "/api/adult/thumb?rel=" + urllib.parse.quote(child_rel, safe="/")
            cover_type = "frame"
        videos.append({
            "name": nm,
            "stem": os.path.splitext(nm)[0],
            "rel": child_rel,
            "host_path": to_host_path(full_p),
            "size": st.st_size,
            "mtime": int(st.st_mtime),
            "ext": ext.lstrip(".").upper(),
            "cover_url": cover_url,
            "cover_type": cover_type,
            "cover_rel": cov_rel,
            "file_url": "/api/adult/file?rel=" + urllib.parse.quote(child_rel, safe="/"),
            "playable_native": ext in _ADULT_NATIVE_VIDEO_EXTS,
            "orig_names": _lookup_orig_names(full_p, nm, is_file=True),
        })

    images = []
    hidden_sidecars = 0
    for nm in sorted(image_map.keys(), key=_nat_key):
        is_sidecar = nm in paired_images
        if is_sidecar and not show_all:
            hidden_sidecars += 1
            continue
        full_p, st, child_rel, ext = image_map[nm]
        images.append({
            "name": nm,
            "rel": child_rel,
            "host_path": to_host_path(full_p),
            "size": st.st_size,
            "mtime": int(st.st_mtime),
            "ext": ext.lstrip(".").upper(),
            "is_gif": ext == ".gif",
            "is_sidecar": is_sidecar,
            "url": "/api/adult/file?rel=" + urllib.parse.quote(child_rel, safe="/"),
        })

    others = []
    for nm in sorted(other_map.keys(), key=_nat_key):
        full_p, st, child_rel, ext = other_map[nm]
        others.append({
            "name": nm,
            "rel": child_rel,
            "host_path": to_host_path(full_p),
            "size": st.st_size,
            "mtime": int(st.st_mtime),
            "ext": ext.lstrip(".").upper() or "FILE",
        })

    if kw:
        def _folder_hit(x):
            if kw in x["name"].lower():
                return True
            jv = x.get("jav")
            if jv:
                if kw in (jv.get("code") or "").lower() or kw in (jv.get("title") or "").lower():
                    return True
                if any(kw in a.lower() for a in (jv.get("actresses") or [])):
                    return True
            return False

        folders = [x for x in folders if _folder_hit(x)]
        videos = [x for x in videos if kw in x["name"].lower()]
        images = [x for x in images if kw in x["name"].lower()]
        others = [x for x in others if kw in x["name"].lower()]

    breadcrumbs = []
    if clean:
        acc = ""
        for seg in clean.split("/"):
            acc = f"{acc}/{seg}" if acc else seg
            breadcrumbs.append({"name": seg, "rel": acc})

    cur_jav = None
    if clean and dirs:
        for _d in dirs:
            cur_nfo = os.path.join(_d, "movie.nfo")
            if os.path.isfile(cur_nfo):
                cur_jav = jav_meta.parse_nfo(cur_nfo)
                if cur_jav:
                    _jp = os.path.join(_d, "poster.jpg")
                    if os.path.isfile(_jp):
                        try:
                            _jv = int(os.path.getmtime(_jp))
                        except OSError:
                            _jv = 0
                        _jrel = (clean + "/poster.jpg").strip("/")
                        cur_jav["poster_url"] = (
                            "/api/adult/file?rel=" + urllib.parse.quote(_jrel, safe="/")
                            + (f"&v={_jv}" if _jv else "")
                        )
                    break

    host_path = to_host_path(dirs[0]) if dirs else ""
    return {
        "ok": True,
        "rel": clean,
        "host_path": host_path,
        "jav": cur_jav,
        "breadcrumbs": breadcrumbs,
        "folders": folders,
        "videos": videos,
        "images": images,
        "others": others,
        "hidden_sidecars": hidden_sidecars,
        "counts": {
            "folders": len(folders),
            "videos": len(videos),
            "images": len(images),
            "others": len(others),
        },
    }


_ADULT_MOVIES_CACHE = {"ts": 0.0, "data": None, "refreshing": False}
_ADULT_MOVIES_LOCK = threading.Lock()
_ADULT_MOVIES_TTL = 90.0


def _adult_movies_cache_invalidate():
    with _ADULT_MOVIES_LOCK:
        _ADULT_MOVIES_CACHE["ts"] = 0.0
        _ADULT_MOVIES_CACHE["data"] = None


def adult_movies_list(force=False):
    """带内存快照 + 后台静默刷新（SWR）的成人番号海报墙列表。"""
    now = time.time()
    with _ADULT_MOVIES_LOCK:
        cached = _ADULT_MOVIES_CACHE["data"]
        age = now - _ADULT_MOVIES_CACHE["ts"]
        if not force and cached is not None:
            if age >= _ADULT_MOVIES_TTL and not _ADULT_MOVIES_CACHE["refreshing"]:
                _ADULT_MOVIES_CACHE["refreshing"] = True
                def _bg():
                    try:
                        fresh = _adult_movies_list_uncached()
                        with _ADULT_MOVIES_LOCK:
                            _ADULT_MOVIES_CACHE["data"] = fresh
                            _ADULT_MOVIES_CACHE["ts"] = time.time()
                    finally:
                        with _ADULT_MOVIES_LOCK:
                            _ADULT_MOVIES_CACHE["refreshing"] = False
                threading.Thread(target=_bg, daemon=True).start()
            return cached
    fresh = _adult_movies_list_uncached()
    with _ADULT_MOVIES_LOCK:
        _ADULT_MOVIES_CACHE["data"] = fresh
        _ADULT_MOVIES_CACHE["ts"] = time.time()
    return fresh


def _adult_movies_list_uncached():
    """递归扫描 adult/movies 下所有已刮削（含 movie.nfo）的番号影片，返回海报墙列表。

    兼容平铺目录（movies/SSIS-001/）和多层嵌套目录（movies/#整理完成/演员/[JUR-568] .../）。
    仅读取本地 movie.nfo 与文件元数据，不触发任何网络请求；
    同时统计尚未含 movie.nfo 的叶子视频目录数（unscraped），供前端提示「扫描补刮」。
    """
    dirs = _adult_resolve_dirs("movies")
    if not dirs:
        return {"ok": True, "items": [], "total": 0, "unscraped": 0}

    seen_rel = set()
    items = []
    unscraped = 0
    orig_by_dir, orig_by_file, orig_by_code = _adult_orig_name_index()

    for root in dirs:
        for cur_dir, sub_dirs, file_names in os.walk(root):
            # 过滤隐藏目录，限制最大深度防深层异常树
            sub_dirs[:] = [d for d in sub_dirs if not d.startswith(".")]
            rel_sub = os.path.relpath(cur_dir, root)
            if rel_sub == ".":
                continue
            depth = rel_sub.count(os.sep) + 1
            if depth > 5:
                sub_dirs[:] = []
                continue
            rel = "movies/" + rel_sub.replace(os.sep, "/")
            if rel in seen_rel:
                continue

            nfo_file = "movie.nfo" if "movie.nfo" in file_names else next(
                (fn for fn in sorted(file_names) if fn.lower().endswith(".nfo") and not fn.startswith(".")),
                "",
            )
            has_nfo = bool(nfo_file)
            vids = []
            total_size = 0
            latest_mtime = 0
            try:
                latest_mtime = int(os.stat(cur_dir).st_mtime)
            except OSError:
                pass

            for fn in file_names:
                if fn.startswith("."):
                    continue
                ext = os.path.splitext(fn)[1].lower()
                if ext in _ADULT_VIDEO_EXTS:
                    fp = os.path.join(cur_dir, fn)
                    try:
                        sst = os.stat(fp)
                    except OSError:
                        continue
                    vrel = f"{rel}/{fn}"
                    total_size += sst.st_size
                    latest_mtime = max(latest_mtime, int(sst.st_mtime))
                    norm_fp = os.path.normpath(fp).replace("\\", "/").rstrip("/")
                    vids.append({
                        "name": fn,
                        "rel": vrel,
                        "size": sst.st_size,
                        "ext": ext.lstrip(".").upper(),
                        "file_url": "/api/adult/file?rel=" + urllib.parse.quote(vrel, safe="/"),
                        "playable_native": ext in _ADULT_NATIVE_VIDEO_EXTS,
                        "orig_names": orig_by_file.get(norm_fp, []),
                    })

            if not has_nfo:
                # 仅当包含 1~3 个视频的叶子/影片目录才计入待补刮（中间分类目录如「#整理完成」「演员名」不计入）
                if 1 <= len(vids) <= 3:
                    unscraped += 1
                continue

            jv = jav_meta.parse_nfo(os.path.join(cur_dir, nfo_file))
            if not jv:
                if 1 <= len(vids) <= 3:
                    unscraped += 1
                continue

            seen_rel.add(rel)
            # 找到影片目录后不再向下递归
            sub_dirs[:] = []
            vids.sort(key=lambda x: (-x["size"], _nat_key(x["name"])))

            def _img_url(fname):
                if fname not in file_names:
                    return ""
                ip = os.path.join(cur_dir, fname)
                try:
                    v = int(os.path.getmtime(ip))
                except OSError:
                    v = 0
                irel = f"{rel}/{fname}"
                return "/api/adult/file?rel=" + urllib.parse.quote(irel, safe="/") + (f"&v={v}" if v else "")

            poster_url = _img_url("poster.jpg") or _img_url("folder.jpg") or _img_url("cover.jpg")
            if not poster_url and vids:
                poster_url = "/api/adult/thumb?rel=" + urllib.parse.quote(vids[0]["rel"], safe="/")
            fanart_url = _img_url("fanart.jpg")

            has_sub_file = any(
                os.path.splitext(fn)[1].lower() in (".srt", ".ass", ".ssa", ".vtt", ".sub")
                for fn in file_names if not fn.startswith(".")
            )

            norm_dir = os.path.normpath(cur_dir).replace("\\", "/").rstrip("/")
            item_orig_names = []
            for nm in orig_by_dir.get(norm_dir, []):
                if nm not in item_orig_names:
                    item_orig_names.append(nm)
            code_key = (jv.get("code") or "").strip().upper()
            if code_key:
                for nm in orig_by_code.get(code_key, []):
                    if nm not in item_orig_names:
                        item_orig_names.append(nm)

            items.append({
                "code": jv["code"],
                "title": jv["title"],
                "date": jv.get("date") or "",
                "studio": jv.get("studio") or "",
                "actresses": jv.get("actresses") or [],
                "genres": jv.get("genres") or [],
                "rel": rel,
                "name": os.path.basename(cur_dir),
                "host_path": to_host_path(cur_dir),
                "mtime": latest_mtime,
                "poster_url": poster_url,
                "fanart_url": fanart_url,
                "has_sub_file": has_sub_file,
                "orig_names": item_orig_names,
                "video_count": len(vids),
                "total_size": total_size,
                "videos": vids,
            })

    items.sort(key=lambda x: (-x["mtime"], _nat_key(x["code"])))
    return {"ok": True, "items": items, "total": len(items), "unscraped": unscraped}


_ADULT_TRANSCODE_SEM = threading.Semaphore(2)
_ADULT_HLS_LOCK = threading.Lock()
_ADULT_HLS_SESSIONS = {}  # sid -> {"proc": Popen, "dir": str, "ts": float}
_ADULT_HLS_ROOT = "/tmp/adult-hls"
_ADULT_HLS_IDLE = 120.0


def _adult_hls_kill(sid):
    with _ADULT_HLS_LOCK:
        sess = _ADULT_HLS_SESSIONS.pop(sid, None)
    if not sess:
        return
    proc = sess.get("proc")
    if proc is not None:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            pass
        for _pipe in (getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
            try:
                if _pipe:
                    _pipe.close()
            except Exception:
                pass
    d = sess.get("dir")
    if d and os.path.isdir(d):
        try:
            shutil.rmtree(d, ignore_errors=True)
        except Exception:
            pass


def _adult_hls_sweep():
    now = time.time()
    stale = []
    with _ADULT_HLS_LOCK:
        for sid, s in list(_ADULT_HLS_SESSIONS.items()):
            if now - float(s.get("ts") or 0) > _ADULT_HLS_IDLE:
                stale.append(sid)
    for sid in stale:
        _adult_hls_kill(sid)


def _adult_hls_start(rel, start_sec=0.0):
    """启动一个成人视频实时 HLS 转码会话（专供 iOS Safari 等原生 HLS 浏览器，零黑屏）。"""
    _adult_hls_sweep()
    fpath = _adult_resolve_file(rel)
    if not fpath:
        return {"ok": False, "error": "文件不存在"}
    ext = os.path.splitext(fpath)[1].lower()
    if ext not in _ADULT_VIDEO_EXTS:
        return {"ok": False, "error": "不支持的视频类型"}
    if not shutil.which("ffmpeg"):
        return {"ok": False, "error": "容器内未安装 ffmpeg，无法转码播放"}

    # 限制同时最多 2 个 HLS 会话，超出时淘汰最旧的
    with _ADULT_HLS_LOCK:
        if len(_ADULT_HLS_SESSIONS) >= 2:
            oldest = min(_ADULT_HLS_SESSIONS.items(), key=lambda kv: kv[1].get("ts") or 0)[0]
        else:
            oldest = None
    if oldest:
        _adult_hls_kill(oldest)

    sid = secrets.token_hex(8)
    sdir = os.path.join(_ADULT_HLS_ROOT, sid)
    os.makedirs(sdir, exist_ok=True)
    m3u8 = os.path.join(sdir, "index.m3u8")
    seg_pat = os.path.join(sdir, "seg%04d.ts")

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if start_sec > 0:
        cmd += ["-ss", f"{start_sec:.2f}"]
    cmd += [
        "-i", fpath,
        "-map", "0:v:0", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p",
        "-vf", "scale='min(1920,iw)':-2",
        "-c:a", "aac", "-ac", "2", "-b:a", "128k",
        "-f", "hls",
        "-hls_time", "3",
        "-hls_list_size", "0",
        "-hls_playlist_type", "event",
        "-hls_flags", "independent_segments",
        "-hls_segment_filename", seg_pat,
        m3u8,
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(sdir, ignore_errors=True)
        return {"ok": False, "error": f"启动转码失败：{exc}"}

    # 持续排空 stderr（保留前 4KB 供启动失败诊断），防止长片转码写满管道缓冲死锁
    _hls_err = []
    _hls_err_len = [0]

    def _drain_adult_err(pipe):
        try:
            while True:
                chunk = pipe.read(2048)
                if not chunk:
                    break
                if _hls_err_len[0] < 4096:
                    _hls_err.append(chunk)
                    _hls_err_len[0] += len(chunk)
        except Exception:
            pass
        finally:
            try:
                pipe.close()
            except Exception:
                pass

    _err_t = threading.Thread(target=_drain_adult_err, args=(proc.stderr,), daemon=True)
    _err_t.start()

    with _ADULT_HLS_LOCK:
        _ADULT_HLS_SESSIONS[sid] = {"proc": proc, "dir": sdir, "ts": time.time()}

    # 等待首片生成（最多 10 秒），确保播放器拿到 m3u8 时立刻有画面
    deadline = time.time() + 10.0
    while time.time() < deadline:
        if os.path.isfile(m3u8) and os.path.getsize(m3u8) > 0:
            try:
                if any(fn.endswith(".ts") for fn in os.listdir(sdir)):
                    return {"ok": True, "sid": sid, "url": f"/api/adult/hls/{sid}/index.m3u8"}
            except OSError:
                pass
        if proc.poll() is not None:
            break
        time.sleep(0.2)

    err_msg = ""
    if proc.poll() is not None:
        try:
            _err_t.join(timeout=0.5)
            err_msg = b"".join(_hls_err).decode("utf-8", "replace").strip()[:200]
        except Exception:
            pass
    _adult_hls_kill(sid)
    return {"ok": False, "error": f"转码启动超时或失败{('：' + err_msg) if err_msg else ''}"}


def _adult_movies_scan_job(responder):
    """后台递归扫描 adult/movies 中尚未刮削的番号目录并补写 movie.nfo + 封面。"""
    try:
        dirs = _adult_resolve_dirs("movies")
        if not dirs:
            responder._json({"ok": True, "scraped": 0, "skipped": 0, "failed": 0,
                             "msg": "未找到 adult/movies 目录"})
            return
        targets = []
        for root in dirs:
            for cur_dir, sub_dirs, file_names in os.walk(root):
                sub_dirs[:] = [d for d in sub_dirs if not d.startswith(".")]
                rel_sub = os.path.relpath(cur_dir, root)
                if rel_sub == ".":
                    continue
                if rel_sub.count(os.sep) + 1 > 5:
                    sub_dirs[:] = []
                    continue
                nfo_hit = "movie.nfo" if "movie.nfo" in file_names else next(
                    (fn for fn in sorted(file_names) if fn.lower().endswith(".nfo") and not fn.startswith(".")),
                    "",
                )
                if nfo_hit and jav_meta.parse_nfo(os.path.join(cur_dir, nfo_hit)):
                    sub_dirs[:] = []
                    continue
                vids = [fn for fn in sorted(file_names)
                        if not fn.startswith(".") and os.path.splitext(fn)[1].lower() in _ADULT_VIDEO_EXTS]
                if 1 <= len(vids) <= 3:
                    targets.append((os.path.basename(cur_dir), cur_dir, vids))

        if not targets:
            responder._json({"ok": True, "scraped": 0, "skipped": 0, "failed": 0,
                             "msg": "所有番号目录都已刮削完成，无需补刮"})
            return

        scraped = 0
        skipped = 0
        failed = 0
        total = len(targets)
        for idx, (nm, dpath, vids) in enumerate(targets, 1):
            code = jav_meta.extract_code(nm)
            if not code:
                for fn in vids:
                    code = jav_meta.extract_code(os.path.splitext(fn)[0])
                    if code:
                        break
            if not code:
                skipped += 1
                continue
            responder._progress(f"正在刮削 {code}（{idx}/{total}）…")
            jm = jav_meta.get_meta(code)
            if not jm or not jm.get("title"):
                failed += 1
                continue
            organizer._write_jav_nfo(dpath, code)
            if os.path.isfile(os.path.join(dpath, "movie.nfo")):
                scraped += 1
            else:
                failed += 1

        if scraped > 0:
            _adult_movies_cache_invalidate()
            threading.Thread(
                target=lambda: organizer.notify_jellyfin(force=True),
                daemon=True,
            ).start()
        msg = f"补刮完成：成功 {scraped} 部"
        if skipped:
            msg += f"，跳过非番号/合集 {skipped} 个"
        if failed:
            msg += f"，未命中 {failed} 个"
        responder._json({"ok": True, "scraped": scraped, "skipped": skipped, "failed": failed, "msg": msg})
    except Exception as exc:  # noqa: BLE001
        responder._err(exc)


_ADULT_PROTECTED_ROOTS = {"movies", "里番"}


def _adult_delete_job(responder, rels):
    """后台批量删除成人库文件或目录（安全校验路径，阻止删除顶层结构目录）。"""
    try:
        items = []
        seen = set()
        for raw in (rels or []):
            clean = _adult_clean_rel(raw)
            if clean is None or clean in seen:
                continue
            seen.add(clean)
            items.append(clean)

        if not items:
            responder._json({"ok": False, "error": "未提供有效的删除路径"}, 400)
            return

        roots = []
        for root in organizer.kind_dirs("adult"):
            if os.path.isdir(root):
                roots.append(os.path.realpath(root))

        deleted = 0
        skipped = 0
        failed = 0
        deleted_paths = []
        total = len(items)

        for idx, clean in enumerate(items, 1):
            if not clean or clean in _ADULT_PROTECTED_ROOTS or clean.lower() in _ADULT_PROTECTED_ROOTS:
                skipped += 1
                continue
            responder._progress(f"正在删除（{idx}/{total}）{os.path.basename(clean)}…")
            hit = False
            err_flag = False
            for base in roots:
                try:
                    target = os.path.realpath(os.path.join(base, clean))
                except OSError:
                    continue
                if target == base or not target.startswith(base + os.sep):
                    continue
                if not os.path.lexists(target):
                    continue
                hit = True
                try:
                    if os.path.islink(target) or os.path.isfile(target):
                        os.unlink(target)
                    elif os.path.isdir(target):
                        shutil.rmtree(target)
                    else:
                        continue
                    deleted_paths.append(target)
                    # 若删除的是 movies/<女优>/<番号> 下的最后一部，顺手清理空的女优目录
                    parent = os.path.dirname(target)
                    movies_root = os.path.join(base, "movies")
                    if parent != movies_root and parent.startswith(movies_root + os.sep):
                        try:
                            if os.path.isdir(parent) and not os.listdir(parent):
                                os.rmdir(parent)
                        except OSError:
                            pass
                except OSError as exc:
                    print(f"[find-helper] 成人库删除失败 {target}: {exc}")
                    err_flag = True
            if hit and not err_flag:
                deleted += 1
            elif err_flag:
                failed += 1
            else:
                skipped += 1

        # 顺手清理 organized.json 中已失效的成人记录
        if deleted_paths:
            _adult_movies_cache_invalidate()
            try:
                snap = organizer.snapshot(limit=_LIB_MAX_ROWS, slim=False)
                for rec in (snap.get("recent") or []):
                    tgt = rec.get("target") or ""
                    src = rec.get("src") or ""
                    if not tgt or not src:
                        continue
                    rtgt = os.path.realpath(tgt) if os.path.exists(tgt) else tgt
                    for dp in deleted_paths:
                        if rtgt == dp or rtgt.startswith(dp + os.sep):
                            organizer.forget_record(src)
                            break
            except Exception:  # noqa: BLE001
                pass
            threading.Thread(
                target=lambda: organizer.notify_jellyfin(force=True),
                daemon=True,
            ).start()

        msg = f"已删除 {deleted} 项"
        if skipped:
            msg += f"，跳过 {skipped} 项"
        if failed:
            msg += f"，失败 {failed} 项"
        responder._json({
            "ok": deleted > 0 or (failed == 0 and skipped > 0),
            "deleted": deleted,
            "skipped": skipped,
            "failed": failed,
            "msg": msg,
        })
    except Exception as exc:  # noqa: BLE001
        responder._err(exc)


def _adult_jav_scrape_batch_job(responder, rels):
    """后台批量刮削/重刮指定的成人库目录列表。"""
    try:
        items = []
        seen = set()
        for raw in (rels or []):
            clean = _adult_clean_rel(raw)
            if not clean or clean in seen:
                continue
            seen.add(clean)
            items.append(clean)

        if not items:
            responder._json({"ok": False, "error": "未提供有效的目录路径"}, 400)
            return

        scraped = 0
        skipped = 0
        failed = 0
        total = len(items)

        for idx, clean in enumerate(items, 1):
            dirs = _adult_resolve_dirs(clean)
            if not dirs:
                skipped += 1
                continue
            target_dir = dirs[0]
            code = jav_meta.extract_code(os.path.basename(target_dir))
            if not code:
                try:
                    for fn in sorted(os.listdir(target_dir)):
                        if os.path.splitext(fn)[1].lower() in _ADULT_VIDEO_EXTS:
                            code = jav_meta.extract_code(os.path.splitext(fn)[0])
                            if code:
                                break
                except OSError:
                    pass
            if not code:
                skipped += 1
                continue
            responder._progress(f"正在刮削 {code}（{idx}/{total}）…")
            jm = jav_meta.get_meta(code, refresh=True)
            if not jm or not jm.get("title"):
                failed += 1
                continue
            organizer._write_jav_nfo(target_dir, code, refresh=True)
            if os.path.isfile(os.path.join(target_dir, "movie.nfo")):
                scraped += 1
            else:
                failed += 1

        if scraped > 0:
            _adult_movies_cache_invalidate()
            threading.Thread(
                target=lambda: organizer.notify_jellyfin(force=True),
                daemon=True,
            ).start()
        msg = f"批量刮削完成：成功 {scraped} 部"
        if skipped:
            msg += f"，跳过无番号 {skipped} 项"
        if failed:
            msg += f"，未命中 {failed} 项"
        responder._json({
            "ok": scraped > 0 or failed == 0,
            "scraped": scraped,
            "skipped": skipped,
            "failed": failed,
            "msg": msg,
        })
    except Exception as exc:  # noqa: BLE001
        responder._err(exc)


def _reidentify_batch_job(responder, srcs):
    """后台批量重新识别多条已入库记录。"""
    try:
        items = []
        seen = set()
        for s in (srcs or []):
            s = str(s or "").strip()
            if s and s not in seen:
                seen.add(s)
                items.append(s)
        if not items:
            responder._json({"ok": False, "error": "缺少 srcs"}, 400)
            return

        done = 0
        failed = 0
        total = len(items)
        for idx, src in enumerate(items, 1):
            responder._progress(f"正在重新识别（{idx}/{total}）{os.path.basename(src)}…")
            try:
                res = organizer.reidentify(src, sync=False)
                if res.get("ok"):
                    done += 1
                else:
                    failed += 1
            except Exception as exc:  # noqa: BLE001
                print(f"[find-helper] 批量重新识别异常 {src}: {exc}")
                failed += 1

        if done > 0:
            jf_forget()
            threading.Thread(
                target=lambda: organizer.notify_jellyfin(force=True),
                daemon=True,
            ).start()

        msg = f"批量重新识别完成：成功 {done} 项"
        if failed:
            msg += f"，失败 {failed} 项"
        responder._json({
            "ok": done > 0 or failed == 0,
            "done": done,
            "failed": failed,
            "msg": msg,
        })
    except Exception as exc:  # noqa: BLE001
        responder._err(exc)


def adult_video_thumb(rel, width=480):
    """获取成人视频封面帧 JPEG（优先 NVMe 持久缓存，未命中则调 streamer ffmpeg 截帧并落盘）。"""
    fpath = _adult_resolve_file(rel)
    if not fpath:
        return None
    ext = os.path.splitext(fpath)[1].lower()
    if ext not in _ADULT_VIDEO_EXTS:
        return None
    try:
        st = os.stat(fpath)
    except OSError:
        return None

    w = max(160, min(960, int(width or 480)))
    key_raw = f"{fpath}|{st.st_size}|{st.st_mtime_ns}|{w}"
    ckey = hashlib.sha1(key_raw.encode("utf-8")).hexdigest()
    cache_dir = os.path.join(organizer.STATE_DIR, "adult_thumbs")
    cache_file = os.path.join(cache_dir, ckey + ".jpg")

    if os.path.isfile(cache_file):
        try:
            with open(cache_file, "rb") as fh:
                data = fh.read()
            if len(data) > 512 and data[:2] == b"\xff\xd8":
                return data
        except OSError:
            pass

    now = time.time()
    wait_ev = None
    with _ADULT_THUMB_LOCK:
        fail_at = _ADULT_THUMB_FAIL.get(ckey)
        if fail_at and now - fail_at < _ADULT_THUMB_FAIL_TTL:
            return None
        ev = _ADULT_THUMB_INFLIGHT.get(ckey)
        if ev is not None:
            wait_ev = ev
        else:
            ev = threading.Event()
            _ADULT_THUMB_INFLIGHT[ckey] = ev

    if wait_ev is not None:
        wait_ev.wait(timeout=20)
        if os.path.isfile(cache_file):
            try:
                with open(cache_file, "rb") as fh:
                    return fh.read()
            except OSError:
                return None
        return None

    try:
        url = (
            f"{STREAM_INTERNAL}/internal/thumb"
            f"?path={urllib.parse.quote(fpath, safe='/')}&w={w}"
        )
        req = urllib.request.Request(url, method="GET")
        with OPENER.open(req, timeout=22) as resp:
            data = resp.read()
        if len(data) > 512 and data[:2] == b"\xff\xd8":
            try:
                os.makedirs(cache_dir, exist_ok=True)
                tmp = cache_file + f".{os.getpid()}.{threading.get_ident()}.tmp"
                with open(tmp, "wb") as fh:
                    fh.write(data)
                os.replace(tmp, cache_file)
            except OSError:
                pass
            return data
    except Exception:       # noqa: BLE001
        pass
    finally:
        with _ADULT_THUMB_LOCK:
            if not os.path.isfile(cache_file):
                _ADULT_THUMB_FAIL[ckey] = time.time()
            done_ev = _ADULT_THUMB_INFLIGHT.pop(ckey, None)
            if done_ev is not None:
                done_ev.set()
    return None


_JF_LIB_CACHE = {"ts": 0.0, "items": []}
_JF_LIB_LOCK = threading.Lock()
_JF_LIB_TTL = 20.0


def _jf_lib_invalidate():
    """立刻作废片库墙 20s 缓存（删片 / 重新识别 / 整理 / 切换 Jellyfin 配置后调用）。"""
    _JF_LIB_CACHE["ts"] = 0.0
    _JF_LIB_CACHE["items"] = []


def _jf_iso_to_ts(s):
    if not s:
        return 0.0
    try:
        from datetime import datetime
        txt = str(s).strip()
        if txt.endswith("Z"):
            txt = txt[:-1] + "+00:00"
        # Python 3.11+ handles fractional seconds cleanly; trim >6 digits if Jellyfin returns 7-digit ticks
        txt = re.sub(r"(\.\d{6})\d+", r"\1", txt)
        return datetime.fromisoformat(txt).timestamp()
    except Exception:                  # noqa: BLE001
        return 0.0


def _disk_id_for_local(local_path):
    p = (local_path or "").replace("\\", "/")
    ordered = sorted(organizer.DISKS or [], key=lambda d: -len((d.get("root") or "").rstrip("/")))
    for d in ordered:
        r = (d.get("root") or "").replace("\\", "/").rstrip("/")
        if r and (p == r or p.startswith(r + "/")):
            return d.get("id") or "d1"
    return "d1"


_JF_EP_EXT_CACHE = {}
_JF_EP_PATH_CACHE = {}


def _jf_library_snapshot(force=False):
    """从 Jellyfin API 拉取电影/剧集清单并逐条核验真实磁盘存在性（20s 缓存）。

    方案 A（片库实时化）：
      · 电影/剧集以 Jellyfin + 真实磁盘 为主数据源，改名/删片/手动放入立刻反映；
      · 剧集集数通过单次批量 `/Items?IncludeItemTypes=Episode` 拉取并校验磁盘文件，零 N+1 开销；
      · Jellyfin 不可达时返回空列表，由调用方优雅回退到存在磁盘文件的 organized 快照。
    """
    now = time.time()
    if not force and _JF_LIB_CACHE["items"] and now - _JF_LIB_CACHE["ts"] < _JF_LIB_TTL:
        return list(_JF_LIB_CACHE["items"])
    if not organizer.JF_KEY:
        return []
    with _JF_LIB_LOCK:
        now = time.time()
        if not force and _JF_LIB_CACHE["items"] and now - _JF_LIB_CACHE["ts"] < _JF_LIB_TTL:
            return list(_JF_LIB_CACHE["items"])
        return _jf_library_snapshot_locked(now)


def _jf_library_snapshot_locked(now):
    qs = urllib.parse.urlencode({
        "Recursive": "true",
        "IncludeItemTypes": "Movie,Series",
        "Fields": "Path,ProviderIds,ProductionYear,Overview,CommunityRating,DateCreated",
        "Limit": "2000",
    })
    d = _jf_api_get("/Items?" + qs, timeout=5)
    if not isinstance(d, dict):
        return []
    raw_items = d.get("Items") or []
    if not raw_items:
        _JF_LIB_CACHE.update(ts=now, items=[])
        return []

    # 单次快照内按父目录缓存 listdir 结果：将上千次逐集 9p stat 降为几十次目录列举，
    # 既保持 100% 实时准确，又把 /api/library 冷查询从 3.4s 压到几百毫秒内。
    _dir_cache = {}

    def _fast_exists(path_str):
        if not path_str:
            return False
        parent = os.path.dirname(path_str.rstrip("/"))
        base = os.path.basename(path_str.rstrip("/"))
        if not parent or not base:
            return os.path.exists(path_str)
        names = _dir_cache.get(parent)
        if names is None:
            try:
                names = set(os.listdir(parent))
            except OSError:
                names = set()
            _dir_cache[parent] = names
        return base in names

    # 一次性拉全量剧集单集（按 SeriesId 分组），核验磁盘文件存在性并保留分季信息
    ep_by_series = {}
    if any(it.get("Type") == "Series" for it in raw_items):
        eqs = urllib.parse.urlencode({
            "Recursive": "true",
            "IncludeItemTypes": "Episode",
            "Fields": "Path,SeriesId,ParentIndexNumber,IndexNumber",
            "Limit": "20000",
        })
        ed = _jf_api_get("/Items?" + eqs, timeout=8)
        for ep in (ed or {}).get("Items") or []:
            sid = str(ep.get("SeriesId") or "")
            if not sid:
                continue
            ep_local = organizer._jf_path_to_local(ep.get("Path") or "")
            if ep_local and not _fast_exists(ep_local):
                continue
            ep_by_series.setdefault(sid, []).append((ep, ep_local))

    _se_path_re = re.compile(r"(?i)S(\d{1,2})\s*[._-]?\s*E(?:P)?(\d{1,4})")
    out = []
    for it in raw_items:
        itype = it.get("Type")
        if itype not in ("Movie", "Series"):
            continue
        jf_id = str(it.get("Id") or "").strip()
        jf_path = str(it.get("Path") or "").strip()
        local_p = organizer._jf_path_to_local(jf_path) if jf_path else ""
        # 实时磁盘校验：文件/目录已被删除则立刻隐藏，不等 Jellyfin 下次扫描
        if local_p and not _fast_exists(local_p):
            continue
        pids = it.get("ProviderIds") or {}
        tid = str(pids.get("Tmdb") or pids.get("tmdb") or "").strip()
        tmk = "tv" if itype == "Series" else "movie"
        kind = "tv" if itype == "Series" else "movies"
        disks = []
        eps_set = set()
        seasons_map = {}
        ep_ids_map = {}
        file_cnt = 1
        if itype == "Series":
            ep_rows = ep_by_series.get(jf_id) or []
            file_cnt = len(ep_rows)
            for ep, ep_local in ep_rows:
                idx = ep.get("IndexNumber")
                snum = ep.get("ParentIndexNumber")
                if (not isinstance(snum, int) or not isinstance(idx, int)) and ep_local:
                    m_se = _se_path_re.search(os.path.basename(ep_local))
                    if m_se:
                        if not isinstance(snum, int):
                            snum = int(m_se.group(1))
                        if not isinstance(idx, int):
                            idx = int(m_se.group(2))
                ep_jid = str(ep.get("Id") or "").strip()
                if ep_jid and ep_local:
                    _JF_EP_PATH_CACHE[ep_jid] = ep_local
                    e0 = os.path.splitext(ep_local)[1].lower()
                    if e0 in (".mkv", ".mp4", ".m4v", ".mov", ".webm", ".ts", ".m2ts", ".avi", ".wmv"):
                        _JF_EP_EXT_CACHE[ep_jid] = e0
                if isinstance(idx, int) and idx > 0:
                    eps_set.add(idx)
                    s_key = snum if (isinstance(snum, int) and 0 <= snum <= 100) else 1
                    seasons_map.setdefault(s_key, set()).add(idx)
                    if ep_jid:
                        ep_ids_map.setdefault(s_key, {})[str(idx)] = ep_jid
                dk = _disk_id_for_local(ep_local or local_p)
                if dk not in disks:
                    disks.append(dk)
            if not disks and local_p:
                disks.append(_disk_id_for_local(local_p))
            # 剧集目录里没有任何现存视频文件且目录本身也没文件则跳过
            if file_cnt == 0 and local_p and os.path.isdir(local_p):
                has_any = False
                for _dp, _ds, _fs in os.walk(local_p):
                    if _fs:
                        has_any = True
                        break
                if not has_any:
                    continue
        else:
            if local_p:
                disks.append(_disk_id_for_local(local_p))
                if jf_id:
                    _JF_EP_PATH_CACHE[jf_id] = local_p
                e0 = os.path.splitext(local_p)[1].lower()
                if jf_id and e0 in (".mkv", ".mp4", ".m4v", ".mov", ".webm", ".ts", ".m2ts", ".avi", ".wmv"):
                    _JF_EP_EXT_CACHE[jf_id] = e0
        # 正片季（S01..Sn）在前，特别篇（S00）在后
        seasons_list = [
            {
                "season": s,
                "eps": sorted(es),
                "count": len(es),
                "ep_ids": ep_ids_map.get(s) or {},
            }
            for s, es in sorted(seasons_map.items(), key=lambda kv: (kv[0] == 0, kv[0]))
        ]
        n_eps_total = sum(x["count"] for x in seasons_list) if seasons_list else len(eps_set)
        ts = _jf_iso_to_ts(it.get("DateCreated"))
        if not ts and local_p:
            try:
                ts = os.path.getmtime(local_p)
            except OSError:
                ts = 0.0
        rating = it.get("CommunityRating")
        vote = round(float(rating), 1) if isinstance(rating, (int, float)) and rating > 0 else None
        out.append({
            "jf_id": jf_id,
            "kind": kind,
            "tmk": tmk,
            "title": (it.get("Name") or "").strip() or os.path.basename(local_p.rstrip("/")) or "未命名",
            "year": str(it.get("ProductionYear") or ""),
            "tmdb_id": tid if tid.isdigit() else "",
            "overview": (it.get("Overview") or "").strip(),
            "vote": vote,
            "local_path": local_p,
            "host_path": to_host_path(local_p) if local_p else "",
            "eps": sorted(eps_set),
            "n_eps": n_eps_total,
            "seasons": seasons_list,
            "n_seasons": len(seasons_list),
            "files": file_cnt,
            "disks": sorted(disks) if disks else ["d1"],
            "ts": ts,
        })
    _JF_LIB_CACHE.update(ts=now, items=out)
    return list(out)


_LIB_SWR_CACHE = {}   # include_adult -> {"ts": float, "data": dict, "refreshing": bool}
_LIB_SWR_LOCK = threading.Lock()
_LIB_SWR_TTL = 60.0


def _lib_swr_invalidate():
    with _LIB_SWR_LOCK:
        _LIB_SWR_CACHE.clear()


def library_payload(include_adult=True, force=False):
    """片库主列表（带内存快照 + 后台静默刷新 SWR，命中缓存 <10ms 秒回）。"""
    key = bool(include_adult)
    now = time.time()
    with _LIB_SWR_LOCK:
        entry = _LIB_SWR_CACHE.get(key)
        if not force and entry and entry.get("data") is not None:
            if now - entry["ts"] >= _LIB_SWR_TTL and not entry.get("refreshing"):
                entry["refreshing"] = True
                def _bg():
                    try:
                        fresh = _library_payload_uncached(include_adult=key)
                        with _LIB_SWR_LOCK:
                            _LIB_SWR_CACHE[key] = {"ts": time.time(), "data": fresh, "refreshing": False}
                    except Exception:  # noqa: BLE001
                        with _LIB_SWR_LOCK:
                            if key in _LIB_SWR_CACHE:
                                _LIB_SWR_CACHE[key]["refreshing"] = False
                threading.Thread(target=_bg, daemon=True).start()
            return entry["data"]
    fresh = _library_payload_uncached(include_adult=key)
    with _LIB_SWR_LOCK:
        _LIB_SWR_CACHE[key] = {"ts": time.time(), "data": fresh, "refreshing": False}
    return fresh


def _library_payload_uncached(include_adult=True):
    """入库页数据：把片库聚成「卡片」。

    数据源分工（方案 A）：
      · 电影 / 剧集：优先由 Jellyfin API + 真实磁盘存在性实时驱动（手动拷贝/改名/删片即时可见，
        并挂载对应的入库记录以保留「重新识别 / 删除」能力）；
      · 刚入库尚未被 Jellyfin 扫到的新片 / 音乐 / 其他：由磁盘仍存在的 organizer 记录补齐；
      · 成人片库：新版前端直接走 `/api/adult/fs` 读真实磁盘目录；此处仅在 `include_adult=True`
        且目标文件真实存在时兼容旧版。
    """
    snap = organizer.snapshot(limit=_LIB_MAX_ROWS)
    rows = snap.get("recent") or []

    # 1) 先把磁盘上真实存在的入库记录整理成索引，供挂载或兜底（死路径直接过滤，绝不展示幽灵卡）
    org_groups = {}
    org_by_tmdb = {}
    org_by_path = []
    for r in rows:
        kind = r.get("root_kind") or ""
        cat_s = str(r.get("category") or "").strip().lower()
        tgt = str(r.get("target") or "").strip()
        if not kind or kind == "other":
            if (
                cat_s == "adult"
                or cat_s.startswith("adult/")
                or "/adult/" in tgt.replace("\\", "/").lower()
                or any(
                    "/adult/" in str((c or {}).get("to") or "").replace("\\", "/").lower()
                    for c in (r.get("conflicts") or [])
                    if isinstance(c, dict)
                )
            ):
                kind = "adult"
            elif cat_s == "movies" or cat_s.startswith("movies/"):
                kind = "movies"
            elif cat_s == "tv" or cat_s.startswith("tv/"):
                kind = "tv"
            else:
                kind = kind or "other"
        if kind == "adult" and not include_adult:
            continue
        if tgt and not os.path.exists(tgt):
            continue
        meta = r.get("meta")
        meta = meta if isinstance(meta, dict) else {}
        tid = str(meta.get("tmdb_id") or "")
        tmk = "tv" if str(meta.get("kind") or (kind if kind == "tv" else "")) == "tv" else "movie"
        rel = (r.get("root_rel") or r.get("rel_dir") or "").strip("/")

        it = {k: r.get(k) for k in ("src", "target", "rel_name", "rel_dir", "root_rel",
                                    "file_count", "ts", "hash", "ok", "error",
                                    "disk", "kind")}
        it["episodes"] = [int(e) for e in (r.get("episodes") or [])
                          if isinstance(e, (int, float)) or str(e).isdigit()]
        it["ts"] = _fnum(r.get("ts"))
        _rr = r.get("root_rel")
        it["root_rel"] = _rr if isinstance(_rr, str) else ""
        if tgt:
            it["host"] = to_host_path(tgt)

        if tid:
            org_by_tmdb.setdefault((tmk, tid), []).append(it)
        if tgt:
            org_by_path.append((tgt.replace("\\", "/").rstrip("/").lower(), it))

        if tid:
            key = "%s:%s" % (tmk, tid)
        else:
            head = (rel.split("/")[0] if rel else "") if kind in ("tv", "movies") else rel
            key = "%s:%s" % (kind, head or r.get("src") or "")
        g = org_groups.get(key)
        if g is None:
            title = (meta.get("title") or "").strip()
            year = str(meta.get("year") or "")
            if not title:
                segs = [s for s in rel.split("/") if s]
                if len(segs) > 1 and re.match(
                        r"(?i)^(season\s*\d+|s\d+|chs|cht|raw|bdmv|stream|subs?|extras?)$",
                        segs[-1]):
                    segs = segs[:-1]
                title = segs[-1] if segs else ""
                m = re.match(r"^(.*?)\s*[\(\[](\d{4})[\)\]]$", title)
                if m:
                    title, year = m.group(1).strip(), m.group(2)
                title = title or r.get("rel_name") or r.get("src") or "未命名"
            g = org_groups[key] = {
                "key": key, "kind": kind, "title": title,
                "year": year, "tmdb_id": tid, "tmk": tmk,
                "items": [], "ts": 0.0, "failed": 0, "disks": [],
                "targets": set(), "eps": set(), "seasons": {},
            }
        g["items"].append(it)
        g["eps"].update(it["episodes"])
        if kind == "tv":
            _se_re = re.compile(r"(?i)S(\d{1,2})\s*[._-]?\s*E(?:P)?(\d{1,4})")
            _fpaths = [str((f or {}).get("to") or "") for f in (r.get("files") or []) if isinstance(f, dict)]
            if not _fpaths and tgt:
                _fpaths = [tgt]
            for _fp in _fpaths:
                _mse = _se_re.search(os.path.basename(_fp))
                if _mse:
                    _sn, _en = int(_mse.group(1)), int(_mse.group(2))
                    if 0 <= _sn <= 100 and _en > 0:
                        g["seasons"].setdefault(_sn, set()).add(_en)
                        g["eps"].add(_en)
        if tgt:
            g["targets"].add(tgt)
        g["ts"] = max(g["ts"], it["ts"])
        if r.get("ok") is False:
            g["failed"] += 1
        d = r.get("disk") or "d1"
        if d not in g["disks"]:
            g["disks"].append(d)

    out = []
    covered_tmdb = set()
    covered_paths = []

    # 2) 主数据源：Jellyfin + 实时磁盘（电影 / 剧集）
    jf_items = _jf_library_snapshot()
    for ji in jf_items:
        tid = ji["tmdb_id"]
        tmk = ji["tmk"]
        local_p = ji["local_path"]
        local_pl = local_p.replace("\\", "/").rstrip("/").lower() if local_p else ""
        matched_items = []
        seen_src = set()
        if tid:
            covered_tmdb.add((tmk, tid))
            for it in org_by_tmdb.get((tmk, tid)) or []:
                s = it.get("src") or ""
                if s not in seen_src:
                    seen_src.add(s)
                    matched_items.append(it)
        if local_pl:
            covered_paths.append(local_pl)
            for tp, it in org_by_path:
                if tp == local_pl or tp.startswith(local_pl + "/") or local_pl.startswith(tp + "/"):
                    s = it.get("src") or ""
                    if s not in seen_src:
                        seen_src.add(s)
                        matched_items.append(it)

        # 若是手动放入/改名未走 organizer 的电影或剧集，构造只读实时磁盘条目
        if not matched_items and local_p:
            matched_items = [{
                "src": ji["title"],
                "target": local_p,
                "host": ji["host_path"],
                "disk": ji["disks"][0] if ji["disks"] else "d1",
                "ok": True,
                "ts": ji["ts"],
                "episodes": ji["eps"],
                "manual": True,
            }]
        matched_items.sort(
            key=lambda x: (min(x["episodes"]) if x.get("episodes") else 10 ** 9,
                           -_fnum(x.get("ts"))))
        eps = set(ji["eps"])
        disks = set(ji["disks"])
        failed = 0
        ts = ji["ts"]
        for it in matched_items:
            eps.update(it.get("episodes") or [])
            if it.get("disk"):
                disks.add(it["disk"])
            if it.get("ok") is False:
                failed += 1
            ts = max(ts, _fnum(it.get("ts")))

        if tid:
            poster = "/api/library/poster?k=%s&id=%s&jf_id=%s" % (
                tmk, tid, urllib.parse.quote(ji["jf_id"]))
            card_key = "%s:%s" % (tmk, tid)
        else:
            poster = "/api/jf/poster?id=%s" % urllib.parse.quote(ji["jf_id"])
            card_key = "jf:%s" % ji["jf_id"]

        # 将 Jellyfin 扫到的分季与 organizer 已落盘的真实文件分季取并集：
        # 刚入库完、Jellyfin 还在异步逐集扫描时（如只扫完 S01E01），也能立刻展示全部已入库集数。
        merged_seasons = {}
        merged_ep_ids = {}
        for s_obj in (ji.get("seasons") or []):
            s_num = int(s_obj.get("season", 1))
            merged_seasons.setdefault(s_num, set()).update(s_obj.get("eps") or [])
            if isinstance(s_obj.get("ep_ids"), dict):
                merged_ep_ids.setdefault(s_num, {}).update(s_obj["ep_ids"])
        org_file_cnt = 0
        _season_re = re.compile(r"(?i)(?:^|[/\\])season\s*(\d{1,2})(?:[/\\]|$)|S(\d{1,2})(?:E\d+|\b)")
        for it in matched_items:
            it_eps = it.get("episodes") or []
            org_file_cnt += max(len(it_eps), int(it.get("file_count") or 0), 1 if it.get("target") else 0)
            if it.get("seasons"):
                for s_obj in it["seasons"]:
                    s_num = int(s_obj.get("season", 1))
                    merged_seasons.setdefault(s_num, set()).update(s_obj.get("eps") or [])
            elif it_eps:
                m_s = _season_re.search(str(it.get("target") or "")) or _season_re.search(str(it.get("src") or ""))
                s_num = int(m_s.group(1) or m_s.group(2)) if m_s else 1
                merged_seasons.setdefault(s_num, set()).update(it_eps)
        seasons = [
            {
                "season": s,
                "eps": sorted(es),
                "count": len(es),
                "ep_ids": merged_ep_ids.get(s) or {},
            }
            for s, es in sorted(merged_seasons.items(), key=lambda kv: (kv[0] == 0, kv[0]))
        ]
        n_eps_val = sum(x["count"] for x in seasons) if seasons else (int(ji.get("n_eps") or 0) or len(eps))
        files_cnt = max(int(ji.get("files") or 0), n_eps_val, org_file_cnt, len(matched_items))
        out.append({
            "key": card_key,
            "kind": ji["kind"],
            "title": ji["title"],
            "year": ji["year"],
            "tmdb_id": tid,
            "tmk": tmk,
            "jf_id": ji["jf_id"],
            "source": "jellyfin",
            "overview": ji["overview"],
            "vote": ji["vote"],
            "poster": poster,
            "cover": "",
            "eps": sorted(eps),
            "n_eps": n_eps_val,
            "seasons": seasons,
            "n_seasons": len(seasons),
            "files": files_cnt,
            "count": len(matched_items),
            "ts": ts,
            "failed": failed,
            "disks": sorted(disks),
            "items": matched_items,
        })

    # 3) 补充：刚入库尚未被 Jellyfin 扫到的新片 / 音乐 / 其他（仅限磁盘真实存在）
    for g in org_groups.values():
        if g["tmdb_id"] and (g["tmk"], g["tmdb_id"]) in covered_tmdb:
            continue
        if g["kind"] in ("movies", "tv") and g["targets"]:
            hit_jf = False
            for t in g["targets"]:
                tl = t.replace("\\", "/").rstrip("/").lower()
                if any(tl == cp or tl.startswith(cp + "/") or cp.startswith(tl + "/")
                       for cp in covered_paths):
                    hit_jf = True
                    break
            if hit_jf:
                continue
        eps = sorted(g["eps"])
        targets = g["targets"]
        items = sorted(g["items"],
                       key=lambda x: (min(x["episodes"]) if x["episodes"] else 10 ** 9,
                                      -_fnum(x.get("ts"))))
        poster = ""
        if g["tmdb_id"]:
            poster = "/api/library/poster?k=%s&id=%s" % (g["tmk"], g["tmdb_id"])
        cover = ""
        if g["kind"] == "adult" and items:
            _r = items[0].get("root_rel")
            rel = _r.strip("/") if isinstance(_r, str) else ""
            if adult_cover_path(rel):
                cover = "/api/adult/cover?rel=" + urllib.parse.quote(rel)
        rec_seasons = [
            {"season": s, "eps": sorted(es), "count": len(es)}
            for s, es in sorted((g.get("seasons") or {}).items(), key=lambda kv: (kv[0] == 0, kv[0]))
        ]
        rec_n_eps = sum(x["count"] for x in rec_seasons) if rec_seasons else len(eps)
        out.append({
            "key": g["key"], "kind": g["kind"], "title": g["title"],
            "year": g["year"], "tmdb_id": g["tmdb_id"], "tmk": g["tmk"],
            "source": "record",
            "poster": poster, "cover": cover,
            "eps": eps, "n_eps": rec_n_eps,
            "seasons": rec_seasons, "n_seasons": len(rec_seasons),
            "files": len(targets) or len(items),
            "count": len(items), "ts": g["ts"], "failed": g["failed"],
            "disks": sorted(g["disks"]), "items": items,
        })

    out.sort(key=lambda x: x["ts"] or 0, reverse=True)
    return {"ok": True, "total": len(out), "records": sum(g["count"] for g in out),
            "pending": snap.get("pending") or 0, "groups": out,
            "paths": dict(organizer.KIND_DIRS),
            "adult": bool(include_adult), "jellyfin_ok": bool(organizer.JF_KEY)}


_LIB_DETAIL = {}
_LIB_DETAIL_MAX = 300


def lib_detail(kind, tid, timeout=8):
    """按 tmdb_id 取详情（简介 / 评分 / 风格 / 季集数）。

    只给入库详情弹层用，点开才请求；失败什么都不缓存（下次点还试）。
    """
    key = "%s:%s" % (kind, tid)
    hit = _LIB_DETAIL.get(key)
    if hit is not None:
        return hit
    d = _tmdb_get(f"{kind}/{tid}?language=zh-CN", timeout)
    if not isinstance(d, dict) or not d:
        return {}
    out = {
        "title": d.get("title") or d.get("name") or "",
        "original": d.get("original_title") or d.get("original_name") or "",
        "year": (d.get("release_date") or d.get("first_air_date") or "")[:4],
        "vote": round(float(d.get("vote_average") or 0), 1),
        "overview": (d.get("overview") or "").strip(),
        "genres": [g.get("name") for g in (d.get("genres") or []) if g.get("name")],
        "seasons": d.get("number_of_seasons"),
        "episodes": d.get("number_of_episodes"),
    }
    if len(_LIB_DETAIL) >= _LIB_DETAIL_MAX:
        _LIB_DETAIL.pop(next(iter(_LIB_DETAIL)))
    _LIB_DETAIL[key] = out
    return out


# ---------------------------------------------------------------- 手动识别
# 入库那一刻 TMDB 不可达、或者发布名太脏（「哥斯拉-1.0.2023.JPN.1080p.日语.
# 简繁中字」这种），自动识别链就交白卷：记录落在库根、没有 nfo、Jellyfin 里
# 只有一个乱名字。「重新识别」是把同一条链再跑一遍，名字本身匹配不上时跑一百
# 遍结果都一样 —— 所以这里给的是另一条路：人来搜、人来选，选中的 id 说了算。
def tmdb_match_search(q, kind="", limit=14):
    """手动识别的候选列表：search/multi 一次带回电影与剧集。

    中英各搜一次再按 id 合并 —— zh-CN 的搜索只认中文名，用英文发布名去搜
    （`Gojira`）拿不到中文条目；反过来只用中文名搜又会漏掉以原名登记的老片。
    kind 传 movie / tv 时只留一类（前端「电影/剧集」切换用）。

    返回 [{tmdb_id, kind, title, original, year, poster, overview, vote, pop}]，
    顺序保持 TMDB 的相关度（它比我们自己算的更懂「搜这个词想找什么」）。
    """
    q = (q or "").strip()
    if not q:
        return []
    if not _tmdb_key():
        raise RuntimeError("未配置 TMDB_API_KEY")
    want = {"movie": "movie", "movies": "movie", "tv": "tv"}.get(
        str(kind or "").strip().lower(), "")
    merged, order = {}, []
    for lang in ("zh-CN", "en-US"):
        res = _tmdb_multi(q, lang, 8, 1) or []
        for r in res:
            if not isinstance(r, dict):
                continue
            mt = r.get("media_type")
            if mt not in ("movie", "tv") or (want and mt != want):
                continue
            tid = str(r.get("id") or "")
            if not tid:
                continue
            slot = merged.get(tid)
            if slot is None:
                slot = merged[tid] = {
                    "tmdb_id": tid, "kind": mt, "title": "", "original": "",
                    "year": "", "poster": "", "overview": "", "vote": 0.0, "pop": 0.0,
                }
                order.append(tid)
            # 中文标题 / 简介优先：zh-CN 那轮先跑，后面 en-US 只补空字段
            title = (r.get("title") or r.get("name") or "").strip()
            if title and not slot["title"]:
                slot["title"] = title
            if not slot["original"]:
                slot["original"] = (r.get("original_title")
                                    or r.get("original_name") or "").strip()
            if not slot["year"]:
                slot["year"] = (r.get("release_date") or r.get("first_air_date") or "")[:4]
            if not slot["poster"] and r.get("poster_path"):
                slot["poster"] = "https://image.tmdb.org/t/p/w200" + r["poster_path"]
            if not slot["overview"]:
                slot["overview"] = (r.get("overview") or "").strip()
            slot["vote"] = max(float(slot["vote"] or 0),
                               float(r.get("vote_average") or 0))
            slot["pop"] = max(float(slot["pop"] or 0),
                              float(r.get("popularity") or 0))
    out = [merged[t] for t in order if merged[t]["title"]]
    for it in out:
        it["vote"] = round(it["vote"], 1)
    return out[:limit]


# ---------------------------------------------------------------- Jellyfin 深链
# 「▶」以前一律跳到边下边播。片子已经躺在 Jellyfin 库里的时候，那条路是绕远：
# 转封装、占一条 ffmpeg、进度不记、家里人也不会用。所以入库页的播放统一改成
# 走 Jellyfin 的详情页，边下边播降级成弹层里的备选（刚入库还没扫到的几秒里
# 仍然能用）。
_JF_SID = {"id": "", "ts": 0.0}
_JF_ITEM = {}                       # 归一化片名 -> (item_id, ts)
_JF_CACHE_TTL = 300


def _jf_norm(s):
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (s or "").lower())


def jf_server_id():
    """Jellyfin 的 serverId（深链里要带，不然 web 端不知道该连哪个服务器）。"""
    if _JF_SID["id"] and time.time() - _JF_SID["ts"] < 3600:
        return _JF_SID["id"]
    try:
        with urllib.request.urlopen(organizer.JF_URL + "/System/Info/Public",
                                    timeout=3) as r:
            d = json.loads(r.read().decode("utf-8", "ignore"))
        sid = str((d or {}).get("Id") or "")
    except Exception:                  # noqa: BLE001 —— 拿不到就让前端落首页
        sid = ""
    if sid:
        _JF_SID.update(id=sid, ts=time.time())
    return sid or _JF_SID["id"]


def jf_forget():
    """库内路径变了之后必须调用（重新识别 / 手动识别 / 移动 / 改名 / 删除）。

    文件一换路径，Jellyfin 那边可能是「同一个条目换了位置」，也可能是「删旧建新」；
    哪种要看它自己那次扫描怎么归并，我们猜不出来。而 itemId 缓存要留 5 分钟 ——
    猜错的代价是这段时间里点「▶」打开一个已不存在的详情页（「找不到该内容」）。
    所以一律作废：代价只是下一次多点一次 Jellyfin 查询，几毫秒。
    """
    _JF_ITEM.clear()
    _JF_LIB_CACHE.update(ts=0.0, items=[])
    _lib_swr_invalidate()
    _sub_status_cache_clear()


def jf_find_item(title, year=""):
    """按片名在 Jellyfin 里找条目 id；找不到返回 ""。

    判据刻意是「归一化后完全相等 > 前缀 > 包含」，且年份对上再加一档 ——
    Jellyfin 的 searchTerm 是模糊匹配，「哥斯拉」会同时命中一大堆哥斯拉。
    宁可返回空（前端退到搜索页，用户自己看一眼），也不要跳到一部不相干的片。
    """
    t = _jf_norm(title)
    if not t or not organizer.JF_KEY:
        return ""
    ck = t + "|" + str(year or "")
    hit = _JF_ITEM.get(ck)
    if hit and time.time() - hit[1] < _JF_CACHE_TTL:
        return hit[0]
    qs = urllib.parse.urlencode({
        "searchTerm": title, "Recursive": "true", "Limit": "20",
        "IncludeItemTypes": "Movie,Series", "Fields": "ProductionYear",
    })
    try:
        req = urllib.request.Request(
            organizer.JF_URL + "/Items?" + qs,
            headers={"Authorization": 'MediaBrowser Token="%s"' % organizer.JF_KEY})
        with urllib.request.urlopen(req, timeout=4) as r:
            d = json.loads(r.read().decode("utf-8", "ignore"))
    except Exception:                  # noqa: BLE001 —— Jellyfin 挂了就当没找到
        return ""
    best, best_score = "", -1
    for it in (d or {}).get("Items") or []:
        nm = _jf_norm(it.get("Name") or "")
        if not nm:
            continue
        if nm == t:
            score = 3
        elif nm.startswith(t) or t.startswith(nm):
            score = 2
        elif t in nm or nm in t:
            score = 1
        else:
            continue
        if year and str(it.get("ProductionYear") or "") == str(year):
            score += 1
        if score > best_score:
            best, best_score = str(it.get("Id") or ""), score
    if best:
        if len(_JF_ITEM) > 500:
            _JF_ITEM.clear()
        _JF_ITEM[ck] = (best, time.time())
    return best


def _jf_api_get(path, timeout=4):
    if not organizer.JF_KEY:
        return None
    try:
        req = urllib.request.Request(
            organizer.JF_URL + path,
            headers={"Authorization": 'MediaBrowser Token="%s"' % organizer.JF_KEY},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))
    except Exception:                  # noqa: BLE001
        return None


def _jf_norm_path(p):
    s = (p or "").replace("\\", "/").strip()
    if s.startswith("/data/media/"):
        s = s[len("/data"):]
    return s.rstrip("/")


def jf_find_item_smart(title="", year="", tmdb_id="", kind="", media_path=""):
    """多维度精准定位 Jellyfin 条目 ID：
    1. TMDB ID 精准匹配（电影 / 剧集 100% 命中，不受中英文片名/别名差异影响）
    2. 文件/目录路径匹配（成人 / HomeVideo / 未刮削单文件精准直达具体视频）
    3. 兜底回退到片名 + 年份（含 Video 类型与发布名清洗）
    """
    if not organizer.JF_KEY:
        return ""
    now = time.time()
    kind_l = (kind or "").strip().lower()
    want_type = ""
    if kind_l in ("tv", "series"):
        want_type = "Series"
    elif kind_l in ("movie", "movies"):
        want_type = "Movie"

    # 1) TMDB ID 精准匹配
    tid = str(tmdb_id or "").strip()
    if tid.isdigit():
        ck = "tmdb:%s:%s" % (want_type, tid)
        hit = _JF_ITEM.get(ck)
        if hit and now - hit[1] < _JF_CACHE_TTL:
            return hit[0]
        qs = urllib.parse.urlencode({
            "Recursive": "true",
            "IncludeItemTypes": want_type or "Movie,Series",
            "Fields": "ProviderIds,ProductionYear,Path",
            "Limit": "5000",
        })
        d = _jf_api_get("/Items?" + qs)
        best = ""
        for it in (d or {}).get("Items") or []:
            pids = it.get("ProviderIds") or {}
            it_tid = str(pids.get("Tmdb") or pids.get("tmdb") or "").strip()
            if it_tid == tid:
                best = str(it.get("Id") or "")
                if not want_type or it.get("Type") == want_type:
                    break
        if best:
            if len(_JF_ITEM) > 500:
                _JF_ITEM.clear()
            _JF_ITEM[ck] = (best, now)
            return best

    # 2) 文件/目录路径精准匹配（特别适用于成人区 Video / 未刮削影片）
    norm_p = _jf_norm_path(media_path)
    if norm_p:
        ck = "path:" + norm_p
        hit = _JF_ITEM.get(ck)
        if hit and now - hit[1] < _JF_CACHE_TTL:
            return hit[0]
        base_name = os.path.basename(norm_p)
        stem = os.path.splitext(base_name)[0] or base_name
        parent_name = os.path.basename(os.path.dirname(norm_p))
        tail2 = ("/%s/%s" % (parent_name, base_name)).lower() if parent_name else ""
        norm_pl = norm_p.lower()
        base_l = base_name.lower()

        search_terms = []
        for cand in (stem, title, parent_name):
            c = (cand or "").strip()
            if c and c not in search_terms:
                search_terms.append(c)

        best_id, best_score = "", 0
        for term in search_terms[:2]:
            qs = urllib.parse.urlencode({
                "SearchTerm": term,
                "Recursive": "true",
                "IncludeItemTypes": "Video,Movie,Episode,Series,Folder",
                "Fields": "Path",
                "Limit": "60",
            })
            d = _jf_api_get("/Items?" + qs)
            for it in (d or {}).get("Items") or []:
                ip = _jf_norm_path(it.get("Path") or "")
                if not ip:
                    continue
                ipl = ip.lower()
                score = 0
                if ipl == norm_pl:
                    score = 100
                elif tail2 and ipl.endswith(tail2):
                    score = 80
                elif os.path.basename(ipl) == base_l:
                    score = 60
                elif norm_pl in ipl or ipl in norm_pl:
                    score = 40
                if score > best_score:
                    best_score = score
                    best_id = str(it.get("Id") or "")
                if best_score >= 100:
                    break
            if best_score >= 80:
                break
        if best_id:
            if len(_JF_ITEM) > 500:
                _JF_ITEM.clear()
            _JF_ITEM[ck] = (best_id, now)
            return best_id

    # 3) 片名 + 年份匹配（Movie / Series，必要时含 Video）
    if title:
        iid = jf_find_item(title, year)
        if iid:
            return iid
        if kind_l == "adult":
            qs = urllib.parse.urlencode({
                "SearchTerm": title,
                "Recursive": "true",
                "IncludeItemTypes": "Video,Movie,Series",
                "Fields": "Path",
                "Limit": "20",
            })
            d = _jf_api_get("/Items?" + qs)
            tn = _jf_norm(title)
            for it in (d or {}).get("Items") or []:
                nm = _jf_norm(it.get("Name") or "")
                if nm and (nm == tn or nm.startswith(tn) or tn.startswith(nm)):
                    return str(it.get("Id") or "")
    return ""


# 发布名里那些「不是片名」的中文词：语言/字幕/来源标签。它们常常自成一段
# （`…1080p.日语.简繁中字`），按长度排序后可能排在真片名前面。
_MATCH_NOISE = ("国语", "粤语", "日语", "英语", "韩语", "中字", "简繁", "繁中",
                "简中", "双语", "内嵌", "外挂", "中英", "字幕", "完整版", "国语配音")


def _match_queries(raw):
    """发布名 → 一串候选搜索词（有序，去重）。

    为什么不能只靠 parse_release：`[长安三万里].Chang.An.2023.IMAX.2160p…` 这条
    发布名切出来是 "Chang An" —— 中文片名在方括号里被当成前缀扔了，拿它去搜
    TMDB 只会返回一堆叫 "Chang An Xi An" 的无关条目（实测）。反过来只用中文搜
    几乎一击命中。所以顺序是：**中文段（长的优先）→ 清洗后的片名**。
    """
    out = []

    def _add(v):
        v = (v or "").strip(" .-_")
        if len(v) >= 2 and v not in out:
            out.append(v)

    segs = re.findall(r"[\u4e00-\u9fff][\u4e00-\u9fff0-9·：:！？\-]*", raw or "")
    segs = [s for s in segs
            if s not in _MATCH_NOISE and not any(s in n for n in _MATCH_NOISE)]
    for s in sorted(segs, key=len, reverse=True):
        _add(s)
    try:
        _add((parse_release(raw).get("title") or ""))
    except Exception:                  # noqa: BLE001
        pass
    return out


def search_all(q):
    """并发检索所有已启用的 PT 站点（默认非成人源），合并去重并按匹配度排序。"""
    resolved = None
    if has_cjk(q):
        try:
            resolved = tmdb_lookup(q)
        except Exception:
            resolved = None

    results, errors = [], []
    lanes = _search_lanes(None)
    if not lanes:
        errors.append("未配置可用 PT 站点，请先在「管理中心 → 系统设置」配置 M-Team API Key")

    def run_lane(lane):
        hit = PT_REGISTRY.resolve_source(lane["id"])
        if hit is None:
            return []
        adapter, entry = hit
        rows = adapter.search(
            q,
            source_id=entry.id,
            mode="adult" if entry.adult else "normal",
            page_size=MTEAM_PAGE_SIZE,
        )
        for r in rows:
            r["_lane"], r["_term"] = "zh", q
        return rows

    if lanes:
        with ThreadPoolExecutor(max_workers=max(2, len(lanes))) as pool:
            futures = {pool.submit(run_lane, lane): lane for lane in lanes}
            for fut in as_completed(futures):
                lane = futures[fut]
                try:
                    results.extend(fut.result())
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{lane['name']}: {exc}")

    # 打分：用该结果所在那一路的查询词算匹配度。
    # 英文/日文路是 TMDB 翻译出来的扩展名，命中时略降权，保证原词直接命中的排前面。
    for r in results:
        term = r.get("_term") or q
        s = match_score(term, r.get("title"))
        if r.get("_lane") in ("en", "ja"):
            s *= 0.94
        r["score"] = round(s, 4)

    # infoHash 去重（无 infoHash 的退回按标题去重）；同一资源被多路命中时保留高分
    seen, uniq = {}, []
    for r in results:
        key = (r.get("key") or r.get("info_hash") or "").strip().lower() \
            or ("t:" + r["title"].lower())
        prev = seen.get(key)
        if prev is not None:
            if r["score"] > prev["score"]:
                prev["score"] = r["score"]
            continue
        seen[key] = r
        uniq.append(r)

    # 排序：越匹配越靠前，其次做种数、体积。不做任何结果过滤——
    # 与查询无关的条目（例如 TPB 对中文词返回的「最新种子」）分数接近 0，自然沉底。
    uniq.sort(key=lambda x: (-x["score"], -x["seeders"], -x["size_bytes"]))
    for r in uniq:
        r.pop("_lane", None)
        r.pop("_term", None)

    # 后台预热 Top 命中识别缓存（尽力而为，不影响本次返回）。
    try:
        warm_top_meta(uniq)
    except Exception:  # noqa: BLE001
        pass
    return uniq, errors, resolved


# ---------------------------------------------------------------- 流式搜索（逐源并行）
SRC_TIMEOUT = 10        # 单个源最多等这么久（秒）
SEARCH_DEADLINE = 15    # /api/search 一次性的总预算（秒），超时先回 504
STRONG_SCORE = 0.5      # 匹配度达到这个分数算「像样命中」
ENOUGH_STRONG = 12      # 像样命中够多了，就不再跑英/日文扩展路


def _plan_lanes(resolved, q):
    """从 TMDB 解析结果里挑出英/日文扩展词。"""
    lanes = []
    if not resolved:
        return lanes
    en = (resolved.get("en") or "").strip()
    ja = (resolved.get("ja") or "").strip()
    # 扩展词要有区分度：TMDB 有时把英文名给成单个字母（「空枪」→ V）
    if en and not has_cjk(en) and len(re.sub(r"[^0-9A-Za-z]", "", en)) >= 3:
        lanes.append(("en", en))
    if ja and ja != en and ja != q and len(ja) >= 2:
        lanes.append(("ja", ja))
    return lanes


def _resolve_for_stream(q):
    """流式搜索用的 TMDB 解析：短超时、不重试，失败就当没有。"""
    try:
        r = tmdb_lookup(q, timeout=5, retries=1)
    except Exception:  # noqa: BLE001
        return None, []
    return r, _plan_lanes(r, q)


def _search_lanes(only=None):
    """本次搜索要跑的源：由 PT_REGISTRY 动态提供（内置馒头综合/成人，支持扩展更多 PT 站）。

    **不传 `only` = 默认源集 = 除成人分区外的全部已启用 PT 源**。
    想搜成人必须把 `mteam_adult` 等显式列进 `src`。
    """
    lanes = PT_REGISTRY.list_sources()
    if only:
        want = {str(x).strip() for x in only if str(x).strip()}
        lanes = [l for l in lanes if str(l["id"]) in want]
    else:
        lanes = [l for l in lanes if not l.get("adult")]
    return lanes


_TMDB_ID_RESOLVE_CACHE = {}   # (kind, tid) -> (ts, resolved_dict, lanes_extra, imdb_id)
_TMDB_ID_RESOLVE_LOCK = threading.Lock()


def _resolve_by_tmdb_id(tmdb_id, kind="movie"):
    """按精确 tmdb_id 查询中/英/日片名与 imdb_id（10 分钟缓存），供发现页智能挑种与搜片精确匹配。"""
    tid = str(tmdb_id or "").strip()
    if not tid or not tid.isdigit() or not organizer.TMDB_API_KEY:
        return None, [], ""
    mt = "tv" if str(kind or "movie").lower() in ("tv", "series", "anime") else "movie"
    ckey = (mt, tid)
    now = time.time()
    with _TMDB_ID_RESOLVE_LOCK:
        hit = _TMDB_ID_RESOLVE_CACHE.get(ckey)
        if hit and now - hit[0] < 600.0:
            return hit[1], list(hit[2]), hit[3]

    zh_name = en_name = ja_name = imdb_id = ""
    try:
        d, _ = organizer._tmdb_get_json(
            f"/{mt}/{tid}?{organizer._tmdb_qs({'append_to_response': 'external_ids'})}"
        )
        if isinstance(d, dict):
            zh_name = str(d.get("title") or d.get("name") or "").strip()
            orig = str(d.get("original_title") or d.get("original_name") or "").strip()
            olang = str(d.get("original_language") or "").lower()
            if olang == "ja" and orig:
                ja_name = orig
            elif orig and not has_cjk(orig):
                en_name = orig
            ext = d.get("external_ids") or {}
            raw_imdb = str(ext.get("imdb_id") or "").strip()
            m_im = re.search(r"(tt\d{6,9})", raw_imdb, re.I)
            if m_im:
                imdb_id = m_im.group(1).lower()
        if not en_name or not imdb_id:
            d_en, _ = organizer._tmdb_get_json(
                f"/{mt}/{tid}?api_key={urllib.parse.quote(organizer.TMDB_API_KEY)}&language=en-US&append_to_response=external_ids"
            )
            if isinstance(d_en, dict):
                if not en_name:
                    cand = str(d_en.get("title") or d_en.get("name") or "").strip()
                    if cand and not has_cjk(cand):
                        en_name = cand
                if not imdb_id:
                    ext2 = d_en.get("external_ids") or {}
                    m_im2 = re.search(r"(tt\d{6,9})", str(ext2.get("imdb_id") or ""), re.I)
                    if m_im2:
                        imdb_id = m_im2.group(1).lower()
    except Exception:          # noqa: BLE001
        pass

    resolved = {"zh": zh_name, "en": en_name, "ja": ja_name, "imdb_id": imdb_id, "tmdb_id": tid, "kind": mt}
    lanes_extra = []
    if en_name and len(re.sub(r"[^0-9A-Za-z]", "", en_name)) >= 3:
        lanes_extra.append(("en", en_name))
    if ja_name and ja_name != en_name and ja_name != zh_name and len(ja_name) >= 2:
        lanes_extra.append(("ja", ja_name))
    # 只有拿到有效结果（至少有 imdb_id 或中文名）才缓存，避免网络偶发失败被缓存 10 分钟
    if imdb_id or zh_name:
        with _TMDB_ID_RESOLVE_LOCK:
            _TMDB_ID_RESOLVE_CACHE[ckey] = (time.time(), resolved, list(lanes_extra), imdb_id)
            if len(_TMDB_ID_RESOLVE_CACHE) > 256:
                _TMDB_ID_RESOLVE_CACHE.clear()
    return resolved, lanes_extra, imdb_id


def search_stream(q, only=None, cancel=None, tmdb_id=None, kind=None):
    """逐源并行检索，谁先返回就把谁的结果推给前端。

    `cancel`：一个 `threading.Event`。前端断开（关标签、换关键词）时由
    `_stream_search` 置位，这里据此**不再开下一路**（扩展词 lane、dmhy 兜底），
    并把线程池 `shutdown(wait=False)` —— 已经发出去的请求没法撤回（urllib 是
    阻塞的），但没开始的不要再开始，请求线程也不用等它们跑完。

    和 search_all 的关键区别：不再把所有源塞进一次聚合请求、等最慢的那个返回。
    实测各源 0.6~4.1 秒、聚合要等最慢的 4.5 秒；逐源并行时第一个源 0.8 秒就到。
    Prowlarr 对同一个源是串行排队的（并发请求同一个站只会排更久），所以逐源并行
    不会更慢，但首屏快了一个数量级。

    TMDB 解析不挡首屏：它只用来补英/日文扩展词，慢的时候（境外网络抖动）会拖到
    8 秒以上，所以放到后台线程，解析好就推一个 resolve 事件过来。

    事件类型：
      meta    —— 源名单 + 首轮查询词（立即发）
      src     —— 某个源返回（状态/耗时/本次新增结果）
      resolve —— TMDB 解析完成（含扩展词）
      coverage—— 定向搜集（剧名+集号/区间）的缺集报告
      error   —— 整体不可用（回落也失败）
      done    —— 全部结束
    """
    t0 = time.time()
    # 「凡人修仙传 180-202 4K HDR」：先剥离独立画质/属性偏好词（避免把 4K 当死词漏搜 2160p），
    # 再拆出剧名 + 集号区间，用剧名搜全量、再按集号与规格偏好精准匹配。
    q_nospec, want_tags = split_query_specs(q)
    q_title, want_rng = split_ep_query(q_nospec)
    q_search = q_title if want_rng else q_nospec
    idxs = _search_lanes(only)
    if not idxs:
        msg = ("所选源已不存在，请重新选择搜索源" if only
               else "未配置可用 PT 站点，请先在「管理中心 → 系统设置」填入 M-Team API Key")
        yield {"type": "error", "message": msg}
        yield {"type": "done", "count": 0, "strong": 0, "elapsed": 0}
        return

    # 若前端从发现页详情卡传入精确 tmdb_id，直接按 ID 解析出精确 imdb_id 与多语译名，
    # 不再靠片名模糊猜测（避免同名异片/真人版串扰、漏搜英文/别名种子）。
    exact_tmdb = str(tmdb_id).strip() if (tmdb_id and str(tmdb_id).strip().isdigit()) else ""
    exact_imdb = ""
    init_aliases = []
    meta_fut = None
    if exact_tmdb:
        res_id, lanes_id, exact_imdb = _resolve_by_tmdb_id(exact_tmdb, kind or "movie")
        if res_id:
            for _ak in ("zh", "en", "ja"):
                _av = str(res_id.get(_ak) or "").strip()
                if _av and _av not in init_aliases:
                    init_aliases.append(_av)
            meta_fut = _STREAM_META_POOL.submit(lambda r=res_id, l=lanes_id: (r, l))
    elif has_cjk(q_search):
        meta_fut = _STREAM_META_POOL.submit(_resolve_for_stream, q_search)

    yield {"type": "meta", "query": q, "resolved": None,
           # want_ep 只为兼容旧前端（单集时给集号）；want_eps 是权威的 [起, 止]
           "want_ep": (want_rng[0] if want_rng and want_rng[0] == want_rng[1] else None),
           "want_eps": list(want_rng) if want_rng else None,
           "want_tags": want_tags,
           "q_title": q_title if want_rng else q_nospec,
           "sources": [i["name"] for i in idxs],
           "lanes": [{"lane": "zh", "term": q_search}]}

    seen = {"keys": set(), "total": 0, "strong": 0}
    # 定向搜集的覆盖情况：which_ep 记录「哪几集已经有资源了」。
    # 区间搜索时用户真正关心的不是「搜到几条」，而是「我要的 21 集里哪几集缺」。
    which_ep = {"found": set(), "pg": {}}
    announced = {"done": False}
    extra = {"lanes": []}
    # 别名打分：TMDB 解析出的中/英/日片名。馒头上架的是国际版命名
    # （「星际穿越」→ Interstellar 2014 …），用中文关键词算相似度恒为 0，
    # 整批会被压到列表末尾；拿到解析结果后用其它译名再算一次。
    ctx = {"alias": list(init_aliases)}
    collected = []       # 累积所有去重后的结果，供收尾时预热识别缓存

    def harvest(rows, lane, term):
        """去重 + 打分，返回本次新增的行。"""
        fresh = []
        for r in rows or []:
            # key 优先：馒头这类拿不到 infoHash 的源自己给一个稳定键（mt:<id>），
            # 否则退回 infoHash，再退回标题
            key = (r.get("key") or r.get("info_hash") or "").lower() \
                or ("t:" + r["title"].lower())
            if key in seen["keys"]:
                continue
            # 若调用方指定了精确 tmdb_id → imdb_id，优先按精确 ID 剔除同名异片/无关影片
            row_tmdb = str(r.get("tmdb_id") or "").strip()
            if exact_tmdb and row_tmdb and row_tmdb != exact_tmdb:
                continue
            row_imdb_m = re.search(r"(tt\d{6,9})", str(r.get("imdb") or ""), re.I)
            row_imdb = row_imdb_m.group(1).lower() if row_imdb_m else ""
            if exact_imdb and row_imdb and row_imdb != exact_imdb:
                continue
            id_matched = bool(
                (exact_imdb and row_imdb == exact_imdb)
                or (exact_tmdb and row_tmdb == exact_tmdb)
            )
            # 先算标题匹配度（结合中/英/日译名），用于精确 tmdb_id 模式下的无关行拦截
            # （例如搜「复仇者联盟5」时 YTS 剥离中文只搜「5」返回 Toy Story 5 且未带 ID，
            #  若不拦截就会污染智能挑种 Top 5）
            s = match_score(term, r.get("title"))
            if ctx["alias"]:
                alt = max(match_score(a, r.get("title")) for a in ctx["alias"])
                if str(r.get("source") or "").startswith("馒头") or exact_tmdb:
                    s = max(s, alt * 0.96)
            if exact_tmdb and not id_matched:
                cand_names = [term] + [a for a in ctx["alias"] if a != term]
                best_rel = max((match_score(a, r.get("title")) for a in cand_names if a), default=0.0)
                if best_rel < 0.45:
                    continue
            # 定向搜集：明确是区间外的集直接丢（不然搜「海贼王 1000-1020」会把
            # 1179 集一起端上来）；认不出集号的留着 —— 可能是没标集号的整季包，
            # 前端按集数排序时它会排在最后，不碍事。
            if want_rng is not None:
                hit = _ep_hit(r.get("ep_start"), r.get("ep_end"), want_rng)
                if hit is None and r.get("ep_start") is not None:
                    continue
                r["hit_ep"] = hit is not None
                r["hit_lo"], r["hit_hi"] = (hit if hit else (None, None))
                r["hit_n"] = (hit[1] - hit[0] + 1) if hit else 0
                if hit:
                    which_ep["found"].update(range(hit[0], hit[1] + 1))
            seen["keys"].add(key)
            if id_matched:
                s = max(s, 0.98)           # IMDb/TMDB 精确一致：无视中英文译名差异直接置顶
            if lane in ("en", "ja") and not id_matched:
                s *= 0.94
            r["score"] = round(s, 4)
            if r["score"] >= STRONG_SCORE:
                seen["strong"] += 1
            fresh.append(r)
        seen["total"] += len(fresh)
        collected.extend(fresh)
        return fresh

    def run(term, idx, deep=False):
        """返回 (rows, 失败状态或 None)。

        「被限速」和「站挂了」要分开：Prowlarr 对被退避的站返回 400 + 一句
        「all selected indexers being unavailable」，body 不在异常字符串里，
        所以必须读一次 body 才能区分。
        """
        try:
            # 每页条数统一 200：限速按「请求次数」算，加条数不花配额；实测普通搜索
            # 100 条只覆盖最近 4~5 集，200 条覆盖 9 集，耗时只多 0.14s。
            per = MTEAM_PAGE_SIZE
            exact = bool(want_rng and want_rng[0] == want_rng[1])
            # 单集命中就走 1 次请求，但页数上限仍给 3：那只在「原词不够、回退到
            # 剧名」时才会用到（老集在剧名第 2 页），正常路径一页就 break 了。
            # 区间同理，靠「目标集覆盖到六成」提前收手，3 页只是保险丝。
            pg = 3 if deep else 1
            # 馒头用原词（单集时），公开站仍用剧名：Prowlarr 那些站不支持
            # 「剧名+集号」的覆盖判断，拿原词去搜会全部 0 条。
            mt_term = q if (deep and exact) else term
            mt_alt = q_title if (deep and exact) else None
            if idx.get("id") == "mteam":
                # 馒头的失败原因（密钥失效 / 限速 / 站点维护）只体现在 HTTP 层，
                # 状态位只能给出 error/timeout，所以原因打到日志里备查。
                if exact_imdb:
                    mt_q_imdb = str(want_rng[0]) if (deep and exact) else ""
                    mt_alt_imdb = "" if (deep and exact) else None
                    return search_mteam(mt_q_imdb, per, mode="normal",
                                        pages=pg,
                                        want_rng=want_rng if deep else None,
                                        stats=which_ep["pg"] if deep else None,
                                        alt_query=mt_alt_imdb,
                                        imdb=exact_imdb), None
                return search_mteam(mt_term, per, mode="normal",
                                    pages=pg,
                                    want_rng=want_rng if deep else None,
                                    stats=which_ep["pg"] if deep else None,
                                    alt_query=mt_alt), None
            if idx.get("id") == "mteam_adult":
                # 成人区固定 1 页、不给回退词：按正常剧名翻页纯属浪费配额，
                # 原词那一发 0 命中就认了（成人资源本来也不会叫「凡人修仙传」）。
                return search_mteam(mt_term, per, mode="adult",
                                    pages=1,
                                    want_rng=want_rng if deep else None), None
            # 其他已注册的 PT 站点适配器统一经由 PT_REGISTRY 调度
            hit = PT_REGISTRY.resolve_source(str(idx.get("id") or ""))
            if hit is not None:
                adapter, entry = hit
                return adapter.search(
                    term,
                    source_id=entry.id,
                    imdb_id=exact_imdb if adapter.supports_imdb_search else "",
                    mode="adult" if entry.adult else "normal",
                    page_size=per,
                ), None
            return [], "error"
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "ignore")
            except Exception:  # noqa: BLE001
                pass
            return None, ("blocked" if "unavailable" in body.lower() else "error")
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).lower()
            # 限速要和「站挂了」分开：它不是网络故障，重试只会把窗口拖更久，
            # 前端为此单独有一个 throttled 状态（显示「限速中，约 N 分钟后恢复」）。
            if isinstance(exc, MteamThrottled) or _is_throttle_msg(str(exc)):
                print(f"[find-helper] {idx.get('name') or '馒头'}被频率限制（{term}），"
                      f"本地剩余冷却 {int(mteam_throttle_left())}s", flush=True)
                return None, "throttled"
            if str(idx.get("id") or "").startswith("mteam"):
                print(f"[find-helper] {idx.get('name') or '馒头'}搜索失败（{term}）: "
                      f"{type(exc).__name__}: {exc}", flush=True)
            if isinstance(exc, TimeoutError) or "timed out" in msg:
                return None, "timeout"
            return None, "error"

    def poll_meta():
        """TMDB 解析好了就返回事件列表（只返回一次）。

        除 resolve 之外还可能带一个 `rescore`：馒头现在通常是第一个返回的源
        （1.3 秒，比 TMDB 解析还快），它那批国际版命名的行是在 `ctx["alias"]`
        还是空的时候打分的，中文关键词相似度恒 0、整批沉底。译名到手后补算一次，
        把变更的分数单独推给前端（这些行早就渲染在页面上了，不能重发整行）。
        """
        if meta_fut is None or announced["done"] or not meta_fut.done():
            return []
        announced["done"] = True
        try:
            resolved, lanes_extra = meta_fut.result()
        except Exception:  # noqa: BLE001
            resolved, lanes_extra = None, []
        extra["lanes"] = lanes_extra
        names = []
        for k in ("zh", "en", "ja"):
            v = str((resolved or {}).get(k) or "").strip()
            if v and v not in names:
                names.append(v)
        was_empty = not ctx["alias"]
        ctx["alias"] = names
        out = [{"type": "resolve", "resolved": resolved,
                "lanes": [{"lane": l, "term": t} for l, t in lanes_extra]}]
        # 只补馒头（harvest 里别名加权的适用范围也一样），不动公开源的排序
        if names and was_empty:
            deltas = []
            for r in collected:
                if not str(r.get("source") or "").startswith("馒头") or r.get("score", 0) >= STRONG_SCORE:
                    continue
                alt = max(match_score(a, r["title"]) for a in names) * 0.96
                if alt > r.get("score", 0):
                    r["score"] = round(alt, 4)
                    if r["score"] >= STRONG_SCORE:
                        seen["strong"] += 1
                    deltas.append({"k": r.get("url") or r["title"], "s": r["score"]})
            if deltas:
                out.append({"type": "rescore", "rows": deltas})
        return out

    def alive():
        return not (cancel is not None and cancel.is_set())

    def phase(pairs, deep=False):
        if not alive():
            return
        pool = ThreadPoolExecutor(max_workers=max(8, len(idxs)))
        try:
            futs = {pool.submit(run, term, idx, deep): (lane, term, idx)
                    for lane, term in pairs for idx in idxs}
            for fut in as_completed(futs):
                lane, term, idx = futs[fut]
                rows, bad = fut.result()
                fresh = harvest(rows, lane, term)
                status = bad or ("ok" if fresh else "empty")
                ev = {"type": "src", "source": idx["name"], "lane": lane,
                      "status": status,
                      "elapsed": int((time.time() - t0) * 1000),
                      "count": len(fresh), "rows": fresh}
                if status == "throttled":
                    # 剩余本地冷却秒数：前端照这个说「约 N 分钟后恢复」，
                    # 别在前端硬编码 120（改后端常量时前端会不同步）。
                    ev["retry_after"] = int(mteam_throttle_left())
                yield ev
                if not alive():
                    return
                for ev in poll_meta():
                    yield ev
        finally:
            # 客户端走了就别把请求线程吊在这里等网络超时（wait=True 会等满 SRC_TIMEOUT）
            pool.shutdown(wait=False, cancel_futures=True)

    if idxs:
        # 定向搜集（带集号）只在主 lane 翻页：扩展词 lane 是「原词命中太少」时的
        # 补救，再翻一遍等于把馒头敲 3 遍，慢还可能触发限速。
        yield from phase([("zh", q_search)], deep=bool(want_rng))
        # TMDB 还没回来就再等最多 3 秒 —— 解析结果只影响「要不要补英/日文路」
        if meta_fut is not None and not announced["done"]:
            try:
                meta_fut.result(timeout=3)
            except Exception:  # noqa: BLE001
                pass
            for ev in poll_meta():
                yield ev
        # 原词命中太少（冷门片、英文原名、TMDB 翻译才对得上的片）才补英/日文路。
        # 多跑一路等于把所有源再敲一遍，能不跑就不跑 —— 既慢又会触发站点限速退避。
        if alive() and extra["lanes"] and seen["strong"] < ENOUGH_STRONG:
            # 单独发一个 extend 事件：前端据此把源重新标成「查询中」
            yield {"type": "extend",
                   "lanes": [{"lane": l, "term": t} for l, t in extra["lanes"]]}
            yield from phase(extra["lanes"])

    # 收尾：TMDB 万一比源还慢（实测解析要 3 秒上下，跨境），再给它 2 秒把译名等到
    # —— 只有拿到译名才能给「先到的馒头结果」补算分数，done 之后流就关了。
    if meta_fut is not None and not announced["done"]:
        try:
            meta_fut.result(timeout=2)
        except Exception:  # noqa: BLE001
            pass
        for ev in poll_meta():
            yield ev

    # 区间/单集定向搜集的覆盖报告：用户要的是「这 21 集哪几集有资源」，不是条数。
    # 缺集必须明说 —— 否则用户会以为「搜到几条就代表这几集都在里面」。
    if want_rng is not None:
        lo, hi = want_rng
        pg = which_ep["pg"] or {}
        miss = [e for e in range(lo, hi + 1) if e not in which_ep["found"]]
        # 集号歧义：结果里同时出现多个季号时，「第 49 集」到底指全剧第 49 集还是
        # 第 2 季第 49 集，光看标题判断不了 —— 海贼王的 S13E422 就是绝对集号，
        # 死神的 S02E49 却是季内序号。这里只把事实（有哪些季号）报给前端提示，
        # 不擅自降级、不改判覆盖（试过按「多季=季内」过滤，海贼王立刻被误伤）。
        seasons = sorted({r.get("season") for r in collected if r.get("season")})
        # ★ 2026-11-21（第六十四轮）：结果里「没标集号」的资源（整季包、合集、名字里
        #   只有季号）不参与覆盖统计 —— 它们既不进 found 也不进 missing。可界面上
        #   明明列着一条「1001-1100 合集」，底下却写「缺 20 集」，读起来自相矛盾，
        #   严重的还会让人以为真的没资源。这里把这类条数单独报出去，前端提示
        #   「另有 N 条没标集号的资源，可能也覆盖这些集」。
        # ★ 2026-11-21（第 46 轮）：这里原来把所有「没标集号」的行都算进去。实测在
        #   Prowlarr 不可用、回落直连 dmhy 时，一次区间搜索能收进 499 行没集号的
        #   杂项（dmhy 的标题基本不带集号）→ 界面变成「另有 499 条没标集号，可能也覆盖」，
        #   真正有用的那条合集提示被淹没。只数**和查询词强相关**的那些：
        #   `score` 缺失时按「不知道」照数（手工构造的行/老数据不会因此消失）。
        unlabeled = 0
        for r in collected:
            if r.get("ep_start") is not None:
                continue
            sc = r.get("score")
            if sc is None or float(sc or 0) >= STRONG_SCORE:
                unlabeled += 1
        yield {"type": "coverage", "lo": lo, "hi": hi,
               "unlabeled": unlabeled,
               "missing_truncated": len(miss) > 500,
               "total": hi - lo + 1,
               "found": hi - lo + 1 - len(miss),
               "missing": miss[:500],
               "missing_text": _compress_ranges(miss),
               # 馒头有 total 却没翻完 → 覆盖可能不全，前端要提示「结果可能不完整」
               "truncated": bool(pg.get("truncated")),
               "scanned": pg.get("rows"), "site_total": pg.get("total"),
               "seasons": seasons, "season_warn": len(seasons) >= 2}

    # 收尾：后台预热 Top 命中的识别缓存，用户点开详情卡时秒出海报/简介。
    try:
        warm_top_meta(collected)
    except Exception:  # noqa: BLE001
        pass

    yield {"type": "done", "count": seen["total"], "strong": seen["strong"],
           "elapsed": int((time.time() - t0) * 1000)}

# ---------------------------------------------------------------- qBittorrent
def btih_of(url):
    """从磁力链接里取 infoHash（统一成 qB 用的 40 位小写 hex），取不到返回 ""。

    支持 hex(40) 和 base32(32) 两种写法 —— 部分索引器会给 base32 的磁力。
    """
    m = re.search(r"(?i)btih:([0-9a-f]{40}|[a-z2-7]{32})", url or "")
    if not m:
        return ""
    v = m.group(1).lower()
    if len(v) == 32:
        try:
            return base64.b32decode(v.upper()).hex()
        except Exception:  # noqa: BLE001
            return ""
    return v


# 用户可能贴进「手动下载」框里的东西五花八门（一条磁力、一个 .torrent 地址、
# 一个馒头种子号，也可能是随手粘的一段文字）。以前这些全都往后传给 qB，
# 而 qB 对**解析不了的东西也回 409 Conflict**，409 又被当成「已经在队列里」
# → 前端显示「已加入下载队列」，实际队列里什么都没有（2026-11-18 实测
# `hello world` / `magnet:?xt=urn:btih:zz` / `ftp://…` 全是假成功）。
# 所以入口先过一遍协议与 info hash，别让垃圾走到 qB 那一步。


def link_problem(url):
    """检查用户贴的链接，返回错误话术（"" 表示可以用）。"""
    u = (url or "").strip()
    if not u:
        return "缺少链接"
    low = u.lower()
    if low.startswith("magnet:"):
        # ★ 必须整段匹配：`[0-9a-f]{40}` 这种不锚定的写法会把「39 位 hex」按
        #   base32 的 32 位吃掉前半截、把「41 位」当成前 40 位合法 —— 结果垃圾
        #   照样放行（2026-11-18 实测三种长度都溜到了 qB）。
        m = re.search(r"(?i)[?&]xt=urn:btih:([^&#]+)", u)
        if not m:
            return "磁力链接里没有 info hash（缺 xt=urn:btih:…）"
        h = m.group(1).strip()
        if not re.match(r"(?i)^([0-9a-f]{40}|[a-z2-7]{32})$", h):
            return ("磁力链接里的 info hash 不合法"
                    "（要 40 位十六进制或 32 位 base32，现在这串是 %d 位）" % len(h))
        return ""
    if low.startswith(("http://", "https://")):
        return ""
    if low.startswith("mteam:"):
        tid = u[len("mteam:"):].strip()
        if not tid.isdigit():
            return "馒头种子号格式不对（应该是 mteam:数字）"
        return ""
    if low.startswith("torrent:"):
        # 内部用：本地上传的 .torrent 已经校验过 info hash
        return "" if re.match(r"^[0-9a-f]{40}$", u[len("torrent:"):].strip()) else \
            "种子文件解析失败"
    return "只认 magnet 链接、http(s) 的 .torrent 地址，或者馒头种子号（mteam:数字）"


# qB 状态码 → 中文。jobs()（下载进度列表）和 one()（单种子，集管理面板头部）
# 必须共用同一张表，否则同一个种子在两处显示的「状态」会不一致。
QB_STATES = {
    "downloading": "下载中", "stalledDL": "等待中", "metaDL": "获取元数据",
    "forcedDL": "下载中", "queuedDL": "排队中", "checkingDL": "校验中",
    "uploading": "做种中", "stalledUP": "做种中", "pausedDL": "已暂停",
    "pausedUP": "已完成", "queuedUP": "排队中", "error": "出错",
    "missingFiles": "文件缺失", "moving": "移动中", "unknown": "未知",
    "allocating": "分配空间", "checkingUP": "校验中",
    # qB 5.x 用 stopped 代替 paused
    "stoppedDL": "已暂停", "stoppedUP": "已暂停",
}
# 「没有下载活了」的状态：补集任务靠它区分「真的在干活」和「只是挂着做种」——
# 用户只勾了合集里的一部分文件时，种子整体 progress 永远到不了 100%，但它其实
# 已经在做种了，这种不能算「正在下载」。
QB_UPLOAD_STATES = {"uploading", "stalledUP", "queuedUP", "pausedUP",
                    "stoppedUP", "checkingUP", "forcedUP"}


_QB_OUT_PATH_KEYS = ("savepath", "savePath", "downloadPath", "location")
_QB_IN_PATH_KEYS = ("save_path", "content_path", "download_path", "savePath", "temp_path")
_QB_IN_PATH_ENDPOINTS = (
    "/api/v2/torrents/info",
    "/api/v2/torrents/properties",
    "/api/v2/torrents/categories",
    "/api/v2/app/preferences",
    "/api/v2/sync/maindata",
)


def _auto_qb_path_pairs():
    """未手写 QB_PATH_MAP 时，针对宿主机原生 qB（host.docker.internal 或 Windows 盘符）自动推导 /data=<D1_ROOT>。"""
    if (os.environ.get("QB_PATH_MAP_AUTO") or "1").strip() == "0":
        return []
    d1 = (os.environ.get("D1_ROOT") or "").strip().replace("\\", "/").rstrip("/")
    if not d1 or d1 in (".", "./data", "data", "/data"):
        return []
    qb_host = (urllib.parse.urlparse(QB_URL or "").hostname or "").lower()
    if qb_host == "qbittorrent":
        return []
    is_win_drive = bool(re.match(r"^[A-Za-z]:/", d1))
    if qb_host != "host.docker.internal" and not is_win_drive:
        return []
    pairs = [("/data", d1)]
    d2 = (os.environ.get("D2_ROOT") or "").strip().replace("\\", "/").rstrip("/")
    if d2 and d2 not in (".", "./data", "data", "/data", "/data/d2"):
        pairs.append(("/data/d2", d2))
    pairs.sort(key=lambda x: len(x[0]), reverse=True)
    return pairs


def _qb_path_pairs():
    """解析 QB_PATH_MAP（如 '/data=I:/lib,/data2=H:/lib'），支持 Docker finder 对接宿主机原生 qB。
    未手写时若检测到宿主机原生 qB（host.docker.internal 或 Windows 盘符 D1_ROOT），自动推导映射。"""
    raw = (os.environ.get("QB_PATH_MAP") or "").strip()
    if not raw:
        return _auto_qb_path_pairs()
    pairs = []
    for seg in re.split(r"[;,\n]+", raw):
        seg = seg.strip()
        if "=" not in seg:
            continue
        c_root, h_root = seg.split("=", 1)
        c_root = c_root.strip().replace("\\", "/").rstrip("/")
        h_root = h_root.strip().replace("\\", "/").rstrip("/")
        if c_root and h_root:
            pairs.append((c_root, h_root))
    pairs.sort(key=lambda x: len(x[0]), reverse=True)
    return pairs


def _to_qb_path(p):
    """容器路径 (/data/downloads/tv) → 宿主机 qB 路径 (I:/lib/downloads/tv)。"""
    if not p or not isinstance(p, str):
        return p
    pairs = _qb_path_pairs()
    if not pairs:
        return p
    norm = p.replace("\\", "/")
    for c_root, h_root in pairs:
        if norm == c_root:
            return h_root
        if norm.startswith(c_root + "/"):
            return h_root + norm[len(c_root):]
    return p


def _from_qb_path(p):
    """宿主机 qB 路径 (I:\\lib\\downloads\\tv 或 I:/lib/downloads/tv) → 容器路径 (/data/downloads/tv)。"""
    if not p or not isinstance(p, str):
        return p
    pairs = _qb_path_pairs()
    if not pairs:
        return p
    norm = p.replace("\\", "/")
    low = norm.lower()
    for c_root, h_root in sorted(pairs, key=lambda x: len(x[1]), reverse=True):
        hl = h_root.lower()
        if low == hl:
            return c_root
        if low.startswith(hl + "/"):
            return c_root + norm[len(h_root):]
    return p


def _rewrite_qb_json_paths(obj):
    """递归把 qB 返回 JSON 里的宿主机路径字段翻译回容器路径。"""
    if isinstance(obj, list):
        for it in obj:
            _rewrite_qb_json_paths(it)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k in _QB_IN_PATH_KEYS and isinstance(v, str) and v:
                obj[k] = _from_qb_path(v)
            elif isinstance(v, (dict, list)):
                _rewrite_qb_json_paths(v)
    return obj


class QB:
    def __init__(self):

        # qBittorrent 5.x 的会话 Cookie 名为 QBT_SID_<端口>，旧版为 SID，
        # 这里不猜名字，直接把 Set-Cookie 的 name=value 全部存下来回传。
        # 当 Docker qB 开启「对本地/白名单子网跳过身份验证」时，login 返回 200 "Ok." 或 204
        # 且不发 Set-Cookie，用 _authed 标记已认证避免反复重试登录失败。
        self.cookies = None
        self._authed = False
        self.lock = threading.Lock()

    def _headers(self):
        h = {"User-Agent": UA, "Referer": QB_URL, "Origin": QB_URL}
        if self.cookies:
            h["Cookie"] = self.cookies
        return h

    def login(self):
        data = urllib.parse.urlencode(
            {"username": QB_USER, "password": QB_PASS}).encode()
        req = urllib.request.Request(
            QB_URL + "/api/v2/auth/login", data=data,
            headers={"User-Agent": UA, "Referer": QB_URL, "Origin": QB_URL,
                     "Content-Type": "application/x-www-form-urlencoded"})
        with OPENER.open(req, timeout=10) as resp:
            status = getattr(resp, "status", 200)
            txt = resp.read().decode("utf-8", "replace").strip()
            cookies = resp.headers.get_all("Set-Cookie") or []
        pairs = []
        for c in cookies:
            pair = c.split(";", 1)[0].strip()
            if "=" in pair:
                pairs.append(pair)
        if pairs:
            with self.lock:
                self.cookies = "; ".join(pairs)
                self._authed = True
            return True
        # qBittorrent 5.x 在本机/Docker 白名单子网免登录时返回 204 空体或 200 "Ok."（不发 Set-Cookie）
        if status == 204 or (status == 200 and txt.lower() == "ok."):
            with self.lock:
                self.cookies = ""
                self._authed = True
            return True
        return False

    def _session_headers(self):
        """取一份可用的会话头；没有会话就先登录。

        ★ 锁只保护 `self.cookies / self._authed`，**不包住 HTTP 请求**。
          以前是 `with self.lock:` 包住整个重试循环（超时 20s × 最多 2 次），
          结果删一个大种子时，所有 qB 相关请求（下载进度每 3 秒、集管理每 2.5 秒）
          全部排队等它 —— 用户点一次删除，整页像卡死。
        """
        with self.lock:
            if self._authed or self.cookies:
                return self._headers()
        if not self.login():
            raise RuntimeError("qBittorrent 登录失败")
        with self.lock:
            return self._headers()

    def _drop_session(self):
        with self.lock:
            self.cookies = None
            self._authed = False

    def call(self, path, form=None, retry=True):
        """调一次 qB WebAPI，返回响应文本。

        retry=False 用于**删种子**这类「重发有副作用、或者根本不需要」的请求：
        torrents/delete 带 deleteFiles=true 时 qB 要同步删文件，大种子超过
        20 秒很常见，超时后自动重发会让「第一次其实已经删了」和「重发也超时」
        混在一起，前端只能看到 502，而磁盘正在被删 —— 用户以为失败又点一次。
        这类请求超时就如实报「结果未知」，由下一轮同步兜底。

        ★ 请求本身在锁外发（见 `_session_headers`），并发调用互不阻塞。
        """
        pairs = _qb_path_pairs()
        if pairs and isinstance(form, dict):
            form = dict(form)
            for _pk in _QB_OUT_PATH_KEYS:
                if _pk in form and isinstance(form[_pk], str) and form[_pk]:
                    form[_pk] = _to_qb_path(form[_pk])
            if "json" in form and isinstance(form["json"], str) and path.startswith("/api/v2/app/setPreferences"):
                try:
                    _jd = json.loads(form["json"])
                    if isinstance(_jd, dict):
                        for _pk in ("save_path", "temp_path"):
                            if _pk in _jd and isinstance(_jd[_pk], str) and _jd[_pk]:
                                _jd[_pk] = _to_qb_path(_jd[_pk])
                        form["json"] = json.dumps(_jd, ensure_ascii=False)
                except ValueError:
                    pass
        for attempt in (0, 1) if retry else (0,):
            headers = self._session_headers()
            body = None
            if form is not None:
                body = urllib.parse.urlencode(form).encode()
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            req = urllib.request.Request(QB_URL + path, data=body,
                                         headers=headers)
            try:
                with OPENER.open(req, timeout=20) as resp:
                    txt = resp.read().decode("utf-8", "ignore")
                    if pairs and txt and any(path.startswith(ep) for ep in _QB_IN_PATH_ENDPOINTS):
                        try:
                            data = json.loads(txt)
                            _rewrite_qb_json_paths(data)
                            return json.dumps(data, ensure_ascii=False)
                        except ValueError:
                            pass
                    return txt
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403) and attempt == 0:
                    self._drop_session()
                    continue
                raise
            except Exception:
                if attempt == 0:
                    self._drop_session()
                    continue
                raise
        return ""

    def ensure_category(self, cat_key, disk_id="d1"):
        """确保 qB 里存在该分类，并把它绑定到 <盘>/downloads/<cat_key>。

        qB 的分类 savePath 只是**默认值**：每个种子 add 时显式传的 savepath 会
        覆盖它。这里按盘绑定只是为了「用户在 qB 网页里手动加种、不填分类」时
        能落到正确的盘；finder 自己加种永远显式传 savepath，不受这里影响。
        """
        path = os.path.join(organizer.disk_dl_root(disk_id), cat_key)
        try:
            self.call("/api/v2/torrents/createCategory",
                      {"category": cat_key, "savePath": path})
        except urllib.error.HTTPError as exc:
            if exc.code != 409:      # 409 = 已存在，正常
                raise
        except Exception:
            pass                     # 分类创建失败不阻塞下载，savepath 仍然正确

    def _post_raw(self, path, body, content_type, timeout=90):
        """发原始 body（multipart 上传用）。登录/重试逻辑与 call() 一致（锁外发请求）。"""
        for attempt in (0, 1):
            headers = self._session_headers()
            headers["Content-Type"] = content_type
            req = urllib.request.Request(QB_URL + path, data=body,
                                         headers=headers)
            try:
                with OPENER.open(req, timeout=timeout) as resp:
                    return resp.read().decode("utf-8", "ignore")
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403) and attempt == 0:
                    self._drop_session()
                    continue
                raise
            except Exception:
                if attempt == 0:
                    self._drop_session()
                    continue
                raise
        return ""

    def get_bytes(self, path, timeout=120):
        """取原始字节（torrents/export 这类二进制响应）。

        call() 一律 decode 成文本，二进制过一遍 utf-8 就废了 —— 种子文件必须
        原样落盘，所以单独开一条。登录/重试逻辑与 call() 一致（锁外发请求）。
        """
        for attempt in (0, 1):
            headers = self._session_headers()
            req = urllib.request.Request(QB_URL + path, headers=headers)
            try:
                with OPENER.open(req, timeout=timeout) as resp:
                    return resp.read()
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403) and attempt == 0:
                    self._drop_session()
                    continue
                raise
            except Exception:
                if attempt == 0:
                    self._drop_session()
                    continue
                raise
        return b""

    def add_seed_file(self, raw, filename, save_path, info_hash="", trackers=None,
                      download_path=None, paused=False, tags="restore"):
        """从种子仓库把 .torrent 加回 qB（原落点 + 原 tracker 凭据）。

        与 add_file 的差别：落点与 downloadPath 都按仓库记录原样传，不再按
        cat_key 反推 —— 恢复做种时位置必须和当初一模一样，否则 qB 又要重下一遍。
        """
        boundary = "----seed" + os.urandom(8).hex()
        fields = {"savepath": _to_qb_path(save_path), "tags": tags, "autoTMM": "false"}
        if download_path:
            fields["downloadPath"] = _to_qb_path(download_path)
        if paused:
            fields["stopped"] = "true"
        buf = []
        for k, v in fields.items():
            buf.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                        % (boundary, k, v)).encode())
        buf.append(("--%s\r\nContent-Disposition: form-data; name=\"torrents\"; "
                    "filename=\"%s\"\r\nContent-Type: application/x-bittorrent\r\n\r\n"
                    % (boundary, filename or "restore.torrent")).encode())
        buf.append(raw)
        buf.append(("\r\n--%s--\r\n" % boundary).encode())
        body = b"".join(buf)
        try:
            res = (self._post_raw("/api/v2/torrents/add", body,
                                  f"multipart/form-data; boundary={boundary}") or "").strip()
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                return bool(info_hash) and self.has_torrent(info_hash)
            raise
        ok = ("Ok" in res or res == "") if not res.startswith("{") else True
        if not ok:
            return False
        if info_hash:
            for _ in range(20):
                try:
                    if self.has_torrent(info_hash):
                        return True
                except Exception:                  # noqa: BLE001
                    return True
                time.sleep(0.25)
            return False
        if trackers:
            try:
                self.call("/api/v2/torrents/addTrackers",
                          {"hash": info_hash, "urls": "\n".join(trackers)})
            except Exception:                      # noqa: BLE001
                pass
        return True

    def add_file(self, raw, filename, cat_key="other", paused=False, info_hash="",
                 disk_id=None):
        """把 .torrent 的字节直接上传给 qB（不让 qB 自己按 URL 去抓）。

        馒头这类私有站给的是带签名的临时地址，qB 抓取偶发 TLS 断连，而我们自己
        抓可以用重试 + 换新签名兜住，所以统一由 finder 取种、原样上传。
        info_hash 已知时按它确认入队结果（比「数量比对」精确）。

        disk_id 未指定时按 cat_key 的大类自动选盘（装满一块再用下一块）；指定则
        强制落到该盘。savepath 显式传，downloadPath 指向该盘自己的 temp_dl，
        保证「下载中 → 完成」的移动始终在同盘内（跨盘会变成复制 + 瞬间占双倍空间）。
        """
        if not disk_id:
            kind = (cat_key or "other").split("/", 1)[0]
            disk_id = organizer.pick_disk(kind)["id"]
        save = os.path.join(organizer.disk_dl_root(disk_id), cat_key)
        self.ensure_category(cat_key, disk_id)
        boundary = "----finder" + os.urandom(8).hex()
        fields = {
            "savepath": _to_qb_path(save),
            "downloadPath": _to_qb_path(organizer.disk_temp_root(disk_id)),
            "category": cat_key,
            "tags": "finder",
        }
        if paused:
            fields["stopped"] = "true"
            fields["firstLastPiecePrio"] = "true"
        buf = []
        for k, v in fields.items():
            buf.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                        % (boundary, k, v)).encode())
        buf.append(("--%s\r\nContent-Disposition: form-data; name=\"torrents\"; "
                    "filename=\"%s\"\r\nContent-Type: application/x-bittorrent\r\n\r\n"
                    % (boundary, filename or "finder.torrent")).encode())
        buf.append(raw)
        buf.append(("\r\n--%s--\r\n" % boundary).encode())
        body = b"".join(buf)
        try:
            res = (self._post_raw("/api/v2/torrents/add", body,
                                  f"multipart/form-data; boundary={boundary}") or "").strip()
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                return bool(info_hash) and self.has_torrent(info_hash)
            raise
        if res.startswith("{"):
            try:
                data = json.loads(res)
            except ValueError:
                accepted = "Ok" in res
            else:
                accepted = bool(data.get("success_count") or data.get("pending_count"))
        else:
            accepted = ("Ok" in res or res == "")
        if not accepted:
            return False
        if not paused:
            try:
                brush.trigger_dl_yield_async(delay=1.5)
            except Exception:      # noqa: BLE001
                pass
        if not info_hash:
            return True
        for _ in range(20):
            try:
                if self.has_torrent(info_hash):
                    return True
            except Exception:      # noqa: BLE001
                return True        # 查不动就别否定 qB 的成功回复
            time.sleep(0.25)
        return False

    def add_brush_file(self, raw, filename, save_path, info_hash="", dl_limit=0):
        """刷流专用加种：落点固定 <盘>/brush，只打 tag=brush，**不建 qB 分类**。

        与 add_file 的三处差异都是刻意为之：

        1. `downloadPath` 显式传成和 `savepath` 一样 → qB 不做「完成后再移动」。
           刷流种不参与入库，多一次目录迁移只多一份失败面。qB 若拒收这个组合，
           这里会退回首传（让 qB 用自己的 temp，同盘 rename 也是瞬时的）。
        2. 不调 `ensure_category()`：qB 的分类树被 finder 当「下载目录映射」用
           （`cat_of_path` 反推 cat_key），凭空多一个 brush 分类会让分类判定歧义。
        3. tag 只有 `brush`，没有 `finder` → `jobs()` 按 tag 直接过滤掉，
           刷流种不会混进影视任务列表。★ 这也是 `brush.py` 删除时的保险之一。
        """
        def _build(with_dlpath):
            boundary = "----brush" + os.urandom(8).hex()
            fields = {
                "savepath": _to_qb_path(save_path),
                "tags": "brush",
            }
            if with_dlpath:
                fields["downloadPath"] = _to_qb_path(save_path)
            if dl_limit and dl_limit > 0:
                fields["dlLimit"] = str(int(dl_limit))
            buf = []
            for k, v in fields.items():
                buf.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                            % (boundary, k, v)).encode())
            buf.append(("--%s\r\nContent-Disposition: form-data; name=\"torrents\"; "
                        "filename=\"%s\"\r\nContent-Type: application/x-bittorrent\r\n\r\n"
                        % (boundary, filename or "brush.torrent")).encode())
            buf.append(raw)
            buf.append(("\r\n--%s--\r\n" % boundary).encode())
            body = b"".join(buf)
            res = (self._post_raw("/api/v2/torrents/add", body,
                                  f"multipart/form-data; boundary={boundary}") or "").strip()
            if res.startswith("{"):
                try:
                    data = json.loads(res)
                except ValueError:
                    return "Ok" in res
                return bool(data.get("success_count") or data.get("pending_count"))
            return "Ok" in res or res == ""

        try:
            accepted = _build(True)
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                return bool(info_hash) and self.has_torrent(info_hash)
            raise
        if not accepted:
            accepted = _build(False)
        if not accepted:
            return False
        if not info_hash:
            return True
        for _ in range(20):
            try:
                if self.has_torrent(info_hash):
                    return True
            except Exception:      # noqa: BLE001
                return True
            time.sleep(0.25)
        return False

    def add_preview_file(self, raw, filename, save_path, info_hash=""):
        """预览专用加种（.torrent 字节）：落点 temp_dl/preview/<hash>，paused。

        与 add_brush_file 同构（自定义落点、downloadPath=savepath 不做二次 move、
        不建分类），差别在：① tag 用 `preview` 而不是 `brush`；② 显式 paused。
        预览种是临时的 —— 下完这一张、读完字节就删掉（见 _preview_cleanup），
        所以它绝不进正式下载目录，也不占 infoHash 挡住用户后续正式下载。
        """
        boundary = "----prev" + os.urandom(8).hex()
        fields = {
            "savepath": _to_qb_path(save_path),
            "downloadPath": _to_qb_path(save_path),
            "tags": "preview",
            "stopped": "true",
        }
        buf = []
        for k, v in fields.items():
            buf.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                        % (boundary, k, v)).encode())
        buf.append(("--%s\r\nContent-Disposition: form-data; name=\"torrents\"; "
                    "filename=\"%s\"\r\nContent-Type: application/x-bittorrent\r\n\r\n"
                    % (boundary, filename or "preview.torrent")).encode())
        buf.append(raw)
        buf.append(("\r\n--%s--\r\n" % boundary).encode())
        body = b"".join(buf)
        res = (self._post_raw("/api/v2/torrents/add", body,
                              "multipart/form-data; boundary=%s" % boundary) or "").strip()
        if res.startswith("{"):
            try:
                data = json.loads(res)
            except ValueError:
                return "Ok" in res
            return bool(data.get("success_count") or data.get("pending_count"))
        return "Ok" in res or res == ""

    def add_preview_url(self, url, save_path):
        """预览专用加种（磁力 URL）：同 add_preview_file，只是走 urls 字段。"""
        form = {
            "urls": url,
            "savepath": save_path,
            "downloadPath": save_path,
            "tags": "preview",
            "stopped": "true",
        }
        try:
            res = (self.call("/api/v2/torrents/add", form) or "").strip()
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                return True     # 已在队列 = 也算「在 qB 里了」
            raise
        if res.startswith("{"):
            try:
                data = json.loads(res)
            except ValueError:
                return "Ok" in res
            return bool(data.get("success_count") or data.get("pending_count"))
        return "Ok" in res or res == ""

    def add(self, url, cat_key="other", paused=False, disk_id=None):
        """推送到 qB。paused=True 时暂停加入（先不下载，等选集设置完再恢复）。

        disk_id 未指定时按 cat_key 的大类自动选盘；downloadPath 指向该盘 temp，
        保证下载完成后的移动同盘（跨盘是复制）。
        """
        if not disk_id:
            kind = (cat_key or "other").split("/", 1)[0]
            disk_id = organizer.pick_disk(kind)["id"]
        save = os.path.join(organizer.disk_dl_root(disk_id), cat_key)
        self.ensure_category(cat_key, disk_id)
        form = {
            "urls": url,
            "savepath": save,
            "downloadPath": organizer.disk_temp_root(disk_id),
            "category": cat_key,
            # 打来源标记：外部客户端也从同一个 qB 加种子，qB 本身不记录来源。
            # 有了这个 tag，任务列表才能区分「finder 下的」和「外部加的」。
            # 纯标签，不影响做种 / 校验 / 硬链接。
            "tags": "finder",
        }
        if paused:
            form["stopped"] = "true"
            form["firstLastPiecePrio"] = "true"
        # qB 对「解析不了的磁力」也会先回 pending_count:1，然后悄悄丢掉 ——
        # 只看返回值会报假成功（前端显示已加入，任务列表里却没有）。
        # 所以这里记下判据：磁力能取到 infoHash 就直接查它在不在；
        # 只有 .torrent 上传（无 infoHash）才退化成前后数量比对。
        want = btih_of(url)
        before = None
        if not want:
            try:
                before = len(self.all_hashes())
            except Exception:  # noqa: BLE001
                before = None
        try:
            res = (self.call("/api/v2/torrents/add", form) or "").strip()
        except urllib.error.HTTPError as exc:
            # qB 对「同一个 infoHash 已在队列里」返回 409。那不是失败：
            # 任务本来就在列表里，用户连点两下不该看到一串 HTTP 报错。
            if exc.code == 409:
                # 409 = qB 认为「这个种子已经在队列里」。但**解析不了的输入也回 409**
                # （实测 `hello world` 就是），所以只有能确认它真在队列里才算成功，
                # 否则前端会显示「已加入下载队列」而实际什么都没加。
                if want:
                    try:
                        return bool(self.has_torrent(want))
                    except Exception:  # noqa: BLE001
                        return False
                # 没有 infoHash 的只有 http(s) 直链（本地上传走 add_file）：那种情况
                # 409 就是重复添加，认它。
                return url.lower().startswith(("http://", "https://"))
            raise
        # qB 5.x 返回 JSON：{"added_torrent_ids":[...],"success_count":1,...}
        # 旧版返回纯文本 "Ok." / "Fails."
        if res.startswith("{"):
            try:
                data = json.loads(res)
            except ValueError:
                accepted = "Ok" in res
            else:
                accepted = bool(data.get("success_count") or data.get("pending_count"))
        else:
            accepted = ("Ok" in res or res == "")
        if not accepted:
            return False
        if not paused:
            try:
                brush.trigger_dl_yield_async(delay=1.5)
            except Exception:  # noqa: BLE001
                pass

        # 落库确认最多等 3 秒：磁力要先向 tracker/DHT 取元数据，
        # 条目通常一两百毫秒内就出现，慢的时候 qB 还没建好。
        for _ in range(12):
            try:
                if want:
                    if self.has_torrent(want):
                        return True
                elif before is not None and len(self.all_hashes()) > before:
                    return True
            except Exception:  # noqa: BLE001
                return True          # 查不动就别否定 qB 的成功回复，免得误报失败
            time.sleep(0.25)
        return False

    def find_torrent_by_url(self, url):
        """根据磁力链接找回 qB 里对应种子的 hash。返回 (hash, name)，找不到 (None, None)。

        ★ 用 btih_of() 归一化，别自己写正则：磁力链接的 btih 有 hex(40) 和
          base32(32) 两种写法，这里的正则只认前者，于是 base32 磁力永远返回
          (None, None) —— 调用方（/api/files?mode=pick）会报「已入队但未取到
          种子」，而种子其实已经以暂停状态加进 qB 且一个文件优先级都没设。
        """
        want_ih = btih_of(url or "")
        raw = self.call("/api/v2/torrents/info")
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            items = []
        for t in items:
            ih = (t.get("infohash_v1") or t.get("hash") or "").lower()
            if want_ih and ih == want_ih:
                return t.get("hash"), t.get("name")
        return None, None

    # ---- 全局限速（qB 的 rate limiter，不是刷流那条单种限速）
    #
    # ★ 语义来自 qB 上游源码（webui/api/transfercontroller.cpp）：
    #       void TransferController::setDownloadLimitAction() {
    #           qlonglong limit = params()[u"limit"_s].toLongLong();
    #           if (limit == 0) limit = -1;      // 0 → -1 = 不限
    #           ... setDownloadSpeedLimit(limit);
    #       }
    #   所以「不限」就传 0，qB 会自己转成 -1；绝不传 -1 以外的负数，
    #   也绝不能把 0 当成「0 速度」—— 那会把所有下载掐死。
    def transfer_limits(self):
        """读当前全局限速，返回 {dl, up}（字节/秒，0 = 不限）。qB 不可达抛异常。"""
        out = {}
        for key, path in (("dl", "/api/v2/transfer/downloadLimit"),
                          ("up", "/api/v2/transfer/uploadLimit")):
            raw = (self.call(path) or "").strip()
            try:
                v = int(float(raw or 0))
            except (TypeError, ValueError):
                v = 0
            out[key] = max(0, v)      # qB 内部用 -1 表示不限，对外统一成 0
        return out

    def set_transfer_limits(self, dl=None, up=None):
        """设置全局限速（字节/秒；0 或 None = 不限）。返回设置后的实际值。"""
        if dl is not None:
            self.call("/api/v2/transfer/setDownloadLimit",
                      {"limit": max(0, int(dl))})
        if up is not None:
            self.call("/api/v2/transfer/setUploadLimit",
                      {"limit": max(0, int(up))})
        return self.transfer_limits()

    def files(self, hash_):
        """读种子的文件列表。返回 [{index, name, size, priority, progress}]，按 index 升序。"""
        raw = self.call("/api/v2/torrents/files?hash=" + urllib.parse.quote(hash_))
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            items = []
        out = []
        for i, f in enumerate(items):
            out.append({
                "index": i,
                "name": f.get("name", ""),
                "size": f.get("size") or 0,
                "priority": f.get("priority") or 0,
                "progress": f.get("progress") or 0,
            })
        return out

    def set_file_prio(self, hash_, indices):
        """只下载 indices 里的文件（其余跳过），并恢复下载。

        qB 5.x 的 /torrents/filePrio 每次只设一个文件：id=文件索引 + priority=0/1。
        逐个设置（选中=1、未选中=0），最后恢复下载。

        已下载完成的文件永远保持 priority=1，不跟着「没选中」被置 0：
        合集包是边下边补的（先拿 914-950、过几天再补 1003-1012），补集时把前面
        几十集置 0 等于让 qB 把它们从任务里摘出去 —— 做种停掉，硬链接那条边虽然
        还在，但下次校验/重新勾选会触发重下。选的是「这次要下哪几集」，
        不是「以前下过的不要了」。
        """
        files = self.files(hash_)
        if not files:
            return False
        want = set(int(i) for i in indices)
        ok = True
        for f in files:
            keep = f["index"] in want or f["progress"] >= 0.999
            prio = "1" if keep else "0"
            if (f["priority"] or 0) == int(prio):
                continue                      # 优先级没变就别发请求，1122 个文件能省一半
            try:
                self.call("/api/v2/torrents/filePrio",
                          {"hash": hash_, "id": str(f["index"]), "priority": prio})
            except Exception:
                ok = False
        self.resume(hash_)
        return ok

    def fetch_metadata(self, source):
        """即时获取磁力/种子的元数据（qB 5.2+ 的 fetchMetadata，不加入下载队列）。

        返回 (name, files, infohash)，其中 files=[{index,name,size}]。
        失败或元数据未就绪时返回 (None, [], None)。
        """
        try:
            raw = self.call("/api/v2/torrents/fetchMetadata", {"source": source})
        except Exception:
            return None, [], None
        if not raw:
            return None, [], None
        try:
            d = json.loads(raw)
        except ValueError:
            return None, [], None
        info = d.get("info") or {}
        name = info.get("name") or ""
        files = []
        fl = info.get("files") or []
        if fl:
            # 多文件种子
            for i, f in enumerate(fl):
                files.append({
                    "index": i,
                    "name": f.get("path") or "",
                    "size": f.get("length") or 0,
                })
        elif info.get("length"):
            # 单文件种子
            files.append({
                "index": 0,
                "name": name,
                "size": info.get("length") or 0,
            })
        ih = d.get("infohash_v1") or d.get("hash") or ""
        return name, files, ih

    _SUBNAMES_CACHE = {}  # hash -> (ts, list[str])

    @classmethod
    def _qb_job_sub_names(cls, h_hex, content_path, save_path):
        """缓存种子根目录下的前若干子目录名（如 ['水果派270-279']），供搜片页精准匹配合集包。"""
        key = str(h_hex or "").strip().lower()
        if not key:
            return []
        now = time.time()
        hit = cls._SUBNAMES_CACHE.get(key)
        if hit and now - hit[0] < 600.0:
            return hit[1]
        subs = []
        root = content_path if (content_path and os.path.isdir(content_path)) else save_path
        if root and os.path.isdir(root):
            try:
                for nm in sorted(os.listdir(root)):
                    if nm.startswith("."):
                        continue
                    p = os.path.join(root, nm)
                    if os.path.isdir(p):
                        subs.append(nm)
                        if len(subs) < 8:
                            # 向下再看一层（处理 /vault/<hash>/水果派/水果派270-279/ 这种两层结构）
                            try:
                                for sub2 in sorted(os.listdir(p)):
                                    if not sub2.startswith(".") and os.path.isdir(os.path.join(p, sub2)):
                                        subs.append(sub2)
                                        if len(subs) >= 12:
                                            break
                            except OSError:
                                pass
                    if len(subs) >= 12:
                        break
            except OSError:
                pass
        uniq = list(dict.fromkeys(subs))[:12]
        if len(cls._SUBNAMES_CACHE) > 500:
            cls._SUBNAMES_CACHE.clear()
        cls._SUBNAMES_CACHE[key] = (now, uniq)
        return uniq

    def jobs(self):
        raw = self.call("/api/v2/torrents/info?sort=added_on&reverse=true")
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            items = []
        self._last_jobs_raw_total = len(items) if isinstance(items, list) else 0
        out = []
        for t in items:
            tags = [x.strip() for x in (t.get("tags") or "").split(",")]
            # 刷流种（tag=brush）不是影视资源：它们落在 <盘>/brush，永不入库，
            # 也不该出现在这里 —— 同时刷几十个会把任务列表刷满。
            if "brush" in tags or "preview" in tags:
                # brush = 刷流种（落在 <盘>/brush）；preview = 图片预览临时种
                # （落在 temp_dl/preview，下完即删）。两者都不是影视资源。
                continue
            # 来源：finder 自己加的种子带 finder 标签，其余一律视为外部来源
            # （用户手动下载 / 直接在 qB WebUI 里加的）。
            # 外部来源的种子 finder 同样会扫到并入库，只是显示上区分一下。
            src = "finder" if "finder" in tags else "external"
            save_path = t.get("save_path") or ""
            # 落点分类：finder 自己的 5 个粗类，或 19 个细分分类
            # （日番 / 国漫 / 华语电影 / Album …）。qB 的 category 字段在外部下载时
            # 可能是空的（它的下载器配置关了自动分类），所以以 save_path 反查为主。
            cat_key = organizer.cat_of_path(save_path) or (t.get("category") or "")
            h_hex = t.get("hash", "")
            cp_str = t.get("content_path", "")
            sz_raw = int(t.get("size") or t.get("total_size") or 0)
            out.append({
                "hash": h_hex,
                "name": t.get("name", ""),
                "content_path": cp_str,
                "source": src,
                "category": t.get("category") or "",
                "cat_key": cat_key,
                "kind": organizer.cat_kind(cat_key) or "",
                "save_path": save_path,
                "state": QB_STATES.get(t.get("state", ""), t.get("state", "")),
                "raw_state": t.get("state", ""),
                "paused": t.get("state", "") in ("pausedDL", "pausedUP",
                                                 "stoppedDL", "stoppedUP"),
                "progress": round((t.get("progress") or 0) * 100, 1),
                "size": human_size(sz_raw),
                "size_bytes": sz_raw,
                "sub_names": self._qb_job_sub_names(h_hex, cp_str, save_path),
                "dlspeed": human_size(t.get("dlspeed") or 0) + "/s",
                "seeders": t.get("num_seeds") or 0,
                "eta": t.get("eta"),
                "done": t.get("progress", 0) >= 1,
            })
        return out

    def one(self, hash_):
        """单个种子的实时状态（集管理面板头部用）。qB 不可达返回 {}。

        走 torrents/info?hashes= 只取一条，比拉全量列表轻——面板每 2~3 秒轮询
        一次，全量列表（38 个种子）不值得每次都解析一遍。
        """
        if not hash_:
            return {}
        raw = self.call("/api/v2/torrents/info?hashes=" + str(hash_))
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            items = []
        if not items:
            return {}
        t = items[0]
        st = t.get("state", "")
        return {
            "hash": t.get("hash", ""),
            "state": QB_STATES.get(st, st),
            "raw_state": st,
            "paused": st in ("pausedDL", "pausedUP", "stoppedDL", "stoppedUP"),
            "progress": round((t.get("progress") or 0) * 100, 1),
            "size": t.get("size") or 0,
            "size_text": human_size(t.get("size") or 0),
            "done_text": human_size(max(0, (t.get("size") or 0) - (t.get("amount_left") or 0))),
            "left": t.get("amount_left") or 0,
            "left_text": human_size(t.get("amount_left") or 0),
            "dlspeed": human_size(t.get("dlspeed") or 0) + "/s",
            "eta": t.get("eta"),
            "seeders": t.get("num_seeds") or 0,
            "done": (t.get("progress") or 0) >= 1,
        }

    def pause(self, hashes):
        """暂停种子。hashes 为 hash 或 | 分隔的多个。qB 5.x 用 stop，旧版用 pause。"""
        try:
            self.call("/api/v2/torrents/stop", {"hashes": hashes})
            return True
        except Exception:
            return False

    def resume(self, hashes):
        """恢复种子。qB 5.x 用 start，旧版用 resume。"""
        try:
            self.call("/api/v2/torrents/start", {"hashes": hashes})
            return True
        except Exception:
            return False

    def torrent_index(self):

        """一次取全部种子，建「条目名 → hash」索引（入库器关联种子用）。

        键同时取 content_path 的 basename 与 name：多文件种子的 content_path 就是
        /data/downloads/<分类>/<条目>，与入库器看到的条目名逐字符相同；单文件种子
        content_path 是文件本身，basename 也相同。因此精确 dict 命中即可，
        不需要任何归一化。qB 不可达时抛异常，由调用方决定降级还是报错。
        """
        raw = self.call("/api/v2/torrents/info")
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            items = []
        idx = {}
        for t in items:
            h = t.get("hash") or t.get("infohash_v1") or ""
            if not h:
                continue
            for k in (os.path.basename(t.get("content_path") or ""), t.get("name") or ""):
                if k:
                    idx.setdefault(k, h)   # 同名撞车时保留先出现的
        return idx

    def entry_progress(self):
        """条目名 → 下载进度（0~1），入库器判断「这条到底下完没有」用。

        为什么必须问 qB 而不是看文件：qB 会**预分配**，1385 集的合集包一进队列，
        每个文件在盘上就已经是完整尺寸（内容大部分是零），大小判断永远骗人；
        `.!qB` 后缀也只在开了「临时目录」时才出现。进度只有 qB 自己知道。
        """
        raw = self.call("/api/v2/torrents/info")
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            items = []
        out = {}
        for t in items:
            p = t.get("progress")
            if p is None:
                continue
            for k in (os.path.basename(t.get("content_path") or ""), t.get("name") or ""):
                if k:
                    out.setdefault(k, float(p))
        return out

    def all_hashes(self):
        """当前 qB 里所有种子的 hash 集合（校验「到底加进去没有」用）。"""
        raw = self.call("/api/v2/torrents/info?filter=all")
        items = json.loads(raw or "[]")
        return {t.get("hash") or t.get("infohash_v1") or "" for t in items} - {""}

    def has_torrent(self, hash_):
        """按 hash 精确查种子是否存在。比拉全量列表轻，磁力添加后就靠它确认。"""
        raw = self.call(f"/api/v2/torrents/info?hashes={hash_}")
        return bool(json.loads(raw or "[]"))

    def resolve_hash(self, name):
        """按条目名精确找种子 hash；找不到返回空串，qB 不可用则抛异常。"""
        if not name:
            return ""
        return self.torrent_index().get(os.path.basename(name), "") or ""

    def delete_hashes(self, hashes, delete_files=True):
        """按 hash 批量删除种子。hashes 为 list 或 | 分隔字符串。

        HTTP 200 即视为成功——qB 对不存在的 hash 也返回 200，这正好覆盖
        「种子早被手动删掉」的情况。
        """
        if not hashes:
            return True
        h = hashes if isinstance(hashes, str) else "|".join(dict.fromkeys(hashes))
        if not h:
            return True
        self.call("/api/v2/torrents/delete",
                  {"hashes": h, "deleteFiles": "true" if delete_files else "false"},
                  retry=False)   # 见 call() 的说明：删除不能靠「重发一次」兜底
        return True

    def delete_by_hash(self, hashes, delete_files=True):
        """按 hash 删除种子（失败返回 False 不抛异常）。"""
        try:
            return self.delete_hashes(hashes, delete_files=delete_files)
        except Exception:
            return False


QB_CLIENT = QB()

# 种子守护（tools/seedguard.py）：种子仓库 / 入库保留原名硬链 / 体检补链。
# 它自己不发 qB 请求，全部走这里注入的客户端（登录与重试只此一份）。
seedguard.configure(QB_CLIENT)
# 入库成功后按**原名**再硬链一份到 downloads/.seed/<hash>/ —— 这样 organizer
# 改名之后，qB 仍能按发布名对上文件（改名脱钩是 2026-11-25 那批 0% 的根因）。
organizer.set_seed_keeper(seedguard.keep_originals)
# 入库改名之后，qB 按发布原名找文件必然找不到 —— 入库完成时立刻对齐一次
organizer.set_seed_aligner(seedguard.align_after_organize)
# 体检要的文件清单跟对账用的是同一份（20 秒缓存），别让每个种子被问三遍。
# 用 lambda 延迟到真要的时候再解析：_qb_files_cached 定义在文件后半段。
seedguard.set_files_provider(lambda h: _qb_files_cached(h))


def _bank_drop(hashes):
    """删种子的地方顺手清掉仓库里那份备份（tools/seedguard.py:bank_drop）。

    ★ 只挂「我们自己主动删」的路径：三项删除 / 批量删除 / 回收 / 外部删除同步 /
      torrent_drop。仓库存在的意义是「qB 意外没了还能重加」，我们亲手删掉的种
      不该靠它再冒出来 —— 以前不删，检查页就会开一行「种子丢了 · 重加」，
      等于刚删完就劝你重下（2026-11-25 用户发现）。
    清理失败不影响删除本身：qB 那边已经删了，仓库多留一份最多是多一行噪音。
    """
    if not hashes:
        return 0
    seq = hashes if isinstance(hashes, (list, tuple, set)) else [hashes]
    try:
        n = seedguard.bank_drop_many(list(seq))
    except Exception as exc:                      # noqa: BLE001
        print(f"[find-helper] 清理种子仓库备份失败：{type(exc).__name__}: {exc}",
              flush=True)
        return 0
    if n:
        print(f"[find-helper] 顺手清掉种子仓库里的 {n} 份备份", flush=True)
    return n


# ---------------------------------------------------------------- 集管理（合集内选集）
# 用户诉求：「下载了一部分，后面想看的再补；不想要的那一集单独删掉，绝不能连累
# 整个合集」。这条链的数据来源分工很明确：
#   · qB `torrents/files` 是**权威**：种子内到底有哪些文件、哪些勾了下载、
#     哪些下完了（progress）；
#   · organized.json 只回答「哪些已经在媒体库里」（files[].from/to）以及
#     「哪些是用户主动摘掉的」（dropped）。
# 两边按 **basename** 对齐 —— 记录的 from 一直存 basename（见 _topup_entry），
# qB 的 name 是种子内相对路径，可能带子目录，所以只取最后一段比。
_EP_JUNK_NUM = {2160, 1080, 720, 576, 480, 360, 264, 265}

# 集管理面板每 2.5 秒轮询一次 /api/eps，里面要给每个文件判「在不在媒体库」。
# 471 个文件的合集在 Windows bind mount 上逐个 os.path.exists 要 1.2 秒，轮询根本
# 跟不上；这里缓存 20 秒（入库器 30 秒才扫一轮，肉眼无差）。★ 移出/收回/改优先级
# 这三个接口必须 paths_changed()，否则用户点了「移出」，面板还能显示 20 秒「库内」。
_EXIST_CACHE = {}
_EXIST_TTL = 20.0


def _exists_cached(p):
    if not p:
        return False
    now = time.time()
    hit = _EXIST_CACHE.get(p)
    if hit and now - hit[0] < _EXIST_TTL:
        return hit[1]
    try:
        ok = os.path.exists(p)
    except OSError:
        ok = False
    if len(_EXIST_CACHE) > 20000:
        _EXIST_CACHE.clear()      # 只清自己这张表，别把整树索引也带着作废
    _EXIST_CACHE[p] = (now, ok)
    return ok


def paths_changed():
    """盘上文件刚被删/链/搬过：所有「在不在」的缓存一起作废。

    以前每个写接口各自 `_EXIST_CACHE.clear()`，加了整树索引和预览缓存之后
    很容易漏掉一个（漏掉的表现是「删完片，面板还挂着 20 秒的旧条目」）。
    现在只留这一个入口。
    """
    _EXIST_CACHE.clear()
    disk_set_drop()
    _jf_lib_invalidate()
    _BADFILES.update({"at": 0.0, "val": None})


def _ep_of_name(name):
    """从种子内文件名取 (集号, 季号)。取不到返回 (None, None)。

    复用 organizer.parse_episode（与入库同一套正则），不另写一份 —— 两套
    解析器给出的集号不一致，是「面板显示第 5 集、库里是第 6 集」这类问题的源头。
    """
    try:
        d = organizer.parse_episode(os.path.basename(str(name or ""))) or {}
        ep = d.get("ep_start")
        if ep and ep not in _EP_JUNK_NUM and not (1900 <= ep <= 2100):
            return int(ep), d.get("season")
    except Exception:   # noqa: BLE001  解析失败不影响面板可用
        pass
    return None, None


def eps_payload(src):
    """一条入库记录 + 它的 qB 种子 → 全集清单。集管理面板的唯一数据源。"""
    rec = organizer.get_entry(src)
    if not isinstance(rec, dict) or not rec:
        # not_found 是给 HTTP 层看的：这一条确实没了，应该回 404 而不是 200，
        # 否则浏览器面板/监控都分不出「查到了」和「查不到」。
        return {"ok": False, "not_found": True,
                "error": "找不到这条入库记录（可能已被删除）"}
    # ★ 2026-11-21（第 78 轮）：`hash` 是数字时 `.lower()` 直接抛 AttributeError，
    #   整个集管理面板 500（第 77 轮修的是 files 形状，这里是记录里的标量）。
    hash_ = str(rec.get("hash") or "").strip().lower()
    lib = {}                              # 下载侧 basename → 媒体库路径
    for f in (rec.get("files") or []):
        if not isinstance(f, dict):
            continue
        b = os.path.basename(str(f.get("from") or ""))
        if b:
            lib[b] = str(f.get("to") or "")
    _dr = rec.get("dropped")
    dropped = {os.path.basename(str(d)) for d in _dr} if isinstance(_dr, (list, tuple, set)) else set()

    qb_files, qb_err = [], ""
    if hash_:
        try:
            qb_files = QB_CLIENT.files(hash_)
        except Exception as exc:  # noqa: BLE001  qB 挂了也要能看记录
            qb_err = f"{type(exc).__name__}: {exc}"

    rows = []
    if qb_files:
        for f in qb_files:
            b = os.path.basename(f["name"])
            to = lib.get(b) or ""
            ep, season = _ep_of_name(f["name"])
            rows.append({
                "index": f["index"], "name": f["name"], "size": f["size"],
                "priority": f["priority"], "progress": round(f["progress"], 4),
                "ep": ep, "season": season,
                "lib": to, "in_lib": _exists_cached(to),
                "dropped": b in dropped,
            })
    else:
        # qB 里没有这个种子了（被删 / qB 不可达）：只能按记录列已入库的部分
        for b, to in lib.items():
            ep, season = _ep_of_name(b)
            rows.append({
                "index": None, "name": b, "size": 0, "priority": 1,
                "progress": 1.0 if to and os.path.exists(to) else 0,
                "ep": ep, "season": season,
                "lib": to, "in_lib": _exists_cached(to),
                "dropped": b in dropped,
            })
    rows.sort(key=lambda r: (r["ep"] is None, r["ep"] or 0, r["name"]))
    # ★ 2026-11-21（第 55 轮）：`one()` 是**第二次**问 qB。文件列表已经拿到手了，
    #   这一趟要是失败（qB 在两次调用之间被重启/种子刚被删/连接被掐），旧代码让异常
    #   直接穿出去 → 整个集管理面板 500，用户连「已入库哪几集」都看不到。
    #   已经拿到的信息一个字都不能丢：降级成空 torrent + 一行原因。
    torrent, torrent_err = {}, ""
    if qb_files and hash_:
        try:
            torrent = QB_CLIENT.one(hash_) or {}
        except Exception as exc:  # noqa: BLE001  qB 二次查询失败不许连累面板
            torrent_err = f"{type(exc).__name__}: {exc}"
            print(f"[find-helper] 集管理：文件列表拿到了但种子信息取不到（{torrent_err}），按文件列表照常显示",
                  flush=True)
    # 想要的那部分进度：qB 的种子级 progress 把「没勾的文件」也算进分母，用户只
    # 选 197 里的 50 集时它永远显示 25%，看着像没动。这里按**勾选的文件**单独算
    # 一份，面板头部和「下载进度」卡片都用它。
    want = [r for r in rows if r["priority"] > 0]
    want_size = sum(r["size"] for r in want) or 0
    want_got = sum(r["size"] * r["progress"] for r in want)
    want_done = sum(1 for r in want if r["progress"] >= 0.999)
    return {
        "ok": True,
        "src": rec.get("src") or src,
        "name": rec.get("src") or os.path.basename(str(src)),
        "hash": hash_, "kind": rec.get("kind") or "",
        "target": rec.get("target") or "",
        "dest": rec.get("dest") or "",
        "qb_ok": bool(qb_files), "qb_error": qb_err,
        "torrent": torrent, "torrent_error": torrent_err,
        "files": rows,
        "stats": {
            "total": len(rows),
            "in_lib": sum(1 for r in rows if r["in_lib"]),
            "done": sum(1 for r in rows if r["priority"] > 0 and r["progress"] >= 0.999),
            "want": len(want),
            "want_done": want_done,
            "want_left": len(want) - want_done,
            "want_pct": (round(want_got / want_size * 100, 1) if want_size
                         else (100.0 if want and want_done == len(want) else 0.0)),
            "untouched": sum(1 for r in rows if r["priority"] <= 0
                             and r["progress"] < 0.999),
            "dropped": sum(1 for r in rows if r["dropped"]),
        },
    }


_TOPUP_CACHE = {}          # hash → (取数时刻, stat)
_TOPUP_TTL = 6.0


def _topup_stat(hash_):
    """已入库种子的「补集进度」：只统计 priority>0 的文件。

    /api/jobs 每秒被拉一次，不能每次都解析 torrents/files（一个 197 文件的合集
    就是 197 条记录），缓存 6 秒足够——肉眼看不出来，qB 压力降一个量级。
    异常时返回上一次的缓存值（没有就空），绝不让「补集卡片」因为一次抖动消失。
    """
    if not hash_:
        return {}
    hit = _TOPUP_CACHE.get(hash_)
    if hit and time.time() - hit[0] < _TOPUP_TTL:
        return hit[1]
    try:
        fs = QB_CLIENT.files(hash_)
    except Exception:  # noqa: BLE001
        return hit[1] if hit else {}
    want = [f for f in fs if (f.get("priority") or 0) > 0]
    size = sum(f.get("size") or 0 for f in want)
    got = sum((f.get("size") or 0) * (f.get("progress") or 0) for f in want)
    stat = {
        "want": len(want),
        "want_done": sum(1 for f in want if (f.get("progress") or 0) >= 0.999),
        "total": len(fs),
        "want_pct": round(got / size * 100, 1) if size else 0.0,
    }
    _TOPUP_CACHE[hash_] = (time.time(), stat)
    if len(_TOPUP_CACHE) > 200:      # 种子删掉后 hash 不会再出现，顺手清老的
        now = time.time()
        # ★ 必须 list() 快照：/api/jobs 每秒被多个标签页并发调用，边遍历
        #   items() 边被别的线程插入会让 dict 扩容 → RuntimeError，而它是从
        #   /api/jobs 的 except 冒出去的，结果就是「任务列表一片空白」。
        for k in [k for k, v in list(_TOPUP_CACHE.items()) if now - v[0] > 3600]:
            _TOPUP_CACHE.pop(k, None)
    return stat


# ---------------------------------------------------------------- HTTP
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".ico": "image/x-icon"}

# 网页图标：深色圆角块 + 蓝色放大镜 + 镜片内黄色闪电（「找得快 / 磁力链」的语义）。
# index.html 里内嵌了同一张的 data URI；这条 /favicon.ico 路由给书签等场景用。
_FAV_SVG = ("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'>"
            "<rect width='64' height='64' rx='14' fill='#151b26'/>"
            "<circle cx='27' cy='27' r='13' fill='none' stroke='#58a6ff' stroke-width='5'/>"
            "<line x1='37.5' y1='37.5' x2='51' y2='51' stroke='#58a6ff' "
            "stroke-width='6' stroke-linecap='round'/>"
            "<path d='M30 19 L21 30 h5.5 l-2.5 10 9.5 -12.5 h-5.5 l4 -8.5 z' fill='#ffd33d'/>"
            "</svg>")


# ---------------------------------------------------------------- PWA
# 手机「添加到主屏幕」需要两样 SVG 给不了的东西：PNG 图标（iOS 明确不认 SVG）
# 和一份 manifest。这里现场画 PNG —— 不引入 Pillow，也不往仓库塞二进制：
# 想改颜色只要改下面三个常量。
#
# 几何直接照抄 _FAV_SVG 的 64×64 坐标（圆角块 / 放大镜 / 闪电），所以标签页图标、
# 主屏图标、App 图标是同一个东西，用户不会觉得是两套设计。
_PWA_NAME = "Cinema Hub · 影视助手"
_PWA_SHORT_NAME = "影视助手"
_PWA_BG = (21, 27, 38)        # #151b26（_FAV_SVG 的 rect）
_PWA_BLUE = (88, 166, 255)    # #58a6ff（放大镜）
_PWA_YELLOW = (255, 211, 61)  # #ffd33d（闪电）
# 闪电多边形，与 _FAV_SVG 的 path 逐点对应：
#   M30 19 L21 30 h5.5 l-2.5 10 9.5 -12.5 h-5.5 l4 -8.5 z
_PWA_BOLT = ((30.0, 19.0), (21.0, 30.0), (26.5, 30.0), (24.0, 40.0),
             (33.5, 27.5), (28.0, 27.5), (32.0, 19.0))
_ICON_CACHE = {}


def _sdf_rbox(px, py, hw, hh, r):
    """圆角矩形有符号距离场（内负外正），给圆角边做抗锯齿。"""
    dx = abs(px) - (hw - r)
    dy = abs(py) - (hh - r)
    ox = dx if dx > 0 else 0.0
    oy = dy if dy > 0 else 0.0
    inner = dx if dx > dy else dy
    return math.hypot(ox, oy) + (inner if inner < 0 else 0.0) - r


def _sdf_seg(px, py, ax, ay, bx, by):
    """点到线段距离（放大镜手柄）。端点是球心，天然等于 round linecap。"""
    vx, vy = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    d2 = vx * vx + vy * vy
    t = 0.0
    if d2 > 0:
        t = (wx * vx + wy * vy) / d2
        t = 0.0 if t < 0 else (1.0 if t > 1 else t)
    return math.hypot(wx - vx * t, wy - vy * t)


def _in_poly(x, y, pts):
    """射线法：点是否在多边形内（闪电）。"""
    inside = False
    j = len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if (yi > y) != (yj > y):
            if x < (xj - xi) * (y - yi) / (yj - yi) + xi:
                inside = not inside
        j = i
    return inside


def _icon_rgba(size, maskable=False):
    """画一张 size×size 的 RGBA 像素表。

    maskable 是 Android 的「自适应图标」：系统按自己的形状裁剪（圆形 / 方圆形 /
    水滴形…），所以背景必须铺满整块、内容缩进 80% 安全区 —— 否则圆角一裁就切到
    放大镜。普通图标自己画圆角，iOS 会原样显示，不做二次裁剪。
    """
    scale = 0.8 if maskable else 1.0
    u = 64.0 / size                # 一个输出像素在逻辑坐标里的边长
    out = bytearray(size * size * 4)
    hypot = math.hypot
    for y in range(size):
        gy = (y + 0.5) * u
        for x in range(size):
            gx = (x + 0.5) * u
            # maskable：把内容坐标往中心收 20%
            cx = (gx - 32.0) * scale + 32.0
            cy = (gy - 32.0) * scale + 32.0

            if maskable:
                a = 1.0
            else:
                a = 0.5 - _sdf_rbox(gx - 32.0, gy - 32.0, 32.0, 32.0, 14.0) / u
                a = 0.0 if a < 0 else (1.0 if a > 1 else a)
            r, g, b = float(_PWA_BG[0]), float(_PWA_BG[1]), float(_PWA_BG[2])

            # 放大镜：圆环（r=13、线宽 5）+ 手柄（37.5,37.5 → 51,51、线宽 6）
            ring = 0.5 - (abs(hypot(cx - 27.0, cy - 27.0) - 13.0) - 2.5) / u
            ring = 0.0 if ring < 0 else (1.0 if ring > 1 else ring)
            stick = 0.5 - (_sdf_seg(cx, cy, 37.5, 37.5, 51.0, 51.0) - 3.0) / u
            stick = 0.0 if stick < 0 else (1.0 if stick > 1 else stick)
            ca = ring if ring > stick else stick
            if ca > 0:
                r += (_PWA_BLUE[0] - r) * ca
                g += (_PWA_BLUE[1] - g) * ca
                b += (_PWA_BLUE[2] - b) * ca
                a += ca * (1.0 - a)

            # 闪电：面积只有几千像素，2×2 超采样足够（再多肉眼也分不出）
            if 20.5 <= cx <= 34.0 and 18.5 <= cy <= 40.5:
                q = u * 0.25
                hit = 0
                if _in_poly(cx - q, cy - q, _PWA_BOLT):
                    hit += 1
                if _in_poly(cx + q, cy - q, _PWA_BOLT):
                    hit += 1
                if _in_poly(cx - q, cy + q, _PWA_BOLT):
                    hit += 1
                if _in_poly(cx + q, cy + q, _PWA_BOLT):
                    hit += 1
                if hit:
                    ca = hit * 0.25
                    r += (_PWA_YELLOW[0] - r) * ca
                    g += (_PWA_YELLOW[1] - g) * ca
                    b += (_PWA_YELLOW[2] - b) * ca
                    a += ca * (1.0 - a)

            i = (y * size + x) * 4
            out[i] = int(r + 0.5)
            out[i + 1] = int(g + 0.5)
            out[i + 2] = int(b + 0.5)
            out[i + 3] = int(a * 255.0 + 0.5)
    return bytes(out)


def _png_chunk(tag, data):
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def icon_png(size, maskable=False):
    """PNG 字节，带内存缓存。

    ★ 512 那张首算要 2~4 秒（纯 Python 逐像素），所以必须缓存：手机安装时会连着
      请求 192 + 512 + maskable 三张，不缓存就是十几秒白屏。
    """
    key = (int(size), bool(maskable))
    hit = _ICON_CACHE.get(key)
    if hit is not None:
        return hit
    w = h = int(size)
    px = _icon_rgba(w, maskable)
    raw = b"".join(b"\x00" + px[y * w * 4:(y + 1) * w * 4] for y in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    data = (b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", ihdr)
            + _png_chunk(b"IDAT", zlib.compress(raw, 6))
            + _png_chunk(b"IEND", b""))
    _ICON_CACHE[key] = data
    return data


def manifest_json():
    """PWA manifest。

    start_url 带 ?src=pwa：页面不读它，但「有多少次是从桌面图标进来的」这条
    信息只有它带得出来（浏览器不会主动告诉我们）。

    ★ 刻意不写 screenshots / related_applications：前者会让安装流程多下几张大图，
      对局域网自用没有任何收益。
    """
    return json.dumps({
        "name": _PWA_NAME,
        "short_name": _PWA_SHORT_NAME,
        "description": "Cinema Hub 影视助手：搜片下载 · 硬链入库 · 边下边播 · PT 自动刷流",
        "lang": "zh-CN",
        "start_url": "/?src=pwa",
        "scope": "/",
        "display": "standalone",
        "orientation": "any",
        "background_color": "#090B10",
        "theme_color": "#090B10",
        "icons": [
            {"src": "/icon-192.png", "sizes": "192x192",
             "type": "image/png", "purpose": "any"},
            {"src": "/icon-512.png", "sizes": "512x512",
             "type": "image/png", "purpose": "any"},
            {"src": "/icon-maskable-512.png", "sizes": "512x512",
             "type": "image/png", "purpose": "maskable"},
        ],
        # Android 长按图标弹出的快捷方式（iOS 不支持，写了也无害）
        "shortcuts": [
            {"name": "发现", "short_name": "发现", "url": "/#/discover"},
            {"name": "片库", "short_name": "片库", "url": "/#/library"},
            {"name": "搜片", "short_name": "搜片", "url": "/#/search"},
        ],
    }, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- 下载进度快照
#
# ★ 前端每 3 秒轮询 /api/jobs，这里每次都要打 qB 拉全量种子列表（163KB JSON）
#   再按「已入库/刷流/上传中」过滤一遍。qB 本身只要 15~30ms，但每个打开的标签
#   （手机 + 电视 + 电脑）各算一遍没有意义，缓存 2 秒能把峰值打散。
# ★ 写操作（加种/暂停/删除/改分类）之后必须主动失效，否则用户点完要等 2 秒才
#   在面板上看到结果 —— 那 2 秒正是「到底点没点上」的焦虑期。见 do_POST 里的
#   jobs_invalidate()。
_JOBS_CACHE = {"at": 0.0, "data": None}
_JOBS_TTL = 2.0
# 面板只列前 30 条（几十个做种中的会把真正在下的挤掉）；总数单独记一份，
# 前端据此提示「还有 N 个没显示，去 qB 网页版看全部」。
_JOBS_TOTAL = {"n": 0}
_JOBS_LOCK = threading.Lock()


def jobs_invalidate():
    with _JOBS_LOCK:
        _JOBS_CACHE["data"] = None
    with _SUB_QB_LOCK:
        _SUB_QB_CACHE["ts"] = 0.0
    _sub_qb_refresh_async()
    with _SUB_LOCAL_LOCK:
        _SUB_LOCAL_CACHE["ts"] = 0.0
    _sub_local_refresh_async()


def jobs_payload():
    """「下载进度」面板的数据：qB 里还没入库的种子 + 正在补集的种子。"""
    now = time.time()
    with _JOBS_LOCK:
        cached = _JOBS_CACHE["data"]
        if cached is not None and now - _JOBS_CACHE["at"] < _JOBS_TTL:
            return cached
    jobs = QB_CLIENT.jobs()
    # 界面「qB 里共 N 个」要的是真实总数（含刷流种）。直接复用刚才 QB_CLIENT.jobs()
    # 拉回的原始列表长度，避免同一请求里重复再打一次全量 /api/v2/torrents/info。
    raw_tot = getattr(QB_CLIENT, "_last_jobs_raw_total", None)
    if isinstance(raw_tot, int) and raw_tot >= len(jobs or []):
        _JOBS_TOTAL["qb"] = raw_tot
    elif _TOR_LIST.get("qbtotal") and time.time() - float(_TOR_LIST.get("at") or 0) < _TOR_TTL + 3:
        _JOBS_TOTAL["qb"] = int(_TOR_LIST["qbtotal"])
    else:
        _JOBS_TOTAL["qb"] = len(jobs or [])
    # ★ 已入库的种子正常不该出现在「下载进度」里：几十个做种中的种子
    #   会把真正在下的挤掉（以前列表只留 30 条）。
    # ★ 但**补集是例外**：用户在一个已入库的合集里又勾了几集，qB 正在
    #   下，界面必须看得见——以前这里按 hash 一刀切过滤，结果「点了
    #   下载、qB 明明在下、影视助手一片空白」。所以：
    #     已入库 且 状态是「上传/做种」→ 隐藏（只是挂着做种）
    #     已入库 且 还在干活（下载/校验/暂停）→ 留，打 topup 标记，
    #       带 src 让卡片上的「⧉ 集」直接打开集管理面板
    org = organizer.organized_hash_map()
    blocked = organizer.hidden_names()
    out = []
    for j in jobs:
        h = (j.get("hash") or "").lower()
        name = j.get("name") or ""
        cp = os.path.basename(j.get("content_path") or "")
        is_upload = (j.get("raw_state") or "") in QB_UPLOAD_STATES
        known = h in org or name in blocked or cp in blocked
        if known:
            if is_upload:
                # 已入库 且 做种中 → 隐藏（只是挂着做种，不是真正在下载）
                continue
            j["topup"] = True
            j["src"] = org.get(h) or cp or name
            j.update(_topup_stat(h))
        elif is_upload:
            # 未入库 但 100% 完成且做种中 → 也隐藏。用户手动在 qB 添加的种子
            # 下完后就是 stalledUP/uploading，永远挂在「下载与传输中」没有
            # 意义——它们不会被入库，也没有进度变化要追踪。
            continue
        out.append(j)
    # 排序：真正正在下载中的任务永远置顶（按下载速度/进度），其次排队中、其次暂停/其他；
    # 上限从 30 提到 200，避免批量推送超过 30 个时把正在高速下载的老任务截断藏掉。
    _ACTIVE_DL = {"downloading", "forcedDL", "metaDL", "checkingDL", "allocating", "moving"}
    _QUEUED_DL = {"queuedDL", "stalledDL"}
    def _parse_spd(val):
        if isinstance(val, (int, float)):
            return float(val)
        s = str(val or "").strip().upper()
        m = re.match(r"^([\d.]+)\s*([KMG]?B)/S$", s)
        if not m:
            return 0.0
        num = float(m.group(1))
        unit = m.group(2)
        mult = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3}.get(unit, 1)
        return num * mult
    def _job_rank(j):
        st = j.get("raw_state") or ""
        spd = _parse_spd(j.get("dlspeed"))
        try:
            prog = float(j.get("progress") or 0)
        except (TypeError, ValueError):
            prog = 0.0
        if st in _ACTIVE_DL or spd > 0:
            return (0, -spd, -prog)
        if st in _QUEUED_DL:
            return (1, -prog, 0.0)
        return (2, -prog, 0.0)
    out.sort(key=_job_rank)
    data = out[:200]
    _JOBS_TOTAL["n"] = len(out)
    with _JOBS_LOCK:
        _JOBS_CACHE["data"] = data
        _JOBS_CACHE["at"] = time.time()
    return data


_TOR_LIST = {"at": 0.0, "data": None}
_TOR_TTL = 3.0


def torrents_payload():
    """qB 里的全部种子（给「重下 / 换下载目录」那个下拉用）。

    ★ 为什么不复用 /api/jobs：那个面板会**故意藏掉**已入库且正在做种的种子
      （几十个做种会把真正在下的挤出去）。而「换目录重下」恰恰要能挑到那些
      已经做完、正在做种的包，所以这里给一份不筛的全量，只挑必要字段。
    """
    now = time.time()
    if _TOR_LIST["data"] is not None and now - _TOR_LIST["at"] < _TOR_TTL:
        return _TOR_LIST["data"]
    out = []
    raw = QB_CLIENT.jobs() or []
    for j in raw:
        out.append({
            "hash": j.get("hash") or "",
            "name": j.get("name") or "",
            "state": j.get("state") or "",
            "raw_state": j.get("raw_state") or "",
            "progress": j.get("progress") or 0,
            "size": j.get("size") or 0,
            "save_path": j.get("save_path") or "",
            "content_path": j.get("content_path") or "",
            "cat_key": j.get("cat_key") or "",
            "source": j.get("source") or "",
        })
    out.sort(key=lambda x: (x["name"] or "").lower())
    # qB 真实总数（含刷流种）：界面上那个「共 N 个」必须能和 qB 网页对上，
    # 否则用户会以为漏了种子（第 56 轮实测：面板 19、qB 20，差的那 1 个是刷流种）。
    # ★ 不能用 len(jobs)：jobs() 会滤掉刷流种（tag=brush），算出来的「总数」比 qB
    #   网页少几个，正好失去解释力。qB 自己给的 sync/maindata 是全量，走它。
    try:
        _raw_all = QB_CLIENT.call("/api/v2/torrents/info")
        _data_all = json.loads(_raw_all) if isinstance(_raw_all, str) else (_raw_all or [])
        _TOR_LIST["qbtotal"] = (len(_data_all) if isinstance(_data_all, list) and _data_all
                                else len(raw))
    except Exception:
        _TOR_LIST["qbtotal"] = len(raw)
    _TOR_LIST["data"] = out
    _TOR_LIST["at"] = now
    return out


def _human_err(exc):
    """底层异常 → (HTTP 码, 给用户看的一句话)。

    ★ 为什么不在每个接口里各写一遍：`URLError: <urlopen error [WinError 10061]
      由于目标计算机积极拒绝…>` 这种原文既看不懂，也把容器内部结构（Windows
      错误码、URL、端口）泄露给浏览器。用户真正要做的事只有一件 ——
      「看看 qB / Prowlarr / Jellyfin 还在不在」，那就把这句话告诉他。
      真排查用的堆栈仍然打在容器日志里（见 Handler._err）。
    """
    if isinstance(exc, (urllib.error.URLError, ConnectionError,
                        TimeoutError, socket.timeout)):
        return 503, "外部服务连不上（qBittorrent / Prowlarr / Jellyfin 之一），请确认它们还在运行"
    if isinstance(exc, ValueError) and "Expecting value" in str(exc):
        return 502, "对方返回的不是 JSON（多半是被代理/登录页拦了）"
    msg = str(exc)
    if "未配置" in msg or "没有配置" in msg:
        return 503, msg
    return 500, "%s: %s" % (type(exc).__name__, msg)


# ---------------------------------------------------------------- 后台任务
# 为什么要有它：这块盘（Docker Desktop 的 9P 挂载）上一个 `os.remove` 要 50 毫秒、
# 一个 `os.link` 要 29 毫秒。合集包三千多个文件 → 删除三分钟、移动两三分钟。
# 把这种操作放在 HTTP 请求里，浏览器等到 60 秒以上就会判「连接不上服务器」，
# 用户点第二次又发一遍，看起来像卡死。
#
# 所以长任务改成「立刻返回 job id，后台线程干活，前端轮询进度」：
#   POST /api/delete   {"srcs": [...], "async": true}  → {"ok": true, "job": "ab12…"}
#   POST /api/relocate {..., "async": true}            → {"ok": true, "job": "ab12…"}
#   GET  /api/tasks?id=ab12…                           → {state, msg, secs, result, error}
# 不带 async 时行为与以前完全一致（同步返回），测试和老调用方不受影响。
_JOBS = {}
_JOB_LOCK = threading.Lock()
_JOB_KEEP = 600.0            # 结束的任务留 10 分钟给前端取结果


def _job_start(kind, label, fn):
    """新建一个后台任务并立刻开跑，返回 job id。fn(jid) 在后台线程里执行。"""
    jid = "j" + os.urandom(6).hex()
    now = time.time()
    with _JOB_LOCK:
        # ★ 只回收**已结束**的旧任务。还在 running 的不能动：一次长 relocate 可能
        #   十分钟没有新的进度文案（_job_note 才会刷新 at），被清掉之后
        #   _job_finish 找不到记录 → 结果被静默丢弃，前端轮询拿到 404 → 报「失败」。
        for k in [k for k, v in _JOBS.items()
                  if v.get("state") != "running" and now - v["at"] > _JOB_KEEP]:
            _JOBS.pop(k, None)
        _JOBS[jid] = {"id": jid, "kind": kind, "label": label, "state": "running",
                      "msg": "已开始", "t0": now, "at": now,
                      "result": None, "error": None}

    def _run():
        try:
            fn(jid)
        except Exception as exc:            # noqa: BLE001
            _job_finish(jid, None, f"{type(exc).__name__}: {exc}")

    threading.Thread(target=_run, name="job-" + kind + "-" + jid, daemon=True).start()
    return jid


def _job_note(jid, msg):
    with _JOB_LOCK:
        j = _JOBS.get(jid)
        if j and j["state"] == "running":
            j["msg"] = str(msg)[:120]
            j["at"] = time.time()


def _job_finish(jid, result=None, error=None):
    with _JOB_LOCK:
        j = _JOBS.get(jid)
        if not j:
            return
        j["state"] = "error" if error else "done"
        j["error"] = error
        j["result"] = result
        j["at"] = time.time()
        if error:
            j["msg"] = str(error)[:120]


def _job_get(jid):
    with _JOB_LOCK:
        j = _JOBS.get(jid)
        if not j:
            return None
        out = dict(j)
    out["secs"] = round(time.time() - j["t0"], 1)
    return out


def _jobs_recent(n=10):
    with _JOB_LOCK:
        items = sorted(_JOBS.values(), key=lambda x: -x["t0"])[:n]
    return [{"id": j["id"], "kind": j["kind"], "label": j["label"],
             "state": j["state"], "msg": j["msg"],
             "secs": round(time.time() - j["t0"], 1)} for j in items]


def _io_user_wrap(name, fn):
    """给用户动作（删除/移动/整理/还原）打上 I/O 闸门的「让路」标记。

    扫描线程看到这个标记就本轮不算（见 organizer.io_scan）；只记账、不阻塞，
    所以绝不会让用户动作多等一毫秒。
    """
    def _inner(*args, **kwargs):
        with organizer.io_user(name):
            return fn(*args, **kwargs)
    return _inner


_DOCTOR_CACHE = {"at": 0.0, "val": None}
_DOCTOR_TTL = 30.0


def _doctor_report(force=False, deep=False):
    """体检报告的薄包装：30 秒缓存（?force=1 立即重算）。"""
    import time as _t
    if not force and not deep and _DOCTOR_CACHE["val"] and \
            (_t.time() - _DOCTOR_CACHE["at"]) < _DOCTOR_TTL:
        val = dict(_DOCTOR_CACHE["val"])
        val["cached"] = True
        return val
    val = doctor.report(as_json=True, deep=deep)
    if not deep:
        _DOCTOR_CACHE.update(at=_t.time(), val=val)
    return val


_STATE_BK_CACHE = {"at": 0.0, "val": None}
_STATE_BK_TTL = 300.0


def _state_backup_status(force=False):
    """最近几份备份的健康摘要（每个目标看最新 3 份，避免读几十个文件）。

    2026-11-26 那天的教训：备份目录里躺着 3 份，其中一份是写一半的残 JSON，
    而我们当时是手工 `os.listdir` 挑的 —— 挑错一次就是把坏状态装回去。
    """
    import time as _t
    if not force and _STATE_BK_CACHE["val"] and \
            (_t.time() - _STATE_BK_CACHE["at"]) < _STATE_BK_TTL:
        val = dict(_STATE_BK_CACHE["val"])
        val["cached"] = True
        return val
    try:
        import state_restore
    except Exception as exc:                    # noqa: BLE001
        return {"ok": False, "error": "state_restore 不可用：%s" % exc}
    targets = []
    for dest in state_backup.targets_of(""):
        rows = state_restore.list_candidates(dest, limit=3)
        newest = rows[0] if rows else None
        good = next((r for r in rows if r.get("ok")), None)
        targets.append({
            "dir": dest,
            "count": len(state_backup.list_backups(dest)),
            "newest": newest,
            "good": good,
        })
    bad = [t["dir"] for t in targets
           if t["newest"] and not t["newest"].get("ok")]
    none = [t["dir"] for t in targets if not t["newest"]]
    lines = []
    for t in targets:
        if not t["newest"]:
            lines.append("%s：还没有备份" % t["dir"])
        elif t["newest"].get("ok"):
            lines.append("%s：%s（%d 条记录）"
                         % (t["dir"], t["newest"]["name"], t["newest"].get("records") or 0))
        else:
            lines.append("%s：最新那份坏了（%s）"
                         % (t["dir"], t["newest"].get("why") or ""))
    val = {"ok": not bad, "targets": targets, "bad": bad, "empty": none,
           "line": " ｜ ".join(lines), "cached": False, "at": int(_t.time())}
    _STATE_BK_CACHE.update(at=_t.time(), val=val)
    return val


def _storage_gate(responder, paths=()):
    """写操作前置闸门（B7）：目标盘根读不出来就拒绝，不照着错的结论动手。

    为什么放在删除/移动的最前面：盘坏的时候 `os.path.exists` 会安静返回 False，
    于是「库内文件已经不在了」这种判断会指向「删掉记录、清掉种子」这种不可逆动作。
    探的是**盘根**而不是每个文件 —— 盘根都读不出来时，底下的结论全都不可信。
    """
    try:
        roots = set()
        for p in paths:
            ap = p or ""
            try:
                k = organizer.find_key(ap) if ap else None
                if k:
                    ap = k
            except Exception:            # noqa: BLE001
                pass
            try:
                d = organizer.path_disk(ap) or {}
                if d.get("root"):
                    roots.add(d["root"])
            except Exception:            # noqa: BLE001
                pass
        if not roots:
            roots = {d.get("root") for d in organizer.DISKS if d.get("root")}
        for root in sorted(roots):
            res = storage_health.probe_path(root)
            if not res.get("ok"):
                responder._json({
                    "ok": False,
                    "storage": True,
                    "error": "盘根 %s 读不出来（%s）；为避免误删/误移，这次操作没有执行。"
                             "请先修盘（chkdsk / 查 SMART）。" % (root, res.get("error")),
                }, 503)
                return False
    except Exception:            # noqa: BLE001
        return True              # 闸门自己出错不能挡住正常操作
    return True


def _state_gate(responder):
    """状态文件只读保护闸门（B11）。

    盘坏到「organized.json 与快照都读不出来」时，进程内存里是空库；这时任何写入
    都会把空库盖上原文件（5330 条记录瞬间清零，且不可逆）。organizer 已经拒绝
    写盘，这一层负责**不让操作看起来成功**：明确回 503 并说清楚要做什么。
    """
    try:
        if not organizer.state_unsafe():
            return True
        h = organizer.state_health()
        responder._json({
            "ok": False,
            "state_unsafe": True,
            "error": "状态文件读不出来（%s），已进入只读保护：这次操作不会执行，"
                     "也不会覆盖 organized.json。请先修盘（chkdsk / 查 SMART），"
                     "修好后重启服务。" % (h.get("error") or "未知原因"),
        }, 503)
        return False
    except Exception:            # noqa: BLE001
        return True


class _JobResponder:
    """把「路由函数的实现体」和「真实的 HTTP 连接」解耦。

    同一条实现体（`Handler._delete_route` / `_relocate_route`）既能在请求线程里
    直接跑（`self` 就是 Handler），也能在后台任务里跑（`self` 就是它）。
    后者把 `_json` / `_err` 变成往任务记录里写结果 —— 于是**逻辑只写一份**，
    不用为「异步版」复制一遍删除/移动的代码（那是这个项目最忌讳的事）。
    """

    def __init__(self, jid):
        self.jid = jid

    def _progress(self, msg):
        _job_note(self.jid, msg)

    def _json(self, payload, code=200):
        bad = code >= 400 or not isinstance(payload, dict) or payload.get("ok") is False
        if bad:
            err = ""
            if isinstance(payload, dict):
                err = str(payload.get("error") or payload.get("msg") or "失败")
            _job_finish(self.jid, None, err or "失败")
        else:
            _job_finish(self.jid, payload, None)

    def _err(self, exc):
        _job_finish(self.jid, None, f"{type(exc).__name__}: {exc}")


_SUB_VIDEO_EXT = {".mkv", ".mp4", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".flv"}


def _record_video_files(rec):
    """从一条入库记录里挑出视频文件路径（字幕搜索只对这些跑）。"""
    if not isinstance(rec, dict):
        return []
    out = []
    for f in (rec.get("files") or []):
        if not isinstance(f, dict):
            continue
        to = str(f.get("to") or "").strip()
        if to and os.path.splitext(to)[1].lower() in _SUB_VIDEO_EXT:
            out.append(to)
    if not out:
        tgt = str(rec.get("target") or "").strip()
        if tgt and os.path.splitext(tgt)[1].lower() in _SUB_VIDEO_EXT:
            out = [tgt]
    return out


_SUB_JF_CACHE = {"items": None, "ts": 0.0}
_SUB_STATUS_CACHE = {}   # key -> (ts, resp_dict)
_SUB_STATUS_LOCK = threading.Lock()
_SUB_STATUS_TTL = 600.0  # 10 分钟记录级字幕汇总缓存（操作变更时主动清空）


def _sub_status_cache_clear(src=None):
    with _SUB_STATUS_LOCK:
        if src is None:
            _SUB_STATUS_CACHE.clear()
        else:
            for k in [k for k in _SUB_STATUS_CACHE if k[0] == src]:
                _SUB_STATUS_CACHE.pop(k, None)


def _sub_jf_cache_clear():
    _SUB_JF_CACHE["items"] = None
    _SUB_JF_CACHE["ts"] = 0.0
    _sub_status_cache_clear()


def _sub_jf_items(force=False):
    """带缓存的 Jellyfin 条目列表（含 MediaStreams，用于判断内嵌中字）。

    jf.items() 每次都会拉全量 Movie+Episode，弹层里多条入库源逐条查询会 N 次
    重复拉取；这里 60 秒缓存一次，弹层内多条入库源共用一个快照。
    """
    import subtitle_fetch as _sf
    now = time.time()
    if not force and _SUB_JF_CACHE["items"] is not None and now - _SUB_JF_CACHE["ts"] < 60:
        return _SUB_JF_CACHE["items"]
    items = []
    try:
        items = _sf.Jellyfin(organizer.JF_URL, organizer.JF_KEY).items()
    except Exception:
        pass
    _SUB_JF_CACHE["items"] = items
    _SUB_JF_CACHE["ts"] = now
    return items


def _subtitle_status(files, nocache=False, rec=None):
    """统计一条入库记录下所有视频文件的中文字幕状态（外挂 + ffprobe/Jellyfin 内嵌），带记录级内存缓存。"""
    cache_key = None
    if not nocache and rec and files:
        cache_key = (str(rec.get("src") or ""), len(files), str(files[0]), str(files[-1]))
        with _SUB_STATUS_LOCK:
            hit = _SUB_STATUS_CACHE.get(cache_key)
            if hit and time.time() - hit[0] < _SUB_STATUS_TTL:
                return dict(hit[1])
    import subtitle_fetch as _sf
    from pathlib import Path

    has_creds = bool(_sf.has_credentials())
    jf_conf = bool(organizer.JF_URL and organizer.JF_KEY)

    # BDMV：入库记录里是一堆 BDMV/STREAM/*.m2ts，但 Jellyfin 把它当**一部**电影，
    # 外挂字幕在电影目录里（`X/X.zh.srt`）。先归并成电影目录再统计，否则文件夹级
    # 字幕永远检测不到、Jellyfin 条目也匹配不上（目录 vs .m2ts）。
    _units = {}
    for _f in files:
        _u = _sf.movie_unit(Path(_f))
        _units[_sf.norm_path(_u)] = _u
    files = list(_units.values())

    total = len(files)
    sidecar_count = 0
    embedded_count = 0
    zh_count = 0
    probed_count = 0
    jf_matched = 0
    sidecar_files = []
    used_ffprobe = False
    used_jf = False
    has_zh_audio_any = False
    need_jf = []
    missing_eps = []

    def _ep_short_label(p_obj):
        stem = p_obj.stem if hasattr(p_obj, "stem") else os.path.splitext(os.path.basename(str(p_obj)))[0]
        m = re.search(r"S(\d{1,2})E(\d{1,3})", stem, re.I)
        if m:
            return f"S{int(m.group(1)):02d}E{int(m.group(2)):02d}"
        return stem[-24:] if len(stem) > 24 else stem

    can_ffprobe = _sf.ffprobe_available()
    for _p in files:
        _is_bdmv = (_p / "BDMV").is_dir()
        _sc = _sf.sidecar_zh(_p, is_bdmv=_is_bdmv)
        if _sc:
            sidecar_count += 1
            zh_count += 1
            probed_count += 1
            if len(sidecar_files) < 5:
                sidecar_files.append(str(_sc))
            continue
        if can_ffprobe and _p.is_file():
            pr = _sf.probe_subtitle_streams(_p)
            if pr.get("ok"):
                used_ffprobe = True
                probed_count += 1
                if pr.get("has_zh_audio"):
                    has_zh_audio_any = True
                if pr.get("has_zh"):
                    embedded_count += 1
                    zh_count += 1
                else:
                    missing_eps.append(_ep_short_label(_p))
                continue
        need_jf.append((_sf.norm_path(_p), _p))

    if need_jf and jf_conf:
        want_map = {k: p_obj for k, p_obj in need_jf}
        matched_keys = set()
        for _item in _sub_jf_items(force=nocache):
            _lp = _sf.jf_to_local(_item.get("Path") or "")
            if not _lp:
                continue
            key = _sf.norm_path(_lp)
            if key not in want_map or key in matched_keys:
                continue
            matched_keys.add(key)
            jf_matched += 1
            used_jf = True
            if _sf.jf_item_probed(_item):
                probed_count += 1
            if _sf.embedded_zh(_item):
                embedded_count += 1
                zh_count += 1
            else:
                missing_eps.append(_ep_short_label(want_map[key]))
            if len(matched_keys) >= len(want_map):
                break

    if total == 0:
        state = "no_files"
    elif zh_count >= total:
        state = "has_zh"
    elif zh_count > 0:
        state = "partial_zh"
    elif probed_count >= total:
        state = "no_zh"
    else:
        state = "pending_scan"

    if used_ffprobe and used_jf:
        probe_source = "mixed"
    elif used_ffprobe:
        probe_source = "ffprobe"
    else:
        probe_source = "jellyfin"

    native_zh = _sf.is_native_zh_or_hardsub(
        cat=(rec or {}).get("category") or "",
        src=(rec or {}).get("src") or "",
        probe_res={"has_zh_audio": has_zh_audio_any},
    )

    res_obj = {
        "ok": True,
        "has_creds": has_creds,
        "sidecar_zh": sidecar_count > 0,
        "embedded_zh": embedded_count > 0,
        "has_zh": zh_count > 0,
        "state": state,
        "files": total,
        "zh_files": zh_count,
        "probed_files": probed_count,
        "probe_source": probe_source,
        "sidecar_files": sidecar_files,
        "native_zh": native_zh,
        "missing_eps": missing_eps[:20],
        "missing_count": len(missing_eps),
        "jf_configured": jf_conf,
        "jf_matched": jf_matched,
    }
    if cache_key is not None:
        with _SUB_STATUS_LOCK:
            if len(_SUB_STATUS_CACHE) > 300:
                _SUB_STATUS_CACHE.clear()
            _SUB_STATUS_CACHE[cache_key] = (time.time(), res_obj)
    return res_obj


def _subtitle_refresh(files):
    """清掉本地/Jellyfin 缓存并按需触发 Jellyfin 刷新（条目级 + 未索引全库级）。"""
    import subtitle_fetch as _sf

    _sub_jf_cache_clear()
    _sf.invalidate_probe_cache(files)
    jf_conf = bool(organizer.JF_URL and organizer.JF_KEY)
    if not jf_conf and not _sf.ffprobe_available():
        return {"ok": False, "error": "未配置 Jellyfin 且本地无 ffprobe"}

    refreshed_items = 0
    library_refresh = False
    if jf_conf and files:
        want = {_sf.norm_path(_sf.movie_unit(_f)) for _f in files}
        matched_keys = set()
        item_ids = []
        for _item in _sub_jf_items(force=True):
            _lp = _sf.jf_to_local(_item.get("Path") or "")
            if not _lp:
                continue
            key = _sf.norm_path(_lp)
            if key in want and key not in matched_keys:
                matched_keys.add(key)
                iid = _item.get("Id")
                if iid:
                    item_ids.append(str(iid))
        for iid in item_ids[:20]:
            r = organizer.jf_refresh_item(iid, wait=0.0)
            if r.get("ok"):
                refreshed_items += 1
        if len(matched_keys) < len(want):
            library_refresh = bool(organizer.notify_jellyfin(force=True))

    if refreshed_items or library_refresh:
        msg = "已触发 Jellyfin 扫描，请稍候数秒查看最新状态"
    elif _sf.ffprobe_available():
        msg = "已清除本地探测缓存，正在重新检查"
    else:
        return {"ok": False, "error": "通知 Jellyfin 刷新失败，请检查 Jellyfin 连接"}
    return {
        "ok": True,
        "refreshed_items": refreshed_items,
        "library_refresh": library_refresh,
        "msg": msg,
    }


def _subtitle_search_job(responder, files):
    """「搜索字幕」后台任务体：优先免 Key 射手/Stremio，已配 OpenSubtitles Key 时协同补全。"""
    try:
        import subtitle_fetch as sf
        ok = 0
        fail = 0
        pending = []
        if sf.has_credentials():
            responder._progress("正在多源搜索中文字幕（OpenSubtitles + 免 Key 源）…")
            res = sf.run(paths=files, wait_seconds=0,
                         jf_base=organizer.JF_URL, jf_token=organizer.JF_KEY)
            ok = int((res or {}).get("ok") or 0)
            fail = int((res or {}).get("fail") or 0)
            pending = (res or {}).get("pending") or []
            if fail > 0 or pending:
                kr = sf.auto_fill_keyless(files, jf_base=organizer.JF_URL, jf_token=organizer.JF_KEY)
                ok += int(kr.get("ok") or 0)
                if kr.get("ok"):
                    fail = max(0, fail - int(kr.get("ok") or 0))
        else:
            responder._progress("正在免 Key 源（射手 Hash / Stremio 公共源）搜索中文字幕…")
            kr = sf.auto_fill_keyless(files, jf_base=organizer.JF_URL, jf_token=organizer.JF_KEY)
            ok = int(kr.get("ok") or 0)
            fail = int(kr.get("fail") or 0)

        if ok:
            _sub_jf_cache_clear()
            threading.Thread(
                target=lambda: organizer.notify_jellyfin(force=True),
                daemon=True,
            ).start()
            extra = ("（另有 %d 个未索引）" % len(pending)) if pending else ""
            responder._json({"ok": True, "msg": "已补上 %d 个中文字幕%s" % (ok, extra)})
        elif pending:
            responder._json({"ok": False,
                             "msg": "Jellyfin 还没索引到这些文件，稍后再试（%d 个未索引）"
                                    % len(pending)})
        elif fail:
            responder._json({"ok": False,
                             "msg": "未匹配到合适的中文字幕（%d 个文件未成功，可尝试手动输入英文片名搜索）" % fail})
        else:
            responder._json({"ok": True, "msg": "这些文件已有中文字幕，无需再补"})
    except Exception as exc:  # noqa: BLE001
        responder._err(exc)


class Handler(BaseHTTPRequestHandler):
    server_version = "FindHelper/1.0"

    def _progress(self, msg):
        """同步执行时的进度回调（后台任务里由 _JobResponder 覆盖）。"""
        pass

    def _ledger_layer(self, which, force=False):
        """跑资源账本的一层：sync-qb（L1 同步 qB）/ scan-disk（L2 核对磁盘）/
        check-pt（L3 查 PT 做种）。

        三层都只读外部状态（qB / 磁盘 / 馒头接口），慢在 I/O 不在锁：
        生产日志 18s / 59s / 23s。同步与后台任务共用这一份实现。
        """
        try:
            ledger = resource_ledger.get_default_ledger()
            if which == "sync-qb":
                self._progress("正在从 qB 拉种子清单…")
                # organizer_mod 传进去：账本的落点以「入库记录」为准，别让 qB 的
                # 旧 save_path 每次同步都把 fix_path 的修正冲掉（2026-11-27 的来回打）。
                res = resource_sync.sync_qb(ledger, QB_CLIENT, seedguard_mod=seedguard,
                                            force=bool(force), organizer_mod=organizer)
                code = 409 if res.get("busy") else (200 if res.get("ok") else 502)
            elif which == "scan-disk":
                self._progress("正在核对磁盘文件、文件身份与做种锚点…")
                res = resource_sync.scan_disk(
                    ledger, organizer_mod=organizer, qb_client=QB_CLIENT, seedguard_mod=seedguard)
                code = 409 if res.get("busy") else (200 if res.get("ok") else 500)
            elif which == "scan-copies":
                self._progress("正在核对媒体库里的独立副本…")
                res = resource_sync.scan_copies(ledger, organizer_mod=organizer)
                code = 200 if res.get("ok") else 500
            elif which == "check-pt":
                self._progress("正在向站方查询做种状态…")
                # ★ 参数名必须和 resource_sync.check_pt 的定义一致（`_mteam_call`）。
                #   这里原来写的是 `mteam_call=`，运行期直接 TypeError，
                #   「检查 PT 做种」按钮从 A1 重构起就是坏的（函数级测试绕过了路由层，
                #   一直没抓到）。现在由 tools/tests/test_module_call_signatures.py 兜住。
                res = resource_sync.check_pt(ledger, qb_client=QB_CLIENT,
                                             _mteam_call=_mteam_call)
                code = 409 if res.get("busy") else (200 if res.get("ok") else 502)
            else:
                self._json({"ok": False, "error": "未知的层：%s" % which}, 404)
                return
            self._json(res, code)
        except Exception as exc:            # noqa: BLE001
            self._err(exc)

    def _badfiles(self):
        """文件头闸门拦下来的坏文件清单（SWR 缓存，见 badfiles_preview）。"""
        try:
            self._json(badfiles_preview())
        except Exception as exc:            # noqa: BLE001
            self._err(exc)

    def _scrub_files_route(self, responder, payload):
        """清 `files[]` 里不属于库内文件的补登行（B39）。默认演练。"""
        _apply = bool(payload.get("apply"))
        _r = organizer.scrub_file_rows(dry_run=not _apply)
        _r["ok"] = True
        _r["applied"] = _apply
        if _apply and _r.get("rows"):
            print(f"[find-helper] 清理非库内行：{_r['rows']} 条 / "
                  f"{_r['records']} 个记录")
            paths_changed()
        return _r

    def _organize_route(self, payload):
        if not _state_gate(self):
            return
        """「立即整理」的实现体（同步/后台任务共用同一份逻辑，见 _delete_route）。

        为什么要有这一层：`organizer.scan_once(force=True)` 在生产上实测
        18–43 秒（要 walk 全部下载分类 × 每块盘，再逐条识别、建硬链接）。
        以前直接写在 do_POST 里同步返回，浏览器就得干等这 40 秒 ——
        用户看到的是「点了没反应」，慢到撞上反代/浏览器超时就成了「连不上服务器」。
        """
        try:
            self._progress("正在扫下载目录并入库（大包要几十秒）…")
            added = organizer.scan_once(force=True)
            # 事件驱动写账本（B1）：不用等用户下次点「同步 qB」才知道入了什么库
            try:
                _recs = dict(organizer._org_items())
                # ★ `added` 里每条记录的 `src` 是**条目名**（如 "_hs_b1"），不是
                #   绝对路径；而 organized 的键才是绝对下载路径。第一版拿 src 当键，
                #   结果账本行的 save_path 存成了 "_hs_b1"（实盘演练当场抓到）。
                #   记录对象是同一个 dict（scan_once 里直接 append），按 id 反查键。
                _by_id = {id(v): k for k, v in _recs.items()}
                _touched = {}
                for _r in (added or []):
                    if not isinstance(_r, dict):
                        continue
                    _key = _by_id.get(id(_r)) or ""
                    if not _key:
                        _nm = str(_r.get("src") or "")
                        for _k in _recs:
                            if _nm and os.path.basename(str(_k)) == _nm:
                                _key = _k
                                break
                    if _key:
                        _touched[_key] = _recs.get(_key) or _r
                if _touched:
                    _n = ledger_events.on_organize(_touched)
                    print(f"[find-helper] 入库事件已写账本：{_n} 条")
            except Exception as _exc:      # noqa: BLE001 账本坏了不影响入库
                print(f"[find-helper] 入库事件写账本失败：{type(_exc).__name__}: {_exc}")
            self._json({"ok": True, "count": len(added),
                        "pending": organizer.scan_pending(),
                        "dup": organizer.scan_duplicate(),
                        "added": [{"src": r.get("src"), "category": r.get("category")}
                                  for r in added]})
        except Exception as exc:      # noqa: BLE001
            self._err(exc)

    def _delete_route(self, payload):
        """删除入库项的**实现体**（同步/后台任务共用同一份逻辑）。

        注意 self 不一定是真 Handler：后台任务时传的是 _JobResponder，
        它的 _json/_err 把结果写进任务记录而不是写给 socket。
        """
        # 删除入库项：一律「种子 + 源文件 + 入库记录」全清，不再支持
        # 「只删记录、保留文件」的保留行为。可传单个 src 或 srcs 列表。
        # 关键顺序：先让 qB 删种子，再删本地文件。
        # 反过来的话 qB 会发现文件凭空消失 → 转 missingFiles 或被 resume 时
        # 重新校验并重下，用户就会看到「删了又在下载」。
        src = (payload.get("src") or "").strip()
        srcs = payload.get("srcs") or []
        if src:
            srcs = [src]
        srcs = [s for s in srcs if isinstance(s, str) and s.strip()]
        if not srcs:
            self._json({"ok": False, "error": "缺少 src"}, 400)
            return
        if not _state_gate(self):
            return
        # 盘读不出来就别动手（B7）：坏盘上 exists 返回 False，「文件没了」的判断不可信。
        if not _storage_gate(self, srcs):
            return
        # ★ 条目名只能是单段名字。这里以前把 src 原样交给
        #   organizer.delete_entries，而那条路对绝对路径只判 os.path.exists，
        #   于是 POST {"src":"/data/media"} 就会 shutil.rmtree 整个媒体库（
        #   连同所有硬链接），随后 _detect_stale 把它们判 gone、连锁删掉全部
        #   种子。这个接口无鉴权、也不校验 Origin，一个跨站表单就能触发。
        bad = [s for s in srcs
               if "/" in s or "\\" in s or s in (".", "..") or s.startswith("~")]
        if bad:
            self._json({"ok": False,
                        "error": "条目名非法（不允许路径分隔符）：%s"
                                 % bad[:3]}, 400)
            return
        self._progress("正在确认 qB 状态…")
        # 第 0 步：探活 qB。连不上就整体取消，一个字节都不动——
        # 否则会出现「记录删了、种子还在」，正好复现「掉回下载进度」的老问题。
        try:
            index = QB_CLIENT.torrent_index()
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False,
                        "error": f"qBittorrent 未响应（{type(exc).__name__}），"
                                 f"已取消删除，未改动任何文件。请稍后重试"}, 503)
            return
        # 第 1 步：解析 hash —— 记录里的优先，历史记录按精确条目名实时兜底
        hashes, mapping = [], {}
        _targets = []          # 删完 organized 里就查不到了，先记下落点
        for s in srcs:
            rec = organizer.get_entry(s) or {}
            h = rec.get("hash") or index.get(os.path.basename(s)) or index.get(s) or ""
            if h:
                mapping[s] = h
                hashes.append(h)
            for _k in (rec.get("target"), rec.get("src")):
                _t = str(_k or "").strip()
                if _t:
                    _targets.append(_t)
            # 记录里的 src 往往是**条目名**，绝对下载路径只有 `find_key` 认得；
            # 不把那个键带上，账本里 save_path=绝对路径 的行就删不掉（实盘演练抓到）。
            try:
                _fk = str(organizer.find_key(s) or "").strip()
                if _fk.startswith("/"):
                    _targets.append(_fk)
            except Exception:      # noqa: BLE001
                pass
            for _f in (rec.get("files") or []):
                if isinstance(_f, dict) and _f.get("to"):
                    _targets.append(str(_f["to"]))
        # 第 2 步：先删种子（含文件），原子操作，不会触发重校验
        safe, shared = _split_purge_hashes(hashes, srcs)
        if shared:
            print(f"[find-helper] 删除：{len(shared)} 个种子还支撑着别的入库记录"
                  f"（合集包按文件夹分组），本轮只删本地不动种子，避免整包被清")
        if safe:
            try:
                QB_CLIENT.delete_hashes(safe, delete_files=True)
            except Exception as exc:  # noqa: BLE001
                self._json({"ok": False,
                            "error": f"qBittorrent 删除种子失败（{type(exc).__name__}），"
                                     f"已取消删除，请稍后重试"}, 502)
                return
            _bank_drop(safe)
        self._progress(f"正在删本地文件（{len(srcs)} 条记录，"
                       f"合集包要几分钟）…")
        # 第 3 步：再删本地（qB 已删的目录这里自然 no-op，只清残留）+ 清记录
        # B4b：把账本的库内文件明细一起递给 delete_entries 当护栏 —— 账本里
        # 没记过的路径不删（只可能少删、不可能多删）。账本坏了一点都不影响删除。
        _guard = {}
        try:
            ledger = resource_ledger.get_default_ledger()
            for _s in srcs:
                _k = organizer.find_key(_s)
                if not _k:
                    continue
                _rec = (organizer._state.get("organized") or {}).get(_k) or {}
                _rid = str(_rec.get("hash") or "").strip().lower() \
                    or resource_ledger.make_resource_id("", _k)
                _rows = ledger.files_of(_rid) or []
                if _rows:
                    _guard[os.path.normpath(_k)] = [r.get("path") for r in _rows
                                                    if r.get("path")]
            if _guard:
                print(f"[find-helper] 删除护栏：{len(_guard)} 条记录带账本明细")
        except Exception as _exc:      # noqa: BLE001 护栏拿不到就按老行为删
            print(f"[find-helper] 删除护栏不可用（{type(_exc).__name__}），按记录删")
            _guard = {}
        try:
            res = organizer.delete_entries(srcs, drop_files=True, guard=_guard)
        except Exception as exc:  # noqa: BLE001
            self._err(exc)
            return
        print(f"[find-helper] 删除 {len(res.get('deleted') or [])} 项"
              f"（种子 + 源文件 + 记录全清，种子 {len(hashes)} 个）")
        # 事件驱动写账本（B1）：按 hash 与按落点两种键一起清，
        # 只删 hash 行会留下「纯本地/按路径登记」的行，界面上就成了幽灵记录
        try:
            _dn = ledger_events.on_delete(hashes=safe, targets=_targets)
            if _dn:
                print(f"[find-helper] 删除事件已清账本：{_dn} 条")
        except Exception as _exc:      # noqa: BLE001 账本坏了不影响删除
            print(f"[find-helper] 删除事件清账本失败：{type(_exc).__name__}: {_exc}")
        paths_changed()      # 文件已删，别让「库内」再挂 20 秒
        jf_forget()               # 条目没了，缓存的 itemId 是死链
        _adult_movies_cache_invalidate()  # 删成人片后立即失效 90s SWR 缓存，防止误报已存在
        _del = res.get("deleted") or []
        _failed = res.get("failed") or []
        # ★ 一条都没删掉时不能报 ok:true（第 9 轮评审）：原来只要 delete_entries
        #   不抛异常就回 ok:true，于是「文件删不掉 / 条目找不到」全失败也显示成功，
        #   前端还会把选中项清掉（用户以为删了）。现在只有「确实删掉了东西」才算 ok。
        if res.get("guard"):
            # 只汇总判定，**不用它缩小删除范围**（权威是记录，见 organizer._guard_paths）
            _bad = {k: v for k, v in res["guard"].items()
                    if (v or {}).get("verdict") not in ("agree", "no_detail", "empty")}
            if _bad:
                print(f"[find-helper] 删除前核对：{len(_bad)} 条记录的账本明细与记录不一致"
                      f"（已按记录删，明细见 /api/ledger/diff?deep=1）")
        _ok = bool(_del) or not _failed
        _body = {"ok": _ok,
                 "deleted": _del,
                 "failed": _failed,
                 "torrents": {s: ("deleted" if mapping.get(s) else "none")
                              for s in _del}}
        if not _del and _failed:
            _body["error"] = f"{len(_failed)} 项都没删掉（文件被占用或条目已不存在）"
        self._json(_body, 200 if _ok else 500)
        return


    def _restore_route(self, payload):
        if not _state_gate(self):
            return
        """从回收站还原的实现体（同步/后台任务共用同一份逻辑）。

        ★ 2026-11-26（第 15 轮）：以前整段内联在 do_POST 里同步跑，而末尾那句
          `organizer.scan_once(force=True)` 在 9P 上实测 40 秒以上 —— 于是「还原」
          点了以后浏览器干等 → 用户看到「连接不上服务器」。现在支持 async：
          请求立刻返回 job id，前端用 waitTask 看进度。
        """
        # 从回收站还原（默认整批；给了 names 只还原这几个原路径）。
        batch = str(payload.get("batch") or "")
        names = payload.get("names")
        names = [str(x) for x in names] if isinstance(names, list) else None
        try:
            self._progress("正在把文件搬回原位…")
            res = organizer.trash_restore(batch or None, None, names)
            # ★ 还原时如果记录早已被摘掉（删除时摘的），trash_restore 会按
            #   「已删记录」账本把它接回来，并在 res["records"] 里带出来。
            recs = res.get("records") or []
            # 还原完补一次扫描：记录还在（或刚接回）的话，库内链接会自动补回来
            self._progress(f"已还原 {res.get('restored') or 0} 个文件，正在补扫描（要几十秒）…")
            try:
                organizer.scan_once(force=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[find-helper] 还原后补扫失败：{exc}")
            # 记录接回来了就得让种子重新校验：否则 qB 眼里那些文件还是「缺失」，
            # 做种状态也不会自己恢复。recheck 自带盘忙排队，不会跟下载抢 I/O。
            _hashes = [str(r.get("hash") or "") for r in recs if r.get("hash")]
            if _hashes:
                def _recheck_restored(hs=_hashes):
                    for _h in hs:
                        try:
                            seedguard.request_recheck(QB_CLIENT, _h, "还原")
                        except Exception as exc:  # noqa: BLE001
                            print(f"[find-helper] 还原后重新校验失败：{exc}")
                threading.Thread(target=_recheck_restored,
                                 name="restore-recheck", daemon=True).start()
            # 事件驱动写账本（B1）：还原回来的东西重新登记，不用等下次同步
            try:
                _rs = [str(p) for p in (res.get("paths") or res.get("restored_paths") or [])]
                if not _rs:
                    _rs = [str(r.get("target") or "") for r in recs if r.get("target")]
                if _rs:
                    _rn = ledger_events.on_restore(_rs, dict(organizer._org_items()))
                    print(f"[find-helper] 还原事件已写账本：{_rn} 条")
            except Exception as _exc:      # noqa: BLE001 账本坏了不影响还原
                print(f"[find-helper] 还原事件写账本失败：{type(_exc).__name__}: {_exc}")
            paths_changed()
            if not res.get("errors"):
                res["msg"] = f"已还原 {res.get('restored') or 0} 个文件"
                if recs:
                    res["msg"] += (f"；顺手接回 {len(recs)} 条入库记录"
                                    f"（库内链接和做种状态会自动恢复）")
            _recon_log([{"at": time.time(), "act": "restore",
                         "batch": batch,
                         "files": int(res.get("restored") or 0)}])
            self._json(res, 200 if res.get("ok") else 500)
        except Exception as exc:  # noqa: BLE001
            self._err(exc)


    def _relocate_route(self, payload):
        """「移动」的实现体（同步/后台任务共用同一份逻辑，见 _delete_route）。"""
        # 把一条已入库记录换到另一个媒体类型根下（other → adult 这种），
        # 前端「移动」弹窗还用它手动指定子目录与文件名：
        #   {src, kind, subdir?, filename?}
        # subdir 传 "" 表示放库根；两个都不传 = 老的「只换库」行为。
        # 走进程内接口而不是改 organized.json：进程持有内存快照，磁盘与内存
        # 不一致会被 check_stale 判成「外部删除」，连种子一起清掉。
        src = (payload.get("src") or "").strip()
        if not src:
            self._json({"ok": False, "error": "缺少 src"}, 400)
            return
        if not _state_gate(self):
            return
        if not _storage_gate(self, [src]):
            return
        try:
            self._progress("正在建硬链接（大合集要几分钟）…")
            res = organizer.relocate(src, kind=payload.get("kind"),
                                     cat=payload.get("cat"),
                                     subdir=payload.get("subdir"),
                                     filename=payload.get("filename"),
                                     preserve=bool(payload.get("preserve")))
        except Exception as exc:  # noqa: BLE001
            self._err(exc)
            return
        if res.get("ok"):
            extra = ""
            if res.get("renamed"):
                extra = " · 改名 " + "、".join(
                    f"{x['from']} → {x['to']}" for x in res["renamed"])
            print(f"[find-helper] 移动 {res.get('src')}：{res.get('old_target') or '(无)'}"
                  f" → {res.get('new_target') or '(无)'}{extra}")
            jf_forget()       # 搬家 = 新 itemId
            try:
                _new_t = res.get("new_target") or ""
                _old_t = res.get("old_target") or ""
                if _new_t and _old_t:
                    _mv = ledger_events.on_relocate(_old_t, _new_t)
                    if _mv:
                        print(f"[find-helper] 移动事件已写账本：{_mv} 条")
            except Exception:  # noqa: BLE001
                pass
        else:
            print(f"[find-helper] 移动 {src} 失败：{res.get('error')}")
        self._json(res, 200 if res.get("ok") else 422)
        return

    # ★ 默认 sys_version 会把 "Python/3.13.17" 拼进 Server 头。对外开放时这就是
    #   给扫描器的礼物：知道解释器版本就能挑对应的 CVE 打。改成不带版本号。
    sys_version = ""

    def handle(self):
        """把「客户端在读到请求行之前就断了」这类异常收掉。

        ★ 第 49 轮：`test_interrupt` 在整套负载下偶尔刷出一段
          `Exception occurred during processing of request ...` +
          `ConnectionResetError: [WinError 10054]`，栈顶是
          `handle_one_request` 里的 `self.rfile.readline(65537)` ——
          也就是说客户端连请求行都没发完就 RST 了（浏览器换页、手机切网、
          curl 被 Ctrl-C 都会这样）。第 44 轮只包了「读 body」，
          这一层在它上面，所以那次的修法管不到。
          这里统一收掉并关连接：这是正常网络行为，不是服务端错误。
        """
        try:
            BaseHTTPRequestHandler.handle(self)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            self.close_connection = True
        except OSError:
            self.close_connection = True

    # ★ 单连接超时。ThreadingHTTPServer 为每个请求开一个线程且**无上限**：
    #   连上不发一个字节的空闲连接也会占一整个线程（实测 40 条空连接 → 40 个
    #   线程一直挂到对面关掉）。对外开放后扫端口的脚本一轮就能把线程钉满，
    #   所以把 60 秒收到 20 秒 —— 正常浏览器一个请求几毫秒，SSE 有心跳，
    #   手机慢网传 9MB 请求体也够用；真挂了就断开，比默默占着线程好。
    timeout = int(os.environ.get("REQ_TIMEOUT") or 20)
    # 明确写死 HTTP/1.0：不回 keep-alive，一个连接一个请求，SSE/流式靠关连接收尾。
    protocol_version = "HTTP/1.0"

    def version_string(self):
        return self.server_version

    def send_error(self, code, message=None, explain=None):
        """非法方法（PUT/TRACE/…）等由 BaseHTTPRequestHandler 兜底的错误。

        默认实现回一整页 HTML，正文里还带 `Python/3.13.17`：接口拿到 HTML 解析
        不了，版本号又白送出去。这里统一成一行纯文本。
        """
        try:
            short = message or self.responses.get(code, ("error",))[0]
            body = ("%d %s\n" % (code, short)).encode("utf-8")
            self.close_connection = True
            self.send_response(code, short)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except OSError:
            self.close_connection = True

    def do_HEAD(self):
        # 反代健康检查 / 可用性探测常用 HEAD：走同一套路由，只是不回 body。
        self._head = True
        self.do_GET()

    def _method_not_allowed(self):
        self._send(405, '{"ok": false, "error": "不支持的请求方法"}',
                   extra={"Allow": "GET, POST, PATCH, HEAD, DELETE"})

    # 其它方法统一 405（默认实现会落到 501 + 一页带版本号的 HTML）。
    # ★ 2026-11-19 测试发现 PROPFIND 走的是默认 501：`BaseHTTPRequestHandler` 只
    #   有已定义的方法才进 do_*，其余落到 501。而 501 会被某些扫描器读成「服务器
    #   连这个方法都不认识」，和 405 的语义也不一样（TESTPLAN SEC-06 要求 405）。
    do_PUT = do_OPTIONS = do_TRACE = _method_not_allowed
    do_PROPFIND = do_PROPPATCH = do_MKCOL = do_COPY = do_MOVE = _method_not_allowed
    do_LOCK = do_UNLOCK = do_CONNECT = do_REPORT = do_MKCALENDAR = _method_not_allowed

    def do_PATCH(self):
        if not self._guard():
            return
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/api/subs/"):
            sub_id = urllib.parse.unquote(parsed.path[len("/api/subs/"):]).strip("/")
            if not sub_id or "/" in sub_id:
                self._json({"ok": False, "error": "订阅 ID 非法"}, 400)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                self._json({"ok": False, "error": "Content-Length 非法"}, 400)
                return
            raw = self._read_body(max(0, min(length, 1 << 20)))
            if raw is None:
                return
            try:
                payload = json.loads((raw or b"{}").decode("utf-8") or "{}")
            except ValueError:
                payload = {}
            out, code = subscribe.update_sub(sub_id, payload)
            self._json(out, code)
            return
        self._method_not_allowed()

    def do_DELETE(self):
        """支持播放会话 DELETE /api/sessions/<sid> 与订阅 DELETE /api/subs/<id>。
        其它路径回 405，别让默认实现吐 501 + HTML。"""
        if not self._guard():
            return
        parsed = urllib.parse.urlparse(self.path)
        if is_stream_path(parsed.path):
            self._t0 = time.time()
            self._proxy_stream()
            return
        if parsed.path.startswith("/api/subs/"):
            sub_id = urllib.parse.unquote(parsed.path[len("/api/subs/"):]).strip("/")
            if not sub_id or "/" in sub_id:
                self._json({"ok": False, "error": "订阅 ID 非法"}, 400)
                return
            out, code = subscribe.delete_sub(sub_id)
            self._json(out, code)
            return
        self._method_not_allowed()

    def log_message(self, fmt, *args):
        pass

    def _guard(self):
        """鉴权闸门。返回 False 表示已经回过响应，调用方直接 return。

        三种状态见模块顶部的 _auth_mode；一个都没配时恒 True —— 局域网原有用法不变。
        """
        mode = _auth_mode()
        if not mode:
            return True
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        # ★ 半套配置（只填了账户或只填了密码）：宁可 503 也不放开 —— 对外开放时
        #   「配错了但服务照常开放」是最危险的那种失败，没人会发现。
        if mode == "broken":
            want_html = (path in ("/", "/index.html", "/login")
                         or "text/html" in (self.headers.get("Accept") or ""))
            if self.command == "GET" and want_html:
                self._send(503, _BROKEN_HTML, "text/html; charset=utf-8", cache="no-store")
            else:
                self._json({"ok": False, "auth": "broken",
                            "error": "鉴权配置不完整：FINDER_USER / FINDER_PASS 只填了一个"}, 503)
            return False
        if path in _AUTH_OPEN:
            return True
        if self.command in ("GET", "HEAD") and _play_ticket_ok(path, urllib.parse.parse_qs(parsed.query)):
            return True
        # CSRF：Cookie 鉴权时，跨站发起的写请求一律拒绝（SameSite=Lax 之外的第二道闸）
        if self.command in ("POST", "PATCH", "DELETE"):
            origin = (self.headers.get("Origin") or "").strip()
            host = (self.headers.get("Host") or "").strip()
            if origin and host:
                try:
                    if urllib.parse.urlparse(origin).netloc != host:
                        self._json({"ok": False, "error": "跨站请求被拒绝"}, 403)
                        return False
                except ValueError:
                    self._json({"ok": False, "error": "Origin 非法"}, 403)
                    return False
        if _auth_ok(self):
            return True
        # 未通过：页面请求给登录页（别 302，否则会和 / 形成死循环）
        want_html = (path in ("/", "/index.html", "/v2", "/v2/")
                     or "text/html" in (self.headers.get("Accept") or ""))
        if self.command == "GET" and want_html:
            self._send(200, _login_html(), "text/html; charset=utf-8", cache="no-store")
            return False
        # 接口：401 + 明确原因，前端据此跳登录页
        self._json({"ok": False, "need_login": True, "auth": mode,
                    "error": "需要登录"}, 401)
        return False

    def _slow(self, code):
        """记一条慢请求日志（阈值与节流见模块顶部的 SLOW_LOG_MS）。"""
        t0 = getattr(self, "_t0", None)
        if t0 is None:
            return
        ms = (time.time() - t0) * 1000.0
        path = urllib.parse.urlparse(self.path).path
        if _slow_should_log(path, ms):
            print(f"[slow] {_scope_tag(self)} {self.command} {path} "
                  f"{ms:.0f}ms {code}", flush=True)

    def _send(self, code, body, ctype="application/json; charset=utf-8", cache="no-store",
              extra=None):
        """cache 参数只管「浏览器要不要留一份」。

        接口一律 no-store（数据必须新鲜）；只有海报代理会传长缓存 —— 海报 URL
        里带文件哈希（w185/xxx.jpg），内容永不变，可以放心 immutable。
        """
        if isinstance(body, str):
            body = body.encode("utf-8")
        gz = False
        if len(body) >= GZIP_MIN and _gzip_types(ctype) and _gzip_ok(self):
            try:
                body = gzip.compress(body, 6)
                gz = True
            except Exception:          # noqa: BLE001  压缩失败就发原文
                gz = False
        # ★ 客户端中途断开（换页 / 关标签 / 播放器 seek 后丢连接）时，写 socket
        #   会抛 ConnectionResetError(10054) / ConnectionAbortedError(10053)，
        #   以前它冲出 handler → socketserver 打一整段 "Exception occurred during
        #   processing of request" 堆栈。这是正常的客户端行为，不是错误。
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            # ★ 每一条响应都明说「说完就关」。我们是 HTTP/1.0（`protocol_version`），
            #   按 RFC 这本身就意味着 close，但**用 EOF 传达边界**对代理不友好：
            #   nginx 配了 `upstream keepalive` 时会把连接放回池子复用，结果下一次
            #   拿到的是一条已经关掉的连接（"upstream prematurely closed"）。
            #   明写这一行，代理就不会白试（第二十六轮实测：不带这行时同一连接上
            #   的第二个请求直接 ConnectionAborted）。
            self.send_header("Connection", "close")
            if gz:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
            # 公网暴露时的基础防护（不需要 CSP：整页是内联脚本/样式，加了会全白）
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if not getattr(self, "_head", False):      # HEAD：头齐了就行
                self.wfile.write(body)
        except OSError:
            self.close_connection = True
            return
        self._slow(code)

    def _err(self, exc):
        """500 兜底统一出口：日志留原文，响应给人话（连接类 → 503）。"""
        print("[find-helper] 内部错误 %s：%s: %s" % (
            self.path.split("?")[0], type(exc).__name__, exc), flush=True)
        hcode, msg = _human_err(exc)
        self._json({"ok": False, "error": msg}, hcode)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _ndjson(self, gen, cancel=None):
        """流式返回 NDJSON（一行一个 JSON），每行写完立即 flush。

        为什么必须流：预取是后台任务，先算完的就该先给前端用 —— 用户往往在
        这几秒内已经点了第一张卡，等整批回来再一起给就白预取了。
        HTTP/1.0 不带 Content-Length，靠关连接收尾，和 SSE 用的是同一套。
        """
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            for obj in gen:
                self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            # 前端换了页/关了标签：告诉生成器别再往下算（把没开跑的任务撤掉）。
            # ★ Windows 上客户端强断时抛的是 ConnectionAbortedError(10053)，
            #   不是 ConnectionResetError —— 漏了它，取消逻辑在 Windows 上等于没写
            #   （实测线上打 RST 后日志里一条「预取被取消」都没有）。
            if cancel is not None:
                cancel.set()
            return
        except Exception:   # noqa: BLE001
            pass
        finally:
            try:
                gen.close()      # 让生成器里的 finally 立刻执行，而不是等 GC
            except Exception:    # noqa: BLE001
                pass

    def _stream_search(self, q, only=None, tmdb_id=None, kind=None):
        """SSE：逐源推进搜索结果。前端用 EventSource 接收，done 事件后自行关闭。

        `only` = 用户勾选的源 id 列表；None 表示全选。
        """
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        def send(ev):
            blob = "data: " + json.dumps(ev, ensure_ascii=False) + "\n\n"
            self.wfile.write(blob.encode("utf-8"))
            self.wfile.flush()

        # 断开时置位：让 search_stream 别再开下一路（扩展词 lane / dmhy 兜底），
        # 也别让请求线程吊在这儿等那些已经发出去的请求跑完。
        cancel = threading.Event()
        gen = search_stream(q, only, cancel=cancel, tmdb_id=tmdb_id, kind=kind)
        try:
            for ev in gen:
                send(ev)
        except (BrokenPipeError, ConnectionResetError):
            cancel.set()
            return          # 前端关掉了页面/换了关键词，正常情况
        except Exception as exc:  # noqa: BLE001
            try:
                send({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
            except Exception:  # noqa: BLE001
                cancel.set()
        finally:
            gen.close()

    # ---------------------------------------------------------------- 边下边播反代
    def _proxy_stream(self):
        """把播放相关的请求原样转给 streamer 容器（内网），按块回写给浏览器。

        为什么不用 `_send`：它会给所有响应套上 Content-Type/Content-Length/Cache
        三件套，而这里必须**逐字透传上游的头**（Range/206/Content-Range/416 全靠
        它们），body 也可能是几百 MB 的直链，不能先读进内存。
        """
        host, port = stream_target()
        # 路径与查询参数原样交给 streamer（只有 /stream 命名空间要剥掉前缀）
        target = stream_upstream(self.path)
        method = "HEAD" if getattr(self, "_head", False) else self.command
        hdrs = {}
        for k in _STREAM_FWD_REQ:
            v = self.headers.get(k)
            if v:
                hdrs[k.title()] = v
        # 写请求（POST /api/sessions、DELETE /api/sessions/<sid>）要把 body 也带过去。
        # 上限 256KB：会话创建只有几十字节，这个限制是防有人拿播放口当上传口。
        body = None
        if method not in ("GET", "HEAD"):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                n = 0
            body = self._read_body(n) if 0 < n <= (256 << 10) else b""
            if body is None:
                return
            ct = self.headers.get("Content-Type")
            if ct:
                hdrs["Content-Type"] = ct
        # ★ 默认 REQ_TIMEOUT(20s) 是给 JSON 接口定的：一个 4GB 文件光传输就能超过
        #   它，读 socket 会中途 TimeoutError（表现为「播到一半断了」）。
        try:
            self.connection.settimeout(STREAM_PROXY_TIMEOUT)
        except OSError:
            pass
        # 视频是「一块一块」出去的，Nagle 会把小块攒起来再发，拖动/起播更肉
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        conn = http.client.HTTPConnection(host, port, timeout=STREAM_PROXY_TIMEOUT)
        started = False
        try:
            conn.request(method, target, body=body, headers=hdrs)
            r = conn.getresponse()
            self.send_response(r.status, r.reason)
            clen = r.getheader("Content-Length")
            for name in _STREAM_FWD_RES:
                v = r.getheader(name)
                if v:
                    self.send_header(name, v)
            # 公网暴露时的基础防护（与 _send 保持一致；不动上游给的头）
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            # 我们本来就是「一条连接一次转发」，所以明写 close（同 _send 的理由：
            # 用 EOF 传达边界会让 nginx 的 upstream keepalive 白试一次）。
            # HTTP/1.0 没有 chunked：上游没给长度时更只能靠关连接来划界。
            self.send_header("Connection", "close")
            if not clen:
                self.close_connection = True
            self.end_headers()
            started = True
            if method == "HEAD" or r.status in (204, 304):
                self._slow(r.status)
                return
            while True:
                chunk = r.read(STREAM_PROXY_CHUNK)
                if not chunk:
                    break
                self.wfile.write(chunk)      # wfile 无缓冲，写完即发出
            self._slow(r.status)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # 播放器 seek / 换页 / 关标签：正常的客户端行为，不是错误
            self.close_connection = True
        except (OSError, http.client.HTTPException) as exc:
            self.close_connection = True
            if not started:
                print("[find-helper] 边下边播代理失败 %s：%s: %s"
                      % (target.split("?")[0], type(exc).__name__, exc), flush=True)
                self._json({"ok": False,
                            "error": "边下边播服务连不上（streamer 容器），"
                                     "先确认它在运行：docker compose up -d --no-deps streamer"}, 503)
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def _serve_web_app(self, rel_path):
        """托管 React/Vite 前端构建产物（tools/web-dist/）作为默认前端。"""
        dist_root = os.path.realpath(os.path.join(BASE_DIR, "web-dist"))
        if not os.path.isdir(dist_root):
            self._send(
                503,
                "<!doctype html><meta charset=utf-8><body style='background:#090B10;color:#e8ecf3;font-family:sans-serif;padding:40px'>"
                "<h2>前端尚未构建</h2><p>请在项目根目录运行：<code>cd web && npm run build</code></p></body>",
                "text/html; charset=utf-8",
                cache="no-store",
            )
            return
        clean = (rel_path or "").lstrip("/")
        if not clean:
            clean = "index.html"
        cand = os.path.realpath(os.path.join(dist_root, clean))
        # 防路径穿越
        if not (cand == dist_root or cand.startswith(dist_root + os.sep)):
            self._send(403, "Forbidden", "text/plain; charset=utf-8")
            return
        is_fallback = False
        if not os.path.isfile(cand):
            # SPA 路由回落到 index.html（静态资源缺失则正常 404）
            if "." in os.path.basename(clean):
                self._send(404, "Not Found", "text/plain; charset=utf-8")
                return
            cand = os.path.join(dist_root, "index.html")
            is_fallback = True
            if not os.path.isfile(cand):
                self._send(404, "web-dist/index.html missing", "text/plain; charset=utf-8")
                return
        ext = os.path.splitext(cand)[1].lower()
        mime_map = {
            ".html": "text/html; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".mjs": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".ico": "image/x-icon",
            ".woff2": "font/woff2",
            ".woff": "font/woff",
            ".webmanifest": "application/manifest+json; charset=utf-8",
        }
        ctype = mime_map.get(ext, "application/octet-stream")
        is_hashed = (not is_fallback) and clean.startswith("assets/")
        cache_hdr = "public, max-age=31536000, immutable" if is_hashed else "no-cache"
        try:
            st = os.stat(cand)
            etag = '"v2-%x-%x"' % (int(st.st_mtime), st.st_size)
            if (self.headers.get("If-None-Match") or "").strip() == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", cache_hdr)
                self.send_header("Connection", "close")
                self.end_headers()
                self._slow(304)
                return
            with open(cand, "rb") as fh:
                raw = fh.read()
            compressible = ext in (".html", ".js", ".mjs", ".css", ".json", ".svg", ".webmanifest")
            if compressible and len(raw) >= 512 and _gzip_ok(self):
                gz = gzip.compress(raw, compresslevel=6)
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(gz)))
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", cache_hdr)
                self.send_header("Connection", "close")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Frame-Options", "SAMEORIGIN")
                self.end_headers()
                if not getattr(self, "_head", False):
                    self.wfile.write(gz)
                self._slow(200)
            else:
                self._send(200, raw, ctype, cache=cache_hdr, extra={"ETag": etag})
        except OSError:
            self._send(500, "Failed to read asset", "text/plain; charset=utf-8")

    def do_GET(self):
        self._t0 = time.time()          # 慢请求日志的计时起点（见 _slow）
        if not self._guard():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        # 边下边播：登录态在这一行之前已经校验过（streamer 自己没有任何鉴权），
        # 这是并进 finder 最大的收益，不能挪到 _guard 前面去。
        if is_stream_path(path):
            self._proxy_stream()
            return

        if path == "/login":
            # 已登录也显示（方便换账户 / 退出）；登录成功走 POST /login
            if _auth_mode() and _auth_ok(self):
                self._send(302, "", "text/plain; charset=utf-8",
                           extra={"Location": "/"})
                return
            self._send(200, _login_html(), "text/html; charset=utf-8", cache="no-store")
            return

        if path in ("/", "/index.html"):
            self._serve_web_app("index.html")
            return

        if path.startswith("/assets/"):
            self._serve_web_app(path)
            return

        if path == "/v2" or path.startswith("/v2/"):
            # 兼容旧书签：/v2/ 永久平滑跳转到默认根入口 /
            self._send(302, "", "text/plain; charset=utf-8", extra={"Location": "/"})
            return

        if path == "/favicon.ico":
            self._send(200, _FAV_SVG.encode("utf-8"), "image/svg+xml",
                       cache="max-age=604800")
            return

        # ---- PWA：manifest / 图标 / service worker ----
        # manifest 只缓存 5 分钟：改 name/启动页时要能立刻看到效果；图标内容
        # 永不变（由 URL 区分尺寸），可以直接给一周。
        if path == "/manifest.webmanifest":
            self._send(200, manifest_json().encode("utf-8"),
                       "application/manifest+json; charset=utf-8",
                       cache="no-cache")
            return

        if path in ("/icon-192.png", "/icon-512.png",
                    "/icon-maskable-512.png", "/apple-touch-icon.png"):
            if path == "/apple-touch-icon.png":
                size, mask = 180, False
            elif "maskable" in path:
                size, mask = 512, True
            else:
                size, mask = (512 if "512" in path else 192), False
            self._send(200, icon_png(size, mask), "image/png",
                       cache="max-age=604800")
            return

        if path == "/sw.js":
            # ★ no-store：SW 自己必须能被浏览器重新取到，否则改了缓存策略要等
            #   整个 max-age 过去才生效（「改了没生效」的经典来源）。
            try:
                with open(os.path.join(BASE_DIR, "sw.js"), "rb") as fh:
                    body = fh.read()
            except OSError:
                self._send(404, b"sw.js missing", "text/plain; charset=utf-8")
                return
            self._send(200, body, "text/javascript; charset=utf-8",
                       cache="no-store")
            return

        if path == "/api/ping":
            # tmdb_keys：key 池状态（只回后 4 位）。多 key 时能直接看出「哪把在冷却、
            # 刚才是不是切过」—— 否则 401/429 只能翻日志。
            scope_now = client_scope(self)
            lan_ip, lan_url = ("", "")
            if scope_now == "lan":
                lan_ip, lan_url = _build_lan_url(self.headers.get("Host") or "")
            self._json({"ok": True, "save_path": SAVE_PATH,
                        "scope": scope_now, "ip": client_ip(self),
                        "lan_ip": lan_ip, "lan_url": lan_url,
                        "scope_src": client_scope_detail(self)[1],
                        "tmdb_keys": organizer.tmdb_key_status(),
                        # 主循环健康：哪一段一直失败、多久没跑过一轮。
                        # 以前扫描停摆只能靠「新片不进库」体感发现。
                        "organizer": organizer.loop_health(),
                        # 下载出错时「继续」的状态：开着没有、这轮动过几个、
                        # 当前有几颗出错/需要你决定。
                        "resume": resumer.status()})
            return

        if path == "/api/portal":
            # 顶栏三个外链按钮的端口（宿主机侧，来自 .env，随端口随机化而变）。
            # 前端拿到后自己拼 http://<当前hostname>:<port>，所以手机/电视用
            # 局域网 IP 打开时也指向同一台机器的正确端口。
            # auth：非空表示开了登录（account/token），顶栏据此显示「退出」。
            # stream_same：边下边播是否走同源（finder 反代，默认 true）。false 时
            #   前端退回「http://<hostname>:<streamer>/play/…」的老写法。
            scope = client_scope(self)
            pub = scope == "wan"
            # 局域网：仍然按「当前访问用的主机名 + 宿主机端口」拼（手机用 IP、
            #   电脑用 localhost 都能点开）；外网：用配置的公网地址，没配就空着。
            raw_host = (self.headers.get("Host") or "").strip()
            host, _hp = _split_host(raw_host)
            lan_jf = ("http://%s:%d" % (host, HOST_PORT_JELLYFIN)) if host else ""
            lan_qb = ("http://%s:%d" % (host, HOST_PORT_QB)) if host else ""
            # 规则：
            #   - 系统设置里填了自定义地址（非空）→ 局域网与外网均立即使用该地址；
            #   - 清空留空 → 局域网默认同源 http://<当前IP>:<port>；
            #     外网优先按域名派生，若访客是以「公网 IP + 端口」直接访问，则同样尝试 http://<公网IP>:<Jellyfin端口>。
            proto = _forwarded_proto(self)
            custom_jf = (JELLYFIN_PUBLIC_URL or "").strip().rstrip("/")
            custom_qb = (QB_PUBLIC_URL or "").strip().rstrip("/")
            ip_jf = ""
            if host and _is_ip_literal(host):
                host_fmt = f"[{host}]" if (":" in host and not host.startswith("[")) else host
                ip_jf = "http://%s:%d" % (host_fmt, HOST_PORT_JELLYFIN)
            pub_jf = custom_jf or public_from_host(raw_host, proto) or ip_jf
            pub_qb = custom_qb or public_from_host(raw_host, proto, LINK_SWAP_QB)
            self._json({"jellyfin": HOST_PORT_JELLYFIN,
                        "qbittorrent": HOST_PORT_QB,
                        "streamer": HOST_PORT_STREAMER,
                        "jellyfin_url": (custom_jf or (pub_jf if pub else lan_jf)),
                        "qb_url": (custom_qb or (pub_qb if pub else lan_qb)),
                        "scope_src": client_scope_detail(self)[1],
                        "stream_same": STREAM_VIA_FINDER,
                        "scope": scope, "ip": client_ip(self),
                        "auth": _auth_mode()})
            return

        if path == "/api/uiver":
            try:
                st = os.stat(os.path.join(BASE_DIR, "web-dist", "index.html"))
                self._json({"v": int(st.st_mtime), "size": st.st_size})
            except OSError:
                self._json({"v": 0, "size": 0})
            return

        if path == "/api/qb/import/preview":
            try:
                self._json(qb_importer.preview(
                    QB_CLIENT,
                    qb_url=QB_URL,
                    host_disk_roots=HOST_DISK_ROOTS,
                    to_host_path_fn=to_host_path,
                ))
            except Exception as exc:      # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/qb/import/status":
            self._json(qb_importer.status())
            return

        if path == "/api/qb/prefs":
            try:
                raw_p = QB_CLIENT.call("/api/v2/app/preferences")
                prefs = json.loads(raw_p or "{}") if raw_p else {}
                raw_m = (QB_CLIENT.call("/api/v2/transfer/speedLimitsMode") or "0").strip()
                def _to_mb(b):
                    v = int(b or 0)
                    return round(v / 1048576.0, 2) if v > 0 else 0
                self._json({
                    "ok": True,
                    "prefs": {
                        "dl_limit_mbps": _to_mb(prefs.get("dl_limit")),
                        "up_limit_mbps": _to_mb(prefs.get("up_limit")),
                        "alt_dl_limit_mbps": _to_mb(prefs.get("alt_dl_limit")),
                        "alt_up_limit_mbps": _to_mb(prefs.get("alt_up_limit")),
                        "alt_speed_on": raw_m == "1",
                        "queueing_enabled": bool(prefs.get("queueing_enabled", True)),
                        "max_active_downloads": int(prefs.get("max_active_downloads") or 0),
                        "max_active_uploads": int(prefs.get("max_active_uploads") or 0),
                        "max_active_torrents": int(prefs.get("max_active_torrents") or 0),
                        "max_connec": int(prefs.get("max_connec") or 0),
                        "max_connec_per_torrent": int(prefs.get("max_connec_per_torrent") or 0),
                        "dht": bool(prefs.get("dht", False)),
                        "pex": bool(prefs.get("pex", False)),
                        "lsd": bool(prefs.get("lsd", False)),
                        "incomplete_files_ext": bool(prefs.get("incomplete_files_ext", False)),
                    },
                })
            except Exception as exc:  # noqa: BLE001
                self._json({"ok": False, "error": f"读取 qB 配置失败：{type(exc).__name__}: {exc}"}, 502)
            return

        if path == "/api/system/version":
            try:
                chk = (qs.get("check") or [""])[0].strip() in ("1", "true", "yes")
                self._json(updater.version_info(check_if_stale=chk))
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/system/update/status":
            try:
                self._json({"ok": True, "current_version": updater.current_version(), "job": updater.get_update_status()})
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/settings/detect-mode":
            try:
                self._json(settings_store.detect_deploy_mode())
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/settings":
            try:
                snap = settings_store.public_snapshot(STATE_DIR)
                snap["auth_mode"] = _auth_mode()
                snap["d1_root"] = (os.environ.get("D1_ROOT") or "").strip()
                snap["disks"] = [
                    {"id": d.get("id"), "label": d.get("label"), "root": d.get("root")}
                    for d in (organizer.DISKS or [])
                ]
                self._json(snap)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/fs/browse":
            try:
                req_p = (qs.get("path") or [""])[0]
                self._json(settings_store.browse_dirs(req_p, organizer_mod=organizer))
            except PermissionError as exc:
                self._json({"ok": False, "error": str(exc)}, 403)
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/sources":
            items = PT_REGISTRY.list_sources()
            self._json({"sources": [i["name"] for i in items], "items": items,
                        "mteam": bool(MTEAM_API_KEY),
                        "guard": {"proxy_ok": None, "detail": "", "paused": []}})
            return

        if path == "/api/subs":
            self._json(subscribe.list_subs())
            return

        if path == "/api/subs/status":
            self._json({"ok": True, **subscribe.get_status_summary()})
            return

        if path == "/api/subs/local":
            tid = (qs.get("tmdb_id") or [""])[0].strip()
            k = (qs.get("type") or qs.get("kind") or ["tv"])[0].strip()
            sn_raw = (qs.get("season") or [""])[0].strip()
            t_str = (qs.get("title") or [""])[0].strip()
            sn = None
            if sn_raw:
                try:
                    sv = int(sn_raw)
                    sn = sv if sv > 0 else None
                except ValueError:
                    sn = None
            self._json(subscribe.query_local_owned(tmdb_id=tid or None, kind=k, season=sn, title=t_str))
            return

        if path.startswith("/api/subs/"):
            rest = path[len("/api/subs/"):].strip("/")
            parts = [urllib.parse.unquote(p) for p in rest.split("/") if p]
            if len(parts) == 2 and parts[1] == "log":
                try:
                    lim = int((qs.get("limit") or ["80"])[0] or 80)
                except ValueError:
                    lim = 80
                out, code = subscribe.get_logs(parts[0], limit=lim)
                self._json(out, code)
                return
            if len(parts) == 1:
                sub = subscribe.get_sub(parts[0])
                if not sub:
                    self._json({"ok": False, "error": "订阅不存在"}, 404)
                else:
                    self._json({"ok": True, "item": sub})
                return

        if path == "/api/meta":
            t = (qs.get("t") or [""])[0].strip()
            if not t:
                self._json({"error": "缺少种子名"}, 400)
                return
            want_jav = (qs.get("jav") or ["0"])[0].strip().lower() in ("1", "true", "yes")
            try:
                self._json(meta_lookup(t, jav=want_jav))
            except Exception as exc:
                self._err(exc)
            return

        if path == "/api/discover":
            # 发现页：热门推荐（mode=trending）+ 按类型/排序/风格/语言/评分筛选
            # （mode=discover）。只读 TMDB，不碰入库状态。
            # ★ TMDB 链路靠 tmdb_net 的 DNS 白名单，失效时要回 502 + 明确原因，
            #   让前端显示「取不到推荐」，不能白屏（静默失败最难查）。
            def _dq(name, default=""):
                return (qs.get(name) or [default])[0].strip()

            try:
                dvote = float(_dq("vote", "0") or 0)
            except ValueError:
                dvote = 0.0
            try:
                dpage = int(_dq("page", "1") or 1)
            except ValueError:
                dpage = 1
            try:
                dcount = int(_dq("count", "20") or 20)
            except ValueError:
                dcount = 20
            try:
                data = organizer.tmdb_discover(
                    kind=_dq("kind", "movie"), mode=_dq("mode", "discover"),
                    sort=_dq("sort", "popularity"), genre=_dq("genre", ""),
                    lang=_dq("lang", ""), vote=dvote, page=dpage,
                    query=_dq("q", ""), count=dcount)
            except Exception as exc:        # noqa: BLE001
                self._err(exc)
                return
            if data.get("error"):
                # 「没配 key」是配置问题，不是网关故障：502 会把用户引到
                # 「TMDB 挂了」的方向去查，实际只要往 .env 里填一把 key。
                # bad=True 是「你传的 id 不是数字」，那是客户端错误，回 400。
                if data.get("bad"):
                    self._json(data, 400)
                elif "未配置" in str(data.get("error")):
                    self._json({"error": "还没配置 TMDB API key（.env 里的 "
                                         "TMDB_API_KEY），这一页取不到内容"}, 503)
                else:
                    self._json(data, 502)
            else:
                self._json(data)
                # 回完才预热：先把结果交给浏览器，海报在后台填磁盘缓存，
                # 不占这次请求的响应时间。
                try:
                    _warm_posters(data.get("items"))
                except Exception:      # noqa: BLE001
                    pass
            return

        if path == "/api/tmdb/search":
            # 手动识别弹窗：按片名搜 TMDB 候选列表（电影/剧集）
            q_str = (qs.get("q") or [""])[0].strip()
            k_str = (qs.get("kind") or ["movie"])[0].strip().lower()
            mt = "tv" if k_str in ("tv", "anime", "series") else "movie"
            if not q_str:
                self._json({"ok": True, "items": []})
                return
            try:
                raw_res = organizer._tmdb_search(q_str, "zh-CN", mt) or []
                if not raw_res:
                    raw_res = organizer._tmdb_search(q_str, "en-US", mt) or []
                items = []
                for it in raw_res[:12]:
                    if not isinstance(it, dict) or not it.get("id"):
                        continue
                    title = it.get("name") or it.get("title") or ""
                    orig = it.get("original_name") or it.get("original_title") or ""
                    d0 = it.get("first_air_date") or it.get("release_date") or ""
                    poster = it.get("poster_path") or ""
                    items.append({
                        "tmdb_id": str(it["id"]),
                        "kind": mt,
                        "title": title,
                        "original": orig if orig != title else "",
                        "year": d0[:4] if d0 else "",
                        "poster": f"/api/poster?u={urllib.parse.quote('https://image.tmdb.org/t/p/w185' + poster, safe='')}" if poster else "",
                        "vote": round(float(it.get("vote_average") or 0), 1),
                        "overview": (it.get("overview") or "")[:180],
                    })
                self._json({"ok": True, "items": items})
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/tmdb/detail":
            # 发现页详情：取一部片子的完整元数据（导演/演员/工作室/时长/横幅背景），
            # 供 Jellyfin 风格详情页。只读 TMDB，不碰入库状态。
            tid = (qs.get("id") or [""])[0].strip()
            kind = (qs.get("kind") or ["movie"])[0].strip()
            if not tid:
                self._json({"error": "缺少 id"}, 400)
                return
            try:
                data = organizer.tmdb_detail(tid, kind)
            except Exception as exc:        # noqa: BLE001
                self._err(exc)
                return
            if data.get("error"):
                # 「没配 key」是配置问题，不是网关故障：502 会把用户引到
                # 「TMDB 挂了」的方向去查，实际只要往 .env 里填一把 key。
                # bad=True 是「你传的 id 不是数字」，那是客户端错误，回 400。
                if data.get("bad"):
                    self._json(data, 400)
                elif "未配置" in str(data.get("error")):
                    self._json({"error": "还没配置 TMDB API key（.env 里的 "
                                         "TMDB_API_KEY），这一页取不到内容"}, 503)
                else:
                    self._json(data, 502)
            else:
                self._json(data)
            return

        if path == "/api/tasks":
            # 后台任务进度（删除/移动这类长活）。前端每 700ms 问一次。
            # ★ 不能叫 /api/jobs：那个路径早就是「下载进度面板」的接口了。
            _qs = urllib.parse.parse_qs(parsed.query or "")
            _jid = (_qs.get("id") or [""])[0].strip()
            if _jid:
                _j = _job_get(_jid)
                if not _j:
                    self._json({"ok": False,
                                "error": "没有这个任务（可能已过期）"}, 404)
                else:
                    self._json({"ok": True, "job": _j})
                return
            self._json({"ok": True, "jobs": _jobs_recent()})
            return

        if path == "/api/resources/files":
            # 单条资源的文件级追踪明细（供运维页展开查看移动/删除/忽略状态并逐个「补 / 忽略」）
            rid = (qs.get("id") or qs.get("resource_id") or [""])[0].strip()
            if not rid:
                self._json({"ok": False, "error": "缺少 id"}, 400)
                return
            try:
                ledger = resource_ledger.get_default_ledger()
                item = ledger.get_resource(rid)
                if not item:
                    self._json({"ok": False, "error": "未找到该资源"}, 404)
                    return
                files = ledger.get_file_tracks(rid)
                self._json({"ok": True, "item": item, "files": files})
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/resources/delete-preview":
            rid = (qs.get("id") or [""])[0].strip()
            if not rid:
                self._json({"ok": False, "error": "缺少资源 ID"}, 400)
                return
            try:
                ledger = resource_ledger.get_default_ledger()
                plan = resource_sync.collect_delete_plan(ledger, rid, organizer_mod=organizer)
                if not plan:
                    self._json({"ok": False, "error": "找不到该资源"}, 404)
                    return
                item = plan["item"]
                save_p = str(plan.get("save_path") or "")
                vault_p = str(plan.get("vault_path") or "")
                media_files = []
                media_dirs = set()
                for mf in (plan.get("media_files") or []):
                    mp = str(mf.get("container_path") or "")
                    if mp:
                        media_dirs.add(to_host_path(os.path.dirname(mp)))
                        media_files.append({
                            "path": to_host_path(mp),
                            "name": mf.get("name") or os.path.basename(mp),
                            "size": int(mf.get("size") or 0),
                            "exists": bool(mf.get("exists")),
                        })
                self._json({
                    "ok": True,
                    "name": item.get("display_name") or item.get("name") or rid,
                    "qb_exists": bool(int(item.get("qb_exists") or 0)),
                    "qb_name": item.get("name") or "",
                    "total_size": int(item.get("total_size") or 0),
                    "save_path": to_host_path(save_p) if save_p else "",
                    "save_exists": bool(save_p and os.path.exists(save_p)),
                    "vault_path": to_host_path(vault_p) if vault_p else "",
                    "vault_exists": bool(vault_p and os.path.exists(vault_p)),
                    "media_dirs": sorted(media_dirs)[:20],
                    "media_count": len(media_files),
                    "media_files": media_files[:60],
                })
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/resources":
            # 资源账本读路径（毫秒级，只读 SQLite，不扫盘、不打 PT API）
            q_ = urllib.parse.parse_qs(parsed.query)
            st = (q_.get("status") or ["all"])[0]
            site = (q_.get("site") or ["all"])[0]
            kw = (q_.get("q") or [""])[0]
            inc_ign = (q_.get("include_ignored") or [""])[0] in ("1", "true", "yes")
            seed_st = (q_.get("seed") or [""])[0]     # L3 取证结果二次筛选
            try:
                ledger = resource_ledger.get_default_ledger()
                res = ledger.list_resources(
                    status=st, site=site, q=kw, include_ignored=inc_ign,
                    seed_state=seed_st)
                # 顺带附上校验队列里的 hash（只读内存 pending，不打重请求），行内可直接显示「已排队」
                try:
                    pending_h = [str(x.get("hash") or "").lower()
                                 for x in (seedguard.pending_rechecks() or []) if x.get("hash")]
                except Exception:  # noqa: BLE001
                    pending_h = []
                res["recheck_pending"] = pending_h
                self._json(res)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/doctor":
            # 一条命令回答「现在到底哪里不对」（B27）。只读；带 30 秒缓存 ——
            # 体检里要探 11 个盘根、读两份备份、问一次 qB，不能每开一次页面就算一遍。
            try:
                q_ = urllib.parse.parse_qs(parsed.query)
                force = (q_.get("force") or [""])[0] in ("1", "true", "yes")
                deep = (q_.get("deep") or [""])[0] in ("1", "true", "yes")
                self._json(_doctor_report(force=force, deep=deep))
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/state/write":
            # 落盘加固的自检（B4c）：写了几次、失败几次、读回校验拦下几次，
            # 以及**现在**那份 organized.json 的 sha256 与 sidecar 是否一致。
            # 只读、只读两个小文件，随便问。
            try:
                self._json({
                    "ok": True,
                    "stats": organizer.save_stats(),
                    "fsync": bool(organizer.STATE_FSYNC),
                    "verify_write": bool(organizer.STATE_VERIFY_WRITE),
                    "state_file": organizer.STATE_FILE,
                    "sha": organizer.state_sha_status(organizer.STATE_FILE),
                    "last_fail": dict(organizer._SAVE_FAIL or {}),
                })
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/state/backups":
            # 备份体检（B24）：备份如果从没验过，等于没有备份。只读、只看最近几份，
            # 结果缓存 5 分钟 —— 一天问一次就够了，别让它变成新的全盘扫描。
            try:
                q_ = urllib.parse.parse_qs(parsed.query)
                force = (q_.get("force") or [""])[0] in ("1", "true", "yes")
                self._json(_state_backup_status(force=force))
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/health/storage":
            # 存储健康（B7）：盘还在不在、读不读得出来。2026-11-26 H: 盘出现介质级
            # 读取错误时，os.path.exists 安静地返回 False，界面上根本看不出「是盘坏了」
            # 还是「文件真没了」；这个接口把「读不出来」变成明确状态。
            # ?force=1 绕过 30 秒缓存（修完盘、插回 USB 之后想立刻确认时用）。
            try:
                q_ = urllib.parse.parse_qs(parsed.query)
                force = (q_.get("force") or [""])[0] in ("1", "true", "yes")
                h = storage_health.storage_health(organizer, force=force)
                h["line"] = storage_health.summary_line(h)
                h["state"] = organizer.state_health()      # B11 状态文件只读保护
                self._json(h)
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/state/health":
            # 状态文件可写性（B11）：读不出来且没快照可用时进入只读保护，
            # 写接口一律 503。界面靠它显示红条，人靠它知道「先去修盘」。
            try:
                self._json({"ok": True, **organizer.state_health()})
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/disks":
            # 下载保存盘选项（B8）+ 运维页多盘管理（增删/停写/换路径/待重启差异）
            try:
                dc = brush.disk_choices()
                cfg = disk_manager.load_config(
                    organizer.DISKS, HOST_DISK_ROOTS,
                    state_dir=organizer.STATE_DIR, auto_init=True)
                diff = disk_manager.compute_diff(cfg, organizer.DISKS, HOST_DISK_ROOTS)
                cfg_by_id = diff["config_by_id"]
                pend_by_id = diff["pending_by_id"]
                for dk in dc.get("disks") or []:
                    did = dk.get("id") or ""
                    hr = to_host_path(dk.get("root") or "")
                    c = cfg_by_id.get(did)
                    dk["host_root"] = hr
                    dk["drive"] = (hr[0].upper() if len(hr) >= 2 and hr[1] == ":" else "")
                    dk["primary"] = bool((c and c.get("primary")) or did == "d1" or dk.get("root") == "/data")
                    dk["mode"] = (c.get("mode") if c else dk.get("mode") or "rw")
                    dk["writable"] = dk["mode"] != "ro"
                    if c and c.get("label"):
                        dk["label"] = c["label"]
                    dk["pending_action"] = pend_by_id.get(did) or ""
                    if dk["pending_action"] == "path_change" and c:
                        dk["pending_host_path"] = c.get("host_path") or ""
                dc["pending_disks"] = diff["pending_adds"]
                dc["pending_restart"] = diff["pending_restart"]
                dc["pending_changes"] = diff["pending_changes"]
                dc["apply_cmd"] = ".\\apply-disks.bat"
                dc["media_default"] = organizer.get_media_disk_pref()
                self._json({"ok": True, **dc})
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/disks/impact":
            try:
                q_ = urllib.parse.parse_qs(parsed.query)
                did = (q_.get("id") or [""])[0].strip().lower()
                if not did:
                    self._json({"ok": False, "error": "缺少磁盘 id"}, 400)
                    return
                ledger = resource_ledger.get_default_ledger()
                imp = disk_manager.inspect_disk_impact(
                    did, organizer, ledger=ledger, qb_client=QB_CLIENT,
                    state_dir=organizer.STATE_DIR)
                self._json({"ok": True, **imp})
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/health/smart":
            # 宿主机温度 + SMART 巡检结果（tools/disk-smart-watch.ps1 定期写入 STATE_DIR/smart_health.json）
            fp = os.path.join(organizer.STATE_DIR, "smart_health.json")
            if not os.path.isfile(fp):
                self._json({"ok": True, "available": False, "disks": [], "alerts": []})
                return
            try:
                with open(fp, "r", encoding="utf-8-sig") as fh:
                    data = json.load(fh)
                if not isinstance(data, dict):
                    data = {}
                # 实时重算 level：坏扇区按「签收基线」(smart_ack.json) 判定，而不是累计值，
                # 这样前端点「标记已处理」后不用等下一轮巡检就能当场变绿。
                ack = {}
                ack_fp = os.path.join(organizer.STATE_DIR, "smart_ack.json")
                if os.path.isfile(ack_fp):
                    try:
                        with open(ack_fp, "r", encoding="utf-8-sig") as fh2:
                            ack = json.load(fh2) or {}
                    except (OSError, ValueError):
                        ack = {}
                for d in (data.get("disks") or []):
                    bus = str(d.get("bus") or "")
                    crit_t = 75 if bus == "NVMe" else 60
                    warn_t = 68 if bus == "NVMe" else 55
                    temp = d.get("temp")
                    unc = int(d.get("read_err_unc") or 0)
                    base = 0
                    ent = ack.get(str(d.get("device_id") or ""))
                    if isinstance(ent, dict):
                        base = int(ent.get("acked_unc") or 0)
                    elif isinstance(ent, (int, float)):
                        base = int(ent)
                    if (temp is not None and temp >= crit_t) or str(d.get("health") or "") != "Healthy":
                        d["level"] = "crit"
                    elif unc > base:
                        d["level"] = "alert"
                    elif temp is not None and temp >= warn_t:
                        d["level"] = "warn"
                    elif unc > 0:
                        d["level"] = "handled"
                    else:
                        d["level"] = "ok"
                data["ok"] = True
                data["available"] = True
                self._json(data)
            except Exception as exc:            # noqa: BLE001
                self._json({"ok": False, "available": False, "error": str(exc), "disks": []})
            return

        if path == "/api/pt/stats":
            # 站方统计交叉验证（B30）：站方 `/api/member/profile` 的累计上传 vs 本机
            # qB 里馒头种的上传之和。只回答一个问题 —— **站方有没有把上传记到你账上**。
            # 拿不到就回 unknown（没登录态/站方不通），绝不写成「做种异常」。
            # ?force=1 立刻重新采样（默认 10 分钟内不重复问站方，避免触发频率限制）。
            try:
                q_ = urllib.parse.parse_qs(parsed.query)
                force = (q_.get("force") or [""])[0] in ("1", "true", "yes")
                r_ = pt_stats.check(qb_client=QB_CLIENT,
                                    min_gap=0 if force else pt_stats.DEFAULT_MIN_GAP)
                r_["brief"] = pt_stats.brief(r_)
                self._json(r_)
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/library/twins":
            # 媒体库 inode 索引的体检（B40）：建了没有、多少组、上次建用了多久。
            # 只读；真要列孪生明细走 /api/ledger/shadow-delete?twins=1。
            try:
                self._json({"ok": True, **organizer.twin_stats()})
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/io":
            # 磁盘忙不忙（C3）：现在在扫什么、扫了多久、用户动作是否在进行。
            # 前端据此显示「盘忙，正在后台统计」，避免用户把「慢」当成「坏了」。
            try:
                self._json({"ok": True, **organizer.io_busy()})
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/seed/recheck":
            # 重校验队列（2026-11-27）：qB 自己不给校验排队，几个大种同时 check
            # 会把 9P 打满（实测 5 个并发时全量测试从 6 分钟拖到 28 分钟）。
            # 这个接口只读：谁在跑、谁排队、盘空不空。
            try:
                self._json(seedguard.recheck_queue(QB_CLIENT))
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/seed/stranded":
            # 「盘上其实齐了、qB 却停着」的种子（只读报告）。事故恢复里这类最多：
            # 文件都在，状态停在 stoppedDL/missingFiles，做种收益白丢。
            q_ = urllib.parse.parse_qs(parsed.query)
            try:
                self._json(seedguard.resume_stranded(
                    QB_CLIENT, dry_run=True,
                    limit=int((q_.get("limit") or ["50"])[0] or 50)))
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/seed/health":
            # 做种健康（只读）：每个种子能不能连馒头做种 + 文件齐不齐。
            # 30 秒缓存，界面 15 秒一刷也不会把 qB 问出火。
            q_ = urllib.parse.parse_qs(parsed.query)
            try:
                self._json(seedguard.health(fresh=(q_.get("fresh") or [""])[0]
                                            in ("1", "true", "yes")))
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/seed/status":
            # 体检进度 + 仓库现状（前端 2 秒轮询一次；仓库那边只读目录，很轻）
            out = {"ok": True, "job": seedguard.job_status()}
            try:
                out["bank"] = seedguard.bank_status()
            except Exception as exc:      # noqa: BLE001 仓库不可读不该拖垮进度
                out["bank"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            self._json(out)
            return

        if path == "/api/brush/netcheck":
            try:
                _force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
                self._json(brush.netcheck(force=_force))
            except Exception as exc:      # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/brush/qb-tune":
            try:
                self._json(brush.qb_tune_inspect())
            except Exception as exc:      # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/brush/status":
            try:
                st = brush.status()
                # 「过去 10 分钟真实发了几个馒头请求」—— 排查限流时说数，不靠猜。
                # 正常情况刷流一轮只该有 1 个请求（分区交替），明显更多就说明
                # 又有地方在放大请求了。
                try:
                    st["mteam_req"] = mteam_req_stats()
                except Exception:      # noqa: BLE001
                    pass
                # 馒头保活登录的状态（见 tools/mteam_login.py）：卡片随刷流页
                # 一起刷新，省掉页面再开一条轮询。纯内存读，不打网络。
                try:
                    st["mteam_login"] = mteam_login.status()
                except Exception:      # noqa: BLE001
                    pass
                self._json(st)
            except Exception as exc:      # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/brush/candidates":
            # 候选池：默认复用 brush 内部的 60 秒缓存（切页秒开），只有显式带 ?force=1
            # （用户手动点「刷新」）才跳过打分缓存重算；带 ?all=1 时保留同批缓存里的全部免费种。
            try:
                _force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
                _all = (qs.get("all") or [""])[0] in ("1", "true", "yes")
                rows = brush.candidates(force=_force, include_all=_all)
                left, level = mteam_throttle_state()
                if left > 0 and not rows:
                    self._json({"rows": [], "error": "馒头限流中",
                                "retry_after": int(round(left)),
                                "level": level}, 429)
                    return
                strict_cnt = sum(1 for r in rows if r.get("strict", True))
                self._json({"rows": rows, "count": len(rows), "strict_count": strict_cnt,
                            "pages": brush.pages_loaded()})
            except MteamThrottled as exc:
                left, level = mteam_throttle_state()
                self._json({"rows": [], "error": str(exc),
                            "retry_after": int(round(left)),
                            "level": level}, 429)
            except Exception as exc:      # noqa: BLE001
                self._json({"rows": [], "error": f"{type(exc).__name__}: {exc}"}, 502)
            return

        if path == "/api/mteam/account":
            try:
                self._json(mteam_account())
            except Exception as exc:      # noqa: BLE001
                self._json({"error": f"{type(exc).__name__}: {exc}"}, 502)
            return

        if path == "/api/mteam/login":
            # 馒头保活登录的**状态**（不触发登录）。真正的登录是 POST 同一个路径。
            try:
                self._json(mteam_login.status())
            except Exception as exc:      # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/mteam/cards/overview":
            try:
                mteam_cards.configure(key_getter=lambda: MTEAM_API_KEY, hosts_getter=lambda: MTEAM_HOSTS)
                force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
                self._json(mteam_cards.get_overview(force=force))
            except Exception as exc:      # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 502)
            return

        if path == "/api/mteam/cards/inventory":
            try:
                mteam_cards.configure(key_getter=lambda: MTEAM_API_KEY, hosts_getter=lambda: MTEAM_HOSTS)
                page = int((qs.get("page") or ["1"])[0] or 1)
                size = int((qs.get("size") or ["50"])[0] or 50)
                rarity = (qs.get("rarity") or [""])[0]
                kw = (qs.get("keyword") or [""])[0]
                only_tr = (qs.get("only_tradeable") or [""])[0] in ("1", "true", "yes")
                force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
                self._json(mteam_cards.get_inventory(page=page, size=size, rarity=rarity, keyword=kw, only_tradeable=only_tr, force=force))
            except Exception as exc:      # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 502)
            return

        if path == "/api/mteam/cards/market":
            try:
                mteam_cards.configure(key_getter=lambda: MTEAM_API_KEY, hosts_getter=lambda: MTEAM_HOSTS)
                page = int((qs.get("page") or ["1"])[0] or 1)
                size = int((qs.get("size") or ["50"])[0] or 50)
                rarity = (qs.get("rarity") or [""])[0]
                kw = (qs.get("keyword") or [""])[0]
                sort = (qs.get("sort") or [""])[0]
                side = (qs.get("side") or [""])[0]
                force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
                self._json(mteam_cards.get_market(page=page, size=size, rarity=rarity, keyword=kw, sort=sort, side=side, force=force))
            except Exception as exc:      # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 502)
            return

        if path == "/api/mteam/cards/orderbook":
            try:
                mteam_cards.configure(key_getter=lambda: MTEAM_API_KEY, hosts_getter=lambda: MTEAM_HOSTS)
                fid = (qs.get("filmId") or [""])[0]
                rar = (qs.get("rarity") or [""])[0]
                prov = (qs.get("provenance") or ["real"])[0] or "real"
                force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
                self._json(mteam_cards.get_orderbook(fid, rar, prov, force=force))
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:      # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 502)
            return

        if path == "/api/mteam/cards/myorders":
            try:
                mteam_cards.configure(key_getter=lambda: MTEAM_API_KEY, hosts_getter=lambda: MTEAM_HOSTS)
                page = int((qs.get("page") or ["1"])[0] or 1)
                size = int((qs.get("size") or ["50"])[0] or 50)
                force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
                self._json(mteam_cards.get_my_orders(page=page, size=size, force=force))
            except Exception as exc:      # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 502)
            return

        if path == "/api/mteam/cards/batch-status":
            self._json({"ok": True, "batch": mteam_cards.get_batch_status()})
            return

        if path == "/api/mteam/cards/rarity-avg":
            try:
                mteam_cards.configure(key_getter=lambda: MTEAM_API_KEY, hosts_getter=lambda: MTEAM_HOSTS)
                raw_r = (qs.get("rarities") or [""])[0]
                rars = [x.strip().upper() for x in raw_r.split(",") if x.strip()] if raw_r else None
                force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
                self._json(mteam_cards.get_rarity_floors(rarities=rars, force=force))
            except Exception as exc:      # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 502)
            return

        if path == "/api/hot":
            # 热门页的单个榜单。前端每个板块一次请求、滚到才拉（见 loadHotBoard），
            # 所以这里只做「一榜 20 条」，不做多榜聚合。
            board = (qs.get("board") or [""])[0].strip()
            page = (qs.get("page") or ["1"])[0].strip()
            if not board:
                self._json({"error": "缺少 board"}, 400)
                return
            if board not in organizer.HOT_BOARDS:      # 白名单，别把任意路径透给 TMDB
                self._json({"error": "未知榜单：" + board}, 400)
                return
            try:
                data = organizer.tmdb_hot_board(board, page)
            except Exception as exc:        # noqa: BLE001
                self._err(exc)
                return
            if data.get("error"):
                # 「没配 key」是配置问题，不是网关故障：502 会把用户引到
                # 「TMDB 挂了」的方向去查，实际只要往 .env 里填一把 key。
                # bad=True 是「你传的 id 不是数字」，那是客户端错误，回 400。
                if data.get("bad"):
                    self._json(data, 400)
                elif "未配置" in str(data.get("error")):
                    self._json({"error": "还没配置 TMDB API key（.env 里的 "
                                         "TMDB_API_KEY），这一页取不到内容"}, 503)
                else:
                    self._json(data, 502)
            else:
                self._json(data)
                try:
                    _warm_posters(data.get("items"))
                except Exception:      # noqa: BLE001
                    pass
            return

        if path == "/api/tmdb/season":
            # 详情页「分集」区块：点哪季才拉哪季（不预取，20 多季的剧会变成几十个请求）。
            tid = (qs.get("id") or [""])[0].strip()
            sn = (qs.get("n") or [""])[0].strip()
            if not tid or not sn:
                self._json({"error": "缺少 id 或 n"}, 400)
                return
            try:
                sn = int(sn)
            except ValueError:
                self._json({"error": "n 必须是整数季号"}, 400)
                return
            try:
                data = organizer.tmdb_season(tid, sn)
            except Exception as exc:        # noqa: BLE001
                self._err(exc)
                return
            if data.get("error"):
                # 「没配 key」是配置问题，不是网关故障：502 会把用户引到
                # 「TMDB 挂了」的方向去查，实际只要往 .env 里填一把 key。
                # bad=True 是「你传的 id 不是数字」，那是客户端错误，回 400。
                if data.get("bad"):
                    self._json(data, 400)
                elif "未配置" in str(data.get("error")):
                    self._json({"error": "还没配置 TMDB API key（.env 里的 "
                                         "TMDB_API_KEY），这一页取不到内容"}, 503)
                else:
                    self._json(data, 502)
            else:
                self._json(data)
            return

        if path == "/api/tmdb/details":
            # 发现页预取：一次把一屏卡片的详情算好，流式吐回（见 detail_stream）。
            # ids=movie:693134,tv:1399 —— kind 缺省按 movie，非数字 id 直接丢。
            raw = ",".join(qs.get("ids") or [])
            pairs, seen = [], set()
            for part in raw.split(","):
                part = part.strip()
                if not part:
                    continue
                kind, _, tid = part.partition(":")
                kind = "tv" if kind.strip().lower() in ("tv", "tvshows", "series") else "movie"
                tid = tid.strip()
                if not tid.isdigit() or (kind, tid) in seen:
                    continue
                seen.add((kind, tid))
                pairs.append((kind, tid))
                if len(pairs) >= _DETAIL_BATCH_MAX:
                    break
            if not pairs:
                self._json({"error": "缺少 ids"}, 400)
                return
            _c = threading.Event()
            self._ndjson(detail_stream(pairs, cancel=_c), cancel=_c)
            return

        if path == "/api/meta/batch":
            # 搜索页预取：前 20 条结果的识别结果，流式吐回。
            # 用 t=a&t=b 重复参数（片名里可能有逗号，不能按逗号切）。
            ts = []
            for v in (qs.get("t") or []):
                v = (v or "").strip()[:200]
                if v and v not in ts:
                    ts.append(v)
                if len(ts) >= _META_BATCH_MAX:
                    break
            if not ts:
                self._json({"error": "缺少 t"}, 400)
                return
            want_jav = (qs.get("jav") or ["1"])[0].strip().lower() not in ("0", "false", "no")
            _c = threading.Event()
            self._ndjson(meta_batch_stream(ts, cancel=_c, jav=want_jav), cancel=_c)
            return

        if path == "/api/jav/detail":
            # 番号完整详情（供搜片 / 刷流 / 候选区二次打开弹窗用，命中本地 7 天缓存秒回）
            raw_code = (qs.get("code") or [""])[0].strip().upper()
            norm_code = jav_meta.extract_code(raw_code)
            if not norm_code:
                self._json({"ok": False, "error": "番号格式不对"}, 400)
                return
            try:
                jm = jav_meta.get_meta(norm_code)
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
                return
            if not jm or not jm.get("title"):
                self._json({"ok": False, "error": f"未找到番号 {norm_code}"}, 404)
                return
            qcode = urllib.parse.quote(norm_code)
            samples = [
                f"/api/jav/sample?code={qcode}&i={i}"
                for i in range(min(len(jm.get("samples") or []), 12))
            ]
            # 顺带核对是否已在 adult/movies 片库中
            in_lib = False
            lib_actress = ""
            lib_rel = ""
            try:
                for it in (adult_movies_list().get("items") or []):
                    if (it.get("code") or "").upper() == norm_code:
                        in_lib = True
                        acts0 = it.get("actresses") or []
                        lib_actress = acts0[0] if acts0 else "未知"
                        lib_rel = it.get("rel") or ""
                        break
            except Exception:
                pass
            self._json({
                "ok": True,
                "code": norm_code,
                "title": jm.get("title") or norm_code,
                "title_full": jm.get("title_full") or "",
                "date": jm.get("date") or "",
                "length": jm.get("length") or "",
                "director": jm.get("director") or "",
                "maker": jm.get("maker") or "",
                "label": jm.get("label") or "",
                "series": jm.get("series") or "",
                "actresses": jm.get("actresses") or [],
                "genres": jm.get("genres") or [],
                "poster_url": f"/api/jav/poster?code={qcode}",
                "fanart_url": f"/api/jav/fanart?code={qcode}",
                "samples": samples,
                "in_lib": in_lib,
                "lib_actress": lib_actress,
                "lib_rel": lib_rel,
            })
            return

        if path == "/api/jav/fanart":
            raw_code = (qs.get("code") or [""])[0].strip().upper()
            norm_code = jav_meta.extract_code(raw_code)
            if not norm_code:
                self._send(400, "番号不对", "text/plain; charset=utf-8", cache="no-store")
                return
            try:
                p = jav_meta.get_fanart_path(norm_code)
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
                return
            if not p:
                self._send(404, "没有封面", "text/plain; charset=utf-8", cache="no-store")
                return
            try:
                with open(p, "rb") as fh:
                    data = fh.read()
            except OSError:
                self._send(404, "读不到封面", "text/plain; charset=utf-8", cache="no-store")
                return
            self._send(200, data, _sniff_image_type(data), cache="public, max-age=604800, immutable")
            return

        if path == "/api/jav/sample":
            raw_code = (qs.get("code") or [""])[0].strip().upper()
            norm_code = jav_meta.extract_code(raw_code)
            try:
                idx = int((qs.get("i") or ["0"])[0])
            except (TypeError, ValueError):
                idx = -1
            quality = (qs.get("q") or ["thumb"])[0].strip().lower()
            if quality not in ("thumb", "full"):
                quality = "thumb"
            if not norm_code or idx < 0 or idx > 20:
                self._send(400, "参数不对", "text/plain; charset=utf-8", cache="no-store")
                return
            try:
                p = jav_meta.get_sample_path(norm_code, idx, quality=quality)
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
                return
            if not p:
                self._send(404, "没有剧照", "text/plain; charset=utf-8", cache="no-store")
                return
            try:
                with open(p, "rb") as fh:
                    data = fh.read()
            except OSError:
                self._send(404, "读不到剧照", "text/plain; charset=utf-8", cache="no-store")
                return
            self._send(200, data, _sniff_image_type(data), cache="public, max-age=604800, immutable")
            return

        if path == "/api/jav/poster":
            # JAV 番号竖版海报：jav_meta 下载 JavBus 封面 → 裁右半 → 落盘缓存后直出。
            # code 先过 extract_code 校验并归一化，只有合法番号才放行（顺带挡住路径穿越）。
            raw_code = (qs.get("code") or [""])[0].strip().upper()
            norm_code = jav_meta.extract_code(raw_code)
            if not norm_code:
                self._send(400, "番号不对", "text/plain; charset=utf-8", cache="no-store")
                return
            want_refresh = (qs.get("refresh") or ["0"])[0].strip().lower() in ("1", "true", "yes")
            try:
                p = jav_meta.get_poster_path(norm_code, refresh=want_refresh)
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
                return
            if not p:
                self._send(404, "没有封面", "text/plain; charset=utf-8", cache="no-store")
                return
            try:
                with open(p, "rb") as fh:
                    data = fh.read()
            except OSError:
                self._send(404, "读不到封面", "text/plain; charset=utf-8", cache="no-store")
                return
            cache_hdr = "no-store" if want_refresh else "public, max-age=604800, immutable"
            self._send(200, data, _sniff_image_type(data), cache=cache_hdr)
            return

        if path == "/api/preview/status":
            self._json(preview_status((qs.get("task") or [""])[0]))
            return

        if path == "/api/preview/img":
            code, ctype, out = preview_image((qs.get("task") or [""])[0])
            if ctype:
                self._send(code, out, ctype, cache="no-store")
            else:
                self._json(out, code)
            return

        if path == "/api/poster":
            # 服务端转发 TMDB 海报：带缓存 + 失败兜底占位图，避免浏览器直连慢/被墙时一直转圈。
            # 只放行 image.tmdb.org，杜绝 SSRF。
            u = (qs.get("u") or [""])[0].strip()
            if not u.startswith("https://image.tmdb.org/"):
                self._send(400, "只允许 image.tmdb.org", "text/plain; charset=utf-8")
                return
            try:
                data, _, ctype, ok = poster_proxy(u)
                # 拿不到真图时给的是占位图，绝不能让它按一周缓存住：缓存了就等于
                # 这张海报在浏览器里被永久钉死，服务端后来拉到了也刷不出来。
                cache = "public, max-age=604800, immutable" if ok else "no-store"
                self._send(200, data, ctype, cache=cache)
            except Exception as exc:
                self._send(500, f"{type(exc).__name__}: {exc}", "text/plain; charset=utf-8")
            return

        if path == "/api/search":
            q = (qs.get("q") or [""])[0].strip()
            if not q:
                self._json({"error": "缺少关键词"}, 400)
                return
            try:
                # ★ 硬预算：这个接口是「一次性拿全量」，Prowlarr 对单个慢索引器
                #   能拖满 30 秒（实测一次 32.8 秒）。对外开放后它就是个能被反复
                #   触发的慢通道，所以超时先回话，别让线程和上游连接一直挂着。
                pool = ThreadPoolExecutor(max_workers=1)
                try:
                    fut = pool.submit(search_all, q)
                    try:
                        results, errors, resolved = fut.result(timeout=SEARCH_DEADLINE)
                    except FuturesTimeout:
                        self._json({"query": q, "count": 0, "results": [],
                                    "errors": ["检索超过 %d 秒仍未返回，"
                                               "请改用流式接口 /api/search/stream"
                                               % SEARCH_DEADLINE],
                                    "resolved": None,
                                    "sources": [s["name"] for s in PT_REGISTRY.list_sources()]}, 504)
                        return
                finally:
                    pool.shutdown(wait=False)
                self._json({"query": q, "count": len(results),
                            "results": results, "errors": errors,
                            "resolved": resolved,
                            "sources": [s["name"] for s in PT_REGISTRY.list_sources()]})
            except Exception as exc:
                self._json({"error": f"检索失败：{type(exc).__name__}"}, 502)
            return

        if path == "/api/search/stream":
            q = (qs.get("q") or [""])[0].strip()
            if not q:
                self._json({"error": "缺少关键词"}, 400)
                return
            # src=1,5,mteam —— 用户勾选的源；不传 / 传 all = 默认源集（不含成人分区）
            raw_src = (qs.get("src") or [""])[0].strip()
            only = None
            if raw_src and raw_src != "all":
                only = [x for x in raw_src.split(",") if x.strip()]
            tmdb_id = (qs.get("tmdb_id") or qs.get("tmdb") or [""])[0].strip() or None
            kind = (qs.get("kind") or [""])[0].strip() or None
            self._stream_search(q, only, tmdb_id=tmdb_id, kind=kind)
            return

        if path == "/api/torrents":
            # 「重下 / 换下载目录」的种子下拉：不筛的全量（见 torrents_payload）。
            try:
                items = torrents_payload()
                self._json({"ok": True, "total": len(items), "items": items})
            except Exception as exc:
                self._err(exc)
            return
        if path == "/api/jobs":
            try:
                # organizer：主循环健康（哪一段一直失败 / 多久没跑过一轮）。
                # 放在这里而不是只在 /api/ping，是因为这个接口本来就 3 秒轮询一次，
                # 页面不用为「扫描是不是停了」额外发请求。
                self._json({"jobs": jobs_payload(), "total": _JOBS_TOTAL["n"], "qbtotal": _JOBS_TOTAL.get("qb", 0),
                            "organizer": organizer.loop_health()})
            except Exception as exc:
                self._json({"jobs": [], "error": f"{type(exc).__name__}: {exc}"})
            return

        if path == "/api/organized":
            try:
                # limit 可调：默认 500。以前写死 20，史诗剧一攒集就把旧记录挤没了。
                try:
                    lim = int((qs.get("limit") or ["0"])[0] or 0)
                except (TypeError, ValueError):
                    lim = 0
                lim = max(1, min(5000, lim)) if lim else 500
                data = organizer.snapshot(limit=lim)
                data["paths"] = dict(organizer.KIND_DIRS)
                data["paths"]["downloads"] = organizer.DL_DIR
                data["jellyfin_ok"] = bool(organizer.JF_KEY)
                self._json(data)
            except Exception as exc:
                self._json({"total": 0, "pending": 0, "recent": [],
                            "error": f"{type(exc).__name__}: {exc}"})
            return

        if path == "/api/match/search":
            # 手动识别：搜 TMDB 候选。
            # q= 是用户手打的词；raw= 是发布名（没改词时直接用），由服务端按
            # 同一套 parse_release 洗一遍 —— 前端不必再实现一遍猜片名的逻辑，
            # 也就不会出现「界面里搜的是 A、识别链里找的是 B」这种分裂。
            q = (qs.get("q") or [""])[0].strip()
            raw = (qs.get("raw") or [""])[0].strip()
            kind = (qs.get("kind") or [""])[0].strip()
            guessed = ""
            items, used = [], q
            if q:
                cands = [q]
            elif raw:
                cands = _match_queries(raw)
                if not cands:
                    cands = [raw]
            else:
                cands = []
            try:
                for cand in cands:
                    got = tmdb_match_search(cand, kind)
                    if got:
                        items, used = got, cand
                        break
            except Exception as exc:       # noqa: BLE001
                self._json({"ok": False, "q": q or raw, "items": [],
                            "error": f"{type(exc).__name__}: {exc}"}, 502)
                return
            if raw and not q:
                try:
                    guessed = (parse_release(raw).get("year") or "").strip()
                except Exception:          # noqa: BLE001
                    guessed = ""
            self._json({"ok": True, "q": used, "year": guessed, "items": items})
            return

        if path == "/api/jf/sync":
            # 只读：查后台同步的进度。触发在 POST（见 do_POST 同名分支）。
            # 前端点完「同步 Jellyfin」就轮询这里，别让按钮/请求卡在 15 秒的等待上。
            src = (qs.get("src", [""])[0] or "").strip()
            if not src:
                self._json({"ok": False, "error": "缺少 src"}, 400)
                return
            rec = organizer.get_entry(src) or {}
            target = rec.get("target") or ""
            if not target:
                self._json({"ok": False, "error": "这条记录没有入库路径（还没入库？）"}, 404)
                return
            st = organizer.jf_sync_status(target)
            st["target"] = target
            self._json(st)
            return

        if path == "/jf":
            # 入库页 / 成人浏览「▶」的统一出口：302 直达 Jellyfin 的影片/视频详情页。
            # 支持多维定位：id（直达 0ms）> tmdb（电影/剧集 100% 精准）> path（成人/具体文件精准匹配）> 片名/年份 > 搜索兜底。
            jf_direct_id = (qs.get("id") or [""])[0].strip()
            t = (qs.get("t") or [""])[0].strip()
            y = (qs.get("y") or [""])[0].strip()
            tmdb = (qs.get("tmdb") or [""])[0].strip()
            kind = (qs.get("kind") or [""])[0].strip()
            mpath = (qs.get("path") or [""])[0].strip()

            raw_host = (self.headers.get("Host") or "").strip()
            scope = client_scope(self)
            base_root = (JELLYFIN_PUBLIC_URL or "").strip().rstrip("/")
            if not base_root and scope == "wan":
                proto = _forwarded_proto(self)
                base_root = (public_from_host(raw_host, proto) or "").rstrip("/")
            if not base_root:
                host = raw_host
                if ":" in raw_host and not raw_host.startswith("["):
                    hh, _, pp = raw_host.partition(":")
                    host = hh if pp.isdigit() else ""
                if not re.match(r"^[A-Za-z0-9](?:[A-Za-z0-9.\-]{0,62})$", host or ""):
                    host = "127.0.0.1"
                base_root = "http://%s:%s" % (host, HOST_PORT_JELLYFIN)
            base = base_root + "/web/"

            sid = jf_server_id()
            iid = jf_direct_id if re.match(r"^[0-9a-fA-F]{16,64}$", jf_direct_id) else ""
            if not iid:
                iid = jf_find_item_smart(title=t, year=y, tmdb_id=tmdb, kind=kind, media_path=mpath)
            if not iid and t:
                try:
                    guess = (parse_release(t).get("title") or "").strip()
                except Exception:          # noqa: BLE001
                    guess = ""
                if guess and guess != t:
                    iid = jf_find_item(guess, y)
                    if iid:
                        t = guess
            if iid:
                url = base + "#/details?id=%s&serverId=%s" % (iid, sid)
            elif t:
                url = base + "#/search?query=%s&serverId=%s" % (
                    urllib.parse.quote(t), sid)
            else:
                url = base + "#/home"
            self.send_response(302)
            self.send_header("Location", url)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path == "/api/library":
            # 入库页：记录聚成卡片（见 library_payload）。
            # adult=0 时不发成人条目 —— 「隐藏成人」是数据层隐藏，不是 CSS。
            try:
                adult = (qs.get("adult") or ["1"])[0] not in ("0", "false", "no")
                self._json(library_payload(include_adult=adult))
            except Exception as exc:            # noqa: BLE001
                self._json({"ok": False, "groups": [], "total": 0, "records": 0,
                            "error": f"{type(exc).__name__}: {exc}"}, 500)
            return

        if path.startswith("/api/jf/sub/"):
            # 外挂字幕短时直链：供 Infuse / VLC / VidHub / SenPlayer 通过 sub= 参数加载最新外挂字幕。
            pt = (qs.get("pt") or [""])[0].strip()
            sub_path = ""
            now = time.time()
            with _PLAY_TICKET_LOCK:
                rec = _PLAY_TICKETS.get(pt)
                if rec and rec[0] == "sub" and rec[2] > now:
                    sub_path = rec[1]
            if not sub_path or not os.path.isfile(sub_path):
                self._send(404, "找不到字幕文件", "text/plain; charset=utf-8", cache="no-store")
                return
            ext_l = os.path.splitext(sub_path)[1].lower()
            ct = {
                ".srt": "application/x-subrip; charset=utf-8",
                ".ass": "text/x-ssa; charset=utf-8",
                ".ssa": "text/x-ssa; charset=utf-8",
                ".vtt": "text/vtt; charset=utf-8",
            }.get(ext_l, "text/plain; charset=utf-8")
            try:
                with open(sub_path, "rb") as fh:
                    data = fh.read()
            except OSError:
                self._send(404, "读取字幕失败", "text/plain; charset=utf-8", cache="no-store")
                return
            self.send_response(200)
            self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "private, no-store")
            self.end_headers()
            if not getattr(self, "_head", False):
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            return

        if path == "/api/jf/stream" or path.startswith("/api/jf/stream/"):
            # 原画直连流代理：供 iOS 外部播放器（Infuse / VidHub / SenPlayer / VLC）通过短时票据直拉原画，
            # 支持 /api/jf/stream/<id>/<filename>.<ext>?pt=...（带扩展名路径对 Infuse/VidHub/SenPlayer 更友好），
            # 完整透传 Range / 206 / Content-Range / Accept-Ranges，不向客户端暴露 Jellyfin API Key。
            jid = (qs.get("id") or [""])[0].strip()
            url_fname = ""
            if path.startswith("/api/jf/stream/"):
                rest_parts = path[len("/api/jf/stream/"):].strip("/").split("/", 1)
                if not jid and rest_parts:
                    jid = rest_parts[0].strip()
                if len(rest_parts) > 1:
                    url_fname = urllib.parse.unquote(rest_parts[1]).strip()
            if not re.match(r"^[0-9a-fA-F]{16,64}$", jid) or not organizer.JF_KEY:
                self._send(404, "找不到视频", "text/plain; charset=utf-8", cache="no-store")
                return
            u = urllib.parse.urlparse(organizer.JF_URL)
            jhost = u.hostname or "jellyfin"
            jport = u.port or (443 if u.scheme == "https" else 8096)
            method = "HEAD" if getattr(self, "_head", False) else "GET"
            hdrs = {"Authorization": 'MediaBrowser Token="%s"' % organizer.JF_KEY}
            for k in ("Range", "If-Range", "If-None-Match", "If-Modified-Since"):
                v = self.headers.get(k)
                if v:
                    hdrs[k] = v
            try:
                self.connection.settimeout(STREAM_PROXY_TIMEOUT)
            except OSError:
                pass
            conn = (http.client.HTTPSConnection(jhost, jport, timeout=STREAM_PROXY_TIMEOUT)
                    if u.scheme == "https"
                    else http.client.HTTPConnection(jhost, jport, timeout=STREAM_PROXY_TIMEOUT))
            headers_sent = False
            try:
                conn.request(method, f"/Videos/{jid}/stream?static=true", headers=hdrs)
                r = conn.getresponse()
                self.send_response(r.status, r.reason)
                ct = (r.getheader("Content-Type") or "").strip()
                if (not ct or ct.lower() == "application/octet-stream") and url_fname:
                    ext_l = os.path.splitext(url_fname)[1].lower()
                    ct = {
                        ".mkv": "video/x-matroska",
                        ".mp4": "video/mp4",
                        ".m4v": "video/mp4",
                        ".mov": "video/quicktime",
                        ".webm": "video/webm",
                        ".ts": "video/mp2t",
                        ".m2ts": "video/mp2t",
                        ".avi": "video/x-msvideo",
                        ".wmv": "video/x-ms-wmv",
                    }.get(ext_l, ct or "application/octet-stream")
                if ct:
                    self.send_header("Content-Type", ct)
                has_accept_ranges = False
                for hname in ("Content-Length", "Content-Range", "Accept-Ranges",
                              "Content-Disposition", "ETag", "Last-Modified"):
                    hv = r.getheader(hname)
                    if hv:
                        if hname == "Accept-Ranges":
                            has_accept_ranges = True
                        self.send_header(hname, hv)
                if not has_accept_ranges:
                    self.send_header("Accept-Ranges", "bytes")
                self.send_header("Cache-Control", "private, no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                headers_sent = True
                if method != "HEAD":
                    while True:
                        chunk = r.read(STREAM_PROXY_CHUNK)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                self.close_connection = True
            except Exception as exc:           # noqa: BLE001
                if not headers_sent:
                    self._send(502, f"Jellyfin 流媒体代理失败：{type(exc).__name__}",
                               "text/plain; charset=utf-8", cache="no-store")
                else:
                    self.close_connection = True
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
            return

        if path == "/api/jf/poster":
            # 兜底海报：对 Jellyfin 中没有 TMDB ID 的电影/剧集，直接代理 Jellyfin 自身主海报
            jid = (qs.get("id") or [""])[0].strip()
            if not re.match(r"^[0-9a-fA-F]{16,64}$", jid) or not organizer.JF_KEY:
                self._send(404, "没有海报", "text/plain; charset=utf-8", cache="no-store")
                return
            try:
                req = urllib.request.Request(
                    f"{organizer.JF_URL}/Items/{jid}/Images/Primary?maxWidth=400&quality=88",
                    headers={"Authorization": 'MediaBrowser Token="%s"' % organizer.JF_KEY},
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    data = r.read()
                    ct = r.headers.get("Content-Type") or "image/jpeg"
                self._send(200, data, ct, cache="public, max-age=86400")
            except Exception:                  # noqa: BLE001
                self._send(404, "没取到图", "text/plain; charset=utf-8", cache="no-store")
            return

        if path == "/api/library/poster":
            # 卡片海报：按 tmdb_id 现查海报路径，再走 /api/poster 那套转发 + 落盘缓存。
            # 若 TMDB 不可达/无图且带了 jf_id，自动回落到 Jellyfin 本地海报，避免片库封面空白。
            k = (qs.get("k") or [""])[0]
            tid = (qs.get("id") or [""])[0]
            s = (qs.get("s") or ["w342"])[0]
            jf_fb = (qs.get("jf_id") or [""])[0].strip()
            if k not in ("movie", "tv") or not tid.isdigit():
                self._send(400, "参数不对", "text/plain; charset=utf-8")
                return
            if s not in ("w185", "w342", "w500", "w780"):
                s = "w342"

            def _try_jf_fallback():
                if not (jf_fb and organizer.JF_URL and organizer.JF_KEY):
                    return False
                try:
                    jurl = (organizer.JF_URL.rstrip("/")
                            + "/Items/%s/Images/Primary?fillWidth=420&quality=88"
                            % urllib.parse.quote(jf_fb))
                    jreq = urllib.request.Request(
                        jurl,
                        headers={"Authorization": f'MediaBrowser Token="{organizer.JF_KEY}"'},
                    )
                    with urllib.request.urlopen(jreq, timeout=5) as jr:
                        jdata = jr.read()
                        jct = jr.headers.get("Content-Type") or "image/jpeg"
                    if jdata:
                        self._send(200, jdata, jct, cache="public, max-age=3600")
                        return True
                except Exception:      # noqa: BLE001
                    return False
                return False

            try:
                p = lib_poster_path(k, tid)
                if not p:
                    if _try_jf_fallback():
                        return
                    self._send(404, "没有海报", "text/plain; charset=utf-8",
                               cache="no-store")
                    return
                data, _, ctype, ok = poster_proxy(
                    f"https://image.tmdb.org/t/p/{s}{p}")
                cache = "public, max-age=604800, immutable" if ok else "no-store"
                if not ok:
                    if _try_jf_fallback():
                        return
                    self._send(404, "没取到图", "text/plain; charset=utf-8",
                               cache=cache)
                    return
                self._send(200, data, ctype, cache=cache)
            except Exception as exc:            # noqa: BLE001
                if _try_jf_fallback():
                    return
                self._send(500, f"{type(exc).__name__}: {exc}",
                           "text/plain; charset=utf-8")
            return

        if path == "/api/owned/map":
            seeding = []
            try:
                ledger = resource_ledger.get_default_ledger()
                for it in (ledger.list_resources(status="all", include_ignored=True).get("items") or []):
                    if int(it.get("qb_exists") or 0) == 1 and float(it.get("qb_progress") or 0.0) >= 0.9999:
                        seeding.append({
                            "hash": str(it.get("info_hash") or "").strip().lower(),
                            "name": str(it.get("name") or ""),
                            "display_name": str(it.get("display_name") or ""),
                            "size_bytes": int(it.get("total_size") or 0),
                            "state": str(it.get("qb_state") or "uploading"),
                        })
            except Exception:
                pass
            self._json({"ok": True, "map": _torrent_map_load(), "seeding": seeding})
            return

        if path == "/api/library/detail":
            # 入库弹层里那一小段简介/评分/风格（按 tmdb_id 直查，不走片名搜索）
            k = (qs.get("k") or [""])[0]
            tid = (qs.get("id") or [""])[0]
            if k not in ("movie", "tv") or not tid.isdigit():
                self._json({"error": "参数不对"}, 400)
                return
            try:
                self._json(lib_detail(k, tid) or {})
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/adult/cover":
            # 成人条目的本地封面（合集根里的 folder.jpg），只读、只认四个文件名、
            # 必须落在成人库根内（见 adult_cover_path）。
            rel = (qs.get("rel") or [""])[0]
            f = adult_cover_path(rel)
            if not f:
                self._send(404, "没有封面", "text/plain; charset=utf-8", cache="no-store")
                return
            try:
                with open(f, "rb") as fh:
                    data = fh.read()
            except OSError:
                self._send(404, "读不到封面", "text/plain; charset=utf-8", cache="no-store")
                return
            self._send(200, data, _sniff_image_type(data),
                       cache="public, max-age=3600")
            return

        if path == "/api/adult/movies":
            try:
                self._json(adult_movies_list())
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/adult/fs":
            # 真实磁盘目录结构浏览成人库（按文件夹原样呈现视频、同名封面、图片/GIF）
            rel = (qs.get("rel") or [""])[0]
            q_str = (qs.get("q") or [""])[0]
            show_all = (qs.get("show_all") or ["0"])[0] in ("1", "true", "yes")
            try:
                res = adult_fs_list(rel=rel, q=q_str, show_all=show_all)
                self._json(res, 200 if res.get("ok") else 404)
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/adult/thumb":
            # 无同名封面视频的自动截帧缩略图（NVMe 缓存 + streamer ffmpeg 截帧）
            rel = (qs.get("rel") or [""])[0]
            try:
                w = int((qs.get("w") or ["480"])[0])
            except (TypeError, ValueError):
                w = 480
            jpg = adult_video_thumb(rel, width=w)
            if not jpg:
                self._send(404, "无缩略图", "text/plain; charset=utf-8", cache="no-store")
                return
            self._send(200, jpg, "image/jpeg", cache="public, max-age=86400")
            return

        if path == "/api/adult/preview_grid":
            # 8×8（64帧）时间轴拼图元数据与按需生成接口
            rel = (qs.get("rel") or [""])[0]
            fpath = _adult_resolve_file(rel)
            if not fpath:
                self._json({"ok": False, "error": "文件不存在"}, 404)
                return
            want_gen = (qs.get("generate") or ["1"])[0].strip().lower() not in ("0", "false", "no")
            info = jav_meta.get_preview_sheet(fpath, cols=8, rows=8, generate=want_gen)
            if not info:
                self._json({"ok": True, "ready": False})
                return
            img_url = "/api/adult/preview_grid_img?rel=" + urllib.parse.quote(rel, safe="/") + f"&v={info.get('mtime', 0)}"
            self._json({
                "ok": True,
                "ready": True,
                "image_url": img_url,
                "duration": info.get("duration") or 0,
                "cols": info.get("cols") or 8,
                "rows": info.get("rows") or 8,
                "cell_w": info.get("cell_w") or 320,
                "cell_h": info.get("cell_h") or 180,
                "timestamps": info.get("timestamps") or [],
            })
            return

        if path == "/api/adult/preview_grid_img":
            rel = (qs.get("rel") or [""])[0]
            fpath = _adult_resolve_file(rel)
            if not fpath:
                self._send(404, "文件不存在", "text/plain; charset=utf-8", cache="no-store")
                return
            info = jav_meta.get_preview_sheet(fpath, cols=8, rows=8, generate=True)
            if not info or not info.get("img_path") or not os.path.isfile(info["img_path"]):
                self._send(404, "生成拼图失败", "text/plain; charset=utf-8", cache="no-store")
                return
            try:
                with open(info["img_path"], "rb") as _fp:
                    data = _fp.read()
            except OSError:
                self._send(404, "读取拼图失败", "text/plain; charset=utf-8", cache="no-store")
                return
            self._send(200, data, "image/jpeg", cache="public, max-age=604800")
            return

        if path == "/api/adult/preview_grid_view":
            # 纯原生居中大图查看页（无 JS 手势劫持，手机/桌面原生双指缩放平移，打开即完美居中）
            rel = (qs.get("rel") or [""])[0]
            fpath = _adult_resolve_file(rel)
            if not fpath:
                self._send(404, "文件不存在", "text/plain; charset=utf-8", cache="no-store")
                return
            info = jav_meta.get_preview_sheet(fpath, cols=8, rows=8, generate=True)
            if not info:
                self._send(404, "生成拼图失败", "text/plain; charset=utf-8", cache="no-store")
                return
            import html as _html
            img_u = "/api/adult/preview_grid_img?rel=" + urllib.parse.quote(rel, safe="/") + f"&v={info.get('mtime', 0)}"
            title = _html.escape(os.path.basename(fpath))
            page = (
                "<!doctype html><html><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1,maximum-scale=10,user-scalable=yes'>"
                f"<title>{title} - 8×8 超清拼图</title>"
                "<style>"
                "html,body{margin:0;padding:0;background:#000;min-height:100dvh;display:flex;align-items:center;justify-content:center;cursor:zoom-out;}"
                "img{display:block;max-width:100vw;max-height:100dvh;width:auto;height:auto;cursor:default;}"
                "</style></head><body>"
                f"<img src='{img_u}' alt='{title}' />"
                "<script>"
                "(function(){"
                "var sx=0,sy=0,moved=false,multi=false,timer=0;"
                "function closePage(){"
                "  window.close();"
                "  setTimeout(function(){if(history.length>1)history.back();},120);"
                "}"
                "document.addEventListener('touchstart',function(e){"
                "  if(e.touches.length>1){multi=true;moved=true;clearTimeout(timer);return;}"
                "  multi=false;moved=false;sx=e.touches[0].clientX;sy=e.touches[0].clientY;"
                "},{passive:true});"
                "document.addEventListener('touchmove',function(e){"
                "  if(e.touches.length>1){multi=true;moved=true;return;}"
                "  if(Math.hypot(e.touches[0].clientX-sx,e.touches[0].clientY-sy)>10)moved=true;"
                "},{passive:true});"
                "document.addEventListener('mousedown',function(e){moved=false;sx=e.clientX;sy=e.clientY;});"
                "document.addEventListener('mousemove',function(e){if(e.buttons&&Math.hypot(e.clientX-sx,e.clientY-sy)>8)moved=true;});"
                "document.addEventListener('click',function(e){"
                "  if(moved||multi){moved=false;multi=false;return;}"
                "  if(e.target&&e.target.tagName==='IMG'){return;}"
                "  if(timer){clearTimeout(timer);timer=0;return;}"
                "  timer=setTimeout(function(){timer=0;closePage();},260);"
                "});"
                "document.addEventListener('keydown',function(e){if(e.key==='Escape')closePage();});"
                "})();"
                "</script>"
                "</body></html>"
            )
            self._send(200, page, "text/html; charset=utf-8", cache="no-store")
            return

        if path == "/api/adult/stream":
            # 成人视频实时转码流（fragmented MP4: H.264 + AAC），解决 WMV/MKV/AVI/HEVC 网页播放黑屏。
            rel = (qs.get("rel") or [""])[0]
            try:
                start_sec = max(0.0, float((qs.get("t") or ["0"])[0] or 0))
            except (TypeError, ValueError):
                start_sec = 0.0
            fpath = _adult_resolve_file(rel)
            if not fpath:
                self._send(404, "文件不存在", "text/plain; charset=utf-8", cache="no-store")
                return
            ext = os.path.splitext(fpath)[1].lower()
            if ext not in _ADULT_VIDEO_EXTS:
                self._send(403, "不支持的视频类型", "text/plain; charset=utf-8", cache="no-store")
                return
            if not shutil.which("ffmpeg"):
                self._send(503, "容器未安装 ffmpeg", "text/plain; charset=utf-8", cache="no-store")
                return
            if not _ADULT_TRANSCODE_SEM.acquire(timeout=5):
                self._send(503, "当前转码任务已满，请稍后再试", "text/plain; charset=utf-8", cache="no-store")
                return
            proc = None
            try:
                try:
                    self.connection.settimeout(STREAM_PROXY_TIMEOUT)
                except OSError:
                    pass
                cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
                if start_sec > 0:
                    cmd += ["-ss", f"{start_sec:.2f}"]
                cmd += [
                    "-i", fpath,
                    "-map", "0:v:0", "-map", "0:a:0?",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                    "-pix_fmt", "yuv420p",
                    "-vf", "scale='min(1920,iw)':-2",
                    "-c:a", "aac", "-ac", "2", "-b:a", "128k",
                    "-movflags", "frag_keyframe+empty_moov+default_base_moof",
                    "-f", "mp4",
                    "pipe:1",
                ]
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                while True:
                    chunk = proc.stdout.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                if proc is not None:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    try:
                        proc.wait(timeout=3)
                    except Exception:
                        pass
                _ADULT_TRANSCODE_SEM.release()
            return

        if path.startswith("/api/adult/hls/"):
            # 读取成人视频 HLS 转码切片（index.m3u8 / segXXXX.ts）
            parts = path[len("/api/adult/hls/"):].split("/")
            if len(parts) != 2:
                self._send(404, "not found", "text/plain; charset=utf-8", cache="no-store")
                return
            sid, fname = parts
            if not re.match(r"^[0-9a-f]{16}$", sid) or not re.match(r"^(index\.m3u8|seg\d+\.ts)$", fname):
                self._send(400, "bad hls path", "text/plain; charset=utf-8", cache="no-store")
                return
            with _ADULT_HLS_LOCK:
                sess = _ADULT_HLS_SESSIONS.get(sid)
                if sess:
                    sess["ts"] = time.time()
                    sdir = sess["dir"]
                else:
                    sdir = ""
            if not sdir:
                self._send(404, "session expired", "text/plain; charset=utf-8", cache="no-store")
                return
            fp = os.path.join(sdir, fname)
            if not os.path.isfile(fp):
                self._send(404, "segment not ready", "text/plain; charset=utf-8", cache="no-store")
                return
            try:
                with open(fp, "rb") as fh:
                    data = fh.read()
            except OSError:
                self._send(404, "read failed", "text/plain; charset=utf-8", cache="no-store")
                return
            if fname.endswith(".m3u8"):
                self._send(200, data, "application/vnd.apple.mpegurl", cache="no-store")
            else:
                self._send(200, data, "video/mp2t", cache="public, max-age=600")
            return

        if path == "/api/adult/file" or path.startswith("/api/adult/file/"):
            # 直接读取成人库里的图片 / GIF / 视频（支持 HTTP Range 分段流式播放及带扩展名路径）
            rel = (qs.get("rel") or [""])[0]
            f = _adult_resolve_file(rel)
            if not f:
                self._send(404, "文件不存在", "text/plain; charset=utf-8", cache="no-store")
                return
            ext = os.path.splitext(f)[1].lower()
            if ext not in _ADULT_IMAGE_EXTS and ext not in _ADULT_VIDEO_EXTS:
                self._send(403, "不支持的文件类型", "text/plain; charset=utf-8", cache="no-store")
                return
            headers_sent = False
            try:
                # 大视频流式传输放宽 socket 超时（否则默认 20s slowloris 超时会在移动网络缓冲暂停时掐断流）
                if ext in _ADULT_VIDEO_EXTS:
                    try:
                        self.connection.settimeout(STREAM_PROXY_TIMEOUT)
                    except OSError:
                        pass
                st = os.stat(f)
                total = st.st_size
                if ext in _ADULT_IMAGE_EXTS:
                    with open(f, "rb") as fh:
                        head = fh.read(32)
                    ctype = _sniff_image_type(head)
                    if ctype == "application/octet-stream":
                        ctype = {
                            ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                            ".png": "image/png", ".webp": "image/webp",
                            ".gif": "image/gif", ".bmp": "image/bmp",
                            ".avif": "image/avif",
                        }.get(ext, "application/octet-stream")
                else:
                    ctype = _ADULT_VIDEO_CTYPES.get(ext, "application/octet-stream")

                rng = (self.headers.get("Range") or "").strip()
                start, end = 0, total - 1
                code = 200
                if rng.startswith("bytes=") and total > 0:
                    spec = rng[6:].split(",")[0].strip()
                    a, _, b = spec.partition("-")
                    try:
                        if a == "" and b:
                            n = int(b)
                            start = max(0, total - n)
                            end = total - 1
                        else:
                            start = int(a) if a else 0
                            end = int(b) if b else total - 1
                        if start < 0 or start >= total or end < start:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{total}")
                            self.send_header("Connection", "close")
                            self.end_headers()
                            return
                        end = min(end, total - 1)
                        code = 206
                    except ValueError:
                        start, end, code = 0, total - 1, 200

                length = max(0, end - start + 1) if total > 0 else 0
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(length))
                self.send_header("Cache-Control",
                                 "public, max-age=3600" if ext in _ADULT_IMAGE_EXTS else "private, max-age=600")
                if code == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                self.send_header("Connection", "close")
                self.end_headers()
                headers_sent = True
                if length > 0 and not getattr(self, "_head", False):
                    with open(f, "rb") as fh:
                        if start:
                            fh.seek(start)
                        rem = length
                        while rem > 0:
                            chunk = fh.read(min(262144, rem))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            rem -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                self.close_connection = True
            except OSError:
                if not headers_sent:
                    try:
                        self._send(404, "读取失败", "text/plain; charset=utf-8", cache="no-store")
                    except Exception:   # noqa: BLE001
                        pass
                else:
                    self.close_connection = True
            return

        if path == "/api/badfiles":
            # 入库前「文件头闸门」拦下来的坏文件（只读）。
            # 典型来源：USB 桥接器把写入整体偏移几个 KB，qB 仍报 100%，
            # 盘上的文件头是别人的数据 —— 这种文件绝不能进媒体库。
            # ★ 走 SWR 缓存：首次（进程刚起来）才同步算，之后立刻回旧值。
            if (urllib.parse.parse_qs(parsed.query).get("async") or [""])[0] in ("1", "true", "yes"):
                job = _job_start("badfiles", "扫描坏文件",
                                 lambda jid: Handler._badfiles(_JobResponder(jid)))
                self._json({"ok": True, "async": True, "job": job})
                return
            self._badfiles()
            return

        if path == "/api/jf/purge":
            # Jellyfin 幽灵条目（只读预览）：文件早就没了、条目连带封面还挂在
            # 库里。照片/合集目录（Photo / PhotoAlbum / Folder）Jellyfin 自己的
            # 扫描清不掉 —— 2026-11-18 实测成人库空盘之后还剩 1268+38+90 个。
            try:
                self._json(organizer.jf_ghost_preview())
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/migrate/preview":
            # 盘根迁移的预览（只读）：会改多少条记录、多少处路径
            q = urllib.parse.parse_qs(parsed.query)
            old_root = (q.get("old") or [""])[0]
            new_root = (q.get("new") or [""])[0]
            if not old_root or not new_root:
                self._json({"ok": False, "error": "old 和 new 都要给"}, 400)
                return
            self._json(organizer.migrate_roots(old_root, new_root, dry=True))
            return

        if path == "/api/autoresume":
            # 下载出错时的「继续」面板：出错的种子（可自动/手动继续）、
            # 需要你决定的（missingFiles 这类继续没用）、以及最近的继续日志。
            try:
                data = resumer.survey(fresh=(qs.get("fresh", ["0"])[0] == "1"))
                data["items_text"] = (
                    "自动继续：%s" % ("开" if data.get("on") else "关"))
                self._json(data)
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/trash":
            # 回收站里的批次（只读）：带 30 秒内存缓存，避免切页/筛选重复走 9P 扫 .trash。
            try:
                _force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
                self._json(_trash_cached(force=_force))
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/eps":
            # 集管理：一条入库记录 + 它的 qB 种子的**全集清单**（含未下载的集）。
            # 面板据此渲染「哪些在库里、哪些下过、哪些还没下」。
            src = (qs.get("src") or [""])[0].strip()
            if not src:
                self._json({"ok": False, "error": "缺少 src"}, 400)
                return
            try:
                payload = eps_payload(src)
                # 记录不存在的语义是 404；其它失败（qB 不可达等）仍然 200 ——
                # 那种情况下记录还在，面板照样要能显示已入库的部分。
                self._json(payload, 404 if payload.get("not_found") else 200)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if path == "/api/open":
            # 返回某条入库记录在宿主机上的路径（用于「打开文件所在位置」复制）
            src = (qs.get("src") or [""])[0]
            target = organizer.find_entry(src)
            host = to_host_path(target) if target else ""
            self._json({"ok": bool(target), "src": src, "target": target, "host": host})
            return

        if path == "/api/categories":
            # 分类注册表：下载目录 → 媒体类型。finder 自己的 5 个 + 细分
            # 19 个（从它的 MediaClassificationPolicy 动态同步）。
            try:
                disks = []
                for d in organizer.DISKS:
                    try:
                        du = organizer.disk_usage(d["root"])
                        free, total = du.get("free", 0), du.get("total", 0)
                    except Exception:  # noqa: BLE001
                        free = total = 0
                    disks.append({"id": d["id"], "root": d["root"],
                                  "label": d["label"], "free": free, "total": total})
                self._json({
                    "ok": True,
                    "dl_dir": organizer.DL_DIR,
                    "kinds": list(organizer.KIND_DIRS.keys()),
                    "disks": disks,
                    "items": organizer.categories_info(),
                    # 分类树（kind → 叶子名），搜索筛选器据此渲染
                    "tree": organizer.cat_tree(),
                    # 未注册目录：不会报错，但落点固定是 other（顶层）或跟随父级 kind
                    "unregistered": organizer.unregistered_dirs(),
                })
            except Exception as exc:
                self._err(exc)
            return

        self._send(404, "not found", "text/plain; charset=utf-8")

    def _read_body(self, length):
        """读请求体；客户端中途断开时返回 None（安静收摊，不发响应）。

        ★ 第 44 轮：`self.rfile.read()` 在被 RST 时抛 ConnectionResetError，冲出
          handler 之后 socketserver 会打一整段堆栈（刷新页面/切页都可能来一条）。
          读不到就不是「参数错」，什么都不该说 —— 与 `_send()` 里的处理同一口径。
        """
        if length <= 0:
            return b""
        try:
            return self.rfile.read(length)
        except (ConnectionError, OSError):
            self.close_connection = True
            return None

    def do_POST(self):
        self._t0 = time.time()          # 慢请求日志的计时起点（见 _slow）
        if not self._guard():
            return
        parsed = urllib.parse.urlparse(self.path)
        # 播放侧的写请求（P2 起有 POST /api/sessions）也走反代。
        # ★ 必须发生在读 body 之前：这里把 body 原样转给上游，谁先读谁就把对方饿死。
        if is_stream_path(parsed.path):
            self._proxy_stream()
            return
        # 任何写操作都让「下载进度」快照失效：加种/暂停/删除后用不着再等 2 秒缓存。
        # 放在最前面（连参数错误也失效一次），多算一次 qB 请求远好过面板显示旧状态。
        jobs_invalidate()
        if parsed.path in ("/login", "/logout"):
            _t_login = time.time()
            if parsed.path == "/logout":
                self._send(302, "", "text/plain; charset=utf-8",
                           extra={"Location": "/login",
                                  "Set-Cookie": AUTH_COOKIE + "=; Path=/; Max-Age=0; "
                                  "HttpOnly; SameSite=Lax"})
                return
            # 表单提交（不是 JSON）：单独取一次 body
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                length = 0
            raw = self._read_body(max(0, min(length, 4096)))
            if raw is None:
                return
            form = urllib.parse.parse_qs(raw.decode("utf-8", "ignore"))
            # 先看有没有被锁：连错 5 次后进入退避，锁着的时候正确密码也不受理
            # （否则限流只挡「猜错」，猜测者可以一直试到对为止）。
            wait = _login_wait()
            if wait > 0:
                secs = int(math.ceil(wait))
                print("[auth] 登录被退避挡住，还要 %d 秒（这是「点登录没反应」的常见原因）"
                      % secs, flush=True)
                self._send(429, _login_html("尝试太频繁，请 %d 秒后再试。" % secs),
                           "text/html; charset=utf-8", cache="no-store",
                           extra={"Retry-After": str(secs)})
                return
            ok, cookie_val = _login_check(form)
            # 记一条：谁在什么时候登的、服务端花了多久。留在这里是因为
            # 「登录要等很久」多半不在服务端，有这条日志就能立刻排除。
            print("[auth] 登录%s %dms 来自 %s 表单 %d 字节" % (
                "成功" if ok else "失败",
                int((time.time() - _t_login) * 1000),
                "%s %s" % (_scope_tag(self), client_ip(self)),
                len(raw)), flush=True)
            if ok:
                _login_ok()
                self._send(302, "", "text/plain; charset=utf-8",
                           extra={"Location": "/",
                                  "Set-Cookie": _cookie_header(cookie_val, self)})
                return
            _login_fail()
            self._send(401, _login_html("账户或密码不对，再试一次。"),
                       "text/html; charset=utf-8", cache="no-store")
            return


        # ★ Content-Length 是不可信输入，必须先校验再用：
        #   · 负数 → rfile.read(-1) 会一直读到连接断开，而客户端正等响应 = 线程挂死；
        #   · 非数字 → int() 抛 ValueError 冲出 handler，socketserver 直接关连接，
        #     **一个字节响应都不返回**（前端只能看到 network error）；
        #   · 超大 → read() 死等客户端发完，也是挂线程。
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            self._json({"ok": False, "error": "Content-Length 非法"}, 400)
            return
        if length < 0 or length > (8 << 20):
            self._json({"ok": False, "error": "请求体长度非法或过大"}, 413)
            return
        if not length and "chunked" in (
                self.headers.get("Transfer-Encoding") or "").lower():
            # 浏览器对 ReadableStream 请求体会发 chunked；不认就会静默读成空 body，
            # 报出来是「缺少 src」这种误导性的参数错误。
            self._json({"ok": False,
                        "error": "不支持 chunked 请求体，请带 Content-Length"}, 411)
            return
        raw = self._read_body(length)
        if raw is None:                # 客户端半截就跑：安静收摊
            return
        if not raw:
            raw = b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            # 传 [] / null / "str" 时后面 payload.get() 会抛 AttributeError，
            # 同样是「无响应」。统一当成空对象，由各路由自己报缺参数。
            payload = {}

        if parsed.path == "/api/subs":
            out, code = subscribe.create_sub(payload)
            self._json(out, code)
            return

        if parsed.path == "/api/brush/candidates/more":
            mode = (payload.get("mode") or "normal").strip()
            res = brush.candidates_more(mode)
            self._json(res, 200 if res.get("ok") else 400)
            return

        if parsed.path == "/api/subs/dryrun":
            self._json(subscribe.dryrun_preview(payload))
            return

        if parsed.path == "/api/subs/read":
            self._json(subscribe.mark_all_read())
            return

        if parsed.path.startswith("/api/subs/"):
            rest = parsed.path[len("/api/subs/"):].strip("/")
            parts = [urllib.parse.unquote(p) for p in rest.split("/") if p]
            if len(parts) == 2 and parts[1] == "check":
                res = subscribe.run_check_for_sub(parts[0], dryrun=False, channel="manual")
                self._json(res, 200 if res.get("ok") else 400)
                return
            if len(parts) == 2 and parts[1] == "dryrun":
                res = subscribe.run_check_for_sub(parts[0], dryrun=True, channel="manual")
                self._json(res, 200 if res.get("ok") else 400)
                return

        if parsed.path == "/api/health/smart/ack":
            # 「标记已处理」：把该盘当前 read_err_unc 记成签收基线写进 smart_ack.json。
            # GET /api/health/smart 会据此实时重算 level，让 UI 当场变绿（已处理）。
            try:
                did = str(payload.get("device_id") or "").strip()
                if not did:
                    self._json({"ok": False, "error": "缺少 device_id"}, 400)
                    return
                fp = os.path.join(organizer.STATE_DIR, "smart_health.json")
                unc = 0
                found = False
                if os.path.isfile(fp):
                    with open(fp, "r", encoding="utf-8-sig") as fh:
                        cur = json.load(fh) or {}
                    for d in (cur.get("disks") or []):
                        if str(d.get("device_id") or "") == did:
                            unc = int(d.get("read_err_unc") or 0)
                            found = True
                            break
                if not found:
                    self._json({"ok": False, "error": "找不到该设备"}, 404)
                    return
                ack_fp = os.path.join(organizer.STATE_DIR, "smart_ack.json")
                ack = {}
                if os.path.isfile(ack_fp):
                    try:
                        with open(ack_fp, "r", encoding="utf-8-sig") as fh:
                            ack = json.load(fh) or {}
                    except (OSError, ValueError):
                        ack = {}
                ack[did] = {"acked_unc": unc, "acked_at": int(time.time())}
                tmp = ack_fp + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(ack, fh, ensure_ascii=False)
                os.replace(tmp, ack_fp)
                self._json({"ok": True, "acked_unc": unc})
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/qb/prefs":
            try:
                qb_patch = {}
                for mb_key, qb_key in (
                    ("dl_limit_mbps", "dl_limit"),
                    ("up_limit_mbps", "up_limit"),
                    ("alt_dl_limit_mbps", "alt_dl_limit"),
                    ("alt_up_limit_mbps", "alt_up_limit"),
                ):
                    if mb_key in payload and payload[mb_key] is not None:
                        val = max(0.0, float(payload[mb_key]))
                        qb_patch[qb_key] = int(round(val * 1048576)) if val > 0 else 0
                for int_key in (
                    "max_active_downloads",
                    "max_active_uploads",
                    "max_active_torrents",
                    "max_connec",
                    "max_connec_per_torrent",
                ):
                    if int_key in payload and payload[int_key] is not None:
                        qb_patch[int_key] = max(-1, int(payload[int_key]))
                for bool_key in ("queueing_enabled", "dht", "pex", "lsd", "incomplete_files_ext"):
                    if bool_key in payload and payload[bool_key] is not None:
                        qb_patch[bool_key] = bool(payload[bool_key])
                if qb_patch:
                    QB_CLIENT.call("/api/v2/app/setPreferences", {"json": json.dumps(qb_patch)})
                if "alt_speed_on" in payload and payload["alt_speed_on"] is not None:
                    want_alt = bool(payload["alt_speed_on"])
                    cur_alt = (QB_CLIENT.call("/api/v2/transfer/speedLimitsMode") or "0").strip() == "1"
                    if want_alt != cur_alt:
                        QB_CLIENT.call("/api/v2/transfer/toggleSpeedLimitsMode", {})
                self._json({"ok": True, "msg": "qBittorrent 设置已更新并立即生效"})
            except Exception as exc:  # noqa: BLE001
                self._json({"ok": False, "error": f"更新 qB 配置失败：{type(exc).__name__}: {exc}"}, 502)
            return

        if parsed.path == "/api/settings":
            try:
                snap = settings_store.update_settings(payload, STATE_DIR)
                settings_store.apply_to_runtime(sys.modules[__name__], organizer, STATE_DIR)
                snap["auth_mode"] = _auth_mode()
                extra = None
                # 刚开启或修改了管理员账号密码时，立刻同步签发新 Cookie，避免用户中途被踢出向导
                if snap.get("auth_changed"):
                    if _auth_mode() == "account":
                        extra = {"Set-Cookie": _cookie_header(_session_sig(), self)}
                    elif _auth_mode() == "":
                        extra = {"Set-Cookie": AUTH_COOKIE + "=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"}
                self._send(200, json.dumps(snap, ensure_ascii=False),
                           "application/json; charset=utf-8", cache="no-store", extra=extra)
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/system/check-update":
            try:
                force = bool(payload.get("force", True))
                self._json(updater.check_update(force=force))
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/system/update":
            try:
                ver = str(payload.get("version") or "").strip() or None
                self._json(updater.trigger_update(target_version=ver))
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/system/update/cancel":
            try:
                self._json(updater.cancel_update())
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/settings/test":
            try:
                target = str(payload.get("target") or "").strip().lower()
                draft = payload.get("config") if isinstance(payload.get("config"), dict) else {}
                res = settings_store.test_connection(target, draft=draft, override_state_dir=STATE_DIR)
                self._json(res, 200 if res.get("ok") else 200)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/settings/detect-qb":
            try:
                hint_url = str(payload.get("hint_url") or "").strip()
                extra_ports = payload.get("ports") if isinstance(payload.get("ports"), list) else None
                res = settings_store.detect_qb_services(
                    hint_url=hint_url,
                    extra_ports=extra_ports,
                    override_state_dir=STATE_DIR,
                )
                self._json(res)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/settings/sync-qb-path":
            try:
                draft = payload.get("config") if isinstance(payload.get("config"), dict) else {}
                res = settings_store.sync_qb_save_path(draft=draft, override_state_dir=STATE_DIR)
                self._json(res)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/settings/detect-jellyfin":
            try:
                hint_url = str(payload.get("hint_url") or "").strip()
                extra_ports = payload.get("ports") if isinstance(payload.get("ports"), list) else None
                res = settings_store.detect_jellyfin_services(
                    hint_url=hint_url,
                    extra_ports=extra_ports,
                    override_state_dir=STATE_DIR,
                )
                self._json(res)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/settings/detect-proxy":
            try:
                self._json(settings_store.detect_local_proxies())
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/adult/hls":
            try:
                rel = str(payload.get("rel") or "").strip()
                try:
                    t = max(0.0, float(payload.get("t") or 0))
                except (TypeError, ValueError):
                    t = 0.0
                self._json(_adult_hls_start(rel, start_sec=t))
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/adult/hls/stop":
            try:
                sid = str(payload.get("sid") or "").strip()
                if sid:
                    _adult_hls_kill(sid)
                self._json({"ok": True})
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/adult/movies/scan":
            try:
                if payload.get("async"):
                    job = _job_start("jav_scan", "扫描补刮番号",
                                     lambda jid: _adult_movies_scan_job(_JobResponder(jid)))
                    self._json({"ok": True, "async": True, "job": job})
                    return
                _adult_movies_scan_job(self)
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/adult/jav_scrape":
            try:
                rel = str(payload.get("rel") or "").strip()
                raw_code = str(payload.get("code") or "").strip()
                clean = _adult_clean_rel(rel)
                if not clean:
                    self._json({"ok": False, "error": "请指定具体的子目录路径"}, 400)
                    return
                dirs = _adult_resolve_dirs(clean)
                if not dirs:
                    self._json({"ok": False, "error": "目录不存在"}, 404)
                    return
                target_dir = dirs[0]
                code = jav_meta.extract_code(raw_code) or (raw_code.upper() if raw_code else None)
                if not code:
                    code = jav_meta.extract_code(os.path.basename(target_dir))
                if not code:
                    try:
                        for fn in sorted(os.listdir(target_dir)):
                            if os.path.splitext(fn)[1].lower() in _ADULT_VIDEO_EXTS:
                                code = jav_meta.extract_code(os.path.splitext(fn)[0])
                                if code:
                                    break
                    except OSError:
                        pass
                if not code:
                    self._json({"ok": False, "error": "未能从目录或文件名提取番号，请手动输入番号（如 SSIS-001）"}, 200)
                    return
                jm = jav_meta.get_meta(code, refresh=True)
                if not jm or not jm.get("title"):
                    self._json({"ok": False, "error": f"JavBus 未找到番号 {code}"}, 200)
                    return
                organizer._write_jav_nfo(target_dir, code, refresh=True)
                _adult_movies_cache_invalidate()
                threading.Thread(
                    target=lambda: organizer.notify_jellyfin(force=True),
                    daemon=True,
                ).start()
                parsed_jav = jav_meta.parse_nfo(os.path.join(target_dir, "movie.nfo")) or {
                    "code": code,
                    "title": jm.get("title") or code,
                    "date": jm.get("date") or "",
                    "studio": jm.get("maker") or "",
                    "actresses": jm.get("actresses") or [],
                    "genres": jm.get("genres") or [],
                }
                self._json({"ok": True, "jav": parsed_jav, "msg": f"已写入 {code} 元数据与封面"})
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/adult/jav_scrape_batch":
            try:
                rels = payload.get("rels") or []
                if not isinstance(rels, list) or not rels:
                    self._json({"ok": False, "error": "请至少选择一个目录"}, 400)
                    return
                if payload.get("async"):
                    job = _job_start("jav_scrape_batch", f"批量刮削 {len(rels)} 项",
                                     lambda jid: _adult_jav_scrape_batch_job(_JobResponder(jid), rels))
                    self._json({"ok": True, "async": True, "job": job})
                    return
                _adult_jav_scrape_batch_job(self, rels)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/adult/delete":
            try:
                rels = payload.get("rels")
                if rels is None and payload.get("rel"):
                    rels = [payload.get("rel")]
                if not isinstance(rels, list) or not rels:
                    self._json({"ok": False, "error": "请至少选择一项要删除的文件或目录"}, 400)
                    return
                if payload.get("async"):
                    job = _job_start("adult_delete", f"删除 {len(rels)} 项",
                                     lambda jid: _adult_delete_job(_JobResponder(jid), rels))
                    self._json({"ok": True, "async": True, "job": job})
                    return
                _adult_delete_job(self, rels)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/library/subtitle":
            # 片库「搜索字幕」：按条目 src 对其视频文件补中文字幕。
            # action=status  → 查询字幕状态（外挂 + ffprobe/Jellyfin 内嵌，区分已探测/待扫描）；
            # action=refresh → 清缓存并触发 Jellyfin 条目/库刷新；
            # action=search  → 后台任务跑 OpenSubtitles（内部自动跳过已有中字的）。
            try:
                src = (payload.get("src") or "").strip()
                action = (payload.get("action") or "status").strip()
                if not src:
                    self._json({"ok": False, "error": "缺少 src"}, 200)
                    return
                if action not in ("status", "search", "refresh", "files", "candidates", "download"):
                    self._json({"ok": False, "error": "未知 action"}, 200)
                    return
                import subtitle_fetch as _sf
                rec = None
                for r in (organizer.snapshot(limit=_LIB_MAX_ROWS, slim=False).get("recent") or []):
                    if r.get("src") == src:
                        rec = r
                        break
                if not rec:
                    self._json({"ok": False, "error": "找不到该条目的入库记录"}, 200)
                    return
                files = _record_video_files(rec)
                if action == "status":
                    self._json(_subtitle_status(files, nocache=bool(payload.get("nocache")), rec=rec))
                    return
                if action == "refresh":
                    self._json(_subtitle_refresh(files))
                    return
                if action == "files":
                    from pathlib import Path as _P
                    flist = []
                    for fp in files:
                        p = _P(fp)
                        m_se = re.search(r"S(\d{1,2})E(\d{1,3})", p.stem, re.I)
                        ep_lbl = f"S{int(m_se.group(1)):02d}E{int(m_se.group(2)):02d}" if m_se else ""
                        sc = bool(_sf.sidecar_zh(p, is_bdmv=(p / "BDMV").is_dir()))
                        flist.append({"path": fp, "name": p.name, "ep": ep_lbl, "has_sidecar": sc})
                    self._json({"ok": True, "files": flist})
                    return
                if action == "candidates":
                    target_file = str(payload.get("file") or (files[0] if files else "")).strip()
                    if not target_file or target_file not in files:
                        self._json({"ok": False, "error": "无效的视频文件路径"}, 200)
                        return
                    q_custom = str(payload.get("query") or "").strip()
                    res = _sf.search_candidates(
                        target_file, query=q_custom,
                        jf_base=organizer.JF_URL, jf_token=organizer.JF_KEY,
                        force=bool(payload.get("force")),
                    )
                    self._json(res)
                    return
                if action == "download":
                    target_file = str(payload.get("file") or (files[0] if files else "")).strip()
                    fid = payload.get("file_id")
                    dl_url = str(payload.get("url") or "").strip()
                    ext = str(payload.get("ext") or "srt").strip()
                    lang = str(payload.get("lang") or "zh").strip()
                    if not target_file or target_file not in files or (not fid and not dl_url):
                        self._json({"ok": False, "error": "缺少目标文件或字幕下载参数"}, 200)
                        return
                    res = _sf.download_candidate(
                        target_file,
                        file_id=int(fid) if fid else None,
                        lang=lang,
                        url=dl_url,
                        ext=ext,
                    )
                    if res.get("ok"):
                        _sub_jf_cache_clear()
                        threading.Thread(
                            target=lambda: organizer.notify_jellyfin(force=True),
                            daemon=True,
                        ).start()
                    self._json(res)
                    return
                if not files:
                    self._json({"ok": False, "error": "该条目没有可处理的视频文件"}, 200)
                    return
                if payload.get("async"):
                    job = _job_start("subtitle", "搜索字幕",
                                     lambda jid: _subtitle_search_job(_JobResponder(jid), files))
                    self._json({"ok": True, "async": True, "job": job})
                    return
                _subtitle_search_job(self, files)
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/library/scrub-files":
            # 清掉 files[] 里不属于库内文件的补登行（B39）：`to` 不在媒体库根下的行
            # 不代表任何库内链接，留着只会让删除范围、账本明细、深层比对三处各说一套。
            # 默认演练，{"apply": true} 才写；支持 async。
            try:
                _apply3 = bool(payload.get("apply"))
                if payload.get("async"):
                    job = _job_start("scrub-files", "清理记录里的非库内行",
                                     lambda jid: self._scrub_files_route(
                                         _JobResponder(jid), payload))
                    self._json({"ok": True, "async": True, "job": job})
                    return
                self._json(self._scrub_files_route(self, payload))
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/library/dedupe-files":
            # 把已有记录的 files[] 按落点去重（B34）。默认演练；{"apply": true} 才写。
            # 必须在服务进程里做：organizer 的内存快照会覆盖磁盘上的 organized.json。
            try:
                _apply2 = bool(payload.get("apply"))
                _r2 = organizer.dedupe_all_files(dry_run=not _apply2)
                _r2["ok"] = True
                _r2["applied"] = _apply2
                self._json(_r2)
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/ledger/files/sync":
            # 把入库记录里的 files[] 对齐进账本明细（B32）。默认演练，{"apply": true} 才写。
            # 存在意义：记录会被 organizer 改（重新识别/补链），明细不该等下次手工回填。
            try:
                if not _records_loaded():
                    self._json({"ok": False, "unloaded": True,
                                "error": "入库记录还没加载完，稍后再看"})
                    return
                _apply = bool(payload.get("apply"))
                _led = resource_ledger.get_default_ledger()
                _r = ledger_events.on_sync_files(dict(organizer._org_items()),
                                                ledger=_led, dry_run=not _apply,
                                                create_missing=bool(payload.get("create")))
                _r["ok"] = True
                _r["applied"] = _apply
                self._json(_r)
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/speedlimit":
            # 改 qB 的下行/上行全局限速。单位 MB/s（1 MB = 1048576 字节，
            # 与页面所有速度显示同一口径）；0 / null / 空串 = 不限。
            # dl_mbps 与 up_mbps 可以只给一个，另一个保持不动。
            def _to_bps(v):
                if v is None or v == "":
                    return 0
                try:
                    f = float(v)
                except (TypeError, ValueError):
                    raise ValueError("限速值不是数字：%r" % (v,))
                if f != f:                      # NaN
                    raise ValueError("限速值非法")
                f = max(0.0, min(2000.0, f))    # 0~2000 MB/s，挡住误输入
                return int(round(f * 1024 * 1024))

            try:
                dl = _to_bps(payload.get("dl_mbps")) if "dl_mbps" in payload else None
                up = _to_bps(payload.get("up_mbps")) if "up_mbps" in payload else None
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
                return
            if dl is None and up is None:
                self._json({"ok": False, "error": "没有要设置的值"}, 400)
                return
            try:
                got = QB_CLIENT.set_transfer_limits(dl=dl, up=up)
                brush.set_limits(got)        # 让 /api/brush/status 立刻反映
                self._json({"ok": True, "dl_limit": got["dl"],
                            "up_limit": got["up"]})
            except Exception as exc:          # noqa: BLE001
                self._json({"ok": False,
                            "error": f"{type(exc).__name__}: {exc}"}, 502)
            return

        if parsed.path == "/api/brush/netcheck":
            try:
                self._json(brush.netcheck(force=True))
            except Exception as exc:      # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/brush/qb-tune":
            try:
                keys = payload.get("keys") if isinstance(payload.get("keys"), list) else None
                self._json(brush.qb_tune_apply(keys=keys))
            except Exception as exc:      # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/qb/fix_iface":
            try:
                self._json(brush.fix_qb_iface())
            except Exception as exc:      # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/qb/import/run":
            try:
                items = payload.get("items") if isinstance(payload.get("items"), list) else []
                allow_relocate = bool(payload.get("allow_relocate", True))

                def _on_import_done():
                    _sub_status_cache_clear()
                    try:
                        organizer.backfill_hashes()
                    except Exception:      # noqa: BLE001
                        pass

                self._json(qb_importer.start_import(
                    QB_CLIENT,
                    items,
                    allow_relocate=allow_relocate,
                    qb_url=QB_URL,
                    host_disk_roots=HOST_DISK_ROOTS,
                    to_host_path_fn=to_host_path,
                    on_done_fn=_on_import_done,
                ))
            except Exception as exc:      # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/brush/config":
            # 前端既可能发 {"config": {...}} 也可能直接发扁平对象，两种都收
            patch = payload.get("config") if isinstance(payload.get("config"), dict) \
                else payload
            self._json(brush.set_config(patch))
            return

        if parsed.path == "/api/brush/add":
            # disk/subdir 可选：不传就是老行为（按配额自动挑盘）。
            ok, msg = brush.add(str(payload.get("tid") or "").strip(), by="manual",
                                disk=payload.get("disk"),
                                subdir=str(payload.get("subdir") or ""))
            self._json({"ok": ok, "msg": msg, "error": "" if ok else msg},
                       200 if ok else 400)
            return

        if parsed.path == "/api/brush/drop":
            ok, msg = brush.drop(str(payload.get("hash") or "").strip())
            self._json({"ok": ok, "msg": msg, "error": "" if ok else msg},
                       200 if ok else 400)
            return

        if parsed.path == "/api/brush/keep":
            # 保留（下完自动转正入库）：{hash, cat} 标记；{hash, off:true} 取消。
            h = str(payload.get("hash") or "").strip()
            if payload.get("off"):
                code, out = brush.keep_unmark(h)
            else:
                code, out = brush.keep_mark(h, payload.get("cat"))
            self._json(out, code)
            return

        if parsed.path == "/api/mteam/login":
            # 手动「立即登录」。真登录走后台线程（馒头慢的时候一个请求要十几秒，
            # 不能让页面按钮一直转圈）；结果由 status 轮询刷出来。
            try:
                res = mteam_login.start_login(reason="manual")
            except Exception as exc:      # noqa: BLE001
                self._err(exc)
                return
            self._json(res, 200 if res.get("ok") else 409)
            return

        if parsed.path == "/api/mteam/login/code":
            # 馒头要求邮箱验证码时，页面上手输 6 位后走这里继续登录。
            try:
                res = mteam_login.submit_code(payload.get("code"))
            except Exception as exc:      # noqa: BLE001
                self._err(exc)
                return
            self._json(res, 200 if res.get("ok") else 400)
            return

        if parsed.path == "/api/mteam/cards/sell":
            try:
                mteam_cards.configure(key_getter=lambda: MTEAM_API_KEY, hosts_getter=lambda: MTEAM_HOSTS)
                res = mteam_cards.sell_card(payload.get("cardId"), payload.get("netPrice"))
                self._json(res)
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:      # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 502)
            return

        if parsed.path == "/api/mteam/cards/sell-batch":
            try:
                mteam_cards.configure(key_getter=lambda: MTEAM_API_KEY, hosts_getter=lambda: MTEAM_HOSTS)
                res = mteam_cards.start_batch_sell(
                    payload.get("items") or [],
                    undercut=payload.get("undercut", 0),
                )
                self._json(res)
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:      # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 409)
            return

        if parsed.path == "/api/mteam/cards/reprice-batch":
            try:
                mteam_cards.configure(key_getter=lambda: MTEAM_API_KEY, hosts_getter=lambda: MTEAM_HOSTS)
                res = mteam_cards.start_batch_reprice(
                    payload.get("orders") or [],
                    undercut=payload.get("undercut", 0),
                )
                self._json(res)
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:      # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 409)
            return

        if parsed.path == "/api/mteam/cards/batch-stop":
            self._json(mteam_cards.stop_batch_sell())
            return

        if parsed.path == "/api/mteam/cards/buy":
            try:
                mteam_cards.configure(key_getter=lambda: MTEAM_API_KEY, hosts_getter=lambda: MTEAM_HOSTS)
                res = mteam_cards.buy_card(
                    payload.get("filmId"),
                    payload.get("rarity"),
                    payload.get("price"),
                    provenance=payload.get("provenance") or "real",
                    order_id=payload.get("orderId") or 0,
                )
                self._json(res)
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:      # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 502)
            return

        if parsed.path == "/api/mteam/cards/cancel":
            try:
                mteam_cards.configure(key_getter=lambda: MTEAM_API_KEY, hosts_getter=lambda: MTEAM_HOSTS)
                res = mteam_cards.cancel_order(payload.get("orderId"))
                self._json(res)
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:      # noqa: BLE001
                self._json({"ok": False, "error": str(exc)}, 502)
            return

        if parsed.path == "/api/brush/clean":
            try:
                n = brush.clean()
                self._json({"ok": True, "acted": n, "status": brush.status()})
            except Exception as exc:      # noqa: BLE001
                self._err(exc)
            return

        # 对账 + 清残留。dry=true 只报告不动手（前端先给用户看清单再确认）。
        if parsed.path == "/api/brush/gc":
            try:
                rep = brush.gc(dry=bool(payload.get("dry", True)))
                self._json(dict(rep, ok=not rep.get("error")))
            except Exception as exc:      # noqa: BLE001
                self._err(exc)
            return

        # ---------------------------------------------------------- 种子守护
        # 遗留入口（2026-11-25 并入统一「检查」）：界面已经不再用它，留在这里只给
        # 脚本/测试用。新代码请用 GET /api/check/plan?part=seed（清单形状）
        # 或 GET /api/seed/health（逐种明细）。
        # 后台线程跑（一个 159 GB 的种子光校验就要十几分钟），前端轮询 status。
        if parsed.path == "/api/seed/recheck":
            # 批量重校验入队：脚本/运维补完链要重校验十几个种时走这里，
            # 由 seedguard 的 worker 一个一个放行（见 GET 同名接口的注释）。
            hs = payload.get("hashes")
            if isinstance(hs, str):
                hs = [hs]
            if not isinstance(hs, list) or not hs:
                one = payload.get("hash")
                if not one:
                    self._json({"ok": False, "error": "缺少 hash 或 hashes"}, 400)
                    return
                hs = [one]
            names = payload.get("names") if isinstance(payload.get("names"), dict) else {}
            try:
                res = seedguard.enqueue_recheck(QB_CLIENT, hs, names)
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
                return
            res["queue"] = seedguard.recheck_queue(QB_CLIENT)
            self._json(res)
            return

        if parsed.path == "/api/seed/stranded":
            # 把这些种子点继续（默认 dry_run=true，要真动手得显式 {"apply": true}）
            try:
                self._json(seedguard.resume_stranded(
                    QB_CLIENT, dry_run=not bool(payload.get("apply"))))
            except Exception as exc:            # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/seed/check":
            self._json(seedguard.start_check())
            return

        # 单条修复（手动、选择性）：link=补链并重校验 / recheck / reannounce /
        # readd=从仓库重加 / skip=全部设为不下载。一次只动用户点名的那一个种。
        if parsed.path == "/api/seed/fix":
            h = str(payload.get("hash") or "").strip().lower()
            act = str(payload.get("action") or "").strip()
            if not h or not act:
                self._json({"ok": False, "error": "hash 和 action 都要给"}, 400)
                return
            try:
                res = seedguard.fix(h, act)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
                return
            print(f"[find-helper] 种子修复 {act} {h[:8]}：{res.get('msg') or res.get('error')}",
                  flush=True)
            self._json(res)
            return

        if parsed.path == "/api/seed/bank":
            self._json(seedguard.bank_sync())
            return

        if parsed.path == "/api/seed/readd":
            h = str(payload.get("hash") or "").strip()
            if not h:
                self._json({"ok": False, "error": "缺少 hash"}, 400)
                return
            try:
                self._json(seedguard.readd(h))
            except Exception as exc:      # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/add":
            url = (payload.get("url") or "").strip()
            # 本地种子文件：前端把 .torrent 字节 base64 编好传来，这里原样上传给 qB。
            raw_tor = b""
            tor_hash = ""
            b64 = payload.get("torrent_b64")
            if b64:
                try:
                    # validate=True：'@@@' 这种既不是 base64 也不像种子的输入要报
                    # 得准（否则 b64decode 会默默丢掉非法字符、解出空字节，最后
                    # 报成「文件是空的」，用户不知道是自己选错了东西）。
                    raw_tor = base64.b64decode(str(b64), validate=True)
                except Exception:      # noqa: BLE001
                    self._json({"ok": False, "error": "种子内容不是合法的 base64"}, 400)
                    return
                good, info = torrent_check(raw_tor)
                if not good:
                    self._json({"ok": False, "error": info}, 400)
                    return
                tor_hash = info
                if not url:
                    url = "torrent:" + info      # 只为通过下面的空值校验，实际不走 URL 分支
            if not url:
                self._json({"ok": False, "error": "缺少链接"}, 400)
                return
            bad = link_problem(url)
            if bad:
                self._json({"ok": False, "error": bad}, 400)
                return
            cat_key = (payload.get("cat_key") or "other").strip()
            if cat_key not in cat_keys():
                cat_key = "other"
            meta = payload.get("meta") or {}
            name_hint = (payload.get("name") or "").strip()
            if not name_hint and raw_tor:
                # 上传的种子没有文件名可猜，用种子内部的名字（qB 建目录也用它）
                name_hint = torrent_name(raw_tor)
            # 下载落点细分到两层（tv/国漫）：
            #   cat_path 是前端带来的叶子分类（dmhy 给「国漫/日番」直接用；
            #   Prowlarr 只给「未分类」，此时 dl_target 会调一次 TMDB 识别补齐）。
            # 返回值一定在分类注册表里，绝不会落 media/other。
            cls_name = name_hint if cat_key == "adult" else (meta.get("title") or "").strip()
            if not cls_name and name_hint:
                # 用清洗后的剧名（去掉 [组名]、S01E187、2160p、编码等噪声）去
                # 查 TMDB，原始文件名直接搜基本搜不到。
                try:
                    cls_name = (episode_info(name_hint).get("show") or "").strip() or name_hint
                except Exception:      # noqa: BLE001
                    cls_name = name_hint
            target = organizer.dl_target(cat_key, payload.get("cat_path"), cls_name)
            disk_id = (payload.get("disk") or "").strip() or None
            try:
                # 馒头：mteam:<id> → 自己取种后**把 .torrent 字节直接上传**给 qB。
                # 不把带签名的临时地址丢给 qB 去抓——那条链路上 qB 不做重试，
                # dlv2 偶发 TLS 断连就会变成一个「添加失败」；我们这边能换签名重试。
                # 重试也失败时降级：把签名地址交给 qB 自己抓（它的 HTTP 客户端
                # 撑得住，实测能一次拿下来），至少不让用户白点。
                if raw_tor:
                    if tor_hash:
                        _preview_clear_hash(tor_hash)
                    fname = (payload.get("filename") or "").strip() \
                        or (torrent_name(raw_tor) or "finder") + ".torrent"
                    if not fname.lower().endswith(".torrent"):
                        fname += ".torrent"
                    ok = QB_CLIENT.add_file(raw_tor, fname, target, info_hash=tor_hash, disk_id=disk_id)
                elif url.startswith("mteam:"):
                    tid = url[len("mteam:"):]
                    blocked = _check_mteam_ratio_guard(tid, is_free_hint=payload.get("free"))
                    if blocked:
                        self._json(blocked, 200)
                        return
                    try:
                        mt = mteam_torrent(tid)
                        _preview_clear_hash(mt["info_hash"])
                        ok = QB_CLIENT.add_file(mt["raw"], mt["name"] + ".torrent",
                                                target, info_hash=mt["info_hash"], disk_id=disk_id)
                    except MteamBizError as exc:
                        # 业务/限流错误绝不再二次撞接口降级给 qB 抓，直接把真实原因返回前端
                        print(f"[find-helper] 馒头取种业务拒绝 tid={tid}：{exc}", flush=True)
                        self._json({"ok": False, "error": f"馒头接口限流/拒绝：{exc}"}, 200)
                        return
                    except Exception as exc:  # noqa: BLE001
                        print(f"[find-helper] 馒头取种失败，降级交给 qB 抓："
                              f"{type(exc).__name__}: {exc}", flush=True)
                        ok = QB_CLIENT.add(mteam_dl_url(tid), target, disk_id=disk_id)
                else:
                    _ih0 = btih_of(url)
                    if _ih0:
                        _preview_clear_hash(_ih0)
                    ok = QB_CLIENT.add(url, target, disk_id=disk_id)
                # 用户在详情卡确认过片名，把元数据记下来，入库时据此建目录 + 写 nfo
                if ok and meta.get("title"):
                    organizer.set_pending_meta(name_hint, {
                        "title": meta.get("title"),
                        "year": meta.get("year") or "",
                        "tmdb_id": meta.get("tmdb_id"),
                        "season": meta.get("season"),
                        "episode": meta.get("episode"),
                        "kind": meta.get("kind") or "movie",
                    })
                self._json({"ok": bool(ok), "cat_key": target,
                            "message": (f"已加入下载队列 → {target}/" if ok
                                        else "qBittorrent 拒绝了任务")})
            except Exception as exc:
                self._err(exc)
            return

        if parsed.path == "/api/categories":
            # 新建用户自建分类（「保存到位置」弹窗）。cat 形如 tv/日番/长篇连载，
            # 校验（层级/合法字符/重名）与落盘都在 organizer.register_user_cat，
            # 成功后立即进注册表，不用等 10 分钟一轮的同步。
            cat = (payload.get("cat") or "").strip().strip("/")
            try:
                ok, err = organizer.register_user_cat(cat)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
                return
            if not ok:
                self._json({"ok": False, "error": err}, 400)
                return
            self._json({"ok": True, "cat": cat, "kind": organizer.cat_kind(cat),
                        "media_dir": organizer.user_cat_media_root(cat),
                        "message": f"已创建分类「{cat}」"})
            return

        if parsed.path == "/api/preview":
            # 图片预览（异步）：立刻回 task，下载在后台，进度走 /api/preview/status。
            code, out = preview_start(payload.get("url"), payload.get("index"))
            self._json(out, code)
            return

        if parsed.path == "/api/files":
            # 种子内多文件选集下载：
            #   mode="list"  POST {url}        → 用 qB fetchMetadata 即时解析，返回文件列表（不入队、不下载）
            #   mode="pick"  POST {url, indices, cat_key, name} → 暂停入队 → 等元数据 → 只下选中文件 → 恢复
            mode = (payload.get("mode") or "list").strip()
            try:
                # 已经在 qB 里的种子（对账清单里点「补齐」走这条）：
                # 不走 fetchMetadata（对已存在的种子它只会返回空）、不重新入队、
                # 不改分类落点 —— 只读它的文件清单，或者按勾选改优先级。
                _url0 = (payload.get("url") or "").strip()
                if _url0.startswith("qbtorrent:"):
                    h0 = _url0[len("qbtorrent:"):]
                    if mode == "list":
                        code, data = qb_files_list(h0)
                    else:
                        code, data = qb_files_pick(h0, payload.get("indices"))
                    self._json(data, code)
                    return

                if mode == "list":
                    url = (payload.get("url") or "").strip()
                    if not url:
                        self._json({"ok": False, "error": "缺少链接"}, 400)
                        return
                    # 馒头：自己抓 .torrent 解析文件列表。qB 的 fetchMetadata 只认
                    # 磁力，喂它 http 直链会返回 {}，所以这条路不走 qB。
                    if url.startswith("mteam:"):
                        try:
                            meta = mteam_torrent(url[len("mteam:"):])
                        except MteamBizError as exc:  # noqa: BLE001
                            # 馒头主动拒绝：不是网络问题，重试没有意义，把原话
                            # 和可行出路一起给出去（用户点「重试」只会更糟）
                            self._json({"ok": False, "biz": True,
                                        "error": f"馒头：{exc}",
                                        "hint": "同一资源当天最多取种 10 次。"
                                                "已经加过的种子不需要重新解析 —— "
                                                "直接在「入库记录」里点「⧉ 集」管理集数。"})
                            return
                        except Exception as exc:  # noqa: BLE001
                            self._json({"ok": False,
                                        "error": f"取种失败：{exc}"}, 502)
                            return
                        _ih = meta["info_hash"]
                        _inq = _in_qb_formal(_ih)
                        _files = _merge_qb_state(meta["files"], _ih) if _inq else meta["files"]
                        self._json({"ok": True, "name": meta["name"],
                                    "files": _files,
                                    "infohash": _ih,
                                    "in_qb": _inq,
                                    "pending": not _files})
                        return
                    # fetchMetadata 是异步的：首次调用触发 qB 后台拉元数据，可能立即返回空。
                    # 这里做几次短轮询，尽量一次就返回文件列表。
                    name, files, ih = QB_CLIENT.fetch_metadata(url)
                    for _ in range(10):
                        if files:
                            break
                        time.sleep(0.5)
                        name, files, ih = QB_CLIENT.fetch_metadata(url)
                    if not files:
                        self._json({"ok": True, "name": name or "", "files": [],
                                    "pending": True,
                                    "hint": "元数据暂未就绪，请稍后重试"})
                        return
                    _inq = _in_qb_formal(ih)
                    _files = _merge_qb_state(files, ih) if _inq else files
                    self._json({"ok": True, "name": name or "", "files": _files,
                                "infohash": ih, "pending": False,
                                "in_qb": _inq})
                    return

                if mode == "pick":
                    url = (payload.get("url") or "").strip()
                    indices = payload.get("indices") or []
                    cat_key = (payload.get("cat_key") or "other").strip()
                    if cat_key not in cat_keys():
                        cat_key = "other"
                    if not url or not indices:
                        self._json({"ok": False, "error": "缺少链接或文件选择"}, 400)
                        return
                    # 落点与 /api/add 同一套规则（细分到 tv/国漫 这类分类）
                    _meta = payload.get("meta") or {}
                    _cls = (_meta.get("title") or "").strip()
                    _nm = (payload.get("name") or "").strip()
                    if not _cls and _nm:
                        try:
                            _cls = (episode_info(_nm).get("show") or "").strip() or _nm
                        except Exception:   # noqa: BLE001
                            _cls = _nm
                    target = organizer.dl_target(cat_key, payload.get("cat_path"), _cls)
                    # 暂停加入，拿到 hash（qB 处理 add 是异步的，短轮询等它出现在列表）。
                    # 馒头走「自己取种 + 上传字节」，infoHash 事先就有，直接按它定位；
                    # 其它源还是磁力，能取到 btih 就按 btih 查，取不到退回前后差集。
                    known_ih = ""
                    before = None
                    if url.startswith("mteam:"):
                        mt = mteam_torrent(url[len("mteam:"):])
                        known_ih = mt["info_hash"]
                        _preview_clear_hash(known_ih)
                        QB_CLIENT.add_file(mt["raw"], mt["name"] + ".torrent",
                                           target, paused=True, info_hash=known_ih)
                        want_ih = known_ih
                    else:
                        want_ih = btih_of(url)
                        if want_ih:
                            _preview_clear_hash(want_ih)
                        if not want_ih:
                            try:
                                before = QB_CLIENT.all_hashes()
                            except Exception:      # noqa: BLE001
                                before = None
                        QB_CLIENT.add(url, target, paused=True)
                    h = None
                    for _ in range(12):
                        if known_ih:
                            h = known_ih if QB_CLIENT.has_torrent(known_ih) else None
                        elif want_ih:
                            h, _ = QB_CLIENT.find_torrent_by_url(url)
                        elif before is not None:
                            try:
                                new = QB_CLIENT.all_hashes() - before
                            except Exception:  # noqa: BLE001
                                new = set()
                            if new:
                                h = new.pop()
                        if h:
                            break
                        time.sleep(0.5)
                    if not h:
                        # ★ 2026-11-21（长测第 40 轮）：这不是「内部错误」。任务已经
                        #   加进 qB 了（暂停状态），只是种子信息还没被 DHT 拉下来。
                        #   回 409 让前端重试，并说清「可以在任务行把它删掉」。
                        self._json({"ok": False,
                                    "error": "已加入 qB，但还没拿到种子信息（DHT 还在拉元数据）。"
                                             "稍等几秒再点一次；这一次加入的那个可以在任务行删掉"}, 409)
                        return
                    # 磁力元数据可能尚未就绪（DHT 拉取中），轮询等待文件列表出现
                    files = []
                    for _ in range(20):
                        files = QB_CLIENT.files(h)
                        if files:
                            break
                        time.sleep(0.5)
                    if not files:
                        # ★ 2026-11-21（长测第 40 轮）：**绝不降级成「全下」**。
                        #   用户勾的是「只要这几集」，等不到元数据就整包拉下来
                        #   可能几十 GB，而且会顶掉配额、挤掉别的任务。宁可暂停 +
                        #   如实说没开始，让用户过几秒再点一次。
                        try:
                            QB_CLIENT.pause(h)
                        except Exception:   # noqa: BLE001
                            pass
                        self._json({"ok": False,
                                    "error": "种子加进来了，但元数据一直没到位（文件列表还没拉下来）。"
                                             "这一次没有开始下载，任务已暂停 —— 过几秒再点一次；"
                                             "不想等了可以在任务行删掉它"}, 409)
                        return
                    ok = QB_CLIENT.set_file_prio(h, indices)
                    # 记录待入库元数据（选集下载也照常入库）
                    name_hint = (payload.get("name") or "").strip()
                    meta = payload.get("meta") or {}
                    if ok and meta.get("title"):
                        organizer.set_pending_meta(name_hint, {
                            "title": meta.get("title"),
                            "year": meta.get("year") or "",
                            "tmdb_id": meta.get("tmdb_id"),
                            "season": meta.get("season"),
                            "episode": meta.get("episode"),
                            "kind": meta.get("kind") or "movie",
                        })
                    self._json({"ok": bool(ok), "message": ("已开始下载选中文件" if ok else "qB 拒绝了任务")})
                    return
                self._json({"ok": False, "error": "未知 mode"}, 400)
            except Exception as exc:
                self._err(exc)
            return

        if parsed.path == "/api/autoresume":
            # payload 已由 do_POST 顶部解析好（body 读不到时会安静收摊）
            if "on" in payload:                 # 运行时开关（重启回到 .env）
                self._json({"ok": True, "on": resumer.set_on(bool(payload.get("on")))})
                return
            hs = payload.get("hashes") or []
            if isinstance(hs, str):
                hs = [x for x in hs.replace("|", " ").split() if x]
            d = resumer.act(hs, all_=bool(payload.get("all")),
                            force=bool(payload.get("force")), reason="manual")
            self._json(d, 200 if d.get("ok") else 400)
            return

        if parsed.path == "/api/task":
            # 对下载中的任务操作：pause / resume / delete
            # delete = 三项删除（种子 + 下载文件 + 媒体库硬链接 + 入库记录），
            #   与「入库记录」里的删除完全同一套语义：删除就是不要了，三处一起清。
            #   不要在这里留「只删种子、保留文件」的口子——那会造出种子没了、
            #   库里副本还在的孤儿，任何自动同步都不会再发现它（磁盘永不返还）。
            action = (payload.get("action") or "").strip()
            hashes = (payload.get("hash") or "").strip()
            if not action or not hashes:
                self._json({"ok": False, "error": "缺少 action 或 hash"}, 400)
                return
            try:
                if action == "pause":
                    ok = QB_CLIENT.pause(hashes)
                    # ★ 不能只回 {"ok": false}：前端拿到它不会提示任何东西，
                    #   用户点了「暂停」看不出成没成，只会觉得按钮坏了。
                    self._json({"ok": True} if ok else
                               {"ok": False, "error": "qBittorrent 没接受暂停请求，请确认它还在运行"},
                               200 if ok else 503)
                    return
                if action == "resume":
                    ok = QB_CLIENT.resume(hashes)
                    # ★ 不能只回 {"ok": false}：前端拿到它不会提示任何东西，
                    #   用户点了「恢复」看不出成没成，只会觉得按钮坏了。
                    self._json({"ok": True} if ok else
                               {"ok": False, "error": "qBittorrent 没接受恢复请求，请确认它还在运行"},
                               200 if ok else 503)
                    return
                if action == "force":
                    # 「强制继续」：qB 里那颗种子可能是排队中被压住、或者卡在
                    # error 上起不来。setForceStart 让它跳过队列与限速，再 start。
                    hlist = [h.strip() for h in hashes.replace("|", " ").split() if h.strip()]
                    if not hlist:
                        self._json({"ok": False, "error": "缺少 hash"}, 400)
                        return
                    d = resumer.act(hlist, force=True, reason="manual-force")
                    self._json(d, 200 if d.get("ok") else 503)
                    return
                if action == "top":
                    # 「插队并强制开始」：qB 的队列按加入时间排，用户手动挑的片子
                    # 常常排在几十个后面等。topPrio 把它挪到队首，setForceStart
                    # 让它不受 max_active_downloads 限制 —— 想先下哪个就先下哪个。
                    hlist = [h.strip() for h in hashes.replace("|", " ").split() if h.strip()]
                    if not hlist:
                        self._json({"ok": False, "error": "缺少 hash"}, 400)
                        return
                    joint = "|".join(hlist)
                    QB_CLIENT.call("/api/v2/torrents/topPrio", {"hashes": joint})
                    QB_CLIENT.call("/api/v2/torrents/setForceStart",
                                   {"hashes": joint, "value": "true"})
                    ok = QB_CLIENT.resume(joint)
                    self._json({"ok": True} if ok else
                               {"ok": False, "error": "qBittorrent 没接受「优先」请求，请确认它还在运行"},
                               200 if ok else 503)
                    return
                if action == "redownload":
                    # 「重新校验并下载」：整盘丢过之后 qB 全是 missingFiles，
                    #   只点「继续」不会重下（它以为文件在、只是没连上），
                    #   必须先 recheck 让进度归零，才会真的开始拉数据。
                    # ★ 2026-11-18：可选 cat_key —— 顺手换落点（改分类 + 改
                    #   save_path），等价于「搜索 → 下载」时选位置。顺序必须是
                    #   先改落点再 recheck：recheck 会立刻按新路径找文件。
                    # ★ 2026-11-19 测试：坏 hash（"zz"）原来先打 qB，qB 不可达时
                    #   回 503「外部服务连不上」—— 把「参数写错了」说成「服务挂了」，
                    #   还白等 2 秒。入参校验必须排在外部调用之前。
                    hlist = [h.strip() for h in hashes.replace("|", " ").split() if h.strip()]
                    badh = [x for x in hlist if not _QB_HASH_RE.match(x)]
                    if badh:
                        self._json({"ok": False,
                                    "error": "种子哈希格式不对：%s（要 40 位十六进制）"
                                             % str(badh[0])[:12]}, 400)
                        return
                    if not hlist:
                        self._json({"ok": False, "error": "缺少 hash"}, 400)
                        return
                    joint = "|".join(hlist)
                    cat = str(payload.get("cat_key") or "").strip().strip("/")
                    moved = ""
                    if cat:
                        if cat not in cat_keys():
                            self._json({"ok": False,
                                        "error": f"不认识的分类：{cat}"}, 400)
                            return
                        kind = cat.split("/", 1)[0]
                        try:
                            disk_id = organizer.pick_disk(kind)["id"]
                            # ★ 用 "/" 手工拼，不用 os.path.join：qB 要的是容器内
                            #   路径（永远是正斜杠），而 os.path.join 在 Windows
                            #   上会给出反斜杠混合的 `/data/downloads\tv/日番`。
                            save = (organizer.disk_dl_root(disk_id).rstrip("/")
                                    + "/" + cat)
                            QB_CLIENT.ensure_category(cat, disk_id)
                            QB_CLIENT.call("/api/v2/torrents/setCategory",
                                           {"hashes": joint, "category": cat})
                            QB_CLIENT.call("/api/v2/torrents/setLocation",
                                           {"hashes": joint, "location": save})
                            moved = f"，落点改为 {cat}"
                        except Exception as exc:
                            self._err(exc)
                            return
                    QB_CLIENT.call("/api/v2/torrents/recheck", {"hashes": joint})
                    ok = QB_CLIENT.resume(joint)
                    self._json({"ok": True,
                                "message": "已重新校验，校验完自动开始下载" + moved}
                               if ok else
                               {"ok": False, "error": "qBittorrent 没接受重新校验请求，请确认它还在运行"},
                               200 if ok else 503)
                    return
                if action == "delete":
                    # ★ 三项删除（与 /api/delete 行为完全一致）：种子 + 下载文件 +
                    #   媒体库硬链接 + 入库记录，一次全清。
                    #   以前这里是 delete_files=False「只摘种子、文件保留」，会留下
                    #   「种子没了、库里副本还在、记录还在」的半死状态：既不再做种，
                    #   也不会被 orphan/gone 同步发现（同步靠种子和记录驱动），
                    #   磁盘永远不返还。《生日快乐》《生死停留》的 6.58G 孤儿就是
                    #   这么留下的。用户口径：只要是删除，就是三处一起删。
                    hlist = [h.strip() for h in hashes.replace("|", " ").split() if h.strip()]
                    if not hlist:
                        self._json({"ok": False, "error": "缺少 hash"}, 400)
                        return
                    # 第 0 步：qB 探活。连不上整轮取消，一个字节都不动。
                    try:
                        QB_CLIENT.torrent_index()
                    except Exception as exc:  # noqa: BLE001
                        self._json({"ok": False,
                                    "error": f"qBittorrent 未响应（{type(exc).__name__}），"
                                             f"已取消删除，未改动任何文件。请稍后重试"}, 503)
                        return
                    # 第 1 步：hash → 入库记录。一个种子可能对应多条（合集按文件夹分组）
                    try:
                        recs = organizer.find_keys_by_hash(hlist)
                    except Exception:  # noqa: BLE001
                        recs = []
                    srcs = []
                    for r in recs:
                        s = r.get("src")
                        if s and s not in srcs:
                            srcs.append(s)
                    # 第 2 步：先删种子（qB 同时删掉 content_path 里的数据），
                    #   反过来会让 qB 转 missingFiles 甚至 resume 重下。
                    try:
                        QB_CLIENT.delete_hashes(hlist, delete_files=True)
                    except Exception as exc:  # noqa: BLE001
                        self._json({"ok": False,
                                    "error": f"qBittorrent 删除种子失败（{type(exc).__name__}），"
                                             f"已取消删除，请稍后重试"}, 502)
                        return
                    _bank_drop(hlist)        # 种子没了，仓库那份备份也别留着
                    # 立即从订阅 qB 缓存移除并通知订阅引擎（跳过 120s 宽限期，UI 秒同步）
                    with _SUB_QB_LOCK:
                        if isinstance(_SUB_QB_CACHE.get("torrents"), dict):
                            for _dh in hlist:
                                _SUB_QB_CACHE["torrents"].pop(str(_dh).lower(), None)
                    subscribe.notify_qb_deleted(hlist)
                    # 第 3 步：清媒体库硬链接 + 入库记录 + qB 没管到的残留
                    res = {"deleted": [], "failed": []}
                    if srcs:
                        try:
                            res = organizer.delete_entries(srcs, drop_files=True)
                        except Exception as exc:  # noqa: BLE001
                            self._err(exc)
                            return
                    print(f"[find-helper] 任务删除 {len(hlist)} 个种子"
                          f"（种子 + 下载文件 + 媒体库 + 记录全清，"
                          f"入库记录 {len(res.get('deleted') or [])} 条）", flush=True)
                    paths_changed()      # 刚摘掉硬链接，面板要立刻显示「已移出」
                    self._json({"ok": True, "torrents": len(hlist),
                                "deleted": res.get("deleted") or [],
                                "failed": res.get("failed") or []})
                    return
                self._json({"ok": False, "error": "未知操作"}, 400)
            except Exception as exc:
                self._err(exc)
            return

        if parsed.path == "/api/organize":
            # 立即整理：生产日志实测 18–43 秒（全盘扫下载目录 + 识别 + 建硬链接）。
            # 同步等就是「浏览器转圈半分钟」，所以前端带 async:true 走后台任务。
            # ★ 只读保护要在**派发之前**拦：否则 HTTP 先回 200+job，错误只留在任务里。
            if not _state_gate(self):
                return
            if payload.get("async"):
                job = _job_start("organize", "立即整理",
                                 lambda jid: _io_user_wrap("整理", Handler._organize_route)(
                                     _JobResponder(jid), payload))
                self._json({"ok": True, "async": True, "job": job})
                return
            _io_user_wrap("整理", self._organize_route)(payload)
            return

        if parsed.path == "/api/reidentify":
            # 重新识别已入库记录：支持单条 src（同步）或批量 srcs（可 async）。
            srcs = payload.get("srcs")
            if isinstance(srcs, list) and srcs:
                if payload.get("async"):
                    job = _job_start("reidentify", f"重新识别 {len(srcs)} 项",
                                     lambda jid: _reidentify_batch_job(_JobResponder(jid), srcs))
                    self._json({"ok": True, "async": True, "job": job})
                    return
                _reidentify_batch_job(self, srcs)
                return
            src = (payload.get("src") or "").strip()
            if not src:
                self._json({"ok": False, "error": "缺少 src"}, 400)
                return
            try:
                # sync=True：用户手点的重新识别，成功后再点名让 Jellyfin 重刮
                # 这一条（全库扫描不会重刮路径没变的老条目）。
                res = organizer.reidentify(src, sync=True)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
                return
            print(f"[find-helper] 重新识别 {src}："
                  + (f"{res.get('old_target') or '(无)'} → {res.get('new_target') or '(失败)'}"
                     if res.get("ok") else f"失败（{res.get('error')}）"))
            if res.get("ok"):
                jf_forget()       # 目录变了 → Jellyfin 的 itemId 也变了
            self._json(res, 200 if res.get("ok") else 422)
            return

        if parsed.path == "/api/library/match":
            # 手动识别：用户点选的 TMDB 条目要落到这条记录上。
            # 只收 src + tmdb_id(+kind)，片名/年份一律由 organizer.manual_match
            # 按 id 现查 —— 前端传上来的标题只是搜索结果里的快照，信它就会出现
            # 「目录名是 A、nfo 里是 B」的错配。
            src = (payload.get("src") or "").strip()
            tid = str(payload.get("tmdb_id") or "").strip()
            kind = (payload.get("kind") or "").strip()
            if not src or not tid:
                self._json({"ok": False, "error": "缺少 src 或 tmdb_id"}, 400)
                return
            try:
                res = organizer.manual_match(src, tid, kind)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
                return
            print(f"[find-helper] 手动识别 {src} → tmdb:{tid}："
                  + (f"{res.get('old_target') or '(无)'} → {res.get('new_target')}"
                     if res.get("ok") else f"失败（{res.get('error')}）"))
            if res.get("ok"):
                jf_forget()       # 新目录 = 新 itemId
                jf = res.get("jellyfin") or {}
                if jf:
                    print("[find-helper]   Jellyfin "
                          + ("已跟上（tmdb %s）" % jf.get("tmdb_id")
                             if jf.get("synced") else
                             "还没跟上（%s）" % ("扫描未完成" if not jf.get("found")
                                              else "条目在但 id 仍是 %s" % (jf.get("tmdb_id") or "空"))))
            self._json(res, 200 if res.get("ok") else 422)
            return

        if parsed.path == "/api/jf/sync":
            # 让 Jellyfin 重新认这一条 —— 入库页详情里的「⟳ 同步 Jellyfin」。
            # 手动识别/重新识别成功时已经自动触发过一次；这个是给「当时 Jellyfin
            # 还在扫描、没跟上」以及「Jellyfin 那边被别的刮削改过」补的入口。
            #
            # ★ 默认异步：改名后要等 Jellyfin 扫到新路径才谈得上比对，实测这条
            #   最典型的路径固定等满 15.44 秒（走识别通道再加 12 秒）。同步等会
            #   把 HTTP 请求和前端按钮一起卡住，所以 POST 只负责「起任务」，
            #   结论由前端轮询 GET 拿。想要同步结果（脚本/测试）传 sync=1。
            q = dict(urllib.parse.parse_qsl(parsed.query or ""))
            src = (payload.get("src") or q.get("src") or "").strip()
            if not src:
                self._json({"ok": False, "error": "缺少 src"}, 400)
                return
            rec = organizer.get_entry(src) or {}
            target = rec.get("target") or ""
            if not target:
                self._json({"ok": False, "error": "这条记录没有入库路径（还没入库？）"}, 404)
                return
            if q.get("status") in ("1", "true"):
                # POST 也能当查询用：有些客户端（以及 form 提交）发不了 GET 参数
                st = organizer.jf_sync_status(target)
                st["target"] = target
                self._json(st)
                return
            try:
                if str(payload.get("sync") or q.get("sync") or "") in ("1", "true"):
                    res = organizer.jf_sync_meta(target, rec.get("meta") or {})
                    print(f"[find-helper] 同步 Jellyfin {src}："
                          + (f"已一致（tmdb {res.get('tmdb_id')}）" if res.get("synced")
                             else f"未跟上（found={res.get('found')}，id={res.get('tmdb_id') or '空'}）"))
                else:
                    res = organizer.jf_sync_meta_async(target, rec.get("meta") or {})
                    print(f"[find-helper] 同步 Jellyfin {src}：已排队（后台核对）")
            except Exception as exc:  # noqa: BLE001
                self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 502)
                return
            res["target"] = target
            self._json(res, 200 if res.get("ok") else 502)
            return

        if parsed.path == "/api/relocate":
            if not _state_gate(self):
                return
            if payload.get("async"):
                src0 = str(payload.get("src") or "")
                job = _job_start("relocate", f"移动 {src0[:40]}",
                                 lambda jid: _io_user_wrap("移动", Handler._relocate_route)(
                                     _JobResponder(jid), payload))
                self._json({"ok": True, "async": True, "job": job})
                return
            _io_user_wrap("移动", self._relocate_route)(payload)
            return

        if parsed.path == "/api/reep":
            # 按下载源文件名重排一条记录的季集命名（集号回填）：
            #   {src, apply?, tmdb_id?}
            # apply 缺省 = dry-run，只回映射表不动磁盘；apply=true 才真正改。
            # ★ 必须进程内做：手工 mv 会被 check_stale 判成外部删除，连种子带
            #   下载数据一起清（60 秒内）。
            src = (payload.get("src") or "").strip()
            if not src:
                self._json({"ok": False, "error": "缺少 src"}, 400)
                return
            try:
                res = organizer.renumber_episodes(
                    src, apply=bool(payload.get("apply")),
                    tmdb_id=payload.get("tmdb_id"))
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
                return
            if res.get("ok"):
                print(f"[find-helper] 集号回填 {'执行' if payload.get('apply') else '预演'} "
                      f"{src}：{res.get('changed')} 个文件"
                      + ("（dry-run，未动磁盘）" if res.get("dry_run") else ""))
                if payload.get("apply") and not res.get("dry_run"):
                    jf_forget()   # 文件改名后 Jellyfin 会重算条目
            else:
                print(f"[find-helper] 集号回填 {src} 失败：{res.get('error')}")
            self._json(res, 200 if res.get("ok") else 422)
            return

        if parsed.path == "/api/relayout":
            # 按**下载源**的结构重建一条记录的媒体库链接：
            #   {src, subdir}
            # 专治「入库时被拍平」的合集（8 月/9 月：CHS/CHT/RAW 全摊在合集根），
            # relocate 的 preserve 救不了它——结构信息在旧路径里已经丢了。
            # 同样必须走进程内，不能改 organized.json。
            src = (payload.get("src") or "").strip()
            if not src:
                self._json({"ok": False, "error": "缺少 src"}, 400)
                return
            try:
                res = organizer.relayout_by_source(src, payload.get("subdir") or "")
            except Exception as exc:  # noqa: BLE001
                self._json({"ok": False,
                            "error": f"{type(exc).__name__}: {exc}"}, 500)
                return
            if res.get("ok"):
                print(f"[find-helper] 按源重排 {res.get('src')} → {res.get('dir')}"
                      f"（{res.get('files')} 个文件，摘旧链 {res.get('removed')} 个）")
                jf_forget()
            else:
                print(f"[find-helper] 按源重排 {src} 失败：{res.get('error')}")
            self._json(res, 200 if res.get("ok") else 422)
            return

        if parsed.path == "/api/eps/prio":
            # 选集下载：add 里的集设为下载、drop 里的集设为不下载。
            # ★ 已完成（progress ≥ 99.9%）的文件**不许被置 0** —— 那等于把这几集
            #   从任务里摘出去，做种立刻停、下次校验还会触发重下（set_file_prio
            #   踩过同样的坑）。真要让它们消失只能走「移出媒体库」。
            src = (payload.get("src") or "").strip()

            def _ints(key):
                out = []
                for x in (payload.get(key) or []):
                    try:
                        out.append(int(x))
                    except (TypeError, ValueError):
                        pass
                return out

            add, drop = _ints("add"), _ints("drop")
            if not src or (not add and not drop):
                self._json({"ok": False, "error": "缺少 src 或集选择"}, 400)
                return
            rec = organizer.get_entry(src) or {}
            hash_ = (rec.get("hash") or "").lower()
            if not hash_:
                self._json({"ok": False, "error": "这条记录没有种子 hash（不是 finder 加的？），无法选集"},
                           400)
                return
            try:
                files = QB_CLIENT.files(hash_)
            except Exception as exc:  # noqa: BLE001
                self._json({"ok": False,
                            "error": f"qBittorrent 未响应（{type(exc).__name__}），未做任何改动"}, 503)
                return
            byidx = {f["index"]: f for f in files if f["index"] is not None}
            changed, skipped, added_names = 0, [], []
            failed = []          # 设优先级失败的集（qB 抖动/hash 失效）
            # ★ 集号在这颗种子里的文件列表中不存在时必须报出来（第 50 轮）：
            #   旧代码 `if not f: continue` —— 前端拿着过期的集号（qB recheck 后
            #   顺序变了、或页面开着没刷新）一次勾 3 集，实际只改了 1 个，
            #   界面照样弹「已勾选这几集」，用户以为排上了，其实没有。
            missing = []
            for i in add:
                f = byidx.get(i)
                if not f:
                    missing.append(i)
                    continue
                added_names.append(os.path.basename(f["name"]))
                if (f["priority"] or 0) != 1:
                    try:
                        QB_CLIENT.call("/api/v2/torrents/filePrio",
                                       {"hash": hash_, "id": str(i), "priority": "1"})
                        changed += 1
                    except Exception as exc:   # noqa: BLE001
                        # ★ 以前这里 pass。全失败也照样返回 ok=True 并 resume，
                        #   用户以为「已勾选这几集」，实际整个种子开始全量下载，
                        #   把磁盘灌满。现在记下来、且不 resume。
                        failed.append("%s(%s)" % (os.path.basename(f["name"]),
                                                  type(exc).__name__))
            for i in drop:
                f = byidx.get(i)
                if not f:
                    if i not in missing:
                        missing.append(i)
                    continue
                if f["progress"] >= 0.999:
                    skipped.append(os.path.basename(f["name"]))
                    continue
                if (f["priority"] or 0) != 0:
                    try:
                        QB_CLIENT.call("/api/v2/torrents/filePrio",
                                       {"hash": hash_, "id": str(i), "priority": "0"})
                        changed += 1
                    except Exception as exc:   # noqa: BLE001
                        failed.append("%s(%s)" % (os.path.basename(f["name"]),
                                                  type(exc).__name__))
            if add and not failed:
                # 一个都没设成功就别 resume：resume 会把「本该跳过」的文件
                # 也拉下来，磁盘直接被整包灌满
                try:
                    QB_CLIENT.resume(hash_)
                except Exception:   # noqa: BLE001
                    pass
            # 之前「移出媒体库」的集，重新勾选下载就等于反悔：把 dropped 名单
            # 清掉，让补链把它们放回去（文件还在的话立刻生效）。
            restored = None
            if added_names:
                try:
                    rr = organizer.ep_restore(src, added_names)
                    if rr.get("ok"):
                        restored = {"freed": rr.get("freed"), "relinked": rr.get("relinked")}
                except Exception as exc:  # noqa: BLE001
                    print(f"[find-helper] 恢复补链失败 {src}: {exc}", flush=True)
            paths_changed()      # 恢复补链可能刚把文件链回来，别让缓存压 20 秒
            _miss_msg = ""
            if missing:
                _miss_msg = ("有 %d 个集号在这颗种子里找不到（qB 的文件列表可能已经变了，"
                             "刷新页面重新选一次）：%s"
                             % (len(missing), "、".join(str(x) for x in missing[:5])))
            self._json({"ok": not failed, "changed": changed, "restored": restored,
                        "skipped_done": skipped, "failed": failed,
                        "missing": missing, "missing_msg": _miss_msg,
                        "error": ("有 %d 个文件没能设置下载优先级（qB 未响应），"
                                  "已保持原状、未恢复下载：%s"
                                  % (len(failed), "、".join(failed[:3]))) if failed else "",
                        "note": ("已下载完成的文件不会被取消（取消等于停掉做种），"
                                 "如需从库里移除请用「移出媒体库」") if skipped else ""})
            return

        if parsed.path == "/api/eps/remove":
            # 集级删除：默认只摘**媒体库硬链接**，下载区那份原封不动（继续做种），
            # 绝不动种子 —— 整条删除走 /api/delete，两者语义不能混。
            # stop=True 时额外把未下完的集从任务里摘出去（不再下载）。
            src = (payload.get("src") or "").strip()
            names = payload.get("names") or ([payload.get("name")] if payload.get("name") else [])
            names = [s for s in names if isinstance(s, str) and s.strip()]
            if not src or not names:
                self._json({"ok": False, "error": "缺少 src 或要移除的集"}, 400)
                return
            try:
                res = organizer.ep_remove(src, names)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
                return
            stopped = 0
            if res.get("ok") and payload.get("stop"):
                hash_ = ((organizer.get_entry(src) or {}).get("hash") or "").lower()
                if hash_:
                    try:
                        want = {os.path.basename(n) for n in names}
                        for f in QB_CLIENT.files(hash_):
                            if (os.path.basename(f["name"]) in want
                                    and f["progress"] < 0.999 and (f["priority"] or 0)):
                                QB_CLIENT.call("/api/v2/torrents/filePrio",
                                               {"hash": hash_, "id": str(f["index"]),
                                                "priority": "0"})
                                stopped += 1
                    except Exception as exc:  # noqa: BLE001
                        print(f"[find-helper] 停止下载失败 {src}: {exc}", flush=True)
            res["stopped"] = stopped
            if res.get("ok"):
                paths_changed()      # 刚摘掉硬链接，面板必须立刻显示「已移出」
                print(f"[find-helper] 集级删除 {len(res.get('removed') or [])} 个文件"
                      f"（{src}），种子保留", flush=True)
            self._json(res)
            return

        if parsed.path == "/api/eps/prune":
            # 按媒体库路径精确摘记录（不动种子）。给「库侧已经没了、名字还留在
            # 记录里」的批量清理用 —— 合集包同名文件多，按名字摘会误伤活着的。
            # 只摘记录、不动下载区（继续做种），所以不需要先给 qB 探活。
            src = (payload.get("src") or "").strip()
            tos = payload.get("tos") or []
            tos = [s for s in tos if isinstance(s, str) and s.strip()]
            if not src or not tos:
                self._json({"ok": False, "error": "缺少 src 或要摘的文件路径"}, 400)
                return
            try:
                res = organizer.ep_prune(src, tos)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
                return
            if res.get("ok"):
                paths_changed()
                print(f"[find-helper] 按路径清理 {len(res.get('removed') or [])} 个文件"
                      f"（{src}），记录剩余 {res.get('kept')} 个", flush=True)
            self._json(res)
            return

        if parsed.path == "/api/eps/restore":
            src = (payload.get("src") or "").strip()
            names = payload.get("names") or ([payload.get("name")] if payload.get("name") else [])
            names = [s for s in names if isinstance(s, str) and s.strip()]
            if not src or not names:
                self._json({"ok": False, "error": "缺少 src 或要恢复的集"}, 400)
                return
            # 哪些是「文件本身已经完整」的：只有它们能绕过整条种子的下载中闸门
            ready = []
            hash_ = ((organizer.get_entry(src) or {}).get("hash") or "").lower()
            if hash_:
                try:
                    want = {os.path.basename(n) for n in names}
                    ready = [os.path.basename(f["name"]) for f in QB_CLIENT.files(hash_)
                             if os.path.basename(f["name"]) in want
                             and f["progress"] >= 0.999]
                except Exception:   # noqa: BLE001  qB 不可达就退回保守路径
                    ready = []
            try:
                _res = organizer.ep_restore(src, names, ready=ready)
                paths_changed()      # 刚链回来的文件要立刻算「库内」
                self._json(_res)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/badfiles/clear":
            # 清掉「入库前闸门」的坏文件登记（不删盘上任何文件，只是把提示清空）。
            # 文件再坏也已经被挡在库外了，这张表纯粹是给人看的清单。
            try:
                n = organizer.clear_bad()
                _BADFILES.update({"at": 0.0, "val": None})   # 立刻作废预览缓存
                self._json({"ok": True, "cleared": n})
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/jf/purge":
            # 清理 Jellyfin 幽灵条目（刷流页「清理幽灵条目」按钮）。
            # ★ 只删「路径为空 / 文件不存在」的条目 —— Jellyfin 的 DELETE 对
            #   存在的文件会**连盘上文件一起删**（2026-11-17 那次事故就是把刚
            #   抢救回来的 98 GB 删了），所以这里重扫一遍、数量对不上就要求刷新。
            prev = organizer.jf_ghost_preview(fresh=True)   # 动手前必须重扫
            if not prev.get("ok"):
                self._json({"ok": False, "error": prev.get("error") or "读不到 Jellyfin"}, 503)
                return
            want = int(prev.get("total") or 0)
            if not want:
                self._json({"ok": True, "deleted": 0, "total": 0,
                            "msg": "Jellyfin 里没有幽灵条目"})
                return
            confirm = payload.get("confirm")
            try:
                confirm = int(confirm) if confirm not in (None, "") else None
            except (TypeError, ValueError):
                self._json({"ok": False, "error": "confirm 必须是数字", "total": want}, 400)
                return
            if confirm != want:
                self._json({"ok": False, "total": want,
                            "error": f"待清理的数量变了（现在 {want} 个），再点一次看最新的"}, 409)
                return
            res = organizer.jf_purge_missing()
            if res.get("aborted"):
                self._json({"ok": False, "error": res.get("error") or "已放弃"}, 409)
                return
            done, bad = len(res.get("deleted") or []), len(res.get("failed") or [])
            print(f"[find-helper] 清理 Jellyfin 幽灵条目 {done} 个"
                  + (f"，{bad} 个失败" if bad else ""))
            self._json({"ok": True, "deleted": done, "failed": bad, "total": want,
                        "msg": f"已清理 {done} 个幽灵条目" + (f"，{bad} 个失败" if bad else "")})
            return

        if parsed.path == "/api/migrate":
            # 盘根迁移：把台账里 old_root 下的路径整体改到 new_root
            old_root = str(payload.get("old") or "").strip()
            new_root = str(payload.get("new") or "").strip()
            if not old_root or not new_root:
                self._json({"ok": False, "error": "old 和 new 都要给"}, 400)
                return
            dry = bool(payload.get("dry"))
            res = organizer.migrate_roots(old_root, new_root, dry=dry)
            if not res.get("ok"):
                self._json(res, 400)
                return
            if not dry:
                expect = payload.get("confirm")
                if expect is not None:
                    try:
                        expect_n = int(expect)
                    except (TypeError, ValueError):
                        expect_n = -1
                    if expect_n != int(res.get("records") or 0):
                        self._json({"ok": False,
                                    "error": "可迁移的记录数变了（现在 %d 条），刷新预览再试"
                                             % (res.get("records") or 0)}, 409)
                        return
                paths_changed()
            self._json(res)
            return

        if parsed.path in ("/api/resources/sync-qb", "/api/resources/scan-disk",
                          "/api/resources/check-pt"):
            # 三层的实现体都在 Handler._ledger_layer 里（同步/后台任务共用一份）。
            # 这三层在生产日志里分别是 18s / 59s / 23s，超过浏览器 60 秒红线的一半，
            # 所以前端一律带 async:true 走后台任务，按钮上走秒数。
            _which = parsed.path.rsplit("/", 1)[-1]
            # force=true 跳过 L1 的增量缓存（怀疑账本落后时用）
            _force = bool(payload.get("force"))
            if payload.get("async"):
                _lbl = {"sync-qb": "同步 qB 种子", "scan-disk": "核对磁盘文件",
                        "check-pt": "检查 PT 做种",
                        "scan-copies": "核对库内副本"}.get(_which, _which)
                job = _job_start(_which, _lbl,
                                 lambda jid, w=_which, f=_force: Handler._ledger_layer(
                                     _JobResponder(jid), w, force=f))
                self._json({"ok": True, "async": True, "job": job})
                return
            self._ledger_layer(_which, force=_force)
            return

        if parsed.path == "/api/disks/default":
            # 手动选盘策略：由用户在运维页选择默认写入盘（d1 / d2 / auto），立刻生效且重启保留
            try:
                want = str(payload.get("disk") or "auto").strip().lower()
                if want != "auto" and not disk_manager.is_disk_writable(want, state_dir=organizer.STATE_DIR):
                    self._json({"ok": False, "error": f"{want.upper()} 当前已设为只读（停止写入），请先恢复写入"}, 400)
                    return
                saved = organizer.set_media_disk_pref(want)
                lbl = "自动选盘" if saved == "auto" else f"{saved}（{to_host_path((organizer.disk_by_id(saved) or {}).get('root') or '')}）"
                self._json({"ok": True, "media_default": saved, "msg": f"默认下载盘已切换为：{lbl}"})
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/disks/add":
            try:
                hp = str(payload.get("host_path") or "").strip()
                lbl = str(payload.get("label") or "").strip()
                mode = str(payload.get("mode") or "rw").strip().lower()
                entry = disk_manager.add_disk(
                    hp, label=lbl, mode=mode,
                    running_disks=organizer.DISKS, host_roots=HOST_DISK_ROOTS,
                    state_dir=organizer.STATE_DIR)
                self._json({
                    "ok": True, "disk": entry, "pending_restart": True,
                    "msg": f"已添加 {entry['id'].upper()}（{entry['host_path']} → {entry['mount']}），请运行 apply-disks.bat 重启生效",
                })
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/disks/update":
            try:
                did = str(payload.get("id") or "").strip().lower()
                lbl = payload.get("label") if "label" in payload else None
                mode = payload.get("mode") if "mode" in payload else None
                hp = payload.get("host_path") if "host_path" in payload else None
                entry, needs_restart = disk_manager.update_disk(
                    did, label=lbl, mode=mode, host_path=hp,
                    running_disks=organizer.DISKS, host_roots=HOST_DISK_ROOTS,
                    state_dir=organizer.STATE_DIR)
                # 如果把当前手动默认盘设成了只读，自动切回自动选盘，避免新下载误落只读盘
                if entry.get("mode") == "ro" and organizer.get_media_disk_pref() == did:
                    organizer.set_media_disk_pref("auto")
                if needs_restart:
                    msg = f"已更新 {did.upper()} 宿主路径为 {entry['host_path']}，请运行 apply-disks.bat 重启生效"
                elif mode is not None:
                    msg = f"{did.upper()} 已切换为{'只读（停止写入）' if entry['mode'] == 'ro' else '正常读写'}（立即生效）"
                else:
                    msg = f"已更新 {did.upper()} 显示名称"
                self._json({"ok": True, "disk": entry, "pending_restart": needs_restart, "msg": msg})
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/disks/remove":
            try:
                did = str(payload.get("id") or "").strip().lower()
                purge = bool(payload.get("purge_records"))
                delete_qb = bool(payload.get("delete_qb", True)) if purge else False
                purge_stats = {}
                if purge:
                    ledger = resource_ledger.get_default_ledger()
                    purge_stats = disk_manager.purge_disk_records(
                        did, organizer, ledger=ledger, qb_client=QB_CLIENT,
                        delete_qb=delete_qb, state_dir=organizer.STATE_DIR)
                removed = disk_manager.remove_disk(
                    did, running_disks=organizer.DISKS, host_roots=HOST_DISK_ROOTS,
                    state_dir=organizer.STATE_DIR)
                if organizer.get_media_disk_pref() == did:
                    organizer.set_media_disk_pref("auto")
                extra = ""
                if purge:
                    extra = (f"（已清理 qB 种子 {purge_stats.get('qb_deleted', 0)} 个、"
                             f"库记录 {purge_stats.get('media_removed', 0)} 条、"
                             f"账本 {purge_stats.get('ledger_removed', 0)} 条）")
                self._json({
                    "ok": True, "removed": removed, "purge": purge_stats, "pending_restart": True,
                    "msg": f"已标记移除 {did.upper()}{extra}，请运行 apply-disks.bat 重启以解除挂载",
                })
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/disks/revert":
            try:
                disk_manager.revert_pending(
                    organizer.DISKS, HOST_DISK_ROOTS, state_dir=organizer.STATE_DIR)
                self._json({"ok": True, "msg": "已撤销未生效的磁盘增删/路径更改"})
            except Exception as exc:  # noqa: BLE001
                self._err(exc)
            return

        if parsed.path == "/api/jav/check-exists":
            titles = payload.get("titles") or []
            if not isinstance(titles, list):
                titles = []
            # 1) 提取待查标题里的规范番号
            title_to_code = {}
            wanted_codes = set()
            for t in titles[:200]:
                ts = str(t or "").strip()
                if not ts:
                    continue
                code = jav_meta.extract_code(ts) if jav_meta else None
                if code:
                    cu = code.upper()
                    title_to_code[ts] = cu
                    wanted_codes.add(cu)
            if not wanted_codes:
                self._json({"ok": True, "matches": {}})
                return

            # 2) 查成人影片墙（走内存 SWR 缓存，毫秒级）
            lib_by_code = {}
            try:
                am = adult_movies_list()
                for it in (am.get("items") or []):
                    c = str(it.get("code") or "").strip().upper()
                    if c in wanted_codes:
                        vids = [
                            {"name": str(v.get("name") or ""), "size": int(v.get("size") or 0)}
                            for v in (it.get("videos") or [])
                        ]
                        lib_by_code[c] = {
                            "actor": ((it.get("actresses") or [""])[0] or "").strip(),
                            "files": vids,
                        }
            except Exception:  # noqa: BLE001
                pass

            # 3) 查 qBittorrent 当前队列/做种任务（防止重复推送正在下载的番号）
            qb_by_code = {}
            try:
                for j in (QB_CLIENT.jobs() or []):
                    jn = str(j.get("name") or "").strip()
                    if not jn:
                        continue
                    jc = jav_meta.extract_code(jn) if jav_meta else None
                    if jc and jc.upper() in wanted_codes:
                        qb_by_code.setdefault(jc.upper(), []).append(jn)
            except Exception:  # noqa: BLE001
                pass

            matches = {}
            for ts, cu in title_to_code.items():
                lib_hit = lib_by_code.get(cu)
                qb_hits = qb_by_code.get(cu) or []
                if lib_hit or qb_hits:
                    matches[ts] = {
                        "code": cu,
                        "in_library": bool(lib_hit),
                        "in_qb": bool(qb_hits),
                        "actor": (lib_hit or {}).get("actor") or "",
                        "files": (lib_hit or {}).get("files") or [],
                        "qb_names": qb_hits[:3],
                    }
            self._json({"ok": True, "matches": matches})
            return

        if parsed.path == "/api/media/play-ticket":
            kind = str(payload.get("kind") or "").strip().lower()
            if kind == "adult":
                rel = str(payload.get("rel") or "").strip()
                fpath = _adult_resolve_file(rel)
                if not rel or not fpath:
                    self._json({"ok": False, "error": "视频文件不存在"}, 404)
                    return
                tok = _issue_play_ticket("adult", rel)
                ext = os.path.splitext(fpath)[1].lower() or ".mp4"
                safe_fn = urllib.parse.quote(f"video{ext}", safe=".")
                url = "/api/adult/file/%s?rel=%s&pt=%s" % (safe_fn, urllib.parse.quote(rel, safe="/"), tok)
                resp = {"ok": True, "ticket": tok, "url": url}
                sub_p = _find_sidecar_sub_for_video(fpath)
                if sub_p:
                    sub_ext = os.path.splitext(sub_p)[1].lower() or ".srt"
                    sub_tok = _issue_play_ticket("sub", sub_p)
                    resp["sub_url"] = "/api/jf/sub/adult/sub%s?pt=%s" % (sub_ext, sub_tok)
                self._json(resp)
                return
            if kind == "jf":
                jid = str(payload.get("id") or "").strip()
                if not re.match(r"^[0-9a-fA-F]{16,64}$", jid):
                    self._json({"ok": False, "error": "无效的 Jellyfin 条目 ID"}, 400)
                    return
                season_arg = payload.get("season")
                episode_arg = payload.get("episode")
                if season_arg is not None and episode_arg is not None:
                    try:
                        s_want = int(season_arg)
                        e_want = int(episode_arg)
                    except (TypeError, ValueError):
                        self._json({"ok": False, "error": "无效的季/集号"}, 400)
                        return
                    resolved_ep = ""
                    try:
                        for it in (_jf_library_snapshot() or []):
                            if str(it.get("jf_id") or "") == jid:
                                for s_obj in (it.get("seasons") or []):
                                    if int(s_obj.get("season", -1)) == s_want:
                                        resolved_ep = str((s_obj.get("ep_ids") or {}).get(str(e_want)) or "")
                                        break
                                break
                    except Exception:  # noqa: BLE001
                        pass
                    if not resolved_ep:
                        try:
                            eqs = urllib.parse.urlencode({
                                "Season": str(s_want),
                                "Fields": "Path,ParentIndexNumber,IndexNumber",
                            })
                            ed = _jf_api_get(f"/Shows/{urllib.parse.quote(jid)}/Episodes?{eqs}", timeout=6)
                            for ep in (ed or {}).get("Items") or []:
                                if ep.get("IndexNumber") == e_want:
                                    resolved_ep = str(ep.get("Id") or "").strip()
                                    ep_p = str(ep.get("Path") or "")
                                    e0 = os.path.splitext(ep_p)[1].lower()
                                    if resolved_ep and e0 in (".mkv", ".mp4", ".m4v", ".mov", ".webm", ".ts", ".m2ts", ".avi", ".wmv"):
                                        _JF_EP_EXT_CACHE[resolved_ep] = e0
                                    break
                        except Exception:  # noqa: BLE001
                            pass
                    if not resolved_ep:
                        self._json({"ok": False, "error": f"Jellyfin 尚未索引 S{s_want:02d}E{e_want:02d}，请先刷新媒体库"}, 404)
                        return
                    jid = resolved_ep

                ext = _JF_EP_EXT_CACHE.get(jid) or ""
                local_p = _JF_EP_PATH_CACHE.get(jid) or ""
                if not ext or not local_p:
                    try:
                        for it in (_jf_library_snapshot() or []):
                            if str(it.get("jf_id") or "") == jid:
                                p0 = str(it.get("local_path") or "")
                                if p0:
                                    local_p = p0
                                    _JF_EP_PATH_CACHE[jid] = p0
                                e0 = os.path.splitext(p0)[1].lower()
                                if e0 in (".mkv", ".mp4", ".m4v", ".mov", ".webm", ".ts", ".m2ts", ".avi", ".wmv"):
                                    ext = e0
                                    _JF_EP_EXT_CACHE[jid] = e0
                                break
                    except Exception:  # noqa: BLE001
                        pass
                if not ext or not local_p:
                    try:
                        it_d = _jf_api_get(f"/Items?Ids={urllib.parse.quote(jid)}&Fields=Path", timeout=4)
                        it0 = ((it_d or {}).get("Items") or [{}])[0]
                        jf_p0 = str(it0.get("Path") or "")
                        if jf_p0 and not local_p:
                            lp0 = organizer._jf_path_to_local(jf_p0)
                            if lp0:
                                local_p = lp0
                                _JF_EP_PATH_CACHE[jid] = lp0
                        e0 = os.path.splitext(jf_p0)[1].lower()
                        if e0 in (".mkv", ".mp4", ".m4v", ".mov", ".webm", ".ts", ".m2ts", ".avi", ".wmv"):
                            ext = e0
                            _JF_EP_EXT_CACHE[jid] = e0
                    except Exception:  # noqa: BLE001
                        pass
                if not ext:
                    ext = ".mkv"
                tok = _issue_play_ticket("jf", jid)
                url = "/api/jf/stream/%s/video%s?pt=%s" % (urllib.parse.quote(jid), ext, tok)
                resp = {"ok": True, "ticket": tok, "url": url, "ep_id": jid}
                sub_p = _find_sidecar_sub_for_video(local_p)
                if sub_p:
                    sub_ext = os.path.splitext(sub_p)[1].lower() or ".srt"
                    sub_tok = _issue_play_ticket("sub", sub_p)
                    resp["sub_url"] = "/api/jf/sub/%s/sub%s?pt=%s" % (urllib.parse.quote(jid), sub_ext, sub_tok)
                self._json(resp)
                return
            self._json({"ok": False, "error": "不支持的播放源类型"}, 400)
            return

        if parsed.path == "/api/resources/vault-migrate-all":
            def _do_vault_migrate_all(responder):
                try:
                    ledger = resource_ledger.get_default_ledger()
                    res = resource_sync.migrate_all_to_vault(
                        ledger, qb_client=QB_CLIENT, organizer_mod=organizer,
                        seedguard_mod=seedguard,
                        progress_cb=lambda m: responder._progress(m))
                    responder._json(res, 200 if res.get("ok") else 500)
                except Exception as exc:  # noqa: BLE001
                    responder._err(exc)

            if payload.get("async"):
                job = _job_start("vault-migrate-all", "一键迁入做种锚点",
                                 lambda jid: _do_vault_migrate_all(_JobResponder(jid)))
                self._json({"ok": True, "async": True, "job": job})
                return
            _do_vault_migrate_all(self)
            return

        if parsed.path == "/api/resources/relink-all":
            def _do_relink_all(responder):
                try:
                    ledger = resource_ledger.get_default_ledger()
                    res = resource_sync.relink_all(
                        ledger, organizer_mod=organizer,
                        progress_cb=lambda m: responder._progress(m))
                    responder._json(res, 200)
                except Exception as exc:  # noqa: BLE001
                    responder._err(exc)

            if payload.get("async"):
                job = _job_start("relink-all", "批量换链去重",
                                 lambda jid: _do_relink_all(_JobResponder(jid)))
                self._json({"ok": True, "async": True, "job": job})
                return
            _do_relink_all(self)
            return

        if parsed.path == "/api/resources/sync-all":
            def _do_sync_all(responder):
                t0 = time.time()
                try:
                    ledger = resource_ledger.get_default_ledger()
                    responder._progress("正在同步 qB 种子…")
                    r1 = resource_sync.sync_qb(
                        ledger, QB_CLIENT, seedguard_mod=seedguard,
                        force=bool(payload.get("force")), organizer_mod=organizer)
                    responder._progress("正在核对磁盘文件、文件身份与库内副本…")
                    r2 = resource_sync.scan_disk(
                        ledger, organizer_mod=organizer, qb_client=QB_CLIENT, seedguard_mod=seedguard)
                    dur = int((time.time() - t0) * 1000)
                    ok = bool(r1.get("ok")) and bool(r2.get("ok"))
                    err = r1.get("error") or r2.get("error") or ""
                    responder._json({"ok": ok, "duration_ms": dur, "qb": r1, "disk": r2,
                                     "error": err,
                                     "msg": f"全量巡检完成（{dur / 1000:.1f}s）" if ok else err},
                                    200 if ok else 500)
                except Exception as exc:  # noqa: BLE001
                    responder._err(exc)

            if payload.get("async"):
                job = _job_start("sync-all", "一键全量巡检",
                                 lambda jid: _do_sync_all(_JobResponder(jid)))
                self._json({"ok": True, "async": True, "job": job})
                return
            _do_sync_all(self)
            return

        if parsed.path == "/api/resources/act":
            # 重操作（例如 relink 换链去重）走 9P I/O，支持 async:true 后台任务 + 按钮计时
            def _do_act(responder, pay):
                try:
                    ledger = resource_ledger.get_default_ledger()
                    code, body = resource_sync.resource_act(
                        ledger, pay, qb_client=QB_CLIENT, seedguard_mod=seedguard,
                        organizer_mod=organizer)
                    responder._json(body, code)
                except Exception as exc:  # noqa: BLE001
                    responder._err(exc)

            if payload.get("async"):
                _op_lbl = {"relink": "换链去重", "fill": "补齐文件", "recheck": "排队校验",
                           "readd": "重加种子", "fix_seeding": "重建会话",
                           "restore_files": "补齐缺失文件", "ignore_files": "更新忽略状态",
                           "migrate_vault": "迁入做种锚点", "delete": "移除资源"}.get(
                    str(payload.get("op") or ""), "执行资源操作")
                job = _job_start("res-act", _op_lbl,
                                 lambda jid, p=dict(payload): _do_act(_JobResponder(jid), p))
                self._json({"ok": True, "async": True, "job": job})
                return
            _do_act(self, payload)
            return

        if parsed.path == "/api/trash/restore":
            # 从回收站还原。★ async：还原后要补一次全库扫描（9P 上 40 秒以上），
            # 同步跑就是一次「点了没反应」——和 organize 同一类问题。
            _trash_cache_clear()
            if not _state_gate(self):
                return
            if payload.get("async"):
                job = _job_start("restore", "从回收站还原",
                                 lambda jid: _io_user_wrap("还原", Handler._restore_route)(
                                     _JobResponder(jid), payload))
                self._json({"ok": True, "async": True, "job": job})
                return
            _io_user_wrap("还原", self._restore_route)(payload)
            return

        if parsed.path == "/api/library/rebuild-links":
            # 库内链接重建（B9）：把媒体库里缺失的文件按入库记录从下载区重新链回来。
            # 换盘（docs/MIGRATE-TO-I.md）和「库侧被外部删掉」都要用它。
            # 默认 dry_run=true 只统计不动手 —— 5330 个文件的操作不该靠一次误点触发。
            # 支持 {"async": true}：慢是 O(文件数) 的 os.link，超大库要几分钟。
            def _rebuild(responder, pay):
                dry = pay.get("dry_run")
                dry = True if dry is None else bool(dry)
                keys = pay.get("keys") or None
                if keys is not None and not isinstance(keys, list):
                    responder._json({"ok": False, "error": "keys 必须是数组"}, 400)
                    return
                responder._progress("正在核对库内链接（大库要几分钟）…")
                res = organizer.rebuild_links(keys=keys, dry_run=dry)
                res["ok"] = not res.get("errors")
                responder._json(res)

            if payload.get("async"):
                jid = _job_start("rebuild-links", "重建库内链接",
                                 lambda j: _rebuild(_JobResponder(j), payload))
                self._json({"ok": True, "async": True, "job": jid})
            else:
                _rebuild(self, payload)
            return

        if parsed.path == "/api/library/prune-dead":
            # 摘空账（2026-11-27）：一条记录里常有一批文件被彻底删干净了（盘坏、用户
            # 自己删、清理副本），记录仍给每个文件挂着不存在的路径 —— 既不能「回收」
            # （源早没了），也不该整条删（连活文件一起变孤儿）。这里只摘这些空账。
            # 默认 dry_run=true：接口先告诉你「能摘多少」，改不改由第二次请求决定。
            def _prune(responder, pay):
                dry = pay.get("dry_run")
                dry = True if dry is None else bool(dry)
                srcs = pay.get("srcs")
                if not isinstance(srcs, list) or not srcs:
                    one = pay.get("src") or pay.get("key")
                    if not one:
                        responder._json({"ok": False,
                                         "error": "缺少 src 或 srcs"}, 400)
                        return
                    srcs = [one]
                responder._progress("正在核对空账（大盘要几分钟）…")
                total, left, errs, done = 0, 0, [], 0
                for s in srcs:
                    r = organizer.prune_dead_files(str(s), dry_run=dry)
                    if r.get("ok"):
                        total += int(r.get("pruned") or 0)
                        left += int(r.get("left") or 0)
                        done += 1
                    else:
                        errs.append({"src": str(s),
                                     "error": r.get("error") or "失败"})
                body = {"ok": not errs or bool(done), "dry_run": dry,
                        "pruned": total, "left": left,
                        "records": done, "errors": errs}
                if dry:
                    body["msg"] = "可摘 %d 条空账（还没动）" % total
                else:
                    body["msg"] = "已摘 %d 条空账" % total
                responder._json(body)

            if payload.get("async"):
                jid = _job_start("prune-dead", "摘掉空账",
                                 lambda j: _prune(_JobResponder(j), payload))
                self._json({"ok": True, "async": True, "job": jid})
            else:
                _prune(self, payload)
            return

        if parsed.path == "/api/delete":
            if not _state_gate(self):
                return
            if payload.get("async"):
                srcs0 = payload.get("srcs") or []
                if payload.get("src"):
                    srcs0 = [payload.get("src")]
                job = _job_start("delete", f"删除 {len(srcs0)} 项",
                                 lambda jid: _io_user_wrap("删除", Handler._delete_route)(
                                     _JobResponder(jid), payload))
                self._json({"ok": True, "async": True, "job": job})
                return
            _io_user_wrap("删除", self._delete_route)(payload)
            return

        self._send(404, "not found", "text/plain; charset=utf-8")


def _split_purge_hashes(hashes, srcs):
    """把待删的 hash 分成「可以连文件一起删」与「还被别的记录依赖」两批。

    ★ 一个种子可能对应多条入库记录（合集包按文件夹分组，见
      organizer.find_keys_by_hash 的说明）。qB 的 deleteFiles 删的是
      content_path —— 也就是**整包根目录**。所以只要这个 hash 下还有别的、
      没被本次删除的记录，连文件删就会把人家那几集一起干掉：对方的 target
      随后消失 → _detect_stale 判 gone → 硬链接、种子、下载源连锁清空。
      「删合集里的一集」本来是合法操作，后果却是整部剧没了。

    返回 (safe, shared)：safe 可以 deleteFiles=true，shared 只能删本地记录。
    """
    want = {str(h).strip().lower() for h in (hashes or []) if str(h).strip()}
    if not want:
        return [], []
    doomed = {str(s).strip() for s in (srcs or []) if str(s).strip()}
    try:
        rows = organizer.find_keys_by_hash(list(want))
    except Exception:      # noqa: BLE001 —— 查不动就一律不连文件删，宁保守
        return [], sorted(want)
    owned = {}
    for r in rows:
        owned.setdefault(str(r.get("hash") or "").lower(), set()).add(
            str(r.get("src") or ""))
    safe, shared = [], []
    for h in sorted(want):
        others = {o for o in owned.get(h, set()) - doomed if o}
        (shared if others else safe).append(h)
    return safe, shared


# ------------------------------------------------------------ 坏文件清单（SWR）
# `organizer.bad_files()` 要逐个 open+read 文件头：9P 上一次 open 十几毫秒，几百个
# 文件就是几十秒（生产日志实测 GET /api/badfiles 62–77s）。而它只是入库页上的一张
# 「提示卡」，不值得让用户干等，更不该占住浏览器 6 条同源连接、把删除/移动挤到超时。
# 同 reclaim_preview：先回旧值（带 stale 秒数），后台线程重算。
_BADFILES = {"at": 0.0, "val": None, "busy": False}
_BADFILES_TTL = 60.0
_BADFILES_LOCK = threading.Lock()


def _badfiles_measure(wait_sec=0.2):
    """坏文件清单（同样要全库 stat）：也走 I/O 闸门，拿不到就本轮不算。"""
    with organizer.io_scan("坏文件统计", wait_sec) as got:
        if not got:
            return None
        return _badfiles_measure_inner()


def _badfiles_measure_inner():
    items = organizer.bad_files()
    out = {"ok": True, "total": len(items),
           "bytes": sum(int(i.get("size") or 0) for i in items),
           "files": items[:200]}
    _BADFILES.update({"at": time.time(), "val": dict(out)})
    return out


def _discover_warm():
    """开机预热发现页（默认筛选的第一屏）。

    冷启动实测 `GET /api/discover 25267ms`：一批 4 个物理页，每页最坏 8 秒超时，
    还是串在用户打开首页那一下。预热一次，之后首页直接命中缓存（1.4s）。
    """
    try:
        time.sleep(20)
        t0 = time.time()
        # 四个默认组合都预热：发现页顶栏「电影/剧集」×「热门/发现」就是这四条。
        # 少预热一条，用户切一下类型就撞冷未命中（实测 3.7s，慢的时段更久）。
        for kw in ({"kind": "movie", "mode": "discover", "sort": "popularity"},
                   {"kind": "movie", "mode": "trending"},
                   {"kind": "tv", "mode": "discover", "sort": "popularity"},
                   {"kind": "tv", "mode": "trending"}):
            try:
                organizer.tmdb_discover(page=1, count=40, _warm=False, **kw)
            except Exception as exc:        # noqa: BLE001 单组失败不影响另一组
                print(f"[find-helper] 发现页预热 {kw.get('mode')} 失败："
                      f"{type(exc).__name__}: {exc}", flush=True)
        print(f"[find-helper] 发现页已预热（用时 {time.time() - t0:.1f}s）", flush=True)
    except Exception as exc:                # noqa: BLE001 预热失败不是错误
        print(f"[find-helper] 发现页预热失败（不影响使用）："
              f"{type(exc).__name__}: {exc}", flush=True)


def _jf_ghost_warm():
    """开机预热「Jellyfin 幽灵条目」：刷流页一进来就会问一次，而一次扫描要
    拉 3000+ 条 Jellyfin 条目 + walk 整棵媒体库（9P 实测 15 秒）。

    排在三个预热之后（sleep 90 秒）：它要读磁盘，别和 reclaim/badfiles 抢 I/O。
    """
    try:
        time.sleep(90)
        t0 = time.time()
        out = organizer.jf_ghost_preview(fresh=True)
        if out.get("ok"):
            print(f"[find-helper] 幽灵条目已预热：{out.get('total', 0)} 条"
                  f"（用时 {time.time() - t0:.1f}s）", flush=True)
        else:
            print(f"[find-helper] 幽灵条目预热未成功（不影响使用）："
                  f"{out.get('error') or '未知原因'}", flush=True)
    except Exception as exc:                # noqa: BLE001 预热失败不是错误
        print(f"[find-helper] 幽灵条目预热失败（不影响使用）："
              f"{type(exc).__name__}: {exc}", flush=True)


def _badfiles_warm():
    """开机预热坏文件清单：让入库页第一次打开就是现成结果（不必干等 60 秒）。

    跟回收预览预热错开 20 秒，两块盘扫描不要挤在一起。
    """
    try:
        time.sleep(45)
        t0 = time.time()
        out = badfiles_preview(fresh=True)
        print(f"[find-helper] 坏文件清单已预热：{out.get('total')} 个"
              f"（用时 {time.time() - t0:.1f}s）", flush=True)
    except Exception as exc:            # noqa: BLE001 预热失败不是错误
        print(f"[find-helper] 坏文件清单预热失败（不影响使用）："
              f"{type(exc).__name__}: {exc}", flush=True)


def _records_loaded():
    """入库记录到底加载了没有。

    原来只看 `organizer._started`，但那只是「start() 跑过」的标记 —— 一次性脚本
    或测试里 `organizer._load_state()` 之后记录明明在内存里，却被判「没加载完」。
    这里改成「看结果」：`_started` 为真，或者内存里确实有记录。
    """
    if getattr(organizer, "_started", False):
        return True
    try:
        return bool(organizer._org_items())
    except Exception:                          # noqa: BLE001
        return False


def _badfiles_refresh_bg():
    try:
        if _badfiles_measure() is None:
            print("[find-helper] 坏文件统计让路（盘忙或在跑用户动作），下一轮再来")
    except Exception as exc:            # noqa: BLE001 后台失败不打扰用户
        print(f"[find-helper] 坏文件清单重算失败：{type(exc).__name__}: {exc}")
    finally:
        _BADFILES["busy"] = False


def badfiles_preview(fresh=False):
    """坏文件清单：有旧值就立刻回，后台重算一次。fresh=True 同步算。"""
    if fresh:
        out = _badfiles_measure(wait_sec=5.0)
        if out is None:
            return {"ok": False, "busy": True, "total": 0, "bytes": 0, "files": [],
                    "error": "磁盘正忙（有扫描在跑），稍等几秒再试"}
        return out
    with _BADFILES_LOCK:
        val = _BADFILES["val"]
        age = time.time() - _BADFILES["at"]
        busy = _BADFILES["busy"]
        starting = False
        if val is not None and age > _BADFILES_TTL and not busy:
            _BADFILES["busy"] = True
            starting = True
    if val is not None:
        if starting:
            threading.Thread(target=_badfiles_refresh_bg,
                             name="badfiles-refresh", daemon=True).start()
        out = dict(val)
        out["stale"] = round(age, 1)
        return out
    try:
        out = _badfiles_measure(wait_sec=0.5)
        if out is None:
            return {"ok": False, "busy": True, "total": 0, "bytes": 0, "files": [],
                    "error": "磁盘正忙（有扫描在跑），稍等几秒再看"}
        return out
    finally:
        with _BADFILES_LOCK:
            _BADFILES["busy"] = False


# ------------------------------------------------------------ 本地 .torrent 上传
# 用户手里有一个种子文件（xxx.torrent）想直接丢给 qB 时走这条路：前端把字节
# base64 编进 JSON，后端解出来**原样上传**给 qB，不让 qB 按 URL 去抓（本机文件
# 也没有 URL 可抓）。种子内容不写日志、不落盘。
TOR_MAX = 4 << 20          # 单个种子上限 4 MB；请求体上限 8 MB，base64 后约 5.3 MB


def _bencode_skip(buf, i):
    """返回 buf 里从 i 开始那个 bencode 值结束后的偏移；结构不成立返回 -1。"""
    if i < 0 or i >= len(buf):
        return -1
    c = buf[i:i + 1]
    if c == b"i":
        j = buf.find(b"e", i)
        return j + 1 if j > 0 else -1
    if c in (b"l", b"d"):
        i += 1
        while i < len(buf) and buf[i:i + 1] != b"e":
            i = _bencode_skip(buf, i)
            if i < 0:
                return -1
            if c == b"d":                 # 字典多一个 value
                i = _bencode_skip(buf, i)
                if i < 0:
                    return -1
        return i + 1 if i < len(buf) else -1
    if c.isdigit():
        j = buf.find(b":", i)
        if j < 0:
            return -1
        try:
            n = int(buf[i:j])
        except ValueError:
            return -1
        end = j + 1 + n
        return end if end <= len(buf) else -1
    return -1


def _torrent_info_span(raw):
    """定位 bencode 里 info 字典的 [start, end)；找不到返回 (0, 0)。"""
    try:
        start = raw.index(b"4:info") + len(b"4:info")
    except ValueError:
        return 0, 0
    end = _bencode_skip(raw, start)
    return (start, end) if end > start else (0, 0)


def torrent_info_hash(raw):
    """算 info_hash（info 字典的 sha1）。结构不对返回空串。"""
    start, end = _torrent_info_span(raw)
    if not start:
        return ""
    return hashlib.sha1(raw[start:end]).hexdigest()


def _bencode_str(buf, i):
    """读 buf 从 i 开始的 bencode 字符串；读不到返回空串。"""
    j = buf.find(b":", i)
    if j < 0:
        return ""
    try:
        n = int(buf[i:j])
    except ValueError:
        return ""
    if n < 0 or j + 1 + n > len(buf):
        return ""
    return buf[j + 1:j + 1 + n].decode("utf-8", "replace")


def torrent_name(raw):
    """种子里的 `name`（qB 建目录用的那个名字）。读不到返回空串。"""
    start, end = _torrent_info_span(raw)
    if not start:
        return ""
    blob = raw[start:end]
    k = blob.find(b"4:name")
    if k < 0:
        return ""
    return _bencode_str(blob, k + len(b"4:name")).strip()


def torrent_check(raw):
    """像不像 .torrent。返回 (ok, info_hash 或 错误话术)。"""
    if not raw:
        return False, "文件是空的"
    if len(raw) > TOR_MAX:
        return False, "种子文件太大（上限 4 MB）"
    if not raw.startswith(b"d"):
        return False, "这不是种子文件（.torrent 必须以 d 开头）"
    h = torrent_info_hash(raw)
    if not h:
        return False, "这不是种子文件（找不到 info 段）"
    return True, h


# 盘上路径索引（一次 walk 换掉几千次 stat）。见 disk_paths() 的注释。
_DISK_CACHE = {}                 # roots 元组 -> {"at": ts, "set": frozenset, "bad": frozenset}
_DISK_CACHE_MAX = 4
_DISK_SET_TTL = 30.0
_DISK_SET_LOCK = threading.Lock()


def disk_paths(roots, ttl=None):
    """一次 os.walk 建「盘上存在哪些路径」的集合，返回 (paths, bad_roots)。

    为什么不逐个 `os.path.exists`：容器里 `/data` 是 9p 挂载（Docker Desktop →
    Windows 共享目录），实测一次 stat 要 **3 毫秒** —— 三千个文件就是 9 秒。
    「三边对账」和「幽灵条目」两个预览接口要十几秒，全是这么来的。整棵树 walk
    一遍只要 1.2 秒，而且带回目录名（照片、合集目录一起覆盖）。

    `bad_roots` 里的根没走完（权限 / IO 错）。**调用方必须保守跳过这些根下的
    条目**：没走到 ≠ 不存在，拿它当「已删除」会误删。
    """
    roots = tuple(sorted({str(r).rstrip("/") or "/" for r in (roots or ()) if r}))
    ttl = _DISK_SET_TTL if ttl is None else ttl
    now = time.time()
    with _DISK_SET_LOCK:
        hit = _DISK_CACHE.get(roots)
        if hit and ttl > 0 and now - hit["at"] < ttl:
            return hit["set"], hit["bad"]
    paths, bad = set(), set()

    def _onerr(err):
        # os.walk 遇到读不了的目录会回调这里（默认是静默跳过！）
        root = getattr(err, "filename", "") or ""
        for r in roots:
            if root == r or root.startswith(r + "/"):
                bad.add(r)
                break

    for r in roots:
        if not os.path.isdir(r):
            bad.add(r)          # 盘掉线：整根算「没走到」
            continue
        paths.add(r)
        for dp, dirs, files in os.walk(r, onerror=_onerr):
            base = dp.rstrip("/")
            for name in dirs:
                paths.add(base + "/" + name)
            for name in files:
                paths.add(base + "/" + name)
    val = (frozenset(paths), frozenset(bad))
    with _DISK_SET_LOCK:
        if len(_DISK_CACHE) >= _DISK_CACHE_MAX:
            # 只留最近用的几组根：调用方只有「整盘」和「媒体库」两种
            for k in sorted(_DISK_CACHE, key=lambda x: _DISK_CACHE[x]["at"]
                            )[:len(_DISK_CACHE) - _DISK_CACHE_MAX + 1]:
                _DISK_CACHE.pop(k, None)
        _DISK_CACHE[roots] = {"at": now, "set": val[0], "bad": val[1]}
    return val


def disk_set_drop():
    """让下一次 disk_paths() 重新走一遍（刚搬完文件、刚删完文件时用）。"""
    with _DISK_SET_LOCK:
        _DISK_CACHE.clear()


# 文件表（按 infohash）：seedguard.health（文件齐不齐）等共用这一份（20 秒），
# 取不到返回 None，绝不拿空列表冒充「没有文件」。
_QB_FILES = {"at": 0.0, "val": {}, "ttl": 20.0, "lock": threading.Lock()}


def _qb_files_cached(h):
    h = (h or "").strip().lower()
    if not h:
        return None
    now = time.time()
    with _QB_FILES["lock"]:
        if now - _QB_FILES["at"] > _QB_FILES["ttl"]:
            _QB_FILES["val"] = {}
            _QB_FILES["at"] = now
        if h in _QB_FILES["val"]:
            return _QB_FILES["val"][h]
    try:
        rows = json.loads(QB_CLIENT.call("/api/v2/torrents/files?hash=" + h) or "[]")
        if not isinstance(rows, list):
            rows = None
    except Exception:                              # noqa: BLE001
        rows = None
    with _QB_FILES["lock"]:
        _QB_FILES["val"][h] = rows
    return rows


# 第 4 边影子核对的间隔（秒）。默认 3600：Jellyfin 的库不会每分钟变，而核对要
# 读 Jellyfin 全库 + 走一遍 media（实测 16 秒上下），每小时一次是「够早发现」和
# 「别自己跟自己抢 I/O」之间的折中。
try:
    SHADOW_SEC = float(os.environ.get("SHADOW_SEC") or 3600)
except ValueError:
    SHADOW_SEC = 3600.0
_SHADOW_SAID_OK = [False]


def shadow_watch_once():
    """跑一次影子核对，返回 (不一致处数, 一句话)。Jellyfin 不可达时抛异常。"""
    import shadow_check as _sc            # 同目录、只读、纯标准库
    t0 = time.time()
    a = _sc.audit(_sc.items(), _sc.roots())
    a["sec"] = round(time.time() - t0, 1)
    return _sc.verdict(a)


def _sleep(sec):
    """单独一层是为了能在测试里替换掉（本文件别处仍直接用 time.sleep）。"""
    time.sleep(sec)


def _shadow_watch_loop():
    """定时影子核对：一致时只在开机说一次，不一致时每轮都说。"""
    _sleep(min(SHADOW_SEC, 180.0))          # 开机别跟扫描/预热抢
    while True:
        try:
            n, msg = shadow_watch_once()
            if n:
                print("[shadow] " + msg, flush=True)
                _SHADOW_SAID_OK[0] = False
            elif not _SHADOW_SAID_OK[0]:
                print("[shadow] " + msg, flush=True)
                _SHADOW_SAID_OK[0] = True
        except Exception as exc:            # noqa: BLE001  连不上也是结论
            print("[shadow] 这轮没核成：%s: %s" % (type(exc).__name__, exc),
                  flush=True)
        _sleep(SHADOW_SEC)


def _recon_log(rows):
    """审计日志：谁在什么时候动了哪些文件（追加写，永不删改）。"""
    if not rows:
        return
    p = os.path.join(organizer.STATE_DIR, "reconcile_log.jsonl")
    try:
        with open(p, "a", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
    except OSError as exc:
        print(f"[find-helper] 审计日志写不进去（{exc}）")


def _resume_loop():
    """每 AUTO_RESUME_SEC 秒巡检一次「出错的下载」，按退避自动点「继续」。

    只认 error 状态、只对非刷流种、次数上限后停手 —— 细节见 tools/resumer.py。
    """
    time.sleep(20)                              # 先让 qB/其它线程起来
    while True:
        try:
            n = resumer.tick()
            if n:
                print(f"[find-helper] 自动继续：这轮处理了 {n} 个出错的种子", flush=True)
        except Exception as exc:                # noqa: BLE001
            print(f"[find-helper] 自动继续巡检失败：{type(exc).__name__}: {exc}",
                  flush=True)
        time.sleep(max(20, resumer.EVERY))


_QB_HASH_RE = re.compile(r"^[0-9a-f]{40}$")


def _merge_qb_state(files, ih):
    """把 qB 的文件状态（progress / priority）合并进「解析出来的文件列表」。

    为什么需要它：`fetch_metadata()`（磁力）与 `torrent_meta()`（馒头 .torrent）
    解析出来的只有 index/name/size，**没有 progress**。而前端判断「这张图能不能预览」
    靠的就是 progress —— 于是从搜索页点开一个早在 qB 里、图也下完的种子，图片照样是灰的
    （从「入库记录 / 对账」用 qbtorrent:<hash> 打开就正常，因为那条路直接读 qB 清单）。

    按**文件名**匹配（qB 给的是种子内相对路径，两边同源），对不上的保持原样。
    取不到就原样返回：宁可少一个可点的按钮，也不要瞎猜「已下完」。
    """
    try:
        raw = QB_CLIENT.call("/api/v2/torrents/files?hash=" + ih) or "[]"
        arr = json.loads(raw) if isinstance(raw, str) else (raw or [])
    except Exception:       # noqa: BLE001
        return files
    if not isinstance(arr, list):
        return files
    idx = {}
    for f in arr:
        if not isinstance(f, dict):
            continue
        nm = str(f.get("name") or "").replace("\\", "/").strip("/")
        if nm:
            idx[nm] = (float(f.get("progress") or 0), int(f.get("priority") or 0))
    for f in files or []:
        hit = idx.get(str(f.get("name") or "").replace("\\", "/").strip("/"))
        if hit:
            f["progress"] = hit[0]
            f["prio"] = hit[1]
    return files


def _in_qb(ih):
    """这个 infohash 现在在不在 qB 里（包含预览临时种）。"""
    ih = (ih or "").strip().lower()
    if not _QB_HASH_RE.match(ih):
        return False
    try:
        return bool(QB_CLIENT.one(ih))
    except Exception:       # noqa: BLE001
        return False


def _in_qb_formal(ih):
    """这个 infohash 是否已作为正式任务存在 qB（排除 tag=preview 的临时预览种）。"""
    ih = (ih or "").strip().lower()
    if not _QB_HASH_RE.match(ih):
        return False
    try:
        raw = QB_CLIENT.call("/api/v2/torrents/info?hashes=" + ih) or "[]"
        info = json.loads(raw) if isinstance(raw, str) else (raw or [])
        if not info:
            return False
        tags = {x.strip().lower() for x in str(info[0].get("tags") or "").split(",") if x.strip()}
        return "preview" not in tags
    except Exception:       # noqa: BLE001
        return False


def qb_files_list(h0):
    """已经在 qB 里的种子的文件清单（对账清单里点「补齐」用）。

    和 /api/files 的 mode=list 返回同一个形状，前端那个文件列表面板直接能吃。
    """
    h0 = (h0 or "").strip().lower()
    if not _QB_HASH_RE.match(h0):
        return 400, {"ok": False, "error": "种子哈希格式不对"}
    info = QB_CLIENT.call("/api/v2/torrents/info?hashes=" + h0) or "[]"
    try:
        arr = json.loads(info) if isinstance(info, str) else (info or [])
    except ValueError:
        arr = []
    if not arr:
        return 404, {"ok": False, "error": "qB 里没有这个种子（可能刚被删掉）"}
    t0 = arr[0]
    raw_f = QB_CLIENT.call("/api/v2/torrents/files?hash=" + h0) or "[]"
    try:
        fl = json.loads(raw_f) if isinstance(raw_f, str) else (raw_f or [])
    except ValueError:
        fl = []
    files = [{"index": int(f.get("index", i)),
              "name": f.get("name") or "",
              "size": int(f.get("size") or 0),
              "prio": int(f.get("priority") or 0),
              "progress": float(f.get("progress") or 0)}
             for i, f in enumerate(fl)]
    return 200, {"ok": True, "name": t0.get("name") or "", "files": files,
                 "infohash": h0, "existed": True, "pending": False,
                 "save_path": t0.get("save_path") or ""}


def qb_files_pick(h0, indices):
    """按勾选改优先级：选中的设「正常」，其余设「不下载」，再校验 + 启动。

    不动分类、不动落点 —— 这个种子本来就在原地。

    ★ 2026-11-21（长测第 39 轮）三条硬约束，都是踩过的坑：
      1. **只认这个种子里真实存在的文件序号**：负数或不存在的序号会让 qB 拒绝
         整批 `filePrio`（一次调用是原子的），而「把其余的设成不下载」那一次
         往往已经成功了 —— 结果是整包停在那里，用户还看到「已勾选 N 个文件」。
      2. **先设「正常」再设「不下载」**：反过来的顺序一旦中途失败，就是
         「一个都没勾上、其余全停了」。
      3. **读不到文件列表就别动手**：qB 404 / 回的不是数组时直接报错，
         绝不把整个种子设成不下载。
    """
    h0 = (h0 or "").strip().lower()
    if not _QB_HASH_RE.match(h0):
        return 400, {"ok": False, "error": "种子哈希格式不对"}
    raw_ids = [x for x in (indices or []) if str(x).strip().lstrip("-").isdigit()]
    if not raw_ids:
        return 400, {"ok": False, "error": "没有选中的文件"}
    # 用户要正式下载整包了：先删掉这个 hash 的预览临时种（若在），释放 infoHash，
    # 否则 qB 会因「已在队列」拒收正式加种。放在「确认有勾选」之后，别让「一个都没勾」
    # 这种空操作也去打扰 qB。
    _preview_clear_hash(h0)
    try:
        raw_f = QB_CLIENT.call("/api/v2/torrents/files?hash=" + h0) or "[]"
        fl = json.loads(raw_f) if isinstance(raw_f, str) else (raw_f or [])
    except Exception as exc:  # noqa: BLE001
        return 503, {"ok": False,
                     "error": "读不到这个种子的文件列表（%s）：qBittorrent 没响应或种子不在"
                              % type(exc).__name__}
    if not isinstance(fl, list):
        return 502, {"ok": False, "error": "qBittorrent 返回的文件列表不是数组（%s）"
                                          % type(fl).__name__}
    if not fl:
        return 404, {"ok": False, "error": "qBittorrent 里没有这个种子的文件列表"}
    all_ids, names = [], {}
    for i, f in enumerate(fl):
        if not isinstance(f, dict):
            continue
        try:
            fid = int(f.get("index", i))
        except (TypeError, ValueError):
            fid = i
        all_ids.append(fid)
        names[fid] = str(f.get("name") or "")
    want = []
    for x in raw_ids:
        i = int(x)
        if i >= 0 and i in all_ids and i not in want:
            want.append(i)
    if not want:
        return 400, {"ok": False,
                     "error": "这些文件不属于这个种子（可能是别的任务的序号）"}
    skip = [i for i in all_ids if i not in want]
    try:
        QB_CLIENT.call("/api/v2/torrents/filePrio",
                       {"hash": h0, "id": "|".join(str(i) for i in want),
                        "priority": "1"})
    except Exception as exc:  # noqa: BLE001
        return 502, {"ok": False,
                     "error": "qBittorrent 没接受这几个文件的勾选（%s）：没有任何改动"
                              % type(exc).__name__}
    skipped_err = ""
    if skip:
        try:
            QB_CLIENT.call("/api/v2/torrents/filePrio",
                           {"hash": h0, "id": "|".join(str(i) for i in skip),
                            "priority": "0"})
        except Exception as exc:  # noqa: BLE001
            skipped_err = ("；不过「没勾的那些设成不下载」没成功（%s）"
                           % type(exc).__name__)
    try:
        QB_CLIENT.call("/api/v2/torrents/recheck", {"hashes": h0})
        QB_CLIENT.resume(h0)
    except Exception:  # noqa: BLE001
        skipped_err += "；顺序没排上（校验/启动那张命令没成功），去任务行点一次「继续」"
    _recon_log([{"at": time.time(), "act": "fill", "hash": h0, "files": len(want)}])
    return 200, {"ok": True,
                 "message": "已勾选 %d 个文件，%d 个设成不下载；校验完自动开始%s"
                            % (len(want), len(skip), skipped_err)}


_PREV_LOCK = threading.RLock()
_PREV_TASKS = {}   # task -> {state, pct, msg, hash, index, at, in_qb, body, ctype}
PREVIEW_IDLE_SEC = max(300, int(os.environ.get("PREVIEW_IDLE_SEC") or "1800"))

_IMG_CTYPES = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp", ".avif": "image/avif",
}


def _img_ctype(name):
    return _IMG_CTYPES.get(os.path.splitext(name or "")[1].lower(), "image/jpeg")


def _preview_add(url, h, raw_tor, meta_name):
    """把种子加进 qB，落点 temp_dl/preview/<hash>（不进 downloads），paused。"""
    d0 = organizer.DISKS[0]
    save_path = os.path.join(organizer.disk_temp_root(d0["id"]), "preview", h)
    if raw_tor is not None:
        return QB_CLIENT.add_preview_file(raw_tor, (meta_name or h) + ".torrent",
                                          save_path, info_hash=h)
    return QB_CLIENT.add_preview_url(url, save_path)


def _preview_gc():
    """清理超过 10 分钟没被取走的旧任务（body 是图片字节，会占内存）。"""
    now = time.time()
    with _PREV_LOCK:
        for k in [k for k, v in _PREV_TASKS.items() if now - v.get("at", 0) > 600]:
            _PREV_TASKS.pop(k, None)


def preview_start(url, index, timeout=120):
    """启动「下载这一张图后预览」，立刻返回 task，下载在后台线程跑。

    返回 (code, payload)：
      200 → {"ok": True, "task": …, "hash": …, "index": …}
      其它 → {"ok": False, "error": …}

    三条铁律（对应踩过的坑）：
      1. 刚加入的种子 qB 默认**所有文件 priority=1**，不先关其余会下整包；
      2. 已在 qB 里的种子**绝不碰其它文件优先级**（用户可能在下别的）；
      3. 预览种是临时的：下完这一张、读完字节就删（_preview_cleanup），
         不污染正式目录、不占 infoHash 挡住后续正式下载。
    """
    url = (url or "").strip()
    if not isinstance(index, int) or index < 0:
        return 400, {"ok": False, "error": "文件序号不对"}

    raw_tor = None
    meta_name = ""
    if url.startswith("qbtorrent:"):
        h = url[len("qbtorrent:"):].lower()
    elif url.startswith("mteam:"):
        try:
            meta = mteam_torrent(url[len("mteam:"):])
        except MteamBizError as exc:      # noqa: BLE001
            return 400, {"ok": False, "biz": True, "error": f"馒头：{exc}"}
        except Exception as exc:          # noqa: BLE001
            return 502, {"ok": False, "error": f"取种失败：{exc}"}
        h = meta["info_hash"]
        raw_tor = meta.get("raw")
        meta_name = meta.get("name") or ""
    elif url.startswith("magnet:"):
        h = btih_of(url)
        if not h:
            return 400, {"ok": False, "error": "磁力里没有 infoHash，预览不了"}
    else:
        return 400, {"ok": False, "error": "不支持这个链接"}

    if not _QB_HASH_RE.match(h or ""):
        return 400, {"ok": False, "error": "种子哈希格式不对"}
    h = h.lower()

    # 先确保种子在 qB（不在就 paused 加到 temp_dl/preview）—— 不先加种，
    # 下面查文件列表会因「qB 里没有这个种子」直接 404。
    in_qb = _in_qb(h)
    try:
        if not in_qb:
            if not _preview_add(url, h, raw_tor, meta_name):
                return 502, {"ok": False, "error": "把种子加进 qB 失败"}
    except Exception as exc:              # noqa: BLE001
        return 502, {"ok": False, "error": f"把种子加进 qB 失败：{exc}"}

    # 定位文件，确认是图片。
    # qB 加种是异步的：刚 add 完立刻查 /torrents/files 可能 404（种子还没进列表），
    # 尤其磁力 fetch metadata 更慢。轮询等它进来，最多 20 秒。
    code, data = qb_files_list(h)
    for _ in range(20):
        if code == 200:
            break
        time.sleep(1)
        code, data = qb_files_list(h)
    if code != 200:
        return code, data
    files = data.get("files") or []
    f = None
    for x in files:
        if int(x.get("index") or 0) == index:
            f = x
            break
    if f is None:
        return 404, {"ok": False, "error": "没有这个文件序号"}
    if not re.search(r"\.(jpg|jpeg|png|gif|webp|bmp|avif)$", str(f.get("name") or ""), re.I):
        return 400, {"ok": False, "error": "这个文件不是图片，不能预览"}

    task = "%s:%d" % (h[:12], index)

    # 幂等：同一张图正在下就复用任务
    with _PREV_LOCK:
        _preview_gc()
        cur = _PREV_TASKS.get(task)
        if cur and cur.get("state") in ("queued", "downloading"):
            return 200, {"ok": True, "task": task, "hash": h, "index": index, "reuse": True}

    # 只下这一张：新加的种子其余全设 0，再这一张设 1。
    # qB 加种后文件列表是异步初始化的：立刻设优先级可能被它用默认「全部下载」
    # 覆盖掉（实测加完种马上 filePrio=0，几秒后又被刷回 1，整包开始下载）。
    # 所以设完其余=0 之后回头核对一次，被覆盖就等 2 秒再设一遍。
    try:
        if not in_qb:
            rest = [int(x.get("index")) for x in files if int(x.get("index") or 0) != index]
            if rest:
                QB_CLIENT.call("/api/v2/torrents/filePrio",
                               {"hash": h, "id": "|".join(map(str, rest)), "priority": "0"})
                # 核对：还有「其余」仍被刷回 1，说明 qB 还没初始化完，等 2 秒再设
                raw = QB_CLIENT.call("/api/v2/torrents/files?hash=" + h) or "[]"
                try:
                    chk = json.loads(raw)
                except ValueError:
                    chk = []
                for x in chk:
                    if (int(x.get("index") or 0) != index
                            and int(x.get("priority") or 0) == 1):
                        time.sleep(2)
                        QB_CLIENT.call("/api/v2/torrents/filePrio",
                                       {"hash": h, "id": "|".join(map(str, rest)),
                                        "priority": "0"})
                        break
        QB_CLIENT.call("/api/v2/torrents/filePrio",
                       {"hash": h, "id": str(index), "priority": "1"})
        t = QB_CLIENT.one(h)
        if t.get("paused"):
            QB_CLIENT.resume(h)
    except Exception as exc:              # noqa: BLE001
        return 502, {"ok": False, "error": f"准备下载失败：{exc}"}

    with _PREV_LOCK:
        _PREV_TASKS[task] = {"state": "downloading", "pct": 0.0, "msg": "正在连 peer…",
                             "hash": h, "index": index, "at": time.time(),
                             "in_qb": in_qb, "body": None, "ctype": _img_ctype(f.get("name"))}
    threading.Thread(target=_preview_worker, args=(task, h, index, timeout),
                     name="preview-" + task, daemon=True).start()
    return 200, {"ok": True, "task": task, "hash": h, "index": index}


def _read_preview_bytes(h, index):
    """下完后直接读盘（save_path + 文件名），返回 (bytes, ctype)。"""
    try:
        info = json.loads(QB_CLIENT.call("/api/v2/torrents/info?hashes=" + h) or "[]")
        if not info:
            return None, None
        save_path = info[0].get("save_path") or ""
        fl = json.loads(QB_CLIENT.call("/api/v2/torrents/files?hash=" + h) or "[]")
        name = None
        for f in fl:
            if int(f.get("index") or 0) == index:
                name = f.get("name")
                break
        if not name:
            return None, None
        with open(os.path.join(save_path, name), "rb") as fh:
            return fh.read(), _img_ctype(name)
    except Exception:                     # noqa: BLE001
        return None, None


def _preview_cleanup(task, h):
    """删掉「我们临时加的」预览种子 + temp 文件，释放 infoHash。"""
    with _PREV_LOCK:
        t = _PREV_TASKS.get(task)
        in_qb_before = bool(t and t.get("in_qb"))
    if in_qb_before:
        return                              # 用户自己的种子，不动
    try:
        QB_CLIENT.delete_hashes([h], delete_files=True)
    except Exception:                       # noqa: BLE001
        pass


def _preview_clear_hash(h):
    """删掉某个 hash 的「预览临时种」，释放 infoHash（用户要正式下载整包时用）。

    只认 tag 含 `preview` 的种子 —— 用户自己的正式种子绝不碰。
    """
    try:
        raw = QB_CLIENT.call("/api/v2/torrents/info?hashes=" + h) or "[]"
        info = json.loads(raw) if isinstance(raw, str) else (raw or [])
        for t in info:
            tags = [x.strip() for x in (t.get("tags") or "").split(",")]
            if "preview" in tags:
                QB_CLIENT.delete_hashes([h], delete_files=True)
                return True
    except Exception:                       # noqa: BLE001
        pass
    return False


_BRUSH_LAST = [None]


def _seedbank_loop():
    """种子仓库常驻：qB 里每个种子的 .torrent + tracker 凭据定期落一份。

    只读 qB、只写 STATE_DIR，不动任何种子 —— 同步失败最多是仓库旧一点，
    绝不影响下载和入库。
    """
    while True:
        try:
            r = seedguard.bank_sync()
            if r.get("updated"):
                print(f"[seedguard] 种子仓库同步 {r['updated']} 个"
                      f"（qB 共 {r['count']} 个）", flush=True)
            if r.get("brush") != _BRUSH_LAST[0]:
                _BRUSH_LAST[0] = r.get("brush")
                print(f"[seedguard] 有 {r.get('brush') or 0} 个刷流临时种没进仓库"
                      f"（落点在 brush 目录，用完就连种带文件一起删）", flush=True)
            for g in seedguard.bank_status().get("gone", [])[:3]:
                print(f"[seedguard] 仓库里有、qB 里没有：{g['name'][:60]}（{g['hash'][:8]}）",
                      flush=True)
        except Exception as exc:              # noqa: BLE001
            print(f"[seedguard] 种子仓库同步失败：{type(exc).__name__}: {exc}", flush=True)
        time.sleep(max(60, seedguard.SYNC_SEC))


def _preview_sweep_loop():
    """后台兜底：闲置超过 PREVIEW_IDLE_SEC 的预览临时种，连文件一起清掉。

    用户看几张图就关掉、又没决定下整包时，preview 种会一直占着 infoHash ——
    这个循环保证它不会无限堆在 qB 里。
    """
    while True:
        try:
            deadline = time.time() - PREVIEW_IDLE_SEC
            raw = QB_CLIENT.call("/api/v2/torrents/info") or "[]"
            info = json.loads(raw) if isinstance(raw, str) else (raw or [])
            for t in info:
                tags = [x.strip() for x in (t.get("tags") or "").split(",")]
                if "preview" not in tags:
                    continue
                # 以任务表里最晚一次活动为准；没记录就按种子 added_on
                h = (t.get("hash") or "").lower()
                at = 0.0
                with _PREV_LOCK:
                    for v in _PREV_TASKS.values():
                        if v.get("hash") == h:
                            at = max(at, v.get("at", 0.0))
                if not at:
                    at = float(t.get("added_on") or 0.0)
                if at and at < deadline:
                    QB_CLIENT.delete_hashes([h], delete_files=True)
                    print(f"[find-helper] 清理闲置预览种 {h[:12]}", flush=True)
        except Exception as exc:            # noqa: BLE001
            print(f"[find-helper] 预览种兜底清理失败：{type(exc).__name__}: {exc}",
                  flush=True)
        time.sleep(300)


def _preview_worker(task, h, index, timeout):
    """后台轮询这张图的下载进度；下完读字节、删临时种子，标记 done。"""
    deadline = time.time() + timeout
    try:
        while time.time() < deadline:
            code, d = qb_files_list(h)
            f = None
            if code == 200:
                for x in (d.get("files") or []):
                    if int(x.get("index") or 0) == index:
                        f = x
                        break
            if f and float(f.get("progress") or 0) >= 0.999:
                with _PREV_LOCK:
                    t = _PREV_TASKS.get(task)
                    if t:
                        t.update(state="done", pct=100.0, msg="下完了")
                # ★ 不删种子：下完的图留在 temp_dl/preview，用户能反复预览；
                #   真正要释放 infoHash 是在「下载整包」那一刻（_preview_clear_hash）。
                return
            pct = round(float(f.get("progress") or 0) * 100, 1) if f else 0.0
            with _PREV_LOCK:
                t = _PREV_TASKS.get(task)
                if t:
                    t["pct"] = pct
                    t["msg"] = ("下载中 %s%%" % pct) if pct > 0 else "正在连 peer…"
            time.sleep(1)
        with _PREV_LOCK:
            t = _PREV_TASKS.get(task)
            if t and t.get("state") != "done":
                t.update(state="error", msg="这张图下载超时（可能没源），稍后再试")
        _preview_cleanup(task, h)
    except Exception as exc:              # noqa: BLE001
        with _PREV_LOCK:
            t = _PREV_TASKS.get(task)
            if t and t.get("state") != "done":
                t.update(state="error", msg="下载失败：%s" % exc)
        _preview_cleanup(task, h)


def preview_status(task):
    with _PREV_LOCK:
        t = _PREV_TASKS.get(task)
        if not t:
            return {"ok": False, "error": "这个预览任务已经过期或不存在"}
        return {"ok": True, "state": t.get("state"), "pct": t.get("pct", 0.0),
                "msg": t.get("msg", ""), "hash": t.get("hash"), "index": t.get("index")}


def preview_image(task):
    """下载完成后的图片字节。返回 (code, ctype, payload)。

    下完的图留在 temp_dl/preview（种子也不删），所以这里直接读盘、不消费任务，
    用户可以反复预览同一张图，不必重新下载。
    """
    with _PREV_LOCK:
        t = _PREV_TASKS.get(task)
        if not t:
            return 404, None, {"ok": False, "error": "这个预览任务已经过期或不存在"}
        if t.get("state") != "done":
            return 202, None, {"ok": False, "state": t.get("state"),
                               "error": "还没下完"}
        h = t.get("hash")
        index = t.get("index")
    body, ctype = _read_preview_bytes(h, index)
    if body is None:
        return 502, None, {"ok": False, "error": "读这张图失败（可能已被清理）"}
    return 200, ctype, body


def _config_selfcheck():
    """启动时把「配置到底对不对」一次说清（新机器部署的第一现场）。

    ★ 下面三种是**不会让进程退出**的半死状态，只能靠日志点名：
      · QB_PASS 空/错 → 页面能开、搜索有结果、点下载全失败；
      · JELLYFIN_API_KEY 空 → 永不刷库、不补字幕（用户只看到"新片不出现"）；
      · 盘根没传进来 → 📁 路径只显示容器内路径，粘到资源管理器打不开。
    以前它们都是静默的，排查一晚上都未必找得到。
    """
    print(f"[find-helper] 监听 0.0.0.0:{PORT}")
    print(f"[find-helper]   qB        {QB_URL}  账号={QB_USER} "
          f"密码={'已配' if QB_PASS else '❌ 空（下载会全部失败）'}")
    _pt_names = [a.display_name for a in PT_REGISTRY.enabled_adapters()]
    print(f"[find-helper]   PT 站点   "
          f"{'、'.join(_pt_names) if _pt_names else '未配置（请在系统设置填入 M-Team API Key）'}")
    print(f"[find-helper]   Jellyfin  {organizer.JF_URL} "
          f"key={'已配' if organizer.JF_KEY else '❌ 空（不刷库、不补字幕）'}")
    _tk = organizer.tmdb_key_status()
    print("[find-helper]   TMDB      " + (
        "key=已配 %d 把（当前 …%s）" % (_tk["count"], _tk["active"][-4:])
        if _tk["count"] else "⚠ 空（识别降级为正则/原名）"))
    print(f"[find-helper]   馒头      "
          f"{'已配令牌' if MTEAM_API_KEY else '未配令牌（该源关闭）'}")
    print(f"[find-helper]   下载区    {SAVE_PATH}")
    if HOST_DISK_ROOTS:
        pairs = []
        for i, d in enumerate(organizer.DISKS):
            host = HOST_DISK_ROOTS[i] if i < len(HOST_DISK_ROOTS) else "?"
            pairs.append(f"{d['root']}→{host}")
        print(f"[find-helper]   盘映射    " + "  ".join(pairs))
    else:
        print("[find-helper]   盘映射    ⚠ 未配置（D1_ROOT/HOST_DISK_ROOTS 都空，"
              "📁 路径只能显示容器内路径）")


PT_STATS_SEC = float(os.environ.get("PT_STATS_SEC") or "1800")


def _pt_stats_loop():
    """每 30 分钟采一次「站方累计上传 vs 本机上传」（B30）。

    为什么要定时采：判读靠**两次采样之间的增量**，只在页面打开时采会得到一堆
    相隔几分钟的点，噪声大、也覆盖不到夜里。这里安静地攒着，界面/体检读结果就行。
    失败只打印一行（没登录态、站方不通、qB 不通都算正常情况，不该刷屏）。
    """
    time.sleep(120)
    while True:
        try:
            r = pt_stats.record(qb_client=QB_CLIENT)
            print("[find-helper] 站方统计：%s" % pt_stats.brief(r), flush=True)
            if not r.get("ok") and r.get("msg"):
                print("[find-helper]   原因：%s" % str(r["msg"])[:160], flush=True)
        except Exception as exc:            # noqa: BLE001 —— 定时线程不许死
            print("[find-helper] 站方统计采样异常：%s: %s"
                  % (type(exc).__name__, str(exc)[:160]), flush=True)
        time.sleep(max(300.0, PT_STATS_SEC))


def _state_backup_loop():
    """开机 60 秒后备份一次状态文件，之后每 6 小时一次（起因：H: 盘读取故障时
    organized.json 一度读不出来，而备份只存在同一块坏盘上等于没有备份）。

    目标目录默认 /data/d2/.finder-backup（I: 盘，和 /data 不在同一块物理盘），
    可用 STATE_BACKUP_DIR 覆盖；备份失败只打日志，不影响服务。
    """
    import state_backup
    time.sleep(60)
    while True:
        try:
            res = state_backup.backup_state(STATE_DIR, keep=7, min_gap=6 * 3600)
            if res.get("skipped"):
                print("[backup] %s" % res.get("msg"), flush=True)
            elif res.get("ok"):
                names = ", ".join("%s(%d)" % (f["name"], f["size"]) for f in res["files"])
                print("[backup] 状态已备份到 %s：%s%s"
                      % (res["dir"], names,
                         ("（跳过 %s）" % ", ".join(res["skipped_files"]))
                         if res.get("skipped_files") else ""), flush=True)
            elif res.get("suspect"):
                # 状态不可信就不写（否则空快照会把好备份挤出轮转窗口），要喊得响一点
                print("[backup] 状态不可信，这一轮没备份：%s" % res.get("error"),
                      flush=True)
            else:
                print("[backup] 备份失败：%s" % res.get("error"), flush=True)
            for t in res.get("targets") or []:
                if not t.get("ok"):
                    print("[backup] 目标 %s 失败：%s"
                          % (t.get("target"), t.get("error")), flush=True)
        except Exception as exc:            # noqa: BLE001
            print("[backup] 备份异常：%s: %s" % (type(exc).__name__, exc), flush=True)
        time.sleep(6 * 3600)


def main():
    install_signal_handlers()
    # 先加载 Web UI 持久化的运行时配置（优先级高于 .env 默认值），再做自检与启动各后台线程
    try:
        settings_store.apply_to_runtime(sys.modules[__name__], organizer, STATE_DIR)
    except Exception as exc:  # noqa: BLE001
        print(f"[find-helper] 加载 settings.json 异常（已回落环境变量）：{exc}", flush=True)
    _config_selfcheck()
    # 把 qB 索引注入入库器：入库时才能把种子 hash 记进记录，删除时按 hash 精确删
    organizer.set_torrent_index_provider(QB_CLIENT.torrent_index)
    # 入库前置闸门：种子还没下完就绝不动文件。qB 预分配让「文件已经有了、尺寸也对」
    # 变成假象（实测区间搜索补的 10 集在 40% 时被当成完成、链进库里），只有进度可信。
    _busy_cache = {"ts": 0.0, "data": {}}

    def _entry_busy(name):
        now = time.time()
        if not _busy_cache["data"] or now - _busy_cache["ts"] > 5:
            try:
                _busy_cache["data"] = QB_CLIENT.entry_progress()
                _busy_cache["ts"] = now
            except Exception:      # noqa: BLE001 —— qB 抖动时不拦入库，退回旧快照
                pass
        p = _busy_cache["data"].get(name)
        return p is not None and p < 0.999

    organizer.set_busy_provider(_entry_busy)

    # qB 的分类表 → finder 的注册表（每轮 sync_categories 时并入）。
    # 不并的话，qB 里已存在、finder 里没注册的分类目录会被当成「一个下载包」
    # 整吞（2026-11-18 事故：整个 downloads/adult/OnlyFans 变成一条记录）。
    def _qb_categories():
        raw = QB_CLIENT.call("/api/v2/torrents/categories") or "{}"
        data = json.loads(raw) if isinstance(raw, str) else (raw or {})
        return {str(k): str((v or {}).get("savePath") or "")
                for k, v in (data or {}).items()}

    organizer.set_cat_provider(_qb_categories)

    # Mode A 文件身份追踪与做种锚点引擎（唯一主线：移动/改名/打散自动追踪，主动删除跳过并交运维页补/忽略）
    def _vault_reconcile_loop():
        interval = max(60, int(os.environ.get("VAULT_RECONCILE_SEC") or "120"))
        time.sleep(20)
        while True:
            try:
                import file_vault as _fv
                ledger = resource_ledger.get_default_ledger()
                disk_roots = [d["root"] for d in (organizer.DISKS or [])
                              if isinstance(d, dict) and d.get("root")]
                if disk_roots and ledger.try_start_run("disk"):
                    _t0 = time.time()
                    try:
                        r = _fv.reconcile_all(
                            ledger, qb_client=QB_CLIENT, disk_roots=disk_roots,
                            organizer_mod=organizer, seedguard_mod=seedguard,
                            apply_mode_a=True,
                        )
                        s = (r or {}).get("summary") or {}
                        if any(s.get(k) for k in ("auto_moved", "seed_healed", "mode_a_deleted", "cross_disk", "auto_vaulted")):
                            print(f"[file-vault] Mode A 巡检：移动追踪 {s.get('auto_moved', 0)}，"
                                  f"自动入锚点 {s.get('auto_vaulted', 0)}，做种自愈 {s.get('seed_healed', 0)}，"
                                  f"跨盘 {s.get('cross_disk', 0)}，主动删除跳过 {s.get('mode_a_deleted', 0)}", flush=True)
                    finally:
                        ledger.finish_run("disk", int((time.time() - _t0) * 1000))
            except Exception as exc:  # noqa: BLE001
                print(f"[file-vault] 后台巡检异常：{type(exc).__name__}: {exc}", flush=True)
            time.sleep(interval)

    threading.Thread(target=_vault_reconcile_loop, name="vault-reconcile", daemon=True).start()

    # 盘上路径索引：一次 walk 换掉几千次 stat（9p 挂载上一次 3ms，见 disk_paths）
    organizer.set_disk_walker(disk_paths)
    _meta_cache_load()
    organizer.start()
    threading.Thread(target=_badfiles_warm, name="badfiles-warm", daemon=True).start()
    threading.Thread(target=_discover_warm, name="discover-warm", daemon=True).start()
    threading.Thread(target=_jf_ghost_warm, name="jf-ghost-warm", daemon=True).start()
    threading.Thread(target=_state_backup_loop, name="state-backup", daemon=True).start()
    threading.Thread(target=_pt_stats_loop, name="pt-stats", daemon=True).start()
    n = organizer.backfill_hashes()
    if n:
        print(f"[find-helper] 已为 {n} 条历史入库记录补上种子 hash")
    print(f"[find-helper] 入库器已启动：{organizer.DL_DIR}/<分类> → "
          f"{organizer.cat_dir('movies')} 等")
    print(f"[find-helper] Mode A 文件身份追踪与做种锚点已启用（每 "
          f"{max(60, int(os.environ.get('VAULT_RECONCILE_SEC') or '120'))} 秒轻量巡检，"
          f"移动/改名/打散不断种，新完成种子自动入锚点，主动删除交运维页补/忽略）")
    # tracker 会话自愈：qB 重启后旧 peer_id 的会话还挂在 tracker 上，馒头（NexusPHP）
    # 会回「You already are downloading the same torrent」并**拒绝下发 peer**，
    # 种子的速度就恒为 0、进度再也不动 —— 用户看到的是「下载中途停止」。
    # stop→start 一次即可重建会话（详见 tools/tracker_heal.py）。
    if tracker_heal.start(QB_CLIENT.call):
        print(f"[find-helper] tracker 会话自愈已启用（每 {int(tracker_heal.HEAL_SEC)} 秒扫一次）")
    # 馒头刷流（详见 tools/brush.py）：只在配了 MTEAM_API_KEY 时启动。
    # 引擎本身不依赖站方接口也能跑，但没密钥就没候选池，开了也是空转。
    # ★ 默认 enabled=False：第一次部署不该自己往磁盘里拉种子，必须在页面上手动开。
    # 始终先注入 QB_CLIENT 等依赖，确保未填 MTEAM_API_KEY 时刷流中心也能正确展示 qB 实时状态与速率
    brush.configure(QB_CLIENT, mteam_brush_search, mteam_torrent,
                    mteam_throttle_state, detail=mteam_torrent_detail)
    if MTEAM_API_KEY:
        if brush.start():
            _dirs = "、".join(brush.disk_brush_root(d) for d in organizer.DISKS)
            print(f"[find-helper] 馒头刷流引擎已启动：落点 {_dirs}"
                  f"（默认{'开' if brush.config().get('enabled') else '关'}，"
                  f"与影视入库完全隔离：不在 downloads 下，不会进媒体库）")

    # 订阅引擎（详见 tools/subscribe.py）：独立守护线程，共用馒头限流与加种逻辑。
    subscribe.configure(
        mteam_latest=mteam_latest_search if MTEAM_API_KEY else None,
        search_source=_sub_search_source,
        add_torrent=_sub_add_torrent,
        qb_hashes=_sub_qb_hashes,
        qb_info=_sub_qb_info,
        ledger_hashes=_sub_ledger_hashes,
        throttle_state=mteam_throttle_state,
        req_stats=mteam_req_stats,
        disk_choices=brush.disk_choices,
        episode_info=episode_info,
        sub_info=sub_info,
        tmdb_enrich=_sub_tmdb_enrich,
        local_owned=_sub_local_owned,
        mteam_throttled_cls=MteamThrottled,
    )
    if subscribe.start():
        _sub_qb_refresh_async()
        _sub_local_refresh_async()
        _sst = subscribe.get_status_summary()
        print(f"[find-helper] 订阅引擎已启动：共 {_sst['total']}/{_sst['max_subs']} 条订阅"
              f"（运行 {_sst['active']} · 暂停 {_sst['paused']} · 完结 {_sst['done']}）")

    # 馒头账号保活（详见 tools/mteam_login.py）：馒头「40 天不活跃删号」只认
    # 网页登录，刷流天天打 API 也不算活动（实测 lastLogin 停在 10-29，而
    # lastBrowse 每天都在动）。这里每天真登录一次，纯粹为了不让账号被判死。
    mteam_login.configure(MTEAM_HOSTS)
    mteam_login.load_state()
    if not mteam_login.MTEAM_USER or not mteam_login.MTEAM_PASS:
        print("[find-helper] 馒头保活登录未启用：没配 MTEAM_USER / MTEAM_PASS")
    elif mteam_login.start():
        _ml = mteam_login.status()
        print(f"[find-helper] 馒头保活登录已启用：每天 {_ml['hour']:02d}:"
              f"{_ml['minute']:02d} 登录一次（账号 {_ml['user']}，"
              f"上次成功 {_ml['last_ok'] or '从未'}）")
    else:
        print("[find-helper] 馒头保活登录已关闭（MTEAM_LOGIN=0）")

    resumer.configure(QB_CLIENT)
    # 巡检线程常驻：开关关掉时 tick() 立刻返回 0（一颗种子都不动），
    # 这样「开/关」可以随时在界面上切，不用重启容器。
    threading.Thread(target=_resume_loop, name="auto-resume", daemon=True).start()
    print(f"[find-helper] 下载出错自动继续：%s（每 {resumer.EVERY} 秒看一次；"
          f"最多 {resumer.MAX_TRIES} 次后停手 {resumer.PARK_SEC // 60} 分钟）"
          % ("开" if resumer.enabled() else "关"))

    # 预览临时种的兜底清理：闲置超过 PREVIEW_IDLE_SEC 就删，不占 infoHash。
    threading.Thread(target=_preview_sweep_loop, name="preview-sweep", daemon=True).start()

    # 种子仓库：每 SEEDBANK_SEC 秒把 qB 的 .torrent 与 tracker 凭据各存一份。
    # qB 删种时 .torrent 一起没，要重加只能回馒头重下（烧额度）；有仓库就能一键重加。
    if seedguard.SYNC_SEC > 0:
        threading.Thread(target=_seedbank_loop, name="seedbank", daemon=True).start()
        print(f"[find-helper] 种子仓库已启动：每 {seedguard.SYNC_SEC} 秒同步一次 → "
              f"{seedguard.bank_dir()}", flush=True)

    # 自动做种锚点守护：每 300 秒检查一次新下完的活跃种子并自动硬链迁入 .seed_vault 保险箱，
    # 彻底消除「刚下完还没手动点迁入、用户在片库改名/移动误伤做种」的空窗期。
    def _auto_vault_loop():
        time.sleep(90)
        while True:
            try:
                ledger = resource_ledger.get_default_ledger()
                resource_sync.sync_qb(ledger, qb_client=QB_CLIENT, organizer_mod=organizer)
                if ledger.try_start_run("disk"):
                    _t0 = time.time()
                    try:
                        res = resource_sync.migrate_all_to_vault(
                            ledger, qb_client=QB_CLIENT, organizer_mod=organizer, seedguard_mod=seedguard,
                        )
                        if isinstance(res, dict) and int(res.get("migrated") or 0) > 0:
                            print(f"[auto-vault] 自动迁入做种锚点 {res.get('migrated')} 条", flush=True)
                    finally:
                        ledger.finish_run("disk", int((time.time() - _t0) * 1000))
            except Exception:  # noqa: BLE001
                pass
            time.sleep(300)

    threading.Thread(target=_auto_vault_loop, name="auto-vault", daemon=True).start()
    print("[find-helper] 自动做种锚点守护已启用（每 300 秒自动迁入新完成的活跃种子）", flush=True)

    if bool(os.environ.get("JELLYFIN_API_KEY")):
        # 第 4 边影子核对（tools/shadow_check.py）：定时比一次「Jellyfin 眼里的库」
        # 与「盘上的文件」。对账核的是台账/盘上/qB 三边，Jellyfin 的视图没人核 ——
        # 于是「三边全绿、Jellyfin 里却有个打不开的条目」只能等用户自己撞见。
        # 只读，默认每小时一次；一致时只在开机说一次，不一致才每轮都吵。
        if SHADOW_SEC > 0:
            threading.Thread(target=_shadow_watch_loop, name="shadow-watch",
                             daemon=True).start()
            print(f"[find-helper] 影子核对已启动（每 {SHADOW_SEC:.0f} 秒比一次 "
                  f"Jellyfin 的库与盘上文件；SHADOW_SEC=0 可关）")
        # 成人合集封面维护（详见 tools/adult_poster.py）：Jellyfin 对没有本地图的
        # 文件夹会「随手挑一张」（连预告图都挑），挑不到就抽视频帧。这里把正片封面
        # 硬链接到视频旁边、再给合集拼 folder.jpg，新月份丢进 media 就自动补齐。
        if os.environ.get("ADULT_POSTER", "1").lower() not in ("0", "false", "no"):
            adult_poster.start()
            print(f"[find-helper] 成人合集封面维护已启用（每 "
                  f"{int(adult_poster.SWEEP_SEC)} 秒扫一次）")
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    srv.serve_forever()


if __name__ == "__main__":
    main()
