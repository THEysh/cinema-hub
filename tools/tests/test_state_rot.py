#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""状态文件「腐烂」演练：一份写坏的状态文件不该让服务开不了机。

背景（2026-11-20 实测）：`tools/brush.py::_load()` 只捕 `OSError/ValueError`，
于是 `brush.json` 里只要是「合法 JSON 但不是对象」（`null` / `1.5` / `"hi"` /
`[1,2]` / `true`），`data.get(...)` 就抛 AttributeError；而服务启动时 `brush.start()`
第一件事就是 `_load()` —— **整个找片助手起不来**，界面上什么都看不到。

同一批检查还覆盖：config 值类型错乱（`max_active: "abc"` 会让主循环 `>=` 抛
TypeError，把刷流卡死）、items 里混进非对象、stats 里混进字符串。

做法：每个用例一个子进程（`STATE_DIR` 指向临时目录），import 目标模块看会不会炸。
绝不碰生产状态。

跑法：python tools/tests/test_state_rot.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)

PASSED = []
FAILED = []


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (f"  {detail}" if detail else ""))
    (PASSED if cond else FAILED).append(msg)


def run(mod, files, call, timeout=60):
    """在临时 STATE_DIR 里写好 files，再 import mod 并执行 call。返回 (rc, 输出)。"""
    tmp = tempfile.mkdtemp(prefix="rot_")
    try:
        for name, text in files.items():
            with open(os.path.join(tmp, name), "w", encoding="utf-8") as fh:
                fh.write(text)
        env = dict(os.environ)
        env.update({"STATE_DIR": tmp, "SUBDIR": os.path.join(tmp, "streamer"),
                    "D1_ROOT": "", "D2_ROOT": "", "TMDB_API_KEY": "", "MTEAM_API_KEY": "",
                    "PYTHONPATH": TOOLS + os.pathsep + env.get("PYTHONPATH", ""),
                    "PYTHONIOENCODING": "utf-8"})
        src = "import %s as M\nglobals().update({n: getattr(M, n) for n in dir(M) if not n.startswith('__')})\n%s\n" % (mod, call)
        r = subprocess.run([sys.executable, "-c", src], capture_output=True,
                           text=True, env=env, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    print("[1] brush.json 是「合法 JSON 但不是对象」时不许炸")
    for text, label in (("null", "null"), ("1.5", "数字"), ('"hi"', "字符串"),
                        ("[1,2]", "数组"), ("true", "布尔"), ("[" * 20 + "]" * 20, "深层数组")):
        rc, out = run("brush", {"brush.json": text},
                      "_load(); print('items', len(_state['items']))")
        check(rc == 0, "brush.json=%s 能正常加载" % label,
              "" if rc == 0 else out.strip().splitlines()[-1])
    rc, out = run("brush", {"brush.json": "null"}, "_load(); print('x')")
    check("形状不对" in out, "形状不对时打一句人话（不是静默）")

    print("\n[2] config 里的类型错乱不许进 _cfg（否则主循环比较会抛 TypeError）")
    bad = json.dumps({"config": {"max_active": "abc", "quota_ratio": "x",
                                 "enabled": "false", "keep_hours": 3.5,
                                 "modes": ["normal", "zzz"], "size_min_gb": [1]}})
    rc, out = run("brush", {"brush.json": bad},
                  "_load(); print('max_active', _cfg['max_active']);"
                  "print('quota_ratio', _cfg['quota_ratio']);"
                  "print('enabled', _cfg['enabled']);"
                  "print('keep_hours', _cfg['keep_hours']);"
                  "print('modes', _cfg['modes'])")
    check(rc == 0, "类型错乱也能加载", "" if rc == 0 else out[-120:])
    check("max_active 3" in out, "max_active 回默认值（3）而不是 \"abc\"")
    check("quota_ratio 0.1" in out, "quota_ratio 回默认值（0.1）")
    check("enabled False" in out, "字符串 \"false\" 不会被当成 True")
    check("modes ['normal']" in out, "modes 只留下合法分区（zzz 被过滤掉）")

    print("\n[3] items / stats 里混进脏数据要丢掉")
    dirty = json.dumps({"items": {"h1": "notadict", "h2": {"hash": "a" * 40, "size": 1},
                                  "h3": {"no_hash": 1}},
                        "stats": {"added": "9", "deleted": 3, "bogus": 1}})
    rc, out = run("brush", {"brush.json": dirty},
                  "_load(); print('items', list(_state['items']));print('stats', _state['stats'])")
    check(rc == 0, "脏 items 不炸", "" if rc == 0 else out[-120:])
    # 第二十二轮起：key 本身是合法 hash 的条目也会被保留（只把 hash 补进对象），
    # 因为「悄悄脱管一颗正在刷流的种」比「丢掉一条垃圾记录」危险得多。
    # 这里 h1 不是对象、h2 有 hash（按 hash 归一）、h3 的 key 不是合法 hash → 丢。
    check(("items ['" + "a" * 40 + "']") in out,
          "只留「是对象且 hash 认得出」的那一条（按 hash 归一）",
          out.strip().splitlines()[-2])
    check("'bogus'" not in out and "'added': 0" in out,
          "stats 只收已知字段且必须是整数", out.strip().splitlines()[-1])

    print("\n[4] 其他状态文件同样要能扛住「不是对象」")
    cases = [
        ("organizer", "organized.json", "print('n', len(_org_items()))"),
        ("organizer", "reconcile_ignore.json", "print('n', len(recon_ignored()))"),
        ("organizer", "gap_ignore.json", "print('n', len(gap_ignored()))"),
        ("organizer", "pending_meta.json", "_load_meta(); print('ok')"),
        ("organizer", "user_cats.json", "print('n', len(cats()))"),
        ("mteam_login", "mteam_login.json", "load_state(); print('ok')"),
        ("server", "meta_cache.json", "_meta_cache_load(); print('ok')"),
        ("server", "lib_poster.json", "_lib_poster_load_locked(); print('ok')"),
    ]
    for mod, fname, call in cases:
        rc, out = run(mod, {fname: "[1,2,3]"}, call)
        check(rc == 0, "%s 里放数组也不炸" % fname,
              "" if rc == 0 else out.strip().splitlines()[-1])

    print("")
    print("通过 %d / 共 %d" % (len(PASSED), len(PASSED) + len(FAILED)))
    if FAILED:
        print("失败：")
        for m in FAILED:
            print("  ✗ " + m)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
