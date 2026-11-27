#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 organized.json 的「库内文件明细」回填进账本（迭代 B32 的一次性迁移）。

为什么要它：B31 的深层比对发现 11/16 条记录「两边说的文件清单不一样」——
账本里只有 `expected_files`（qB 说这个种子里有什么），没有「这条记录管哪些库内文件」。
B32 给账本加了 `resource_files` 明细表，并由事件钩子从这一刻起维护；
存量数据得回填一次，否则深层比对会一直拿 expected_files 去比。

用法：

    python tools/ledger_backfill.py            # 演练：只说会写什么，一个字不写
    python tools/ledger_backfill.py --apply    # 真写

安全约束：
  · 只写 `resource_files`，**不动** resources 行里的任何字段（不碰 qB/PT/状态）；
  · 只对「能在账本里找到同一行」的记录回填（按 hash，其次按落点路径）；
    找不到的单独列出来，不新建行（新建行是 L1/L2 的事，这里不越权）；
  · 幂等：同一条记录跑十次结果一样（整体替换）。
"""

import json
import os
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TOOLS)

import organizer as O                 # noqa: E402
import resource_ledger as rl         # noqa: E402


def _match_row(led, rec, key):
    """在账本里找这条记录对应的行：先按 hash，再按落点路径。"""
    h = str(rec.get("hash") or rec.get("info_hash") or "").strip().lower()
    if h:
        row = led.get_resource(h)
        if row:
            return row
    p = rl.normalize_path(str(rec.get("src") or key or ""))
    if p.startswith("/"):
        row = led.get_resource(rl.make_resource_id("", p))
        if row:
            return row
    return None


def _records():
    """拿入库记录（键 → 记录）。

    ★ 入库记录是**懒加载**的：`organizer._load_state()` 只在 `start()` 里跑。
      独立进程里直接用 `_org_items()` 会拿到空表 —— B26 那次就因此把整本账判成
      「只在账本里」，这里必须自己兜一层（且空表要明确报错，不能装作「0 条」）。
    """
    items = dict(O._org_items())
    if not items:
        try:
            O._load_state()
        except Exception as exc:                # noqa: BLE001
            print("[backfill] 加载入库记录失败：%s: %s" % (type(exc).__name__, exc))
        items = dict(O._org_items())
    return items


def plan(entries=None):
    """算出要写什么：[(resource_id, 文件数, 记录名)] 与找不到的 [(key, 文件数)]。"""
    led = rl.get_default_ledger()
    recs = entries if isinstance(entries, dict) else _records()
    todo, missing = [], []
    for key, rec in recs.items():
        if not isinstance(rec, dict):
            continue
        files = rec.get("files") or []
        row = _match_row(led, rec, key)
        if not row:
            missing.append((str(key), len(files)))
            continue
        todo.append((str(row.get("resource_id") or ""), len(files),
                     str(rec.get("name") or rec.get("src") or key)))
    return led, todo, missing


def apply(led, todo, recs):
    written = 0
    for rid, _n, _name in todo:
        rec = None
        for key, r in recs.items():
            if not isinstance(r, dict):
                continue
            if str(r.get("hash") or r.get("info_hash") or "").strip().lower() == rid or \
                    rl.make_resource_id("", rl.normalize_path(str(r.get("src") or key))) == rid:
                rec = r
                break
        if not rec:
            continue
        n = led.set_files(rid, rec.get("files") or [],
                          str(rec.get("src") or ""))
        written += n
    return written


def main(argv):
    do_apply = "--apply" in (argv[1:] or [])
    led, todo, missing = plan()
    recs = _records()
    if not recs:
        print("没有读到任何入库记录（organized.json 不存在/读不出来/真的是空的）。\n"
              "先确认状态目录：%s" % getattr(O, "STATE_DIR", "?"))
        return 2
    total_files = sum(n for _rid, n, _name in todo)
    print("入库记录 %d 条；账本能对上的 %d 条（共 %d 个库内文件），对不上 %d 条"
          % (len(recs), len(todo), total_files, len(missing)))
    for rid, n, name in todo[:10]:
        print("  · %-58s %4d 个文件" % (name[:58], n))
    if len(todo) > 10:
        print("  …另外 %d 条" % (len(todo) - 10))
    if missing:
        print("账本里找不到对应行的记录（不回填、也不新建）：")
        for key, n in missing[:10]:
            print("  ! %-58s %4d 个文件" % (str(key)[:58], n))
        if len(missing) > 10:
            print("  …另外 %d 条" % (len(missing) - 10))
    if not do_apply:
        print("\n演练模式：什么都没写。确认后加 --apply。")
        return 0
    written = apply(led, todo, recs)
    counts = led.file_counts()
    print("\n已写入明细 %d 行，覆盖 %d 条资源。" % (written, len(counts)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
