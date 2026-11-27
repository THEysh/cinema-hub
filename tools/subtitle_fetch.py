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
import http.client
import json
import os
import re
import socket
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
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


def jf_to_local(jf_path: str) -> Path:
    """/media/tv/x.mkv → /data/media/tv/x.mkv（容器）或 <data>/media/tv/x.mkv（宿主机）。"""
    p = str(jf_path or "")
    if p == JF_MEDIA_ROOT:
        return MEDIA_ROOT
    if p.startswith(JF_MEDIA_ROOT + "/"):
        return MEDIA_ROOT / p[len(JF_MEDIA_ROOT) + 1:]
    return Path(p)


def local_to_jf(local_path: str) -> str:
    """/data/media/tv/x.zh.srt → /media/tv/x.zh.srt。"""
    p = str(local_path or "")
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
ZH_TAGS = {"zh", "chs", "cht", "chi", "zho", "zh-cn", "zh-tw", "zh-hans", "zh-hant", "sc", "tc"}

# 字幕轨语言是否算「中文」
ZH_LANG_PAT = re.compile(r"^(zh|chi|zho)", re.I)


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
OPENER = urllib.request.build_opener(_FastHTTPSHandler(), urllib.request.ProxyHandler({}))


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
                with OPENER.open(req, timeout=self.timeout) as resp:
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
            with OPENER.open(req, timeout=60) as resp:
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


def sidecar_zh(base: Path) -> Path | None:
    """找同目录下已有的中文字幕外挂文件。

    ★ base 是**视频**路径，而本模块（以及 Jellyfin 规范）写出来的外挂字幕是
      stem 级命名：`A.mkv` → `A.zh.srt`。以前拿 `base.name + ".*"` 去 glob，
      等于找 `A.mkv.*` —— 对自己的产物恒返回 None，「已有中文字幕」永远检测
      不到，每轮都要重新搜一遍再下一次；发布名里常见的 `[` `]` 还会被 glob
      当元字符处理，直接匹配失败。改成 stem 级 + glob.escape。
    """
    stem = base.stem
    if not stem:
        return None
    for f in base.parent.glob(_glob.escape(stem) + ".*"):
        if f.suffix.lower() not in SUB_EXT:
            continue
        parts = f.name[len(stem) + 1: -len(f.suffix)].split(".")
        if any(p.lower() in ZH_TAGS or ZH_LANG_PAT.match(p) for p in parts):
            if _broken_sub(f):
                # 残缺的那份不算「已经有字幕」：否则再也不会重新下载（第 47 轮）
                log(f"已有一份残缺的中文字幕，当作没有：{f.name}")
                continue
            return f
    return None


def embedded_zh(item: dict) -> bool:
    """Jellyfin 实际识别到的字幕轨里有没有中文。"""
    sources = item.get("MediaSources") or []
    if not sources and item.get("MediaStreams"):
        sources = [{"MediaStreams": item["MediaStreams"]}]
    for src in sources:
        for stream in src.get("MediaStreams") or []:
            if stream.get("Type") != "Subtitle":
                continue
            lang = (stream.get("Language") or "").strip()
            if ZH_LANG_PAT.match(lang):
                return True
    return False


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


def norm_path(p) -> str:
    """路径比较用：统一分隔符、去掉末尾差异、Windows 下大小写不敏感。"""
    return os.path.normcase(os.path.normpath(str(p)))


def build_plans(jf: Jellyfin, kinds: set[str], ignore: list[str],
                only: str | None = None, want_paths=None):
    """返回 (待处理计划, 跳过说明, Jellyfin 已索引到的本地路径集合)。

    第三个返回值专供「等新文件被扫到」用：只有路径出现在 Jellyfin 的 items 里，
    才说明它已经被索引、ProviderIds / RunTimeTicks 才是可用的。
    """
    want = {norm_path(x) for x in want_paths} if want_paths else None
    plans, skipped, seen = [], [], set()

    for item in jf.items():
        jfpath = item.get("Path") or ""
        if not jfpath:
            continue
        p = jf_to_local(jfpath)
        if p.suffix.lower() not in VIDEO_EXT:
            continue
        key = norm_path(p)
        if want is not None and key not in want:
            continue
        seen.add(key)

        if only and only.lower() not in p.name.lower():
            continue
        kind = "movie" if item.get("Type") == "Movie" else "tv"
        if kind not in kinds:
            continue
        if not p.exists():
            # 路径映射错了会落到这里：Jellyfin 说有这么个文件，本地却看不见。
            # 这种绝不能继续，写不进去还白占一次下载配额。
            skipped.append(f"{p.name} —— 本地文件不存在（{p}），检查路径映射")
            continue

        hit = ignored(str(p), ignore)
        if hit:
            skipped.append(f"{p.name} —— 命中忽略规则「{hit}」")
            continue
        if sidecar_zh(p):
            skipped.append(f"{p.name} —— 已有中文字幕外挂")
            continue
        if embedded_zh(item):
            skipped.append(f"{p.name} —— Jellyfin 已识别到中文字幕轨")
            continue

        duration = (item.get("RunTimeTicks") or 0) / 10_000_000
        year = item.get("ProductionYear")
        title = item.get("Name") or p.stem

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
            # 剧集条目自己就带 ProviderIds.Tmdb（指向剧集本身），优先用它；
            # 只有它缺的时候才回头查 Series 条目。
            ids = item.get("ProviderIds") or {}
            tmdb = ids.get("Tmdb") or ""
            if not tmdb:
                series_id = item.get("SeriesId") or ""
                tmdb = (jf.series_provider_ids(series_id) if series_id else {}).get("Tmdb") or ""
            season = item.get("ParentIndexNumber")
            episode = item.get("IndexNumber")
            params = {"languages": "zh-cn,zh-tw"}
            if tmdb and season is not None and episode is not None:
                params.update(
                    {"parent_tmdb_id": str(tmdb), "season_number": str(season), "episode_number": str(episode)}
                )
            else:
                skipped.append(f"{p.name} —— 拿不到剧集 TMDB/季集号，无法定位")
                continue

        plans.append(
            Plan(item=item, path=p, jf_path=jfpath, title=title, year=year,
                 duration=duration, params=params, hint=p.stem, kind=kind)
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
    exist = sidecar_zh(plan.path)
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
        missing = [p for p in (paths or []) if norm_path(p) not in seen]
        if not missing or time.time() >= deadline:
            break
        log(f"Jellyfin 尚未索引 {len(missing)} 个新文件（{missing[0]}），{poll_seconds:.0f}s 后再看")
        time.sleep(poll_seconds)

    pending = [p for p in (paths or []) if norm_path(p) not in seen]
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
