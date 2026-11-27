#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""退化模式（盘坏 / 状态文件读不出来）的**真 HTTP 端到端**测试。

起因（2026-11-26 H: 盘故障）：我们给 `organized.json` 加了只读保护（B11），
但当时的验证是「直接调函数」。真正要命的问题是：**盘坏的时候这个服务还起得来吗？
写接口是明确拒绝，还是照样 500/照抄空库？** 只有起一个真进程才能回答。

做法：把 `STATE_DIR/organized.json` 做成一个**目录**（open() 会抛 OSError，
模拟 NTFS 1392「存在但读不出来」），没有任何 `.bak-*` 快照，然后起真服务。

钉住：
  [0] 服务仍然起得来（不是 crash-loop），/api/ping 可达
  [1] /api/state/health 未登录 401；登录后 unsafe=true 且带原因
  [2] /api/health/storage 里也带 state.unsafe（界面一次请求拿全）
  [3] 四个写接口（整理/删除/移动/还原）全部 503，文案说「不会覆盖 organized.json」
  [4] ★ 状态目录里没有多出任何文件（证明我们真的**没动过**那份"读不出来"的原文件）
  [5] 读接口照常工作（/api/resources、/api/trash 200）
  [6] 服务日志里那条 ⛔ 只读保护必须出现（运维靠它定位）

跑法：python tools/tests/test_http_degraded.py
"""

import http.cookiejar
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Client:
    def __init__(self, base):
        self.base = base
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def _do(self, path, data=None, form=False, timeout=60):
        url = self.base + path
        body = None
        headers = {"Accept": "application/json"}
        if data is not None:
            if form:
                body = urllib.parse.urlencode(data).encode()
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            else:
                body = json.dumps(data).encode()
                headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body, headers=headers)
        try:
            with self.op.open(req, timeout=timeout) as r:
                raw = r.read()
                try:
                    return r.status, json.loads(raw.decode("utf-8"))
                except ValueError:
                    return r.status, raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw.decode("utf-8"))
            except ValueError:
                return e.code, raw.decode("utf-8", "replace")

    def get(self, path, **kw):
        return self._do(path, None, **kw)

    def post(self, path, data=None, **kw):
        return self._do(path, data if data is not None else {}, **kw)


def main():
    root = tempfile.mkdtemp(prefix="mpj_degraded_")
    d1 = os.path.join(root, "d1")
    state = os.path.join(root, "state")
    trash = os.path.join(root, "trash")
    media = os.path.join(d1, "media")
    for sub in ("movies", "tv", "adult", "other", "music"):
        os.makedirs(os.path.join(media, sub), exist_ok=True)
    os.makedirs(os.path.join(d1, "downloads"), exist_ok=True)
    os.makedirs(state, exist_ok=True)
    os.makedirs(trash, exist_ok=True)
    # ★ 关键布置：organized.json 是个**目录** —— open() 抛 OSError（PermissionError），
    #   正好模拟「文件在、名字能解析、就是读不出来」。且不放任何 .bak-* 快照。
    bad_state = os.path.join(state, "organized.json")
    os.makedirs(bad_state, exist_ok=True)

    port = free_port()
    env = dict(os.environ)
    env.update({
        "STATE_DIR": state, "TRASH_DIR": trash,
        "FINDER_DISKS": d1, "MEDIA_ROOT": media,
        "MOVIE_DIR": os.path.join(media, "movies"),
        "TV_DIR": os.path.join(media, "tv"),
        "ADULT_DIR": os.path.join(media, "adult"),
        "OTHER_DIR": os.path.join(media, "other"),
        "MUSIC_DIR": os.path.join(media, "music"),
        "DL_DIR": os.path.join(d1, "downloads"),
        "FINDER_PORT": str(port),
        "FINDER_USER": "deg", "FINDER_PASS": "deg-pass",
        "QB_URL": "http://127.0.0.1:1", "QB_USER": "u", "QB_PASS": "p",
        "PROWLARR_URL": "http://127.0.0.1:1",
        "JELLYFIN_URL": "http://127.0.0.1:1", "JELLYFIN_API_KEY": "",
        "TMDB_API_KEY": "", "MTEAM_API_KEY": "",
        "FINDER_WARM": "0", "SCAN_INTERVAL": "3600", "SHADOW_SEC": "0",
        "SETTLE_SECONDS": "0", "STALE_GRACE": "0", "RECLAIM_ON_DELETE": "0",
        "RECLAIM_ON": "0", "SUBTITLE_AUTO": "0", "PYTHONUNBUFFERED": "1",
    })
    base = "http://127.0.0.1:%d" % port
    log_path = os.path.join(root, "server.log")
    log = open(log_path, "wb")
    proc = subprocess.Popen([sys.executable, "server.py"], cwd=TOOLS, env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    cli = Client(base)
    try:
        print("[0] 状态文件读不出来时，服务必须照样起得来")
        up = False
        for _ in range(120):
            try:
                code, _b = cli.get("/api/ping")
                if code in (200, 401):
                    up = True
                    break
            except Exception:                 # noqa: BLE001
                pass
            time.sleep(0.25)
        check(up, "服务在 30 秒内可访问 /api/ping", log_path)
        check(proc.poll() is None, "进程没退出（不是 crash-loop）", proc.poll())

        print("[1] /api/state/health：未登录 401，登录后 unsafe=true")
        code, _b = cli.get("/api/state/health")
        check(code == 401, "未登录必须 401（不是把内部状态裸奔）", code)
        code, _b = cli.post("/login", {"user": "deg", "pass": "deg-pass"}, form=True)
        check(code in (200, 302), "登录成功", code)
        code, body = cli.get("/api/state/health")
        check(code == 200 and isinstance(body, dict), "/api/state/health 200 + JSON",
              (code, str(body)[:80]))
        check((body or {}).get("unsafe") is True, "unsafe=true", body)
        check(bool((body or {}).get("error")), "带出了原因（不是只说「未知错误」）",
              (body or {}).get("error"))

        print("[2] /api/health/storage 里也带 state.unsafe")
        code, body = cli.get("/api/health/storage")
        st = ((body or {}).get("state") or {})
        check(code == 200 and st.get("unsafe") is True,
              "存储健康接口顺带带出只读保护状态", (code, st))

        print("[3] 四个写接口必须 503 且说清楚「不会覆盖 organized.json」")
        for path, payload in (("/api/organize", {"async": True}),
                              ("/api/delete", {"srcs": ["随便一条"]}),
                              ("/api/relocate", {"src": "随便一条", "kind": "movies"}),
                              ("/api/trash/restore", {"batch": "20260101-000000-0000"})):
            code, body = cli.post(path, payload)
            txt = json.dumps(body, ensure_ascii=False) if isinstance(body, dict) else str(body)
            check(code == 503, "%s → 503" % path, code)
            check("organized.json" in txt, "%s 文案提到 organized.json 不会被覆盖" % path,
                  txt[:120])

        print("[4] ★ 状态目录里没有多出任何文件（真的没动那份读不出来的原文件）")
        after = sorted(os.listdir(state))
        # 服务起来会自己建 seedbank 之类的目录（与状态文件无关）；要钉的是
        # 「没有为 organized.json 产生任何临时文件/备份/写残产物」。
        extra = [f for f in after if f.startswith("organized.json.")]
        check(not extra, "★ 没有 organized.json.* 临时文件/备份（证明没尝试写）", extra)
        check(os.path.isdir(bad_state),
              "它还是原来那个目录（没被替换/写残）", bad_state)

        print("[5] 读接口照常工作")
        for path in ("/api/resources", "/api/trash"):
            code, body = cli.get(path)
            check(code == 200 and isinstance(body, dict), "%s → 200 + JSON" % path, code)

        print("[6] 日志里必须留下那条 ⛔ 只读保护")
        log.flush()
        try:
            text = open(log_path, "rb").read().decode("utf-8", "replace")
        except OSError:
            text = ""
        check("只读保护" in text, "日志里有「只读保护」", text[-300:])
        check("拒写 organized.json" in text or "状态文件读不出来" in text,
              "日志里有具体原因", text[-300:])
        check("Traceback" not in text, "★ 全进程没有 Traceback", text[-300:])
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:                     # noqa: BLE001
            proc.kill()
        log.close()

    print()
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for m in FAILED:
            print("  - " + m)
        return 1
    print("OK %d 项全部通过" % len(PASSED))
    return 0


if __name__ == "__main__":
    sys.exit(main())
