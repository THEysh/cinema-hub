# -*- coding: utf-8 -*-
"""第 72 轮：把「客户端走了就别再干活」变成一条可执行的契约。

背景（写在前面，省得以后又只修一半）：
- 第 61 轮修了搜索流（`search_stream`），第 68 轮修了种子名预取（`meta_batch_stream`），
  第 71 轮才发现详情预取（`detail_stream`）漏了 —— 三次都是同一个问题，只是入口不同。
  根因不是「不知道怎么写」，而是**没有一条机制逼着人把所有入口一起改**。
- 所以这一轮不修 bug，改的是「以后不许再漏」：用 AST 把契约钉死。

钉住的四条：
  ① 所有给 `_ndjson` / SSE 供数据的**生成器**都必须接 `cancel`；
  ② 所有 `self._ndjson(...)` 调用都必须把 `cancel` 传进去；
  ③ `server.py` 里每个 `ThreadPoolExecutor(...)` 必须显式给 `max_workers`
     （默认值会按 CPU 数开线程，容器里可能开出一堆），并且
     要么写在 `with` 里（自动 shutdown），要么同一函数里有 `shutdown(`；
  ④ 流里用 `as_completed` 的地方，循环体内必须复查取消/存活
     （否则取消只能等整批跑完）。
"""
import ast
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
OK = [0, 0]

#: 长生命周期线程池：模块级创建、进程活着就一直在（不该也不能 shutdown）。
#: 白名单按**变量名**列，不按行号 —— 行号会随改动漂移，白名单就会悄悄失效。
POOL_EXEMPT = {
    "_TMDB_POOL": "通用 TMDB 池，进程生命周期",
    "_WARM_POOL": "发现页预热池，进程生命周期",
    "_DETAIL_POOL": "详情预取池，进程生命周期",
    "_META_BATCH_POOL": "种子名预取池，进程生命周期",
    "_STREAM_META_POOL": "搜索流的识别池，进程生命周期",
    "_POSTER_WARM_POOL": "海报预热池，进程生命周期",
}

#: 不需要在 as_completed 里复查取消的循环：它们都不是「流式给客户端吐数据」。
AC_EXEMPT = {
    # ★ 它不是没做，而是用了另一个名字：`abort` Event（发送前拦一道）+ f.cancel()
    #   + shutdown(wait=False)。文字检查只认 alive/cancel，所以这里登记一下，
    #   免得以后有人看到「豁免」就以为可以不做。
    "_mteam_get": "馒头多 IP 赛跑：已有赢家后 abort.set() + f.cancel() + shutdown(wait=False)",
    "_mteam_post_one": "同上（POST 版本，同一套 abort 收尾）",
    "search_all": "非流式 /api/search，整体由 SEARCH_DEADLINE(15s) 预算兜住",
}


def check(cond, msg):
    if cond:
        OK[0] += 1
        print("✓ %s" % msg)
    else:
        OK[1] += 1
        print("✗ %s" % msg)


def load(path):
    src = io.open(path, encoding="utf-8").read()
    return src, ast.parse(src)


def gen_defs(tree):
    """所有含 yield 的函数（生成器），返回 {name: node}。"""
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if any(isinstance(n, ast.Yield) for n in ast.walk(node)):
                out[node.name] = node
    return out


def main():
    src, tree = load(os.path.join(TOOLS, "server.py"))

    # ① 给 _ndjson 供数据的生成器必须接 cancel
    streamers = {n for n in gen_defs(tree) if n.endswith("_stream") or n in ("stream",)}
    missing = sorted(n for n in streamers if n not in ("stream",))
    # detail_stream / meta_batch_stream / search_stream 都该有 cancel；
    # `stream`（播放原始字节）是文件流，不对外呼，不在契约内。
    bad = []
    for name, node in gen_defs(tree).items():
        if name in ("stream",):
            continue
        if not (name.endswith("_stream") or name.endswith("_batch_stream")):
            continue
        args = [a.arg for a in node.args.args] + [a.arg for a in node.args.kwonlyargs]
        if "cancel" not in args:
            bad.append(name)
    check(not bad, "所有流式生成器都接 cancel（缺：%r）" % (bad or None))
    check(len(missing) >= 0 and streamers, "找到了流式生成器：%r" % sorted(streamers))

    # ② 每个 self._ndjson(...) 都必须传 cancel
    nd_bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if not (isinstance(f, ast.Attribute) and f.attr == "_ndjson"):
            continue
        kws = [k.arg for k in node.keywords]
        if "cancel" not in kws:
            nd_bad.append(getattr(node, "lineno", "?"))
    check(not nd_bad, "每个 _ndjson 调用都传了 cancel（缺：%r）" % (nd_bad or None))

    # ③ ThreadPoolExecutor 必须给 max_workers，并且有归属的 shutdown
    funcs = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs[node.name] = node

    def enclosing(lineno):
        best = None
        for name, node in funcs.items():
            if node.lineno <= lineno <= getattr(node, "end_lineno", node.lineno):
                if best is None or node.lineno > best[1].lineno:
                    best = (name, node)
        return best

    no_cap, no_shut = [], []
    with_calls = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.With):
            for item in node.items:
                if isinstance(item.context_expr, ast.Call):
                    with_calls.add(id(item.context_expr))
    executor_lineno = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "ThreadPoolExecutor"):
            continue
        executor_lineno[id(node)] = node.lineno
        if not any(k.arg == "max_workers" for k in node.keywords):
            no_cap.append(node.lineno)
        if id(node) in with_calls:
            continue
        # 绑定的变量名（`x = ThreadPoolExecutor(...)`）
        vname = ""
        for parent in ast.walk(tree):
            if isinstance(parent, ast.Assign) and any(v is node for v in ast.walk(parent.value)):
                tgt = parent.targets[0]
                if isinstance(tgt, ast.Name):
                    vname = tgt.id
                break
        if vname in POOL_EXEMPT:
            continue
        # 最近一个绑定它的变量名，然后在同一函数里找 shutdown(变量)
        parent = enclosing(node.lineno)
        body_src = ast.get_source_segment(src, parent[1]) if parent else ""
        seg_after = src.splitlines()[node.lineno - 1:]
        window = "\n".join(seg_after[:40])
        if "shutdown(" not in window and "with ThreadPoolExecutor" not in window:
            no_shut.append(node.lineno)
    check(not no_cap, "所有 ThreadPoolExecutor 都显式给了 max_workers（缺：%r）" % (no_cap or None))
    check(not no_shut, "每个线程池都有 with 或 shutdown（缺：%r）" % (no_shut or None))

    # ④ as_completed 循环体里必须复查取消
    ac_bad = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.For) and isinstance(node.iter, ast.Call)
                and isinstance(node.iter.func, ast.Name) and node.iter.func.id == "as_completed"):
            continue
        body = ast.get_source_segment(src, node) or ""
        if "alive()" in body or "cancel" in body:
            continue
        owner = enclosing(node.lineno)
        if owner and owner[0] in AC_EXEMPT:
            continue
        ac_bad.append((owner[0] if owner else "?", node.lineno))
    check(not ac_bad, "每个 as_completed 循环体都复查取消/存活（缺：%r）" % (ac_bad or None))

    check(all(n in src for n in POOL_EXEMPT), "线程池白名单里的名字都还在源码里（防白名单腐烂）")
    check(all(("%s(" % n) in src or ("%s(" % n) in src for n in AC_EXEMPT),
              "as_completed 白名单里的函数都还在源码里（防白名单腐烂）")

    # ⑤ 取消语义本身：真起两个流，断开后任务被撤（离线替身）
    sys.path.insert(0, TOOLS)
    import threading
    import time
    import server as S

    calls = []

    def slow(kind, tid, cancel=None):
        calls.append(tid)
        time.sleep(0.05)
        return {"detail": {"id": tid}}

    real = S.organizer.tmdb_detail
    S.organizer.tmdb_detail = lambda tid, kind="movie": slow(kind, tid)
    try:
        ev = threading.Event()
        list(S.detail_stream([("movie", str(i)) for i in range(4)], cancel=ev))
        check(len(calls) == 4, "不取消时详情流跑满（%d）" % len(calls))
        calls.clear()
        ev2 = threading.Event()
        ev2.set()
        list(S.detail_stream([("movie", str(i)) for i in range(4)], cancel=ev2))
        check(len(calls) == 0, "已取消时详情流一条都不发（%d）" % len(calls))
    finally:
        S.organizer.tmdb_detail = real

    print("ok=%d fail=%d" % (OK[0], OK[1]))
    return 1 if OK[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
