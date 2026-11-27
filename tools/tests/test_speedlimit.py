#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全局限速（qB rate limiter）的回归测试（纯离线）。

为什么要有这个东西：
  刷流页以前只**显示**「全局限速 下 40.0MB/s · 上 10.0MB/s」，改它得开 qB 网页。
  2026-11-10 加了「限速」段，可以在刷流页直接调。

三条必须锁住的语义（错了会很严重）：
  1. **0 = 不限**。qB 上游源码里 `setDownloadLimitAction` 会把 `limit == 0`
     转成 `-1`（不限）。我们绝不能写成「0 = 0 速度」——那会把所有下载掐死。
  2. 只改一个方向时，另一个方向必须保持不动（不能顺手把上传改成下载的值）。
  3. 服务端必须夹住范围、挡住非数字，不让前端把 qB 写崩。

跑法：python tools/tests/test_speedlimit.py
"""

import inspect
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)          # 让 import server / brush 能找到
os.environ.setdefault("STATE_DIR",
                      tempfile.mkdtemp(prefix="mpj_speedlimit_"))

PASSED = []
FAILED = []


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (f"  {detail}" if detail else ""))
    (PASSED if cond else FAILED).append(msg)


def main():
    srv = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    html = open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()

    print("[1] 后端接口与语义")
    check('self.call("/api/v2/transfer/setDownloadLimit"' in srv,
          "用 qB 的 setDownloadLimit")
    check('self.call("/api/v2/transfer/setUploadLimit"' in srv,
          "用 qB 的 setUploadLimit")
    check("def set_transfer_limits" in srv and "def transfer_limits" in srv,
          "读/写两个方法都在")
    check('if parsed.path == "/api/speedlimit":' in srv, "有 /api/speedlimit 路由")
    check("_to_bps" in srv and "2000.0" in srv, "服务端夹住 0~2000 MB/s")
    check("限速值不是数字" in srv, "非数字要报错，不能静默写 0")
    # qB 内部把 -1 当「不限」，我们只允许 0..N，绝不能自己传负数
    seg = srv[srv.index("def set_transfer_limits"):]
    seg = seg[:700]
    check("max(0, int(dl))" in seg or "max(0, int(up))" in seg,
          "下发前把负值夹到 0（qB 自己会把 0 转成 -1 = 不限）")
    check("limit == 0" in srv or "0 → -1" in srv or "0 → -1" in srv,
          "注释里写清 0 = 不限（对应 qB 源码 limit==0 → -1）")

    print("\n[2] 只改单向不能影响另一向")
    import server                                     # noqa: E402
    calls = []

    def fake_call(self, path, form=None, retry=True):   # 必须带 self：它是类属性
        calls.append((path, dict(form or {})))
        return "0"

    real_call = server.QB.call
    server.QB.call = fake_call
    readback = {"dl": 41943040, "up": 10485760}
    try:
        qb = server.QB()
        # set_transfer_limits 末尾会调 transfer_limits（真去读 qB），这里替身掉
        qb.transfer_limits = lambda: {"dl": readback["dl"],
                                      "up": readback["up"]}
        qb.set_transfer_limits(dl=5 * 1024 * 1024, up=None)
        check(len(calls) == 1 and calls[0][0].endswith("setDownloadLimit"),
              "只给了 dl → 只调 setDownloadLimit", str([c[0] for c in calls]))
        calls.clear()
        qb.set_transfer_limits(dl=None, up=2 * 1024 * 1024)
        check(len(calls) == 1 and calls[0][0].endswith("setUploadLimit"),
              "只给了 up → 只调 setUploadLimit", str([c[0] for c in calls]))
        calls.clear()
        qb.set_transfer_limits(dl=0, up=0)
        check(len(calls) == 2, "两个都给 → 两个都调")
        check(all(c[1].get("limit") == 0 for c in calls),
              "不限就下发 0（不是 -1、也不是别的负数）",
              str([c[1] for c in calls]))
        calls.clear()
        qb.set_transfer_limits(dl=-100)
        check(calls[0][1].get("limit") == 0, "负数被夹到 0", str(calls[0][1]))
    finally:
        server.QB.call = real_call

    print("\n[3] brush 侧要立刻反映新值")
    import brush                                      # noqa: E402
    check(hasattr(brush, "set_limits"), "brush.set_limits 存在")
    brush._OV_CACHE.update({"ts": 1e9, "data": {"dl_limit": 1, "up_limit": 2}})
    brush.set_limits({"dl": 40 * 1024 * 1024, "up": 10 * 1024 * 1024})
    d = brush._OV_CACHE["data"]
    check(d["dl_limit"] == 40 * 1024 * 1024 and d["up_limit"] == 10 * 1024 * 1024,
          "缓存里的限速值被就地更新", str(d))
    check(brush._OV_CACHE["ts"] == 0.0, "同时把缓存标记过期，下一轮向 qB 校准")

    print("\n[4] 前端 UI：内联在实时速率行，不占独立区域")
    check('id="brLimSec"' not in html, "不再有独立的「全局限速」整块区域")
    check("brLimApply" not in html and "brRenderLim" not in html,
          "旧的独立区域渲染/提交函数已删除")
    check("function limBox" in html and "function limRead" in html,
          "内联控件 limBox / limRead 存在")
    check("function limApplyNow" in html and "function limScheduleApply" in html,
          "改动后自动下发（带防抖）")
    # 控件必须真的长在实时速率行里（brLive 里调用 limBox），而不是别处
    live = re.search(r"function brLive\(st\)\s*\{(.*?)\n\}", html, re.S)
    check(live is not None and "limBox('Dl'" in live.group(1)
          and "limBox('Up'" in live.group(1),
          "limBox 内联在 brLive 的下载/上传速率行")
    check("全局限速 <em>" not in html, "底部那行「全局限速 下 X · 上 Y」已去掉（避免重复）")
    # ★ 控件在 #brHead 里，而它每 5 秒整块重写：必须存/恢复输入，否则打字会被冲掉
    check("function _brKeepInput" in html and "function _brRestoreInput" in html,
          "有输入状态保持（值/焦点/光标）")
    check("_brRestoreInput(keepIn)" in html, "brRenderHead 重写后确实恢复了")
    check("data-prev-unit" in html, "单位切换会记录上一档（用于换算而不是重新解读数字）")
    check("limScheduleApply" in html and ", 400)" in html, "0.4 秒防抖，不每敲一下就下发")
    check("only\u76d1\u542c change" in html or "不监听 input" in html,
          "只监听 change（失焦/回车才触发），不会把「40」先按「4」发出去")
    check("st.qb_ok" in html, "qB 断开时禁用控件")
    # iOS 聚焦输入框会放大整页 —— 必须 16px（项目里已有的规矩）
    lim_input = re.search(r"\.limbox input\{[^}]*font-size:([\d.]+)px", html)
    check(lim_input is not None and float(lim_input.group(1)) >= 16,
          "输入框字号 >= 16px（iOS 聚焦不放大）",
          lim_input.group(1) if lim_input else "没找到")
    check(".limchip" not in html, "预设胶囊已去掉（内联后不需要，省宽度）")

    print("[5] 文案要把两条限速区分开（单种 vs 全局）")
    check("单种" in html and "互不覆盖" in html,
          "提示里说明「刷流的单种限速」和这条全局限速不是一回事")

    print("\n" + (f"全部通过（通过 {len(PASSED)}，失败 0）" if not FAILED
                  else f"失败 {len(FAILED)} 项（通过 {len(PASSED)}）"))
    for m in FAILED:
        print("   ✗ " + m)
    sys.stdout.flush()
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
