# -*- coding: utf-8 -*-
"""逐站健康检查（tools/indexer_health.py）—— 93 行、此前零测试。

它是「哪个站真的查了、哪个站被 Prowlarr 静默跳过」的唯一判据，所以**判定错了比
没判定更糟**：把坏站显示成「真查无结果」，人就会以为那个站只是没这个片。

2026-11-25 修掉的一处：HTTP 200 但 body 不是 JSON 列表时 n=-1，旧代码落进
「真查无结果」那一档。现在单列一档「响应异常」。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import indexer_health as H                                     # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


def r(code=200, n=0, t=0.1, err=None, rel=0):
    return {"code": code, "n": n, "t": t, "err": err, "rel": rel}


def main():
    print("[1] 五个判定档：每一档都各归各位")
    check(H.verdict(r(code=400, n=-1)) == "禁用/不可用", "400 → 被 Prowlarr 禁用")
    check(H.verdict(r(code=403, n=-1)) == "错误 403", "其它非 200 → 错误码")
    check(H.verdict(r(code=-1, n=-1, err="timed out")) == "错误 -1", "连不上（code -1）→ 错误")
    check(H.verdict(r(n=0, t=0.3)) == "被跳过", "秒回 0 条 → 被跳过")
    check(H.verdict(r(n=0, t=6.5)) == "真查无结果", "慢慢查完 0 条 → 真没结果")
    check(H.verdict(r(n=37, t=2.0, rel=3)) == "正常", "有结果 → 正常")

    print()
    print("[2] n 缺失/为负：不许落进「真查无结果」")
    check(H.verdict(r(n=-1, t=9.0)) == "响应异常（不是 JSON 列表）",
          "n=-1（HTTP 200 但 body 不是列表）→ 单列一档", H.verdict(r(n=-1, t=9.0)))
    check(H.verdict({"code": 200, "t": 1.0}) == "响应异常（不是 JSON 列表）",
          "n 字段缺失也按异常处理", H.verdict({"code": 200, "t": 1.0}))
    check(H.verdict(r(n="12")) == "正常", "n 是字符串数字也能判")

    print()
    print("[3] 探测结果结构：probe() 的返回形状是 verdict() 的输入契约")
    orig = H.urllib.request.urlopen

    class FakeResp(object):
        status = 200

        def __init__(self, body):
            self._b = body

        def read(self):
            return self._b

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    try:
        H.urllib.request.urlopen = lambda req, timeout=0: FakeResp(
            b'[{"title": "Frieren S01 1080p"}, {"title": "other"}]')
        got = H.probe("Frieren", 1, cats=[5000])
        check(got["code"] == 200 and got["n"] == 2, "正常响应：条数对", got)
        check(got["rel"] == 1, "相关条数按标题算", got["rel"])

        H.urllib.request.urlopen = lambda req, timeout=0: FakeResp(b"<html>oops</html>")
        got = H.probe("Frieren", 1)
        check(got["n"] == -1, "非 JSON → n=-1（交给 verdict 说清）", got)
        check(H.verdict(got) == "响应异常（不是 JSON 列表）", "并且最终判定不是「真查无结果」")

        def boom(req, timeout=0):
            raise TimeoutError("timed out")
        H.urllib.request.urlopen = boom
        got = H.probe("Frieren", 1)
        check(got["code"] == -1 and "timed out" in (got["err"] or ""),
              "连不上：code=-1 且带原因", got)
        check(H.verdict(got) == "错误 -1", "判定为错误")
    finally:
        H.urllib.request.urlopen = orig

    print()
    print("[4] 模块级常量来自 .env（端口随机化）")
    check(isinstance(H.PROWLARR, str) and H.PROWLARR.startswith("http"),
          "Prowlarr 地址拼成 URL", H.PROWLARR)
    check(isinstance(H.KEY, str), "API key 是字符串（可能为空）")


try:
    main()
finally:
    pass

print()
if FAILED:
    print("ok=0 fail=%d" % len(FAILED))
    print("失败项：%r" % (FAILED,))
    sys.exit(1)
print("ok=%d fail=0" % len(PASSED))
