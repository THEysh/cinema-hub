# -*- coding: utf-8 -*-
"""`meta_cache.json` 这份落盘文件的契约（第五十三轮）。

为什么单独测它：它是**共享 TMDB key 的额度账本** —— 丢一次就要重新问一遍，
而「丢」的方式很安静（文件还在、内容是旧的）。

[1] 进程退出时把 15/20 秒窗口里的增量带走（F-109：实测 40 条只落 10 条）
[2] 坏文件不拦启动（垃圾 JSON / 数组 / 空文件）
[3] 并发落盘：文件任何时刻都是合法 JSON，最终包含全部键
[4] 上限 500：灌 600 条，文件里不超过 500
[5] `flush` 幂等、不留 .tmp 残渣、把待触发的定时器撤掉
[6] 读回时丢弃形状不对的条目（没有 match / 不是对象）

跑法：PYTHONUTF8=1 python tools/tests/test_meta_cache_file.py
"""
import glob
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOOLS)

STATE = tempfile.mkdtemp(prefix="metacache_")
os.environ["STATE_DIR"] = STATE
os.environ["QB_URL"] = "http://127.0.0.1:1"
os.environ["PROWLARR_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["TMDB_API_KEY"] = "x" * 32
os.environ.setdefault("FINDER_USER", "u")
os.environ.setdefault("FINDER_PASS", "p")

import server as S

OK = [0, 0]
FILE = os.path.join(STATE, "meta_cache.json")


def check(cond, msg, extra=""):
    if cond:
        OK[0] += 1
        print("  ✓ %s%s" % (msg, ("  " + str(extra)) if extra else ""))
    else:
        OK[1] += 1
        print("  ✗ %s%s" % (msg, ("  " + str(extra)) if extra else ""))


def wipe():
    S._META_CACHE.clear()
    with S._META_SAVE_LOCK:
        t = S._META_SAVE_TS.get("timer")
        S._META_SAVE_TS["timer"] = None
        S._META_SAVE_TS["at"] = 0.0
    if t is not None:
        try:
            t.cancel()
        except Exception:      # noqa: BLE001
            pass
    for p in glob.glob(FILE + "*"):
        try:
            os.remove(p)
        except OSError:
            pass


def entry(i):
    return {"match": {"id": i}, "alts": [], "ts": time.time()}


CHILD = """
import os, sys, time
sys.path.insert(0, r"__TOOLS__")
import server as S
for i in range(10):
    S._META_CACHE["warm%d|" % i] = {"match": {"id": i}, "alts": [], "ts": time.time()}
S._meta_cache_save_later()
time.sleep(0.4)
for i in range(30):
    S._META_CACHE["late%d|" % i] = {"match": {"id": i}, "alts": [], "ts": time.time()}
S._meta_cache_save_later()
"""


def main():
    print("[1] 进程退出时，窗口内的增量要一起落盘（F-109）")
    wipe()
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["STATE_DIR"] = STATE
    script = os.path.join(STATE, "child.py")
    open(script, "w", encoding="utf-8").write(CHILD.replace("__TOOLS__", TOOLS))
    r = subprocess.run([sys.executable, script], env=env, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=180)
    if r.returncode != 0:
        check(False, "子进程正常退出", (r.stderr or "")[-300:])
    else:
        d = json.load(open(FILE, encoding="utf-8"))
        late = [k for k in d if k.startswith("late")]
        check(len(late) == 30, "退出前的 30 条也落盘了", "%d 条（总 %d）" % (len(late), len(d)))
        check(len(d) == 40, "总数 40 条", len(d))

    print()
    print("[2] 坏文件不许拦住启动")
    for name, blob in (("垃圾", b"{not json"), ("数组", b"[1,2,3]"), ("空", b"")):
        wipe()
        open(FILE, "wb").write(blob)
        try:
            S._meta_cache_load()
            check(not S._META_CACHE, "%s 文件 → 当没有，不抛异常" % name, len(S._META_CACHE))
        except Exception as exc:                    # noqa: BLE001
            check(False, "%s 文件 → 当没有，不抛异常" % name, repr(exc))

    print()
    print("[3] 并发落盘：文件任何时刻都是合法 JSON")
    wipe()
    bad = []
    stop = threading.Event()

    def reader():
        while not stop.is_set():
            try:
                with open(FILE, encoding="utf-8") as fh:
                    json.load(fh)
            except FileNotFoundError:
                pass
            except Exception as exc:                # noqa: BLE001
                bad.append(repr(exc))
            time.sleep(0.005)

    rt = threading.Thread(target=reader, daemon=True)
    rt.start()

    def writer(n):
        for i in range(25):
            S._META_CACHE["t%d_%d|" % (n, i)] = entry(i)
            S._meta_cache_save_later()
            time.sleep(0.004)

    ws = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
    for w in ws:
        w.start()
    for w in ws:
        w.join(60)
    S.meta_cache_flush()
    stop.set()
    rt.join(5)
    check(not bad, "读侧一次都没读到半截 JSON", bad[:2])
    d = json.load(open(FILE, encoding="utf-8"))
    check(len(d) == 200, "最终落盘包含全部 200 个键", len(d))

    print()
    print("[4] 条目上限 500")
    wipe()
    for i in range(600):
        S._META_CACHE["k%03d|" % i] = entry(i)
    S.meta_cache_flush()
    d = json.load(open(FILE, encoding="utf-8"))
    check(len(d) <= S._META_CACHE_MAX, "文件里不超过 %d 条" % S._META_CACHE_MAX, len(d))
    check(S._META_CACHE_MAX >= 500, "上限本身没有被人调小", S._META_CACHE_MAX)

    print()
    print("[5] flush 幂等、不留残渣、撤掉待触发的定时器")
    wipe()
    S._META_CACHE["a|"] = entry(1)
    S._meta_cache_save_later()          # 第一次立刻写 → at=now
    S._META_CACHE["b|"] = entry(2)
    S._meta_cache_save_later()          # 15 秒内 → 排一个 20 秒定时器
    with S._META_SAVE_LOCK:
        has_timer = S._META_SAVE_TS["timer"] is not None
    check(has_timer, "窗口内确实排了一个补写定时器")
    ok1 = S.meta_cache_flush()
    with S._META_SAVE_LOCK:
        left = S._META_SAVE_TS["timer"]
    check(ok1 and left is None, "flush 成功并撤掉了定时器", (ok1, left))
    ok2 = S.meta_cache_flush()
    check(ok2, "再 flush 一次也成功（幂等）")
    check(not glob.glob(FILE + "*.tmp"), "没有留下 .tmp 残渣", glob.glob(FILE + "*.tmp"))
    d = json.load(open(FILE, encoding="utf-8"))
    check(set(d) == {"a|", "b|"}, "两条都在", sorted(d))

    print()
    print("[6] 读回时丢弃形状不对的条目")
    wipe()
    json.dump({"good|": entry(1), "nomatch|": {"alts": []}, "notdict|": 5,
               "listish|": [1, 2]}, open(FILE, "w", encoding="utf-8"))
    S._meta_cache_load()
    check(set(S._META_CACHE) == {"good|"}, "只留形状对的", sorted(S._META_CACHE))

    print()
    print("[7] SIGTERM 收尾（docker restart 走的就是这条路）")
    wipe()
    for i in range(10):
        S._META_CACHE["warm%d|" % i] = entry(i)
    S._meta_cache_save_later()
    time.sleep(0.3)
    for i in range(30):
        S._META_CACHE["late%d|" % i] = entry(i)
    S._meta_cache_save_later()          # 15 秒窗口内 → 只排定时器
    try:
        S._on_signal_shutdown(15, None)
        check(False, "信号处理函数用 SystemExit 结束")
    except SystemExit as exc:
        check(exc.code == 0, "信号处理函数用 SystemExit(0) 结束", exc.code)
    d = json.load(open(FILE, encoding="utf-8"))
    check(len(d) == 40, "收到 SIGTERM 也把窗口内的 30 条写下去了", len(d))

    old_h = signal.getsignal(signal.SIGTERM)
    old_i = signal.getsignal(signal.SIGINT)
    try:
        S.install_signal_handlers()
        check(signal.getsignal(signal.SIGTERM) is S._on_signal_shutdown,
              "SIGTERM 绑到了收尾函数")
        check(signal.getsignal(signal.SIGINT) is S._on_signal_shutdown,
              "SIGINT 也绑上了")
    finally:
        signal.signal(signal.SIGTERM, old_h)
        signal.signal(signal.SIGINT, old_i)

    if os.name == "posix":
        print()
        print("[8] 真发一次 SIGTERM（只在 posix 上能验证）")
        wipe()
        child = os.path.join(STATE, "sig.py")
        open(child, "w", encoding="utf-8").write(
            "import os, signal, sys, time\n"
            "sys.path.insert(0, r'__TOOLS__')\n"
            "import server as S\n"
            "S.install_signal_handlers()\n"
            "for i in range(5):\n"
            "    S._META_CACHE['warm%d|' % i] = {'match': {'id': i}, 'alts': [], 'ts': time.time()}\n"
            "S._meta_cache_save_later()\n"
            "time.sleep(0.3)\n"
            "for i in range(20):\n"
            "    S._META_CACHE['late%d|' % i] = {'match': {'id': i}, 'alts': [], 'ts': time.time()}\n"
            "S._meta_cache_save_later()\n"
            "os.kill(os.getpid(), signal.SIGTERM)\n"
            "time.sleep(5)\n".replace("__TOOLS__", TOOLS))
        env2 = dict(os.environ)
        env2.update({"STATE_DIR": STATE, "PYTHONUTF8": "1"})
        r2 = subprocess.run([sys.executable, child], env=env2, capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=180)
        check(r2.returncode == 0, "子进程被 SIGTERM 结束但退出码 0", r2.returncode)
        d2 = json.load(open(FILE, encoding="utf-8"))
        check(len(d2) == 25, "真信号也把窗口内的 20 条写下去了", len(d2))
    else:
        print()
        print("[8] 真发 SIGTERM —— 跳过（Windows 上 SIGTERM 直接 TerminateProcess，抓不到）")

    print()
    print("ok=%d fail=%d" % tuple(OK))
    return 0 if OK[1] == 0 else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        shutil.rmtree(STATE, ignore_errors=True)
