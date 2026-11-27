#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""存储健康（迭代 B7）。

起因（2026-11-26 H: 盘故障）：`os.path.exists` 在盘读不出来时安静返回 False，
于是账本把整库文件判成「缺失」；界面上完全看不出「是盘坏了」还是「文件真没了」，
删/移还会照着错的结论动手。

本测试钉住：
  [1] 好目录 → ok=True，顺手记 latency
  [2] 不存在 → ok=False「路径不存在」；是个文件 → 「不是目录」
  [3] 列目录抛 OSError（模拟 NTFS 1392 / EIO）→ ok=False 且**不是**「不存在」
  [4] TTL 缓存：第二次不再真去列目录；force=True 会重新探
  [5] storage_health 汇总：ok / bad 列表 / summary_line 人话
  [6] ensure_writable_path：盘根坏了返回 ok=False，并给出可执行的提示
  [7] 服务端契约：路由存在、删除/移动都过了闸门、界面上有横幅

跑法：python tools/tests/test_storage_health.py
"""

import io
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_sh_"))
import storage_health as sh        # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


class FakeOrg:
    """只提供 storage_health 需要的三样东西。"""
    DISKS = [{"id": "d1", "root": "", "label": "主盘"}]
    DISK_DL = {}
    STATE_DIR = ""

    @staticmethod
    def all_media_roots():
        return []

    @staticmethod
    def path_disk(path):
        return FakeOrg.DISKS[0]


def main():
    tmp = tempfile.mkdtemp(prefix="mpj_sh_t_")
    good = os.path.join(tmp, "good")
    os.makedirs(good)
    for i in range(3):
        io.open(os.path.join(good, "f%d" % i), "w").write("x")
    afile = os.path.join(tmp, "a.txt")
    io.open(afile, "w").write("hello")

    print("[1] 好目录")
    r = sh.probe_path(good, force=True)
    check(r["ok"] is True, "ok=True", r)
    check(r["entries"] >= 3, "列出条目数", r.get("entries"))
    check("latency_ms" in r, "带 latency_ms")

    print()
    print("[2] 不存在 / 不是目录")
    r2 = sh.probe_path(os.path.join(tmp, "nope"), force=True)
    check(not r2["ok"] and "不存在" in r2["error"], "不存在 → 明确提示", r2.get("error"))
    r3 = sh.probe_path(afile, force=True)
    check(not r3["ok"] and "不是目录" in r3["error"], "文件 → 不是目录", r3.get("error"))

    print()
    print("[3] 列目录抛 OSError（模拟 NTFS 1392 / EIO）")
    real = os.scandir

    def boom(path):
        raise OSError(22, "文件或目录损坏且无法读取")

    os.scandir = boom
    try:
        r4 = sh.probe_path(good, force=True)
    finally:
        os.scandir = real
    check(not r4["ok"], "读不出来 → ok=False", r4)
    check("不存在" not in (r4.get("error") or ""),
          "「读不出来」不能说成「不存在」（处置完全不同）", r4.get("error"))

    print()
    print("[4] TTL 缓存")
    calls = {"n": 0}

    def counting(path):
        calls["n"] += 1
        return real(path)

    os.scandir = counting
    try:
        sh.probe_path(good, ttl=60, force=True)
        n1 = calls["n"]
        r5 = sh.probe_path(good, ttl=60)
        n2 = calls["n"]
        sh.probe_path(good, ttl=60, force=True)
        n3 = calls["n"]
    finally:
        os.scandir = real
    check(n2 == n1, "缓存命中不再列目录", (n1, n2))
    check(r5.get("cached") is True, "命中时标记 cached=True", r5.get("cached"))
    check(n3 > n2, "force=True 会重新探", (n2, n3))

    print()
    print("[5] 汇总与一句话")
    FakeOrg.STATE_DIR = good
    FakeOrg.DISK_DL = {"d1": os.path.join(tmp, "gone_dl")}
    hn = sh.storage_health(FakeOrg, force=True)
    check(hn["ok"] is False, "有坏根时 ok=False", hn.get("bad"))
    check(any(os.path.join(tmp, "gone_dl") in x["path"] for x in hn["bad"]),
          "坏根在 bad 列表里", [x["path"] for x in hn["bad"]])
    line = sh.summary_line(hn)
    check("存储异常" in line and "读不出来" in line, "summary_line 说人话", line)
    ok_only = sh.storage_health(None, roots=[{"path": good, "label": "好"}], force=True)
    check(ok_only["ok"] and "存储正常" in sh.summary_line(ok_only), "全好时的文案")

    print()
    print("[6] 写操作闸门")
    FakeOrg.DISKS = [{"id": "d1", "root": os.path.join(tmp, "dead_root"), "label": "坏盘"}]
    gate = sh.ensure_writable_path("/x/y/z", FakeOrg)
    check(not gate["ok"] and "读不出来" in gate["error"], "盘根坏了 → 拦住", gate)
    check("chkdsk" in gate["error"], "提示里给可执行的下一步", gate.get("error"))
    FakeOrg.DISKS = [{"id": "d1", "root": good, "label": "好盘"}]
    check(sh.ensure_writable_path("/x", FakeOrg)["ok"] is True, "盘好 → 放行")
    check(sh.ensure_writable_path("/x", None)["ok"] is True, "没有 organizer 时不挡（降级）")

    print()
    print("[7] 服务端与前端契约")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('"/api/health/storage"' in srv, "有 /api/health/storage 路由")
    check("def _storage_gate(" in srv, "有 _storage_gate")
    check(srv.count("_storage_gate(self, srcs)") == 1, "删除过了闸门")
    check(srv.count("_storage_gate(self, [src])") == 1, "移动过了闸门")
    idx = io.open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    check('id="resStore"' in idx, "界面有存储横幅容器")
    check("async function resStorePoll" in idx, "有 resStorePoll")
    check("resStorePoll()" in idx, "有人调它")
    check("resStoreState" in idx and "% 6 === 1" in idx, "约 30 秒才问一次（不猛戳坏盘）")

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
