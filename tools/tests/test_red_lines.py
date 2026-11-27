# -*- coding: utf-8 -*-
"""红线的守卫生效吗 —— 把 TESTPLAN §2 的五条红线钉成可执行契约（长期测试第 58 轮）。

## 为什么要有这个测试
长期测试跑了 58 轮，修了 100 多个缺陷。真正危险的不是「又漏一个 bug」，而是
**红线退化成一页纸**：`TESTPLAN.md` 里写着「R1 不误删」「R2 读不到≠不存在」，
但某次重构把对应的守卫删了、或者守卫还在但断言被改软了 —— 没人会发现，
直到下一次事故（11-17 那次就是「读不到被当成删了」）。

所以这里不测产品行为，测**测试自己**：
1. 每条红线必须至少有两个「守卫文件」存在；
2. 每个守卫文件里必须还能找到**那行证明保护存在的代码/断言**（关键词）；
3. `TESTPLAN.md` §2 必须仍然列着这五条红线（文档与代码不许分叉）。

删掉守卫、改软断言、抹掉红线——三种退化都会让这里变红。

跑法：python tools/tests/test_red_lines.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
ROOT = os.path.dirname(TOOLS)

ok = 0
bad = 0


def check(cond, msg, extra=""):
    global ok, bad
    if cond:
        ok += 1
        print("  ✓ %s" % msg)
    else:
        bad += 1
        print("  ✗ %s%s" % (msg, ("  " + str(extra)) if extra else ""))


# 每条红线：(编号, 名字, [(守卫文件, 必须还在的关键词), …])
RED_LINES = [
    ("R1", "不误删", [
        ("test_eio_safety.py", "_exists_soft"),
        ("test_save_guard.py", "_save_ready"),
        ("test_root_change.py", "offroot"),
        ("test_foreign_link.py", "foreign"),
        ("test_shared_to.py", "shared"),
    ]),
    ("R2", "读不到 ≠ 不存在", [
        ("test_fault_contracts.py", "_lib_blind"),
        # 2026-11-26 资源账本重构：旧 gaps 卡的 no_qb 行标记随找漏链下线；
        # R2「读不到 ≠ 不存在」的证据换成 _exists_safe 三态用例（None ≠ False）。
        ("test_fault_contracts.py", "读不了 ≠ 不存在"),
        ("test_blind_disk.py", "blind"),
        ("test_trash_offline.py", "offline"),
        ("test_brush_gc_disks.py", "offline"),
    ]),
    ("R3", "集合运算", [
        ("test_path_overlap.py", "scan_duplicate"),
        ("test_reclaim.py", "_dl_locate"),
        ("test_relayout_dup.py", "inode"),
    ]),
    ("R4", "鉴权先于一切", [
        ("test_auth.py", "need_login"),
        ("test_stream_proxy.py", "未登录 401"),
        ("test_client_scope.py", "TRUST_PROXY"),
    ]),
    ("R5", "不删种子", [
        ("test_brush_engine.py", "tag=brush"),
        ("test_delete_guard.py", "不判失联（不删种子、不删下载源"),
        # 2026-11-26 资源账本重构：test_reconcile_plan.py 已随旧对账链删除，
        # 三向删除由 /api/delete 路线（test_delete_guard.py 等）继续守。
    ]),
]


def main():
    print("[1] 每条红线的守卫文件都还在，且还包含那行证明")
    for rid, name, guards in RED_LINES:
        for fn, kw in guards:
            p = os.path.join(HERE, fn)
            if not os.path.exists(p):
                check(False, "%s %s：守卫文件缺失 %s" % (rid, name, fn))
                continue
            src = open(p, encoding="utf-8").read()
            check(kw in src, "%s %s：%s 里仍有 %r" % (rid, name, fn, kw))

    print("\n[2] 每条红线至少有两个守卫（一个文件被删/改名不算断掉）")
    for rid, name, guards in RED_LINES:
        files = {fn for fn, _kw in guards}
        check(len(files) >= 2, "%s %s 有 %d 个守卫文件" % (rid, name, len(files)))

    print("\n[3] 守卫文件都被 run_all 收进来了（前缀必须是 test_）")
    allfiles = sorted(f for f in os.listdir(HERE) if f.startswith("test_") and f.endswith(".py"))
    for rid, name, guards in RED_LINES:
        for fn, _kw in guards:
            check(fn in allfiles, "%s %s：%s 在 run_all 的名单里" % (rid, name, fn))

    print("\n[4] TESTPLAN §2 仍然列着这五条红线（文档不许与代码分叉）")
    tp = os.path.join(ROOT, "TESTPLAN.md")
    check(os.path.exists(tp), "TESTPLAN.md 在")
    doc = open(tp, encoding="utf-8").read()
    for rid, name, _g in RED_LINES:
        check(rid in doc and name in doc, "TESTPLAN 里还写着 %s %s" % (rid, name))

    print("\n[5] 红线覆盖到的产品代码片段还在（防止「守卫测的是别的东西」）")
    org = open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
    srv = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    for name, src, kw in [
        ("R1 落盘前置体检", org, "def _save_ready("),
        ("R1 外来链接不删", org, "def _foreign_link("),
        ("R1 共用文件不删", org, "def _shared_to("),
        ("R2 三态存在性", org, "def _exists_safe("),
        ("R2 库盲区整轮停手", org, "def _lib_blind("),
        ("R3 inode 集合", org, "def _ino_set("),
        ("R3 库内前缀推断", org, "def _lib_prefix("),
        ("R4 鉴权闸门", srv, "def _guard("),
        ("R5 刷流种按 tag 辨识（任务面板跳过它们）", srv, 'if "brush" in tags'),
        ("R5 加种时打 brush 标签", srv, '"tags": "brush"'),
    ]:
        check(kw in src, "%s（%s）" % (name, kw))

    print("\n%d 项通过，%d 项失败" % (ok, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
