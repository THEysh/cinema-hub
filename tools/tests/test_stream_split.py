# -*- coding: utf-8 -*-
"""P3：边下边播的实现从「一个 2700 行的 streamer.py」拆成 streamerlib/ 包。

拆包的目标只有一个 —— **拆完之后每一处用法都和拆之前完全一样**。所以这个测试
不查「业务对不对」（那是 test_hls / test_stream_sessions / test_stream_meta 的活），
只查「搬家的规矩有没有守住」：

[1] 薄壳：streamer.py 只剩 re-export + selftest/main，不许再出现实现；
[2] DAG：core → sources → probes → subs → hls → page → http，模块只能 import 前面的，
    环一旦出现（比如 subs 回头 import hls），运行期就是 ImportError 或者半个模块；
[3] 不重复定义：同一个 def/class 名字只能在包内出现一次（搬家最容易犯的错是两边都留）；
[4] re-export 完整：包里的公开名与私有名都能从 streamer 上拿到（老代码 `S.xxx` 不炸）；
[5] 契约不变：PLAYER_SRC / CSS / code_ver / static_dir 与拆之前同义；
[6] 替身工具：patch_attr 能一次改全所有模块（这是拆包后 monkeypatch 的唯一正确姿势）；
[7] 独立进程能起：等价于容器里的 `python3 -u streamer.py`（只 import，不监听）。
"""
import ast
import io
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
PKG = os.path.join(TOOLS, "streamerlib")
ENTRY = os.path.join(TOOLS, "streamer.py")
MODULES = ["core", "sources", "probes", "subs", "hls", "page", "http"]

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def read(path):
    with io.open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def defs(path):
    """顶层 def/class 的名字（只看第一层）。"""
    t = ast.parse(read(path))
    out = []
    for n in t.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.append(n.name)
    return out


def imports(path):
    """顶层 `from streamerlib.X import …` → [X, …]（按出现顺序）。"""
    t = ast.parse(read(path))
    out = []
    for n in t.body:
        if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("streamerlib."):
            out.append(n.module.split(".", 1)[1])
    return out


def public_names(path):
    """模块里可以被 re-export 的名字（顶层 def/class/赋值，排除 import 进来的）。"""
    t = ast.parse(read(path))
    names = []
    for n in t.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(n.name)
        elif isinstance(n, ast.Assign):
            for tg in n.targets:
                if isinstance(tg, ast.Name):
                    names.append(tg.id)
    return names


def main():
    print("[1] 薄壳：streamer.py 里不许再有实现")
    check(os.path.isdir(PKG), "tools/streamerlib/ 存在")
    for m in MODULES:
        check(os.path.isfile(os.path.join(PKG, m + ".py")), "有 %s.py" % m)
    check(os.path.isfile(os.path.join(PKG, "__init__.py")), "有 __init__.py")

    shim_defs = defs(ENTRY)
    check(sorted(shim_defs) == ["main", "selftest"],
          "薄壳只剩 main/selftest 两个 def", shim_defs)
    shim_src = read(ENTRY)
    for bad in ("def hls(self,", "class H(", "def rewrite_playlist", "def play_page"):
        check(bad not in shim_src, "薄壳里没有 %s" % bad.strip())
    check(len(shim_src.split("\n")) < 200, "薄壳 200 行以内",
          len(shim_src.split("\n")))
    for m in MODULES:
        check("from streamerlib.%s import" % m in shim_src, "薄壳 re-export %s" % m)

    print("[2] 依赖是 DAG：模块只能 import 前面的")
    order = {m: i for i, m in enumerate(MODULES)}
    cyclic = []
    for m in MODULES:
        for dep in imports(os.path.join(PKG, m + ".py")):
            if dep in order and order[dep] > order[m]:
                cyclic.append("%s→%s" % (m, dep))
            elif dep not in order:
                cyclic.append("%s→?(%s)" % (m, dep))
    check(not cyclic, "没有任何模块 import 后面的模块（无环）", ", ".join(cyclic))

    print("[3] 同一个名字不许定义两遍")
    seen = {}
    dup = []
    for m in MODULES:
        for n in ast.parse(read(os.path.join(PKG, m + ".py"))).body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names, kind = [n.name], "def"
            elif isinstance(n, ast.ClassDef):
                names, kind = [n.name], "class"
            elif isinstance(n, ast.Assign):
                names = [t.id for t in n.targets if isinstance(t, ast.Name)]
                kind = "var"
            else:
                continue
            for nm in names:
                prev = seen.get(nm)
                # class QB 后面跟 QB = QB() 是单例写法，允许；其它同名两遍都是搬家的错
                ok = prev is not None and prev[0] == m and prev[1] == "class" and kind == "var"
                if prev is not None and not ok:
                    dup.append("%s（%s 与 %s）" % (nm, prev[0], m))
                seen[nm] = (m, kind)
    for nm in defs(ENTRY):
        if nm in seen:
            dup.append("%s（%s 与薄壳）" % (nm, seen[nm][0]))
    check(not dup, "包内定义不重复（除 class + 同名单例）", ", ".join(dup[:6]))
    check(len(seen) > 100, "包内顶层名字够多（搬全了）", len(seen))

    print("[4] re-export 完整：S.xxx 一个都不能少")
    sys.path.insert(0, TOOLS)
    os.environ.setdefault("QB_URL", "http://127.0.0.1:1")   # 别打到真 qB
    import streamer as S
    # 公开名必须全在；下划线开头的只在「别的模块/测试真的要用」时要求（白名单）
    must_private = ("_static", "_STATIC_CACHE", "_hls_pref", "_hls_sess", "_hls_kill",
                    "_hls_cur", "_sub_worker", "_extract_seg", "_fill_step",
                    "_extract_txt_tracks", "_extract_bmp_tracks", "_vsec", "_vfmt",
                    "_VTS", "_VTT_LINE", "_INIT_LOCKS")
    missing = [nm for nm in seen if not nm.startswith("_") and not hasattr(S, nm)]
    missing += [nm for nm in must_private if not hasattr(S, nm)]
    check(not missing, "包内公开名 + 白名单私有名都能从 streamer 拿到", missing[:8])
    check(os.path.basename(S.__file__) == "streamer.py", "S.__file__ 仍是薄壳", S.__file__)
    for nm in ("_static", "_hls_pref", "_sub_worker", "_STATIC_CACHE", "CSS", "JS_PLAY",
               "PLAYER_SRC", "CODE_VER", "FEATURES", "H", "QB", "SESSIONS", "SIDS",
               "PROBES", "STATES"):
        check(hasattr(S, nm), "S.%s 在" % nm)

    print("[5] 契约不变（与拆之前同义）")
    static = os.path.join(TOOLS, "static")
    check(os.path.normcase(S.static_dir()) == os.path.normcase(static),
          "static_dir() 指向 tools/static", S.static_dir())
    check(S.CSS == read(os.path.join(static, "player.css")), "CSS 仍是 player.css")
    check(S.PLAYER_SRC == S.CSS + S.JS_CAPS + S.JS_PLAY,
          "PLAYER_SRC 仍是三份拼接（已清理废弃 list.js）")
    ver = S.code_ver()
    check(len(ver) == 11 and ver[4] == "-", "code_ver 形如 1118-040223", ver)
    check(S.CODE_VER == ver, "CODE_VER 与 code_ver() 一致")
    check(isinstance(S.FEATURES, (tuple, list)) and "sessions.sid" in S.FEATURES,
          "能力表没丢")

    print("[6] patch_attr / restore_attr：一次改全所有模块")
    class Fake:
        pass
    fake = Fake()
    old = S.QB
    saved = S.patch_attr("QB", fake)
    try:
        hit = []
        for mn, mod in list(sys.modules.items()):
            if mn != "streamer" and not mn.startswith("streamerlib"):
                continue
            if getattr(mod, "QB", None) is fake:
                hit.append(mn)
        check(len(hit) >= 3, "QB 在所有模块里都被替换了", hit)
    finally:
        S.restore_attr(saved)
    check(S.QB is old, "restore_attr 还原成原对象")
    gone = [mn for mn, mod in list(sys.modules.items())
            if (mn == "streamer" or mn.startswith("streamerlib"))
            and getattr(mod, "QB", None) is fake]
    check(not gone, "还原后没有残留的替身", gone)

    print("[7] 独立进程能 import（等价容器里的 python3 -u streamer.py）")
    # 模块级会往 stdout 打一行「登录 qB 失败」，所以用带前缀的标记行读结果
    code = ("import sys; sys.path.insert(0, %r); import streamer; "
            "print('VER=' + streamer.CODE_VER); "
            "print('SRC=' + str(len(streamer.PLAYER_SRC)))" % TOOLS)
    env = dict(os.environ)
    env["QB_URL"] = "http://127.0.0.1:1"
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       timeout=120, env=env)
    got = {}
    for line in (p.stdout or "").split("\n"):
        if "=" in line and line.split("=", 1)[0] in ("VER", "SRC"):
            k, v = line.split("=", 1)
            got[k] = v.strip()
    check(p.returncode == 0, "子进程 import 成功", (p.stderr or "")[-200:])
    check(got.get("VER") == S.CODE_VER, "子进程里的版本戳一致", got.get("VER"))
    check(got.get("SRC") == str(len(S.PLAYER_SRC)), "子进程里 PLAYER_SRC 一致",
          got.get("SRC"))

    print("[8] __slots__ 与 __init__ 对齐（漏一个就是整条 /s/ 500）")
    # 2026-11-18 的事故：给 Session 加了 cp_log 属性却没加进 __slots__，
    # 结果 Session() 构造时 AttributeError，所有 /s/ 与 /api/head 全 500。
    src = read(os.path.join(TOOLS, "streamerlib", "sources.py"))
    tree = ast.parse(src)
    seen = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        slots = None
        assigned = set()
        for sub in node.body:
            if isinstance(sub, ast.Assign):
                for t in sub.targets:
                    if isinstance(t, ast.Name) and t.id == "__slots__":
                        try:
                            slots = list(ast.literal_eval(sub.value))
                        except Exception:                        # noqa: BLE001
                            slots = None
            if isinstance(sub, ast.FunctionDef) and sub.name == "__init__":
                for x in ast.walk(sub):
                    if (isinstance(x, ast.Attribute) and x.attr != "__class__"
                            and isinstance(x.value, ast.Name) and x.value.id == "self"
                            and isinstance(x.ctx, ast.Store)):
                        assigned.add(x.attr)
        if slots is not None:
            seen[node.name] = (set(slots), assigned)
    check("Session" in seen, "解析到 Session 的 __slots__")
    slots, assigned = seen.get("Session", (set(), set()))
    missing = sorted(assigned - slots)
    check(not missing, "Session.__init__ 赋值的属性都在 __slots__ 里", missing)
    for cls, (sl, asg) in seen.items():
        extra = sorted(asg - sl)
        check(not extra, "%s 的 __slots__ 足够用" % cls, extra)

    print()
    if FAILED:
        print("失败 %d 项：%s" % (len(FAILED), "；".join(FAILED)))
        sys.stdout.flush()
        os._exit(1)
    print("全部通过")
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
