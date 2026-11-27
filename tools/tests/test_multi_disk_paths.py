#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多盘下的「条目路径」判定：第二块盘上的条目也要能被移动 / 删除 / 管集。

背景（2026-11-20 长期测试第十一轮）：`_is_entry_path()` 是删除与移动路径的最后一道闸，
它原来只认 `DL_DIR`（**d1** 的 downloads）。于是第二块盘上的条目：

    find_key("/data/d2/downloads/tv/xxx")  →  ""
    /api/relocate、/api/delete、集管理      →  「未找到该条目的入库记录」

而现在（2026-11-05 起）扫描器是按 `DISKS` 逐盘扫的，d2 上的条目本来就会入台账 ——
也就是说「d2 一有内容，这几个按钮就全废」。

安全边界不该按「第几块盘」划，而该按「是不是某块盘的 downloads 下的一个条目」划。
本测试同时钉住**不能放宽的部分**：媒体库根、分类目录、下载根本身、穿越路径一律拒绝。

跑法：python tools/tests/test_multi_disk_paths.py
"""

import os
import sys
import time
import shutil
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_md_")
os.environ["STATE_DIR"] = os.path.join(TMP, "state")
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer          # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  → " + str(extra)) if extra and not cond else ""))


def mkvid(path, tag=b"A"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + tag * 2044)
    old = time.time() - 7200
    os.utime(path, (old, old))


def main():
    d1, d2 = os.path.join(TMP, "d1"), os.path.join(TMP, "d2")
    for root in (d1, d2):
        for sub in ("media/tv", "media/movies", "media/adult",
                    "downloads/tv", "downloads/adult", "downloads/tv/日番"):
            os.makedirs(os.path.join(root, sub), exist_ok=True)

    organizer.SETTLE_SECONDS = 0
    organizer.DISKS = [{"id": "d1", "root": d1, "media": os.path.join(d1, "media")},
                       {"id": "d2", "root": d2, "media": os.path.join(d2, "media")}]
    organizer._state["organized"] = {}
    organizer._snap_refresh()
    organizer.register_user_cat("tv/日番")

    print("\n[1] d1 与 d2 的条目路径都算「真条目」")
    e1 = os.path.join(d1, "downloads", "tv", "某剧")
    e2 = os.path.join(d2, "downloads", "tv", "另一部")
    mkvid(os.path.join(e1, "某剧 S01E01.mkv"), b"A")
    mkvid(os.path.join(e2, "另一部 S01E01.mkv"), b"B")
    check(organizer._is_entry_path(e1) is True, "d1 条目通过")
    check(organizer._is_entry_path(e2) is True, "d2 条目也通过（这就是修掉的那个 bug）")

    print("\n[2] 分类目录 / 下载根 / 媒体库 / 穿越 一律拒绝")
    check(organizer._is_entry_path(os.path.join(d2, "downloads")) is False,
          "下载根本身不行")
    check(organizer._is_entry_path(os.path.join(d2, "downloads", "tv")) is False,
          "分类目录不行（那是容器，不是条目）")
    check(organizer._is_entry_path(os.path.join(d2, "downloads", "tv", "日番")) is False,
          "二级分类目录也不行")
    check(organizer._is_entry_path(os.path.join(d2, "media", "tv")) is False,
          "媒体库根不行")
    check(organizer._is_entry_path(os.path.join(d2, "downloads", "tv", "..", "..")) is False,
          "穿越到下载根之上不行")
    check(organizer._is_entry_path("") is False, "空串不行")

    print("\n[3] find_key 能定位 d2 的条目（relocate / delete 全靠它）")
    rec2 = organizer.organize_entry(e2, "tv/日番")
    check(bool(rec2.get("files")), "d2 条目能入库", rec2.get("error"))
    organizer._state["organized"][e2] = rec2
    organizer._save_state()
    organizer._snap_refresh()
    check(organizer.find_key(e2) == e2, "find_key(绝对路径) 认得 d2 条目",
          repr(organizer.find_key(e2)))

    print("\n[4] d2 条目能在本盘内换库 / 改子目录")
    res = organizer.relocate(e2, kind="tv", subdir="我的收藏", preserve=True)
    check(res.get("ok") is True, "relocate 成功", {k: res.get(k) for k in ("ok", "error") if k in res})
    new_to = str((organizer._state["organized"].get(e2) or {}).get("target") or "")
    check(os.path.isfile(new_to) and os.path.realpath(new_to).startswith(
        os.path.realpath(os.path.join(d2, "media"))),
        "落在 d2 的媒体库里（没被搬到 d1）", new_to)

    print("\n[5] 建链撞名（conflict）→ 整条回滚，不覆盖、不删旧链接")
    # 直接钉住契约：hardlink() 报 conflict 时，relocate 必须整体失败并回滚。
    # （不用真的造一个同名文件去撞：落点会跟着 preserve 把原目录层级带过来，
    #   靠猜路径写断言很容易变成「测探针」而不是「测产品」。）
    check(organizer.hardlink(e2 and os.path.join(e2, "另一部 S01E01.mkv"),
                             os.path.join(d2, "media", "tv", "已有.mkv")) in
          ("linked", "copied", "exists"),
          "正常硬链接（先建一个基准）")
    real_link = organizer.hardlink

    def clash(src, dst, force=False, why=None):
        # why 是 hardlink 的「失败原因出口」（relocate 会传）：桩函数必须收下它，
        # 否则调用点写起 why= 就变成 TypeError —— 那是桩和产品脱节，不是产品缺陷。
        return "conflict"

    rec_before = dict(organizer._state["organized"].get(e2) or {})
    tgt_before = str(rec_before.get("target") or "")
    existed_before = os.path.isfile(tgt_before)
    organizer.hardlink = clash
    try:
        res2 = organizer.relocate(e2, kind="tv", subdir="撞名测试", preserve=True)
    finally:
        organizer.hardlink = real_link
    check(res2.get("ok") is False, "冲突 → relocate 报失败",
          {k: res2.get(k) for k in ("ok", "error") if k in res2})
    rec_after = organizer._state["organized"].get(e2) or {}
    check(str(rec_after.get("target") or "") == tgt_before,
          "记录里的 target 没有被改", rec_after.get("target"))
    check(os.path.isfile(tgt_before) == existed_before,
          "原来那份链接还在（没有半途删旧的）")

    print("\n[6] d2 上的删除入口：真条目能删，容器/越界拒绝")
    # 再造一个 d2 条目，走 delete_entries（/api/delete 的落地函数）
    e3 = os.path.join(d2, "downloads", "tv", "待删")
    mkvid(os.path.join(e3, "待删 S01E01.mkv"), b"D")
    rec3 = organizer.organize_entry(e3, "tv/日番")
    organizer._state["organized"][e3] = rec3
    organizer._save_state()
    organizer._snap_refresh()
    to3 = str((rec3.get("files") or [{}])[0].get("to") or "")
    bad = organizer.delete_entries([os.path.join(d2, "downloads", "tv")])
    check(bool(bad.get("failed")), "删「分类目录」被拒绝", bad)
    check(os.path.isdir(os.path.join(d2, "downloads", "tv")), "分类目录还在")
    bad2 = organizer.delete_entries([os.path.join(d2, "media", "tv")])
    check(bool(bad2.get("failed")), "删「媒体库根」被拒绝", bad2)
    check(os.path.isdir(os.path.join(d2, "media", "tv")), "媒体库根还在")
    ok3 = organizer.delete_entries([e3])
    check(bool(ok3.get("deleted")), "d2 真条目能删", ok3)
    check(not os.path.exists(e3), "下载区那份没了")
    check(not to3 or not os.path.exists(to3), "媒体库里那条链接也没了", to3)
    check(e3 not in (organizer._state["organized"] or {}), "台账里那条记录也没了")
    check(os.path.isdir(os.path.join(d2, "media", "tv")), "删完最后一个条目，media/tv 本身还在（上溯不越界）")

    print("\n" + ("全部通过（通过 %d，失败 0）" % len(PASSED) if not FAILED
                  else "失败 %d 项（通过 %d）" % (len(FAILED), len(PASSED))))
    for m in FAILED:
        print("   ✗ " + m)
    shutil.rmtree(TMP, ignore_errors=True)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
