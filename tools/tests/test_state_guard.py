#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""状态文件只读保护（迭代 B11）。

起因（2026-11-26 H: 盘故障）：盘坏的时候 `organized.json` 会「存在但读不出来」
（NTFS 1392 / EIO）。`_load_state` 读失败会退到快照；如果连快照也读不出来
（同一块坏盘，快照全在上面），内存里就是**空库**。这时只要扫描/入库/删除触发
一次 `_save_state()`，空库就会原子地盖上那份本来还能救的原文件 —— 5330 个文件
条目瞬间清零，而且不可逆。

本测试钉住：
  [1] 读不出来 + 没有可用快照 → 进入只读保护；`_save_state()` 拒写，原文件**一个字节都不变**
  [2] 读不出来但有快照 → 从快照恢复（不算不安全），可以正常写盘
  [3] 文件不存在（首次运行）→ 不是不安全，正常写
  [4] 能读出来但形状不对（organized 是列表）→ 只丢字段，不当成不安全
  [5] 人工 clear_state_unsafe() 之后恢复可写
  [6] 服务端契约：/api/state/health 路由、四个写路由都过闸门、503 文案说明白
  [7] 前端契约：能显示「只读保护」并指向修盘

跑法：python tools/tests/test_state_guard.py
"""

import builtins
import io
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_sg_"))
os.environ.setdefault("FINDER_DISKS", tempfile.mkdtemp(prefix="mpj_sg_disks_"))

import organizer as O      # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


class Unreadable:
    """把对某些路径的读取变成「读不出来」（模拟 NTFS 1392 / EIO）。

    只拦 `open(path, "r")`：写得进去与否是另一件事（坏盘上通常两样都不行，
    但这里要单独验证「即使能写也不许写」）。
    """

    def __init__(self, paths):
        self.paths = {os.path.abspath(p) for p in paths}
        self.real = builtins.open

    def __enter__(self):
        real = self.real

        def fake(file, mode="r", *a, **kw):
            try:
                target = os.path.abspath(str(file))
            except Exception:             # noqa: BLE001
                target = ""
            if ("r" in mode) and target in self.paths:
                raise OSError(22, "[WinError 1392] 文件或目录损坏且无法读取。")
            return real(file, mode, *a, **kw)

        builtins.open = fake
        return self

    def __exit__(self, *exc):
        builtins.open = self.real
        return False


def fresh(tmp):
    """把 organizer 指到这个临时状态目录，并清掉内存里的库。"""
    O.STATE_FILE = os.path.join(tmp, "organized.json")
    O._state["organized"] = {}
    O._state["ignored"] = set()
    O._state["bad_files"] = {}
    O._STATE_UNSAFE.update({"unsafe": False, "error": "", "at": 0.0,
                            "backup": "", "path": "", "warned": False})


def write_json(path, obj):
    with io.open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)
    return path


def read_bytes(path):
    with io.open(path, "rb") as fh:
        return fh.read()


def main():
    print("[1] 读不出来 + 没有快照 → 只读保护（这是 H: 盘出故障时的真实处境）")
    tmp = tempfile.mkdtemp(prefix="sg1_")
    fresh(tmp)
    st = write_json(O.STATE_FILE, {"organized": {"甲": {"files": [1, 2, 3]}}})
    before = read_bytes(st)
    for f in os.listdir(tmp):          # 把可能存在的快照清掉：只有坏盘上一份原文件
        if f != "organized.json":
            os.remove(os.path.join(tmp, f))
    with Unreadable([O.STATE_FILE]):
        O._load_state()
    h = O.state_health()
    check(h["unsafe"] is True, "读不出来且无快照 → unsafe=True", h)
    check("1392" in (h.get("error") or "") or "损坏" in (h.get("error") or ""),
          "错误原文带出来了（1392/损坏）", h.get("error"))
    check(O._state["organized"] == {}, "内存里是空库（所以更要拒绝写盘）", O._state["organized"])
    ok = O._save_state()
    check(ok is False, "_save_state 返回 False（没写盘）", ok)
    check(read_bytes(st) == before, "★ 原文件一个字节都没变", len(read_bytes(st)))
    check(O._SAVE_FAIL.get("error"), "失败原因记下来了（界面/日志能看到）", O._SAVE_FAIL)

    print("[2] 读不出来但有可解析快照 → 从快照恢复，可以正常写")
    tmp = tempfile.mkdtemp(prefix="sg2_")
    fresh(tmp)
    write_json(O.STATE_FILE, {"organized": {}})
    write_json(os.path.join(tmp, "organized.json.bak-20261126-140000"),
               {"organized": {"乙": {"files": [9]}, "k": 1}})
    with Unreadable([O.STATE_FILE]):
        O._load_state()
    h = O.state_health()
    check(h["unsafe"] is False, "有快照可用 → 不算不安全", h)
    check(h.get("backup") == "snapshot", "记下是从快照恢复的", h.get("backup"))
    check("乙" in O._state["organized"], "快照内容进内存了", list(O._state["organized"]))
    ok = O._save_state()
    check(ok is True, "恢复后可以写盘", ok)

    print("[3] 文件不存在（首次运行）→ 不是不安全")
    tmp = tempfile.mkdtemp(prefix="sg3_")
    fresh(tmp)
    O._load_state()
    check(O.state_unsafe() is False, "没有状态文件 ≠ 读不出来", O.state_health())
    check(O._save_state() is True, "首次写盘正常", "")

    print("[4] 能读出来但形状不对 → 只丢字段，不当不安全")
    tmp = tempfile.mkdtemp(prefix="sg4_")
    fresh(tmp)
    write_json(O.STATE_FILE, {"organized": [1, 2, 3]})
    O._load_state()
    check(O.state_unsafe() is False, "JSON 合法（只是形状不对）不算读不出来")
    check(O._state["organized"] == {}, "组织库按空处理", O._state["organized"])

    print("[5] 人工确认修好盘之后 → clear_state_unsafe() 恢复可写")
    tmp = tempfile.mkdtemp(prefix="sg5_")
    fresh(tmp)
    st = write_json(O.STATE_FILE, {"organized": {}})
    for f in os.listdir(tmp):
        if f != "organized.json":
            os.remove(os.path.join(tmp, f))
    with Unreadable([O.STATE_FILE]):
        O._load_state()
    check(O.state_unsafe() is True, "先进入保护")
    check(O._save_state() is False, "保护期间不写")
    O.clear_state_unsafe()
    check(O.state_unsafe() is False, "清标志后恢复", O.state_health())
    check(O._save_state() is True, "恢复后能写", "")

    print("[5b] user_cats.json 同一类风险：读不出来就不许用空表覆盖")
    tmp = tempfile.mkdtemp(prefix="sg5b_")
    O.USER_CATS_FILE = os.path.join(tmp, "user_cats.json")
    write_json(O.USER_CATS_FILE, {"adult/OnlyFans": {"kind": "adult", "ts": 1},
                                  "tv/日番": {"kind": "tv", "ts": 2}})
    u_before = read_bytes(O.USER_CATS_FILE)
    O._USER_CATS.clear()
    O._USER_CATS_LOADED = False
    with Unreadable([O.USER_CATS_FILE]):
        O._load_user_cats()
    check(O.user_cats_unsafe() is True, "读不出来 → 标记为不安全", O._USER_CATS_UNSAFE)
    check(O._USER_CATS == {}, "内存里是空表（所以更要拒绝写）", O._USER_CATS)
    check(O._save_user_cats() is False, "_save_user_cats 拒写", "")
    check(read_bytes(O.USER_CATS_FILE) == u_before,
          "★ 用户分类文件一个字节都没变（分类根保护不丢）")
    ok, why = O.register_user_cat("adult/新分类")
    check(ok is False and "没存下来" in why, "建分类会如实说「没存下来」", why)
    check(read_bytes(O.USER_CATS_FILE) == u_before, "而且真的没写进去")
    # 文件不存在（首次运行）→ 允许写
    tmp2 = tempfile.mkdtemp(prefix="sg5c_")
    O.USER_CATS_FILE = os.path.join(tmp2, "user_cats.json")
    O._USER_CATS.clear()
    O._USER_CATS_LOADED = False
    O._load_user_cats()
    check(O.user_cats_unsafe() is False, "文件不存在 ≠ 读不出来", O._USER_CATS_UNSAFE)
    check(O._save_user_cats() is True, "首次运行可以正常写", "")

    print("[6] 服务端契约")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('if path == "/api/state/health":' in srv, "有 GET /api/state/health")
    # 4 处在实现体里（同步路径 + 后台线程兜底）+ 4 处在 async 派发之前
    # （硬前置条件必须在派发前拦，否则 HTTP 先回 200+job、错误只留在任务记录里）
    check(srv.count("if not _state_gate(self):") == 8,
          "四个写动作 × (派发前 + 实现体) 都过了闸门",
          srv.count("if not _state_gate(self):"))
    check("只读保护" in srv and "organized.json" in srv,
          "503 文案说清楚「不会覆盖 organized.json」")
    check('h["state"] = organizer.state_health()' in srv,
          "存储健康接口里顺带带了 state（界面一次请求拿全）")

    print("[7] 前端契约")
    html = io.open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    check("st.unsafe" in html, "前端认 state.unsafe 这个字段")
    check("只读保护" in html and "不会被覆盖" in html,
          "横幅说清楚「你的 organized.json 不会被覆盖」")
    check("chkdsk" in html, "横幅给出了具体动作（chkdsk）")

    print()
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for m in FAILED:
            print("  - " + m)
        return 1
    print("OK %d 项全部通过" % len(PASSED))
    return 0


if __name__ == "__main__":
    sys.exit(main())
