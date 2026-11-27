#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨模块调用的**参数名**必须对得上（2026-11-26 抓到的真 bug）。

现场：`tools/server.py` 的 `_ledger_layer` 里写的是

    resource_sync.check_pt(ledger, qb_client=QB_CLIENT, mteam_call=_mteam_call)

而 `resource_sync.check_pt` 的形参叫 `_mteam_call`（带下划线）。
结果是「检查 PT 做种」按钮**从 A1 重构起就一直 500**：`TypeError: check_pt() got an
unexpected keyword argument 'mteam_call'`。所有函数级测试都是直接调 `check_pt(...)`，
绕过了这层路由包装，所以一路绿灯。

这类「实现搬了家、调用点没跟着改」的错，只有「把调用点和定义摆在一起看」才抓得住。
所以这里用 AST 扫 tools/ 下所有 `.py`：

对形如 `模块.函数(...)` 的调用（模块 ∈ resource_sync / resource_ledger / seedguard /
organizer / brush / tmdb_net / tmdb），把关键字参数名和真实函数签名比一遍：
**函数没有 `**kwargs` 时，多传一个它不认识的关键字就是 bug**。

跳过的情况（避免误报）：调用里有 `*args` / `**kwargs` 展开、被调方有 `**kwargs`、
函数不是模块里的普通函数（属性/动态生成的）。

跑法：python tools/tests/test_module_call_signatures.py
"""

import ast
import inspect
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

os.environ.setdefault("STATE_DIR", os.path.join(HERE, "_callsig_state"))
os.environ.setdefault("TMDB_API_KEY", "")

MODULES = ("resource_sync", "resource_ledger", "seedguard", "organizer",
           "brush", "tmdb_net", "tmdb")

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def load_modules():
    import importlib
    out = {}
    for name in MODULES:
        try:
            out[name] = importlib.import_module(name)
        except Exception as exc:           # noqa: BLE001 某个模块导入失败不算测试失败
            print(f"  （跳过 {name}：{type(exc).__name__}: {exc}）")
    return out


def real_signature(mod, attr):
    """拿到「普通函数」的签名；不是函数返回 None。"""
    obj = getattr(mod, attr, None)
    if obj is None or not callable(obj) or inspect.isclass(obj):
        return None
    try:
        return inspect.signature(obj)
    except (TypeError, ValueError):
        return None


def scan_file(path, mods):
    """返回 [(lineno, 描述)]：调用点传了被调方不认识的关键字。"""
    try:
        src = io.open(path, encoding="utf-8").read()
        tree = ast.parse(src)
    except (OSError, SyntaxError) as exc:
        return [(0, f"读不了/解析失败：{exc}")]
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if not (isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name)):
            continue
        mod_name, attr = fn.value.id, fn.attr
        mod = mods.get(mod_name)
        if mod is None:
            continue
        sig = real_signature(mod, attr)
        if sig is None:
            continue
        if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
            continue
        if any(isinstance(a, ast.Starred) for a in node.args):
            continue
        if any(k.arg is None for k in node.keywords):
            continue
        params = sig.parameters
        n_pos = sum(1 for p in params.values()
                    if p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                                  inspect.Parameter.POSITIONAL_OR_KEYWORD))
        has_var_pos = any(p.kind is inspect.Parameter.VAR_POSITIONAL
                          for p in params.values())
        for kw in node.keywords:
            if kw.arg in params:
                continue
            bad.append((node.lineno,
                        f"{mod_name}.{attr}({kw.arg}=…) —— 该函数没有参数 "
                        f"{kw.arg!r}（形参：{', '.join(params) or '无'}）"))
        if not has_var_pos and len(node.args) > n_pos:
            bad.append((node.lineno,
                        f"{mod_name}.{attr}(…) 传了 {len(node.args)} 个位置参数，"
                        f"但函数只收 {n_pos} 个"))
    return bad


def main():
    mods = load_modules()
    check(bool(mods), "模块都导入成功", sorted(MODULES))

    print("[1] 扫描 tools/*.py 的跨模块调用")
    files = sorted(f for f in os.listdir(TOOLS) if f.endswith(".py"))
    total_bad = []
    for f in files:
        bad = scan_file(os.path.join(TOOLS, f), mods)
        for lineno, why in bad:
            total_bad.append(f"tools/{f}:{lineno} {why}")
    check(not total_bad, f"{len(files)} 个文件里没有「参数名对不上」", total_bad[:6])

    print("[2] 重新钉住这次的真 bug（不能又改回去）")
    with io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8") as fh:
        srv = fh.read()
    check("mteam_call=_mteam_call" not in srv.replace("_mteam_call=_mteam_call", ""),
          "server.py 里没有 `mteam_call=` 这种错写法")
    check("_mteam_call=_mteam_call" in srv, "用的是正确形参名 `_mteam_call`")
    sig = inspect.signature(mods["resource_sync"].check_pt)
    check("_mteam_call" in sig.parameters,
          "check_pt 的形参确实叫 _mteam_call", list(sig.parameters))

    print("[3] 扫描器本身要能抓到问题（自检）")
    bad_mod = type(sys)("badmod")

    def target(a, b=1):
        return None
    bad_mod.target = target
    mods2 = dict(mods)
    mods2["badmod"] = bad_mod
    probe = os.path.join(HERE, "_callsig_probe.py")
    io.open(probe, "w", encoding="utf-8").write(
        "import badmod\nbadmod.target(a=1, nonexist=2)\nbadmod.target(1, 2, 3)\n")
    try:
        found = scan_file(probe, mods2)
    finally:
        os.remove(probe)
    check(len(found) == 2, "多传关键字 + 多传位置参数都抓到了", found)

    print()
    if FAILED:
        print("FAILED %d / %d" % (len(FAILED), len(PASSED) + len(FAILED)))
        for m in FAILED:
            print("   - " + str(m))
        return 1
    print("OK %d 项全部通过" % len(PASSED))
    return 0


if __name__ == "__main__":
    sys.exit(main())
