#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""刷流页的候选轮询节奏（纯静态断言，不启容器、不打站方）。

背景（2026-11-10）：用户长期看到「馒头限流，暂时取不到新种」，但查下来
**刷流引擎其实是关着的**（enabled=false）—— 提示来自刷流页面自己每 90 秒拉一次
候选池。开关关着的时候候选池根本不会被消费（没有补种），每拉一次就是一次真实的
馒头请求。

修法：轮询间隔按引擎开关动态调整 —— 开着 90 秒，关着 5 分钟。
本测试锁住这一点，防止以后被改回「固定 90 秒」。

跑法：python tools/tests/test_brush_poll.py
"""

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)

PASSED = []
FAILED = []


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (f"  {detail}" if detail else ""))
    (PASSED if cond else FAILED).append(msg)


def main():
    html = open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()

    print("[1] 候选轮询必须按引擎开关分档")
    m = re.search(r"function brEnter\(\)\s*\{(.*?)\n\}", html, re.S)
    check(m is not None, "找到 brEnter()")
    body = m.group(1) if m else ""
    check("BRUSH.ctick" in body, "候选池有独立定时器")
    check("90000" in body, "引擎开着：90 秒")
    check("300000" in body, "引擎关着：5 分钟（关键，防止关着还每 90 秒打站方）")
    check("BRUSH.st" in body and "enabled" in body, "按 BRUSH.st.enabled 判断")
    check("BRUSH.candAt" in body, "用上次拉取时间做间隔判断")
    check("document.hidden" in body, "后台标签页不轮询")

    print("[2] 固定 90 秒的老写法必须已经消失")
    old = re.findall(r"setInterval\(\(\)\s*=>\s*\{[^}]*loadBrushCands\(\)[^}]*\}\s*,\s*90000\)",
                     html, re.S)
    check(not old, "没有「固定 90000ms 直接拉候选」的定时器",
          str(old[:1])[:80])

    print("[3] 拉取时记时间戳（否则间隔判断永远成立）")
    m2 = re.search(r"async function loadBrushCands\(\)\s*\{(.{0,200})", html, re.S)
    check(m2 is not None and "BRUSH.candAt" in m2.group(1),
          "loadBrushCands 开头更新 BRUSH.candAt")

    print("[4] 限流态不清空已有候选（旧候选仍可手动加）")
    check("r.status === 429" in html, "识别 429")
    m3 = re.search(r"r\.status === 429\)?\s*\{(.{0,700})", html, re.S)
    seg = m3.group(1) if m3 else ""
    check("return" in seg, "429 分支直接返回，不覆盖 BRUSH.cands")
    check("!(BRUSH.cands || []).length" in seg, "只有本来就没候选时才显示占位文案")

    print("\n" + (f"全部通过（通过 {len(PASSED)}，失败 0）" if not FAILED
                  else f"失败 {len(FAILED)} 项（通过 {len(PASSED)}）"))
    for m in FAILED:
        print("   ✗ " + m)
    sys.stdout.flush()
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
