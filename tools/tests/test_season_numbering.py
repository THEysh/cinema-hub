# -*- coding: utf-8 -*-
"""季集编号与条目定位（第四十六轮新增）。

这一轮把两件长期只靠「手感」的东西钉住：

1. `_norm_se()` —— 季集号归一。历史上踩过的坑：海贼王 `S21E894` 被当成「季内第 894 集」
   换算成 `S21E03`，而 TMDB 那一季的集号本来就是 892..1088，Jellyfin 里于是显示「未知集」。
2. `find_key()` —— 前端只传条目名（不含分类），它得在各分类目录下找到记录。
   2026-11-21 发现：分类名自己带 `/`（`tv/日番`、`adult/OnlyFans`）时，`os.path.join` 在
   Windows 上会拼出 `…\\downloads\\tv/日番\\某剧` 这种**混合分隔符**，与台账里的规范 key
   不是同一个字符串 → `key in snap` 永远 False，函数返回一个「不在台账里」的路径，
   调用方 `_state.get(key)` 拿到 None，一律报「未找到该条目的入库记录」
   （容器里 DL_DIR 是 POSIX 路径，所以只在 Windows 上暴露；探针与回归都跑在 Windows 上）。
"""
import os
import shutil
import sys
import tempfile
import time

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = tempfile.mkdtemp(prefix="se-state-")
D1 = tempfile.mkdtemp(prefix="se-d1-")
os.environ.update({
    "STATE_DIR": STATE, "D1_ROOT": D1, "D2_ROOT": "", "FINDER_DISKS": D1,
    "SETTLE_SECONDS": "0", "SCAN_INTERVAL": "3600", "STALE_GRACE": "0",
    "TMDB_API_KEY": "", "QB_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
    "TRASH_DIR": os.path.join(D1, ".trash"),
})
sys.path.insert(0, TOOLS)

import organizer as O  # noqa: E402

FAILED = []

# 假 TMDB 布局：1~20 季各 60 集（累计 1..1200），第 21 季用绝对号 892..1088
LAYOUT = {s: 60 for s in range(1, 21)}
LAYOUT[21] = 197
ABS_START = {21: 892}


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def range_of(tid, season):
    s_i = int(season)
    if s_i not in LAYOUT:
        return None
    if s_i in ABS_START:
        return (ABS_START[s_i], ABS_START[s_i] + LAYOUT[s_i] - 1)
    start = 1 + sum(LAYOUT[x] for x in sorted(LAYOUT) if x < s_i)
    return (start, start + LAYOUT[s_i] - 1)


def mkvid(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"x" * 1024)
    old = time.time() - 7200
    os.utime(path, (old, old))
    return os.path.normpath(path)


def stub_tmdb(layout=None):
    """_tmdb_season_layout() 的真实返回是 [(季号, 集数)] 列表（不是 dict）——
    探针里我一度塞 dict，`_abs_to_se()` 解包时直接 TypeError。"""
    base = LAYOUT if layout is None else layout
    pairs = sorted(base.items()) if isinstance(base, dict) else list(base)
    O._tmdb_season_layout = lambda tid: (pairs or None)
    O._tmdb_season_range = range_of


def setup():
    for sub in ("movies", "tv", "books", "music", "adult", "other"):
        os.makedirs(os.path.join(D1, "media", sub), exist_ok=True)
    open(os.path.join(D1, "media", "tv", ".keep"), "w").write("x")
    O._load_state()
    if not O.is_user_cat("tv/日番"):
        O.register_user_cat("tv/日番")


def main():
    setup()
    orig_layout, orig_range = O._tmdb_season_layout, O._tmdb_season_range
    try:
        print("[1] _norm_se：季内号 / 绝对号 / 真超出 / 非法 / 没有布局")
        stub_tmdb()
        for s, e in ((1, 1), (1, 60), (21, 3), (20, 60)):
            check(O._norm_se("1", s, e) == (s, e), "季内集号原样 S%02dE%02d" % (s, e))
        for e in (892, 914, 1088):
            check(O._norm_se("1", 21, e) == (21, e), "该季用绝对号，原样 S21E%d" % e)
        got = O._norm_se("1", 1, 901)
        check(got[0] == 16, "真超出的绝对号换算到第 16 季（%r）" % (got,))
        got2 = O._norm_se("1", 2, 1200)
        check(got2[0] == 20, "S02E1200 → 第 %s 季" % got2[0])
        total = sum(LAYOUT.values())
        check(O._norm_se("1", 1, total + 50) == (1, total + 50), "超出全剧总集数不动")
        for s, e in ((0, 5), (-1, 5), (5, 0), (999, 5), ("x", 5), (5, "y")):
            check(O._norm_se("1", s, e) == (s, e), "非法输入不动 (%r, %r)" % (s, e))
        stub_tmdb(layout={})
        check(O._norm_se("1", 21, 914) == (21, 914), "TMDB 拿不到布局时原样")
        # ★ 长测第 42 轮：布局拿到了、季区间那一次接口没通（429/超时）时，
        #   旧实现按「每季集数均分」硬算，海贼王 S21E894 → S15E54（回归了原 bug）。
        #   现在这轮**不改名**，等下次 TMDB 通了再改。
        stub_tmdb()
        O._tmdb_season_range = lambda tid, season: None
        check(O._norm_se("1", 21, 894) == (21, 894),
              "季区间取不到时不猜（S21E894 原样）")
        check(O._norm_se("1", 21, 3) == (21, 3), "季内号照样原样")
        got3 = O._norm_se("1", 1, 901)
        check(got3 == (1, 901), "没有区间时不做绝对号换算（%r）" % (got3,))
        stub_tmdb()

        print("\n[2] find_key：分类名带 / 时也要返回台账里那个 key")
        pack = os.path.join(D1, "downloads", "tv", "日番", "航海王.S21")
        for n in ("航海王.S21E894.mkv", "航海王.S21E895.mkv"):
            mkvid(os.path.join(pack, n))
        os.utime(pack, (time.time() - 7200,) * 2)
        rec = O.organize_entry(pack, "tv/日番")
        O._state["organized"][pack] = rec
        O._save_state()
        O._snap_refresh()
        key = O.find_key("航海王.S21")
        check(key == pack, "按条目名查到的就是台账 key", key)
        check(bool(key) and key in O._state["organized"], "拿到的 key 在台账里（能取到记录）")
        check(O.find_key(pack) == pack, "传绝对路径也对")
        check(O.find_key("航海王.s21") == pack, "大小写不同也认（NTFS 不敏感）")
        check(O.find_key("不存在的条目") == "", "查不到的返回空串")

        print("\n[3] renumber_episodes：把「季号写错但集号其实是绝对号」的名字回填")
        # 发布组常把长篇连载写成 S01Exxx（绝对集号），入库后落进 Season 01，
        # Jellyfin 那里就成了「第一季第 894 集」—— 根本不存在。
        lib1 = os.path.join(D1, "media", "tv", "日番", "航海王", "Season 01")
        # 先把 [2] 里 organize_entry 建的 Season 21 链接清掉，否则那些文件会有 3 条链接
        shutil.rmtree(os.path.join(D1, "media", "tv", "日番", "航海王", "Season 21"),
                      ignore_errors=True)
        os.makedirs(lib1, exist_ok=True)
        fixed = []
        for i, src in enumerate(sorted(os.listdir(pack))):
            wrong = os.path.join(lib1, "航海王 S01E%03d.mkv" % (894 + i))
            if os.path.exists(wrong):
                os.unlink(wrong)
            os.link(os.path.join(pack, src), wrong)
            fixed.append({"from": src, "to": wrong, "state": "new"})
        mkvid(os.path.join(lib1, "花絮.mkv"))
        rec = O._state["organized"][pack]
        rec["files"] = fixed
        rec["target"] = fixed[0]["to"]
        rec["meta"] = {"title": "航海王", "year": "1999", "tmdb_id": "37854", "kind": "tv"}
        O._save_state()
        O._snap_refresh()

        plan = O.renumber_episodes("航海王.S21", apply=False)
        check(plan.get("ok") and plan.get("dry_run"), "dry-run 出计划（%r）" % (plan.get("error"),))
        plan_tos = [p["to"] for p in plan.get("plan") or []]
        # 记录来自 S21 那个包，所以季号按 S21 认：集号 894 落在 S21 的绝对号区间
        # 892..1088 里 → 保留绝对号，只把错写的 S01 改成 S21。
        check(len(plan_tos) == 2 and all("S21E89" in t for t in plan_tos),
              "计划里把季号改成 S21、集号保留绝对号（%r）" % (plan_tos,))
        check(os.path.exists(fixed[0]["to"]), "dry-run 没动盘")

        old_tos = [f["to"] for f in O.get_entry(pack)["files"]]
        res = O.renumber_episodes("航海王.S21", apply=True)
        check(res.get("ok"), "apply 成功（%r）" % (res.get("changed"),))
        tos = [f["to"] for f in O.get_entry(pack)["files"]]
        check(all("S21E89" in t for t in tos), "记录里的名字换了季号（%r）"
              % ([os.path.basename(t) for t in tos],))
        check(all(os.path.exists(t) for t in tos), "新名字都在盘上")
        check(not any(os.path.exists(t) for t in old_tos), "旧名字都摘掉了")
        links = [(os.path.basename(t), os.stat(t).st_nlink) for t in tos]
        check(all(n == 2 for _b, n in links), "新链接与下载区同 inode（nlink=2）", links)
        check(os.path.exists(os.path.join(lib1, "花絮.mkv")), "没集号的花絮没被牵连")

        print("\n[4] 目标名被别人占着：整批回滚")
        pack2 = os.path.join(D1, "downloads", "tv", "日番", "航海王.S21B")
        src2 = mkvid(os.path.join(pack2, "航海王.S01E896.mkv"))
        wrong2 = os.path.join(lib1, "航海王 S01E896.mkv")
        if os.path.exists(wrong2):
            os.unlink(wrong2)
        os.link(src2, wrong2)
        O._state["organized"][pack2] = {
            "ok": True, "src": os.path.basename(pack2), "kind": "tv",
            "category": "tv/日番", "hash": "g" * 40, "ts": 0.0,
            "meta": {"title": "航海王", "tmdb_id": "37854", "kind": "tv"},
            "files": [{"from": os.path.basename(src2), "to": wrong2, "state": "new"}],
            "target": wrong2, "dest": os.path.join(D1, "media", "tv", "日番"),
        }
        O._save_state()
        O._snap_refresh()
        p2 = O.renumber_episodes("航海王.S21B", apply=False)
        p2_item = (p2.get("plan") or [{}])[0]
        target2 = os.path.join(p2_item.get("dir") or "", p2_item.get("to") or "")
        check(bool(p2_item.get("to")), "先算出它想去哪（%r）" % (target2,))
        os.makedirs(os.path.dirname(target2) or ".", exist_ok=True)
        with open(target2, "wb") as fh:
            fh.write(b"NOT A VIDEO")
        r3 = O.renumber_episodes("航海王.S21B", apply=True)
        check(r3.get("ok") is False, "撞名 → 失败（%r）" % (r3.get("error"),))
        with open(target2, "rb") as fh:
            check(fh.read() == b"NOT A VIDEO", "别人的文件没被顶掉")
        check(os.path.exists(wrong2), "旧链接还在（回滚干净）")
        O._snap_refresh()
        check([f["to"] for f in O.get_entry(pack2)["files"]] == [wrong2],
              "记录没被改（回滚干净）")
    finally:
        O._tmdb_season_layout = orig_layout
        O._tmdb_season_range = orig_range

    print()
    if FAILED:
        print("✗ %d 项失败" % len(FAILED))
        for m in FAILED:
            print("   -", m)
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
