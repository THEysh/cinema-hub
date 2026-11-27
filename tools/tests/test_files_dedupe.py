#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""记录里 `files[]` 的按落点去重（B34）。

2026-11-27 实盘：`Blades.of.the.Guardians…` 这条记录的 `files[]` 每轮扫描长大
2–4 行（19 → 21 → 25 …），state 全是 `exists`。三层后果：

  ① `organized.json` 白白膨胀（1.7 MB 里近一半是重复行）；
  ② 账本明细跟着抖（同一记录一会儿 3 个文件一会儿 5 个）→ 影子比对报差异，
     让人以为「账本不可信」，其实是记录自己在抖；
  ③ 这一条永远判「待处理」，organizer 每分钟重扫整个包。

去重口径：以 `to`（库内落点）为键，一条只留一个；重复时**保留最强状态**
（linked > copied > exists > conflict），并把另一行的其余字段补进来。

跑法：python tools/tests/test_files_dedupe.py
"""

import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import organizer as O      # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def main():
    d = O._dedupe_file_rows

    print("[1] 同一落点重复 → 只留一行")
    files = [{"from": "a.mkv", "to": "/m/x/a.mkv", "state": "exists"},
             {"from": "a.mkv", "to": "/m/x/a.mkv", "state": "exists"},
             {"from": "b.nfo", "to": "/m/x/b.nfo", "state": "exists"}]
    out, dropped = d(files, "")
    check(len(out) == 2 and dropped == 1, "3 行 → 2 行", (len(out), dropped))

    print("[2] 保留更强状态（linked 压过 exists）")
    files = [{"from": "a.mkv", "to": "/m/a.mkv", "state": "exists"},
             {"from": "a.mkv", "to": "/m/a.mkv", "state": "linked"}]
    out, _ = d(files, "")
    check(out[0]["state"] == "linked", "留下 linked", out)

    print("[3] conflict 最弱：有别的状态就不留 conflict")
    files = [{"from": "a", "to": "/m/a.mkv", "state": "conflict"},
             {"from": "a", "to": "/m/a.mkv", "state": "copied"}]
    out, _ = d(files, "")
    check(out[0]["state"] == "copied", "留下 copied", out)

    print("[4] 缺字段互补：size 之类不能因为去重丢掉")
    files = [{"from": "a", "to": "/m/a.mkv", "state": "exists", "size": 123},
             {"from": "a", "to": "/m/a.mkv", "state": "linked"}]
    out, _ = d(files, "")
    check(out[0].get("size") == 123, "size 补进来了", out)

    print("[5] 尾斜杠/大小写不同视为同一落点")
    files = [{"from": "a", "to": "/m/a.mkv", "state": "exists"},
             {"from": "a", "to": "/m/a.mkv/", "state": "exists"},
             {"from": "A", "to": "/M/A.MKV", "state": "exists"}]
    out, _ = d(files, "")
    check(len(out) == 2, "归一化后 2 行（/m/a.mkv 与 /M/A.MKV 大小写不同仍算同一）",
          [r["to"] for r in out])

    print("[6] 没有 to 的行不动（别把元信息行吃掉）")
    files = [{"from": "x", "to": "", "note": "占位"}, {"from": "y", "to": "/m/y"}]
    out, dropped = d(files, "")
    check(len(out) == 2 and dropped == 0, "保留无落点的行", out)

    print("[7] 非 list / 空 / 坏行不炸")
    check(d(None)[1] == 0 and d([])[1] == 0, "None/空表不炸", "")
    out, _ = d([None, 1, "s", {"to": "/m/z"}])
    check(len(out) == 1, "坏行丢掉、好行留下", out)

    print("[8] 接在增量入库之后（两条路径都接了）")
    src = io.open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
    check(src.count("_dedupe_file_rows(prev[\"files\"]") == 2,
          "增量入库（剧集）与平铺两条路径都去重", src.count("_dedupe_file_rows("))
    check("永远「待处理」" in src, "注释写明这条 bug 的后果", "")

    print("[9] 一次性清理入口 dedupe_all_files")
    check(hasattr(O, "dedupe_all_files"), "有清理入口", "")
    src2 = io.open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
    check("def dedupe_all_files(dry_run=True)" in src2, "默认演练（dry_run=True）", "")
    check("_save_state()" in src2.split("def dedupe_all_files")[1][:1600],
          "真清理时才 _save_state()", "")
    check("不要停容器后手改 organized.json" in src2, "注释写明只能进程内改", "")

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
