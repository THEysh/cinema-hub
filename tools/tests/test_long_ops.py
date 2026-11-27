# -*- coding: utf-8 -*-
"""长事务的「用户看得见」契约（长期测试第三十七轮）。

用户点一次「立即整理」，等几秒，看到「新入库 0 项」——他会以为坏了。
可实际原因常常是**文件刚变动过**：qB 刚写完、还在复制、或者上层目录刚被改过，
按「45 秒稳一稳」的规矩这一轮先跳过（`SETTLE_SECONDS`）。

这轮钉住两件事：
  1. 跳过要**说得出原因**（`/api/organize` 回 `pending`，前端据此说人话）；
  2. 大包（几百个文件）别慢到让人以为死机（本机 400 文件约 1 秒；给 20 秒上限，
     防止哪天又退回「每个文件 stat 一次」的量级）。

跑法：python tools/tests/test_long_ops.py
"""

import json
import os
import sys
import tempfile
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_long_")
os.environ.update({
    "STATE_DIR": TMP, "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
    "FINDER_USER": "u", "FINDER_PASS": "p", "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
    "SETTLE_SECONDS": "45", "STALE_GRACE": "0",
})

import organizer as o                                          # noqa: E402
import server                                                  # noqa: E402

from http.server import ThreadingHTTPServer                    # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def mkvid(path, aged=True):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"w" * 512)
    if aged:
        t = time.time() - 7200
        os.utime(path, (t, t))
    return os.path.normpath(path)


def fresh(aged=True, episodes=3):
    root = tempfile.mkdtemp(prefix="r-", dir=TMP)
    dl = os.path.join(root, "downloads")
    media = os.path.join(root, "media")
    o.DISKS[:] = [{"id": "d1", "root": root, "label": "d1"}]
    o.DISK_DL.clear()
    o.DISK_DL["d1"] = dl
    o.DISK_TEMP.clear()
    o.DISK_TEMP["d1"] = os.path.join(root, "temp_dl")
    for k in ("tv", "movies", "adult", "other", "books", "music"):
        o.KIND_DIRS[k] = os.path.join(media, k)
        os.makedirs(o.KIND_DIRS[k], exist_ok=True)
    o.DL_DIR = dl
    o.STATE_FILE = os.path.join(root, "organized.json")
    o.TRASH_DIR = os.path.join(root, ".trash")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}
    o._miss.clear()
    o.set_disk_walker(lambda roots: (
        {os.path.normpath(os.path.join(dp, f)) for r in roots
         for dp, _d, fs in os.walk(r) for f in fs}, []))
    o.lib_drop()
    open(os.path.join(media, "tv", ".keep"), "w").write("x")
    pack = os.path.join(dl, "tv", "某剧")
    for i in range(episodes):
        mkvid(os.path.join(pack, "某剧.S01E0%d.mkv" % (i + 1)), aged=aged)
    if aged:
        t = time.time() - 7200
        os.utime(pack, (t, t))
    return root, pack


def http_login(port):
    import http.client
    body = urllib.parse.urlencode({"user": "u", "pass": "p"}).encode()
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    c.request("POST", "/login", body=body,
              headers={"Content-Type": "application/x-www-form-urlencoded",
                       "Origin": "http://127.0.0.1:%d" % port})
    r = c.getresponse()
    r.read()
    ck = (r.getheader("Set-Cookie") or "").split(";")[0]
    c.close()
    return ck


def http_post(port, ck, path):
    import http.client
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    c.request("POST", path, body=b"{}",
              headers={"Content-Type": "application/json", "Cookie": ck,
                       "Origin": "http://127.0.0.1:%d" % port})
    r = c.getresponse()
    out = r.read()
    c.close()
    return r.status, out


def main():
    print("[1] 刚变动过的包：跳过要说得出原因")
    root, _pack = fresh(aged=False, episodes=3)
    added = o.scan_once(force=True)
    check(len(added) == 0, "这一轮确实没入库（%d）" % len(added))
    check(o.scan_pending() == 1, "并且记下了「1 个包刚变动过」", o.scan_pending())

    print("\n[2] 稳过的包：正常入库，且不再计 pending")
    root, _pack = fresh(aged=True, episodes=3)
    added = o.scan_once(force=True)
    check(len(added) == 1, "入库 1 条（%d）" % len(added))
    check(o.scan_pending() == 0, "pending 归零", o.scan_pending())

    print("\n[3] 一老一新混合：两个计数互不干扰")
    root, _pack = fresh(aged=True, episodes=2)
    newish = os.path.join(root, "downloads", "tv", "某剧2")
    mkvid(os.path.join(newish, "某剧2.S01E01.mkv"), aged=False)
    added = o.scan_once(force=True)
    check(len(added) == 1, "老的那个入库了（%d）" % len(added))
    check(o.scan_pending() == 1, "新的那个记成 pending（%d）" % o.scan_pending())

    print("\n[4] /api/organize 把原因带出去")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    ck = http_login(port)
    root, _pack = fresh(aged=False, episodes=2)
    st, out = http_post(port, ck, "/api/organize")
    j = json.loads(out) if out else {}
    check(st == 200 and j.get("ok") is True, "接口 200（%s）" % st)
    check(j.get("count") == 0 and j.get("pending") == 1,
          "回 {count:0, pending:1}（%r / %r）" % (j.get("count"), j.get("pending")))
    srv.shutdown()
    srv.server_close()

    print("\n[5] 前端据此说人话")
    html = open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    check("d.pending" in html, "前端读了 pending 字段")
    check("个包刚变动过" in html, "并且说清了「刚变动过、等 45 秒」")
    check("新入库 0 项（下载区没有新内容）" in html, "真空的时候另有一套话")
    check("3000" not in html.split("d.pending")[1][:200], "这类提示不是 3 秒一闪而过")

    print("\n[6] 大包别慢到让人以为死机（400 个文件）")
    root, pack = fresh(aged=True, episodes=400)
    t0 = time.time()
    rec = o.organize_entry(pack, "tv")
    took = time.time() - t0
    check(rec and len(rec.get("files") or []) == 400,
          "400 个文件都入库了（%d）" % len((rec or {}).get("files") or []))
    check(took < 20.0, "耗时 %.2f 秒（上限 20 秒）" % took)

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
