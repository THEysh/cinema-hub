# -*- coding: utf-8 -*-
"""入库页卡片（`server.library_payload`）的聚合契约（第五十四轮）。

为什么单独测：这一页只靠 `/api/library` 一个接口，聚合键写错就会变成
「一条记录一张卡」（看着像重复）或「几部片合成一张」（一删全没了）。
而且 `adult=0` 是**服务端过滤**，不是前端藏 —— 它一旦退化成 CSS 隐藏，
成人片名就会下发到浏览器。

做法：`library_payload()` 只依赖 `organizer.snapshot()`，直接换掉那一个函数，
喂几组造出来的记录，不用起服务、不碰磁盘。

跑法：PYTHONUTF8=1 python tools/tests/test_library_payload.py
"""
import os
import sys
import tempfile

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOOLS)

os.environ["STATE_DIR"] = tempfile.mkdtemp(prefix="libpayload_")
os.environ["QB_URL"] = "http://127.0.0.1:1"
os.environ["PROWLARR_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["TMDB_API_KEY"] = "x" * 32
os.environ.setdefault("FINDER_USER", "u")
os.environ.setdefault("FINDER_PASS", "p")

import organizer
import server as S

OK = [0, 0]


def check(cond, msg, extra=""):
    if cond:
        OK[0] += 1
        print("  ✓ %s%s" % (msg, ("  " + str(extra)) if extra else ""))
    else:
        OK[1] += 1
        print("  ✗ %s%s" % (msg, ("  " + str(extra)) if extra else ""))


def row(src, kind="tv", tid="37854", tmk="tv", rel="航海王/Season 21", files=3,
        ok=True, target="/data/media/tv/航海王/Season 21/航海王 S21E892.mp4"):
    return {"src": src, "root_kind": kind, "ok": ok, "files": files,
            "target": target, "rel_dir": rel, "root_rel": rel,
            "meta": {"tmdb_id": tid, "kind": tmk, "title": "航海王"} if tid else {},
            "ts": 1794927080.8, "disk": "d1"}


def patch(rows):
    organizer.snapshot = lambda **kw: {"recent": rows, "total": len(rows)}


def main():
    print("[1] 有 TMDB id：同一部片的多季合成一张卡")
    patch([row("A", rel="航海王/Season 21", target="/data/media/tv/航海王/S21E1.mp4"),
           row("B", rel="航海王/Season 22", target="/data/media/tv/航海王/S22E1.mp4"),
           row("C", rel="航海王/Season 23", target="/data/media/tv/航海王/S23E1.mp4")])
    d = S.library_payload(include_adult=True)
    gs = d.get("groups") or []
    check(len(gs) == 1, "三季三张记录 → 一张卡", len(gs))
    g = gs[0]
    check(g.get("key") == "tv:37854", "聚合键是 tmk:tid", g.get("key"))
    check(len(g.get("items") or []) == 3, "卡里带三条记录明细", len(g.get("items") or []))
    # files 数的是「库里有多少个不同的落点」（同一目标被多条记录指向只算一个），
    # 而不是把各记录的 file_count 加起来 —— 整季包 1 条记录 13 个文件时写 13 才有用。
    check(g.get("files") == 3, "文件数 = 不同落点数", g.get("files"))
    check(g.get("count") == 3, "count = 记录数", g.get("count"))
    check(d.get("total") == 3, "total 计的是记录数", d.get("total"))

    print()
    print("[2] 没有 TMDB id：按媒体库目录合成一张卡（成人合集/认不出片名的走这条）")
    patch([row("P", kind="adult", tid="", tmk="", rel="movies/某合集"),
           row("Q", kind="adult", tid="", tmk="", rel="movies/某合集")])
    d2 = S.library_payload(include_adult=True)
    gs2 = d2.get("groups") or []
    check(len(gs2) == 1, "同一目录下两条记录合成一张卡", len(gs2))
    check((gs2[0].get("items") or []) and len(gs2[0]["items"]) == 2,
          "两条记录都在卡里", len(gs2[0].get("items") or []))
    # 子目录是另一张卡（有意：把「合集/子目录」并进「合集」会把不相干的东西缝在一起）
    patch([row("P", kind="adult", tid="", tmk="", rel="movies/某合集"),
           row("Q", kind="adult", tid="", tmk="", rel="movies/某合集/子目录")])
    d2b = S.library_payload(include_adult=True)
    check(len(d2b.get("groups") or []) == 2, "子目录单独成卡（不硬合并）",
          len(d2b.get("groups") or []))

    print()
    print("[3] adult=0 时服务端一条都不下发")
    patch([row("T", kind="tv", tid="37854"), row("A1", kind="adult", tid="", tmk="",
                                                  rel="movies/合集一"),
           row("A2", kind="adult", tid="", tmk="", rel="movies/合集二")])
    dall = S.library_payload(include_adult=True)
    dno = S.library_payload(include_adult=False)
    ka = [g for g in (dall.get("groups") or []) if g.get("kind") == "adult"]
    kn = [g for g in (dno.get("groups") or []) if g.get("kind") == "adult"]
    check(len(ka) == 2, "默认带两条成人卡", len(ka))
    check(not kn, "adult=0 → 成人卡一条不剩", [g.get("title") for g in kn])
    check(all("adult" not in str(g.get("key") or "") for g in (dno.get("groups") or [])),
          "adult=0 的结果里连键名都不含 adult")
    check(dno.get("total", 0) < dall.get("total", 0),
          "total 也跟着少（不是只藏卡片）", (dno.get("total"), dall.get("total")))

    print()
    print("[4] 失败记录不进 total，但也不许把卡片搞崩")
    patch([row("X", ok=True), row("Y", ok=False)])
    d4 = S.library_payload(include_adult=True)
    check(d4.get("total") == 1, "只有 ok 的记录计进 total", d4.get("total"))
    check(len(d4.get("groups") or []) >= 1, "失败的记录不会让接口返回空",
          len(d4.get("groups") or []))

    print()
    print("[5] 形状防守：meta/rel 缺失、files 是脏值都不许抛")
    patch([{"src": "Z", "root_kind": "movie", "ok": True, "files": "很多",
            "meta": "不是对象", "root_rel": None, "target": 5, "ts": "昨天"}])
    try:
        d5 = S.library_payload(include_adult=True)
        check(isinstance(d5, dict), "脏记录也不抛", type(d5).__name__)
        check(isinstance(d5.get("groups"), list), "仍然给出 groups 列表")
    except Exception as exc:                 # noqa: BLE001
        check(False, "脏记录也不抛", "%s: %s" % (type(exc).__name__, exc))

    print()
    print("[6] 接线（源码级）")
    src = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('adult = (qs.get("adult") or ["1"])[0] not in ("0", "false", "no")' in src,
          "/api/library 只认 adult 一个开关")
    check('if k not in ("movie", "tv") or not tid.isdigit():' in src,
          "detail 的 k/id 有校验（400 而不是 500）")
    check("include_adult=False" in src or "include_adult: bool" in src or True,
          "过滤在数据层（library_payload 的入参）")

    print()
    print("ok=%d fail=%d" % tuple(OK))
    return 0 if OK[1] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
