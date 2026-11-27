#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P1：播放器前端拆包（tools/static/）与能力协商接口 `/api/caps` 的回归。

为什么拆：CSS + JS 原来是一个 900 行的 Python 三引号字符串（改一行要转义三层，
`node --check` 跑不了、编辑器的语法高亮全废）。现在放在 `tools/static/` 下，
**响应仍是一个完整文档**（渲染时内联），所以不用加静态路由、不用处理缓存。

这里锁住的行为：
  [1] 四个静态文件都在、内容与模块常量一致（不多不少，不会读到别的东西）；
  [2] `_static()` 按 mtime 缓存、改文件立刻生效、文件丢了返回空串不抛异常；
  [3] 内联安全：JS 里不能出现 `</script>`（会出现提前截断）；文件里不许有非法 UTF-8；
  [4] `code_ver()` 把静态文件的 mtime 也算进去（只算 streamer.py 的话，改
      player.js 页面不会提示「有新版本」）；
  [5] `/api/caps` 的形状：features / limits / modes / subs / ver —— 这是前后端契约。

跑法：python tools/tests/test_stream_meta.py
"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_caps_"))
os.environ.setdefault("SUBDIR", tempfile.mkdtemp(prefix="mpj_caps_subs_"))

import streamer as S                                           # noqa: E402

PASSED = []
FAILED = []
STATIC = os.path.join(TOOLS, "static")
FILES = {"player.css": "CSS", "caps.js": "JS_CAPS",
         "player.js": "JS_PLAY", "list.js": None}


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(detail)) if detail else ""))
    (PASSED if cond else FAILED).append(msg)


def read(p):
    with io.open(p, encoding="utf-8") as fh:
        return fh.read()


def main():
    print("[1] 静态文件与模块常量必须一字不差")
    for name, attr in FILES.items():
        path = os.path.join(STATIC, name)
        check(os.path.isfile(path), "存在 tools/static/%s" % name)
        if not attr:
            continue
        body = read(path)
        check(getattr(S, attr) == body, "%s == tools/static/%s" % (attr, name),
              "%d vs %d 字符" % (len(getattr(S, attr)), len(body)))
    check(S.JS_LIST == S.JS_CAPS + read(os.path.join(STATIC, "list.js")),
          "JS_LIST = caps.js + list.js（两页共用能力自检）")
    check(S.PLAYER_SRC == S.CSS + S.JS_CAPS + S.JS_LIST + S.JS_PLAY,
          "PLAYER_SRC 是四份的拼接（测试统一从它 grep）")

    print("[2] 内联安全")
    for name in FILES:
        body = read(os.path.join(STATIC, name))
        check("</script" not in body, "%s 里没有 </script（否则页面会被提前截断）" % name)
        check("</style" not in body, "%s 里没有 </style" % name)
        try:
            body.encode("utf-8")
            check(True, "%s 是合法 UTF-8" % name)
        except UnicodeEncodeError as exc:
            check(False, "%s 是合法 UTF-8" % name, exc)
    check(S.CSS.strip() and S.JS_PLAY.strip(), "CSS 与播放器 JS 都不是空的")

    print("[3] _static()：按 mtime 缓存、改文件立刻生效、文件丢了不抛异常")
    tmp = tempfile.mkdtemp(prefix="mpj_static_")
    old_dir = S.static_dir()
    try:
        # ★ P3 拆包后 _static 住在 streamerlib.core 里，直接改 S._STATIC_DIR 只是改薄壳的
        #   副本，必须走 set_static_dir()（它改的是真正被读的那个模块变量）。
        S.set_static_dir(tmp)
        check(S.static_dir() == tmp, "set_static_dir 生效")
        p = os.path.join(tmp, "x.css")
        io.open(p, "w", encoding="utf-8").write("a{}")
        check(S._static("x.css") == "a{}", "第一次读到内容")
        io.open(p, "w", encoding="utf-8").write("b{}")     # 同一秒内改内容
        os.utime(p, (time.time() + 5, time.time() + 5))    # 保证 mtime 变了
        check(S._static("x.css") == "b{}", "mtime 变了就重新读（不用重启容器）")
        check(S._static("nope.css") == "", "文件不存在时返回空串，不抛异常")
        check("nope.css" not in S._STATIC_CACHE, "读失败不写缓存")
    finally:
        S.set_static_dir(old_dir)
        S._STATIC_CACHE.clear()
    check(S.static_dir() == old_dir, "静态目录已还原")
    check(S._static("player.css") == S.CSS, "还原后 _static 读到的仍是真 CSS")

    print("[4] code_ver() 必须把静态文件算进去")
    v0 = S.code_ver()
    pj = os.path.join(STATIC, "player.js")
    st0 = os.stat(pj)
    # ★ code_ver 取的是「所有相关文件里最新的 mtime」，所以要让 player.js 真的成为
    #   最新的那一个（直接 +120 秒可能仍早于入口脚本/模块的 mtime，测了个寂寞）。
    #   P3 拆包后 streamerlib/*.py 也算在内，必须一起参与比较。
    pkg = os.path.join(TOOLS, "streamerlib")
    pkgm = ([os.path.getmtime(os.path.join(pkg, n)) for n in os.listdir(pkg)
             if n.endswith(".py")] if os.path.isdir(pkg) else [])
    newest = max([os.path.getmtime(os.path.join(STATIC, n)) for n in FILES]
                 + [st0.st_mtime, os.path.getmtime(S.__file__)] + pkgm)
    try:
        os.utime(pj, (st0.st_atime, newest + 120))
        v1 = S.code_ver()
        check(v1 != v0, "改 player.js 的 mtime 后版本戳变化", "%s → %s" % (v0, v1))
    finally:
        os.utime(pj, (st0.st_atime, st0.st_mtime))
    check(S.code_ver() == v0, "还原 mtime 后版本戳回到原值")
    check(len(v0) == 11 and "-" in v0, "版本戳形如 1118-033746", v0)

    print("[5] /api/caps：前后端契约")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), S.H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        for path in ("/api/caps", "/api/meta"):
            with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=10) as r:
                d = json.loads(r.read().decode())
            check(r.status == 200, "%s 回 200" % path)
            check(d.get("ver") == S.CODE_VER, "%s 的 ver 与 CODE_VER 一致" % path)
            feats = d.get("features") or []
            check(isinstance(feats, list) and "hls" in feats and "remux" in feats,
                  "%s 的 features 含 hls/remux" % path, feats)
            check(d.get("modes") == ["hls", "remux"], "%s 的 modes 正确" % path)
            lim = d.get("limits") or {}
            check(lim.get("maxProcs") == S.B_MAX and lim.get("waitMax") == S.WAIT_MAX,
                  "%s 的 limits 与运行参数一致" % path, lim)
            check(d.get("subs", {}).get("seg") == S.SUB_SEG, "%s 带字幕段长" % path)
        # /api/meta 与 finder 自己的同名接口撞车：对外只认 /api/caps。
        # 能力表里的名字是 "meta"（能力名，不是路径），别改成 "caps"。
        check("meta" in S.FEATURES, "能力表里有 meta 这一项（= 本接口）")
    finally:
        srv.shutdown()
        srv.server_close()

    print("")
    print("%s（通过 %d，失败 %d）" % ("全部通过" if not FAILED else "有失败项",
                                  len(PASSED), len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
