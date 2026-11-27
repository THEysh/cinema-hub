#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B4b：删除前用账本的库内文件明细做一次交叉核对。

背景：2026-11-27 定了「不做账本单一源头」，写入权威仍然是记录
（docs/PLAN-RESOURCE-V2.md 的 B4 决策）。删除是唯一不可逆的动作，值得让它多一双
眼睛：删之前把记录的 `files[].to` 与账本 `resource_files` 的明细对一遍。

★ 第一稿试过「账本没记过的路径先不删」，测试当场证明那是错的：记录删了、文件留在
盘上、账本又不认它 → 我们自己制造了一个永久孤儿。权威是记录，不能拿可能落后的镜像
去否决它。所以这一版只核对、不改变删除范围，但把结论报出来：
`no_detail` / `agree` / `ledger_behind` / `ledger_ahead` / `both_ways`。

跑法：python tools/tests/test_delete_ledger_first.py
"""
import json
import os
import shutil
import sys
import tempfile

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOOLS)

fails = []


def check(cond, name, detail=""):
    if cond:
        print("  ✓ %s" % name)
    else:
        print("  ✗ %s %s" % (name, detail))
        fails.append(name)


def main():
    tmp = tempfile.mkdtemp(prefix="dguard-")
    root = os.path.join(tmp, "lib")
    for kind in ("movies", "tv", "adult", "music"):
        os.makedirs(os.path.join(root, "media", kind), exist_ok=True)
    os.makedirs(os.path.join(root, "downloads"), exist_ok=True)
    os.makedirs(os.path.join(root, "brush"), exist_ok=True)
    state = os.path.join(root, ".finder")
    os.makedirs(state, exist_ok=True)
    os.environ["STATE_DIR"] = state
    os.environ["FINDER_DISKS"] = root
    os.environ["MEDIA_ROOT"] = os.path.join(root, "media")
    os.environ["MOVIE_DIR"] = os.path.join(root, "media", "movies")
    os.environ["TV_DIR"] = os.path.join(root, "media", "tv")
    os.environ["ADULT_DIR"] = os.path.join(root, "media", "adult")
    os.environ["MUSIC_DIR"] = os.path.join(root, "media", "music")
    for k in ("D2_ROOT", "D3_ROOT"):
        os.environ.pop(k, None)

    import organizer as O

    print("[1] _guard_paths 的几种判定（纯函数，不碰盘）")
    lib = ["/data/media/tv/A/01.mkv", "/data/media/tv/A/02.mkv"]
    keep, why = O._guard_paths(lib, [])
    check(keep == lib and why.get("verdict") == "no_detail", "账本没明细 → no_detail", why)
    keep, why = O._guard_paths(lib, list(lib))
    check(keep == lib and why.get("verdict") == "agree", "完全重合 → agree", why)
    keep, why = O._guard_paths(lib, ["/data/media/tv/A/01.mkv"])
    check(keep == lib, "账本少一条：**仍然按记录删**（不制造孤儿）", keep)
    check(why.get("verdict") == "ledger_behind" and why.get("behind") == 1,
          "判定 ledger_behind 并给出条数", why)
    keep, why = O._guard_paths(lib, lib + ["/data/media/tv/A/03.mkv"])
    check(why.get("verdict") == "ledger_ahead" and why.get("ahead") == 1,
          "账本多一条 → ledger_ahead", why)
    keep, why = O._guard_paths(lib, ["/data/media/tv/B/09.mkv"])
    check(keep == lib and why.get("verdict") == "both_ways",
          "两边各有一条对不上 → both_ways", why)
    keep, why = O._guard_paths([], list(lib))
    check(keep == [] and why, "记录没有库内路径 → 不删", why)
    keep, why = O._guard_paths(["/data/media/tv/A/./01.mkv"], ["/data/media/tv/A/01.mkv"])
    check(why.get("verdict") == "agree", "归一化后算同一条（不误判）", why)

    print("[2] delete_entries 真跑：账本护栏挡住的那份文件留在盘上")
    src = os.path.join(root, "downloads", "剧集甲")
    os.makedirs(src, exist_ok=True)
    f1 = os.path.join(src, "01.mkv")
    f2 = os.path.join(src, "02.mkv")
    for p in (f1, f2):
        with open(p, "wb") as fh:
            fh.write(b"x" * 2048)
    t1 = os.path.join(root, "media", "tv", "剧集甲", "01.mkv")
    t2 = os.path.join(root, "media", "tv", "剧集甲", "02.mkv")
    os.makedirs(os.path.dirname(t1), exist_ok=True)
    O.hardlink(f1, t1)
    O.hardlink(f2, t2)
    key = src
    O._state["organized"][key] = {
        "src": "剧集甲", "kind": "tv", "hash": "",
        "target": os.path.dirname(t1),
        "files": [
            {"from": "01.mkv", "to": t1, "state": "linked"},
            {"from": "02.mkv", "to": t2, "state": "linked"},
        ],
    }
    O._snap_refresh() if hasattr(O, "_snap_refresh") else None
    O.find_key = lambda s: key if s in (key, "剧集甲") else None

    res = O.delete_entries(["剧集甲"], drop_files=True,
                           guard={os.path.normpath(key): [t1]})
    check(res.get("deleted") == ["剧集甲"], "条目算删掉了", res)
    check(not os.path.exists(t1) and not os.path.exists(t2),
          "两个库内链接都删了（权威是记录，护栏不缩范围）", (os.path.exists(t1), os.path.exists(t2)))
    g = (res.get("guard") or {}).get(key) or {}
    check(g.get("verdict") == "ledger_behind" and g.get("behind") == 1,
          "返回里带 ledger_behind（账本落后 1 条）", g)
    check(key not in O._state["organized"], "记录已清", list(O._state["organized"])[:3])

    print("[3] 不传 guard 时行为与以前一模一样")
    src2 = os.path.join(root, "downloads", "剧集乙")
    os.makedirs(src2, exist_ok=True)
    g1 = os.path.join(src2, "01.mkv")
    with open(g1, "wb") as fh:
        fh.write(b"y" * 2048)
    gt1 = os.path.join(root, "media", "tv", "剧集乙", "01.mkv")
    os.makedirs(os.path.dirname(gt1), exist_ok=True)
    O.hardlink(g1, gt1)
    O._state["organized"][src2] = {
        "src": "剧集乙", "kind": "tv", "hash": "", "target": os.path.dirname(gt1),
        "files": [{"from": "01.mkv", "to": gt1, "state": "linked"}],
    }
    O.find_key = lambda s: src2 if s in (src2, "剧集乙") else None
    res = O.delete_entries(["剧集乙"], drop_files=True)
    check(res.get("deleted") == ["剧集乙"], "删掉了", res)
    check(not os.path.exists(gt1), "库内链接清掉（老行为）", gt1)
    check("guard" not in res, "没有 guard 就不带 guard 报告", res)

    print("[4] 空 guard 字典等于没传（账本整个读不到时的兜底）")
    src3 = os.path.join(root, "downloads", "剧集丙")
    os.makedirs(src3, exist_ok=True)
    h1 = os.path.join(src3, "01.mkv")
    with open(h1, "wb") as fh:
        fh.write(b"z" * 1024)
    ht = os.path.join(root, "media", "tv", "剧集丙", "01.mkv")
    os.makedirs(os.path.dirname(ht), exist_ok=True)
    O.hardlink(h1, ht)
    O._state["organized"][src3] = {
        "src": "剧集丙", "kind": "tv", "hash": "", "target": os.path.dirname(ht),
        "files": [{"from": "01.mkv", "to": ht, "state": "linked"}],
    }
    O.find_key = lambda s: src3 if s in (src3, "剧集丙") else None
    res = O.delete_entries(["剧集丙"], drop_files=True, guard={})
    check(not os.path.exists(ht), "空 guard 时照常删", ht)
    check("guard" not in res, "也不报 guard", res)

    print("[5] 服务端确实把账本明细递进去了")
    srv = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check("guard=_guard" in srv, "delete_entries 带 guard 参数", "")
    check("ledger.files_of(_rid)" in srv, "护栏路径来自账本明细", "")
    check("删除护栏不可用" in srv, "拿不到护栏时明确降级并打印", "")
    check('verdict") not in ("agree", "no_detail", "empty")' in srv,
          "服务端只汇总判定，不用它缩范围", "")
    check('make_resource_id("", _k)' in srv, "纯本地条目按落点算 resource_id", "")

    shutil.rmtree(tmp, ignore_errors=True)
    if fails:
        print("\nFAILED %d 项：%r" % (len(fails), fails))
        return 1
    print("\nOK 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
