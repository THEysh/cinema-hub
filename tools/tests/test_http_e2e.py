#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真 HTTP 端到端回归：起一个真服务进程，用真 Cookie 登录，走真路由改真文件。

为什么以前没这么测：单元测试大多是「直接调函数 + 假 responder」，路由层、鉴权、
JSON 形状、async 任务 + 前端轮询这套**跨进程契约**没人验。第 9 轮评审提醒我们，
很多 bug 就长在这些缝里（字段名、ok 语义、401/409 分支）。

本测试全程在临时目录里跑，**不碰用户任何真实数据**：
  临时盘根 TEMP/d1，下面是 media/{movies,tv,adult,…} 和 downloads/movies/…
  服务进程用独立 FINDER_PORT、独立 STATE_DIR、独立 TRASH_DIR、qB/Jellyfin/TMDB
  全部指向 127.0.0.1:1（必然连不上，正好验证「下游全挂也不崩」）。

覆盖链路：
  [0] 服务能起来、/login 能用账户登录、Cookie 生效、未登录必须 401
  [1] POST /api/organize → 入库成功，库里是硬链接，路径里不许出现 movies/movies
  [2] POST /api/relocate {"async": true} → 立刻回 job id，轮询 /api/tasks 到 done，
      文件真的到了指定子目录，下载源还在
  [3] POST /api/delete {"async": true} → done 之后库内文件与记录都没了
  [4] 全失败（条目已不存在）不许回 ok:true —— 第 9 轮修的语义
  [5] GET /api/resources、/api/trash、/api/tasks 这些新老接口在真服务上形状正确
  [6] 跑完进程退出干净（不留僵尸），临时目录可删

跑法：python tools/tests/test_http_e2e.py        （约 20–40 秒）
"""

import http.cookiejar
import http.server
import threading
import json
import os
import shutil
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


class FakeQB(http.server.BaseHTTPRequestHandler):
    """最小 qB WebAPI：只为让「删种子 → 删本地」这条路能走完。

    产品设计里删除第 0 步必须给 qB 探活（连不上就一个字节都不动），所以这层
    不能省；这里返回空种子列表 + 最基本的 JSON，行为与「qB 里没有这个种子」一致。
    """

    def log_message(self, *a):      # 别往测试输出里灌访问日志
        pass

    def _send(self, body, ctype="application/json"):
        raw = body.encode() if isinstance(body, str) else body
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/v2/torrents/info":
            return self._send("[]")
        if path == "/api/v2/torrents/categories":
            return self._send("{}")
        if path == "/api/v2/torrents/trackers":
            return self._send("[]")
        if path == "/api/v2/sync/maindata":
            return self._send('{"rid": 1, "torrents": {}, "categories": {}}')
        if path == "/api/v2/app/version":
            return self._send("v4.6.5", "text/plain")
        if path == "/api/v2/app/webapiVersion":
            return self._send("2.9.3", "text/plain")
        if path == "/api/v2/app/preferences":
            return self._send("{}")
        if path == "/api/v2/transfer/info":
            return self._send('{"dl_info_speed": 0, "up_info_speed": 0}')
        return self._send("{}")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(n)
        if self.path.split("?")[0] == "/api/v2/auth/login":
            # 产品代码靠 Set-Cookie 判断登录成功（没有 Cookie 就当登录失败）
            raw = b"Ok."
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Set-Cookie", "SID=e2etest; path=/")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        return self._send("Ok.", "text/plain")


def start_fake_qb():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeQB)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Client:
    """带 Cookie 的最小 HTTP 客户端（跟浏览器一样带着 mpj_token 走）。"""

    def __init__(self, base):
        self.base = base
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def raw(self, path, data=None, timeout=60, form=False):
        url = self.base + path
        body = None
        headers = {}
        if data is not None:
            if form:
                body = urllib.parse.urlencode(data).encode()
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            else:
                body = json.dumps(data).encode()
                headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body, headers=headers,
                                     method="POST" if data is not None else "GET")
        try:
            with self.opener.open(req, timeout=timeout) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    def get(self, path, **kw):
        code, text = self.raw(path, **kw)
        try:
            return code, json.loads(text)
        except Exception:                       # noqa: BLE001
            return code, text

    def post(self, path, data, **kw):
        code, text = self.raw(path, data, **kw)
        try:
            return code, json.loads(text)
        except Exception:                       # noqa: BLE001
            return code, text


def wait_job(cli, jid, timeout=120):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        code, body = cli.get("/api/tasks?id=" + urllib.parse.quote(jid))
        job = (body or {}).get("job") if isinstance(body, dict) else None
        if job:
            last = job
            if job.get("state") in ("done", "error"):
                return job
        time.sleep(0.3)
    return last


def main():
    root = tempfile.mkdtemp(prefix="mpj_http_")
    d1 = os.path.join(root, "d1")
    state = os.path.join(root, "state")
    trash = os.path.join(root, "trash")
    media = os.path.join(d1, "media")
    for sub in ("movies", "tv", "adult", "other", "music"):
        os.makedirs(os.path.join(media, sub), exist_ok=True)
    entry = os.path.join(d1, "downloads", "movies", "测试电影 (2026)")
    os.makedirs(entry, exist_ok=True)
    for name, blob in (("测试电影.mkv", b"\x1a\x45\xdf\xa3" + b"\x00" * 4096),
                       ("测试电影.srt", b"1\n00:00:01,000 --> 00:00:02,000\nhi\n")):
        with open(os.path.join(entry, name), "wb") as fh:
            fh.write(blob)

    qb_srv, qb_url = start_fake_qb()
    port = free_port()
    env = dict(os.environ)
    env.update({
        "STATE_DIR": state,
        "TRASH_DIR": trash,
        "FINDER_DISKS": d1,
        "MEDIA_ROOT": media,
        "MOVIE_DIR": os.path.join(media, "movies"),
        "TV_DIR": os.path.join(media, "tv"),
        "ADULT_DIR": os.path.join(media, "adult"),
        "OTHER_DIR": os.path.join(media, "other"),
        "MUSIC_DIR": os.path.join(media, "music"),
        "DL_DIR": os.path.join(d1, "downloads"),
        "FINDER_PORT": str(port),
        "FINDER_USER": "e2e", "FINDER_PASS": "e2e-pass",
        "QB_URL": qb_url, "QB_USER": "u", "QB_PASS": "p",
        "PROWLARR_URL": "http://127.0.0.1:1",
        "SETTLE_SECONDS": "0",
        # 新入库 180 秒内不判「失联」是产品护栏；测试里没时间等，关掉它
        "STALE_GRACE": "0",
        # 关掉「媒体库删了就连种子带源文件一起清」的连锁反应，免得本测试里
        # 我们自己删库内链接时被自动清理介入（那条链路另有 test_e2e_lifecycle 覆盖）
        "DELETE_ON_MEDIA_REMOVE": "0",
        "JELLYFIN_URL": "http://127.0.0.1:1", "JELLYFIN_API_KEY": "",
        "TMDB_API_KEY": "", "MTEAM_API_KEY": "", "FINDER_WARM": "0",
        "SCAN_INTERVAL": "3600", "SHADOW_SEC": "0", "RECLAIM_ON_DELETE": "0",
        "SUBTITLE_AUTO": "0", "RECLAIM_ON": "0", "PYTHONUNBUFFERED": "1",
    })
    base = "http://127.0.0.1:%d" % port
    log_path = os.path.join(root, "server.log")
    log = open(log_path, "wb")
    proc = subprocess.Popen([sys.executable, "server.py"], cwd=TOOLS, env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    cli = Client(base)
    try:
        print("[0] 服务起来 + 真登录")
        up = False
        for _ in range(120):
            try:
                code, _b = cli.get("/api/ping")
                if code in (200, 401):
                    up = True
                    break
            except Exception:                    # noqa: BLE001
                pass
            time.sleep(0.25)
        check(up, "服务在 30 秒内可访问 /api/ping")
        code, _b = cli.get("/api/organized")
        check(code == 401, "未登录访问 /api/organized 必须 401", code)
        code, _b = cli.post("/login", {"user": "e2e", "pass": "wrong"}, form=True)
        check(code != 302, "密码错不能登录成功", code)
        code, _b = cli.post("/login", {"user": "e2e", "pass": "e2e-pass"}, form=True)
        check(code in (200, 302), "登录成功（302 跳首页）", code)
        code, body = cli.get("/api/organized")
        check(code == 200 and isinstance(body, dict), "登录后 /api/organized 200", (code, str(body)[:80]))

        print("[1] 入库：真硬链接、路径不许出现 movies/movies")
        # ★ 第 14 轮：整理在生产上是 18–43 秒的活，前端一律带 async:true。
        #   这里两条路都跑一遍：异步先验证「立刻返回 + 任务能完成」，
        #   同步那条保留兼容（老调用方/脚本还在用）。
        t0 = time.time()
        code, body = cli.post("/api/organize", {"async": True})
        took = time.time() - t0
        check(code == 200 and (body or {}).get("async") is True,
              "organize 立刻返回 async:true", (code, str(body)[:120]))
        check(took < 2.0, "不等扫完就返回（不占 HTTP 请求）", "%.1fs" % took)
        job = wait_job(cli, (body or {}).get("job") or "")
        check(bool(job) and job.get("state") == "done", "整理任务 state=done",
              job if job else "轮询超时")
        check(((job or {}).get("result") or {}).get("ok") is not False,
              "整理任务结果 ok", str((job or {}).get("result"))[:120])

        _res = (job or {}).get("result") or {}
        check((_res.get("count") or 0) >= 1, "异步整理至少入库 1 条", _res.get("count"))

        code, body = cli.post("/api/organize", {})
        check(code == 200 and (body or {}).get("ok"), "POST /api/organize 同步仍然可用",
              (code, str(body)[:120]))
        # 第二次扫已经不是「新内容」了，count 允许是 0，但不能报错。
        check((body or {}).get("count") is not None, "同步返回里带 count 字段",
              str(body)[:120])
        code, body = cli.get("/api/organized")
        rows = (body or {}).get("recent") or (body or {}).get("rows") or []
        rec = None
        for r in rows:
            if "测试电影" in str(r.get("src") or r.get("target") or ""):
                rec = r
                break
        check(rec is not None, "能在 /api/organized 里找到这条记录",
              [r.get("src") for r in rows][:3])
        target = str((rec or {}).get("target") or "")
        check(bool(target) and os.path.isfile(target), "库内文件真的存在", target)
        check("/movies/movies/" not in target.replace("\\", "/"),
              "目标路径没有重复的 movies/movies 双层（B2 不变式）", target)
        try:
            st_dl = os.stat(os.path.join(entry, "测试电影.mkv"))
            st_lib = os.stat(target) if target and os.path.isfile(target) else None
            same = bool(st_lib) and (st_dl.st_ino, st_dl.st_dev) == (st_lib.st_ino, st_lib.st_dev)
        except OSError:
            same = False
        check(same, "库内是硬链接（同 inode），不是复制")
        check(os.path.isfile(os.path.join(entry, "测试电影.mkv")),
              "下载源文件没被动")

        print("[2] 移动：async 后台任务 + 进度轮询")
        src = str((rec or {}).get("src") or entry)
        t0 = time.time()
        code, body = cli.post("/api/relocate",
                              {"src": src, "kind": "movies", "subdir": "子目录",
                               "async": True})
        took = time.time() - t0
        check(code == 200 and (body or {}).get("async") is True,
              "relocate 立刻返回 async:true", (code, str(body)[:120]))
        check(took < 2.0, "不等文件搬完就返回（不占 HTTP 请求）", "%.1fs" % took)
        job = wait_job(cli, (body or {}).get("job") or "")
        check(bool(job) and job.get("state") == "done", "任务最终 state=done",
              job if job else "轮询超时")
        moved = os.path.join(media, "movies", "子目录")
        names = os.listdir(moved) if os.path.isdir(moved) else []
        check(any("测试电影" in n for n in names), "文件到了 movies/子目录", names)

        print("[3] 删除：async 后台任务，库内文件与记录一起清")
        name = os.path.basename(src.rstrip("/\\"))
        code, body = cli.post("/api/delete", {"srcs": [name], "async": True})
        check(code == 200 and (body or {}).get("async") is True,
              "delete 立刻返回 async:true", (code, str(body)[:120]))
        job = wait_job(cli, (body or {}).get("job") or "")
        check(bool(job) and job.get("state") == "done", "删除任务 done",
              job if job else "轮询超时")
        left = [n for n in os.listdir(moved) if "测试电影" in n] if os.path.isdir(moved) else []
        check(not left, "库内文件已删除", left)
        code, body = cli.get("/api/organized")
        rows = (body or {}).get("recent") or (body or {}).get("rows") or []
        check(not any("测试电影" in str(r.get("src") or "") for r in rows),
              "记录也从 /api/organized 里消失")

        print("[4] 全失败不许回 ok:true（第 9 轮修的语义）")
        code, body = cli.post("/api/delete", {"srcs": ["/nowhere/不存在的条目"],
                                             "async": True})
        if code == 200 and isinstance(body, dict) and body.get("job"):
            job = wait_job(cli, body.get("job"))
            check(bool(job) and job.get("state") == "error",
                  "删一个不存在的条目 → 任务 state=error（不是 done）",
                  job.get("result") if job else None)
        else:
            check(code >= 400 or (isinstance(body, dict) and body.get("ok") is False),
                  "同步返回也不是 ok:true", (code, str(body)[:120]))

        print("[5] 回收站：预览 → 回收 → 列表 → 还原（恢复站）")
        entry2 = os.path.join(d1, "downloads", "movies", "测试电影二 (2026)")
        os.makedirs(entry2, exist_ok=True)
        # 必须是**多文件**记录：reclaim 只管「合集里少了几个文件」的情况，
        # 单文件整条失联走的是 check_stale 那条链路（另一套）。
        for fn in ("二.mkv", "三.mkv"):
            with open(os.path.join(entry2, fn), "wb") as fh:
                fh.write(b"\x1a\x45\xdf\xa3" + b"\x00" * 2048)
        cli.post("/api/organize", {})
        code, body = cli.get("/api/organized")
        rows2 = (body or {}).get("recent") or (body or {}).get("rows") or []
        rec2 = next((r for r in rows2 if "测试电影二" in str(r.get("src") or "")), None)
        tgt2 = str((rec2 or {}).get("target") or "")
        check(bool(tgt2) and os.path.isfile(tgt2), "第二条记录入库成功", tgt2)
        # 模拟「用户在 Jellyfin / 文件夹里删掉库内那份」
        if tgt2 and os.path.isfile(tgt2):
            os.remove(tgt2)
        code, prev = cli.get("/api/reclaim")
        n_prev = int((prev or {}).get("files") or 0) if isinstance(prev, dict) else 0
        check(code == 200 and isinstance(prev, dict), "/api/reclaim 预览可用", code)
        check(n_prev >= 1, "预览里能看到这条可回收", prev if n_prev == 0 else "")
        if n_prev >= 1:
            code, res = cli.post("/api/reclaim", {"confirm": n_prev})
            check(code == 200 and (res or {}).get("ok"), "带正确数量才动手回收",
                  (code, str(res)[:120]))
            code, tr = cli.get("/api/trash")
            batches = (tr or {}).get("batches") if isinstance(tr, dict) else None
            check(bool(batches), "回收站里出现了批次", tr if not batches else "")
            if batches:
                b = batches[0].get("batch") or batches[0].get("name") or ""
                # ★ 还原走 async（还原后要补一次全库扫描，9P 上 40 秒以上）：
                #   请求必须立刻返回 job，然后由 /api/tasks 报进度。
                t_r0 = time.time()
                code, r0 = cli.post("/api/trash/restore", {"batch": b, "async": True})
                dt_r = time.time() - t_r0
                check(code == 200 and (r0 or {}).get("async") is True
                      and (r0 or {}).get("job"), "还原请求立刻返回 job",
                      (code, str(r0)[:120]))
                check(dt_r < 3.0, "还原没有让请求干等（%.2fs）" % dt_r)
                job = wait_job(cli, (r0 or {}).get("job") or "")
                rr = (job or {}).get("result") or {}
                check((job or {}).get("state") == "done" and rr.get("ok"),
                      "整批还原成功（后台任务）", str(job)[:160])
                check(int(rr.get("restored") or 0) >= 1, "还原的文件数是真的",
                      rr.get("restored"))
                back = os.path.join(entry2, "二.mkv")
                check(os.path.isfile(back), "源文件被还原回原位", back)
                # 整批还原完，批次不能还挂在回收站列表里（第 15 轮实盘发现）
                code, tr2 = cli.get("/api/trash")
                left = [x.get("batch") for x in ((tr2 or {}).get("batches") or [])
                        if x.get("batch") == b]
                check(not left, "整批还原后批次从列表里消失", left)

        print("[6] 新老接口在真服务上的形状")
        for path, want in (("/api/resources", "ok"), ("/api/trash", None),
                           ("/api/tasks", None), ("/api/reclaim", None),
                           ("/api/badfiles", None), ("/api/ping", "ok")):
            code, body = cli.get(path)
            good = code == 200 and isinstance(body, (dict, list))
            check(good, "%s 200 且是 JSON" % path, (code, str(body)[:90]))
        code, body = cli.get("/api/resources")
        check(code == 200 and isinstance(body, dict) and "items" in body,
              "/api/resources 带 items 字段", str(body)[:120])

        print("[7] 服务日志里不许有 Traceback")
        log.flush()
        text = open(log_path, encoding="utf-8", errors="replace").read()
        check("Traceback" not in text, "运行期间没有 Python 异常栈")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        qb_srv.shutdown()
        shutil.rmtree(root, ignore_errors=True)

    print()
    if FAILED:
        print("FAILED %d / %d" % (len(FAILED), len(PASSED) + len(FAILED)))
        for f in FAILED:
            print("   -", f)
        return 1
    print("OK %d 项全部通过（真 HTTP + 真文件）" % len(PASSED))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
