# -*- coding: utf-8 -*-
"""库里那份被换成「同名但不同 inode」的文件（第三十八轮）。

真实来源：Jellyfin / 播放器 / 手工把某集换成别的版本；也可能重新下载写了新文件。
这时记录里的 `to` 还在，但我们那条硬链接已经没了（下载区那份 nlink 掉回 1）。

修复前：
  · `missing_files` / `dead_entries` / `check_stale` 三个通道都不报（`to` 存在）；
  · `ep_prune` / `delete_entries` 仍按路径 `os.remove()` —— 删掉的是**别人的文件**。

本文件钉住「别人的文件一律不删、只摘记录并标出来」，同时保证「是我们那份照旧删」。
"""
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

STATE = tempfile.mkdtemp(prefix="fl-state-")
D1 = tempfile.mkdtemp(prefix="fl-d1-")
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


def mkvid(path, body=b"x" * 1024):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + body)
    old = time.time() - 7200
    os.utime(path, (old, old))
    return os.path.normpath(path)


def fresh(tag, episodes=2):
    """建一个干净的包（每次换一个目录，避免上一条记录的 inode 干扰）。"""
    pack = os.path.join(D1, "downloads", "tv", "日番", "%s.某剧" % tag)
    for i in range(episodes):
        mkvid(os.path.join(pack, "%s.某剧.S01E0%d.mkv" % (tag, i + 1)))
    os.utime(pack, (time.time() - 7200,) * 2)
    rec = O.organize_entry(pack, "tv/日番")
    O._state["organized"][pack] = rec
    O._save_state()
    O._snap_refresh()
    return pack, O._state["organized"][pack]


def replace_lib_copy(to):
    """把库内那份换成「同名、不同 inode」的另一个文件（模拟被 Jellyfin/手工换掉）。"""
    os.unlink(to)
    with open(to, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"replacement" * 50)
    return os.stat(to)


def main():
    for sub in ("movies", "tv", "books", "music", "adult", "other"):
        os.makedirs(os.path.join(D1, "media", sub), exist_ok=True)
    open(os.path.join(D1, "media", "tv", ".keep"), "w").write("x")
    O._load_state()
    if not O.is_user_cat("tv/日番"):
        O.register_user_cat("tv/日番")

    print("[1] ep_prune：库里那份被换掉时，不许删别人的文件")
    pack, rec = fresh("prune")
    to1 = rec["files"][0]["to"]
    st_new = replace_lib_copy(to1)
    size = os.path.getsize(to1)
    O.lib_drop()
    r = O.ep_prune(pack, [to1])
    check(r.get("ok"), "ep_prune 成功（%r）" % (r.get("error"),))
    check(os.path.exists(to1), "那个文件还在（修复前会被删掉）")
    check(os.path.getsize(to1) == size, "内容原样（%d 字节）" % size)
    check(bool(r.get("foreign")), "返回值标出了「别人换过」（%r）" % (r.get("foreign"),))
    check(len(r.get("removed") or []) == 1, "记录里这一条照样摘掉了")
    O._snap_refresh()
    rec2 = O._state["organized"][pack]
    check(all(os.path.normpath(f["to"]) != os.path.normpath(to1) for f in rec2["files"]),
          "记录里已经没有这条")
    check(os.path.normpath(rec2.get("target") or "") != os.path.normpath(to1),
          "target 不再指向别人的文件（%r）" % (rec2.get("target"),))

    print("\n[2] ep_prune：是我们那份（同 inode）照旧删")
    pack, rec = fresh("prune2")
    O.lib_drop()          # 真实入口（/api/eps/prune）之前会清缓存，这里照做
    to2 = rec["files"][0]["to"]
    check(os.stat(to2).st_nlink == 2, "先确认是硬链接（nlink=2）")
    r2 = O.ep_prune(pack, [to2])
    check(r2.get("ok"), "ep_prune 成功")
    check(not os.path.exists(to2), "是我们那份 → 删掉了（行为不变）")
    check(not r2.get("foreign"), "没有误报「别人换过」")

    print("\n[3] delete_entries：三向删除时同样不碰别人的文件")
    pack, rec = fresh("del")
    to3 = rec["files"][0]["to"]
    replace_lib_copy(to3)
    O.lib_drop()
    res = O.delete_entries([pack])
    check(os.path.exists(to3), "被换掉的那份没被删（%r）" % (res.get("deleted"),))
    O._snap_refresh()
    check(O.get_entry(pack) is None, "记录已经清掉")

    print("\n[4] delete_entries：是我们那份照旧删干净")
    pack, rec = fresh("del2")
    O.lib_drop()
    to4 = [f["to"] for f in rec["files"]][0]
    res2 = O.delete_entries([pack])
    check(not os.path.exists(to4), "是我们那份 → 删掉了")
    check(pack in (res2.get("deleted") or []), "返回里记了删掉这条（%r）"
          % (res2.get("deleted"),))

    print("\n[5] _foreign_link 的三态")
    a = mkvid(os.path.join(D1, "downloads", "tv", "日番", "fl.a.mkv"))
    b = mkvid(os.path.join(D1, "media", "tv", "fl.b.mkv"), body=b"y" * 512)
    check(O._foreign_link(a, a) is False, "同一个 inode → False")
    check(O._foreign_link(a, b) is True, "不同 inode → True")
    check(O._foreign_link(a, "") is False, "没有对照物 → False（按老行为处理）")
    check(O._foreign_link("", a) is False, "路径为空 → False")
    check(O._foreign_link(os.path.join(D1, "不存在"), a) is False, "读不到 → False")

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
