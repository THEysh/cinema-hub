# -*- coding: utf-8 -*-
"""第 77 轮：台账里出现「畸形记录」时，对账/找漏还能不能出结果。

为什么要测：`organized.json` 是**长期累积**的状态文件，跨版本演进过好几次
（`files` 从名字列表变成 dict 列表、加了 `dropped`/`state`/`dest`/`naming`…）。
真实世界里它的坏法很朴素 —— 早版本的记录、写到一半被断电截断后的部分记录、
手工改过一处的记录。`_load_state()` 只校验了**顶层**（`organized` 是 dict、
`ignored` 是 str 列表），每条记录里的形状没人管。

这些记录会流进三条链：`dead_entries()`（只摘记录）、`missing_files()`（删源文件，
最危险）、对账/找漏卡（每页都会调）。任何一条链在畸形记录上抛异常，用户看到的就是
整张卡「出错了」或者一片空白 —— 而真正要删的东西一个都看不见。

不变量：
  1. 三条链都不许抛；
  2. 不许因为畸形记录就把**好记录**也跳过（否则真该清理的看不见）；
  3. 不许把畸形记录判成「可回收」—— 判不准的一律跳过，不许猜；
  4. 汇总里的数字与明细条数对得上。

跑法：python tools/tests/test_malformed_records.py
"""

import io
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_badrec_")
os.environ.update({
    "STATE_DIR": TMP, "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
    "SETTLE_SECONDS": "0", "STALE_GRACE": "0", "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
})

import organizer as o  # noqa: E402
import server as S     # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def mkvid(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"z" * 512)
    t = time.time() - 7200
    os.utime(path, (t, t))
    return os.path.normpath(path)


def setup():
    root = tempfile.mkdtemp(prefix="bad-", dir=TMP)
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
    return root, dl, media


def inject(root, dl, media):
    """一条**好的**记录（两集，库侧删掉一集 → 应该被回收通道看到）+
    五条各种畸形的记录。"""
    good = os.path.join(dl, "tv", "好剧")
    for i in (1, 2):
        mkvid(os.path.join(good, "好剧.S01E0%d.mkv" % i))
    t = time.time() - 7200
    os.utime(good, (t, t))
    rec = o.organize_entry(good, "tv")
    o._state["organized"][good] = rec
    # 库里删掉一集（模拟用户在 Jellyfin 删了）
    gone = [f["to"] for f in rec["files"]][1]
    os.remove(gone)

    tgt = os.path.join(media, "movies", "坏片 A", "坏片 A.mkv")
    mkvid(tgt)
    o._state["organized"].update({
        # files 里混着 None / 字符串 / to 是数字 / from 缺失
        "/downloads/tv/坏A": {"src": "坏A", "ok": True, "kind": "tv",
                              "files": [None, "x", {"to": 5}, {"from": "a.mkv"}],
                              "target": None},
        # ok 不是 bool、to 指向不存在的路径
        "/downloads/movies/坏B": {"src": "坏B", "ok": "yes", "kind": "movies",
                                  "files": [{"to": os.path.join(media, "movies", "无", "x.mkv"),
                                             "from": "x.mkv", "state": "ok"}],
                                  "target": os.path.join(media, "movies", "无", "x.mkv")},
        # files 是 None、target 是数字
        "/downloads/tv/坏C": {"src": "坏C", "files": None, "target": 123},
        # src 是 None、to 是 None、整条记录还是 dict
        "/downloads/tv/坏D": {"src": None, "ok": True,
                              "files": [{"to": None}, {"to": ""}], "target": ""},
        # 空记录
        "/downloads/tv/坏E": {},
        # to 是列表（旧版本曾有过的形状）
        "/downloads/tv/坏F": {"src": "坏F", "ok": True,
                              "files": [{"to": ["a.mkv", "b.mkv"]}], "target": [1]},
    })
    o._save_state()
    o._snap_refresh()



def dirty_scalars(root, dl, media):
    """第 80 轮：`ok` / `cat` / `jf_seen` / `files[].state` —— 下游按「真假 / 字符串」用的字段。"""
    print()
    print("[7] ok / cat / jf_seen / files[].state 的脏值（写路径吃的就是这几个）")
    pack = os.path.join(dl, "tv", "脏字段剧")
    for i in (1, 2):
        mkvid(os.path.join(pack, "脏字段剧.S01E0%d.mkv" % i))
    t = time.time() - 7200
    os.utime(pack, (t, t))
    rec = o.organize_entry(pack, "tv")
    o._state["organized"][pack] = rec
    rec["ok"] = "false"
    rec["cat"] = 123
    rec["jf_seen"] = ["x"]
    rec["files"] = [dict(rec["files"][0], state=123)] + rec["files"][1:]
    o._save_state(); o._snap_refresh()
    got = o._state["organized"][pack]
    check(got.get("ok") is False, "ok=\"false\" 归一成 False（不是被当成真的字符串）", got.get("ok"))
    check(got.get("cat") == "", "cat 是数字 → 空串", got.get("cat"))
    check(got.get("jf_seen") == "", "jf_seen 是列表 → 空串", got.get("jf_seen"))
    check(got["files"][0].get("state") == "ok", "files[].state 是数字 → ok", got["files"][0].get("state"))
    check(len(got["files"]) == 2, "同一批里好的那一条不受影响（2 个文件）", len(got["files"]))

    got["ok"] = "yes"
    o._snap_refresh()
    check(o._state["organized"][pack].get("ok") is True, "ok=\"yes\" 归一成 True")

    # 写路径：脏字段不许影响「只摘这一集」
    got = o._state["organized"][pack]
    got["cat"] = 7
    got["ok"] = "no"
    got["files"] = [dict(f, state=999) for f in got["files"]]
    o._save_state(); o._snap_refresh()
    last = o._state["organized"][pack]["files"][-1]["to"]
    out = o.ep_remove(pack, [os.path.basename(last)])
    check(out.get("ok") is True, "脏字段下 ep_remove 仍然成功", out.get("error"))
    check(not os.path.exists(last), "该摘的库内链接没了")
    check(os.path.exists(o._state["organized"][pack]["files"][-1]["to"]),
          "另一集还在（没连坐）")


def main():
    root, dl, media = setup()
    inject(root, dl, media)
    dirty_scalars(root, dl, media)

    print("[1] dead_entries()：不许抛，畸形记录不许进「可清理」清单")
    try:
        dead = o.dead_entries()
        check(isinstance(dead, list), "返回列表（%d 条）" % len(dead))
        bad = [d for d in dead if not isinstance(d.get("to"), str) or not d.get("to")]
        check(not bad, "清单里每条都有可用的 to（%r）" % (bad[:2],))
    except BaseException as exc:      # noqa: BLE001
        check(False, "dead_entries 抛了 %s: %s" % (type(exc).__name__, exc))

    print("[2] missing_files()：同上，而且好的那条必须被看见")
    try:
        miss = o.missing_files(include_orphans=False)
        check(isinstance(miss, list), "返回列表（%d 条）" % len(miss))
        good_hit = [m for m in miss if "好剧" in str(m.get("src") or "")]
        check(len(good_hit) == 1, "好剧被删的那一集被看见（%d 条）" % len(good_hit))
        weird = [m for m in miss if not isinstance(m.get("to"), str) or not m.get("to")]
        check(not weird, "畸形记录没有混进回收清单（%r）" % (weird[:2],))
    except BaseException as exc:      # noqa: BLE001
        check(False, "missing_files 抛了 %s: %s" % (type(exc).__name__, exc))

    print("[3] 好记录不受影响：回收通道只报那一集")
    try:
        prev = S.reclaim_preview(fresh=True)
        files = int(prev.get("files") or 0)
        check(files == 1, "可回收正好 1 个文件（实际 %d）" % files)
        check(int(prev.get("records") or 0) >= 1, "记录数 ≥ 1（%r）" % (prev.get("records"),))
    except BaseException as exc:      # noqa: BLE001
        check(False, "reclaim_preview 抛了 %s: %s" % (type(exc).__name__, exc))

    print("[4] 真实入口：从磁盘读回（_load_state）之后同样不许抛")
    import json as _json
    raw = {"organized": {
        "/downloads/tv/磁盘坏A": {"src": "磁盘坏A", "ok": True,
                                  "files": [None, {"to": None}, {"to": 7}], "target": None},
        "/downloads/tv/磁盘坏B": {"src": "磁盘坏B", "files": "不是列表"},
    }, "jf_ts": 0, "ignored": [], "bad_files": {}}
    io.open(o.STATE_FILE, "w", encoding="utf-8").write(_json.dumps(raw, ensure_ascii=False))
    o._load_state()
    o._snap_refresh()
    try:
        d = o.dead_entries()
        m = o.missing_files(include_orphans=True)
        check(isinstance(d, list) and isinstance(m, list),
              "读回畸形台账后两条链都正常（dead %d / miss %d）" % (len(d), len(m)))
        # ★ _org_items() 返回的是 [(key, rec)] 元组列表，不是 dict 列表
        check(all(isinstance(rec.get("files"), list) for _k, rec in o._org_items()),
              "规整后每条记录的 files 都是列表")
    except BaseException as exc:      # noqa: BLE001
        check(False, "读回畸形台账后抛了 %s: %s" % (type(exc).__name__, exc))

    print("ok=%d fail=%d" % (len(FAILED) and 0 or 0, len(FAILED)))
    print("失败项：%r" % (FAILED or None))
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
