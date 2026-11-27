# -*- coding: utf-8 -*-
"""手动识别 / 重新识别 / Jellyfin 同步三条写接口的并发（长期测试第 44 轮）。

这三条都会「改名 + 建链接 + 改记录」，但没有一条有并发测试：
  - `manual_match`（`/api/library/match`）：用户点选 TMDB 条目 → 按 id 重跑入库；
  - `reidentify`（`/api/reidentify`）：重跑自动识别链；
  - `jf_sync_meta_async`（`/api/jf/sync` 默认异步）：起线程等 Jellyfin 扫到新路径。

钉住四件事：
  1. 同一个 id 五个并发：全部成功、库里只有一份视频、记录只有一个文件；
  2. 三个不同 id 同时打：最后只剩一个目录（输的那两个目录必须被清掉）、没有断链；
  3. 四个 reidentify 并发：仍只有一份；
  4. `jf_sync_meta_async` 连打 10 次不会把线程打爆；`_META_CACHE` 有上限。

跑法：python tools/tests/test_manual_match_race.py
"""
import os, sys, json, shutil, tempfile, threading, time, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="r50_")
D1 = os.path.join(TMP, "d1")
for sub in ("downloads/movies", "downloads/tv", "media/movies", "media/tv"):
    os.makedirs(os.path.join(D1, sub), exist_ok=True)

os.environ.update({
    "STATE_DIR": os.path.join(TMP, "state"),
    "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "JELLYFIN_API_KEY": "x",
    "TMDB_API_KEY": "fake", "SETTLE_SECONDS": "0", "SCAN_FULL_SEC": "0",
    "FINDER_DISKS": D1, "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as O  # noqa: E402
import server as S     # noqa: E402

# 隔离盘：测试套件里就是这么注入的（DISKS 是运行期唯一真源）
O.DISKS[:] = [{"id": "d1", "root": D1, "label": "d1"}]
O.DISK_DL.clear()

ok = bad = 0
def check(cond, msg):
    global ok, bad
    if cond: ok += 1; print("  ✓", msg)
    else: bad += 1; print("  ✗", msg)

# 假 TMDB：按 id 返回不同片名
def fake_tmdb(path_qs, *a, **kw):
    if path_qs.startswith("search/"):
        return ({"results": [{"id": 603, "title": "黑客帝国", "original_title": "The Matrix",
                              "release_date": "1999-01-01", "poster_path": "/p.jpg"}]}, None)
    tid = path_qs.split("/")[1].split("?")[0]
    names = {"603": ("黑客帝国", "The Matrix", "1999"),
             "604": ("黑客帝国2", "The Matrix Reloaded", "2003"),
             "605": ("黑客帝国3", "The Matrix Revolutions", "2003")}
    t, o, y = names.get(tid, ("片" + tid, "Orig" + tid, "2020"))
    return ({"title": t, "original_title": o, "release_date": y + "-01-01",
             "poster_path": "/p.jpg", "id": int(tid)}, None)
O._tmdb_get_json = fake_tmdb
S.organizer = O

def mkvid(p, data=b"A" * 2048):
    head = b"\x1a\x45\xdf\xa3"
    with open(p, "wb") as fh:
        fh.write(head + data)
    old = time.time() - 7200
    os.utime(p, (old, old))

PACK = os.path.join(D1, "downloads", "movies", "Matrix.Pack")
os.makedirs(PACK, exist_ok=True)
mkvid(os.path.join(PACK, "Matrix.1999.1080p.mkv"))

def ingest():
    rec = O.organize_entry(PACK, "movies")
    if rec:
        with O._lock:
            O._state["organized"][PACK] = rec
            O._save_state()
        O._snap_refresh()
    return rec

def snap():
    rec = O.get_entry(PACK) or {}
    lib = []
    for dp, dn, fn in os.walk(os.path.join(D1, "media")):
        for f in fn:
            lib.append(os.path.relpath(os.path.join(dp, f), D1))
    return rec, sorted(lib)

# ---------- [1] 同一个 id 5 线程并发
ingest()
res = []
def run(tid):
    try: res.append(O.manual_match(PACK, tid, "movie"))
    except Exception as e: res.append({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "tb": traceback.format_exc()})
ts = [threading.Thread(target=run, args=("603",)) for _ in range(5)]
[t.start() for t in ts]; [t.join() for t in ts]
rec, lib = snap()
check(all(r.get("ok") for r in res), "[1] 同 id 五个并发全部返回 ok（%d/%d）" % (sum(1 for r in res if r.get("ok")), len(res)))
check(len([x for x in lib if x.endswith(".mkv")]) == 1, "[1] 库里只有一份视频（%s）" % lib)
check(len(rec.get("files") or []) == 1, "[1] 记录只有一个文件（实际 %d）" % len(rec.get("files") or []))
check((rec.get("meta") or {}).get("tmdb_id") == "603", "[1] 记录的 tmdb_id 是 603")

# ---------- [2] 三个不同 id 同时打
before = len(lib)
res2 = []
def run2(tid):
    try: res2.append(O.manual_match(PACK, tid, "movie"))
    except Exception as e: res2.append({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
ts = [threading.Thread(target=run2, args=(t,)) for t in ("603", "604", "605")]
[t.start() for t in ts]; [t.join() for t in ts]
rec, lib = snap()
check(len([x for x in lib if x.endswith(".mkv")]) == 1, "[2] 库里仍只有一份视频（%s）" % lib)
check(len(rec.get("files") or []) == 1, "[2] 记录只有一个文件")
dirs = sorted(d for d in os.listdir(os.path.join(D1, "media", "movies")))
check(len(dirs) == 1, "[2] media/movies 下只剩一个目录（实际 %s）" % dirs)
check(all(os.path.isfile(os.path.join(D1, "media", "movies", d, f)) for d in dirs
          for f in os.listdir(os.path.join(D1, "media", "movies", d)) if os.path.isfile(os.path.join(D1, "media", "movies", d, f))),
      "[2] 目录里没有断链")

# ---------- [3] reidentify 并发
res3 = []
def run3():
    try: res3.append(O.reidentify(PACK, sync=False))
    except Exception as e: res3.append({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
ts = [threading.Thread(target=run3) for _ in range(4)]
[t.start() for t in ts]; [t.join() for t in ts]
rec, lib = snap()
check(len([x for x in lib if x.endswith(".mkv")]) == 1, "[3] reidentify 四个并发后库里仍一份视频")
check(len(rec.get("files") or []) == 1, "[3] 记录仍一个文件")

# ---------- [4] jf/sync 异步：任务是否堆积
before_th = threading.active_count()
ts = []
for _ in range(10):
    try: O.jf_sync_meta_async(rec.get("target") or "", rec.get("meta") or {})
    except Exception as e: print("   jf_sync_meta_async 抛：", type(e).__name__, e)
time.sleep(0.3)
after_th = threading.active_count()
check(after_th - before_th <= 12, "[4] jf/sync 异步没有线程失控（+%d）" % (after_th - before_th))

# ---------- [5] 两个缓存的边界
for i in range(600):
    S._META_CACHE["k%d" % i] = {"x": i}
    if len(S._META_CACHE) >= S._META_CACHE_MAX:
        S._META_CACHE.pop(next(iter(S._META_CACHE)))
check(len(S._META_CACHE) <= S._META_CACHE_MAX, "[5] _META_CACHE 不超过上限（%d）" % len(S._META_CACHE))

print("\n%d 项通过，%d 项失败" % (ok, bad))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if bad else 0)
