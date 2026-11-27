#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""刷流候选：两个分区**轮流真查**，一轮只发一份请求（纯离线）。

背景（2026-11-10）：馒头按请求数限速（1 req/s、突发 3），而刷流每轮原本要查
「综合 + 成人」两个分区，再叠加传输层对 4 个边缘 IP 的并发放大，一次轮询就是
8 个请求。传输层已经改成「只发一次」，这里再把它减半：一轮只真查一个分区，
另一个分区读缓存，下一轮交换。

代价只有一个：轮空的那个分区晚一轮（90 秒）更新，而候选池本来就是这个刷新节奏。

跑法：python tools/tests/test_brush_modes.py
"""

import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import brush                                                     # noqa: E402

# 一开始就把真实实现存下来：[1] 会把 brush._fetch_mode 换成替身，之后再取就晚了
REAL_FETCH = brush._fetch_mode

PASSED = []
FAILED = []


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (f"  {detail}" if detail else ""))
    (PASSED if cond else FAILED).append(msg)


FETCHED = []


def fake_fetch(mode, ttl):
    """记录「这一轮真查了谁」，并写进模式缓存（模拟成功取到 1 条）。"""
    FETCHED.append(mode)
    rows = [{"tid": mode + "-1", "name": mode + " 的种子", "size": 1024 ** 3,
             "seeders": 1, "leechers": 1, "free": True, "free_left_h": 10}]
    brush._MODE_CACHE[mode] = {"ts": time.time(), "rows": rows}
    return rows


def call_once():
    """模拟一次 candidates()：先清掉 60 秒的合并缓存，确保真的走进分区逻辑。"""
    brush._LAST_CAND.update({"ts": 0.0, "rows": []})
    return brush.candidates(force=True)


def main():
    import json
    brush._cfg["modes"] = ["normal", "adult"]
    brush._search = lambda mode, page, size: []      # 只要非 None；真取数被 _fetch_mode 替身接管
    brush._MODE_CACHE.clear()
    brush._MODE_ERR.clear()
    brush._MODE_TURN["i"] = -1
    brush._fetch_mode = fake_fetch
    brush._score = lambda r, ts: {"tid": r["tid"], "name": r["name"], "score": 1.0}

    print("[1] 首次两个分区都要真查（否则轮空那栏永远是空的）")
    FETCHED.clear()
    rows = call_once()
    check(FETCHED == ["normal", "adult"], "首轮补查两个分区", str(FETCHED))
    check(len(rows) == 2, "合并结果里两个分区都在", "%d 条" % len(rows))

    print("\n[2] 之后一轮只真查一个分区")
    FETCHED.clear()
    rows = call_once()
    check(len(FETCHED) == 1, "本轮只发 1 份请求", str(FETCHED))
    check(len(rows) == 2, "轮空分区的缓存仍然并进结果", "%d 条" % len(rows))

    print("\n[3] 分区要交替，不能总查同一个")
    brush._MODE_TURN["i"] = -1          # 从「下一轮查 normal」重新开始数
    FETCHED.clear()
    for _ in range(4):
        call_once()
    check(FETCHED == ["normal", "adult", "normal", "adult"], "顺序交替",
          str(FETCHED))
    check(all(a != b for a, b in zip(FETCHED, FETCHED[1:])), "没有连续两轮查同一分区",
          str(FETCHED))

    print("\n[4] 只配了一个分区时不做交替")
    brush._cfg["modes"] = ["normal"]
    brush._MODE_CACHE.clear()
    brush._MODE_TURN["i"] = -1
    FETCHED.clear()
    for _ in range(3):
        call_once()
    check(FETCHED == ["normal", "normal", "normal"], "每轮都查唯一那个分区", str(FETCHED))

    print("\n[5] 分区被限流时保留上一轮的行（别把候选清空）")
    real_fetch = REAL_FETCH
    brush._cfg["modes"] = ["normal", "adult"]
    brush._MODE_CACHE.clear()
    brush._MODE_ERR.clear()
    brush._MODE_TURN["i"] = -1
    brush._fetch_mode = fake_fetch
    call_once()                       # 两个分区都拿到缓存

    def throttled_search(mode, page, size):
        raise RuntimeError("請求過於頻繁")

    brush._fetch_mode = real_fetch    # 走真实逻辑：失败时回退到上一轮缓存
    brush._search = throttled_search
    for v in brush._MODE_CACHE.values():
        v["ts"] -= 999                # 让缓存过期，逼它真查一次
    FETCHED.clear()
    rows = call_once()
    check(len(rows) == 2, "限流时仍返回上一轮的候选", "%d 条" % len(rows))
    check(bool(brush._MODE_ERR), "限流记进分模式错误", str(brush._MODE_ERR))

    # [6] 没接上馒头接口时（MTEAM_API_KEY 空），手动加种要给人话，不能吐 TypeError
    _keep = brush._torrent
    brush._torrent = None
    try:
        ok, msg = brush.add("123456")
        check(ok is False and "馒头" in msg and "NoneType" not in msg,
              "未配置馒头时加种给人话", msg)
    finally:
        brush._torrent = _keep

    # [7] 候选行要标「按当前配额放得下吗」——2026-11-20「点加入没反应」的根因之一：
    #     quota_ratio 只有 2%，两颗盘各剩 46/56 GB，候选池里 52~77 GB 的种根本加不进去，
    #     后端回「磁盘配额不足」而页面没显示原因。放不下的行必须能从数据上看出来。
    print("\n[7] 配额放得下 / 放不下 都要标出来")
    real_state = brush._disk_state
    brush._score = lambda r, ts: {"tid": r["tid"], "name": r["name"], "score": 1.0,
                                  "size": r["size"], "size_gb": round(r["size"] / 1024 ** 3, 1)}
    brush._disk_state = lambda: [{"id": "d1", "dir": "/tmp", "free": 1000 * 1024 ** 3,
                                  "quota": 50 * 1024 ** 3, "used": 0}]
    brush._MODE_CACHE.clear()
    brush._MODE_TURN["i"] = -1
    brush._search = lambda mode, page, size: []
    brush._cfg["modes"] = ["normal"]
    brush._cfg["min_free_after_gb"] = 25
    small = {"tid": "s1", "name": "小的", "size": 10 * 1024 ** 3, "seeders": 1,
             "leechers": 1, "free": True, "free_left_h": 10}
    big = {"tid": "b1", "name": "大的", "size": 80 * 1024 ** 3, "seeders": 1,
           "leechers": 1, "free": True, "free_left_h": 10}
    brush._fetch_mode = lambda mode, ttl: [small, big]
    rows = brush.candidates(force=True)
    by = {r["tid"]: r for r in rows}
    check(by["s1"].get("fit") is True, "10GB 放得下", str(by["s1"].get("fit")))
    check(by["b1"].get("fit") is False, "80GB 放不下（配额只剩 50GB）", str(by["b1"].get("fit")))
    check(by["b1"].get("quota_left_gb") == 50.0, "写明还剩多少 GB",
          str(by["b1"].get("quota_left_gb")))

    def boom():
        raise OSError("盘没了")

    brush._disk_state = boom
    rows = brush.candidates(force=True)
    check(all(r.get("fit") is True for r in rows), "盘读不到时不误判成「放不下」",
          str([r.get("fit") for r in rows]))
    check(all(r.get("quota_left_gb") is None for r in rows), "盘读不到时余额是 None",
          str([r.get("quota_left_gb") for r in rows]))
    brush._disk_state = real_state

    # [8] 「开着却什么都不加」要说得出原因 + 历史默认配额太紧要抬起来
    print("\n[8] 刷流没启动时说得清原因")
    import io
    import json as _json
    import tempfile as _tf
    import shutil as _sh

    saved_cfg = dict(brush._cfg)
    saved_state = brush._state
    saved_cand = brush.candidates
    saved_dsk = brush._disk_state
    saved_add = brush.add
    saved_last = brush._LAST_CAND
    try:
        brush._cfg = dict(brush.DEFAULTS)
        brush._cfg.update({"enabled": True, "max_active": 4})
        brush._state = {"items": {}, "error": "", "last_api": 0, "log": [], "stats": {}}
        brush._LAST_CAND = {"ts": 0, "rows": []}
        brush.candidates = lambda force=False: []
        brush._auto_fill()
        check("候选池" in str(brush._state.get("idle_why") or ""),
              "候选池空 → 说明是「没拉到合格免费种」：%r" % (brush._state.get("idle_why"),))

        brush._state["idle_why"] = ""
        brush._state["last_api"] = 0
        brush.candidates = lambda force=False: [{"tid": "1", "size": 60 * 1024 ** 3,
                                                 "score": 9.0, "name": "大种"}]
        brush._disk_state = lambda progress=None: [
            {"id": "d1", "root": "/data", "dir": "/data/brush",
             "free": 500 * 1024 ** 3, "quota": 20 * 1024 ** 3, "used": 0}]
        brush.add = lambda tid, by="auto": (False, "不该被调用")
        brush._auto_fill()
        why = str(brush._state.get("idle_why") or "")
        check("配额" in why and "GB" in why,
              "配额不够 → 说清「还剩多少 / 最小候选要多少」：%r" % (why,))

        brush._state["idle_why"] = ""
        brush._state["last_api"] = 0
        brush.candidates = lambda force=False: [{"tid": "1", "size": 30 * 1024 ** 3,
                                                 "score": 0.3, "name": "小种"}]
        brush._auto_fill()
        check("最低分" in str(brush._state.get("idle_why") or ""),
              "分数不够 → 说清是分数门槛：%r" % (brush._state.get("idle_why"),))
    finally:
        brush._cfg = saved_cfg
        brush._state = saved_state
        brush.candidates = saved_cand
        brush._disk_state = saved_dsk
        brush.add = saved_add
        brush._LAST_CAND = saved_last

    # 历史默认 2% 抬到默认值并落盘；用户自己设的大值不动
    tmpdir = _tf.mkdtemp(prefix="mpj_br_")
    old_file, old_cfg2 = brush.STATE_FILE, dict(brush._cfg)
    try:
        f = os.path.join(tmpdir, "brush.json")
        io.open(f, "w", encoding="utf-8").write(_json.dumps(
            {"config": {"enabled": True, "quota_ratio": 0.02}, "items": {}, "stats": {}}))
        brush.STATE_FILE = f
        brush._cfg = dict(brush.DEFAULTS)
        brush._load()
        check(abs(float(brush._cfg["quota_ratio"]) - float(brush.DEFAULTS["quota_ratio"])) < 1e-9,
              "旧默认 2%% 被抬到 %d%%" % int(brush.DEFAULTS["quota_ratio"] * 100),
              brush._cfg["quota_ratio"])
        on_disk = _json.load(io.open(f, encoding="utf-8"))
        check(abs(float(on_disk["config"]["quota_ratio"])
                  - float(brush.DEFAULTS["quota_ratio"])) < 1e-9,
              "而且写回了文件（不用等用户再点一次保存）")
        io.open(f, "w", encoding="utf-8").write(_json.dumps(
            {"config": {"enabled": True, "quota_ratio": 0.5}, "items": {}, "stats": {}}))
        brush._cfg = dict(brush.DEFAULTS)
        brush._load()
        check(abs(float(brush._cfg["quota_ratio"]) - 0.5) < 1e-9, "用户设得大的不动",
              brush._cfg["quota_ratio"])
    finally:
        brush.STATE_FILE, brush._cfg = old_file, old_cfg2
        _sh.rmtree(tmpdir, ignore_errors=True)

    print("\n" + (f"全部通过（通过 {len(PASSED)}，失败 0）" if not FAILED
                  else f"失败 {len(FAILED)} 项（通过 {len(PASSED)}）"))
    for m in FAILED:
        print("   ✗ " + m)
    sys.stdout.flush()
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
