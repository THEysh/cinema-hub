# -*- coding: utf-8 -*-
"""`renumber_episodes()`（集号回填）的三种形态（长测第 42 轮）。

不依赖入库命名，手工按「记录里存错名字」的历史状态构造，专测改集号本身。
"""
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

STATE = tempfile.mkdtemp(prefix="rg-state-")
D1 = tempfile.mkdtemp(prefix="rg-d1-")
os.environ.update({
    "STATE_DIR": STATE, "D1_ROOT": D1, "D2_ROOT": "", "FINDER_DISKS": D1,
    "SETTLE_SECONDS": "0", "SCAN_INTERVAL": "3600", "STALE_GRACE": "0",
    "TMDB_API_KEY": "", "QB_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
    "TRASH_DIR": os.path.join(D1, ".trash"),
})
import organizer as O  # noqa: E402

O.notify_jellyfin = lambda *a, **k: False
FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def mkvid(path, body=b"x" * 512):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + body)
    old = time.time() - 7200
    os.utime(path, (old, old))


def build(pack_name, entries, season_dir="Season 21"):
    """entries: [(源文件名, 库内错误名字, 内容)]；返回 (pack, rec)。"""
    pack = os.path.join(D1, "downloads", "tv", pack_name)
    show = "某剧"
    files, rows = [], []
    for src_name, wrong_name, body in entries:
        src = os.path.join(pack, src_name)
        mkvid(src, body)
        to = os.path.join(D1, "media", "tv", show, season_dir, wrong_name)
        os.makedirs(os.path.dirname(to), exist_ok=True)
        os.link(src, to)         # 库里那份必须是硬链接（同一 inode），才是真实形态
        files.append({"from": src_name, "to": to, "state": "ok"})
        rows.append((src, to))
    os.utime(pack, (time.time() - 7200,) * 2)
    rec = {"src": pack_name, "category": "tv", "kind": "tv", "ok": True,
           "ts": time.time(), "files": files, "hash": "",
           "target": files[0]["to"], "dropped": [],
           "dest": os.path.join(D1, "media", "tv")}
    O._state["organized"][pack] = rec
    O._save_state()
    O._snap_refresh()
    return pack, rec


def main():
    for sub in ("movies", "tv", "books", "music", "adult", "other"):
        os.makedirs(os.path.join(D1, "media", sub), exist_ok=True)
    open(os.path.join(D1, "media", "tv", ".keep"), "w").write("x")
    O._load_state()
    O._tmdb_season_layout = lambda tid: [(s, 892 if s == 21 else 60) for s in range(1, 22)]

    print("[1] 库里写着 E03/E04，源文件名是 S21E894/S21E895（绝对集号）")
    pack, rec = build("某剧.S21", [
        ("某剧.S21E894.mkv", "某剧 S21E03.mkv", b"EP894"),
        ("某剧.S21E895.mkv", "某剧 S21E04.mkv", b"EP895"),
    ])
    dry = O.renumber_episodes(pack)
    print("    dry-run:", {k: dry.get(k) for k in ("ok", "changed", "note", "error")})
    print("    plan:", [(x["from"], "→", x["to"]) for x in (dry.get("plan") or [])])
    check(dry.get("ok"), "dry-run 成功（%r）" % (dry.get("error"),))
    check((dry.get("changed") or 0) == 2, "计划改 2 个（实际 %r）" % (dry.get("changed"),))
    names = [x["to"] for x in (dry.get("plan") or [])]
    check(any("E894" in n for n in names), "目标用源文件的真集号（%r）" % (names,))
    check(not os.path.exists(os.path.join(D1, "media", "tv", "某剧", "Season 21", "某剧 S21E894.mkv")),
          "dry-run 不动盘")

    r = O.renumber_episodes(pack, apply=True)
    check(r.get("ok"), "apply 成功（%r）" % (r.get("error"),))
    O._snap_refresh()
    rec2 = O._state["organized"][pack]
    tos = [f["to"] for f in rec2["files"]]
    print("    改完:", [os.path.basename(t) for t in tos])
    check(all(os.path.exists(t) for t in tos), "新名字都在盘上")
    check(all(os.stat(t).st_nlink == 2 for t in tos), "仍是硬链接（nlink=2）")
    check(all("E894" in t or "E895" in t for t in tos), "名字都换成真集号（%r）"
          % ([os.path.basename(t) for t in tos],))
    bodies = []
    for t in tos:
        with open(t, "rb") as fh:
            bodies.append(fh.read()[4:9])
    check(sorted(bodies) == [b"EP894", b"EP895"], "内容各是各的（%r）" % (bodies,))

    print("\n[2] 两个文件映射到同一个新名字：整批拒绝、盘上不动")
    pack2, rec3 = build("撞名剧.S01", [
        ("撞名剧.S01E01.mkv", "撞名剧 S01E01 1080p.mkv", b"AAA"),
        ("撞名剧.S01E01.HDR.mkv", "撞名剧 S01E01 HDR.mkv", b"BBB"),
    ], season_dir="Season 01")
    # 让两个「源名」都解析成第 1 集、库内名字也都能改成同一个目标名
    rec3["files"][1]["from"] = "撞名剧.S01E01.mkv"
    pack2b = pack2
    O._state["organized"][pack2b] = rec3
    O._save_state()
    O._snap_refresh()
    snap = {}
    for f in rec3["files"]:
        if os.path.exists(f["to"]):
            snap[f["to"]] = open(f["to"], "rb").read()[4:9]
    r2 = O.renumber_episodes(pack2b, apply=True)
    print("    result:", {k: r2.get(k) for k in ("ok", "changed", "error", "conflicts")})
    check(not (r2.get("ok") and (r2.get("changed") or 0) > 1),
          "不会把两份都改成一个名字（changed=%r）" % (r2.get("changed"),))
    after = {}
    for p in snap:
        if os.path.exists(p):
            after[p] = open(p, "rb").read()[4:9]
    check(after == snap, "已有的库内文件内容没被串（%r）" % (after,))

    print("\n[3] 目标名被别人（同名不同 inode）占着：整批拒绝，不改成指向别人")
    pack3, rec4 = build("占位剧.S01", [
        ("占位剧.S01E05.mkv", "占位剧 S01E02.mkv", b"OURS"),
    ], season_dir="Season 01")
    dst = os.path.join(os.path.dirname(rec4["files"][0]["to"]), "占位剧 S01E05.mkv")
    with open(dst, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"FOREIGN" * 32)
    r3 = O.renumber_episodes(pack3, apply=True)
    print("    result:", {k: r3.get(k) for k in ("ok", "error", "conflicts", "changed")})
    check(not r3.get("ok"), "没有假装成功（ok=%r）" % (r3.get("ok"),))
    with open(dst, "rb") as fh:
        check(fh.read()[4:11] == b"FOREIGN", "别人的文件原样")
    O._snap_refresh()
    rec5 = O._state["organized"][pack3]
    check(os.path.normpath(rec5["files"][0]["to"]) ==
          os.path.normpath(rec4["files"][0]["to"]), "记录没改指向别人的文件")

    print()
    if FAILED:
        print("✗ %d 项失败" % len(FAILED))
        for m in FAILED:
            print("   -", m)
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(STATE, ignore_errors=True)
        shutil.rmtree(D1, ignore_errors=True)
