# -*- coding: utf-8 -*-
"""`tools/smoke.py`（一条命令体检主路径）的回归。

它不打网络的那几条在这里钉住：参数形状、`.env` 解析、gzip、失败时的退出码。
真打网络的部分由人手动跑（`python tools/smoke.py --port 44881`），
不放进自动化——测试不该依赖生产环境正在跑。
"""
import io
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
SMOKE = os.path.join(TOOLS, "smoke.py")
SRC = io.open(SMOKE, encoding="utf-8").read()

_OK = [0, 0]


def check(cond, msg):
    if cond:
        _OK[0] += 1
        print("✓ %s" % msg)
    else:
        _OK[1] += 1
        print("✗ %s" % msg)


def run(args, timeout=30):
    return subprocess.run([sys.executable, SMOKE] + args, capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, env=dict(os.environ, PYTHONUTF8="1"))


def main():
    sys.path.insert(0, TOOLS)
    import smoke  # noqa: E402

    # [1] 形状
    check(callable(getattr(smoke, "cli", None)), "有 cli() 入口")
    check(callable(getattr(smoke, "main", None)), "有 main()")
    check(callable(getattr(smoke, "_env_file", None)), "有 _env_file()")

    # [2] --help
    r = run(["--help"])
    check(r.returncode == 0, "--help 退出码 0")
    for flag in ("--port", "--no-play", "--host"):
        check(flag in (r.stdout or ""), "--help 里能看到 %s" % flag)

    # [3] .env 解析
    tmp = tempfile.mkdtemp(prefix="mpj_smoke_")
    p = os.path.join(tmp, ".env")
    io.open(p, "w", encoding="utf-8").write(
        "# 注释\nFINDER_USER=alice\nFINDER_PASS=pw=with=eq\nBADLINE\n\nEMPTY=\n")
    env = smoke._env_file(p)
    check(env.get("FINDER_USER") == "alice", "读到用户名")
    check(env.get("FINDER_PASS") == "pw=with=eq", "值里的等号不切坏")
    check(smoke._env_file(os.path.join(tmp, "nope.env")) == {}, "文件不存在返回空")

    # [4] gzip：发头 + 解压
    check('h["Accept-Encoding"] = "gzip"' in SRC, "请求带 Accept-Encoding: gzip")
    check("gzip.decompress(data)" in SRC, "响应自动解压")
    check("Content-Encoding" in SRC, "认 Content-Encoding")

    # [5] 打不通的时候要如实失败（不能假装通过）
    r = run(["--port", "1", "--no-play", "--env", os.path.join(tmp, "nope.env")],
            timeout=120)
    out = (r.stdout or "") + (r.stderr or "")
    check(r.returncode != 0, "连不上时退出码非 0（%d）" % r.returncode)
    # 第六十九轮起：连不上时打的是「三条常见原因」的人话，不再是 traceback，
    # 所以这里认三种形态（跑完的汇总 / 人话提示 / 意外 traceback 都算「有输出」）
    check(("通过" in out) or ("连不上" in out) or ("Traceback" in out),
          "有输出可看（%d 字节）" % len(out))
    check("连不上" in out, "连不上时给的是人话提示（不是只扔 WinError）")

    print("ok=%d fail=%d" % (_OK[0], _OK[1]))
    return 1 if _OK[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
