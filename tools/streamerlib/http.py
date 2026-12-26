# -*- coding: utf-8 -*-
"""streamerlib.http —— HTTP：路由与响应（class H）—— 唯一 import 其他所有模块的地方。

由 tools/streamer.py 拆出（P3）。只搬家，逻辑一字未改；
对外契约仍是 streamer 这个模块（薄壳 re-export）。
"""

import json
import os
import re
import select
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler

from streamerlib.core import (
    CHUNK, CODE_VER, DEAD_STATES, FEATURES, FFMPEG, MEDIA_EXT, RANGE_LOG, SUBDIR,
    WAIT_MAX, _FAV_SVG, ctype_of, human, log,
)
from streamerlib.sources import (
    QB, SESSIONS, SESS_LOCK, STATES, head_contiguous, media_files, next_media, parse_range,
    pick_main, qb_files, session, wait_ready,
)
from streamerlib.probes import PLAYABLE, PROBES
from streamerlib.subs import (
    SUB_LEAD, SUB_SEG, bmp_manifest, is_bitmap_sub, queue_seg, read_part,
    seg_dir, seg_fail_n,
    seg_path, shift_vtt, sub_path,
)
from streamerlib.hls import (
    QUALITY, SOURCE_TC, B_LIVE, B_LOCK, B_MAX, HLS_EVICT_IDLE, HLS_IDLE, HLS_LOCK, HLS_MAX,
    HLS_PER_EP, can_vcopy,
    HLS_SESS, _hls_kill, _hls_pref,
    _hls_sess, audio_of, enc_args, hls_pos_get, hls_pos_touch, hls_resume_pos, hls_start,
    quality_of, resume_all, resume_get, resume_set, rewrite_playlist, seg_offset,
    seg_verdict, sid_create, sid_drop, sid_list, sid_touch, sid_urls, src_url,
)
from streamerlib.page import play_page
from streamerlib.tier import adult_allowed_for_handler, is_adult_torrent


_HEX40 = re.compile(r"^[0-9a-f]{40}$")

# /b/ 起播前等第一块数据的上限（秒）。等不到就回 503 说人话，而不是
# 「200 + 0 字节」让浏览器自己猜。ffmpeg 正常情况下 1~2 秒就吐出 fMP4 头。
REMUX_FIRST_WAIT = float(os.environ.get("REMUX_FIRST_WAIT") or "8")

# 成人目录视频帧缩略图提取：限制并发度防止机械盘磁头互抢
_THUMB_SEM = threading.Semaphore(2)
_THUMB_VIDEO_EXTS = {
    ".mp4", ".mkv", ".avi", ".wmv", ".mov", ".m4v", ".flv", ".webm",
    ".ts", ".m2ts", ".rmvb", ".rm", ".mpg", ".mpeg", ".3gp", ".vob",
    ".f4v", ".asf", ".ogv",
}


def _thumb_path_allowed(raw_path):
    """只允许对 /data/media/adult 或 /data/d*/media/adult 下的视频文件截帧。"""
    p = (raw_path or "").strip()
    if not p or "\x00" in p:
        return ""
    try:
        real = os.path.realpath(p)
    except (ValueError, OSError):
        return ""
    parts = real.replace("\\", "/").split("/")
    # 容器内允许 /data/media/adult/... 或 /data/d2/media/adult/...
    ok_root = (
        (len(parts) >= 5 and parts[1] == "data" and parts[2] == "media" and parts[3] == "adult")
        or (len(parts) >= 6 and parts[1] == "data" and re.match(r"^d\d+$", parts[2])
            and parts[3] == "media" and parts[4] == "adult")
    )
    if not ok_root:
        return ""
    ext = os.path.splitext(real)[1].lower()
    if ext not in _THUMB_VIDEO_EXTS or not os.path.isfile(real):
        return ""
    return real


def _extract_video_thumb(real_path, width=480):
    """用 ffmpeg 快速提取视频代表帧 JPEG（先跳 15s 避开黑场，短视频自动回退 1s/0s）。"""
    w = max(160, min(960, int(width or 480)))
    attempts = [
        (["-ss", "15", "-i", real_path, "-vf", f"thumbnail=n=16,scale={w}:-2",
          "-frames:v", "1", "-q:v", "4", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"], 12),
        (["-ss", "1", "-i", real_path, "-vf", f"scale={w}:-2",
          "-frames:v", "1", "-q:v", "4", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"], 10),
        (["-i", real_path, "-vf", f"scale={w}:-2",
          "-frames:v", "1", "-q:v", "4", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"], 10),
    ]
    with _THUMB_SEM:
        for args, timeout_sec in attempts:
            cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin"] + args
            try:
                proc = subprocess.run(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout_sec,
                    check=False,
                )
                out = proc.stdout or b""
                if proc.returncode == 0 and len(out) > 512 and out[:2] == b"\xff\xd8":
                    return out
            except subprocess.TimeoutExpired:
                continue
            except OSError:
                return b""
    return b""


def _idx_arg(q, name="index", default=0):
    """query 里的序号：非整数或负数一律回 None（调用方转 400，别抛 500）。"""
    raw = (q.get(name) or [""])[0]
    if raw == "":
        return default
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "finder-streamer/1.0"

    def handle(self):
        """同 finder：客户端在请求行之前就断开时不要打整段堆栈（第 49 轮）。"""
        try:
            BaseHTTPRequestHandler.handle(self)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            self.close_connection = True
        except OSError:
            self.close_connection = True
    # ★ 空转的 keep-alive 连接必须有人收（2026-11-21 长期测试第 45 轮）：
    #   HTTP/1.1 默认长连接，浏览器/手机各留 6 条；客户端不主动关（Wi-Fi 切流量、
    #   手机睡下去、进程被杀）时，这条连接就永久占一个线程 + 一个 fd。
    #   实测 40 条空闲连接把线程从 5 顶到 45 且 25 秒后仍是 45（finder 那边有
    #   REQ_TIMEOUT=20 早就回落了），只有客户端自己关才归零。
    #   StreamRequestHandler 会把 self.timeout 设到 socket 上，读超时后
    #   handle_one_request 直接 close_connection —— 20 秒后自动收摊。
    #   注意：这只影响**空闲读**；正在写的分片/播放不会因为 20 秒没进展被砍
    #   （除非客户端真的一字节都不收，那种连接本来就该断）。
    timeout = int(os.environ.get("STREAM_REQ_TIMEOUT") or "20")

    def log_message(self, fmt, *args):                       # 关掉默认逐请求日志
        pass

    def log_error(self, fmt, *args):
        """连默认的错误日志也关掉。

        ★ 空闲 keep-alive 被 `timeout` 收掉时，`handle_one_request` 会
          `log_error("Request timed out: ...")`；客户端已经走了的情况下还会
          附带一串 `ConnectionAbortedError` 栈。那是**正常收摊**，不是故障——
          每天几十条这种栈只会让人对日志麻木（长期测试第 45 轮）。
        """
        pass

    # ---- 工具
    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _adult_blocked_hash(self, h):
        """L1 纯净模式下拦截成人种子（三重判定：台账 + 路径/分类 + 番号特征）。"""
        if adult_allowed_for_handler(self):
            return False
        hl = str(h or "").strip().lower()
        if not hl:
            return False
        if is_adult_torrent(hl):
            return True
        try:
            t = QB.torrent(hl)
            if isinstance(t, dict):
                return is_adult_torrent(
                    hl,
                    name=t.get("name") or "",
                    save_path=t.get("save_path") or "",
                    category=t.get("category") or "",
                )
        except Exception:                                   # noqa: BLE001
            pass
        return False

    # ---- 入口
    def do_OPTIONS(self):
        self._send(204, b"", extra={"Access-Control-Allow-Headers": "Range",
                                    "Access-Control-Expose-Headers": "Content-Range,Content-Length"})

    def do_HEAD(self):
        self.route(head=True)

    def do_GET(self):
        self.route(head=False)

    def _body_json(self, limit=64 << 10):
        """读 POST 的 JSON body（小接口专用，超限直接当空）。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > limit:
            return {}
        try:
            raw = self.rfile.read(n)
        except (ConnectionError, OSError):
            # 客户端半截就跑（第 44 轮）：读不到就当空 body，别让异常冲出 handler。
            self.close_connection = True
            return {}
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return {}

    def do_POST(self):
        p = urllib.parse.urlparse(self.path).path
        try:
            if p == "/api/sessions":
                d = self._body_json()
                if self._adult_blocked_hash(d.get("hash")):
                    return self._json({"ok": False, "error": "当前处于纯净模式，无法访问成人资源"}, 403)
                return self.sid_create_api(d)
            if p == "/api/sequential":
                d = self._body_json()
                h = str(d.get("hash") or "").strip().lower()
                if not _HEX40.match(h):
                    return self._json({"ok": False, "error": "hash 必须是 40 位十六进制"}, 400)
                if self._adult_blocked_hash(h):
                    return self._json({"ok": False, "error": "当前处于纯净模式"}, 403)
                enable = bool(d.get("enable", True))
                t = QB.torrent(h)
                if not t:
                    return self._json({"ok": False, "error": "qB 里没有这个种子"}, 404)
                cur_seq = bool(t.get("seq_dl"))
                cur_fl = bool(t.get("f_l_piece_prio"))
                if cur_seq != enable:
                    QB.api("/api/v2/torrents/toggleSequentialDownload",
                           urllib.parse.urlencode({"hashes": h}).encode())
                if cur_fl != enable:
                    QB.api("/api/v2/torrents/toggleFirstLastPiecePrio",
                           urllib.parse.urlencode({"hashes": h}).encode())
                return self._json({"ok": True, "hash": h, "seq_dl": enable, "f_l_piece_prio": enable})
            if p == "/api/resume":
                # 播放器每 10 秒报一次位置（P4）。没登录也能用：这条路径在容器内部，
                # 对外由 finder 的登录态守着。
                d = self._body_json()
                h = str(d.get("hash") or "").strip().lower()
                if not re.match(r"^[0-9a-f]{40}$", h):
                    return self._json({"ok": False, "error": "hash 必须是 40 位十六进制"},
                                      400)
                try:
                    idx = int(d.get("index", d.get("idx", 0)) or 0)
                except (TypeError, ValueError):
                    return self._json({"ok": False, "error": "index 必须是整数"}, 400)
                if idx < 0:
                    return self._json({"ok": False, "error": "index 不能是负数"}, 400)
                t = resume_set(h, idx, d.get("t"), d.get("dur"))
                return self._json({"ok": True, "t": t})
            return self._send(404, "找不到：%s" % p)
        except Exception as exc:                              # noqa: BLE001
            log("请求出错 %s：%r" % (p, exc))
            return self._send(500, "内部错误：%s" % type(exc).__name__)

    def do_DELETE(self):
        p = urllib.parse.urlparse(self.path).path
        try:
            m = re.match(r"^/api/sessions/([0-9a-f]{16})$", p)
            if m:
                return self.sid_delete_api(m.group(1))
            return self._send(404, "找不到：%s" % p)
        except Exception as exc:                              # noqa: BLE001
            log("请求出错 %s：%r" % (p, exc))
            return self._send(500, "内部错误：%s" % type(exc).__name__)

    def route(self, head=False):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        p = u.path
        try:
            if p == "/healthz":
                return self._send(200, "ok")
            if p == "/internal/thumb":
                raw_path = (q.get("path") or [""])[0]
                real_path = _thumb_path_allowed(raw_path)
                if not real_path:
                    return self._send(404, "not found")
                try:
                    w = int((q.get("w") or ["480"])[0])
                except (TypeError, ValueError):
                    w = 480
                jpg = _extract_video_thumb(real_path, width=w)
                if not jpg:
                    return self._send(502, "thumb extract failed")
                return self._send(200, jpg, "image/jpeg",
                                  extra={"Cache-Control": "public, max-age=86400"})
            if p == "/api/ver":
                return self._json({"v": CODE_VER})
            if p in ("/api/caps", "/api/meta"):
                # 能力协商（P1）：前端据此决定走哪条通道、要不要用某条字幕通道，
                # 而不是硬编码「iOS 走 hls、其它走 /b」。以后加 dash / 预览 / 码率
                # 档位，只在这里多一个 feature，前端自动认得。
                # ★ 对外（经 finder 反代）只认 /api/caps：finder 自己也有 /api/meta
                #   （按片名查 tracker 元数据），那条路不能抢。/api/meta 只在本端口
                #   直连时有效，留着是为了老探针脚本。
                return self._json({
                    "ver": CODE_VER,
                    "features": list(FEATURES),
                    "limits": {
                        "maxProcs": B_MAX,
                        "maxHls": HLS_MAX,
                        "hlsEvictIdle": HLS_EVICT_IDLE,
                        "maxHlsPerEpisode": HLS_PER_EP,
                        "hlsIdle": HLS_IDLE,
                        "waitMax": WAIT_MAX,
                        "chunk": CHUNK,
                    },
                    "subs": {"seg": SUB_SEG, "lead": SUB_LEAD},
                    "modes": ["hls", "remux"],
                    # 清晰度档位：h=0 就是原画（copy 直通，不转码）
                    "qualities": [{"id": k, "h": v} for k, v in QUALITY],
                })
            if p == "/api/resume":
                # 续播记忆（P4）：GET 查「这一集上次看到哪」。
                h = (q.get("hash") or [""])[0].lower()
                try:
                    idx = int((q.get("index") or ["0"])[0])
                except (TypeError, ValueError):
                    return self._json({"ok": False, "error": "index 必须是整数"}, 400)
                if idx < 0:
                    return self._json({"ok": False, "error": "index 不能是负数"}, 400)
                if not re.match(r"^[0-9a-f]{40}$", h):
                    return self._json({"ok": False, "error": "hash 必须是 40 位十六进制"},
                                      400)
                rec = resume_get(h, idx) or {}
                return self._json({"ok": True, "t": rec.get("t") or 0,
                                   "dur": rec.get("dur") or 0,
                                   "ts": rec.get("ts") or 0})
            if p == "/api/resumes":
                all_r = resume_all()
                if not adult_allowed_for_handler(self) and isinstance(all_r, dict):
                    filtered = {}
                    for k, v in all_r.items():
                        h_part = str(k).split(":", 1)[0]
                        if not self._adult_blocked_hash(h_part):
                            filtered[k] = v
                    return self._json(filtered)
                return self._json(all_r)
            if p == "/api/next":
                # 连播（P4）：同一个包里按文件名排序的下一个媒体文件。
                h = (q.get("hash") or [""])[0].lower()
                try:
                    idx = int((q.get("index") or ["0"])[0])
                except (TypeError, ValueError):
                    return self._json({"ok": False, "error": "index 必须是整数"}, 400)
                if idx < 0:
                    return self._json({"ok": False, "error": "index 不能是负数"}, 400)
                if not re.match(r"^[0-9a-f]{40}$", h):
                    return self._json({"ok": False, "error": "hash 必须是 40 位十六进制"},
                                      400)
                nxt = next_media(h, idx)
                return self._json({"ok": True, "next": nxt})
            if p == "/api/list":
                return self._json(self.list_torrents())
            if p == "/api/files":
                h = (q.get("hash") or [""])[0]
                if self._adult_blocked_hash(h):
                    return self._json({"ok": False, "error": "当前处于纯净模式，无法访问成人资源"}, 403)
                return self._json(self.file_list(h))
            if p == "/api/sessions":
                return self._json(self.session_list())
            if p == "/api/sids":
                # 会话列表（P2）。/api/sessions 不动：它一直是「打开着文件的读句柄」，
                # 而这里是「谁在看哪一集」。两个概念，别合并。
                return self._json(sid_list())
            if p == "/api/probe":
                h = (q.get("hash") or [""])[0].lower()
                if not _HEX40.match(h):
                    return self._json({"ok": False, "error": "hash 必须是 40 位十六进制"}, 400)
                idx = _idx_arg(q)
                if idx is None:
                    return self._json({"ok": False, "error": "index 必须是非负整数"}, 400)
                return self._json(self.probe_info(h, idx))
            if p == "/api/playable":
                return self._json(self.playable(q))
            if p == "/api/head":
                h = (q.get("hash") or [""])[0].lower()
                if not _HEX40.match(h):
                    return self._json({"ok": False, "error": "hash 必须是 40 位十六进制"}, 400)
                idx = _idx_arg(q)
                if idx is None:
                    return self._json({"ok": False, "error": "index 必须是非负整数"}, 400)
                return self._json(self.head_info(h, idx))
            m = re.match(r"^/b/([0-9a-fA-F]{40})/(\d+)$", p)
            if m:
                if self._adult_blocked_hash(m.group(1)):
                    return self._send(403, "当前处于纯净模式，无法访问成人资源")
                return self.remux(m.group(1).lower(), int(m.group(2)), q)
            m = re.match(r"^/hls/([0-9a-fA-F]{40})/(\d+)/(index\.m3u8|seg\d+\.ts)$", p)
            if not m:
                m = re.match(r"^/hls/([0-9a-fA-F]{40})/(\d+)/(init\.mp4|seg\d+\.m4s)$", p)
            if m:
                if self._adult_blocked_hash(m.group(1)):
                    return self._send(403, "当前处于纯净模式，无法访问成人资源")
                return self.hls(m.group(1).lower(), int(m.group(2)), m.group(3), q)
            m = re.match(r"^/sub/([0-9a-fA-F]{40})/(\d+)/([a-z]\d+)$", p)
            if m:
                if self._adult_blocked_hash(m.group(1)):
                    return self._send(403, "当前处于纯净模式，无法访问成人资源")
                try:
                    off = float((q.get("off") or ["0"])[0])
                except ValueError:
                    off = 0.0
                try:
                    seg = max(0, int((q.get("seg") or ["0"])[0]))
                except ValueError:
                    seg = 0
                prio = 1 if (q.get("p") or ["0"])[0] == "1" else 0
                png = (q.get("png") or [""])[0]
                return self.subtitle(m.group(1).lower(), int(m.group(2)), m.group(3),
                                     off, seg, prio, png)
            m = re.match(r"^/s/([0-9a-fA-F]{40})/(\d+)$", p)
            if m:
                if self._adult_blocked_hash(m.group(1)):
                    return self._send(403, "当前处于纯净模式，无法访问成人资源")
                return self.stream(m.group(1).lower(), int(m.group(2)), head)
            # ---- 会话路由（P2）：所有播放请求都能带 sid ----------------
            m = re.match(r"^/sv/([0-9a-f]{16})$", p)
            if m:
                return self.sid_info(m.group(1))
            m = re.match(r"^/sv/([0-9a-f]{16})/(index\.m3u8|init\.mp4|seg\d+\.(?:ts|m4s))$", p)
            if m:
                s = sid_touch(m.group(1))
                if not s:
                    return self._send(410, "这条会话已过期，重新打开一次播放页就会新建")
                # 起点只影响「新建 HLS 会话」那一下；已有会话会照旧复用，
                # 被回收后由 hls_resume_pos 从存档位置续播。
                # 音轨/清晰度记在会话上（换轨 = 同一条会话换轨重起）。
                _extra = {"t": [str(s["start"])], "tc": ["1" if s["tc"] else "0"]}
                if s.get("aai") is not None:
                    _extra["a"] = [str(s["aai"])]
                if s.get("q"):
                    _extra["q"] = [str(s["q"])]
                return self.hls(s["hash"], s["idx"], m.group(2), dict(q, **_extra),
                                base="/sv/%s" % m.group(1))
            m = re.match(r"^/sv/([0-9a-f]{16})/b$", p)
            if m:
                s = sid_touch(m.group(1))
                if not s:
                    return self._send(410, "这条会话已过期，重新打开一次播放页就会新建")
                return self.remux(s["hash"], s["idx"], q)
            m = re.match(r"^/sv/([0-9a-f]{16})/sub/([a-z]\d+)$", p)
            if m:
                s = sid_touch(m.group(1))
                if not s:
                    return self._send(410, "这条会话已过期，重新打开一次播放页就会新建")
                try:
                    off = float((q.get("off") or ["0"])[0])
                except ValueError:
                    off = 0.0
                try:
                    seg = max(0, int((q.get("seg") or ["0"])[0]))
                except ValueError:
                    seg = 0
                prio = 1 if (q.get("p") or ["0"])[0] == "1" else 0
                return self.subtitle(s["hash"], s["idx"], m.group(2), off, seg,
                                     prio, (q.get("png") or [""])[0])
            m = re.match(r"^/prio/([0-9a-fA-F]{40})/(\d+)$", p)
            if m:
                return self.set_prio(m.group(1).lower(), int(m.group(2)))
            if p.startswith("/play/"):
                m = re.match(r"^/play/([0-9a-fA-F]{40})/(\d+)$", p)
                if m:
                    if self._adult_blocked_hash(m.group(1)):
                        return self._send(403, "当前处于纯净模式，无法访问成人资源")
                    try:
                        page = play_page(m.group(1).lower(), int(m.group(2)),
                                         self.headers.get("User-Agent") or "")
                    except LookupError as exc:
                        return self._send(404, str(exc))
                    return self._send(200, page, "text/html; charset=utf-8")
                m = re.match(r"^/play/([0-9a-fA-F]{40})/?$", p)
                if m:
                    h = m.group(1).lower()
                    if self._adult_blocked_hash(h):
                        return self._send(403, "当前处于纯净模式，无法访问成人资源")
                    media = media_files(h)
                    target = None
                    if media:
                        biggest = pick_main(media)
                        max_sz = int((biggest or {}).get("size") or 0)
                        if len(media) <= 2 or max_sz <= 0:
                            target = biggest
                        else:
                            # 剧集包优先挑「已有下载进度且体积 >= 最大文件 15%」的第一集，避开 0% 未落盘文件与 sample
                            main_eps = [f for f in media if int(f.get("size") or 0) >= max_sz * 0.15] or media
                            started_eps = [f for f in main_eps if float(f.get("progress") or 0) > 0.01]
                            target = started_eps[0] if started_eps else main_eps[0]
                    if target is not None and target.get("index") is not None:
                        loc = "/play/%s/%d" % (h, int(target["index"]))
                    else:
                        files = qb_files(h)
                        if files and files[0].get("index") is not None:
                            loc = "/play/%s/%d" % (h, int(files[0]["index"]))
                        else:
                            loc = "/#/stream"
                    return self._send(302, b"", "text/plain; charset=utf-8", {"Location": loc})
            if p == "/favicon.ico":
                return self._send(200, _FAV_SVG.encode("utf-8"), "image/svg+xml",
                                  {"Cache-Control": "max-age=604800"})
            # ★ 只给首页兜底，其余不认识的路径回 404。以前一律回首页 HTML：
            #   `/s/zzz/0`、`/hls/<hash>/x` 这种畸形请求会拿到 200 + 一页 HTML，
            #   播放器把 HTML 当分片喂进解码器，表现为「视频全是花屏」，
            #   而且日志里什么都看不出来。
            if p in ("/", "/index.html"):
                return self._send(302, b"", "text/plain; charset=utf-8", {"Location": "/#/stream"})
            return self._send(404, "找不到：%s" % p)
        except LookupError as e:
            return self._send(404, "找不到：%s" % e)
        except FileNotFoundError as e:
            return self._send(410, str(e))
        except Exception as e:                                # noqa: BLE001
            log("请求出错 %s：%r" % (p, e))
            return self._send(500, "内部错误：%r" % (e,))

    # ---- 数据
    def list_torrents(self):
        allow_adult = adult_allowed_for_handler(self)
        out = []
        for flt in ("downloading", "completed"):
            for t in (QB.japi("/api/v2/torrents/info?filter=" + flt) or []):
                h = str(t.get("hash") or "").lower()
                nm = t.get("name") or ""
                sp = t.get("save_path") or ""
                cat = t.get("category") or ""
                adult = is_adult_torrent(h, name=nm, save_path=sp, category=cat)
                if adult and not allow_adult:
                    continue
                out.append({
                    "hash": t["hash"], "name": nm, "progress": t.get("progress"),
                    "state": t.get("state"), "size": t.get("size"),
                    "dlspeed": t.get("dlspeed"), "eta": t.get("eta"),
                    "save_path": sp, "category": cat, "is_adult": adult,
                    "seq_dl": bool(t.get("seq_dl")),
                    "f_l_piece_prio": bool(t.get("f_l_piece_prio")),
                })
        out.sort(key=lambda x: (x["progress"] >= 1, x["name"] or ""))
        return out

    def file_list(self, h):
        # ★ 以前这里不校验：`?hash=../../.env` 直接透给 qB，qB 回 404 变成
        #   HTTPError，最后落到兜底 except 回 500 + `内部错误：<HTTPError 404>`。
        #   现在先卡格式，取不到就按「找不到」回 404。
        if not re.match(r"^[0-9a-fA-F]{40}$", h or ""):
            raise LookupError("种子哈希格式不对")
        try:
            files = QB.files(h)
        except Exception as exc:                            # noqa: BLE001
            raise LookupError("qB 里没有这个种子（%s）" % type(exc).__name__)
        return [{"index": f["index"], "name": f["name"], "size": f["size"],
                 "progress": f.get("progress"), "piece_range": f.get("piece_range")}
                for f in files]

    def session_list(self):
        with SESS_LOCK:
            items = list(SESSIONS.values())
        now = time.time()
        return [{
            "hash": s.h, "index": s.idx, "name": s.name, "path": s.path,
            "size": s.size, "swaps": s.moved, "idle_sec": int(now - s.last_used),
            "qb_content_path": s.cp, "readable": s.fd >= 0,
        } for s in items]

    # ---- 会话（P2）------------------------------------------------------
    def sid_info(self, sid):
        s = sid_touch(sid)
        if not s:
            return self._send(410, "这条会话已过期")
        t = QB.torrent(s["hash"]) or {}
        f = {}
        try:
            files = QB.files(s["hash"])
            if s["idx"] < len(files):
                f = files[s["idx"]]
        except Exception:                                     # noqa: BLE001
            pass
        info = PROBES.peek(s["hash"], s["idx"]) or {}
        pos = hls_pos_get(s["hash"], s["idx"]) or {}
        d = {"ok": True, "session": {
            "sid": s["sid"], "hash": s["hash"], "index": s["idx"], "mode": s["mode"],
            "start": s["start"], "tc": s["tc"], "reqs": s["reqs"],
            "age_sec": int(time.time() - s["created"]),
            "idle_sec": int(time.time() - s["touched"]),
            "name": f.get("name") or "", "size": int(f.get("size") or 0),
            "torrent": t.get("name") or "", "progress": t.get("progress") or 0,
            "vcodec": info.get("v") or "", "height": info.get("h") or 0,
            "pos": (pos or {}).get("pos") or 0,
            # 当前这条会话在放哪条音轨、什么清晰度（0 = 原画）
            "aai": s.get("aai"), "quality": s.get("q") or 0,
            # 上次看到哪（续播记忆，落盘的，跨设备）
            "resume": (resume_get(s.get("hash") or "", int(s.get("idx") or 0))
                       or {}).get("t") or 0,
        }}
        d.update(sid_urls(sid))
        return self._json(d)

    def sid_create_api(self, payload):
        """POST /api/sessions {hash, index|idx, mode, t|start, tc}"""
        h = str(payload.get("hash") or "").strip().lower()
        if not re.match(r"^[0-9a-f]{40}$", h):
            return self._json({"ok": False, "error": "hash 必须是 40 位十六进制"}, 400)
        try:
            idx = int(payload.get("index", payload.get("idx", 0)) or 0)
        except (TypeError, ValueError):
            return self._json({"ok": False, "error": "index 必须是整数"}, 400)
        # ★ 负数会一路走到 files[-3] → IndexError → 500。index 只能是 0..N-1。
        if idx < 0:
            return self._json({"ok": False, "error": "index 不能是负数"}, 400)
        mode = str(payload.get("mode") or "hls").lower()
        if mode not in ("hls", "remux"):
            return self._json({"ok": False, "error": "mode 只能是 hls 或 remux"}, 400)
        try:
            start = max(0.0, float(payload.get("t", payload.get("start", 0)) or 0))
        except (TypeError, ValueError):
            start = 0.0
        tc = str(payload.get("tc") or "").lower() in ("1", "true", "yes", "on")
        try:
            _a = payload.get("a", payload.get("aai"))
            aai = int(_a) if _a not in (None, "") else None
        except (TypeError, ValueError):
            return self._json({"ok": False, "error": "音轨序号必须是整数（0 起）"}, 400)
        aai = audio_of(aai)          # 负数夹到 0（-map 0:a:-1 会让 ffmpeg 直接失败）
        try:
            quality = quality_of(payload.get("q", payload.get("quality")))
        except Exception:                                   # noqa: BLE001
            quality = 0
        t = QB.torrent(h)
        if not t:
            return self._json({"ok": False, "error": "qB 里没有这个种子"}, 404)
        files = QB.files(h)
        if idx >= len(files):
            return self._json({"ok": False, "error": "没有第 %d 个文件" % idx}, 404)
        s = sid_create(h, idx, mode, start, tc,
                       client=str(payload.get("client") or "")[:40],
                       ua=(self.headers.get("User-Agent") or "")[:120],
                       aai=aai, quality=quality)
        d = {"ok": True, "session": {
            "sid": s["sid"], "hash": h, "index": idx, "mode": mode,
            "start": s["start"], "tc": s["tc"], "client": s["client"],
            "name": files[idx].get("name") or "",
            "size": int(files[idx].get("size") or 0),
            "torrent": t.get("name") or "",
            "progress": t.get("progress") or 0,
        }}
        d.update(sid_urls(s["sid"]))
        return self._json(d)

    def sid_delete_api(self, sid):
        gone = sid_drop(sid)
        if not gone:
            return self._json({"ok": False, "error": "没有这条会话"}, 404)
        # 顺手把这一集的 HLS 会话也停掉（否则 ffmpeg 会一直跑到空闲回收）。
        # ★ 必须走 _hls_kill()：这里以前自己写了一版 kill，只发信号不 wait，也不删
        #   /tmp/hls/<key> —— 于是关掉播放页之后：①ffmpeg 变成僵尸（ps 里还在，
        #   `grep -c ffmpeg` 数得上）；②分片目录留在 overlay 里没人收（实测删两条
        #   会话后就剩 2 个僵尸 + 2 个目录）。_hls_kill 是唯一该被复用的收尾路径。
        h, idx = gone["hash"], gone["idx"]
        with HLS_LOCK:
            keys = [k for k in HLS_SESS if k.startswith(_hls_pref(h, idx))]
            for k in keys:
                _hls_kill(k)
        return self._json({"ok": True, "sid": sid, "hls_stopped": len(keys)})


    def set_prio(self, h, idx):
        session(h, idx)                      # 先确保能定位到这个文件，再去动优先级
        files = QB.files(h)
        for f in files:
            QB.file_prio(h, f["index"], 1 if f["index"] == idx else 0)
        return self._json({"ok": True, "only": idx, "total": len(files)})

    def stream(self, h, idx, head):
        t = QB.torrent(h)
        if not t:
            return self._send(404, "qB 里没有这个种子")
        files = QB.files(h)
        if idx >= len(files):
            return self._send(404, "没有第 %d 个文件" % idx)
        f = files[idx]
        size = int(f["size"])
        sess = session(h, idx)
        rng = parse_range(self.headers.get("Range"), size)
        if rng == "416":
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % size)
            self.send_header("Content-Length", "0")
            self.end_headers()
            if RANGE_LOG:
                log("%s/%d Range 超末尾 -> 416（%s）" % (h[:8], idx, self.headers.get("Range")))
            return
        if RANGE_LOG:
            log("%s/%d Range=%s size=%d" % (h[:8], idx, self.headers.get("Range"), size))
        start, end = rng if rng else (0, size - 1)

        if head:
            self.send_response(206 if rng else 200)
            self.send_header("Content-Type", ctype_of(f["name"]))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if rng:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.end_headers()
            return

        if t.get("progress", 0) < 1:
            QB.ensure_seq(t)

        # ffmpeg/ffprobe 打开 TS 时会再发一个「文件末尾最后 250KB」的请求来估算时长
        # （实测 bytes=5678741360-，size=5678991360）。这段如果还没下载，真去等就是
        # 45 秒超时 → 上层只看到 "End of file"、一个包都不出。
        # ★ 判据必须是「这段分片确实没下完」：对已完成的文件不能填 0，
        #   否则 mkv 的 Cues（在尾部）被 0 覆盖，ffmpeg 报 EBML 解析失败。
        # ★ 种子 progress>=1 = 所有选中文件都完整 → 这段必然完整，绝不能因为
        #   pieceStates 一时拿不到（qB 刚重启 / 正在 recheck / 请求超时）就填 0：
        #   那会让**正在播放的完整 mkv/mp4 当场黑屏**，日志里还只剩一行
        #   ffmpeg error，完全看不出跟 qB 有关。
        if ((t.get("progress") or 0) < 1 and size > 8 << 20
                and start > size * 0.9
                and (end - start + 1) <= (4 << 20)):
            st = STATES.get(h)
            need = list(sess.pieces(start, end - start + 1))
            if not st or not all(p < len(st) and st[p] == 2 for p in need):
                return self._send_fill(start, end, size)

        # 先等首块就绪再发头：头一发出去播放器就开始计时，body 迟迟不来会被判超时
        first = min(CHUNK, end - start + 1)
        if not wait_ready(h, sess, start, first, t, WAIT_MAX):
            return self._send(503, self._why_not_ready(t, sess, start, first),
                              extra={"Retry-After": "5"})

        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", ctype_of(f["name"]))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if rng:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

        off, t0, sent = start, time.time(), 0
        while off <= end:
            n = min(CHUNK, end - off + 1)
            if not wait_ready(h, sess, off, n, t, WAIT_MAX):
                log("%s 等分片超时，断开（已发 %s）" % (h[:8], human(sent)))
                return
            b = sess.pread(off, n)
            if not b:
                # 句柄真坏了（不是 rename 那种——rename 不会让 pread 报错）。
                # 重新问 qB 拿位置，从同一个绝对偏移续读；拿不到才断流。
                try:
                    sess.refresh()
                except Exception as e:                       # noqa: BLE001
                    # ★ 这里以前什么都不打：客户端只看到「画面卡住/播放失败」，
                    #   线上完全看不出是盘的问题。盘抖 / 9p 掉线时就是这条路。
                    log("%s/%d 续读失败，断开（偏移 %s）：%r"
                        % (h[:8], idx, human(off), e))
                    return
                b = sess.pread(off, n)
                if not b:
                    log("%s/%d 重定位后仍读不出（偏移 %s，已发 %s）："
                        "盘或挂载读不动，先看 /data 能不能读"
                        % (h[:8], idx, human(off), human(sent)))
                    return
            try:
                self.wfile.write(b)
            except (BrokenPipeError, ConnectionResetError):
                return
            off += len(b)
            sent += len(b)
        log("%s/%d 完成 %s，用时 %.1fs" % (h[:8], idx, human(sent), time.time() - t0))

    # ---- 浏览器可直接播：转封装（视频 copy、音频转 AAC）
    def remux(self, h, idx, q):
        t = QB.torrent(h)
        if not t:
            return self._send(404, "qB 里没有这个种子")
        files = QB.files(h)
        if idx >= len(files):
            return self._send(404, "没有第 %d 个文件" % idx)
        if not shutil.which(FFMPEG):
            return self._send(500, "容器里没有 ffmpeg，浏览器播放不可用（用 VLC 直链）")
        try:
            start = max(0.0, float((q.get("t") or ["0"])[0] or 0))
        except ValueError:
            start = 0.0
        force_tc = (q.get("tc") or ["0"])[0] in ("1", "true", "yes")
        # ★ 关键修复：remux(/b/) 此前完全忽略了 ?q= 和 ?a=！
        #   导致用户在桌面浏览器手动选择「原画转码(-1) / 1080p / 720p」或换音轨时，
        #   服务端仍然原样 -c:v copy 吐出 HEVC/10bit，画面持续黑屏只有声音！
        qual = quality_of((q.get("q") or [""])[0])
        if force_tc and not qual:
            qual = SOURCE_TC
        try:
            _a = (q.get("a") or [""])[0]
            aai_req = audio_of(int(_a)) if _a not in ("", None) else None
        except (TypeError, ValueError):
            aai_req = None
        # 同 hls()：这一集盘上没有数据就别起 ffmpeg（否则黑屏 45 秒后失败）。
        try:
            session(h, idx)
        except (LookupError, FileNotFoundError) as exc:
            return self._send(410, str(exc))
        _nd = self._no_data_msg(h, idx, files, start)
        if _nd:
            return self._send(503, _nd, extra={"Retry-After": "10"})
        # 最多等 3.5 秒拿到编码信息（命中缓存 0ms），避免冷启动盲目 copy 漏加 -tag:v hvc1 或误 copy 10bit H.264
        info = PROBES.get_wait(h, idx, 3.5)
        unknown = info is None
        if unknown:
            # 兜底查持久化可播性缓存，毫秒级拿到 v/pix/w/h
            try:
                _sz = int((files[idx] or {}).get("size") or 0)
                _cached = PLAYABLE.get(h, idx, _sz) if _sz else None
            except Exception:
                _cached = None
            if _cached and _cached.get("v"):
                info = dict(_cached, ok=True)
                unknown = False
            else:
                info = {"ok": False, "unknown": True}
        vc = (info.get("v") or "").lower()
        pix = (info.get("pix") or "").lower()
        vcopy = (can_vcopy(vc, pix) or unknown) and not force_tc and not qual
        if t.get("progress", 0) < 1:
            QB.ensure_seq(t)                   # 顺着下，后面才有的读

        if (t.get("progress") or 0) < 1 and start > 1:
            try:
                _s = session(h, idx)
                _dur = float(info.get("dur") or 0)
                _head = head_contiguous(h, _s)
                if _dur > 0 and _head is not None and _s.size > 0:
                    _off = int(start / _dur * _s.size)
                    if _off > _head:
                        _can = int(_head / float(_s.size) * _dur)
                        return self._send(
                            503,
                            "这一段还没下载完：现在只能连续播到 %d 分 %d 秒，"
                            "qB 正在顺着补，补到这儿就能拖过去。"
                            % (_can // 60, _can % 60),
                            extra={"Retry-After": "10"})
            except Exception as e:                          # noqa: BLE001
                log("预判可播区间失败 %s/%d：%r" % (h[:8], idx, e))

        url = src_url(h, idx, t)
        auds = info.get("auds") or []
        want_aai = int(info.get("aai") or 0) if aai_req is None else int(aai_req)
        if want_aai < 0 or (auds and want_aai >= len(auds)):
            want_aai = int(info.get("aai") or 0)

        cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin"]
        if start > 0:
            cmd += ["-ss", "%.3f" % start]
        cmd += ["-i", url, "-map", "0:v:0", "-map", "0:a:%d?" % want_aai]
        cmd += enc_args(info, vcopy, "mp4", quality=qual)
        cmd += ["-movflags", "frag_keyframe+empty_moov+default_base_moof",
                "-f", "mp4", "pipe:1"]
        log("转封装 %s/%d 起点 %.1fs 视频=%s(%s) 音频=%s 共%d轨(选#%d) 清晰度=%s → %s"
            % (h[:8], idx, start, vc or "?", pix or "?", info.get("a") or "?",
               len(auds) or 1, want_aai,
               "原画转码" if qual == SOURCE_TC else (qual or "原画"),
               "copy" if vcopy else "x264"))

        # ★ 并发上限：/b/ 是「一个播放器一条 ffmpeg」，而 H 盘队列深度只有 1~2，
        #   三四条同时转封装就会互相把对方卡到 0 速（现象是「所有人一起卡」）。
        #   超了直接回 503 + Retry-After：播放器会自己重试，用户看到的是「稍等」，
        #   而不是所有人一起变慢。
        with B_LOCK:
            if B_LIVE["n"] >= B_MAX:
                return self._send(
                    503, "同时播放的流太多（上限 %d 条），关掉一个再试" % B_MAX,
                    extra={"Retry-After": "5"})
            B_LIVE["n"] += 1
        sent = 0
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, bufsize=0)
            # 后台持续排空 stderr（上限 32KB），防止长流 ffmpeg 告警写满 64KB 管道缓冲导致永久死锁
            _err_buf = []
            _err_len = [0]

            def _drain_stderr(pipe):
                try:
                    while True:
                        chunk = pipe.read(4096)
                        if not chunk:
                            break
                        if _err_len[0] < 32768:
                            _err_buf.append(chunk)
                            _err_len[0] += len(chunk)
                except Exception:                          # noqa: BLE001
                    pass
                finally:
                    try:
                        pipe.close()
                    except Exception:                      # noqa: BLE001
                        pass

            _err_t = threading.Thread(target=_drain_stderr, args=(p.stderr,), daemon=True)
            _err_t.start()
            try:
                # ★ 先等第一块数据再发响应头。以前是先 200 再读，ffmpeg 起不来时
                #   浏览器收到的是「200 OK + 0 字节」，页面只会说「播放失败」，
                #   既看不到原因也没法重试 —— 这正是「明明下好了却放不出来」的
                #   一大类。现在起不来就回 503 + 人话。
                first = b""
                deadline = time.time() + REMUX_FIRST_WAIT
                while time.time() < deadline:
                    try:
                        rl, _wl, _xl = select.select([p.stdout], [], [], 0.2)
                    except (OSError, ValueError):
                        break
                    if rl:
                        first = p.stdout.read(65536)
                        if first is None:
                            first = b""
                        break
                    if p.poll() is not None:
                        break
                if not first:
                    err = b""
                    try:
                        if p.poll() is None:
                            p.kill()
                        p.wait(timeout=3)
                        _err_t.join(timeout=1.0)
                        err = b"".join(_err_buf)
                    except Exception:                          # noqa: BLE001
                        err = b"".join(_err_buf)
                    low = err.decode("utf-8", "replace").lower()
                    try:
                        prog = float((files[idx] or {}).get("progress") or 0) * 100
                    except (TypeError, ValueError):
                        prog = 0.0
                    log("转封装没产出数据 %s/%d（起点 %.1fs，文件 %.0f%%）：%s"
                        % (h[:8], idx, start, prog, low.strip().splitlines()[-1:] or ""))
                    if "moov atom not found" in low or "invalid data found" in low:
                        _nm = str((files[idx] or {}).get("name") or "").lower()
                        if _nm.endswith((".mp4", ".mov", ".m4v")):
                            msg = ("这一集现在转不出来（文件已下载 %.0f%%）：MP4 的"
                                   "索引（moov）在文件尾部，还没下到那里。等下全再播。"
                                   % prog)
                        else:
                            msg = ("这一集现在转不出来（文件已下载 %.0f%%）：开头的"
                                   "字节还没下到。等下全（或点「⤒ 优先」）再播。"
                                   % prog)
                    elif "no such file" in low or "could not open" in low:
                        msg = ("这一集的文件这会儿不在磁盘上（已下载 %.0f%%）："
                               "可能正在从临时目录搬过来，等几秒再点。" % prog)
                    else:
                        msg = ("这一集现在转不出来（文件已下载 %.0f%%）："
                               "ffmpeg 没有输出，看 streamer 日志能查到原因。" % prog)
                    return self._send(503, msg, extra={"Retry-After": "5"})
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    self.wfile.write(first)
                    sent += len(first)
                    while True:
                        b = p.stdout.read(65536)
                        if not b:
                            break
                        self.wfile.write(b)
                        sent += len(b)
                except (BrokenPipeError, ConnectionResetError,
                        ConnectionAbortedError, OSError):
                    pass
            finally:
                try:
                    # 同 _hls_kill：ffmpeg 自己退出了就别再 kill（会抛），但 wait 必须走
                    if p.poll() is None:
                        p.kill()
                    p.wait(timeout=5)
                except Exception:                          # noqa: BLE001
                    pass
                for _pipe in (p.stdout, p.stderr):
                    try:
                        if _pipe:
                            _pipe.close()
                    except Exception:                      # noqa: BLE001
                        pass
        finally:
            with B_LOCK:
                B_LIVE["n"] = max(0, B_LIVE["n"] - 1)
        if sent == 0:
            log("转封装没产出数据 %s/%d（起点 %.1fs）" % (h[:8], idx, start))

    # ---- iOS：HLS 通道（playlist + TS 分片）
    # ---- 边下边播的「这一集到底有没有数据」
    def _no_data_msg(self, h, idx, files, start=0.0):
        """返回一句人话（说明为什么现在放不了），None 表示可以照常起流。

        为什么要有它：qB 里没下完的种子，文件表里一大半是 `progress 0`
        （要么用户没勾选、要么还没轮到）。这些文件以前会照常起 ffmpeg，
        ffmpeg 读到的全是 0 字节，20 秒后回 503「还没吐出第一段」——
        用户看到的只是「无法播放」，完全不知道是「没下」还是「坏了」。
        """
        f = files[idx] if idx < len(files) else {}
        try:
            prog = float(f.get("progress") or 0)
        except (TypeError, ValueError):
            prog = 0.0
        if prog >= 0.999:
            return None
        try:
            prio = int(f.get("priority") or 0)
        except (TypeError, ValueError):
            prio = 0
        # 有进度但开头还没到（乱序下载 / 刚 recheck）：给一句「等一会儿」，
        # 具体到第几秒由 remux 那边按连续区判断，这里不重复。
        if prog > 0:
            if start <= 0:
                return None          # 让正常流程去等分片，它有更细的话术
            return None
        if prio == 0:
            return ("这个文件在 qB 里没被勾选下载（优先级 0），盘上没有数据。"
                    "想边下边播，先在 qB 种子详情里把它勾上，"
                    "或者回列表点任务行的「⤒ 优先」。")
        return ("这个文件还没下到（当前 0%）。qB 正在按顺序下，"
                "等它下了开头再点播放就行。")

    @staticmethod
    def _hls_fail_msg(h, idx, files, d, dead):
        """HLS 起不来时到底为什么：读 ffmpeg 日志给一句具体的话。"""
        try:
            prog = float((files[idx] or {}).get("progress") or 0) * 100
        except (TypeError, ValueError):
            prog = 0.0
        tail = ""
        try:
            with open(os.path.join(d, "ffmpeg.log"), "rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - 4000))
                tail = fh.read().decode("utf-8", "replace")
        except OSError:
            pass
        low = tail.lower()
        name = str((files[idx] or {}).get("name") or "")
        is_mp4 = name.lower().endswith((".mp4", ".mov", ".m4v"))
        if not dead:
            return ("这一集 20 秒内没吐出第一段（文件已下载 %.0f%%）："
                    "qB 还没下到这里，补上来就能播。" % prog)
        if "moov atom not found" in low or "invalid data found" in low:
            if is_mp4:
                return ("这一集的文件头读不出来（文件已下载 %.0f%%）：MP4 的索引"
                        "（moov）在文件尾部，还没下到那里。让它下全就能播，"
                        "等着下完再点一次。" % prog)
            return ("这一集的文件头读不出来（文件已下载 %.0f%%）：开头的字节还没"
                    "下到。让它下全（或点「⤒ 优先」）再播。" % prog)
        if ("input/output error" in low or "errno 5" in low
                or "i/o error" in low):
            return ("读这块盘出错（这一集已下载 %.0f%%）：文件是好的，是盘或挂载的"
                    "问题（USB 掉线 / 9p 挂载失联）。先看一眼别的片子能不能播，"
                    "再重启一次 finder 与 streamer 容器。" % prog)
        if "no such file" in low or "could not open" in low:
            return ("这一集的文件这会儿不在磁盘上（已下载 %.0f%%）：可能正在从临时"
                    "目录搬过来，等几秒再点一次。" % prog)
        return ("这一集转不出分片（文件已下载 %.0f%%）：ffmpeg 起不来，"
                "看 streamer 日志能查到具体原因。" % prog)

    def hls(self, h, idx, name, q, base=None):
        t = QB.torrent(h)
        if not t:
            return self._send(404, "qB 里没有这个种子")
        files = QB.files(h)
        if idx >= len(files):
            return self._send(404, "没有第 %d 个文件" % idx)
        if not shutil.which(FFMPEG):
            return self._send(500, "容器里没有 ffmpeg，HLS 不可用")
        try:
            start = max(0.0, float((q.get("t") or ["0"])[0] or 0))
        except ValueError:
            start = 0.0
        tc = (q.get("tc") or ["0"])[0] in ("1", "true", "yes")
        # 音轨（0 起）与清晰度（0=原画）：换轨/换清晰度 = 杀掉这条 ffmpeg 重起，
        # 位置沿用当前 ?t=，所以播放器只要「带上参数 + 重新取 playlist」即可。
        try:
            _a = (q.get("a") or [""])[0]
            aai = int(_a) if _a not in ("", None) else None
        except (TypeError, ValueError):
            aai = None
        aai = audio_of(aai)          # 负数夹到 0，别把 ?a=-1 变成一条起不来的流
        qual = quality_of((q.get("q") or [""])[0])

        if name == "index.m3u8":
            # 先确认这一集盘上真有数据：没下 / 没勾选就秒回一句人话，
            # 不要让用户对着转圈等 20 秒再收到「还没吐出第一段」。
            try:
                session(h, idx)
            except (LookupError, FileNotFoundError) as exc:
                return self._send(410, str(exc))
            _nd = self._no_data_msg(h, idx, files, start)
            if _nd:
                return self._send(503, _nd, extra={"Retry-After": "10"})
            # 「暂停太久、会话被回收」之后的续播：播放器拿的还是最初那个 ?t=，
            # 直接照它建会话就又回到片头。改成从存档的播放位置接着转。
            resume = hls_resume_pos(h, idx, start)
            if resume is not None:
                log("HLS %s/%d 续播：%.1fs → %.1fs" % (h[:8], idx, start, resume))
                d = hls_start(h, idx, resume, tc, orig=start, aai=aai, quality=qual)
            else:
                d = hls_start(h, idx, start, tc, aai=aai, quality=qual)
            if not d:
                # 容量上限拒绝：绝不去踢正在看的人（踢了会互相反复顶掉，画面
                # 每隔几秒黑一次）。给一句人话，让多出来的那个观众自己关一个。
                return self._send(
                    503, "同时播放的流太多（上限 %d 条），关掉一个再试" % HLS_MAX,
                    extra={"Retry-After": "10"})
            pl = os.path.join(d, "index.m3u8")
            body = ""
            # ffmpeg 要等第一个分片落盘才会写出带 #EXTINF 的 playlist。拷贝模式下
            # 分片跟着源 GOP 走（常见 2~6 秒），所以这里最多等 20 秒 —— iOS 侧
            # 首播本来就是「转圈 → 出画面」，等不到位就给一句人话，别让它干等。
            t0 = time.time()
            dead = False
            while time.time() - t0 < 20:
                try:
                    with open(pl, "r", encoding="utf-8", errors="replace") as f:
                        body = f.read()
                except OSError:
                    body = ""
                if "#EXTINF" in body:
                    break
                # ffmpeg 已经退出就不用再等满 20 秒了：绝大多数「放不了」都是
                # 它读不到文件头（MP4 的 moov 在尾部还没下到）后立刻退出。
                _s = _hls_sess(h, idx)
                _p = (_s or {}).get("proc")
                if _p is not None and _p.poll() is not None:
                    dead = True
                    break
                time.sleep(0.2)
            if "#EXTINF" not in body:
                return self._send(503, self._hls_fail_msg(h, idx, files, d, dead),
                                  extra={"Retry-After": "5"})
            # playlist 里只有 seg00000.ts 这样的裸名，必须改写成绝对路径
            body = rewrite_playlist(body, h, idx, base)
            return self._send(200, body, "application/vnd.apple.mpegurl",
                              {"Cache-Control": "no-store"})

        # 分片：可能还没生成（并发播放走到前头了），短暂等一会儿
        sess = _hls_sess(h, idx)
        if not sess:
            # ★ 会话被回收了（暂停 / 切后台超过 HLS_IDLE）。绝不能从 0 重来 ——
            #   那是「暂停一会儿再播，画面跳回片头」的成因，而且新会话从 0 开始
            #   要重新产出到第 N 段，等不到就 404，iOS 直接「无法播放」。
            #   现在：按最后播到的位置重起，回 503 让播放器重取 playlist
            #   （HLS 规范里 503 是可重试，404 是永久失败）。
            rec = hls_pos_get(h, idx) or {}
            pos = max(0.0, float(rec.get("pos") or 0.0) - 2.0)
            restarted = hls_start(h, idx, pos, bool(rec.get("tc")), orig=rec.get("orig"))
            if not restarted:
                return self._send(503, "同时转码的流已达上限，请关闭其他播放后重试", extra={"Retry-After": "5"})
            return self._send(
                503, "这条播放空闲太久，正在从 %.0f 分 %.0f 秒接着转…"
                     % (pos // 60, pos % 60), extra={"Retry-After": "3"})
        d = sess["dir"]
        p = os.path.join(d, name)
        wait_max = 20
        if not os.path.isfile(p):
            try:
                with open(os.path.join(d, "index.m3u8"), encoding="utf-8",
                          errors="replace") as fh:
                    pl = fh.read()
            except OSError:
                pl = ""
            verdict = seg_verdict(pl, name)
            if verdict == "gone":
                # 段号 ≤ 已产出的最大段号却不在 playlist 里 → 名字不对（少补零），
                # 这一段永远不会出现，别拿 20 秒去等它。
                return self._send(404, "没有这个分片：%s" % name)
            if pl:
                wait_max = 8      # 转码还没跟上：等一会儿，但别占线程太久
        t0 = time.time()
        while not os.path.isfile(p):
            if time.time() - t0 > wait_max:
                # 还没生成：用 503 + Retry-After（可重试），不要 404。
                # HLS 客户端把 404 当成「这段永远没有」，会直接报错停播。
                return self._send(503, "这个分片还在生成，稍后重试",
                                  extra={"Retry-After": "3"})
            time.sleep(0.1)
        try:
            with open(p, "rb") as f:
                body = f.read()
        except OSError:
            return self._send(404, "分片读不到")
        # 记下「播到哪了」，供会话被回收后续播用：会话内偏移按 playlist 累加，
        # 拷贝模式的分片长度跟着源 GOP 走，不能按 2 秒一段估。
        try:
            k = int(re.sub(r"^seg|\.(?:ts|m4s)$", "", name)) if name.startswith("seg") else None
        except (ValueError, TypeError):
            k = None
        if k is not None:
            off = seg_offset(d, k)
            if off is not None:
                hls_pos_touch(h, idx, float(sess.get("start") or 0.0) + off)
        # temp_file 保证 rename 原子，isfile 为真时内容一定是完整的
        seg_ctype = "video/mp4" if name.endswith((".mp4", ".m4s")) else "video/mp2t"
        return self._send(200, body, seg_ctype,
                          {"Cache-Control": "no-store"})

    def probe_info(self, h, idx):
        info = dict(PROBES.get(h, idx))
        # 进度条要画出「已下载、能连续播到哪」：超出这段就是空白区，拖过去必然卡住。
        # 换算成秒是因为浏览器只知道秒，不知道字节。
        try:
            sess = session(h, idx)
            head = head_contiguous(h, sess)
            info["size"] = sess.size
            dur = float(info.get("dur") or 0)
            if head is not None and sess.size > 0 and dur > 0:
                info["head_sec"] = round(min(head, sess.size) / float(sess.size) * dur, 1)
        except Exception as e:                              # noqa: BLE001
            log("算可播区间失败 %s/%d：%r" % (h[:8], idx, e))
        files = []
        try:
            p = session(h, idx).path
            d, fn = os.path.dirname(p), os.path.basename(p)
            stem = os.path.splitext(fn)[0].lower()
            for name in os.listdir(d):
                ext = os.path.splitext(name)[1].lower()
                if ext not in (".srt", ".ass", ".ssa", ".vtt"):
                    continue          # .sup 是图形字幕，浏览器吃不了，转了也是空白
                files.append({"name": name, "ext": ext,
                              "same": os.path.splitext(name)[0].lower() == stem})
            files.sort(key=lambda x: (not x["same"], x["name"]))
            for n, x in enumerate(files):
                x["key"] = "e%d" % n
        except Exception as e:                              # noqa: BLE001
            log("扫外挂字幕失败：%r" % (e,))
        info["files"] = files
        return info

    def head_info(self, h, idx):
        """拖动前现查「现在能连续播到第几秒」。

        比整个 probe 轻：不跑 ffprobe、不扫外挂字幕，只读内存里的 pieceStates。
        qB 在顺序下载，这个值几秒就能涨一截，前端不能缓存。
        """
        try:
            sess = session(h, idx)
            head = head_contiguous(h, sess)
            dur = self._known_dur(h, idx)
            if head is None or sess.size <= 0 or dur <= 0:
                return {"ok": False, "size": sess.size, "dur": dur}
            return {"ok": True, "size": sess.size, "dur": dur,
                    "head_sec": round(min(head, sess.size) / float(sess.size) * dur, 1)}
        except Exception as e:                              # noqa: BLE001
            return {"ok": False, "err": str(e)}

    @staticmethod
    def _known_dur(h, idx):
        """时长优先从磁盘缓存拿（Playable 里有，永久），其次看内存缓存。

        不走 PROBES.get：那会现场跑一次 ffprobe，拖个进度条等 1~2 秒很像卡死。
        """
        dur = float((PROBES.peek(h, idx) or {}).get("dur") or 0)
        if dur > 0:
            return dur
        try:
            files = qb_files(h)
            f = files[idx] if idx < len(files) else None
            rec = PLAYABLE.get(h, idx, int(f["size"])) if f else None
            if rec and rec.get("dur"):
                return float(rec["dur"])
        except Exception:                                   # noqa: BLE001
            pass
        return 0.0

    def playable(self, q):
        """批量返回「这个文件浏览器能不能直接解码」用的原始信息。

        两种问法：
          /api/playable?hash=h1,h2        每个种子取「最大视频文件」当代表
          /api/playable?items=h1:0,h2:3   指定文件（播放页的文件列表用）

        这里只负责给「是什么编码」；能不能解码由浏览器用 MediaSource.isTypeSupported
        自己判 —— 同一份文件在不同机器上结论不同（HEVC 靠系统扩展 + GPU），
        只有客户端知道答案。
        """
        pairs = []
        raw = (q.get("items") or [""])[0]
        if raw:
            for x in raw.split(",")[:60]:
                a = x.split(":")
                if len(a) == 2 and a[0]:
                    try:
                        pairs.append((a[0].lower(), int(a[1])))
                    except ValueError:
                        continue
        else:
            for h in (q.get("hash") or [""])[0].split(",")[:60]:
                if h.strip():
                    pairs.append((h.strip().lower(), None))

        out = []
        for h, idx in pairs:
            try:
                files = qb_files(h)
            except Exception as e:                          # noqa: BLE001
                log("取文件表失败 %s：%r" % (h[:8], e))
                out.append({"hash": h, "index": idx, "state": "err"})
                continue
            media = [f for f in files
                     if os.path.splitext(f.get("name") or "")[1].lower() in MEDIA_EXT
                     and int(f.get("size") or 0) > 0]
            if idx is not None:
                f = next((x for x in files if x["index"] == idx), None)
            else:
                f = pick_main(media)
            if not f:
                out.append({"hash": h, "index": idx, "state": "none"})
                continue
            size = int(f["size"])
            rec = PLAYABLE.get(h, f["index"], size)
            item = {"hash": h, "index": f["index"], "name": f["name"], "size": size,
                    "ext": os.path.splitext(f["name"])[1].lower(),
                    "progress": f.get("progress"),
                    "nmedia": len(media), "nfiles": len(files)}
            if rec:
                if rec.get("ok"):
                    item["state"] = "ok"
                else:
                    item["state"] = rec.get("err") or "fail"
                for k in ("v", "pix", "w", "h", "a", "ch", "dur"):
                    if rec.get(k) is not None:
                        item[k] = rec[k]
            else:
                item["state"] = "pending"
                PLAYABLE.need(h, f["index"], prio=(idx is not None))
            out.append(item)
        return out

    def subtitle(self, h, idx, key, off=0.0, seg=0, prio=0, png=""):
        """key = e0（外挂第 0 个）/ s0（内嵌第 0 条）。浏览器只认 WebVTT。
        off>0 表示视频是从第 off 秒起播的，字幕时间轴要整体减掉 off。
        seg 是要哪一段（默认 0）；外挂字幕和整片缓存不带段的概念。
        png 非空时返回位图轨的某一帧（文件名已在清单里，直接对号取）。

        响应头：X-Sub-Full:1 表示这是一整份（前端不再分段要）；
        X-Sub-Done:1 表示这一段解完了，0 表示还在解、可以过会儿再来拿更多；
        X-Sub-Bitmap:1 表示内容是位图事件清单（application/json），不是 VTT。"""
        os.makedirs(SUBDIR, exist_ok=True)
        try:
            sess = session(h, idx)
        except Exception as e:                              # noqa: BLE001
            return self._send(410, "文件当前不可读：%s" % e)

        FULL = {"X-Sub-Full": "1", "X-Sub-Done": "1"}
        BMP_SEG = {"X-Sub-Full": "0", "X-Sub-Done": "1", "X-Sub-Bitmap": "1"}
        if key.startswith("e"):
            n = int(key[1:])
            info = self.probe_info(h, idx)
            lst = info.get("files") or []
            if n >= len(lst):
                return self._send(404, "没有这条外挂字幕")
            src = os.path.join(os.path.dirname(sess.path), lst[n]["name"])
            if lst[n]["ext"] == ".vtt":
                with open(src, "r", encoding="utf-8", errors="replace") as f:
                    return self._send(200, shift_vtt(f.read(), off).encode("utf-8"),
                                      "text/vtt; charset=utf-8", FULL)
            out = os.path.join(SUBDIR, "%s-%d-e%d.vtt" % (h[:16], idx, n))
            if not (os.path.isfile(out) and os.path.getsize(out) > 10):
                tmp = out + ".part"
                try:
                    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error",
                                    "-nostdin", "-y", "-i", src,
                                    "-f", "webvtt", tmp], timeout=180)
                    os.replace(tmp, out)
                except Exception as e:                      # noqa: BLE001
                    log("外挂字幕转换失败 %s：%r" % (lst[n]["name"], e))
                    return self._send(500, "字幕转 VTT 失败：%r" % (e,))
            with open(out, "r", encoding="utf-8", errors="replace") as f:
                return self._send(200, shift_vtt(f.read(), off).encode("utf-8"),
                                  "text/vtt; charset=utf-8", FULL)

        # 内嵌：按段抽。整片缓存（老布局 / 后台补完的）命中就直接全给。
        n = int(key[1:])
        whole = sub_path(h, idx, n)
        if os.path.isfile(whole) and os.path.getsize(whole) > 10:
            with open(whole, "r", encoding="utf-8", errors="replace") as f:
                return self._send(200, shift_vtt(f.read(), off).encode("utf-8"),
                                  "text/vtt; charset=utf-8", FULL)

        info = PROBES.peek(h, idx) or {}
        subs = info.get("subs") or []
        if not subs and not png:
            # ★ 还没探过 / 这个文件根本没有字幕轨（第 49 轮）：探一次（结果会缓存），
            #   确认空就直接回「这一集没有字幕」，别回 202 —— 那会让播放器每秒重试，
            #   而单线程 worker 抽完发现没轨就 return（既不写缓存也不记失败），
            #   于是一个没有字幕的文件能被无限重试下去。
            try:
                info = self.probe_info(h, idx) or info
                subs = info.get("subs") or []
            except Exception as exc:                        # noqa: BLE001
                log("字幕：探测失败 %s/%d：%r" % (h[:8], idx, exc))
            if not subs:
                return self._send(200, b"WEBVTT\n\n", "text/vtt; charset=utf-8",
                                  {"X-Sub-Full": "1", "X-Sub-Done": "1"})
        track = next((s for s in subs if s.get("i") == n), None)
        bmp = track is not None and is_bitmap_sub(track)

        # 位图轨的点播：清单在就给清单；png= 给某一帧。
        if png:
            if not re.match(r"^p\d{5,}\.png$", png):         # 只认自己的命名，防穿越
                return self._send(400, "bad png")
            fp = os.path.join(seg_dir(h, idx, n, seg), png)
            if os.path.isfile(fp):
                with open(fp, "rb") as f:
                    return self._send(200, f.read(), "image/png",
                                      {"Cache-Control": "max-age=86400"})
            return self._send(404, "没有这一帧")

        # 拖到片尾会算出超出片长的段号（dur 取整、播放器 clamp 差一点点都会）。这种段
        # 本来就没有字幕，直接回空，别让它走三次失败再报错。
        dur = float(info.get("dur") or 0)
        if dur > 0 and seg * SUB_SEG >= dur:
            if bmp:
                return self._send(200, b"[]", "application/json", BMP_SEG)
            return self._send(200, b"WEBVTT\n\n", "text/vtt; charset=utf-8",
                              {"X-Sub-Full": "0", "X-Sub-Done": "1"})

        if bmp:
            d = bmp_manifest(h, idx, n, seg)
            if d is not None:
                return self._send(200, json.dumps(d, separators=(",", ":")).encode("utf-8"),
                                  "application/json", BMP_SEG)
            if seg_fail_n(h, idx, seg) >= 3:
                return self._send(500, "这一段图形字幕解不出来（片源里的字幕块可能损坏；10 分钟内连续失败 3 次才会这样判，稍后再试会自动重试）")
            # 位图没法边抽边给：要先全帧聚类剔除空帧才能出清单。
            queue_seg(h, idx, seg, prio=prio)
            return self._send(202, "正在解这一段图形字幕…", extra={"Retry-After": "1"})

        out = seg_path(h, idx, n, seg)
        # ★ 不再要求 >10 字节：rc==0 的抽取结果哪怕只有一个 WEBVTT 头也是合法
        #   空段，否则这一段每轮都被判「没缓存」→ 反复重解 → 三次后直接 500。
        if os.path.isfile(out):
            with open(out, "r", encoding="utf-8", errors="replace") as f:
                return self._send(200, shift_vtt(f.read(), off).encode("utf-8"),
                                  "text/vtt; charset=utf-8",
                                  {"X-Sub-Full": "0", "X-Sub-Done": "1"})

        if seg_fail_n(h, idx, seg) >= 3:
            return self._send(500, "这一段字幕抽不出来（片源里的字幕块可能损坏，"
                                   "或者这条轨的格式 ffmpeg 转不了；"
                                   "10 分钟内连续失败 3 次才会这样判，稍后再试会自动重试）")
        queue_seg(h, idx, seg, prio=prio)
        txt = read_part(out + ".part")
        if txt.strip():
            # 边抽边给：ffmpeg 是流式写的，解到第 20 秒时前 20 秒的字幕已经在文件里
            # 了。先给这一段已有的，前端 1 秒后再来拿，观众看片头时正好补齐。
            return self._send(200, shift_vtt(txt, off).encode("utf-8"),
                              "text/vtt; charset=utf-8",
                              {"X-Sub-Full": "0", "X-Sub-Done": "0"})
        return self._send(202, "正在解这一段字幕…", extra={"Retry-After": "1"})

    def _send_fill(self, start, end, size):
        """给「尾部探测」请求回 0 填充。ffmpeg 只想知道文件有多长，不关心内容。"""
        n = end - start + 1
        self.send_response(206)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Content-Length", str(n))
        self.end_headers()
        if self.command == "HEAD":
            return
        buf = b"\0" * 65536
        left = n
        while left > 0:
            self.wfile.write(buf[:min(left, len(buf))])
            left -= min(left, len(buf))
        if RANGE_LOG:
            log("尾部探测请求 %d-%d -> 0 填充 %d 字节" % (start, end, n))

    def _why_not_ready(self, t, sess, off, n):
        st = STATES.get(t["hash"], force=True)
        need = list(sess.pieces(off, n))
        got = [p for p in need if p < len(st) and st[p] == 2]
        state = t.get("state")
        if state in DEAD_STATES:
            return "种子当前状态是 %s，没有在下载。去 qB 里开始它，或等它排队到。" % state
        return ("要的这段还没下载完（分片 %d-%d，就绪 %d/%d，种子状态 %s，进度 %.1f%%）。"
                "qB 只能顺序下载，不能跳着下，请等它下到这段，或从头开始看。"
                % (need[0], need[-1], len(got), len(need), state, t.get("progress", 0) * 100))
