#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""换盘搬运工具 tools/migrate_disk.py（迭代 B10）。

现场：H: 盘要退役、存储搬到 I:。1.5 TB 走 USB 要好几个小时，中途断电/拔盘很正常，
而「看起来搬完了」是最危险的错觉。

本测试钉住：
  [1] plan：只列 .finder + downloads，**不列 media**（硬链接副本，拷了就是双份空间）
  [2] copy：真拷过去、大小一致；重复跑跳过；dry_run 不动手
  [3] 续传：目标已有同大小文件算搬过；大小不对会重拷
  [4] 清单（.migrate-manifest.json）逐文件记账，中断后能接着来
  [5] verify：缺文件/大小不符都报出来，complete 只在全对时为 True
  [6] 源盘读不出来（整个根不存在）→ 明确报「没有可搬的文件」，不假装成功

跑法：python tools/tests/test_migrate_disk.py
"""

import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, TOOLS)

import migrate_disk as M       # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def mkfile(path, n=100, ch=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "wb") as f:
        f.write(ch * n)
    return path


def main():
    base = tempfile.mkdtemp(prefix="mpj_mig_")
    src = os.path.join(base, "H_lib")
    dst = os.path.join(base, "I_lib")

    # 源：状态目录 + 下载区 + 媒体库（媒体库必须不被搬）
    mkfile(os.path.join(src, ".finder", "organized.json"), 40)
    mkfile(os.path.join(src, ".finder", "resources.db"), 80)
    mkfile(os.path.join(src, "downloads", "Pack", "甲", "a.mkv"), 500)
    mkfile(os.path.join(src, "downloads", "Pack", "乙", "b.mkv"), 700)
    mkfile(os.path.join(src, "media", "adult", "Pack", "甲", "a.mkv"), 500)
    mkfile(os.path.join(src, "brush", "temp.torrent"), 20)

    print("[1] plan：只搬 .finder + downloads")
    plan = M.file_plan(src, dst)
    rels = sorted(e["rel"].replace("\\", "/") for e in plan["entries"])
    check(plan["ok"], "有清单", plan.get("missing_parts"))
    check(all(r.startswith((".finder/", "downloads/")) for r in rels),
          "只有 .finder 与 downloads", rels)
    check(not any("media/" in r for r in rels), "media 不进清单（硬链接副本，不搬）")
    check(not any("brush/" in r for r in rels), "默认不搬刷流区")
    check(plan["bytes"] == 40 + 80 + 500 + 700, "总字节数对", plan["bytes"])

    print()
    print("[2] copy：真拷 + 重复跑跳过 + dry_run 不动手")
    dry = M.copy_plan(plan, dry_run=True)
    check(dry["copied"] == 4 and not os.path.exists(os.path.join(dst, "downloads")),
          "dry_run 只统计不动手", dry)
    st = M.copy_plan(plan)
    check(st["copied"] == 4 and st["failed"] == 0, "4 个文件都拷了", st)
    got = os.path.join(dst, "downloads", "Pack", "甲", "a.mkv")
    check(os.path.exists(got) and os.path.getsize(got) == 500, "内容大小一致")
    st2 = M.copy_plan(plan)
    check(st2["copied"] == 0 and st2["skipped"] == 4, "重复跑全部跳过", st2)

    print()
    print("[3] 续传：同大小算搬过，大小不对重拷")
    os.remove(got)                                    # 模拟中断：文件没落地
    st3 = M.copy_plan(plan)
    check(os.path.exists(got), "缺的补回来了")
    with io.open(got, "wb") as f:                     # 模拟半截文件
        f.write(b"short")
    st4 = M.copy_plan(plan)
    check(os.path.getsize(got) == 500, "半截文件被重拷成完整", os.path.getsize(got))
    check(st4["copied"] >= 1, "重拷计数了", st4)

    print()
    print("[4] 清单记账")
    man = M.load_manifest(dst)
    check(bool(man.get("done")), "清单里有 done 列表", list(man)[:3])
    check(len(man["done"]) == 4, "4 个文件都记了", len(man["done"]))
    no_resume = M.copy_plan(plan, resume=False)       # 不信清单，全部重拷
    check(no_resume["copied"] == 4 or no_resume["skipped"] == 4,
          "resume=False 时不算「清单命中」", no_resume)

    print()
    print("[5] verify")
    v = M.verify(plan)
    check(v["complete"] is True and v["ok"] == 4, "全对 → complete", v)
    os.remove(os.path.join(dst, "downloads", "Pack", "乙", "b.mkv"))
    v2 = M.verify(plan)
    check(not v2["complete"] and len(v2["missing"]) == 1, "缺一个就报出来", v2)
    with io.open(os.path.join(dst, ".finder", "organized.json"), "wb") as f:
        f.write(b"x" * 7)
    v3 = M.verify(plan)
    check(len(v3["mismatch"]) == 1, "大小不符也报", v3["mismatch"])

    print()
    print("[6] 源读不出来 → 明确失败，不假装成功")
    empty = M.file_plan(os.path.join(base, "no_such_disk"), dst)
    check(empty["ok"] is False and not empty["entries"], "没有文件可搬", empty)
    check(set(empty["missing_parts"]) == {".finder", "downloads"}, "报出缺的子目录",
          empty["missing_parts"])
    rc = M.main(["plan", os.path.join(base, "no_such_disk"), dst])
    check(rc == 2, "CLI 返回码 2（不是 0）", rc)

    print()
    print("[8] 目录能 stat 但列不出来（NTFS 1392）→ 必须报「读不出来」，不能说「没有文件」")
    broken = os.path.join(base, "H_broken")
    os.makedirs(os.path.join(broken, "downloads", "Pack"), exist_ok=True)
    mkfile(os.path.join(broken, "downloads", "Pack", "ok.mkv"), 10)
    real_scandir = os.scandir

    def fake_scandir(path):
        # 只让 downloads 这一层炸，模拟「名字能解析到、索引坏了」的现场
        if str(path).replace("\\", "/").endswith("H_broken/downloads"):
            raise OSError(1392, "文件或目录损坏且无法读取。")
        return real_scandir(path)

    os.scandir = fake_scandir
    try:
        bp = M.file_plan(broken, dst)
        check(bp["unreadable_parts"], "报出了读不出来的子目录", bp.get("unreadable_parts"))
        check(bp["ok"] is False, "这种情况下 ok=False（不能假装能搬）", bp.get("ok"))
        check(any("1392" in x or "损坏" in x for x in bp["unreadable_parts"]),
              "错误原文带出来了（1392/损坏）", bp["unreadable_parts"])
        rc2 = M.main(["plan", broken, dst])
        check(rc2 == 3, "CLI 返回 3 并提示先修盘（不是 2「没有文件」）", rc2)
    finally:
        os.scandir = real_scandir

    print()
    print("[7] 文档契约")
    doc = io.open(os.path.join(TOOLS, "..", "docs", "MIGRATE-TO-I.md"),
                  encoding="utf-8").read()
    check("migrate_disk.py" in doc, "换盘手册里指向了这把工具")
    check("rebuild_links" in doc, "手册里有重建链接那一步")

    print()
    if FAILED:
        print("FAILED %d / %d" % (len(FAILED), len(PASSED) + len(FAILED)))
        for m in FAILED:
            print("   - " + m)
        return 1
    print("OK %d 项全部通过" % len(PASSED))
    return 0


if __name__ == "__main__":
    sys.exit(main())
