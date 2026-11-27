# -*- coding: utf-8 -*-
"""streamerlib.core —— 常量、日志、静态资源加载、格式化小工具 —— 谁都可以 import 它，它不 import 别人。

由 tools/streamer.py 拆出（P3）。只搬家，逻辑一字未改；
对外契约仍是 streamer 这个模块（薄壳 re-export）。
"""

import collections
import base64
import hashlib
import html
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import uuid
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer



QB_URL = (os.environ.get("QB_URL") or "http://qbittorrent:8080").rstrip("/")


QB_USER = os.environ.get("QB_USER") or "admin"


QB_PASS = os.environ.get("QB_PASS") or ""   # 不给默认口令：配错要报错，不要半死


PORT = int(os.environ.get("PORT") or 8900)


WAIT_MAX = float(os.environ.get("WAIT_MAX") or 45)     # 等一个还没下的分片最多等多久


CHUNK = int(os.environ.get("CHUNK") or 524288)         # 每次 pread 的块大小


STATE_TTL = float(os.environ.get("STATE_TTL") or 0.8)  # pieceStates 缓存时间


FOLLOW_SEC = float(os.environ.get("FOLLOW_SEC") or 5)  # 多久查一次「文件搬没搬」


IDLE_SEC = float(os.environ.get("IDLE_SEC") or 1800)   # 会话空闲多久回收 fd


SUB_KEEP_DAYS = float(os.environ.get("SUB_KEEP_DAYS") or 14)


FFMPEG = os.environ.get("FFMPEG") or "ffmpeg"


FFPROBE = os.environ.get("FFPROBE") or "ffprobe"


SUBDIR = os.environ.get("SUBDIR") or "/tmp/subs"      # 字幕缓存目录


RANGE_LOG = os.environ.get("RANGE_LOG") == "1"        # 排查 Range 请求时打开


DEAD_STATES = {"pausedDL", "stoppedDL", "queuedDL", "error", "missingFiles", "checkingDL"}


MEDIA_EXT = {".mp4", ".m4v", ".mkv", ".m2ts", ".mts", ".ts", ".avi", ".wmv",
             ".mov", ".webm", ".flv", ".mpg", ".mpeg", ".rmvb", ".divx"}


COPY_V = {"h264", "hevc", "av1", "vp9", "vp8"}


ZH_LANGS = {"zh", "chi", "zho", "cmn", "chs", "cht", "zh-cn", "zh-tw", "zh-hk", "cn", "sc", "tc"}


def pick_audio(auds):
    """挑一条最像「用户想听的那条」音轨，返回音频内序号（即 -map 0:a:N 的 N）。

    为什么不能直接取第 0 条：4K 原盘普遍带双音轨（原声 + 国语/粤语），
    还有些压制把导演评论音轨放在第一条。硬取 0:a:0 的结果就是「有声音但说外语」，
    比没声音更难判断。优先级：默认轨 > 中文 > 非评论轨。
    """
    if not auds:
        return 0

    def score(x):
        s = 0
        if x.get("default"):
            s += 10
        if (x.get("lang") or "") in ZH_LANGS:
            s += 6
        ttl = (x.get("title") or "").lower()
        if "commentary" in ttl or "评论" in ttl or "解说" in ttl:
            s -= 30
        return s

    return max(auds, key=score)["ai"]


def log(msg):
    sys.stdout.write("[streamer] %s\n" % msg)
    sys.stdout.flush()


def sweep_subs(active=None):
    """清掉过期的字幕缓存（只删 mtime 超过 SUB_KEEP_DAYS 的）。

    playable.json 是探测结果，跨重启复用，单独留着。分片目录是
    `hash-idx-sN-cK.d`（PGS 解帧），一起删 —— 它们由同一个 mtime 语义管理。

    ★ `active` = 正在播的 `(hash, idx)` 集合，这些集的缓存**一律不动**。
      旧版只靠「边写边刷 mtime」防误删，只对**正在抽取**的段成立：整片缓存
      （`h16-idx-sN.vtt`，后台补全或老布局留下的）和已经解完的 PGS 目录都只有
      很旧的 mtime，看着片子正好跨过整点清理，就会把它们一起删掉 —— 之后每一段
      都要重新抽（单线程，1.5 秒起），表现是「字幕突然空了、几秒后才回来」。
      （长期测试第 47 轮，2026-11-21 实测：20 天前的缓存 + 会话在播 → 全被删。）
    """
    cutoff = time.time() - SUB_KEEP_DAYS * 86400
    prefixes = []
    for a in (active or ()):
        try:
            h, idx = a[0], a[1]
        except (TypeError, IndexError):
            continue
        prefixes.append("%s-%d-" % (str(h)[:16], int(idx)))
    files = dirs = kept = 0
    try:
        entries = list(os.scandir(SUBDIR))
    except OSError:
        return
    for e in entries:
        try:
            if e.name == "playable.json":
                continue
            if prefixes and any(e.name.startswith(p) for p in prefixes):
                kept += 1
                continue
            st = e.stat()
            if st.st_mtime >= cutoff:
                continue
            if e.is_dir():
                for sub in os.scandir(e.path):
                    try:
                        os.remove(sub.path)
                    except OSError:
                        pass
                os.rmdir(e.path)
                dirs += 1
            else:
                os.remove(e.path)
                files += 1
        except OSError:
            continue
    if files or dirs:
        log("字幕缓存清理：删除 %d 个过期文件 / %d 个解帧目录（超过 %.0f 天；"
            "正在播的 %d 项跳过）" % (files, dirs, SUB_KEEP_DAYS, kept))


def _esc(s):
    """HTML 转义。

    ★ BT 文件名是**外部不可信输入** —— 谁都能造一个名字里带 `<img onerror=...>`
      或单引号的种子，而 play_page 把它原样拼进 <title>/<h1>/属性值里，等于
      存储型 XSS。这个页面上还有 `/prio/<hash>/<idx>` 这种「改 qB 下载优先级」
      的 GET 接口，一段脚本就能直接触发。列表页的 JS 走了 esc()，服务端这侧漏了。
    """
    return html.escape("" if s is None else str(s), quote=True)


def human(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return "%.1f%s" % (n, u)
        n /= 1024.0
    return "%.1fTB" % n


def ctype_of(name):
    ext = os.path.splitext(name)[1].lower()
    return {
        ".mp4": "video/mp4", ".m4v": "video/mp4", ".mkv": "video/x-matroska",
        ".ts": "video/mp2t", ".m2ts": "video/mp2t", ".avi": "video/x-msvideo",
        ".mov": "video/quicktime", ".webm": "video/webm", ".flv": "video/x-flv",
        ".mp3": "audio/mpeg", ".flac": "audio/flac", ".m4a": "audio/mp4",
        ".srt": "text/plain; charset=utf-8", ".ass": "text/plain; charset=utf-8",
        ".vtt": "text/vtt; charset=utf-8", ".ssa": "text/plain; charset=utf-8",
        ".nfo": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8",
        # 图片：种子里挑文件时的「预览」走 /s/<hash>/<idx>，
        # 缺了这几行浏览器会把图当 application/octet-stream 直接不渲染。
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
        ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
        ".avif": "image/avif",
    }.get(ext, "application/octet-stream")


# ★ P3 拆包后本文件在 streamerlib/ 里，静态资源和入口脚本都在上一层。
_TOOLS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ENTRY_FILE = os.path.join(_TOOLS_DIR, "streamer.py")   # 薄壳，版本戳要算它
_PKG_FILES = []          # streamerlib/*.py，改任何模块都该刷新版本戳


def _pkg_files():
    """streamerlib 下所有 .py（懒枚举一次，避免每次 code_ver 都 listdir）。"""
    if not _PKG_FILES:
        here = os.path.dirname(os.path.abspath(__file__))
        try:
            for fn in sorted(os.listdir(here)):
                if fn.endswith(".py"):
                    _PKG_FILES.append(os.path.join(here, fn))
        except OSError:
            pass
    return _PKG_FILES


_STATIC_DIR = os.path.join(_TOOLS_DIR, "static")


def static_dir():
    return _STATIC_DIR


def set_static_dir(path):
    """测试用：把静态目录指到临时目录（_static 立刻跟着变）。"""
    global _STATIC_DIR
    _STATIC_DIR = path
    _STATIC_CACHE.clear()


_STATIC_CACHE = {}


def patch_attr(name, value):
    """测试替身用：把 name 在「所有已加载的 streamer 模块」里一起换掉。

    P3 拆包后同一个名字会被多个模块在 import 时按名字绑定（比如 H 用的 QB 是
    streamerlib.http 自己的那份），只改 streamer.X 只是改薄壳的副本，被测代码看不到。
    返回快照，配合 restore_attr() 还原。
    """
    saved = []
    for mn, mod in list(sys.modules.items()):
        if mn != "streamer" and not mn.startswith("streamerlib"):
            continue
        if hasattr(mod, name):
            saved.append((mod, name, getattr(mod, name)))
            setattr(mod, name, value)
    return saved


def restore_attr(saved):
    for mod, name, old in saved:
        setattr(mod, name, old)


def _static(name):
    path = os.path.join(_STATIC_DIR, name)
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        log("缺少静态文件 %s（页面会缺样式/脚本）" % path)
        return ""
    hit = _STATIC_CACHE.get(name)
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        log("读不出静态文件 %s：%r" % (path, exc))
        return ""
    _STATIC_CACHE[name] = (stamp, text)
    return text


CSS = _static("player.css")


JS_CAPS = _static("caps.js")


JS_LIST = JS_CAPS + _static("list.js")


JS_PLAY = _static("player.js")


def code_ver():
    newest = 0.0
    for path in ([_ENTRY_FILE] + _pkg_files()
                 + [os.path.join(_STATIC_DIR, n)
                    for n in ("player.css", "caps.js", "list.js", "player.js")]):
        try:
            newest = max(newest, os.path.getmtime(path))
        except OSError:
            pass
    if not newest:
        return "?"
    return time.strftime("%m%d-%H%M%S", time.localtime(newest))


CODE_VER = code_ver()


PLAYER_SRC = CSS + JS_CAPS + JS_LIST + JS_PLAY


FEATURES = (
    "meta",        # 本接口
    "range",       # /s/ 支持 Range/206/416
    "remux",       # /b/ 直封通道
    "hls",         # HLS 切片通道
    "hls.resume",  # 会话回收后按存档位置续播（不是从 0 重来）
    "subs.text",   # 文本字幕自绘轨
    "subs.png",    # 位图字幕（overlay 解帧 PNG + 事件清单）
    "prio",        # /prio/ 单文件优先（暂停同种子其它文件）
    "probe",       # 编码探测（/api/probe、/api/head）
    "sessions",    # /api/sessions 会话列表
    "sessions.sid",  # P2：POST /api/sessions 换 sid，/sv/<sid>/… 取流
    "sids",        # /api/sids 会话列表（谁在看哪一集）
    "audio",       # P4：多音轨可选（?a=N 或会话里 aai）
    "quality",     # P4：清晰度档位（?q=720 之类，0=原画 copy 直通）
    "resume",      # P4：续播记忆（/api/resume，落盘、跨设备）
    "next",        # P4：连播（/api/next 拿同包下一个媒体文件）
)


_FAV_SVG = ("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'>"
            "<rect width='64' height='64' rx='14' fill='#151b26'/>"
            "<path d='M26 13 L48 26 L26 39 Z' fill='#ff7b1c'/>"
            "<rect x='14' y='48' width='36' height='5' rx='2.5' fill='#30363d'/>"
            "<rect x='14' y='48' width='22' height='5' rx='2.5' fill='#3fb950'/>"
            "</svg>")


FAVICON = "data:image/svg+xml;base64," + base64.b64encode(_FAV_SVG.encode()).decode()
