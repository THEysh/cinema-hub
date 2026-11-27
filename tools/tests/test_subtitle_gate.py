#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""补字幕的「没凭据就别排队」闸门（B35）。

2026-11-27 实盘：没配 OpenSubtitles 凭据时
  ① 入库器一次往补字幕队列排了 **201** 个文件；
  ② 每个任务先等 Jellyfin 索引（`SUB_WAIT`）、再在抓取那一步发现没凭据；
  ③ 于是每条约一分钟地空转，日志连刷几小时「媒体库扫描完成：待处理 1 个」，
     而那条**永远完成不了**（没凭据就不可能补上字幕）；
  ④ `subtitle_fetch.run()` 每次都先扫整个媒体库（拉 Jellyfin 条目、算时长）
     才失败 —— 白扫。

修法：
  · `subtitle_fetch.has_credentials()`：不抛异常地问一句有没有凭据；
  · `run()` 开头就判，没凭据直接返回 `{"skipped": "no_credentials"}`，连库都不扫；
  · `organizer` 发现没凭据时**排空整个队列**（201 个任务立刻放掉）；
  · `doctor` 里给一条 WARN，让「字幕不会自动补」这件事可见。

跑法：python tools/tests/test_subtitle_gate.py
"""

import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

os.environ.pop("OS_API_KEY", None)
os.environ.pop("OS_USERNAME", None)
os.environ.pop("OS_PASSWORD", None)

import subtitle_fetch as SF       # noqa: E402
import organizer as O             # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def main():
    print("[1] has_credentials 不抛异常、没配时返回 False")
    check(hasattr(SF, "has_credentials"), "有探测函数", "")
    try:
        got = SF.has_credentials()
        check(got is False, "没配 → False（没抛异常）", got)
    except Exception as exc:                  # noqa: BLE001
        check(False, "不该抛异常", "%s: %s" % (type(exc).__name__, exc))

    print("[2] 环境变量给上就认")
    os.environ["OS_API_KEY"] = "dummy-key-for-test"
    check(SF.has_credentials() is True, "OS_API_KEY 存在 → True", "")
    os.environ.pop("OS_API_KEY", None)
    check(SF.has_credentials() is False, "拿掉又变 False", "")

    print("[3] run() 没凭据时连库都不扫、直接返回")
    res = SF.run(paths=["/data/media/movies/x/x.mkv"])
    check(res.get("skipped") == "no_credentials", "返回 skipped=no_credentials", res)
    check(res.get("ok") == 0 and res.get("fail") == 0, "ok/fail 都是 0", res)
    check(res.get("pending") == [], "pending 空（不是「待处理 1 个」）", res)
    check("plans" in res and res["plans"] == 0, "plans=0（没扫库）", res)

    print("[4] 显式 skip_cred_check 仍可绕过（给测试/手工用）")
    src = io.open(os.path.join(TOOLS, "subtitle_fetch.py"), encoding="utf-8").read()
    check("skip_cred_check: bool = False" in src, "签名里有这个开关", "")
    check("if not skip_cred_check and not has_credentials()" in src,
          "判断顺序：先开关后凭据", "")

    print("[5] organizer：没凭据的任务直接丢 + 队列排空")
    osrc = io.open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
    check("def _drop_subtitle_backlog()" in osrc, "有排空函数", "")
    check("_drop_subtitle_backlog()" in osrc.split("def _subtitle_worker")[1][:1800],
          "发现没凭据时调用排空", "")
    check("if _SUB_NO_CRED[0]:" in osrc, "_subtitle_job 里先看标志", "")
    check("def subtitle_state()" in osrc, "有状态查询（给 doctor 用）", "")

    print("[6] 队列真的能排空")
    for i in range(3):
        try:
            O._sub_q.put_nowait({"path": "/tmp/x%d.mkv" % i, "tries": 0})
        except Exception:                      # noqa: BLE001
            pass
    before = O._sub_q.qsize()
    n = O._drop_subtitle_backlog()
    check(before >= 3 and n >= 3, "排空前 ≥3 个、排空返回 ≥3", (before, n))
    check(O._sub_q.qsize() == 0, "排空后队列空", O._sub_q.qsize())

    print("[7] subtitle_state 说真话")
    st = O.subtitle_state()
    check(set(("creds", "queued", "auto", "max")) <= set(st), "四个字段齐全", st)

    print("[8] doctor 会把「没凭据」报出来")
    dsrc = io.open(os.path.join(TOOLS, "doctor.py"), encoding="utf-8").read()
    check("def check_subtitles()" in dsrc, "有这项体检", "")
    check('("补字幕", check_subtitles)' in dsrc, "注册进 CHECKS", "")
    check("字幕不会自动补" in dsrc, "文案说明后果", "")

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
