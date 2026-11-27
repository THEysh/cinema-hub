# -*- coding: utf-8 -*-
"""刷流频率观察器（tools/brushtrace.py）—— 2026-11-25 的健壮性缺陷。

这个脚本的用途是「限流看着不对劲，蹲 20 分钟量一下实际速率」。而那种时候
/api/brush/status 的字段本身就可能缺、是 None、是字符串（服务刚重启、上游
还没读到数）。原来每一处都是直接算术：

    growth = ns[-1] - ns[0]          # n 是 "12" 就 TypeError
    max(lv or [0])                   # 档位里有 None 就 TypeError
    lv[0], lv[-1]                    # 一个样本都没采到就 IndexError
    row["enabled"] = bool(...)       # 字符串 "false" 是 True，状态显示反了

结果就是观察器在**最该给结论的时候自己崩掉**，还崩在最后打印汇总那一步 ——
前面蹲的 20 分钟白等。
"""
import io
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
PROJECT = Path(TOOLS).parent
sys.path.insert(0, TOOLS)

import brushtrace as bt                                               # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


def status(n=100, per_min=5.0, level=1, left=900, active=3, enabled=True,
           err="", items=None):
    return {"mteam_req": {"n": n, "per_min": per_min},
            "throttle": {"level": level, "left": left},
            "active": active, "enabled": enabled, "error": err,
            "items": items if items is not None else [{"hash": "a"}]}


class Clock:
    def __init__(self):
        self.t = 1e6


class ShimTime:
    """替掉 bt.time：time() 走假时钟，sleep() 只推进时钟不许真睡。"""

    def __init__(self, clock):
        self.c = clock

    def time(self):
        return self.c.t

    def sleep(self, sec):
        self.c.t += max(0.0, float(sec or 0))

    def strftime(self, fmt):
        return "00:00:00"


def run_main(argv, payloads, logpath, sampler=None):
    """跑 main()：get 按顺序吐 payload（可以是异常对象），不碰网络。"""
    clock = Clock()
    old_time, old_get, old_log, old_sample = bt.time, bt.get, bt.LOG, bt.sample
    seq = list(payloads)

    def fake_get(path, timeout=20):
        item = seq.pop(0) if seq else {}
        if isinstance(item, Exception):
            raise item
        return item

    bt.time = ShimTime(clock)
    bt.get = fake_get
    bt.LOG = logpath
    if sampler is not None:
        bt.sample = sampler
    buf = io.StringIO()
    try:
        with io.StringIO() as err:
            old_err, sys.stderr = sys.stderr, err
            try:
                import contextlib
                with contextlib.redirect_stdout(buf):
                    rc = bt.main(argv)
            finally:
                sys.stderr = old_err
    finally:
        bt.time, bt.get, bt.LOG, bt.sample = old_time, old_get, old_log, old_sample
    return rc, buf.getvalue()


def main():
    print("[1] sample()：正常返回")
    row = bt.sample(status(), 12)
    check(row["n"] == 100 and row["per_min"] == 5.0, "数字照搬", row)
    check(row["level"] == 1 and row["left"] == 900, "档位与余量", row)
    check(row["enabled"] is True and row["active"] == 3, "开关与活动种", row)
    check(row["t"] == 12, "t 是整数秒", row["t"])

    print("[2] sample()：字段缺失/类型不对都不许抛")
    for bad, label in ((None, "整个返回是 None"),
                       ("不是字典", "返回是字符串"),
                       ({}, "空字典"),
                       ({"mteam_req": None, "throttle": [], "items": 5},
                        "里层类型不对"),
                       ({"mteam_req": {"n": "12", "per_min": "n/a"},
                         "throttle": {"level": "1", "left": "3.6"},
                         "active": "1", "enabled": "false", "error": 123},
                        "全是字符串")):
        try:
            r2 = bt.sample(bad, 0)
            ok = True
        except Exception as exc:                                     # noqa: BLE001
            r2 = {}
            ok = False
            print("     （%s 抛了 %r）" % (label, exc))
        check(ok, "%s：不抛" % label)
        check(isinstance(r2.get("items"), int), "%s：items 仍是整数" % label,
              r2.get("items"))
    r3 = bt.sample({"mteam_req": {"n": "12"}, "enabled": "false", "items": 5})
    check(r3["n"] == 12, "数字字符串转成数字", r3["n"])
    check(r3["enabled"] is False, "enabled='false' 判成关（bool('false') 是 True）",
          r3["enabled"])
    check(r3["items"] == 0, "items 不是列表 → 0", r3["items"])

    print("[3] _num / _flag")
    check(bt._num(None) is None and bt._num("n/a") is None, "取不到就是 None")
    check(bt._num("3.6") == 3.6 and bt._num(True) == 1, "字符串与布尔")
    check(bt._num(float("nan")) is None, "NaN 当没有")
    check(bt._flag("off") is False and bt._flag("1") is True, "开关字符串")
    check(bt._flag(None) is False and bt._flag(3) is True, "None / 数字")

    print("[4] summarize：一个样本都没有（原来在 lv[0] 上 IndexError）")
    lines = bt.summarize([])
    check(lines and "一个样本都没采到" in lines[0], "给出「没采到」而不是崩", lines)

    print("[5] summarize：只有 1 个样本 / n 全是 None")
    lines2 = bt.summarize([bt.sample(status(), 0)])
    check(any("有效样本" in x for x in lines2), "算不出速率就说算不出", lines2)
    rows = [bt.sample({"mteam_req": {"n": None}, "throttle": {"level": None},
                       "active": None}, i) for i in (0, 5)]
    lines3 = bt.summarize(rows)
    check(any("档位: 一次都没取到" in x for x in lines3), "档位缺失说缺", lines3)
    check(any("活动种: 一次都没取到" in x for x in lines3), "活动种缺失说缺", lines3)
    check(all("左" not in x for x in lines3), "没有把 None 拿去 max()")

    print("[6] summarize：正常两段样本，速率算得对")
    s = [bt.sample(status(n=100), 0), bt.sample(status(n=160), 60)]
    lines4 = bt.summarize(s)
    check(any("净增 60" in x for x in lines4), "净增算对", lines4)
    check(any("60.00 请求/分钟" in x for x in lines4),
          "速率算对（60 秒净增 60 → 60/分钟）", lines4)

    print("[7] main()：假时钟跑 3 轮，日志落到指定路径")
    tmp = tempfile.mkdtemp(prefix="bt_")
    logp = os.path.join(tmp, "brushtrace.log")
    try:
        rc, out = run_main(["3", "1"], [status(), status(n=110),
                                        status(n=120)], logp)
        check(rc == 0, "退出码 0", rc)
        check("开始观察 3 秒" in out, "打了开头一行（参数被用上）", out[:60])
        check(os.path.exists(logp), "日志文件写出来了")
        rows = [json.loads(x) for x in
                open(logp, encoding="utf-8").read().splitlines() if x]
        check(len(rows) == 3, "3 个样本都进日志", len(rows))
        check("实测速率" in out, "汇总里有速率")
    finally:
        for n in os.listdir(tmp):
            os.remove(os.path.join(tmp, n))
        os.rmdir(tmp)

    print("[8] main()：接口一直失败 → 不崩，汇总说没采到")
    tmp2 = tempfile.mkdtemp(prefix="bt_")
    try:
        rc2, out2 = run_main(["2", "1"], [RuntimeError("boom")] * 5,
                             os.path.join(tmp2, "x.log"))
        check(rc2 == 0, "退出码 0", rc2)
        check("采样失败" in out2, "每次失败都说一句")
        check("一个样本都没采到" in out2, "汇总给出结论", out2[-120:])
    finally:
        for n in os.listdir(tmp2):
            os.remove(os.path.join(tmp2, n))
        os.rmdir(tmp2)

    print("[9] main()：某一次 payload 处理炸了 → 跳过它继续，不终止观察")
    tmp3 = tempfile.mkdtemp(prefix="bt_")
    calls = {"n": 0}
    real_sample = bt.sample

    def flaky(d, t=0):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ValueError("第 2 次看不懂")
        return real_sample(d, t)

    try:
        rc3, out3 = run_main(["3", "1"], [status(), status(), status(), status()],
                             os.path.join(tmp3, "y.log"), sampler=flaky)
        check(rc3 == 0, "退出码 0", rc3)
        check("看不懂" in out3, "把跳过的那次说出来")
        rows3 = [json.loads(x) for x in
                 open(os.path.join(tmp3, "y.log"), encoding="utf-8")
                 .read().splitlines() if x]
        check(len(rows3) == 2, "坏的那次没进日志，其余照常记", len(rows3))
    finally:
        for n in os.listdir(tmp3):
            os.remove(os.path.join(tmp3, n))
        os.rmdir(tmp3)

    print("[10] 参数容错：不给参数 / 给了非数字都不许抛")
    rc4, out4 = run_main([], [], os.path.join(tempfile.gettempdir(),
                                              "bt_never_written.log"))
    check("1200" in out4 or "开始观察" in out4, "无参数时用默认值", out4[:40])

    print("[11] 静态：原始字段不许直接参与算术")
    src = open(os.path.join(TOOLS, "brushtrace.py"), encoding="utf-8").read()
    check("def _num(" in src and "def _flag(" in src, "兜底函数在")
    check("_num(r.get(\"n\"))" in src, "n 走 _num")
    check("max(lv or [0])" not in src, "没有把 None 塞进 max()")


main()

print()
if FAILED:
    print("ok=0 fail=%d" % len(FAILED))
    print("失败项：%r" % (FAILED,))
    sys.exit(1)
print("ok=%d fail=0" % len(PASSED))
