# -*- coding: utf-8 -*-
"""边下边播（streamer）：把 qB 正在下载的文件按分片状态以 HTTP Range 提供出去。

为什么不能直接拿 nginx/静态服务去读那个文件：
    qB 是预分配（preallocate）的，文件从第一秒就是最终大小，没下载的区域在文件系统
    里是 0 字节空洞。直接读会读到几百 MB 的 0，播放器表现为花屏/时长错乱/解码失败。
    所以每次放行前必须问 qB「这些分片到底下载完了没有」（pieceStates：2=完成 1=下载中
    0=未下载），只有全是 2 才吐字节，否则等。

设计要点（每条都对应一个踩过的坑）：
  1. 用 os.pread 按绝对偏移读，不用文件指针 —— 文件被 rename/move 之后，只要重开
     一次就能从原偏移继续，不用记住「读到哪了」。
  2. 绝不缓存「哪条路径才对」，只缓存 fd + size；路径只是最近一次解析结果。
  3. 已打开的 fd 在 rename 后依然有效（POSIX 语义），所以跨过「完成瞬间」的播放不会断。
     反过来说：**不能指望 pread 报错来发现文件搬了** —— rename 后它永远不报错。
  4. 所以有个后台跟随线程（FOLLOW_SEC）：轮询 qB 的 content_path，一变就主动切过去。
     切换用 open-then-swap：先打开新路径并验证尺寸，成功才换 fd、最后关旧的。
     旧实现是 close 再 open，新路径解析失败（刚删种、rename 与 announce 的时序差）
     会让 fd 变成 -1，正在播的流当场断 —— 这是本次修复的核心。
  5. 会话级持有 fd，不按请求开关文件，减少与 qB 写盘抢元数据；空闲 IDLE_SEC 回收。
  6. 只读：本服务不写任何文件，哪怕写坏了也只影响播放，不影响下载/做种/入库。

用法：
    python3 streamer.py                 # 起 HTTP 服务
    python3 streamer.py --selftest      # 只打印路径解析结果，不起服务"""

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

# ---- P3：实现拆到 streamerlib/，这里只是薄壳，保持 import streamer 的一切用法不变 ----
from streamerlib.core import *  # noqa: F401,F403
from streamerlib.sources import *  # noqa: F401,F403
from streamerlib.probes import *  # noqa: F401,F403
from streamerlib.subs import *  # noqa: F401,F403
from streamerlib.hls import *  # noqa: F401,F403
from streamerlib.page import *  # noqa: F401,F403
from streamerlib.http import *  # noqa: F401,F403

# 星号导入带不出下划线开头的名字，测试与内部要用，这里显式再导一遍
from streamerlib.core import _esc, _STATIC_DIR, _STATIC_CACHE, _static, _FAV_SVG  # noqa: F401
from streamerlib.sources import _INIT_LOCKS  # noqa: F401
from streamerlib.subs import (  # noqa: F401
    _sub_seq, _sub_worker, _fill_step, _extract_seg, _extract_txt_tracks, _pgs_manifest,
    _extract_bmp_tracks, _VTS, _VTT_LINE, _vsec, _vfmt,
)
from streamerlib.hls import (  # noqa: F401
    HLS_PER_EP,
    _hls_cur, _hls_kill, _hls_pref, _hls_sess, _resume_key,
)


def selftest():
    print("qB =", QB_URL, "登录:", QB.ok)
    ts = QB.japi("/api/v2/torrents/info") or []
    print("种子总数", len(ts))
    picked = {"downloading": 0, "completed": 0}
    for t in ts:
        key = "downloading" if t.get("progress", 0) < 1 else "completed"
        if picked[key] >= 2:
            continue
        picked[key] += 1
        files = QB.files(t["hash"])
        props = QB.japi("/api/v2/torrents/properties?hash=" + t["hash"])
        print("\n[%s] %s  进度 %.1f%%  文件 %d  piece=%d"
              % (key, (t["name"] or "")[:52], t.get("progress", 0) * 100, len(files),
                 props.get("piece_size", 0)))
        print("  content_path =", t.get("content_path"))
        print("  save_path    =", t.get("save_path"))
        print("  download_path=", t.get("download_path"))
        for f in files[:2]:
            try:
                s = Session(t["hash"], f["index"])
                ok = os.path.isfile(s.path) and os.path.getsize(s.path) == f["size"]
                print("   文件%d %-46s -> %s  [%s]  file_start=%d"
                      % (f["index"], f["name"][:46], s.path, "OK" if ok else "MISS", s.file_start))
                st = STATES.get(t["hash"])
                if st:
                    ps = s.pieces(0, min(65536, f["size"]))
                    print("     首块分片 %s 状态 %s（2=可读）"
                          % (list(ps), [st[p] if p < len(st) else -1 for p in ps]))
                try:
                    os.close(s.fd)
                except OSError:
                    pass
            except Exception as e:                            # noqa: BLE001
                print("   解析失败：%r" % (e,))


def main():
    if "--selftest" in sys.argv:
        return selftest()
    resume_load()          # 续播记忆（P4）：启动时把上次看到哪读回来
    # 启动时把上一次进程留下的分片目录全清掉：那时还没有任何活会话，
    # 留在 /tmp/hls 里的每一份都没人认领（第二十四轮：这是真会写满 Docker 的漏）。
    hls_sweep_dirs(max_age=0)
    threading.Thread(target=_sub_worker, daemon=True).start()
    threading.Thread(target=hls_gc_loop, name="hls-gc", daemon=True).start()
    log("监听 0.0.0.0:%d，qB=%s" % (PORT, QB_URL))
    Follower().start()
    threading.Thread(target=playable_worker, name="playable", daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    srv.daemon_threads = True
    srv.serve_forever()


if __name__ == "__main__":
    main()
