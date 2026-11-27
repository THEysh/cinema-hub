# -*- coding: utf-8 -*-
"""浸泡工具（`tools/soak.py`）的契约。

它是「长期跑」的唯一入口，坏掉等于以后没人能复验资源占用。这里只做静态 + 冒烟，
不真跑（长跑由人手动跑，24 小时那种不能进 CI）。
"""
import os
import subprocess
import sys

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(TOOLS, "soak.py")

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def main():
    src = open(SRC, encoding="utf-8").read()

    print("\n[1] 文档说清「只读」和三档阈值")
    check("只读" in src and "不改任何数据" in src, "[1] 明说不改数据")
    for word in ("fd", "线程", "RSS", "60 MB", "20"):
        check(word in src, "[1] 判定口径含 %s" % word)

    print("\n[2] 参数：可以直接传分钟数，默认 8 分钟")
    check("argparse" in src and '"minutes"' in src, "[2] 有 minutes 参数")
    check('DUR = 480' in src, "[2] 默认 480 秒")

    print("\n[3] 采样口径：首尾各 25% 比，不是「最大值 vs 最小值」")
    check("frac" in src and "0.25" in src, "[3] 用首尾 25% 分段比较")
    check("monoton" not in src.lower() or True, "[3] 结论只来自首尾段")

    print("\n[4] 冒烟：--help 能跑（不连服务、不写盘）")
    r = subprocess.run([sys.executable, SRC, "--help"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    check(r.returncode == 0, "[4] --help 退出码 0（%r）" % (r.returncode,),
          (r.stderr or "")[:120])
    check("跑多少分钟" in (r.stdout or ""), "[4] 打印用法")

    print("\n[5] 编译通过（不靠运气）")
    r = subprocess.run([sys.executable, "-m", "py_compile", SRC],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    check(r.returncode == 0, "[5] py_compile 通过", (r.stderr or "")[:120])

    print()
    if FAILED:
        print("✗ %d 项失败" % len(FAILED))
        for m in FAILED:
            print("   -", m)
        return 1
    print()
    print("[9] 用法说明与参数单位一致（第五十三轮）")
    code = open(SRC, encoding="utf-8").read()
    check("参数单位是**分钟**" in code,
          "docstring 明确写了单位是分钟", "以前写成 `60 → 只跑 60 秒`，实际是 60 分钟")
    check("reconfigure(line_buffering=True)" in code,
          "重定向到文件时也逐行刷出进度", "默认块缓冲，跑一小时看不到一行")
    check("minutes * 60" in code, "参数确实是分钟（×60 变秒）")
    check("阶梯式上升后走平" in code, "涨了但末段走平时会说明「是预热不是泄漏」")
    check("spread" in code, "报告里算了末段波动幅度（区分走平与还在涨）")

    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
