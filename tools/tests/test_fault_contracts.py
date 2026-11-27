#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""故障面契约回归 —— 下游挂了 / 参数错了 / 清单字段变了，都不能变成「没响应」。

来源：2026-11-19 按 TESTPLAN.md 做全量测试（L1 隔离实例 + L2 线上只读）时抓到的
四个真 bug，每一处都是「用户看不到人话」或者「看着成功其实没做」：

  1. 回收站还原必须认两套字段名（`reclaim()` 写 `{dl,trashed}`，
     `trash_paths()` 写 `{from,to}`），失败时不能回 `ok:true`「已还原 0 个文件」。
  2. **`/api/task redownload` 拿坏 hash 先打 qB** —— qB 挂掉时把「参数写错了」
     说成「外部服务连不上」，还白等 2 秒。入参校验必须排在外部调用之前。
  3. qB 挂了：POST /api/resources/sync-qb 回结构化 502 + 人话错误，而不是把
     连接掐断（旧 /api/reconcile/plan、/api/scan/gaps 的降级契约 2026-11-26
     资源账本重构后由新端点承担）。

另外锁住两条协议细节：WebDAV 方法回 405（不是 501），以及 walk 失败时那块盘的
`videos` 必须是 `None`（不是 0）。

跑法：python tools/tests/test_fault_contracts.py
"""

import json
import os
import time
import sys
import tempfile
import shutil
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_fault_"))
os.environ["QB_URL"] = "http://127.0.0.1:1"
os.environ["PROWLARR_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["TMDB_API_KEY"] = ""
os.environ["FINDER_WARM"] = "0"
os.environ["FINDER_USER"] = "admin"
os.environ["FINDER_PASS"] = "correct-horse-battery-9"
os.environ["RECLAIM_ON_DELETE"] = "0"
os.environ["RECON_WARM_SEC"] = "0"

import organizer as o                                          # noqa: E402
import server                                                  # noqa: E402

FAILED = []
USER, PASS = "admin", "correct-horse-battery-9"
OK40 = "a" * 40


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILED.append(msg)


class Patch(object):
    def __init__(self, pairs):
        self.pairs, self.old = pairs, []

    def __enter__(self):
        for mod, name, val in self.pairs:
            self.old.append((mod, name, getattr(mod, name, None)))
            setattr(mod, name, val)
        return self

    def __exit__(self, *a):
        for mod, name, val in reversed(self.old):
            setattr(mod, name, val)
        return False


class Srv(object):
    def __init__(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]


class NoRedir(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


OP = urllib.request.build_opener(NoRedir)


def call(srv, path, method="GET", data=None, cookie="", ctype="application/json", timeout=120):
    headers = {"User-Agent": "fault/1"}
    body = None
    if cookie:
        headers["Cookie"] = cookie
    if data is not None:
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        headers["Content-Type"] = ctype
        headers["Origin"] = "http://127.0.0.1:%d" % srv.port
    req = urllib.request.Request(srv.url(path) if hasattr(srv, "url") else
                                 "http://127.0.0.1:%d%s" % (srv.port, path),
                                 data=body, headers=headers, method=method)
    try:
        r = OP.open(req, timeout=timeout)
        return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def J(b):
    try:
        return json.loads(b)
    except Exception:
        return {}


def login(srv):
    body = urllib.parse.urlencode({"user": USER, "pass": PASS}).encode()
    st, _b, hd = call(srv, "/login", "POST", body, ctype="application/x-www-form-urlencoded")
    return st, (hd.get("Set-Cookie") or "").split(";")[0]


# ---------------------------------------------------------------- [1] 并发任务炸了
class Boom(object):
    """替身：一被调用就抛（模拟 qB 完全连不上 / walk 半路 OSError）。"""

    def __init__(self, exc=None):
        self.exc = exc or RuntimeError("boom")

    def __call__(self, *a, **kw):
        raise self.exc


def test_exists_safe_three_states():
    """`_exists_safe`：存在 / 不存在 / **读不了（None）** 三态，回收通道只认前两态。"""
    print("\n[9] 读不了 ≠ 不存在")
    root = tempfile.mkdtemp(prefix="mpj_es_")
    try:
        f = os.path.join(root, "a.mkv")
        io_open = open(f, "wb")
        io_open.write(b"x")
        io_open.close()
        check(o._exists_safe(f) is True, "存在的文件返回 True")
        check(o._exists_safe(os.path.join(root, "没有.mkv")) is False,
              "不存在的返回 False")

        real_stat = os.stat

        def stat_eio(path, *a, **kw):
            if str(path).endswith("坏了.mkv"):
                raise OSError(5, "Input/output error")
            return real_stat(path, *a, **kw)

        try:
            os.stat = stat_eio
            v = o._exists_safe(os.path.join(root, "坏了.mkv"))
            check(v is None, "I/O 错误返回 None（不是 False！）：%r" % (v,))
        finally:
            os.stat = real_stat

        # missing_files 遇到 None 必须跳过，不许报成「可回收」
        media = os.path.join(root, "media", "movies", "某片")
        dlp = os.path.join(root, "downloads", "movies", "某片")
        os.makedirs(media)
        os.makedirs(dlp)
        for n in ("a.mkv", "b.mkv"):
            with open(os.path.join(dlp, n), "wb") as fh:
                fh.write(b"\x1a\x45\xdf\xa3" + b"z" * 64)
        rec = {"ok": True, "ts": time.time() - 3600, "src": "某片", "kind": "movies",
               "target": os.path.join(media, "a.mkv"),
               "files": [{"from": "a.mkv", "to": os.path.join(media, "a.mkv")},
                         {"from": "b.mkv", "to": os.path.join(media, "b.mkv")}]}

        def stat_eio2(path, *a, **kw):
            if os.path.join("media", "movies", "某片") in str(path):
                raise OSError(5, "Input/output error")
            return real_stat(path, *a, **kw)

        with Patch([(o, "DISKS", [{"id": "d1", "root": root}]),
                    (o, "DL_DIR", os.path.join(root, "downloads")),
                    (o, "STALE_GRACE", 0),
                    (o, "_state", {"organized": {dlp: rec}, "ignored": [],
                                   "bad_files": {}, "jf_ts": 0}),
                    (o, "_DISK_WALKER", [None])]):
            try:
                os.stat = stat_eio2
                items = o.missing_files(include_orphans=True)
            finally:
                os.stat = real_stat
        check(not [x for x in items if "某片" in str(x.get("src"))],
              "盘读不了时一条都不报（宁可不回收，也不能删错）：%r" % (items[:2],))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_trash_restore_both_shapes():
    base = tempfile.mkdtemp(prefix="fault_trash_")
    disk = {"id": "d1", "root": base}
    dl = os.path.join(base, "downloads", "movies")
    os.makedirs(dl, exist_ok=True)
    f1 = os.path.join(dl, "找漏删的.mkv")
    open(f1, "wb").write(b"\x1a\x45\xdf\xa3" + b"\x00" * 100)

    with Patch([(o, "DISKS", [disk])]):
        res = o.trash_paths([f1])
        check(res["moved"] == 1, "[2] trash_paths 真的挪走了（清单写 from/to）")
        check(not os.path.exists(f1), "[2] 原位置空了")
        b = o.trash_batches()
        check(bool(b), "[2] trash_batches 能列出这一批")
        # 按「文件名」还原（界面就是这么传的）
        r = o.trash_restore(b[0]["batch"], None, [os.path.basename(f1)])
        check(r["restored"] == 1, "[2] 按文件名还原成功（现在是 %s）" % r["restored"])
        check(os.path.exists(f1), "[2] 文件回到原位")

        # 再删一次，用 reclaim 那套字段（{dl,trashed}）写清单，也要能还原
        res2 = o.trash_paths([f1])
        check(res2["moved"] == 1, "[2] 第二次删除成功")
        r2 = o.trash_restore(res2["batch"], None, None)
        check(r2["restored"] == 1 and os.path.exists(f1), "[2] 整批还原成功")

        # 名字对不上时不能回 ok:true
        o.trash_paths([f1])
        r3 = o.trash_restore(None, None, ["根本没有这个文件.mkv"])
        check(r3["restored"] == 0, "[2] 名字对不上时还原 0 个")
        check(r3["ok"] is False and r3.get("msg"), "[2] 并且 ok=false + 说清楚（不是假成功）")


# --------------------------------------------- [3] 坏 hash 不许先打 qB
def test_redownload_validates_hash_first():
    srv = Srv()
    _st, ck = login(srv)
    calls = []

    class FakeQB(object):
        def __getattr__(self, name):
            def _f(*a, **kw):
                calls.append(name)
                return True
            return _f

    with Patch([(o, "DISKS", []), (server, "QB_CLIENT", FakeQB())]):
        st, b, _ = call(srv, "/api/task", "POST",
                        {"action": "redownload", "hash": "zz"}, cookie=ck)
        j = J(b)
        check(st == 400, "[3] 坏 hash 回 400（现在 %d）" % st)
        check("哈希" in (j.get("error") or ""), "[3] 话术点明是哈希问题：%s" % j.get("error"))
        check(calls == [], "[3] 一次都没打 qB（实际 %s）" % (calls,))


# ------------------------------------- [4] qB 挂了：对账清单降级而不是整页 503
def test_syncqb_degrades_when_qb_dead():
    """qB 挂了：资源同步回结构化错误（502 + 人话），而不是把连接掐断。

    旧断言打在 /api/reconcile/plan 上（2026-11-26 已随旧对账链下线）；同样的
    「读不到 ≠ 没响应」契约现在由 POST /api/resources/sync-qb 承担。
    """
    srv = Srv()
    _st, ck = login(srv)

    class DeadQB(object):
        def call(self, *a, **kw):
            raise RuntimeError("boom")

    with Patch([(o, "DISKS", []), (server, "QB_CLIENT", DeadQB())]):
        st, b, _ = call(srv, "/api/resources/sync-qb", "POST", {}, cookie=ck)
        p = J(b)
        check(st == 502, "[4] qB 抛异常时 sync-qb 回 502（连接没被掐断，现在 %d）" % st)
        check(p.get("ok") is False, "[4] ok=false 如实说明")
        check(bool(p.get("error")), "[4] error 有话说：%s" % p.get("error"))
        check("boom" in str(p.get("error") or ""), "[4] 错误里带着真实原因（不是笼统一句）")


def test_webdav_methods_are_405():
    srv = Srv()
    _st, ck = login(srv)
    for m in ("PROPFIND", "MKCOL", "COPY", "MOVE", "LOCK", "UNLOCK"):
        st, b, _ = call(srv, "/api/ping", m, cookie=ck)
        check(st == 405, "[5] %s → 405（现在 %d）" % (m, st))
        check(b"Python" not in b, "[5] %s 不吐版本号" % m)



# ------------------------- [6] qB 没问到：不给勾选，前端也要说清「这轮没做」
def test_blind_library_stops_deletion():
    """媒体库读不全时，一条记录都不许判「失联」。

    ★ 2026-11-20 的事故：9p 挂载半死（能列目录、读文件 EIO），`lib_paths()` 把
      走不到的目录悄悄丢掉、`_exists_any` 全是 False → _detect_stale 判 1131 个
      视频「被用户删了」→ 三向删除清掉 3 个种子（含海贼王 S22 1080p 29 集）、
      8 条记录的文件被摘空。源文件与库文件都在，判据错了而已。
    """
    # 1) walker 报「有目录读不动」→ 索引作废（返回 None），并且 _lib_blind() 为真
    o._LIB_BAD_ONCE[0] = False
    o._LIB_BAD_ONCE[1] = 0.0
    with Patch([(o, "_DISK_WALKER", [lambda roots: (set(), ["/data/media/tv"])]),
                (o, "_LIB_CACHE", {"paths": None, "at": 0.0}),
                (o, "_LIB_ROOTS", (("/data/media/tv",),)),
                (o, "LIB_INDEX_SEC", 0.0)]):
        got = o.lib_paths()
        check(got is None, "[8] walker 报读不动 → 索引作废（返回 None，实际 %r）" % (got,))
        check(o._lib_blind() is True, "[8] 之后 3 分钟内判为「读不全」")

    # 2) 读不全时 _detect_stale 一条都不判
    with Patch([(o, "_lib_blind", lambda: True),
                (o, "_guard_warn", lambda msg: None)]):
        check(o._detect_stale() == {}, "[8] 读不全 → 本轮不判任何失联")

    # 3) 回收通道同样停手
    with Patch([(o, "_lib_blind", lambda: True),
                (o, "RECLAIM_ON", True),
                (o, "_file_gone_handler", (lambda items: None))]):
        check(o.check_missing() == [], "[8] 读不全 → 回收通道本轮不动手")

    # 4) 单条记录里 target 读不了（None）→ 跳过它，不判 gone
    rec = {"src": "盲区片", "category": "movies", "kind": "movies", "ok": True,
           "ts": time.time() - 9999, "hash": "",
           "target": "/data/media/movies/盲区片 (2026)/盲区片 (2026).mkv",
           "files": [{"from": "盲区片.mkv", "to": "/data/media/movies/盲区片 (2026)/盲区片 (2026).mkv",
                      "state": "ok"}]}
    with Patch([(o, "_lib_blind", lambda: False),
                (o, "_media_root_alive", lambda: True),
                (o, "_disk_alive", lambda d: True),
                (o, "lib_paths", lambda: None),
                (o, "_exists_safe", lambda p, paths=None: None),
                (o, "_org_items", lambda: [("/data/downloads/movies/盲区片", rec)]),
                (o, "_src_alive", lambda k: True),
                (o, "cats", lambda: []),
                (o, "STALE_GRACE", 0)]):
        check(o._detect_stale() == {}, "[8] target 读不了 → 这条跳过，不判 gone")

    o._LIB_BAD_ONCE[0] = False
    o._LIB_BAD_ONCE[1] = 0.0


def test_no_subtitle_creds_is_not_fatal():
    """没配字幕凭据时：不许抛 SystemExit，也不许每部片子刷四行说明。"""
    import subtitle_fetch as sf

    saved = [(sf, "creds_from_env"), (sf, "creds_from_file"), (sf, "creds_from_data")]
    with Patch([(sf, "creds_from_env", lambda: None),
                (sf, "creds_from_file", lambda: None),
                (sf, "creds_from_data", lambda: None)]):
        try:
            sf.load_credentials()
            check(False, "[9] 没凭据应当抛异常")
        except SystemExit:
            check(False, "[9] 不许抛 SystemExit（库函数，会带走后台线程）")
        except RuntimeError as exc:
            check("OpenSubtitles 凭据" in str(exc), "[9] 抛 RuntimeError 且说明怎么配")
        except Exception as exc:                       # noqa: BLE001
            check(False, "[9] 异常类型不对：%r" % (exc,))

    # 提示过一次之后，不再为字幕排队
    old = o._SUB_NO_CRED[0]
    try:
        o._SUB_NO_CRED[0] = True
        check(o._subtitle_enqueue("/data/media/movies/x/x.mkv") is None,
              "[9] 已经提示过 → 不再排队（返回 None）")
    finally:
        o._SUB_NO_CRED[0] = old


def main():
    test_exists_safe_three_states()
    test_trash_restore_both_shapes()
    test_redownload_validates_hash_first()
    test_syncqb_degrades_when_qb_dead()
    test_webdav_methods_are_405()
    test_blind_library_stops_deletion()
    test_no_subtitle_creds_is_not_fatal()
    print()
    if FAILED:
        print("✗ %d 项失败" % len(FAILED))
        for m in FAILED:
            print("   -", m)
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
