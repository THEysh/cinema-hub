# -*- coding: utf-8 -*-
"""宿主机脚本读 .env（tools/envport.py）—— 2026-11-25 的解析不一致。

背景：宿主机脚本（indexer_health.py / prowlarr_proxy.py 等）不在容器里跑，拿不到
compose 注入的环境变量，只能自己去读项目根 .env。这里一旦和 compose 的解析规则
不一致，**同一份配置会有两种读法**：

    STREAM_HLS_EVICT_IDLE=90    # 到上限时只回收「这么久没人取分片」的会话

compose 解析成 `90`（容器里的实测值），envport 原来解析成
`'90    # 到上限时只回收…'` —— 数字参数一路走到「不是合法端口」的回落，
字符串参数（密钥/URL）则会把整段中文注释当成值用。
"""
import io
import os
import sys
import tempfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
PROJECT = Path(TOOLS).parent
sys.path.insert(0, TOOLS)

import envport                                                  # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


def stderr_of(fn, *a):
    old, sys.stderr = sys.stderr, io.StringIO()
    try:
        return fn(*a), sys.stderr.getvalue()
    finally:
        sys.stderr = old


def main():
    print("[1] 行解析规则（与 docker compose 对齐）")
    P = envport._parse_line
    check(P("A=1") == ("A", "1"), "普通键值")
    check(P("  A = 1  ") == ("A", "1"), "键和值两边的空格被去掉")
    check(P("A=90    # 中文注释") == ("A", "90"), "空格后的 # 起注释", P("A=90    # 中文注释"))
    check(P("A=90\t# tab 后也算") == ("A", "90"), "tab 后也算注释", P("A=90\t# tab 后也算"))
    check(P("A=#abc") == ("A", "#abc"), "值本身以 # 开头时不算注释")
    check(P('A="90 # 不是注释"') == ("A", "90 # 不是注释"), "双引号里的 # 保留", P('A="90 # 不是注释"'))
    check(P("A='p#ss word'") == ("A", "p#ss word"), "单引号里的 # 保留")
    check(P("export A=2") == ("A", "2"), "export 前缀被脱掉")
    check(P("A=") == ("A", ""), "空值保留成空串（区别于「没这个键」）")
    check(P("# A=1") is None, "整行注释跳过")
    check(P("   ") is None, "空行跳过")
    check(P("NOEQUAL") is None, "没有等号的坏行跳过")
    check(P("A=1\r") == ("A", "1"), "CRLF 的 \\r 被去掉", P("A=1\r"))

    print()
    print("[2] 真实 .env：宿主机看到的必须和容器里一样")
    real = envport._dotenv()
    check(real.get("STREAM_HLS_EVICT_IDLE") == "90",
          "带注释的 STREAM_HLS_EVICT_IDLE = '90'（容器里也是 90）",
          real.get("STREAM_HLS_EVICT_IDLE"))
    check(real.get("STREAM_REQ_TIMEOUT") == "20", "STREAM_REQ_TIMEOUT = '20'",
          real.get("STREAM_REQ_TIMEOUT"))
    check(real.get("SUB_FAIL_TTL") == "600", "SUB_FAIL_TTL = '600'", real.get("SUB_FAIL_TTL"))
    ports = {k: v for k, v in real.items() if k.endswith("_PORT")}
    bad = {k: v for k, v in ports.items() if not (v.isdigit() and 0 < int(v) < 65536)}
    check(ports and not bad, "所有 *_PORT 都是合法端口（%d 个）" % len(ports), bad)
    dirty = {k: v for k, v in real.items() if " #" in v}
    check(not dirty, "没有任何一个值里还带着注释", dirty)

    print()
    print("[3] 取值顺序：环境变量 → .env → 默认值")
    saved = dict(os.environ)
    old_dot = envport._DOTENV
    try:
        envport._DOTENV = {"T_PORT": "12345", "T_TOKEN": "from-dotenv"}
        os.environ.pop("T_PORT", None)
        os.environ["T_TOKEN"] = "from-env"
        check(envport.port("T_PORT", 9) == 12345, ".env 里的端口能读到")
        check(envport.value("T_TOKEN") == "from-env", "环境变量优先于 .env")
        os.environ["T_PORT"] = "23456"
        check(envport.port("T_PORT", 9) == 23456, "环境变量里的端口优先")
        os.environ["T_PORT"] = ""
        check(envport.port("T_PORT", 9) == 12345, "空字符串当成「没设」，继续往 .env 找")
        check(envport.value("NOT_THERE", "fallback") == "fallback", "都没有就用默认值")
    finally:
        envport._DOTENV = old_dot
        os.environ.clear()
        os.environ.update(saved)

    print()
    print("[4] 端口异常值：回落默认值，但要留一行日志（不许静默）")
    saved = dict(os.environ)
    old_dot = envport._DOTENV
    try:
        envport._DOTENV = {}
        os.environ.pop("X_PORT", None)
        n, err = stderr_of(envport.port, "X_PORT", 8899)
        check(n == 8899 and "未在环境变量或 .env 中找到" in err, "缺失 → 默认 + 一行说明", err)
        os.environ["X_PORT"] = "abc"
        n, err = stderr_of(envport.port, "X_PORT", 8899)
        check(n == 8899 and "不是合法端口" in err, "非数字 → 默认 + 一行说明", err)
        os.environ["X_PORT"] = "70000"
        n, err = stderr_of(envport.port, "X_PORT", 8899)
        check(n == 8899 and "超出端口范围" in err, "越界 → 默认 + 一行说明", err)
        os.environ["X_PORT"] = "1"
        n, err = stderr_of(envport.port, "X_PORT", 8899)
        check(n == 1 and not err, "边界值 1 合法且不报警")
        os.environ["X_PORT"] = "65535"
        check(stderr_of(envport.port, "X_PORT", 8899)[0] == 65535, "边界值 65535 合法")
    finally:
        envport._DOTENV = old_dot
        os.environ.clear()
        os.environ.update(saved)

    print()
    print("[5] base() 用 127.0.0.1 而不是 localhost")
    saved = dict(os.environ)
    old_dot = envport._DOTENV
    try:
        envport._DOTENV = {"P_PORT": "42087"}
        os.environ.pop("P_PORT", None)
        b = envport.base("P_PORT", 9696)
        check(b == "http://127.0.0.1:42087", "拼出宿主机地址", b)
        check("localhost" not in b, "不用 localhost（Windows 上会先解析 ::1，白等一次超时）")
    finally:
        envport._DOTENV = old_dot
        os.environ.clear()
        os.environ.update(saved)

    print()
    print("[6] .env 不存在时不许抛异常")
    tmp = tempfile.mkdtemp(prefix="mpj_envport_")
    fake = Path(tmp, "envport.py")
    fake.write_text(Path(TOOLS, "envport.py").read_text(encoding="utf-8"), encoding="utf-8")
    sys.path.insert(0, tmp)
    try:
        for mod in [m for m in list(sys.modules) if m == "envport"]:
            del sys.modules[mod]
        import importlib
        ep2 = importlib.import_module("envport")
        check(ep2._dotenv() == {}, "没有 .env → 空表（不抛）")
        n, err = stderr_of(ep2.port, "Y_PORT", 8899)
        check(n == 8899 and "未在环境变量或 .env 中找到" in err, "回落默认值 + 一行说明")
    finally:
        sys.path.remove(tmp)
        del sys.modules["envport"]
        import importlib
        sys.path.insert(0, TOOLS)
        importlib.import_module("envport")                      # 恢复成真的那份


# ★ 这里绝不能 `shutil.rmtree(tempfile.gettempdir())`：那是整台机器的临时目录，
#   2026-11-25 我写这句时把 Temp 下的东西清了个干净（72 项被删，含当时的测试日志）。
#   要清就清自己 mkdtemp 出来的那个路径，并先确认它在那之下。
main()

print()
if FAILED:
    print("ok=0 fail=%d" % len(FAILED))
    print("失败项：%r" % (FAILED,))
    sys.exit(1)
print("ok=%d fail=0" % len(PASSED))
