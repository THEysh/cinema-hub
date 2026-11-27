# -*- coding: utf-8 -*-
"""第 68 轮：tmdb-net 的后台线程在解释器收尾时 print → 整个进程 0xC0000409。

证据来自整套回归：`test_threshold_edges.py` 自己 9 项全 ✓、打印「全部通过」，
run_all 却记 `rc=3221226505`（0xC0000409），尾部是
    [tmdb-net] 刷新异常：RuntimeError: cannot schedule new futures after interpreter shutdown
    Fatal Python error: _enter_buffered_busy: could not acquire lock for
    <_io.BufferedWriter name='<stdout>'> at interpreter shutdown
是竞态：daemon 线程恰好醒在解释器收尾期间才会撞上，所以单跑旧版多半「看起来正常」。
本文件不去复现那个竞态（不可靠），而是把三条不变量钉死：
  ① 装了 tmdb-net 之后正常退出，rc 必须是 0；
  ② 收尾中（sys.is_finalizing 为真）或已叫停（_STOP）时，log() 一个字节都不写 stdout；
  ③ _STOP 置位后后台线程真的要停（能被 join 回来），否则 atexit 里叫不停。
"""
import io, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
_OK = [0, 0]


def check(cond, msg):
    if cond:
        _OK[0] += 1
        print("✓ %s" % msg)
    else:
        _OK[1] += 1
        print("✗ %s" % msg)


CHILD = r'''
import os, sys, time
sys.path.insert(0, %r)
import tmdb_net
tmdb_net.install()
time.sleep(0.2)
print("CHILD_OK")
sys.exit(0)
''' % (TOOLS,)


def run(script):
    e = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=e, timeout=120)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def main():
    # [1] 起线程后正常退出：退出码必须是 0，且不许有 Fatal Python error
    rc, out = run(CHILD)
    check(rc == 0, "装了 tmdb-net 之后正常 sys.exit 退出码 0（实际 %d / 0x%08X）" % (rc, rc & 0xFFFFFFFF))
    check("Fatal Python error" not in out, "没有 Fatal Python error")
    check("_enter_buffered_busy" not in out, "没有 _enter_buffered_busy")
    check("CHILD_OK" in out, "子进程跑到了最后一行")
    check("已启用 DNS 绕过" in out, "日志照常输出（没把日志一起吞掉）")

    # [2] 设置 _STOP 之后 log() 静默（收尾阶段不写 stdout 的那条闸）
    script = r'''
import sys, time
sys.path.insert(0, %r)
import tmdb_net
tmdb_net._STOP.set()
tmdb_net.log("这条不该出现")
print("AFTER")
''' % (TOOLS,)
    rc, out = run(script)
    check(rc == 0, "_STOP 置位后进程仍正常退出（%d）" % rc)
    check("这条不该出现" not in out, "_STOP 置位后 log() 不写 stdout")
    check("AFTER" in out, "其余输出不受影响")

    # [2b] 确定性复现「收尾期间调 log()」：is_finalizing 为真时一个字都不许写
    script = r'''
import sys
sys.path.insert(0, %r)
import tmdb_net
sys.is_finalizing = lambda: True      # 假装已经进入收尾阶段
tmdb_net.log("收尾期间不该出现")
print("AFTER")
''' % (TOOLS,)
    rc, out = run(script)
    check(rc == 0, "finalizing 期间调用 log() 进程仍正常退出（%d）" % rc)
    check("收尾期间不该出现" not in out, "finalizing 期间 log() 不写 stdout（就是这条炸掉过整套回归）")
    check("AFTER" in out, "finalizing 模拟不影响其它输出")

    # [3] 后台循环真的是「可被叫停」的：_STOP 置位后线程很快结束
    script = r'''
import sys, threading, time
sys.path.insert(0, %r)
import tmdb_net
tmdb_net.install()
t = [x for x in threading.enumerate() if x.name == "tmdb-net"]
assert t, "线程没起来"
tmdb_net._STOP.set()
t[0].join(10)
print("ALIVE" if t[0].is_alive() else "DEAD")
''' % (TOOLS,)
    rc, out = run(script)
    check("DEAD" in out, "_STOP 置位后 tmdb-net 线程 10 秒内结束（%s）" % out.strip().splitlines()[-1:] )

    print("ok=%d fail=%d" % (_OK[0], _OK[1]))
    return 1 if _OK[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
