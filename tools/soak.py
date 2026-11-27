# -*- coding: utf-8 -*-
"""浸泡测试：连续压 N 分钟，看 finder 的 fd / 线程 / RSS 有没有单调上涨。

用法（参数单位是**分钟**，可以给小数）：
    python tools/soak.py                 # 默认 8 分钟、每 10 秒采样
    python tools/soak.py 0.5             # 冒烟 30 秒
    python tools/soak.py 1440            # 24 小时（真正的长跑，挂后台）

★ 2026-11-21（第五十三轮）：这里的示例原来写成 `python tools/soak.py 60  # 只跑 60 秒`，
  而参数其实是分钟 —— 想冒烟 1 分钟的人会**压整整一小时**。自己用一次就踩到了。
  另外重定向到文件时 Python 会整块缓冲，跑着的进度一行都看不到（要等结束才刷），
  所以 `main()` 里把 stdout 切成行缓冲。

只打只读接口：`/api/ping`、`/api/jobs`、`/api/brush/status`、`/api/portal`、
`/api/organized`、`/api/library`，每 6 轮补一次贵的（`scan/gaps?fresh=1`、
`reconcile/plan?fresh=1`），每 12 轮走一次播放页。**不改任何数据**。

判定口径：末段 25% 采样 vs 首段 25% 采样。
- fd / 线程涨 > 20 且不回落 → 泄漏；
- RSS 涨 > 60 MB → 可疑（缓存也会涨，所以给了宽一点的阈值）。
2026-11-20 实测 8 分钟：fd 7→6、线程 10→10、RSS 75→78 MB、296 次请求全 200、日志 2.9 行/分钟。
"""
import argparse
import http.cookiejar
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DUR = 480          # 由 main() 里的参数覆盖
STEP = 10.0

env = {}
for ln in open(os.path.join(ROOT, ".env"), encoding="utf-8"):
    ln = ln.strip()
    if ln and not ln.startswith("#") and "=" in ln:
        k, v = ln.split("=", 1)
        env[k.strip()] = v.strip()

BASE = "http://127.0.0.1:%s" % env.get("FINDER_PORT", "44881")
cj = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))


def login():
    data = urllib.parse.urlencode({"user": env["FINDER_USER"],
                                   "pass": env["FINDER_PASS"]}).encode()
    op.open(BASE + "/login", data, timeout=20).read()


def get(path, timeout=60):
    t0 = time.time()
    try:
        r = op.open(BASE + path, timeout=timeout)
        body = r.read()
        return r.status, len(body), time.time() - t0
    except Exception as exc:                                  # noqa: BLE001
        return "ERR:%s" % type(exc).__name__, 0, time.time() - t0


def post(path, obj, timeout=60):
    req = urllib.request.Request(BASE + path, data=json.dumps(obj).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        r = op.open(req, timeout=timeout)
        return r.status, len(r.read())
    except Exception as exc:                                  # noqa: BLE001
        return "ERR:%s" % type(exc).__name__, 0


def metrics():
    sh = ("pid=$(pgrep -f 'python.*server.py' | head -1); "
          "echo pid=$pid; "
          "echo fd=$(ls /proc/$pid/fd 2>/dev/null | wc -l); "
          "echo thr=$(awk '/^Threads:/{print $2}' /proc/$pid/status); "
          "echo rss=$(awk '/^VmRSS:/{print $2}' /proc/$pid/status)")
    out = subprocess.run(["docker", "exec", "finder", "sh", "-c", sh],
                         capture_output=True, text=True)
    d = {}
    for line in (out.stdout or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip()
    return d


def log_lines():
    out = subprocess.run(["docker", "logs", "--tail", "20000", "finder"],
                         capture_output=True, text=True, errors="replace")
    return len((out.stdout or "").splitlines()) + len((out.stderr or "").splitlines())


def main(dur=None):
    global DUR
    if dur:
        DUR = int(dur)
    login()
    print("登录完成，开始 %d 秒浸泡（每 %.0fs 采样）" % (DUR, STEP))
    samples = []
    t_end = time.time() + DUR
    i = 0
    log0 = log_lines()
    codes = {}
    while time.time() < t_end:
        # 每轮混合请求（约 6 个）
        for path in ("/api/ping", "/api/jobs", "/api/brush/status", "/api/portal",
                     "/api/organized?limit=20", "/api/library"):
            code, n, dt = get(path, timeout=30)
            codes[code] = codes.get(code, 0) + 1
        # 每 6 轮（≈60s）加一次贵的
        if i % 6 == 0:
            for path in ("/api/scan/gaps?fresh=1", "/api/reconcile/plan?fresh=1"):
                code, n, dt = get(path, timeout=180)
                codes[code] = codes.get(code, 0) + 1
                print("  贵接口 %-34s %s %.1fs %dB" % (path, code, dt, n))
        # 每 12 轮（≈120s）走一次播放链路
        if i % 12 == 0:
            code, n, dt = get("/stream/api/list", timeout=60)
            try:
                lst = json.loads(op.open(BASE + "/stream/api/list", timeout=60).read())
            except Exception:                                 # noqa: BLE001
                lst = []
            hashes = [t["hash"] for t in (lst or []) if t.get("hash")]
            if hashes:
                code, n, dt = get("/play/%s/0" % hashes[0], timeout=90)
                codes[code] = codes.get(code, 0) + 1
                print("  播放页 %s %.1fs %dB" % (code, dt, n))
        m = metrics()
        m["t"] = round(time.time() - (t_end - DUR), 1)
        samples.append(m)
        print("  t=%5.0fs fd=%-4s thr=%-3s rss=%skB" % (m["t"], m.get("fd"), m.get("thr"), m.get("rss")))
        i += 1
        time.sleep(max(0.0, STEP - (time.time() % STEP)))

    log1 = log_lines()
    print("\n请求码分布：%r" % (codes,))
    print("日志行数：%d → %d（+%d，约 %.1f 行/分钟）"
          % (log0, log1, log1 - log0, (log1 - log0) / (DUR / 60.0)))

    def seg(key, frac):
        vals = [int(s[key]) for s in samples if s.get(key) and s[key].isdigit()]
        if not vals:
            return None
        k = max(1, int(len(vals) * frac))
        tail_vals = vals[-k:]
        # 末段的波动幅度：用来区分「阶梯式上升后走平」和「还在往上爬」
        spread = max(tail_vals) - min(tail_vals)
        return (sum(vals[:k]) / float(k), sum(vals[-k:]) / float(k),
                vals[0], vals[-1], spread)

    bad = 0
    for key, limit, name in (("fd", 20, "文件描述符"), ("thr", 20, "线程")):
        r = seg(key, 0.25)
        if not r:
            print("✗ 采样里没有 %s" % key)
            bad += 1
            continue
        head, tail, first, last, spread = r
        grown = tail - head
        flag = "✓" if grown <= limit else "✗"
        if grown > limit:
            bad += 1
        print("%s %s：首段均值 %.1f → 末段均值 %.1f（%+0.1f），首 %s 末 %s"
              % (flag, name, head, tail, grown, first, last))
        # ★ 2026-11-21（第五十四轮）：涨了但末段是平的（波动 ≤2）时要说清楚，
        #   否则「线程 10 → 22 ✓」这种行看起来自相矛盾 —— 那是线程池预热，
        #   一次性抬上去就不动了（实测后续 5 次贵接口调用 +0、静置 +0）。
        if flag == "✓" and grown > 1 and spread <= 2:
            print("    └ 阶梯式上升后走平（波动 %d），多半是线程池预热，不是泄漏" % spread)
    r = seg("rss", 0.25)
    if r:
        head, tail, first, last, _spread = r
        flag = "✓" if (tail - head) <= 60000 else "✗"
        if tail - head > 60000:
            bad += 1
        print("%s 内存：%.0f MB → %.0f MB（%+.1f MB）"
              % (flag, head / 1024, tail / 1024, (tail - head) / 1024))
    print("\n%s" % ("✓ 没有单调上涨" if not bad else "✗ %d 项可疑，需要看具体曲线" % bad))
    return 1 if bad else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="finder 浸泡测试（只读）")
    # 重定向到文件时也要能看见进度（默认是块缓冲，跑一小时都不出一行）
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:              # noqa: BLE001 —— 老 Python / 非常规 stdout
        pass
    ap.add_argument("minutes", nargs="?", type=float, default=None,
                    help="跑多少分钟，默认 8（24 小时就写 1440）")
    args = ap.parse_args()
    sys.exit(main(args.minutes * 60 if args.minutes else None))
