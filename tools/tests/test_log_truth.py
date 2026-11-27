# -*- coding: utf-8 -*-
"""日志说的和实际发生的是不是一件事（第三十四轮）。

半年后排查问题全靠这些日志。如果日志里的数字跟磁盘/台账对不上，它比没有日志更糟 ——
人会照着错数字做判断（2026-11-17 那次就是照着「摘除 284 集」才发现名字匹配的锅）。

这里把几条最关键的日志钉住：日志里的每个数字都要等于真实变化。
"""
import contextlib
import io
import os
import re
import sys
import tempfile
import time

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = tempfile.mkdtemp(prefix="logt-state-")
D1 = tempfile.mkdtemp(prefix="logt-d1-")
os.environ.update({
    "STATE_DIR": STATE, "D1_ROOT": D1, "D2_ROOT": "", "FINDER_DISKS": D1,
    "SETTLE_SECONDS": "0", "SCAN_INTERVAL": "3600", "STALE_GRACE": "0",
    "TMDB_API_KEY": "", "QB_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
    "TRASH_DIR": os.path.join(D1, ".trash"),
})
sys.path.insert(0, TOOLS)

import organizer as O  # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


@contextlib.contextmanager
def logs():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        yield buf


def mkvid(path, n=1024):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"x" * n)
    old = time.time() - 7200
    os.utime(path, (old, old))
    return os.path.normpath(path)


def setup():
    for sub in ("movies", "tv", "books", "music", "adult", "other"):
        os.makedirs(os.path.join(D1, "media", sub), exist_ok=True)
    open(os.path.join(D1, "media", "tv", ".keep"), "w").write("x")
    O._load_state()
    if not O.is_user_cat("tv/日番"):
        O.register_user_cat("tv/日番")
    pack = os.path.join(D1, "downloads", "tv", "日番", "某剧")
    for n in ("某剧.S01E01.mkv", "某剧.S01E02.mkv"):
        mkvid(os.path.join(pack, n))
    os.utime(pack, (time.time() - 7200,) * 2)
    with logs() as b:
        rec = O.organize_entry(pack, "tv/日番")
    O._state["organized"][pack] = rec
    O._save_state()
    O._snap_refresh()
    return pack, b.getvalue()


def files_of(pack):
    rec = O.get_entry(pack) or {}
    return rec.get("files") or []


def main():
    pack, first = setup()
    print("[1] 首次入库的日志：说几个文件，记录里就几个")
    m = re.search(r"逐集命名：(\d+)/(\d+) 个文件", first)
    check(bool(m), "首次入库打了「逐集命名：N/M 个文件」", first.strip().splitlines()[-1][:60])
    if m:
        check(m.group(1) == m.group(2), "N/M 自洽（%s/%s）" % (m.group(1), m.group(2)))
        check(int(m.group(2)) == len(files_of(pack)),
              "日志说 %s 个，记录里 %d 个" % (m.group(2), len(files_of(pack))))

    print("\n[2] 补集：日志说「增量入库 N 个（此前 M 个）」")
    pack2 = os.path.join(D1, "downloads", "tv", "日番", "某剧")
    mkvid(os.path.join(pack2, "某剧.S01E03.mkv"))
    os.utime(pack2, (time.time() - 7200,) * 2)
    with logs() as b:
        O._topup_entry(pack2, O.get_entry(pack2))
    txt = b.getvalue()
    m = re.search(r"增量入库 (\d+) 个文件（.*?此前 (\d+) 个", txt)
    check(bool(m), "打了「增量入库 N 个（… 此前 M 个）」", txt.strip()[:70])
    if m:
        n, before = int(m.group(1)), int(m.group(2))
        check(n == 1, "新增 1 个（日志 %d）" % n)
        check(before + n == len(files_of(pack2)),
              "此前 %d + 新增 %d == 记录里 %d" % (before, n, len(files_of(pack2))))

    print("\n[3] 摘掉一集：日志说「摘除 N 集、记录剩余 M 个」")
    before = len(files_of(pack2))
    with logs() as b:
        O.ep_remove(pack2, ["某剧 S01E03.mkv"])
    txt = b.getvalue()
    m = re.search(r"摘除 (\d+) 集（.*?），记录剩余 (\d+) 个", txt)
    check(bool(m), "打了「摘除 N 集…记录剩余 M 个」", txt.strip()[:70])
    if m:
        n, rest = int(m.group(1)), int(m.group(2))
        check(n == 1, "摘了 1 集（日志 %d）" % n)
        check(rest == before - n, "剩余 %d == %d - %d" % (rest, before, n))
        check(rest == len(files_of(pack2)), "且等于记录里真实剩余 %d" % len(files_of(pack2)))

    print("\n[4] 回收（进回收站）：日志说「回收 N 个文件、摘记录 M 条、剩余 K 个」")
    # 造「库侧文件没了、下载区源还在」的一集
    season = os.path.join(D1, "media", "tv", "日番", "某剧", "Season 01")
    victim = os.path.join(season, "某剧 S01E02.mkv")
    check(os.path.exists(victim), "先确认这一集在库里", victim)
    os.remove(victim)
    O.lib_drop() if hasattr(O, "lib_drop") else None
    O._LIB_CACHE["at"] = 0.0 if isinstance(getattr(O, "_LIB_CACHE", None), dict) else None
    items = [x for x in O.missing_files(include_orphans=False) if x["src"] == "某剧"]
    check(len(items) >= 1, "找得到可回收的 1 个文件", len(items))
    before = len(files_of(pack2))
    with logs() as b:
        res = O.reclaim("某剧", items, trash=True)
    txt = b.getvalue()
    m = re.search(r"回收 (\d+) 个文件（.*?），摘记录 (\d+) 条，剩余 (\d+) 个", txt)
    check(bool(m), "打了「回收 N 个文件…摘记录 M 条，剩余 K 个」", txt.strip()[:80])
    if m:
        n, pruned, rest = int(m.group(1)), int(m.group(2)), int(m.group(3))
        trash = res.get("trash") or {}
        check(n == int(res.get("deleted") or 0), "文件数 %d == 真删/移走的 %d"
              % (n, int(res.get("deleted") or 0)))
        check(pruned == len(res.get("removed") or []), "记录条数 %d == 真摘的 %d"
              % (pruned, len(res.get("removed") or [])))
        check(rest == len(files_of(pack2)), "剩余 %d == 记录里 %d"
              % (rest, len(files_of(pack2))))
        check(rest == before - pruned, "剩余 %d == 之前 %d - 摘掉 %d"
              % (rest, before, pruned))
        if trash.get("batch"):
            bdir = os.path.normpath(os.path.join(D1, ".trash", trash["batch"]))
            on_disk = [x for x in os.listdir(bdir) if not x.startswith("manifest.")] \
                if os.path.isdir(bdir) else []
            check(len(on_disk) == n, "回收站里真有 %d 个文件（日志说 %d）"
                  % (len(on_disk), n))

    print("\n[5] 过期清理的日志：说 N 个文件就 N 个")
    with logs() as b:
        O.trash_sweep(force=True)      # 还没过期，应当什么都不打
    check("回收站清掉一批" not in b.getvalue(), "没到期的批次不报「清掉」")
    old = os.path.join(D1, ".trash", "20200101-000000")
    mkvid(os.path.join(old, "a.mkv"))
    eight = time.time() - 30 * 86400
    os.utime(old, (eight, eight))
    with logs() as b:
        n = O.trash_sweep(force=True)
    txt = b.getvalue()
    m = re.search(r"回收站清掉一批：.*?（(\d+) 个文件", txt)
    check(n == 1 and bool(m), "清掉 1 批且打了日志", txt.strip()[:70])
    if m:
        check(int(m.group(1)) == 1, "日志说有 1 个文件", m.group(1))

    print("\n[6] 什么都没做的时候不许打「做了」的日志")
    with logs() as b:
        r = O.ep_remove(pack2, ["不存在的集.mkv"])
    txt = b.getvalue()
    check(not re.search(r"摘除 \d+ 集", txt), "摘不到东西就不报「摘除 N 集」",
          txt.strip()[:60] or "（无输出）")
    check(r.get("ok") in (False, None) or r.get("removed") in ([], 0),
          "并且如实回报没摘到（%r）" % (r.get("ok"),))

    print()
    if FAILED:
        print("✗ %d 项失败" % len(FAILED))
        for m2 in FAILED:
            print("   -", m2)
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
