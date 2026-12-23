#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给媒体库里缺中文字幕的视频补字幕（OpenSubtitles 源）。

设计原则
--------
1. **只读媒体库**：唯一写入是视频旁边新增 `<片名>.zh.srt`，不动视频本体、
   不动 finder 的入库记录、不动 downloads 里的源文件（硬链接不受影响）。
2. **没命中就跳过**：不猜、不用机器翻译、不改名去凑。搜不到写日志走人。
3. **默认 dry-run 友好**：先用 --dry-run 看它打算下什么，确认后再真下。

数据来源
--------
- 视频清单 / 时长 / 字幕轨：Jellyfin API（以 Jellyfin 实际识别到的为准，
  避免 ffprobe 和 Jellyfin 判断不一致）
- 影片身份（IMDb / TMDB）：Jellyfin 的 ProviderIds（finder 入库时已识别好）
- 字幕：api.opensubtitles.com
- 凭据：环境变量 → tools/subtitle_conf.json → data/.subtitle/conf.json

用法
----
    python tools/subtitle_fetch.py --dry-run            # 只看计划，不下载
    python tools/subtitle_fetch.py                      # 真下，最多 20 个
    python tools/subtitle_fetch.py --only 希望 --dry-run  # 只处理名字含「希望」的
    python tools/subtitle_fetch.py --kinds movies        # 只处理电影
    python tools/subtitle_fetch.py --limit 3 --delay 2   # 限流

跳过规则（不会去搜的情况）
--------------------------
- 已有中文字幕：外挂 `.zh/.chs/.cht/.chi/.zho.srt|ass|ssa|vtt|sup`，
  或 Jellyfin 里已识别出中文（zho/chi/zh-*）字幕轨
- 命中 data/.subtitle/ignore.json 里的路径/关键词（给硬字幕片用，比如国漫）
- 当天下载数已达配额（默认 20）
"""

from __future__ import annotations

import argparse
from envport import value as _envval
import glob as _glob
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# ★ 同一份代码有两个运行位置，路径不能写死：
#   宿主机  F:\...\tools\subtitle_fetch.py  → ROOT = F:\...
#   finder  /app/subtitle_fetch.py（tools 目录整个挂到 /app）→ ROOT = /
# 判据是「/data 存不存在」：容器里 data 卷挂在 /data，宿主机上没有。
# 状态目录必须在可写卷上——tools 在 finder 容器里是只读挂载（./tools:/app:ro）。
def _data_root() -> Path:
    env = os.environ.get("SUBTITLE_DATA_DIR")
    if env:
        return Path(env)
    return Path("/data") if Path("/data").is_dir() else ROOT / "data"


DATA_ROOT = _data_root()
STATE_DIR = DATA_ROOT / ".subtitle"
STATE_FILE = STATE_DIR / "state.json"
IGNORE_FILE = STATE_DIR / "ignore.json"
LOG_FILE = STATE_DIR / "fetch.log"
# 凭据文件与脚本同级：宿主机是 tools/subtitle_conf.json，容器里是 /app/subtitle_conf.json，
# 其实是同一个文件（tools 目录直挂到 /app），写一次两边都能读。
CONF_FILE = Path(__file__).resolve().parent / "subtitle_conf.json"

# Jellyfin 只认它自己那套路径（/media/...），finder 容器里文件在 /data/media/...，
# 宿主机又是第三种写法。写文件用本地路径，通知刷新用 Jellyfin 路径，两边都要能换算。
JF_MEDIA_ROOT = os.environ.get("JF_MEDIA_ROOT", "/media").rstrip("/")


def _media_root() -> Path:
    env = os.environ.get("SUBTITLE_MEDIA_ROOT")
    if env:
        return Path(env)
    return Path("/data/media") if Path("/data/media").is_dir() else DATA_ROOT / "media"


MEDIA_ROOT = _media_root()


def _org_mapper():
    """多盘场景下复用 organizer 的双向路径映射（单盘/独立 CLI/测试覆盖时回退本地实现）。"""
    if os.environ.get("SUBTITLE_MEDIA_ROOT"):
        return None
    mod = sys.modules.get("organizer")
    if mod is None and (os.environ.get("FINDER_DISKS") or Path("/data").is_dir()):
        try:
            import organizer as mod  # type: ignore
        except Exception:            # noqa: BLE001 独立脚本缺依赖时回退单盘映射
            mod = None
    return mod


def jf_to_local(jf_path: str) -> Path:
    """/media/tv/x.mkv → /data/media/tv/x.mkv；多盘时兼容 /media2 与 /media/d2。"""
    p = str(jf_path or "")
    org = _org_mapper()
    if org is not None and hasattr(org, "_jf_path_to_local"):
        mapped = org._jf_path_to_local(p)
        if mapped:
            return Path(mapped)
    if p == JF_MEDIA_ROOT:
        return MEDIA_ROOT
    if p.startswith(JF_MEDIA_ROOT + "/"):
        return MEDIA_ROOT / p[len(JF_MEDIA_ROOT) + 1:]
    return Path(p)


def local_to_jf(local_path: str) -> str:
    """/data/media/tv/x.zh.srt → /media/tv/x.zh.srt；多盘时兼容 /data2 与 /data/d2。"""
    p = str(local_path or "")
    org = _org_mapper()
    if org is not None and hasattr(org, "_local_to_jf"):
        mapped = org._local_to_jf(p)
        if mapped:
            return str(mapped)
    root = str(MEDIA_ROOT)
    if p == root:
        return JF_MEDIA_ROOT
    if p.startswith(root + "/") or p.startswith(root + os.sep):
        return JF_MEDIA_ROOT + "/" + p[len(root) + 1:].replace(os.sep, "/")
    return p


# Jellyfin 地址与 Key：容器里由 compose 注入 JELLYFIN_URL / JELLYFIN_API_KEY，
# 宿主机跑命令行时用下面的默认值（127.0.0.1:<.env 的 JELLYFIN_PORT> + Key）。
# ★ 端口已随机化：容器内永远命中 JELLYFIN_URL（服务名 + 8096），只有宿主机
#   手动跑才会走到 _jf_default()，那时才需要读 .env 的真实发布端口。
def _jf_default():
    try:
        from envport import base as _envbase
        return _envbase("JELLYFIN_PORT", 8096)
    except Exception:  # noqa: BLE001  拿不到就退回历史默认，别阻断
        return "http://127.0.0.1:8096"   # noqa: port-default


JF_BASE = (os.environ.get("JF_URL") or os.environ.get("JELLYFIN_URL")
           or _jf_default()).rstrip("/")
# ★ 这里以前有个写死的兜底 Key。轮换密钥后它会「悄悄用旧 Key」，表现为
#   一部分功能正常、一部分 401，极难定位；而且它随代码进过 git 历史。
#   现在取不到就直接空串，由调用方报错。
JF_TOKEN = (os.environ.get("JF_TOKEN") or os.environ.get("JELLYFIN_API_KEY")
            or _envval("JELLYFIN_API_KEY", ""))

OS_API = "https://api.opensubtitles.com/api/v1"
# ★ OpenSubtitles 对 User-Agent 挑剔，实测结论（2026-10-29）：
#   "Finder v1.0"                  → 200
#   "finder-subtitle-fetch v1.0"   → 403（名字里带连字符会被拒）
#   "finder-subtitle-fetch/1.0"    → 403（用斜杠分版本也会被拒）
#   所以这里必须是「单词 + 空格 + v版本号」。别随手改成带连字符的名字。
USER_AGENT = "Finder v1.0"

VIDEO_EXT = {".mkv", ".mp4", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".flv"}
SUB_EXT = {".srt", ".ass", ".ssa", ".vtt", ".sup", ".sub"}
ZH_TAGS = {
    "zh", "chs", "cht", "chi", "zho", "chn", "chinese", "cn",
    "zh-cn", "zh-tw", "zh-hk", "zh-sg", "zh-hans", "zh-hant",
    "zh_cn", "zh_tw", "zh_hk", "zh_sg", "zh_hans", "zh_hant",
    "sc", "tc",
}

# 字幕轨语言代码是否算「中文」（严格匹配整词或 zh-* / zh_* 变体，避免 Chicago 误命中 ^chi）
ZH_LANG_PAT = re.compile(r"^(?:zh(?:[-_][a-z0-9]+)*|chi|zho|chn|chinese)$", re.I)
# 外挂文件名后缀拆分词 & 轨道标题中文字/词匹配
_TAG_SPLIT_RE = re.compile(r"[.\s_\-()\[\]&+]+")
_ZH_TEXT_RE = re.compile(r"(简体|繁体|繁體|简中|繁中|简英|繁英|中英|中字|中文|双语|雙語|国语|國語)")
_ZH_TITLE_WORD_RE = re.compile(
    r"(?<![a-z0-9])(chs|cht|chinese|mandarin|cantonese|zh[-_](?:cn|tw|hk|sg|hans|hant)|chi|zho|chn)(?![a-z0-9])",
    re.I,
)


# ---------------------------------------------------------------- 基础工具

_LOG_SEEN: dict = {}      # 日志去重：同一句话 60 秒内只写一次


LOG_MAX = int(os.environ.get("SUB_LOG_MAX", str(2 << 20)))   # 日志上限 2 MB
_LOG_BYTES = [None]          # None = 还没探过大小；探一次就只靠自己累加


def _log_rotate() -> None:
    """日志超过上限就滚一次（只留一代）。

    ★ 第 47 轮：线上 `data/.subtitle/fetch.log` 三天涨到 3 MB（没配凭据时每个
      文件都会留一行「跳过 …」，那些消息各不相同，60 秒去重压不住）。日志没人清，
      一年下来能到几百 MB —— 而它在 data 卷上，和媒体库抢同一块盘。
    """
    try:
        if LOG_FILE.stat().st_size <= LOG_MAX:
            return
        bak = LOG_FILE.with_name(LOG_FILE.name + ".1")
        if bak.exists():
            bak.unlink()
        LOG_FILE.replace(bak)
        _LOG_BYTES[0] = 0
    except OSError:
        pass


def log(msg: str) -> None:
    # 同一句话 60 秒内只写一次：入库后补字幕是「等 Jellyfin 索引」的轮询循环，
    # 一个定位失败的文件会每秒刷一行一模一样的「跳过 …」，把真正有用的日志淹掉。
    now = time.time()
    last = _LOG_SEEN.get(msg)
    if last is not None and now - last < 60:
        return
    _LOG_SEEN[msg] = now
    if len(_LOG_SEEN) > 500:
        _LOG_SEEN.clear()
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if _LOG_BYTES[0] is None:
            try:
                _LOG_BYTES[0] = LOG_FILE.stat().st_size
            except OSError:
                _LOG_BYTES[0] = 0
        if _LOG_BYTES[0] + len(line) + 1 > LOG_MAX:
            _log_rotate()
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        _LOG_BYTES[0] += len(line) + 1
    except OSError:
        pass


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path: Path, data) -> None:
    """原子落盘（tmp + os.replace）。

    ★ 2026-11-21（第 47 轮）：原来是 `write_text` 直写。进程在写到一半被杀 /
      盘满时，文件只剩半截 JSON —— `load_json()` 把它当「没有文件」返回默认值，
      于是 `state.json` 里「哪些已经试过、哪些已经放弃」全部丢失，下一轮把整库
      重新搜一遍再下一次（白烧站方配额）。subtitle 这条链最贵的就是配额。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def norm(text: str) -> str:
    """归一化：全角转半角、小写、去掉分隔符，用于片名/发布名比对。"""
    text = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", text)


def tokens(text: str) -> set[str]:
    """把发布名拆成可用于比对的 token（1080p / web-dl / x265 / 组名 等）。"""
    raw = re.split(r"[^0-9a-zA-Z]+", (text or "").lower())
    return {t for t in raw if len(t) >= 2 and not t.isdigit()}


# ---------------------------------------------------------------- 凭据


def creds_from_env() -> dict | None:
    key = os.environ.get("OS_API_KEY")
    if not key:
        return None
    return {
        "api_key": key,
        "username": os.environ.get("OS_USERNAME", ""),
        "password": os.environ.get("OS_PASSWORD", ""),
    }


def creds_from_file() -> dict | None:
    data = load_json(CONF_FILE, None)
    if isinstance(data, dict) and data.get("api_key"):
        return data
    return None


def creds_from_data() -> dict | None:
    """data/.subtitle/conf.json。

    这是 finder 容器里唯一能被读到的地方：tools 目录在容器里是**只读**挂载
    （./tools:/app:ro），而 data 卷是读写且两边路径都在（宿主机 data/、容器 /data）。
    所以入库器那条路（跑在容器里）依赖这个文件。
    """
    data = load_json(STATE_DIR / "conf.json", None)
    if isinstance(data, dict) and data.get("api_key"):
        return data
    return None


def has_credentials() -> bool:
    """**不抛异常**地问一句「有没有凭据」。

    为什么需要：`run()` 一进来就扫整个库（build_plans 要拉 Jellyfin 条目、算时长、
    配语言），扫完才在抓取那一步发现没凭据 —— 实盘 2026-11-27 因此每分钟都白扫一遍，
    日志里刷「媒体库扫描完成：待处理 1 个」几百行，而那条永远是待处理（没有凭据就
    不可能完成）。调用方（入库器的补字幕队列）也因此丢不掉这批任务。
    """
    for fn in (creds_from_env, creds_from_file, creds_from_data):
        try:
            if fn():
                return True
        except Exception:                       # noqa: BLE001 探测阶段一律当成「没有」
            continue
    return False


_NO_CRED_LOGGED = [False]


def load_credentials() -> dict:
    for fn in (creds_from_env, creds_from_file, creds_from_data):
        c = fn()
        if c:
            log(f"凭据来源：{fn.__name__}")
            return c
    # ★ 不能抛 SystemExit：这是库函数，`except Exception` 抓不住它，谁在后台线程里
    #   调一次就会把那条线程（乃至整个进程）带走。缺凭据是「配置没做好」，不是
    #   进程该退出的理由 —— 抛普通异常，由调用方决定是跳过还是提示。
    raise RuntimeError(
        "没有拿到 OpenSubtitles 凭据。任选一种方式提供：\n"
        "  1) 环境变量 OS_API_KEY / OS_USERNAME / OS_PASSWORD\n"
        "  2) tools/subtitle_conf.json  {\"api_key\":\"...\",\"username\":\"...\",\"password\":\"...\"}\n"
        "  3) data/.subtitle/conf.json（finder 容器里的入库器就读这个）"
    )


# ---------------------------------------------------------------- HTTP
# 快速连接：api.opensubtitles.com 在 Cloudflare 后面，DNS 会给多个 A 记录，
# **其中有一个是黑洞**（实测 172.67.217.148 通 0.23s，104.21.75.83 连 8 秒超时），
# IPv6 直接 Network unreachable。urllib 默认按 DNS 顺序逐个试、每个都吃满
# timeout，运气差时一次请求就卡 30 秒以上（登录实测 57 秒）。
# 这里自己接管建连：每个地址最多等 FAST_CONNECT 秒、IPv4 优先，谁先连上算谁。
FAST_CONNECT = 5.0
FETCH_MAX = 32 << 20          # 单个字幕文件下载上限（正常几百 KB）
ZIP_ENTRY_MAX = 8 << 20       # 压缩包里单个条目的解压上限（防 zip bomb）


def _num_timeout(t) -> float:
    if isinstance(t, (int, float)) and t and t > 0:
        return float(t)
    return FAST_CONNECT


def _fast_create_connection(address, timeout=None, source_address=None, *args, **kwargs):
    host, port = address
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    infos.sort(key=lambda i: 0 if i[0] == socket.AF_INET else 1)
    err: Exception | None = None
    for fam, typ, proto, _cn, sa in infos:
        s = socket.socket(fam, typ, proto)
        try:
            s.settimeout(min(FAST_CONNECT, _num_timeout(timeout)))
            if source_address:
                s.bind(source_address)
            s.connect(sa)
            # 连上之后恢复调用方给的超时，别让读数据也被 5 秒卡死
            s.settimeout(_num_timeout(timeout))
            return s
        except OSError as exc:
            err = exc
            s.close()
    raise err or OSError(f"无法连接 {host}:{port}")


class _FastHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _fast_create_connection


class _FastHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_FastHTTPSConnection, req, context=self._context)


# ProxyHandler({}) = 忽略环境变量里的 HTTP_PROXY，与项目其它模块一致（纯直连）
# 内网 Jellyfin 请求始终走 OPENER，永不走代理。
OPENER = urllib.request.build_opener(_FastHTTPSHandler(), urllib.request.ProxyHandler({}))


def _ext_opener():
    """外网字幕源（OpenSubtitles / Stremio）专用 opener。
    设了 SUBTITLE_PROXY（如 http://host.docker.internal:10808）时走代理；
    未设置时回落到 OPENER（纯直连）。"""
    px = (os.environ.get("SUBTITLE_PROXY") or "").strip()
    if px:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": px, "https": px})
        )
    return OPENER


class Api:
    def __init__(self, creds: dict, timeout: int = 30):
        self.api_key = creds["api_key"]
        self.username = creds.get("username") or ""
        self.password = creds.get("password") or ""
        self.timeout = timeout
        self.token: str | None = None
        self.remaining: int | None = None

    def _request(self, method: str, url: str, body: dict | None = None, auth: bool = True):
        data = json.dumps(body).encode() if body is not None else None
        last_err: Exception | None = None
        for attempt in range(3):
            req = urllib.request.Request(url, data=data, method=method)
            req.add_header("Api-Key", self.api_key)
            req.add_header("User-Agent", USER_AGENT)
            req.add_header("Accept", "application/json")
            if data:
                req.add_header("Content-Type", "application/json")
            if auth and self.token:
                req.add_header("Authorization", f"Bearer {self.token}")
            try:
                with _ext_opener().open(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                last_err = exc
                # 429 限流 / 5xx 抖动才值得重试，403/401 重试也没用
                if exc.code != 429 and exc.code < 500:
                    raise
                time.sleep(3 * (attempt + 1))
            except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                # 重定向过程中被对端掐断（RemoteDisconnected）也会走这里，重试一次通常就过
                last_err = exc
                time.sleep(2 * (attempt + 1))
        assert last_err is not None
        raise last_err

    def login(self) -> None:
        """登录只为拿到配额信息并让下载计入账号（不登录按 IP 计，也是 5 次/天）。"""
        if not (self.username and self.password):
            log("未提供 OpenSubtitles 账号密码，将以匿名身份下载（配额更少）")
            return
        try:
            r = self._request(
                "POST", f"{OS_API}/login",
                {"username": self.username, "password": self.password}, auth=False,
            )
            self.token = r.get("token")
            if self.token:
                info = self._request("GET", f"{OS_API}/infos/user").get("data") or {}
                self.remaining = info.get("remaining_downloads")
                log(f"OpenSubtitles 登录成功，今日剩余下载 {self.remaining} 次")
            else:
                log(f"OpenSubtitles 登录失败：{r}")
        except (urllib.error.URLError, ValueError) as exc:
            log(f"OpenSubtitles 登录异常：{exc}")

    def search(self, params: dict) -> list[dict]:
        url = f"{OS_API}/subtitles?" + urllib.parse.urlencode(params)
        try:
            return (self._request("GET", url).get("data") or [])
        except urllib.error.HTTPError as exc:
            log(f"搜索失败 HTTP {exc.code}：{params}")
        except (urllib.error.URLError, ValueError) as exc:
            log(f"搜索异常：{exc}")
        return []

    def download_link(self, file_id: int) -> str | None:
        try:
            r = self._request(
                "POST", f"{OS_API}/download", {"file_id": file_id, "sub_format": "srt"}
            )
            if isinstance(r.get("remaining"), int):
                self.remaining = r["remaining"]
            return r.get("link")
        except urllib.error.HTTPError as exc:
            log(f"申请下载失败 HTTP {exc.code}（可能是配额用完或需要 VIP）file_id={file_id}")
        except (urllib.error.URLError, ValueError) as exc:
            log(f"申请下载异常：{exc}")
        return None

    def fetch(self, link: str) -> bytes | None:
        """下载字幕文件。**有上限**：字幕最大也就几百 KB。

        ★ 第 47 轮：原来无条件 `resp.read()`。下载链接是站方给的任意 URL，
          真返回一个几百 MB 的东西（或者一个卡住不结束的流）就会把内存吃光，
          而这是跑在入库器里的线程。
        """
        req = urllib.request.Request(link, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with _ext_opener().open(req, timeout=60) as resp:
                buf = b""
                while True:
                    chunk = resp.read(256 << 10)
                    if not chunk:
                        return buf
                    buf += chunk
                    if len(buf) > FETCH_MAX:
                        log(f"字幕文件超过 {FETCH_MAX >> 20} MB，放弃（{link[:48]}）")
                        return None
        except (urllib.error.URLError, ValueError, OSError) as exc:
            log(f"下载字幕文件失败：{exc}")
            return None


# ---------------------------------------------------------------- Jellyfin


class Jellyfin:
    def __init__(self, base: str, token: str):
        self.base = base.rstrip("/")
        self.token = token
        self._series_cache: dict[str, dict] = {}

    def _get(self, path: str, params: dict | None = None):
        url = f"{self.base}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params, doseq=True)
        req = urllib.request.Request(url)
        # Jellyfin 只认这个头，?api_key= 和 X-Emby-Token 都会 401
        req.add_header("Authorization", f'MediaBrowser Token="{self.token}"')
        with OPENER.open(req, timeout=30) as resp:
            return json.loads(resp.read())

    def items(self) -> list[dict]:
        data = self._get(
            "/Items",
            {
                "Recursive": "true",
                "IncludeItemTypes": "Movie,Episode",
                "Fields": "Path,ProviderIds,MediaSources,MediaStreams,RunTimeTicks,SeriesId,"
                          "ParentIndexNumber,IndexNumber,ProductionYear,SeriesName",
                "ImageTypeLimit": 0,
            },
        )
        return data.get("Items") or []

    def series_provider_ids(self, series_id: str) -> dict:
        if series_id in self._series_cache:
            return self._series_cache[series_id]
        try:
            d = self._get(f"/Items/{series_id}", {"Fields": "ProviderIds"})
            ids = d.get("ProviderIds") or {}
        except (urllib.error.URLError, ValueError):
            ids = {}
        self._series_cache[series_id] = ids
        return ids

    def notify_new_file(self, path: str, item_id: str | None = None) -> None:
        """让 Jellyfin 立刻认到刚写进去的外挂字幕。

        ★ 实测（12.3.0）：`/Library/Media/Updated` 返回 2xx 但**既不落日志也不生效**，
        盯着 API 等 25 秒，字幕始终不出现。改成 `POST /Items/{id}/Refresh` 后
        几秒内就挂上了（zho / Chinese - SUBRIP - 外部）。
        所以优先按条目刷新，只有拿不到条目 ID 时才退回目录级通知。
        """
        auth = {"Authorization": f'MediaBrowser Token="{self.token}"'}
        if item_id:
            url = (f"{self.base}/Items/{item_id}/Refresh"
                   "?metadataRefreshMode=Default&imageRefreshMode=None&replaceAllMetadata=false")
            req = urllib.request.Request(url, data=b"", method="POST", headers=auth)
            try:
                with OPENER.open(req, timeout=30):
                    pass
                return
            except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as exc:
                log(f"按条目刷新失败，退回目录级通知：{exc}")

        body = json.dumps({"Updates": [{"Path": path, "UpdateType": "Created"}]}).encode()
        req = urllib.request.Request(f"{self.base}/Library/Media/Updated", data=body, method="POST")
        req.add_header("Authorization", f'MediaBrowser Token="{self.token}"')
        req.add_header("Content-Type", "application/json")
        try:
            with OPENER.open(req, timeout=30):
                pass
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as exc:
            log(f"通知 Jellyfin 刷新失败（字幕已落盘，手动扫库也能识别）：{exc}")


# ---------------------------------------------------------------- 字幕判定


def _broken_sub(path: Path) -> bool:
    """这份外挂字幕是不是「残缺/不可用」——小于 64 字节，或者一条时间轴都没有。"""
    try:
        if path.stat().st_size < 64:
            return True
        text = decode_text(path.read_bytes()[:64 << 10])
    except OSError:
        return False
    if text is None:
        return True
    return not cue_times(text)


def _has_zh_tag(suffix_part: str) -> bool:
    """判断外挂字幕 stem 之后的后缀段（如 '.chs-eng' / '.Chinese(简)'）是否代表中文。"""
    if not suffix_part:
        return False
    if _ZH_TEXT_RE.search(suffix_part):
        return True
    for raw_tok in _TAG_SPLIT_RE.split(suffix_part):
        tok = raw_tok.strip().lower()
        if not tok:
            continue
        if tok in ZH_TAGS or ZH_LANG_PAT.match(tok):
            return True
    return False


_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")


def _file_has_cjk(path: Path) -> bool:
    """无语言后缀的同名外挂字幕（如 Movie.srt / S01E01.ass），抽读前 2KB 检查是否含中文字符。"""
    if path.suffix.lower() not in (".srt", ".ass", ".ssa", ".vtt"):
        return False
    try:
        raw = path.read_bytes()[:2048]
    except OSError:
        return False
    if not raw:
        return False
    for enc in ("utf-8-sig", "utf-16", "gb18030"):
        try:
            txt = raw.decode(enc, errors="strict")
            return len(_CJK_CHAR_RE.findall(txt)) >= 8
        except UnicodeDecodeError:
            continue
    txt = raw.decode("utf-8", errors="ignore")
    return len(_CJK_CHAR_RE.findall(txt)) >= 8


def sidecar_zh(base: Path, is_bdmv: bool = False) -> Path | None:
    """找已有的中文字幕外挂文件（支持带中文语言后缀，也支持无后缀但内容含中文的同名字幕）。"""
    if is_bdmv:
        name = base.name
        if not name:
            return None
        for f in base.glob(_glob.escape(name) + ".*"):
            if f.suffix.lower() not in SUB_EXT:
                continue
            suffix_part = f.name[len(name) + 1: -len(f.suffix)]
            if _has_zh_tag(suffix_part) or (not suffix_part and _file_has_cjk(f)):
                if _broken_sub(f):
                    log(f"已有一份残缺的中文字幕，当作没有：{f.name}")
                    continue
                return f
        return None
    stem = base.stem
    if not stem:
        return None
    for f in base.parent.glob(_glob.escape(stem) + ".*"):
        if f.suffix.lower() not in SUB_EXT:
            continue
        suffix_part = f.name[len(stem) + 1: -len(f.suffix)]
        if _has_zh_tag(suffix_part) or (not suffix_part and _file_has_cjk(f)):
            if _broken_sub(f):
                # 残缺的那份不算「已经有字幕」：否则再也不会重新下载（第 47 轮）
                log(f"已有一份残缺的中文字幕，当作没有：{f.name}")
                continue
            return f
    return None


def _stream_is_zh(lang: str = "", title: str = "", display_title: str = "") -> bool:
    """判断一条字幕轨是否为中文（先查语言代码，再查轨道标题里的中文/标签）。"""
    lg = (lang or "").strip().lower()
    if lg and (ZH_LANG_PAT.match(lg) or lg in {"chs", "cht", "sc", "tc", "cn"}):
        return True
    for txt in (title or "", display_title or ""):
        if not txt:
            continue
        if _ZH_TEXT_RE.search(txt) or _ZH_TITLE_WORD_RE.search(txt):
            return True
    return False


def jf_item_probed(item: dict) -> bool:
    """Jellyfin 是否已经对该条目完成了媒体流探测（MediaStreams 非空）。"""
    sources = item.get("MediaSources") or []
    if not sources and item.get("MediaStreams"):
        sources = [{"MediaStreams": item["MediaStreams"]}]
    for src in sources:
        if src.get("MediaStreams"):
            return True
    return False


def embedded_zh(item: dict) -> bool:
    """Jellyfin 实际识别到的字幕轨里有没有中文（兼容 Language=und 但标题标了中文的情况）。"""
    sources = item.get("MediaSources") or []
    if not sources and item.get("MediaStreams"):
        sources = [{"MediaStreams": item["MediaStreams"]}]
    for src in sources:
        for stream in src.get("MediaStreams") or []:
            if stream.get("Type") != "Subtitle":
                continue
            if _stream_is_zh(
                stream.get("Language") or "",
                stream.get("Title") or "",
                stream.get("DisplayTitle") or "",
            ):
                return True
    return False


# ---------------------------------------------------------------- 本地 ffprobe 字幕探测

_PROBE_LOCK = threading.Lock()
_PROBE_SEM = threading.Semaphore(max(1, int(os.environ.get("SUBTITLE_PROBE_CONCURRENCY") or "2")))
_PROBE_MEM: dict[tuple[str, str], tuple[int, int, dict]] = {}
_PROBE_FAIL: dict[tuple[str, str], float] = {}
_PROBE_INFLIGHT: dict[tuple[str, str], threading.Event] = {}
_PROBE_FAIL_TTL = 60.0
_PROBE_MEM_MAX = 4096


def _ffprobe_bin() -> str | None:
    custom = (os.environ.get("FFPROBE_BIN") or "").strip()
    if custom:
        return custom if (os.path.isfile(custom) or shutil.which(custom)) else None
    return shutil.which("ffprobe")


def ffprobe_available() -> bool:
    return bool(_ffprobe_bin())


def _probe_cache_db() -> Path:
    env = (os.environ.get("STATE_DIR") or "").strip()
    if env:
        return Path(env) / "sub_probe.db"
    if Path("/state").is_dir():
        return Path("/state/sub_probe.db")
    return STATE_DIR / "sub_probe.db"


def _db_get_probe(db_path: Path, key: str, mtime_ns: int, size: int) -> dict | None:
    if not db_path.is_file():
        return None
    conn = None
    try:
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        row = conn.execute(
            "SELECT mtime_ns, size, has_zh, subs_json, has_zh_audio FROM sub_probe WHERE path = ?",
            (key,),
        ).fetchone()
        if row and int(row[0]) == int(mtime_ns) and int(row[1]) == int(size):
            # 旧缓存缺少 has_zh_audio 字段时视为未命中，自动补探一次音轨语言
            if row[4] is None:
                return None
            return {
                "ok": True,
                "has_zh": bool(row[2]),
                "has_zh_audio": bool(row[4]),
                "subs": json.loads(row[3] or "[]"),
                "cached": True,
            }
    except Exception:                        # noqa: BLE001 缓存损坏或缺列时不阻断探测
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:                # noqa: BLE001
                pass
    return None


def _db_put_probe(db_path: Path, key: str, mtime_ns: int, size: int, info: dict) -> None:
    conn = None
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS sub_probe ("
            "path TEXT PRIMARY KEY, mtime_ns INTEGER, size INTEGER, "
            "has_zh INTEGER, subs_json TEXT, probed_at REAL, has_zh_audio INTEGER)"
        )
        try:
            conn.execute("ALTER TABLE sub_probe ADD COLUMN has_zh_audio INTEGER")
        except sqlite3.OperationalError:
            pass
        conn.execute(
            "INSERT OR REPLACE INTO sub_probe "
            "(path, mtime_ns, size, has_zh, subs_json, probed_at, has_zh_audio) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                key,
                int(mtime_ns),
                int(size),
                1 if info.get("has_zh") else 0,
                json.dumps(info.get("subs") or [], ensure_ascii=False),
                time.time(),
                1 if info.get("has_zh_audio") else 0,
            ),
        )
        conn.commit()
    except Exception:                        # noqa: BLE001 落盘失败不影响内存返回
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:                # noqa: BLE001
                pass


def invalidate_probe_cache(paths=None) -> None:
    """清除指定文件（或全量）的本地字幕探测缓存。"""
    db_path = _probe_cache_db()
    db_key = str(db_path)
    keys = {norm_path(p) for p in (paths or [])} if paths else None
    with _PROBE_LOCK:
        if keys is None:
            _PROBE_MEM.clear()
            _PROBE_FAIL.clear()
        else:
            for k in keys:
                _PROBE_MEM.pop((db_key, k), None)
                _PROBE_FAIL.pop((db_key, k), None)
    if db_path.is_file():
        conn = None
        try:
            conn = sqlite3.connect(str(db_path), timeout=5.0)
            if keys is None:
                conn.execute("DELETE FROM sub_probe")
            else:
                conn.executemany("DELETE FROM sub_probe WHERE path = ?", [(k,) for k in keys])
            conn.commit()
        except Exception:                    # noqa: BLE001
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:            # noqa: BLE001
                    pass


def probe_subtitle_streams(path: Path) -> dict:
    """用本地 ffprobe 读取视频内嵌字幕轨，带并发限流与 (mtime_ns, size) 缓存。"""
    ffprobe = _ffprobe_bin()
    if not ffprobe:
        return {"ok": False, "err": "no_ffprobe"}
    try:
        st = path.stat()
    except OSError as exc:
        return {"ok": False, "err": str(exc)}
    if not path.is_file():
        return {"ok": False, "err": "not_file"}

    mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000)))
    size = int(st.st_size)
    key = norm_path(path)
    db_path = _probe_cache_db()
    mem_key = (str(db_path), key)

    while True:
        wait_ev = None
        with _PROBE_LOCK:
            mem = _PROBE_MEM.get(mem_key)
            if mem and mem[0] == mtime_ns and mem[1] == size:
                return dict(mem[2], cached=True)
            fail_ts = _PROBE_FAIL.get(mem_key)
            if fail_ts is not None and time.time() - fail_ts < _PROBE_FAIL_TTL:
                return {"ok": False, "err": "recent_probe_failed"}
            wait_ev = _PROBE_INFLIGHT.get(mem_key)
            if wait_ev is None:
                # 在查磁盘 SQLite / 起进程前先占位，避免同文件并发重复探测
                ev = threading.Event()
                _PROBE_INFLIGHT[mem_key] = ev
                break
        wait_ev.wait(timeout=35)

    try:
        cached = _db_get_probe(db_path, key, mtime_ns, size)
        if cached is not None:
            with _PROBE_LOCK:
                if len(_PROBE_MEM) >= _PROBE_MEM_MAX:
                    _PROBE_MEM.clear()
                _PROBE_MEM[mem_key] = (mtime_ns, size, cached)
            return cached

        cmd = [
            ffprobe, "-v", "error", "-print_format", "json",
            "-analyzeduration", "8M", "-probesize", "8M",
            "-show_entries", "stream=index,codec_type,codec_name:stream_tags=language,title",
            str(path),
        ]
        with _PROBE_SEM:
            proc = subprocess.run(cmd, capture_output=True, timeout=30, check=False)
        if proc.returncode != 0:
            err_txt = (proc.stderr or b"").decode("utf-8", "replace").strip()
            with _PROBE_LOCK:
                _PROBE_FAIL[mem_key] = time.time()
            return {"ok": False, "err": err_txt or f"ffprobe_exit_{proc.returncode}"}

        data = json.loads((proc.stdout or b"{}").decode("utf-8", "replace"))
        streams = data.get("streams") or []
        subs = []
        has_zh = False
        audio_total = 0
        audio_zh = 0
        for s in streams:
            ctype = (s.get("codec_type") or "").lower()
            tags = s.get("tags") or {}
            lang = (tags.get("language") or "").strip()
            title = (tags.get("title") or "").strip()
            if ctype == "audio":
                audio_total += 1
                if _stream_is_zh(lang, title) or lang.lower() in ("cmn", "yue"):
                    audio_zh += 1
                continue
            if ctype != "subtitle":
                continue
            subs.append({
                "index": s.get("index"),
                "codec": (s.get("codec_name") or "").lower(),
                "lang": lang.lower(),
                "title": title,
            })
            if _stream_is_zh(lang, title):
                has_zh = True
        # 只有「全部音轨均为中文」（纯国语片，而非国英双语）才记为 has_zh_audio
        has_zh_audio = (audio_total > 0 and audio_zh == audio_total)
        info = {"ok": True, "has_zh": has_zh, "has_zh_audio": has_zh_audio, "subs": subs, "cached": False}
        with _PROBE_LOCK:
            if len(_PROBE_MEM) >= _PROBE_MEM_MAX:
                _PROBE_MEM.clear()
            _PROBE_MEM[mem_key] = (mtime_ns, size, info)
            _PROBE_FAIL.pop(mem_key, None)
        _db_put_probe(db_path, key, mtime_ns, size, info)
        return info
    except Exception as exc:                  # noqa: BLE001
        with _PROBE_LOCK:
            _PROBE_FAIL[mem_key] = time.time()
        return {"ok": False, "err": f"{type(exc).__name__}: {exc}"}
    finally:
        with _PROBE_LOCK:
            done_ev = _PROBE_INFLIGHT.pop(mem_key, None)
            if done_ev is not None:
                done_ev.set()


_DOMESTIC_CAT_LEAVES = {"国漫", "国产剧", "华语电影"}
_FOREIGN_CAT_LEAVES = {"日番", "欧美剧", "外语电影", "亚洲剧"}
_HARDSUB_ZH_RE = re.compile(
    r"(?:内嵌中字|内嵌字幕|简繁内嵌|简日内嵌|繁日内嵌|硬字幕|硬字|硬压|国语中字|国粤双语|国日双语|国语配音|普通话|粤语|Mandarin|Cantonese|QHstudIo|ADWeb|StarfallWeb|PTerWEB|HHWEB|UBWEB|MWeb|OurTV|ZmWeb|CHDWEB)",
    re.I,
)
_ANIME_CN_WEB_RE = re.compile(r"(?:HDSWEB|QHstudIo|ADWeb|StarfallWeb|PTerWEB|HHWEB|UBWEB|MWeb|OurTV|ZmWeb|CHDWEB|B-Global|Baha)", re.I)


def is_native_zh_or_hardsub(path=None, cat: str = "", src: str = "", probe_res: dict | None = None) -> str:
    """判断条目是否属于国产/国语原声或内嵌硬字幕（无需后台自动跑 OpenSubtitles）。
    命中返回简短中文标签，未命中返回空串。
    """
    c = str(cat or "").strip().strip("/")
    leaf = c.split("/")[-1] if c else ""
    if leaf in _DOMESTIC_CAT_LEAVES:
        return "国语/国产"
    hay = " ".join(x for x in (str(src or ""), str(Path(path).name) if path else "") if x)
    if hay and _HARDSUB_ZH_RE.search(hay):
        return "内嵌硬字"
    if leaf in ("日番", "其他动画") and hay and _ANIME_CN_WEB_RE.search(hay):
        return "内嵌硬字"
    # 日番/欧美/外语片不因音轨标签误判为「国语原声」（避免压制组错标 chi/普通话 或双语片误判）
    if leaf not in _FOREIGN_CAT_LEAVES and isinstance(probe_res, dict) and probe_res.get("has_zh_audio"):
        return "国语原声"
    return ""


_ALLOWED_SUB_DOMAINS = (
    "shooter.cn",
    "splayer.org",
    "strem.io",
    "opensubtitles.org",
    "opensubtitles.com",
)
_STREMIO_ZH_LANGS = {"zho", "zht", "zhe", "chi", "zh", "zh-cn", "zh-tw", "zh-hans", "zh-hant", "chs", "cht"}


def _shooter_hash(path: Path) -> str:
    """射手网（SPlayer）4 段 4KB MD5 文件指纹。"""
    try:
        sz = path.stat().st_size
    except OSError:
        return ""
    if sz < 8192:
        return ""
    offs = (4096, sz // 3 * 2, sz // 3, sz - 8192)
    hashes = []
    try:
        with path.open("rb") as fh:
            for off in offs:
                fh.seek(off)
                hashes.append(hashlib.md5(fh.read(4096)).hexdigest())
    except OSError:
        return ""
    return ";".join(hashes)


def _shooter_search(video_path: Path) -> list[dict]:
    """免 Key 射手网 Hash 精准匹配中文字幕（国内直连，时间轴精准）。"""
    if not video_path.is_file():
        return []
    fhash = _shooter_hash(video_path)
    if not fhash:
        return []
    data = urllib.parse.urlencode({
        "filehash": fhash,
        "pathinfo": video_path.name,
        "format": "json",
        "lang": "Chn",
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://www.shooter.cn/api/subapi.php",
        data=data,
        headers={"User-Agent": "SPlayer Build 1543"},
    )
    try:
        with urllib.request.urlopen(req, timeout=4.5) as r:
            raw = r.read(2 * 1024 * 1024).decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001
        return []
    if not raw or not raw.startswith("["):
        return []
    try:
        items = json.loads(raw)
    except ValueError:
        return []
    out = []
    for idx, it in enumerate(items or []):
        if not isinstance(it, dict):
            continue
        desc = str(it.get("Desc") or "").strip()
        for fidx, fobj in enumerate(it.get("Files") or []):
            if not isinstance(fobj, dict):
                continue
            link = str(fobj.get("Link") or "").strip()
            ext = str(fobj.get("Ext") or "srt").strip().lower().lstrip(".")
            if not link or ext not in ("srt", "ass", "ssa", "vtt"):
                continue
            label = desc or f"{video_path.stem} (射手匹配 #{idx + 1})"
            out.append({
                "id": f"shooter-{idx}-{fidx}",
                "source": "shooter",
                "source_label": "射手 Hash",
                "url": link,
                "ext": ext,
                "release": label,
                "file_name": f"{video_path.stem}.zh.{ext}",
                "lang": "zh-CN",
                "downloads": 0,
                "uploader": "Shooter",
                "from_trusted": True,
                "ai_translated": False,
                "machine_translated": False,
                "hearing_impaired": False,
            })
    return out


def _stremio_search(imdb_id: str, kind: str = "movie", season=None, episode=None) -> list[dict]:
    """免 Key Stremio OpenSubtitles-v3 公共聚合接口（按 IMDb ID 拉中文字幕直链）。"""
    imdb = re.sub(r"^tt", "", str(imdb_id or "").strip(), flags=re.I)
    if not imdb or not imdb.isdigit():
        return []
    if kind == "tv" and season is not None and episode is not None:
        url = f"https://opensubtitles-v3.strem.io/subtitles/series/tt{imdb}:{int(season)}:{int(episode)}.json"
    else:
        url = f"https://opensubtitles-v3.strem.io/subtitles/movie/tt{imdb}.json"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with _ext_opener().open(req, timeout=6.0) as r:
            data = json.loads(r.read(4 * 1024 * 1024).decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return []
    out = []
    for it in (data.get("subtitles") or []):
        if not isinstance(it, dict):
            continue
        lg = str(it.get("lang") or "").strip().lower()
        if lg not in _STREMIO_ZH_LANGS:
            continue
        dl_url = str(it.get("url") or "").strip()
        if not dl_url:
            continue
        fname = str(it.get("subtitleFileName") or it.get("movieReleaseName") or "subtitle.srt")
        ext = os.path.splitext(fname)[1].lower().lstrip(".") or "srt"
        if ext not in ("srt", "ass", "ssa", "vtt"):
            ext = "srt"
        out.append({
            "id": f"stremio-{it.get('id') or len(out)}",
            "source": "stremio",
            "source_label": "免Key公共源",
            "url": dl_url,
            "ext": ext,
            "release": str(it.get("movieReleaseName") or fname),
            "file_name": fname,
            "lang": "zh-TW" if lg in ("zht", "zh-tw", "cht") else "zh-CN",
            "downloads": 0,
            "uploader": str(it.get("releaseGroup") or "Stremio"),
            "from_trusted": False,
            "ai_translated": False,
            "machine_translated": False,
            "hearing_impaired": False,
        })
    return out


def _is_allowed_sub_url(url: str) -> bool:
    try:
        u = urllib.parse.urlparse(url)
    except Exception:
        return False
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    host = u.hostname.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in _ALLOWED_SUB_DOMAINS)


def _normalize_sub_bytes(raw: bytes) -> bytes:
    """自动解压 gzip 并使用多编码打分（含 UTF-8 / UTF-16 / GB18030 / Big5）统一转为标准 UTF-8，
    避免把 Big5 繁体字幕误按 GB18030 解码成永久乱码。
    """
    if raw[:2] == b"\x1f\x8b":
        import gzip
        try:
            raw = gzip.decompress(raw)
        except Exception:  # noqa: BLE001
            pass
    try:
        txt = decode_text(raw)
        if txt:
            return txt.encode("utf-8")
    except Exception:  # noqa: BLE001
        pass
    for enc in ("utf-8-sig", "utf-16", "gb18030", "big5"):
        try:
            txt = raw.decode(enc)
            return txt.encode("utf-8")
        except UnicodeDecodeError:
            continue
    return raw


_JF_META_LOCK = threading.Lock()
_JF_META_CACHE: dict = {"ts": 0.0, "base": "", "by_path": {}}
_JF_META_TTL = 300.0

_CANDIDATE_CACHE_LOCK = threading.Lock()
_CANDIDATE_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_CANDIDATE_CACHE_TTL = 600.0
_CANDIDATE_CACHE_MAX = 200


def _jf_lookup_meta(unit: Path, jf_base: str, jf_token: str) -> dict:
    """轻量级 Jellyfin 路径→元数据（IMDb / TMDB / 季集号）5 分钟内存索引。

    不拉重型 MediaStreams 字段，将 5.9s 的全库扫描压到首次 ~0.3s、命中缓存 <1ms。
    """
    if not jf_base or not jf_token:
        return {}
    want_key = norm_path(unit)
    now = time.time()
    base_clean = jf_base.rstrip("/")
    with _JF_META_LOCK:
        if (
            _JF_META_CACHE["by_path"]
            and _JF_META_CACHE["base"] == base_clean
            and now - _JF_META_CACHE["ts"] < _JF_META_TTL
        ):
            return dict(_JF_META_CACHE["by_path"].get(want_key) or {})

    # 仅拉取轻量字段（Path, ProviderIds, SeriesId, ParentIndexNumber, IndexNumber），绝不拉 MediaStreams
    by_path: dict[str, dict] = {}
    series_pids: dict[str, dict] = {}
    try:
        jf = Jellyfin(base_clean, jf_token)
        s_data = jf._get(
            "/Items?Recursive=true&IncludeItemTypes=Series&Fields=ProviderIds&Limit=2000"
        ) or {}
        for s_it in (s_data.get("Items") or []):
            sid = str(s_it.get("Id") or "")
            if sid:
                series_pids[sid] = s_it.get("ProviderIds") or {}

        m_data = jf._get(
            "/Items?Recursive=true&IncludeItemTypes=Movie,Episode"
            "&Fields=Path,ProviderIds,SeriesId,ParentIndexNumber,IndexNumber,ProductionYear&Limit=20000"
        ) or {}
        for item in (m_data.get("Items") or []):
            lp = jf_to_local(item.get("Path") or "")
            if not lp:
                continue
            k = norm_path(movie_unit(Path(lp)))
            itype = item.get("Type")
            pids = item.get("ProviderIds") or {}
            if itype == "Movie":
                by_path[k] = {
                    "kind": "movie",
                    "imdb": pids.get("Imdb") or "",
                    "tmdb": pids.get("Tmdb") or "",
                    "title": item.get("Name") or "",
                    "year": item.get("ProductionYear"),
                }
            else:
                sid = str(item.get("SeriesId") or "")
                spids = series_pids.get(sid) or {}
                by_path[k] = {
                    "kind": "tv",
                    "imdb": spids.get("Imdb") or pids.get("Imdb") or "",
                    "series_tmdb": spids.get("Tmdb") or "",
                    "season": item.get("ParentIndexNumber"),
                    "episode": item.get("IndexNumber"),
                    "title": item.get("Name") or "",
                    "year": item.get("ProductionYear"),
                }
        with _JF_META_LOCK:
            _JF_META_CACHE.update(ts=time.time(), base=base_clean, by_path=by_path)
    except Exception:  # noqa: BLE001
        return {}
    return dict(by_path.get(want_key) or {})


def search_candidates(
    video_path: str | Path,
    query: str = "",
    jf_base: str = "",
    jf_token: str = "",
    limit: int = 20,
    force: bool = False,
) -> dict:
    """多源并发搜索中文候选字幕（免 Key 射手 Hash + 免 Key Stremio 公共源 + 可选 OpenSubtitles API）。"""
    unit = movie_unit(Path(video_path))
    q_clean = str(query or "").strip()
    cache_key = (norm_path(unit), q_clean.lower())
    now = time.time()
    if not force:
        with _CANDIDATE_CACHE_LOCK:
            hit = _CANDIDATE_CACHE.get(cache_key)
            if hit and now - hit[0] < _CANDIDATE_CACHE_TTL:
                cached = dict(hit[1])
                cached["cached"] = True
                return cached

    has_os = has_credentials()
    params: dict[str, str] = {"languages": "zh-cn,zh-tw"}
    jf_imdb = ""
    jf_kind = "movie"
    jf_season = None
    jf_episode = None

    with ThreadPoolExecutor(max_workers=4) as pool:
        # 1. 射手 Hash 无需等待 Jellyfin 元数据，第 0ms 直接并发起跑
        fut_shooter = (
            pool.submit(_shooter_search, unit)
            if (not q_clean and unit.is_file())
            else None
        )

        # 2. O(1) 缓存查找 Jellyfin IMDb/TMDB 元数据（首次 ~0.3s，命中 <1ms）
        meta = _jf_lookup_meta(unit, jf_base, jf_token) if (jf_base and jf_token) else {}
        matched_jf = False
        if meta:
            jf_kind = meta.get("kind") or "movie"
            if jf_kind == "movie":
                imdb = meta.get("imdb") or ""
                if imdb:
                    jf_imdb = imdb
                    params["imdb_id"] = re.sub(r"^tt", "", imdb)
                    matched_jf = True
                else:
                    params["query"] = meta.get("title") or unit.stem
                    if meta.get("year"):
                        params["year"] = str(meta["year"])
                    matched_jf = True
            else:
                stmdb = meta.get("series_tmdb") or ""
                jf_imdb = meta.get("imdb") or ""
                jf_season = meta.get("season")
                jf_episode = meta.get("episode")
                if stmdb and jf_season is not None and jf_episode is not None:
                    params.update({
                        "parent_tmdb_id": str(stmdb),
                        "season_number": str(jf_season),
                        "episode_number": str(jf_episode),
                    })
                    matched_jf = True

        if q_clean:
            params = {"languages": "zh-cn,zh-tw", "query": q_clean}
            m_se = re.search(r"S(\d{1,2})E(\d{1,3})", unit.stem, re.I)
            if m_se:
                params["season_number"] = str(int(m_se.group(1)))
                params["episode_number"] = str(int(m_se.group(2)))
        elif not matched_jf:
            params["query"] = re.sub(r"[._]+", " ", unit.stem).strip()

        # 3. 并发发起 Stremio 公共源 + 可选 OpenSubtitles API
        fut_stremio = (
            pool.submit(_stremio_search, jf_imdb, jf_kind, jf_season, jf_episode)
            if (not q_clean and jf_imdb)
            else None
        )

        def _fetch_os() -> list[dict]:
            if not has_os:
                return []
            try:
                creds = load_credentials()
                os_client = Api(creds)
                raw_list = os_client.search(params) or []
                os_out = []
                for item in raw_list:
                    attrs = item.get("attributes") or {}
                    files = attrs.get("files") or []
                    if not files or not files[0].get("file_id"):
                        continue
                    f0 = files[0]
                    fid = int(f0["file_id"])
                    fname = str(f0.get("file_name") or attrs.get("release") or f"sub_{fid}.srt")
                    ext = os.path.splitext(fname)[1].lower().lstrip(".") or "srt"
                    os_out.append({
                        "id": f"os-{fid}",
                        "file_id": fid,
                        "source": "opensubtitles",
                        "source_label": "OpenSubtitles",
                        "ext": ext,
                        "release": str(attrs.get("release") or fname),
                        "file_name": fname,
                        "lang": str(attrs.get("language") or "zh"),
                        "downloads": _as_int(attrs.get("download_count")),
                        "uploader": str((attrs.get("uploader") or {}).get("name") or ""),
                        "from_trusted": bool(attrs.get("from_trusted")),
                        "ai_translated": bool(attrs.get("ai_translated")),
                        "machine_translated": bool(attrs.get("machine_translated")),
                        "hearing_impaired": bool(attrs.get("hearing_impaired")),
                        "fps": attrs.get("fps") or "",
                    })
                os_out.sort(key=lambda x: (not x["from_trusted"], x["machine_translated"], -x["downloads"]))
                return os_out
            except Exception:  # noqa: BLE001
                return []

        fut_os = pool.submit(_fetch_os) if has_os else None

        out: list[dict] = []
        for fut in (fut_shooter, fut_stremio, fut_os):
            if fut is None:
                continue
            try:
                out.extend(fut.result() or [])
            except Exception:  # noqa: BLE001
                pass

    res = {
        "ok": True,
        "has_os_key": has_os,
        "cached": False,
        "params": params,
        "candidates": out[:limit],
    }
    if out:
        with _CANDIDATE_CACHE_LOCK:
            if len(_CANDIDATE_CACHE) >= _CANDIDATE_CACHE_MAX:
                _CANDIDATE_CACHE.clear()
            _CANDIDATE_CACHE[cache_key] = (time.time(), res)
    return res


def download_candidate(
    video_path: str | Path,
    file_id: int | None = None,
    lang: str = "zh",
    url: str = "",
    ext: str = "srt",
) -> dict:
    """下载用户手动挑选的字幕到视频同目录（支持免 Key 直链 + OpenSubtitles file_id）。"""
    unit = movie_unit(Path(video_path))
    is_bdmv = (unit / "BDMV").is_dir()
    if not unit.exists():
        return {"ok": False, "error": "视频文件不存在"}

    dl_link = str(url or "").strip()
    if dl_link:
        if not _is_allowed_sub_url(dl_link):
            return {"ok": False, "error": "不支持的字幕下载域名"}
    elif file_id:
        if not has_credentials():
            return {"ok": False, "error": "该候选项需要 OpenSubtitles API Key"}
        creds = load_credentials()
        os_client = Api(creds)
        dl_link = os_client.download_link(int(file_id)) or ""
        if not dl_link:
            return {"ok": False, "error": "OpenSubtitles 未返回下载链接（可能达到今日配额上限）"}
    else:
        return {"ok": False, "error": "缺少字幕下载链接或 file_id"}

    try:
        req = urllib.request.Request(dl_link, headers={"User-Agent": USER_AGENT})
        dl_opener = OPENER if "shooter.cn" in dl_link.lower() else _ext_opener()
        with dl_opener.open(req, timeout=30) as resp:
            raw = resp.read(5 * 1024 * 1024)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"下载字幕文件失败：{exc}"}
    if not raw or len(raw) < 32:
        return {"ok": False, "error": "下载到的字幕内容为空或过短"}

    # 兼容 .zip 压缩字幕包（射手 / Stremio / OpenSubtitles 常见返回 PK 归档）
    if raw[:2] == b"PK":
        try:
            extracted, ext_from_zip = extract_payload(raw)
            if extracted:
                raw = extracted
                if ext_from_zip:
                    ext = ext_from_zip
        except Exception:  # noqa: BLE001
            pass
    raw = _normalize_sub_bytes(raw)
    clean_ext = str(ext or "srt").strip().lower().lstrip(".")
    if clean_ext not in ("srt", "ass", "ssa", "vtt"):
        clean_ext = "srt"
    tag = "zh-tw" if str(lang or "").lower() in ("zh-tw", "cht", "tc", "zht") else "zh"
    if is_bdmv:
        dst = unit / f"{unit.name}.{tag}.{clean_ext}"
    else:
        dst = unit.with_name(f"{unit.stem}.{tag}.{clean_ext}")
    tmp = dst.with_suffix(f".{clean_ext}.tmp")
    try:
        tmp.write_bytes(raw)
        if _broken_sub(tmp):
            tmp.unlink(missing_ok=True)
            return {"ok": False, "error": "下载到的字幕文件格式异常"}
        os.replace(tmp, dst)
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return {"ok": False, "error": f"保存字幕失败：{exc}"}
    invalidate_probe_cache([unit])
    return {"ok": True, "saved": str(dst), "msg": f"已下载字幕：{dst.name}"}


def auto_fill_keyless(files: list[str | Path], jf_base: str = "", jf_token: str = "") -> dict:
    """免 Key 自动补字幕：对缺失中字的每个视频依次尝试射手 Hash → Stremio 公共源并落盘。"""
    ok = 0
    fail = 0
    skipped = 0
    for f in files:
        unit = movie_unit(Path(f))
        is_bdmv = (unit / "BDMV").is_dir()
        if not unit.exists():
            continue
        if sidecar_zh(unit, is_bdmv=is_bdmv):
            skipped += 1
            continue
        has_emb, _p, _s = check_embedded_zh(unit, None)
        if has_emb:
            skipped += 1
            continue
        res = search_candidates(unit, query="", jf_base=jf_base, jf_token=jf_token, limit=5)
        cands = [c for c in (res.get("candidates") or []) if c.get("url")]
        if not cands:
            fail += 1
            continue
        got = False
        for c in cands[:3]:
            dr = download_candidate(unit, lang=c.get("lang") or "zh", url=c["url"], ext=c.get("ext") or "srt")
            if dr.get("ok"):
                ok += 1
                got = True
                break
        if not got:
            fail += 1
    return {"ok": ok, "fail": fail, "skipped": skipped}


def check_embedded_zh(path: Path, jf_item: dict | None = None) -> tuple[bool, bool, str]:
    """统一的内嵌中字判定：(has_zh, probed, source)。

    优先采信 Jellyfin 已确认到的中文轨（免除冷盘重复 ffprobe）；
    Jellyfin 没识别到或未传入时，优先用本地 ffprobe 拿真值；
    容器/宿主机没有 ffprobe 或失败时，回落到 Jellyfin MediaStreams。
    """
    if jf_item is not None and embedded_zh(jf_item):
        return True, True, "jellyfin"
    if path is not None and ffprobe_available() and path.is_file():
        res = probe_subtitle_streams(path)
        if res.get("ok"):
            return bool(res.get("has_zh")), True, "ffprobe"
    if jf_item is not None:
        return embedded_zh(jf_item), jf_item_probed(jf_item), "jellyfin"
    return False, False, "none"


def ignored(path: str, patterns: list[str]) -> str | None:
    low = path.lower()
    for p in patterns:
        if p and p.lower() in low:
            return p
    return None


# ---------------------------------------------------------------- 候选打分


def _as_int(v) -> int:
    """把站方字段转成整数，转不动就 0。

    ★ 第 50 轮：这里原来是 `int(feat.get("year"))`。真实响应里 year 会干净地
      给成 int，但缓存/兜底路径上也出现过 `"N/A"`、`"2019-"`、`""`。只要有一条
      候选是 `"N/A"`，`score_candidate` 就当场 ValueError，而 `pick()` 没有兜底、
      `run()` 的循环也没有 —— 整轮剩下的片子一个都不搜了，日志里只有一条 traceback。
    """
    try:
        return int(str(v).strip().split("-")[0].split(".")[0])
    except (TypeError, ValueError):
        return 0


def _as_float(v, default: float = 0.0) -> float:
    """同上，浮点版（ratings / download_count 都可能是 "N/A"）。"""
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return default


def score_candidate(cand: dict, release_hint: str, want_year: int | None,
                    prefer_lang: str = "zh-cn") -> float:
    a = cand.get("attributes") or {}
    feat = a.get("feature_details") or {}
    score = 0.0

    # 语言偏好：默认简中优先。繁中也能用，但不能盖过简中。
    lang = (a.get("language") or "").lower().replace("_", "-")
    if prefer_lang and lang == prefer_lang.lower():
        score += 2.5
    elif lang.startswith("zh"):
        score += 0.5

    if want_year and _as_int(feat.get("year")) == want_year:
        score += 2.0
    if a.get("from_trusted"):
        score += 0.5
    if not a.get("machine_translated") and not a.get("ai_translated"):
        score += 0.5

    # 发布名重合度：同发布组/同分辨率/同编码的字幕，时间轴最可能对得上
    hint = tokens(release_hint)
    rel = tokens(a.get("release") or "")
    if hint and rel:
        overlap = len(hint & rel)
        score += min(overlap, 5) * 1.2

    dl = _as_float(a.get("download_count"))
    score += min(dl / 1000.0, 3.0)
    rating = _as_float(a.get("ratings"))
    if rating > 0:
        score += rating / 5.0
    return score


# ---------------------------------------------------------------- 字幕解析


def _sus_chars(text: str) -> int:
    """这份解码结果里有多少「不像人写字」的字符（私用区、替换符、生僻扩展区）。"""
    n = 0
    for ch in text[:8192]:
        o = ord(ch)
        if 0xE000 <= o <= 0xF8FF or o == 0xFFFD:
            n += 3
        elif 0x3400 <= o <= 0x4DBF or o >= 0x20000:
            n += 1
    return n


def decode_text(raw: bytes) -> str | None:
    """依次尝试几种编码，取「最像人写字」的那一份。

    ★ 第 50 轮：原来是「第一个不抛异常的就返回」。gb18030 排在 big5 前面，而
      gb18030 几乎能把**任意**字节解出来 —— 一份正常的繁中 Big5 字幕被解成一片
      私用区乱码（实测 \ue5e6 这种），汉字占比算出来 0.24，刚好低于 0.25 的阈值，
      被判成「不是中文字幕」丢掉，白扣一次站方额度；乱码再「像样」一点就会被存下来，
      而 sidecar_zh() 从此永远认为这条片子已经有中文字幕了。
      现在按可疑字符数挑最干净的一份；UTF-8 能干净解开时直接采信（最常见路径）。
    """
    best: tuple[int, str] | None = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "big5", "utf-16"):
        try:
            text = raw.decode(enc)
        except (UnicodeDecodeError, UnicodeError, LookupError):
            continue
        if not text.strip():
            continue
        bad = _sus_chars(text)
        if bad == 0 and enc.startswith("utf-8"):
            return text
        if best is None or bad < best[0]:
            best = (bad, text)
    return best[1] if best else None


def extract_payload(raw: bytes) -> tuple[str, bytes] | None:
    """返回 (扩展名, 内容)。只接受 srt/ass 纯文本，压缩包先解开。"""
    if raw[:2] == b"PK":
        try:
            with zipfile.ZipFile(__import__("io").BytesIO(raw)) as zf:
                names = [n for n in zf.namelist()
                         if Path(n).suffix.lower() in SUB_EXT
                         and not n.startswith("__MACOSX/") and not n.startswith(".")]
                if not names:
                    return None
                name = sorted(names, key=len)[0]
                # ★ 第 47 轮：限制单个条目解压后的大小。压缩比 1000:1 的「字幕包」
                #   能把 8 MB 展开成 8 GB，而这里是在入库器线程里解压。
                if zf.getinfo(name).file_size > ZIP_ENTRY_MAX:
                    log(f"压缩包里这条太大（{zf.getinfo(name).file_size >> 20} MB），跳过：{name}")
                    return None
                return Path(name).suffix.lower().lstrip("."), zf.read(name)
        except (zipfile.BadZipFile, OSError):
            return None
    if raw[:4] == b"Rar!":
        # 无第三方库解不开，直接放弃，别装作成功
        return None
    text = decode_text(raw)
    if text is None:
        return None
    # ★ 第 47 轮：二进制文件也能「成功」按 UTF-8 解码（控制字符都是合法 UTF-8），
    #   于是垃圾数据会被当成 srt 一路走到保存。这里先看前 2KB 有没有控制字符。
    head2k = text[:2048]
    if sum(1 for ch in head2k if ch < " " and ch not in "\r\n\t") > 2:
        return None
    head = text.lstrip()[:64]
    ext = "ass" if head.startswith("[Script Info]") or "[V4+ Styles]" in text[:2000] else "srt"
    return ext, raw


_CUE_SRT = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->")
# ASS/SSA：`Dialogue: 0,0:00:01.00,0:00:05.00,Default,...`（Layer,Start,End,Style,...）
_CUE_ASS = re.compile(r"^Dialogue:[^,]*,\s*(\d+):(\d{1,2}):(\d{1,2})[.,](\d{1,3})", re.M)


def _cue_sec(m: re.Match) -> float:
    return (int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
            + int(m.group(4).ljust(3, "0")) / 1000)


def cue_times(text: str) -> list[float]:
    """取每条字幕的起始秒（SRT 的 `-->` 或 ASS 的 `Dialogue:`）。

    ★ ASS 的时间轴根本没有 `-->`。以前只认 SRT 写法，于是**所有 .ass 字幕**
      都被判成「解析不到任何时间轴，已丢弃」—— 而 ASS 正是中文字幕里最常见的
      格式，且每丢一次都已经扣掉一次站方下载额度。
    """
    out = [_cue_sec(m) for m in _CUE_SRT.finditer(text)]
    if out:
        return out
    return [_cue_sec(m) for m in _CUE_ASS.finditer(text)]


_ASS_OVERRIDE = re.compile(r"\{[^}]*\}")


def _text_body(text: str) -> str:
    """只留「人在看的字」：ASS 取 Dialogue 的 Text 列，再删掉句中大括号包着的样式覆盖。

    ★ 第 50 轮：ASS 的 [Script Info] / [V4+ Styles] 整段是英文，Style 那行又是一长串
      &H00FFFFFF 参数，它们全都被算进分母 —— 一份正常的繁中 ASS 实测只有 0.30，
      对白再少一点就跌破 0.25 的阈值，被判成「不是中文字幕」丢掉，而额度已经扣过了。
    """
    if "[Events]" in text:
        keep = []
        for line in text.splitlines():
            if not line.startswith("Dialogue:"):
                continue
            cols = line.split(",", 9)
            if len(cols) == 10:
                keep.append(cols[9])
        if keep:
            text = "\n".join(keep)
    return _ASS_OVERRIDE.sub("", text)


def zh_char_ratio(text: str) -> float:
    body = re.sub(r"^\d+$|-->|[\d:,.\-]", "", _text_body(text), flags=re.M)
    body = re.sub(r"\s", "", body)
    if not body:
        return 0.0
    zh = sum(1 for ch in body if "\u4e00" <= ch <= "\u9fff")
    return zh / len(body)


# ---------------------------------------------------------------- 主流程


@dataclass
class Plan:
    item: dict
    path: Path          # 本地路径：写字幕文件用（容器里是 /data/media/...）
    jf_path: str        # Jellyfin 眼里的路径：通知刷新用（/media/...）
    title: str
    year: int | None
    duration: float
    params: dict
    hint: str
    kind: str
    skip: str | None = None
    picked: dict | None = None
    score: float = 0.0
    candidates: list = field(default_factory=list)
    bdmv: bool = False  # BDMV 蓝光：整盘当一部电影，path 是电影目录而非视频文件


def norm_path(p) -> str:
    """路径比较用：统一分隔符、去掉末尾差异、Windows 下大小写不敏感。"""
    return os.path.normcase(os.path.normpath(str(p)))


def bdmv_root(p: Path) -> Path | None:
    """BDMV 蓝光目录：`.../X/BDMV/STREAM/*.m2ts` → 电影目录 `.../X`。

    Jellyfin 把整张蓝光当成**一个** Movie 条目，Path 是电影目录本身（无扩展名），
    而入库记录里是 BDMV/STREAM 下的一堆 .m2ts。要按「一部电影搜一次字幕」，
    必须先把这些 .m2ts 归并回电影目录，再拿它去对 Jellyfin 条目。
    """
    cur = p if p.is_dir() else p.parent
    while True:
        if cur.name.upper() == "BDMV" and (cur / "STREAM").is_dir():
            return cur.parent
        parent = cur.parent
        if parent == cur:
            return None
        cur = parent


def movie_unit(p) -> Path:
    """把一个「可补字幕的单位」归一化：BDMV 的 .m2ts 归并成电影目录，其余原样。"""
    return bdmv_root(Path(p)) or Path(p)


def build_plans(jf: Jellyfin, kinds: set[str], ignore: list[str],
                only: str | None = None, want_paths=None):
    """返回 (待处理计划, 跳过说明, Jellyfin 已索引到的本地路径集合)。

    第三个返回值专供「等新文件被扫到」用：只有路径出现在 Jellyfin 的 items 里，
    才说明它已经被索引、ProviderIds / RunTimeTicks 才是可用的。
    """
    want = {norm_path(movie_unit(x)) for x in want_paths} if want_paths else None
    plans, skipped, seen = [], [], set()

    for item in jf.items():
        jfpath = item.get("Path") or ""
        if not jfpath:
            continue
        p = jf_to_local(jfpath)
        unit = movie_unit(p)
        is_bdmv = (unit / "BDMV").is_dir()
        if not is_bdmv and unit.suffix.lower() not in VIDEO_EXT:
            continue
        key = norm_path(unit)
        if want is not None and key not in want:
            continue
        seen.add(key)

        if only and only.lower() not in unit.name.lower():
            continue
        kind = "movie" if item.get("Type") == "Movie" else "tv"
        if kind not in kinds:
            continue
        if not unit.exists():
            # 路径映射错了会落到这里：Jellyfin 说有这么个文件，本地却看不见。
            # 这种绝不能继续，写不进去还白占一次下载配额。
            skipped.append(f"{unit.name} —— 本地文件不存在（{unit}），检查路径映射")
            continue

        hit = ignored(str(unit), ignore)
        if hit:
            skipped.append(f"{unit.name} —— 命中忽略规则「{hit}」")
            continue
        if sidecar_zh(unit, is_bdmv=is_bdmv):
            skipped.append(f"{unit.name} —— 已有中文字幕外挂")
            continue
        has_emb, _probed, emb_src = check_embedded_zh(unit, item)
        if has_emb:
            src_txt = "本地 ffprobe" if emb_src == "ffprobe" else "Jellyfin"
            skipped.append(f"{unit.name} —— {src_txt} 已识别到中文字幕轨")
            continue

        duration = (item.get("RunTimeTicks") or 0) / 10_000_000
        year = item.get("ProductionYear")
        title = item.get("Name") or unit.stem

        if kind == "movie":
            imdb = (item.get("ProviderIds") or {}).get("Imdb") or ""
            params = {"languages": "zh-cn,zh-tw"}
            if imdb:
                params["imdb_id"] = re.sub(r"^tt", "", imdb)
            else:
                params["query"] = title
                if year:
                    params["year"] = str(year)
        else:
            # ★ 必须先取所属剧集（Series）的 TMDB ID 作为 parent_tmdb_id！
            #   Jellyfin 里 Episode 条目自身的 ProviderIds.Tmdb 是「单集 TMDB ID」
            #   （每集都不同），把它填给 OpenSubtitles 的 parent_tmdb_id 会永远搜出 0 条！
            series_id = item.get("SeriesId") or ""
            series_tmdb = (jf.series_provider_ids(series_id) if series_id else {}).get("Tmdb") or ""
            ep_tmdb = (item.get("ProviderIds") or {}).get("Tmdb") or ""
            season = item.get("ParentIndexNumber")
            episode = item.get("IndexNumber")
            params = {"languages": "zh-cn,zh-tw"}
            if series_tmdb and season is not None and episode is not None:
                params.update(
                    {"parent_tmdb_id": str(series_tmdb), "season_number": str(season), "episode_number": str(episode)}
                )
            elif ep_tmdb:
                params["tmdb_id"] = str(ep_tmdb)
            else:
                skipped.append(f"{p.name} —— 拿不到剧集 TMDB/季集号，无法定位")
                continue

        plans.append(
            Plan(item=item, path=unit, jf_path=jfpath, title=title, year=year,
                 duration=duration, params=params, hint=unit.stem, kind=kind,
                 bdmv=is_bdmv)
        )
    return plans, skipped, seen


def pick(api: Api, plan: Plan, min_ratio: float, prefer_lang: str = "zh-cn") -> None:
    results = api.search(plan.params)
    if not results and "imdb_id" in plan.params:
        # IMDb 没结果时退回片名 + 年份再问一次
        fb = {"languages": plan.params["languages"], "query": plan.title}
        if plan.year:
            fb["year"] = str(plan.year)
        results = api.search(fb)
    if not results:
        plan.skip = f"OpenSubtitles 无结果（查询参数 {json.dumps(plan.params, ensure_ascii=False)}）"
        return

    scored = sorted(
        ((score_candidate(c, plan.hint, plan.year, prefer_lang), c) for c in results
         if (c.get("attributes", {}).get("files") or [])),
        key=lambda x: x[0], reverse=True,
    )
    plan.candidates = [
        {
            "score": round(s, 2),
            "lang": (c.get("attributes") or {}).get("language"),
            "release": (c.get("attributes") or {}).get("release"),
            "file_id": ((c.get("attributes") or {}).get("files") or [{}])[0].get("file_id"),
            "downloads": (c.get("attributes") or {}).get("download_count"),
        }
        for s, c in scored[:3]
    ]
    if not scored:
        plan.skip = "有结果但没有可下载文件"
        return
    plan.score, plan.picked = scored[0]


def install(api: Api, jf: Jellyfin, plan: Plan, min_ratio: float, dry: bool,
            quota: dict | None = None) -> str:
    attr = plan.picked.get("attributes") or {}
    file_id = ((attr.get("files") or [{}])[0]).get("file_id")
    release = attr.get("release") or attr.get("feature_details", {}).get("title")
    if dry:
        return f"计划：{plan.path.name} ← {release}（score {plan.score:.1f}）"

    # ★ 查重必须放在**申请下载链接之前**：download_link 一成功，站方额度就已经
    #   扣掉了。以前是先下载、扣完额度才判 out.exists()，只要 Jellyfin 没把这条
    #   外挂轨认成中文（刚写入未刷新 / Language=und / 容器路径映射失败），
    #   下一轮就会把同一份字幕再下一次，白烧一次配额。
    exist = sidecar_zh(plan.path, is_bdmv=plan.bdmv)
    if exist:
        return f"已有中文字幕 {exist.name}，跳过"

    link = api.download_link(file_id)
    if not link:
        return "申请下载链接失败"
    if quota is not None:
        # 从这一刻起站方额度已经消耗，哪怕后面因为中文占比不足 / 时间轴不匹配
        # 被丢弃，也要计入本地计数（否则本地显示 0/20、站方已耗尽，之后全是 429）
        quota["used"] = True
    raw = api.fetch(link)
    if not raw:
        return "下载文件失败"

    payload = extract_payload(raw)
    if not payload:
        return "字幕内容无法解析（可能是 .rar 或非文本格式）"
    ext, body = payload
    text = decode_text(body)
    if text is None:
        return "字幕编码无法识别"
    ratio = zh_char_ratio(text)
    if ratio < min_ratio:
        return f"下载到的字幕中文占比过低（{ratio:.0%}），判定不是中文字幕，已丢弃"

    times = cue_times(text)
    if not times:
        return "字幕里解析不到任何时间轴，已丢弃"
    # ★ 第 50 轮：以前取 times[-1]（文件里最后一条的起点）。时间轴不是严格递增的
    #   时候（有的转制工具会把片尾那条插在中间），它既不是「字幕止于」，也会让
    #   「比视频长」这条判定误杀一份好字幕 —— 而这时额度已经扣过了。
    end = max(times)
    notes = []
    if plan.duration:
        if end > plan.duration + 120:
            return (
                f"字幕比视频长（字幕止于 {end / 60:.1f} 分，视频 {plan.duration / 60:.1f} 分），"
                "时间轴可能不匹配，已丢弃"
            )
        if end < plan.duration * 0.6:
            notes.append(f"字幕只到 {end / 60:.0f} 分（视频 {plan.duration / 60:.0f} 分），可能不完整")

    if plan.bdmv:
        # BDMV：字幕放电影目录里、用目录名命名（`X/X.zh.srt`），Jellyfin 才认。
        out = plan.path / (plan.path.name + ".zh." + ext)
    else:
        out = plan.path.with_name(plan.path.stem + ".zh." + ext)
    if out.exists() and not _broken_sub(out):
        return "目标字幕已存在，跳过"
    # ★ 第 47 轮：改成「tmp + replace」，并允许覆盖**已经坏掉**的同名文件。
    #   原来直写：中途被杀就留半截，而 `sidecar_zh()` 会把它当成「已有中文字幕」，
    #   于是那条坏字幕永远留着、再也不会被换掉（Jellyfin 里显示一堆乱码或空白）。
    tmp = out.with_name(out.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, out)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        return f"写文件失败：{exc}"

    # 通知时要用 Jellyfin 自己的路径写法（/media/...）以及它认得的条目 ID。
    # 传错路径等于没通知，而目录级通知在这个版本上根本不生效（见 notify_new_file）。
    jf.notify_new_file(local_to_jf(str(out)), item_id=(plan.item or {}).get("Id"))
    extra = ("；" + "；".join(notes)) if notes else ""
    return f"已保存 {out.name} ← {release}（{len(times)} 条，score {plan.score:.1f}）{extra}"


def run(paths=None, *, dry: bool = False, limit: int = 20, delay: float = 1.5,
        min_ratio: float = 0.25, prefer_lang: str = "zh-cn",
        kinds=("movie", "tv"), wait_seconds: float = 0, poll_seconds: float = 15,
        jf_base: str | None = None, jf_token: str | None = None,
        skip_cred_check: bool = False) -> dict:
    """核心流程，可被入库器直接调用。

    paths 为空 → 处理整个媒体库（命令行用法）；
    给了 paths → 只处理这几个本地路径（入库器刚链接完的文件）。
    wait_seconds > 0 时会等 Jellyfin 把这些新文件扫进库，最多等这么久。
    """
    kinds = {str(k) for k in kinds if k}
    # ★ 先判凭据再扫库：没凭据时扫出来的「待处理 1 个」是永远不会完成的假进度，
    #   而且每分钟白扫一遍整个媒体库（拉 Jellyfin 条目 + 读时长）。
    if not skip_cred_check and not has_credentials():
        if not _NO_CRED_LOGGED[0]:
            _NO_CRED_LOGGED[0] = True
            log("没有 OpenSubtitles 凭据，字幕补全整轮跳过"
                "（配好 OS_API_KEY 或 data/.subtitle/conf.json 后重启 finder）")
        return {"ok": 0, "fail": 0, "pending": [], "used": 0, "limit": limit,
                "skipped": "no_credentials", "plans": 0}
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    jf = Jellyfin(jf_base or JF_BASE, jf_token or JF_TOKEN)

    ignore = load_json(IGNORE_FILE, [])
    if isinstance(ignore, dict):
        ignore = ignore.get("patterns") or []

    deadline = time.time() + max(float(wait_seconds), 0.0)
    plans, skipped, seen = [], [], set()
    while True:
        plans, skipped, seen = build_plans(jf, kinds, ignore, None, paths)
        missing = [p for p in (paths or []) if norm_path(movie_unit(p)) not in seen]
        if not missing or time.time() >= deadline:
            break
        log(f"Jellyfin 尚未索引 {len(missing)} 个新文件（{missing[0]}），{poll_seconds:.0f}s 后再看")
        time.sleep(poll_seconds)

    pending = [p for p in (paths or []) if norm_path(movie_unit(p)) not in seen]
    log(f"媒体库扫描完成：待处理 {len(plans)} 个，跳过 {len(skipped)} 个")
    for s in skipped:
        log(f"  跳过 {s}")
    for p in pending:
        log(f"  跳过 {Path(p).name} —— Jellyfin 一直没索引到它")

    result = {"ok": 0, "fail": 0, "pending": pending, "used": 0, "limit": limit}
    if not plans:
        return result

    state = load_json(STATE_FILE, {})
    today = time.strftime("%Y-%m-%d")
    used = state.get("used", 0) if state.get("date") == today else 0
    quota_left = limit - used
    result["used"] = used
    if quota_left <= 0 and not dry:
        # 配额用满时这几个文件本轮就补不上了，必须说清楚补救办法，
        # 否则表现就是「这次入库的片子没字幕，而且再也不动」。
        log(f"今日已下 {used} 个，达到上限 {limit}，本轮跳过 {len(plans)} 个；"
            f"配额次日重置，也可以手动跑 `python tools/subtitle_fetch.py` 补齐"
            f"（它扫全库，已经补上的会自动跳过）")
        return result

    api = Api(load_credentials())
    if not dry:
        api.login()

    todo = plans if dry else plans[:max(quota_left, 0)]
    ok = fail = 0
    for plan in todo:
        q = {"used": False}
        try:
            pick(api, plan, min_ratio, prefer_lang)
            if plan.candidates:
                log(f"{plan.path.name} 候选前三：" + json.dumps(plan.candidates, ensure_ascii=False))
            if plan.skip or not plan.picked:
                log(f"跳过 {plan.path.name} —— {plan.skip or '无合适候选'}")
                fail += 1
                continue
            out = install(api, jf, plan, min_ratio, dry, quota=q)
            log(f"{plan.path.name} —— {out}")
            if out.startswith("已保存"):
                ok += 1
            else:
                fail += 1
        except Exception as exc:  # noqa: BLE001
            # ★ 第 50 轮：这里原来一行兜底都没有。任何一条候选的数据长得怪一点
            #   （年份写成 "N/A"、ratings 写成 "n/a"）、网络中途断一次、目标目录没权限，
            #   整轮就当场抛出 —— 排在这一条后面的片子**这一轮一个都不搜**，用户看到的
            #   只是「字幕没补上」，而且第二天重跑还是同一位置炸。单条出错只该拖累单条。
            fail += 1
            log(f"跳过 {plan.path.name} —— 出错（{type(exc).__name__}: {exc}），不影响其它条目")
        finally:
            # 只要 download_link 成功，站方额度就已经扣了 —— 被丢弃的下载同样要计数，
            # 否则本地「今日已用」永远偏低，站方却已耗尽（之后只剩 429）。
            if not dry and q["used"]:
                used += 1
                save_json(STATE_FILE, {"date": today, "used": used})
            time.sleep(max(delay, 0.5))

    log(f"本轮结束：成功 {ok}，未成功 {fail}，今日已用 {used}/{limit}")
    result.update({"ok": ok, "fail": fail, "used": used})
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="用 OpenSubtitles 给媒体库补中文字幕")
    ap.add_argument("--dry-run", action="store_true", help="只搜索并打印计划，不下载不写文件")
    ap.add_argument("--limit", type=int, default=20, help="今日最多下载几个（默认 20，按天累计）")
    ap.add_argument("--only", default=None, help="只处理文件名包含该关键词的条目")
    ap.add_argument("--kinds", default="movies,tv", help="要处理的类型：movies,tv（默认都处理）")
    ap.add_argument("--delay", type=float, default=1.5, help="每个条目之间的间隔秒数")
    ap.add_argument("--min-ratio", type=float, default=0.25, help="判定为中文字幕的最低汉字占比")
    ap.add_argument("--prefer-lang", default="zh-cn", help="优先语言，默认 zh-cn（简中）；改成 zh-tw 就优先繁中")
    ap.add_argument("--wait", type=float, default=0, help="等 Jellyfin 索引新文件的秒数（0 = 不等）")
    ap.add_argument("--jellyfin", default=None, help="Jellyfin 地址，默认取 JF_URL / JELLYFIN_URL")
    ap.add_argument("--token", default=None, help="Jellyfin API Key，默认取 JF_TOKEN / JELLYFIN_API_KEY")
    args = ap.parse_args()

    kinds = {"movie" if k.strip().startswith("movie") else "tv" for k in args.kinds.split(",") if k.strip()}
    res = run(
        dry=args.dry_run, limit=args.limit, delay=args.delay,
        min_ratio=args.min_ratio, prefer_lang=args.prefer_lang,
        kinds=kinds, wait_seconds=args.wait,
        jf_base=args.jellyfin, jf_token=args.token,
    )
    # ★ 第 50 轮：原来是 `return 0 if not res.get("fail") else 0` —— 恒为 0，
    #   外面（cron / 巡检脚本）永远看不出这一轮到底补上了没有。
    return 1 if res.get("fail") else 0


if __name__ == "__main__":
    sys.exit(main())
