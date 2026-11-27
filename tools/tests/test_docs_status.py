#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文档收口的一致性检查（第 33 轮：计划收口）。

为什么给文档写测试：`docs/PLAN-RESOURCE-V2.md` 跑了 30 多轮，越写越像流水账，
真正的「现在能靠什么 / 哪些不做 / 为什么」散在里面。收口时新建
`docs/STATUS-RESOURCE-V2.md` 作为唯一入口，这里钉住三件事：

1. 两份文件互相指得通（计划头部指向现状，现状指回计划）；
2. 现状里提到的应急手册真的存在（`docs/RECOVERY.md`、`docs/MIGRATE-TO-I.md`）；
3. 「明确不做」的四条理由都还在 —— 这是最容易被后来的改动悄悄推翻的部分，
   一旦有人想改主意，测试会提醒他先读一遍当初为什么不做。
"""
import io
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
DOCS = os.path.join(ROOT, "docs")

FAILED = []


def check(cond, msg):
    if not cond:
        FAILED.append(msg)
        raise AssertionError(msg)


def _read(name):
    with io.open(os.path.join(DOCS, name), encoding="utf-8") as f:
        return f.read()


class TestDocsClosure(unittest.TestCase):
    def setUp(self):
        self.status = _read("STATUS-RESOURCE-V2.md")
        self.plan = _read("PLAN-RESOURCE-V2.md")

    def test_plan_points_to_status(self):
        check("STATUS-RESOURCE-V2.md" in self.plan,
              "计划头部要指向现状总结（否则读者还是得从头读流水账）")
        check("已收口" in self.plan, "计划要标明已收口")

    def test_status_points_back(self):
        check("PLAN-RESOURCE-V2.md" in self.status, "现状要指回计划（决策过程在那）")

    def test_status_has_current_snapshot(self):
        for token in ("资源账本", "qB", "入库记录", "备份"):
            check(token in self.status, "现状里要有现场快照：%s" % token)
        check("dirty 0" in self.status or "不一致 0" in self.status,
              "现状要写明「现在是一致的」")

    def test_manual_docs_exist(self):
        check(os.path.exists(os.path.join(DOCS, "RECOVERY.md")),
              "现状里指向的 docs/RECOVERY.md 必须存在")
        check(os.path.exists(os.path.join(DOCS, "MIGRATE-TO-I.md")),
              "现状里指向的 docs/MIGRATE-TO-I.md 必须存在")
        check(os.path.exists(os.path.join(DOCS, "BUGFIX-LEDGER.md")),
              "台账 docs/BUGFIX-LEDGER.md 必须存在")

    def test_not_doing_list_is_intact(self):
        for token in ("账本成为唯一源头", "并发删除", "按 info_hash 查站方做种", "换挂载方式"):
            check(token in self.status,
                  "「明确不做」里缺了「%s」—— 改主意前请先读理由" % token)

    def test_known_limits_are_documented(self):
        for token in ("9P", "RECHECK_MAX", "setLocation", "/data/brush", "unknown"):
            check(token in self.status, "已知限制里缺了 %s" % token)

    def test_test_baseline_documented(self):
        check("run_all.py" in self.status, "现状要写明唯一权威测试入口")
        check("python -m unittest" in self.status, "要提醒 unittest 入口会 import 失败")


def main():
    unittest.main(exit=False, verbosity=2)
    if FAILED:
        print("\n失败项：")
        for m in FAILED:
            print("  -", m)
        return 1
    print("\n全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
