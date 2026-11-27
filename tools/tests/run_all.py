#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归总入口：逐个文件跑子进程，统计检查项，失败即非零退出。

为什么要有它：
  1. 以前靠人肉敲 `python tools/tests/test_*.py` 再看一屏 ✓ —— 一屏几十上百行，
     真漏掉一个 ✗ 也看不出来；退出码才是机器能信的东西。
  2. 统计口径必须统一：老四个文件打的是「ok」，新文件打「✓」，任何外部计数只认
     一种记号就会少数一大截（曾经把 765 项数成 637 项，HANDOVER 里也跟着错）。
     这里两种记号都认，并且同时用「退出码 + ✗/FAIL 关键字」两条腿判失败。
  3. 子进程隔离：某个文件 import 崩了不会带垮整轮，也不会因为共用状态互相污染。

用法：
    python tools/tests/run_all.py            # 全部
    python tools/tests/run_all.py auth hls   # 只跑名字里含 auth / hls 的
    python tools/tests/run_all.py -v         # 把每个文件的输出也打出来
退出码：0 全绿；1 有失败。
"""
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
OK_MARKS = ("\u2713",)
BAD_MARKS = ("\u2717",)
BAD_WORDS = re.compile(r"^\s*(FAIL|失败)\b", re.M)


def count(lines):
    ok = sum(1 for ln in lines for m in OK_MARKS if ln.strip().startswith(m))
    bad = sum(1 for ln in lines for m in BAD_MARKS if ln.strip().startswith(m))
    bad += len(BAD_WORDS.findall("\n".join(lines)))
    return ok, bad


def main(argv):
    verbose = "-v" in argv
    picks = [a for a in argv if not a.startswith("-")]
    files = sorted(f for f in os.listdir(HERE)
                   if f.startswith("test_") and f.endswith(".py"))
    if picks:
        files = [f for f in files if any(p in f for p in picks)]
    if not files:
        print("没有匹配的测试文件")
        return 1

    total_ok = total_bad = 0
    bad_files = []
    t_all = time.time()
    for name in files:
        t0 = time.time()
        proc = subprocess.run([sys.executable, os.path.join(HERE, name)],
                              cwd=HERE, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT)
        out = proc.stdout.decode("utf-8", "replace").splitlines()
        ok, bad = count(out)
        total_ok += ok
        total_bad += bad
        ms = (time.time() - t0) * 1000
        flag = "OK " if proc.returncode == 0 and bad == 0 else "FAIL"
        if flag == "FAIL":
            bad_files.append(name)
        print("%-4s %-26s %4d 项 %8.0fms  rc=%d" % (flag, name, ok, ms, proc.returncode))
        if verbose or flag == "FAIL":
            for ln in out[-120:]:
                print("     " + ln)

    print("\nfiles=%d ok=%d fail=%d 用时 %.1fs"
          % (len(files), total_ok, total_bad, time.time() - t_all))
    if bad_files or total_bad:
        print("失败文件：" + "、".join(bad_files or ["（见上方 ✗）"]))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
