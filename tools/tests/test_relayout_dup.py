# -*- coding: utf-8 -*-
"""`relayout_by_source()` 在「同包内同名文件」上的表现（长测第 41 轮）。

背景：合集包里 `V-115/mp4_ (15).mp4` 这种泛型名在几十个子目录各一份（174 / 1403
两次误判都是它）。`relayout_by_source()` 用 `rel_of` 把「文件名 → 相对路径」建表，
这里如果按 basename 先到先得，同名的第二份会被指到第一份的落点上。
"""
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

STATE = tempfile.mkdtemp(prefix="rd-state-")
D1 = tempfile.mkdtemp(prefix="rd-d1-")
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


def mkvid(path, body):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + body)
    old = time.time() - 7200
    os.utime(path, (old, old))


def main():
    for sub in ("movies", "tv", "books", "music", "adult", "other"):
        os.makedirs(os.path.join(D1, "media", sub), exist_ok=True)
    open(os.path.join(D1, "media", "adult", ".keep"), "w").write("x")
    O._load_state()

    # 一个「合集包」：两个子目录里各有一个同名文件（内容不同）
    pack = os.path.join(D1, "downloads", "adult", "某合集2026")
    mkvid(os.path.join(pack, "A", "V-115.mp4"), b"AAAA" * 64)
    mkvid(os.path.join(pack, "B", "V-115.mp4"), b"BBBB" * 64)
    mkvid(os.path.join(pack, "C", "E02.mp4"), b"CCCC" * 64)
    os.utime(pack, (time.time() - 7200,) * 2)

    rec = O.organize_entry(pack, "adult")
    O._state["organized"][pack] = rec
    O._save_state()
    O._snap_refresh()
    print("[0] 先入库（平铺）")
    print("    records files:", [os.path.basename(f["to"]) for f in rec["files"]])
    check(len(rec["files"]) == 3, "三份都进库了（%d）" % len(rec["files"]))

    print("\n[1] 按下载源结构重排到 合集 下")
    r = O.relayout_by_source(pack, "合集")
    check(r.get("ok"), "relayout 成功（%r）" % (r.get("error"),))
    if not r.get("ok"):
        print()
        print("✗ 无法继续")
        return 1
    O._snap_refresh()
    rec2 = O._state["organized"][pack]
    tos = [os.path.normpath(f["to"]) for f in rec2["files"]]
    print("    重排后：")
    for t in tos:
        print("      -", os.path.relpath(t, os.path.join(D1, "media", "adult")))
    check(len(set(tos)) == 3, "三个落点互不相同（%d 个不同）" % len(set(tos)))
    check(all(os.path.exists(t) for t in tos), "三个落点都在盘上")
    rels = [os.path.relpath(t, os.path.join(D1, "media", "adult", "合集")) for t in tos]
    check("A/V-115.mp4" in [x.replace("\\", "/") for x in rels]
          and "B/V-115.mp4" in [x.replace("\\", "/") for x in rels],
          "同名文件各自回到自己的子目录（%r）" % (rels,))
    inos = [os.stat(t).st_ino for t in tos]
    check(len(set(inos)) == 3, "三个落点是三个不同的文件（inode 唯一）")
    # 内容校验：A 那份必须是 AAAA 开头
    bodies = {}
    for t in tos:
        with open(t, "rb") as fh:
            bodies[os.path.relpath(t, os.path.join(D1, "media", "adult", "合集")).replace("\\", "/")] = \
                fh.read()[4:8].decode("latin-1")
    check(bodies.get("A/V-115.mp4") == "AAAA", "A/V-115.mp4 里确实是 A 那份（%r）" % (bodies,))
    check(bodies.get("B/V-115.mp4") == "BBBB", "B/V-115.mp4 里确实是 B 那份（%r）" % (bodies,))

    print("\n[2] 再点一次（幂等）：应当回「结构一致，无需重建」")
    r2 = O.relayout_by_source(pack, "合集")
    check(not r2.get("ok"), "第二次不回 ok（%r）" % (r2.get("error"),))
    check("无需重建" in str(r2.get("error") or ""), "话术说清（%r）" % (r2.get("error"),))

    print("\n[3] 旧链接必须都摘掉（库里不留两份）")
    O.lib_drop()
    libdir = os.path.join(D1, "media", "adult")
    n = 0
    for dp, _dn, fns in os.walk(libdir):
        for fn in fns:
            if fn.endswith(".mp4"):
                n += 1
    check(n == 3, "媒体库下只有 3 个 mp4（实际 %d）" % n)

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
