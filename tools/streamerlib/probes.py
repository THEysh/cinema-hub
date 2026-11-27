# -*- coding: utf-8 -*-
"""streamerlib.probes —— 探测：ffprobe 拿编码信息、选主视频/音轨、「已下载可播」判定。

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

from streamerlib.core import FFPROBE, PORT, SUBDIR, log, pick_audio
from streamerlib.sources import QB


class Probes:
    """ffprobe 结果缓存。起一次进程 1~40 秒（走 HTTP 源、尾部没下完时更慢），
    所以必须缓存；要判断「音频是不是 AC3 / 视频是不是 10bit」全靠它。"""

    TTL = 600
    FAIL_TTL = 60      # 探测失败只记 1 分钟：起播头部没下完 → ffprobe 只拿到
                       # "End of file"，按 600 秒缓存会让页面 10 分钟一直显示
                       # 「编码探测失败」，还强制走 libx264 软转（4K 直接跑不动）

    def __init__(self):
        self.lock = threading.Lock()
        self.d = {}
        # 正在探测的 key -> Event。播放页的 /api/probe 和 /b/ 的后台探测会同时
        # 想要同一集的结果，不去重就会起两个 ffprobe 抢同一条 USB 读。
        self.busy = {}

    def get(self, h, idx, force=False):
        key = (h, idx)
        with self.lock:
            cur = self.d.get(key)
            if cur and not force:
                ttl = self.TTL if (cur[0] or {}).get("ok") else self.FAIL_TTL
                if time.time() - cur[1] < ttl:
                    return cur[0]
            ev = self.busy.get(key)
            owner = ev is None
            if owner:
                ev = threading.Event()
                self.busy[key] = ev
        if not owner:
            # 别人正在探同一集：等它的结果，别重复起进程
            ev.wait(70)
            with self.lock:
                cur = self.d.get(key)
            return cur[0] if cur else {"ok": False, "err": "探测超时"}
        try:
            info = self._run(h, idx)
            with self.lock:
                self.d[key] = (info, time.time())
            return info
        finally:
            with self.lock:
                self.busy.pop(key, None)
            ev.set()

    def peek(self, h, idx):
        """不阻塞：没有缓存就返回 None，页面首屏别被 ffprobe 拖住。"""
        with self.lock:
            cur = self.d.get((h, idx))
            return cur[0] if cur else None

    def get_wait(self, h, idx, wait=1.5):
        """起播用：后台跑 ffprobe，最多等 `wait` 秒；超时返回 None。

        ★ 为什么要有这一层：`get()` 最坏等 60 秒（subprocess timeout），而 /b/
          是**先调它再发响应头**的。用户点了播放，浏览器一个字节都收不到，
          页面上只有「编码探测中」，看起来就是卡死。
          现在超时就先按「未知编码」起播（见 /b/ 里的兜底），探测在后台继续，
          下一次请求（拖动/换集/重开）就能拿到真结果。
        """
        cached = self.peek(h, idx)
        if cached is not None:
            return cached
        done = threading.Event()
        box = {}

        def run():
            try:
                box["i"] = self.get(h, idx)
            except Exception as e:                          # noqa: BLE001
                log("ffprobe 后台探测失败 %s/%d：%r" % (h[:8], idx, e))
                box["i"] = None
            finally:
                done.set()

        threading.Thread(target=run, name="probe", daemon=True).start()
        done.wait(wait)
        return box.get("i")

    @staticmethod
    def _run(h, idx):
        url = "http://127.0.0.1:%d/s/%s/%d" % (PORT, h, idx)
        cmd = [FFPROBE, "-v", "error", "-print_format", "json",
               # 只探测 8MB：Jellyfin 那边 1G 的教训，冷读一次就是几十秒
               "-analyzeduration", "8M", "-probesize", "8M",
               "-show_entries",
               "stream=index,codec_type,codec_name,channels,pix_fmt,width,height"
               ":stream_tags=language,title"
               ":stream_disposition=default,comment"
               ":format=duration",
               url]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=60)
            d = json.loads((r.stdout or b"{}").decode("utf-8", "replace"))
        except Exception as e:                              # noqa: BLE001
            log("ffprobe 失败 %s/%d：%r" % (h[:8], idx, e))
            return {"ok": False, "err": repr(e)}
        streams = d.get("streams") or []
        v = next((s for s in streams if s.get("codec_type") == "video"), {})
        subs = [s for s in streams if s.get("codec_type") == "subtitle"]
        # ★ 一个流都没探到、时长也没有 = ffprobe 其实什么也没读到（起播时文件头
        #   还没下完，它只往 stderr 写 "End of file"，stdout 是空的）。
        #   以前这里照样返回 ok=True + 全空字段，于是被当成「成功」缓存 600 秒：
        #   播放页在这 10 分钟里没有时长 → 进度条 disabled（**拖不动**）、
        #   顶上一直显示「编码探测中…」，用户根本不知道还要等。
        #   现在明确报失败，命中 FAIL_TTL（60 秒），下完这一段会自动重探。
        if not streams and not (d.get("format") or {}).get("duration"):
            return {"ok": False, "err": "读不到文件头（还没下到足够的数据）"}
        # 全部音轨都要列出来：`-map 0:a:0` 硬取第一条在「2Aud」双语种片源上会放错语言，
        # 双轨里第一条还可能是导演评论。选轨交给 pick_audio()。
        auds, ai = [], 0
        for s in streams:
            if s.get("codec_type") != "audio":
                continue
            tg = s.get("tags") or {}
            dp = s.get("disposition") or {}
            auds.append({"ai": ai,                     # 音频流内序号，供 -map 0:a:N 使用
                         "codec": (s.get("codec_name") or "").lower(),
                         "ch": s.get("channels"),
                         "lang": (tg.get("language") or "").lower(),
                         "title": tg.get("title") or "",
                         "default": bool(dp.get("default"))})
            ai += 1
        a = auds[0] if auds else {}
        return {
            "ok": True,
            "v": (v.get("codec_name") or "").lower(),
            "pix": v.get("pix_fmt") or "",
            "w": v.get("width"), "h": v.get("height"),
            "a": a.get("codec") or "",
            "ch": a.get("ch"),
            "auds": auds,
            "aai": pick_audio(auds),
            "nsub": len(subs),
            "subs": [{"i": n, "codec": s.get("codec_name"),
                      "lang": ((s.get("tags") or {}).get("language") or "").lower(),
                      "title": (s.get("tags") or {}).get("title") or "",
                      "default": bool((s.get("disposition") or {}).get("default"))}
                     for n, s in enumerate(subs)],
            "dur": (d.get("format") or {}).get("duration"),
        }


PROBES = Probes()


PLAYABLE_FILE = os.path.join(SUBDIR, "playable.json")


class Playable:
    """「这个文件浏览器能不能直接解码」—— 列表页右上角那个标记的数据源。

    为什么不直接复用 PROBES：
      1. PROBES 是给播放页取「实时音轨列表」用的，有 600 秒 TTL；编码和分辨率不会变，
         重建一次容器就全丢、把 8MB 文件头重读一遍纯属浪费。这里落盘。
      2. 列表页一次要问几十个种子。并发读几十个文件的头部会把 USB 机械盘打满，
         正在播的那一路直接卡死 —— 所以必须单消费者串行排队。

    缓存键带 size：qB 换文件（重新校验、换片源）尺寸变了要重探。
    """

    KEEP = 800          # 条目上限，超了按写入时间淘汰一半
    FLUSH = 15          # 多久落盘一次（秒）
    NODATA_TTL = 120    # 「还没下到能探测」的结果多久后重试
    FAIL_TTL = 300      # 探测异常（超时/IO）多久后重试

    def __init__(self):
        self.lock = threading.Lock()
        self.d = {}
        self.q = collections.deque()
        self.queued = set()
        self.dirty = False
        self._load()

    @staticmethod
    def key(h, idx, size):
        return "%s:%d:%d" % (h, idx, size)

    def _load(self):
        try:
            with open(PLAYABLE_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                self.d = raw
            log("可播性缓存加载 %d 条" % len(self.d))
        except FileNotFoundError:
            pass
        except Exception as e:                              # noqa: BLE001
            log("可播性缓存读取失败：%r" % (e,))

    def flush(self):
        if not self.dirty:
            return
        with self.lock:
            if len(self.d) > self.KEEP:
                items = sorted(self.d.items(), key=lambda kv: kv[1].get("_t") or 0)
                for k, _ in items[: len(self.d) - self.KEEP // 2]:
                    self.d.pop(k, None)
            snap = json.dumps(self.d, ensure_ascii=False)
            self.dirty = False
        try:
            os.makedirs(SUBDIR, exist_ok=True)
            tmp = PLAYABLE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(snap)
            os.replace(tmp, PLAYABLE_FILE)
        except Exception as e:                              # noqa: BLE001
            log("可播性缓存写入失败：%r" % (e,))

    def get(self, h, idx, size):
        with self.lock:
            rec = self.d.get(self.key(h, idx, size))
        if not rec:
            return None
        # 失败结果也要过期，否则「当时读不到头」会被永久记住，文件下完了还是显示探测失败
        if rec.get("err"):
            ttl = self.NODATA_TTL if rec["err"] == "nodata" else self.FAIL_TTL
            if time.time() - (rec.get("_t") or 0) > ttl:
                return None
        return rec

    def put(self, h, idx, size, info):
        rec = {"ok": bool(info.get("ok")), "_t": int(time.time())}
        for k in ("v", "pix", "w", "h", "a", "ch", "dur"):
            if info.get(k) not in (None, ""):
                rec[k] = info[k]
        if not info.get("ok"):
            rec["err"] = "nodata" if info.get("err") == "nodata" else "fail"
        with self.lock:
            self.d[self.key(h, idx, size)] = rec
            self.dirty = True
        return rec

    def need(self, h, idx, prio=False):
        """入队。prio 用于播放页：用户已经点开这一集了，别排在列表页那几十个后面。"""
        with self.lock:
            if (h, idx) in self.queued or len(self.queued) > 400:
                return
            self.queued.add((h, idx))
            if prio:
                self.q.appendleft((h, idx))
            else:
                self.q.append((h, idx))


PLAYABLE = Playable()


def playable_worker():
    """单消费者：串行 ffprobe。并发读文件头会和正在播放的那一路抢盘。"""
    last_flush = time.time()
    while True:
        try:
            h, idx = PLAYABLE.q.popleft()
        except IndexError:
            PLAYABLE.flush()
            time.sleep(0.4)
            continue
        try:
            files = QB.files(h)
            f = files[idx] if idx < len(files) else None
            if not f:
                continue
            size = int(f["size"])
            prog = f.get("progress")
            if prog is not None and prog < 0.01:
                # 头部一个分片都没下完，ffprobe 会等到 45 秒超时；别浪费队列
                PLAYABLE.put(h, idx, size, {"ok": False, "err": "nodata"})
                continue
            PLAYABLE.put(h, idx, size, PROBES._run(h, idx))
        except Exception as e:                              # noqa: BLE001
            log("可播性探测失败 %s/%d：%r" % (h[:8], idx, e))
        finally:
            with PLAYABLE.lock:
                PLAYABLE.queued.discard((h, idx))
            if time.time() - last_flush > PLAYABLE.FLUSH:
                last_flush = time.time()
                PLAYABLE.flush()
