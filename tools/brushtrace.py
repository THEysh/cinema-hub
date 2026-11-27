#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""刷流请求频率观察器：每 30 秒采样一次 /api/brush/status，记录 mteam_req。

只读本地接口，**不触发任何馒头请求**（status 不碰站方），所以观察本身
不会污染测量结果。

输出：每行一条 JSONL，最后打印汇总。

跑法：
  python tools/brushtrace.py            # 20 分钟
  python tools/brushtrace.py 600 20     # 10 分钟，20 秒一次

★ 这个脚本的用途是「限流不太对劲的时候，蹲一会儿看看速率到底是多少」。
  那种时候接口返回的字段本身也可能缺/变类型（服务正在重启、或者上游还没
  读到数据），所以这里每个字段都走 _num() 兜底：宁可那一列显示 None，
  也不能让观察器自己崩在算术上 —— 一崩就等于什么都没观察到。
"""
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = (os.environ.get("FINDER_BASE") or "http://127.0.0.1:44881").rstrip("/")
LOG = os.path.join(HERE, "brushtrace.log")


def get(path, timeout=20):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read())


def _num(v):
    """接口里的数字变成本地能算的数：None / 非数字字符串 / NaN → None。"""
    if isinstance(v, bool):
        return int(v)
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return None if v != v else v
    try:
        f = float(str(v).strip())
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def _flag(v):
    """开关类字段：字符串 "false"/"0"/"off" 不能当成 True（bool("false") 是 True）。"""
    if isinstance(v, str):
        return v.strip().lower() not in ("", "0", "false", "no", "off", "none", "null")
    return bool(v)


def sample(d, t=0):
    """把一次 /api/brush/status 的返回压成一行。任何字段都可能缺或类型不对。"""
    d = d if isinstance(d, dict) else {}
    r = d.get("mteam_req")
    r = r if isinstance(r, dict) else {}
    th = d.get("throttle")
    th = th if isinstance(th, dict) else {}
    left = _num(th.get("left"))
    items = d.get("items")
    return {
        "ts": time.strftime("%H:%M:%S"),
        "t": int(t),
        "n": _num(r.get("n")),
        "per_min": _num(r.get("per_min")),
        "level": _num(th.get("level")),
        "left": None if left is None else round(left),
        "active": _num(d.get("active")),
        "enabled": _flag(d.get("enabled")),
        "err": str(d.get("error") or "")[:40],
        "items": len(items) if isinstance(items, (list, dict)) else 0,
    }


def summarize(samples):
    """汇总成几行文字（不打印，方便测试直接断言）。"""
    lines = []
    if not samples:
        return ["一个样本都没采到（/api/brush/status 一直没给出有效响应？）"]
    ns = [x["n"] for x in samples if x["n"] is not None]
    if len(ns) >= 2:
        dur = (samples[-1]["t"] - samples[0]["t"]) or 1
        growth = ns[-1] - ns[0]
        lines.append("观察时长: %d 秒" % dur)
        lines.append("窗口内请求数: %d → %d（净增 %d）" % (ns[0], ns[-1], growth))
        lines.append("实测速率: %.2f 请求/分钟" % (growth / (dur / 60.0)))
        lines.append("峰值窗口内请求数: %d" % max(ns))
    else:
        lines.append("窗口内请求数只有 %d 个有效样本，算不出速率" % len(ns))
    lv = [x["level"] for x in samples if x["level"] is not None]
    if lv:
        lines.append("档位变化: %s → %s（最大 %s）" % (lv[0], lv[-1], max(lv)))
    else:
        lines.append("档位: 一次都没取到")
    errs = [x["err"] for x in samples if x["err"]]
    lines.append("出现错误: %d 次%s" % (len(errs), ("：" + errs[0]) if errs else ""))
    acts = [x["active"] for x in samples if x["active"] is not None]
    if acts:
        lines.append("活动种: %s → %s" % (acts[0], acts[-1]))
    else:
        lines.append("活动种: 一次都没取到")
    return lines


def write_log(samples, path=None):
    path = path or LOG
    try:
        with open(path, "w", encoding="utf-8") as f:
            for s in samples:
                f.write(json.dumps(s, ensure_ascii=False) + "\n")
        return path
    except OSError as exc:
        print("写日志失败：%r" % (exc,))
        return ""


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        dur = float(argv[0]) if argv else 1200.0
    except ValueError:
        dur = 1200.0
    try:
        gap = float(argv[1]) if len(argv) > 1 else 30.0
    except ValueError:
        gap = 30.0
    dur = max(1.0, min(dur, 86400.0))
    gap = max(1.0, min(gap, 3600.0))
    t0 = time.time()
    samples = []
    print("开始观察 %.0f 秒，每 %.0f 秒采样一次（不触发馒头请求）" % (dur, gap))
    print("%-8s %-7s %-6s %-6s %-4s %-4s %s"
          % ("时刻", "窗口内", "每分", "档位", "活动", "开关", "错误"))
    while time.time() - t0 < dur:
        try:
            d = get("/api/brush/status")
        except Exception as exc:                      # noqa: BLE001
            print("  采样失败：%r" % (exc,))
            time.sleep(gap)
            continue
        try:
            row = sample(d, round(time.time() - t0))
        except Exception as exc:                      # noqa: BLE001
            print("  这次返回看不懂，跳过：%r" % (exc,))
            time.sleep(gap)
            continue
        samples.append(row)
        print("%-8s %-7s %-6s %-6s %-4s %-4s %s"
              % (row["ts"], row["n"], row["per_min"], row["level"],
                 row["active"], "开" if row["enabled"] else "关", row["err"]))
        time.sleep(gap)

    print("\n================ 汇总 ================")
    for line in summarize(samples):
        print(line)
    if samples:
        out = write_log(samples)
        if out:
            print("明细已写入 %s" % out)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
