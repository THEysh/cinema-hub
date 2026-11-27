# -*- coding: utf-8 -*-
"""集级「摘掉 → 收回」的完整回路（第二十九轮新增）。

为什么单独立一个文件：这条回路**从来没有被测过**（`grep ep_restore tools/tests` 一个都
没有），而它恰恰有一个只在「下载区名字 ≠ 库里名字」时才会暴露的缺陷 —— 而这正是所有
剧集的常态（`某剧.S01E02.mkv` → `某剧 S01E02.mkv`）：

- `ep_remove` 只把下载区名字写进 `dropped`；
- 用户在界面上「收回」传的是**库里那个名字**；
- 于是 `ep_restore` 回「这几集不在「已移出」名单里」，永远收不回来。

修法：`dropped` 里两种名字都记；`ep_restore` 按归一化键（去分隔符）清别名。
"""
import io
import json
import os
import sys
import tempfile
import time

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = tempfile.mkdtemp(prefix="epc-state-")
D1 = tempfile.mkdtemp(prefix="epc-d1-")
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


def mkvid(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"x" * 1024)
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
    rec = O.organize_entry(pack, "tv/日番")
    O._state["organized"][pack] = rec
    O._save_state()
    O._snap_refresh()
    return pack


def season_dir():
    return os.path.join(D1, "media", "tv", "日番", "某剧", "Season 01")


def main():
    pack = setup()
    key = O.find_key(pack)
    rec = O._state["organized"][key]
    check(len(rec["files"]) == 2, "入库两集（%d）" % len(rec["files"]))
    check(sorted(os.listdir(season_dir())) == ["某剧 S01E01.mkv", "某剧 S01E02.mkv"],
          "库里名字被改写了（点 → 空格）：%r" % (sorted(os.listdir(season_dir())),))

    print("\n[1] 摘掉一集：dropped 里两种名字都要有")
    r = O.ep_remove(pack, ["某剧 S01E02.mkv"])
    check(r.get("ok"), "摘掉成功（%r）" % (r.get("ok"),))
    rec = O._state["organized"][key]
    drop = rec.get("dropped") or []
    check("某剧.S01E02.mkv" in drop, "记下了下载区名字（发布名）", drop)
    check("某剧 S01E02.mkv" in drop, "也记下了库里的名字", drop)
    check(not os.path.exists(os.path.join(season_dir(), "某剧 S01E02.mkv")), "库里那份没了")

    print("\n[2] 用「库里的名字」收回：必须真的补回来")
    r = O.ep_restore(pack, ["某剧 S01E02.mkv"])
    check(r.get("ok"), "收回成功（%r）" % (r,))
    check(r.get("relinked") is True, "真的补链了（relinked=%r）" % (r.get("relinked"),))
    O._snap_refresh()
    rec = O._state["organized"][key]
    check(len(rec["files"]) == 2, "记录回到两集（%d）" % len(rec["files"]))
    check(rec.get("dropped") in ([], None), "dropped 清干净（%r）" % (rec.get("dropped"),))
    check(sorted(os.listdir(season_dir())) == ["某剧 S01E01.mkv", "某剧 S01E02.mkv"],
          "库里也回到两集（%r）" % (sorted(os.listdir(season_dir())),))

    print("\n[3] 用「下载区的名字」收回也认（两个别名都能对）")
    O.ep_remove(pack, ["某剧 S01E01.mkv"])
    r2 = O.ep_restore(pack, ["某剧.S01E01.mkv"])
    check(r2.get("ok") and r2.get("relinked"), "按发布名收回也行（%r）" % (r2,))
    O._snap_refresh()
    check(len(O._state["organized"][key]["files"]) == 2, "记录仍是两集")

    print("\n[4] 收回一个**没摘过**的集：如实说，不许假装成功")
    r3 = O.ep_restore(pack, ["某剧 S01E09.mkv"])
    check(r3.get("ok") is False, "回 ok=False（%r）" % (r3.get("ok"),))
    check("移出" in (r3.get("error") or ""), "原因说清是「不在已移出名单里」（%r）" % (r3.get("error"),))

    print("\n[5] ep_prune（按路径摘）同样要记两种名字")
    to2 = [f["to"] for f in O._state["organized"][key]["files"]
           if os.path.basename(f["to"]) == "某剧 S01E02.mkv"][0]
    r4 = O.ep_prune(pack, [to2])
    check(r4.get("ok"), "按路径摘成功")
    drop = O._state["organized"][key].get("dropped") or []
    check("某剧 S01E02.mkv" in drop and "某剧.S01E02.mkv" in drop,
          "dropped 里两种名字都在（%r）" % (drop,))
    r5 = O.ep_restore(pack, ["某剧 S01E02.mkv"])
    check(r5.get("ok") and r5.get("relinked"), "再收回也成功（%r）" % (r5,))

    print("\n[6] 归一化键：空格/点/下划线/连字符都算同一个名字")
    keys = {O._name_key(n) for n in ("某剧 S01E02.mkv", "某剧.S01E02.mkv",
                                     "某剧_S01E02.MKV", "某剧-s01e02.mkv")}
    check(len(keys) == 1, "四种写法归一成同一个键（%r）" % (keys,))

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
