#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""刷流引擎的「开关 / 冻结 / 配额 / 免费期 / 死种」五条删除与暂停语义（纯离线）。

为什么单独一个文件：这几条规则**都会删种删文件**，而它们的正确性不能靠「读代码
觉得对」。2026-11-20 长期测试第七轮把每条都写成断言，顺手证明了两件事：

1. 引擎只接管 `tag=brush` 的种 —— 用户在 qB 里自己的 26 个种一个都不会被暂停/删掉。
   万一有人把标签去掉了，引擎就**脱管**（宁可不碰，也不靠「路径像刷流」去猜）。
2. 开关关掉 = 一切删除规则冻结，只暂停「没下完的刷流种」，已完成的继续做种上传。

跑法：python tools/tests/test_brush_engine.py
"""

import os
import sys
import json
import time
import tempfile
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_be_")
os.environ["STATE_DIR"] = TMP

import organizer          # noqa: E402
import brush              # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  → " + str(extra)) if extra and not cond else ""))


class FakeQB:
    """只实现 brush 用到的那几个端点；`?tag=` 由这里模拟 qB 侧的过滤。"""

    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def call(self, path, form=None, retry=True):
        self.calls.append((path, form))
        if path.startswith("/api/v2/torrents/info"):
            if "tag=" in path:
                want = path.split("tag=")[-1].split("&")[0]
                return json.dumps([r for r in self.rows
                                   if want in [t.strip() for t in str(r.get("tags") or "").split(",")]])
            return json.dumps(self.rows)
        return ""

    def pause(self, hashes):
        self.calls.append(("pause", hashes))
        return True

    def resume(self, hashes):
        self.calls.append(("resume", hashes))
        return True

    def delete(self, hashes, delete_files=False):
        self.calls.append(("delete", hashes, delete_files))
        return True


def row(h, name, save, prog, seeding=0, state="downloading", tags="brush",
        size=10 * 1024 ** 3):
    return {"hash": h, "name": name, "save_path": save, "content_path": save + "/" + name,
            "progress": prog, "seeding_time": seeding, "state": state, "tags": tags,
            "size": size, "dlspeed": 0, "upspeed": 0, "uploaded": 0, "ratio": 0,
            "category": "brush"}


def reset(items=None):
    brush._state = {"items": dict(items or {}), "error": "", "last_api": 0,
                    "log": [], "stats": {"added": 0, "deleted": 0}, "idle_why": ""}
    brush._cfg = dict(brush.DEFAULTS)
    brush._cfg.update({"enabled": True, "max_active": 4, "keep_hours": 6})
    brush._LAST_CAND = {"ts": 0, "rows": []}


def item(name, dirp="/data/brush", size=10 * 1024 ** 3, **kw):
    d = {"tid": "1", "name": name, "size": size, "dir": dirp,
         "save_path": dirp + "/" + name, "added": time.time() - 7200, "mode": "normal"}
    d.update(kw)
    return d


def fake_drop(qb, order=None):
    def _drop(h, why):
        if order is not None:
            order.append((h[:5], why))
        qb.delete(h)
        brush._state["items"].pop(h, None)
        return 1
    return _drop


def main():
    brush.STATE_FILE = os.path.join(TMP, "brush.json")

    print("\n[1] 只接管 tag=brush 的种（绝不碰用户自己的下载）")
    brush._qb = FakeQB([row("a" * 40, "刷流种", "/data/brush", 0.5),
                        row("b" * 40, "用户的电影", "/data/downloads/movies", 0.5, tags=""),
                        row("c" * 40, "用户的剧", "/data/downloads/tv", 1.0,
                            state="stalledUP", tags="")])
    alive, ok = brush._qb_brush_map()
    check(ok and set(alive) == {"a" * 40}, "靠 tag=brush 过滤，用户的种一个都不进", sorted(alive))
    check(any("tag=brush" in c[0] for c in brush._qb.calls), "请求里确实带了 tag=brush")
    brush._qb = FakeQB([row("a" * 40, "刷流种", "/data/brush", 0.5, tags="")])
    alive2, _ = brush._qb_brush_map()
    check(alive2 == {}, "标签被去掉的种不再被接管（宁可不碰，也不猜路径）")

    print("\n[2] 开关关掉：只暂停没下完的刷流种，已完成的继续做种")
    reset({"a" * 40: item("刷流种"), "c" * 40: item("已完种")})
    brush._cfg["enabled"] = False
    qb = FakeQB([row("a" * 40, "刷流种", "/data/brush", 0.5),
                 row("c" * 40, "已完种", "/data/brush", 1.0, state="stalledUP")])
    brush._qb = qb
    out = brush._apply_engine_switch()
    paused = [c for c in qb.calls if c[0] == "pause"]
    check(out["paused"] == 1 and paused and paused[0][1] == "a" * 40,
          "只暂停了没下完的那一个", out)
    check(not any(c[0] == "resume" for c in qb.calls), "没有顺手 resume 任何东西")

    print("\n[3] 冻结：到期也不删")
    reset({"a" * 40: item("刷流种")})
    brush._cfg["enabled"] = False
    brush._cfg["keep_hours"] = 1
    qb = FakeQB([row("a" * 40, "刷流种", "/data/brush", 1.0, seeding=10 * 3600,
                     state="stalledUP")])
    brush._qb = qb
    acted = brush.clean()
    check(acted == 0 and not any(c[0] == "delete" for c in qb.calls),
          "做种已超 keep_hours 但开关关着 → 一个都不删", acted)
    check("a" * 40 in brush._state["items"], "记录还在")

    print("\n[4] 开着：到期要删（对照组）")
    reset({"a" * 40: item("刷流种")})
    brush._cfg["keep_hours"] = 1
    qb = FakeQB([row("a" * 40, "刷流种", "/data/brush", 1.0, seeding=10 * 3600,
                     state="stalledUP")])
    brush._qb = qb
    brush._drop = fake_drop(qb)
    check(brush.clean() == 1 and any(c[0] == "delete" for c in qb.calls),
          "开关开着 → 到期删掉")

    print("\n[5] 免费期过了还没下完：立刻停手（再下要全额计费）")
    reset({"b" * 40: item("半截种", free_end=time.time() - 60)})
    qb = FakeQB([row("b" * 40, "半截种", "/data/brush", 0.4)])
    brush._qb = qb
    brush._drop = fake_drop(qb)
    check(brush.clean() == 1, "删")

    print("\n[6] 配额超了：只删已完成的，先删做种最久的")
    reset({"d" * 40: item("完成的A", size=100 * 1024 ** 3),
           "e" * 40: item("完成的B", size=100 * 1024 ** 3),
           "f" * 40: item("还在下", size=100 * 1024 ** 3)})
    brush._cfg["keep_hours"] = 999
    qb = FakeQB([row("d" * 40, "完成的A", "/data/brush", 1.0, seeding=100,
                     state="stalledUP", size=100 * 1024 ** 3),
                 row("e" * 40, "完成的B", "/data/brush", 1.0, seeding=900,
                     state="stalledUP", size=100 * 1024 ** 3),
                 row("f" * 40, "还在下", "/data/brush", 0.3, size=100 * 1024 ** 3)])
    brush._qb = qb
    order = []
    brush._drop = fake_drop(qb, order)
    brush._disk_state = lambda progress=None: [
        {"id": "d1", "root": "/data", "dir": "/data/brush",
         "free": 1000 * 1024 ** 3, "quota": 100 * 1024 ** 3, "used": 300 * 1024 ** 3}]
    brush.clean()
    check([o[0] for o in order] == ["eeeee", "ddddd"],
          "先删做种最久的 e、再删 d；正在下的 f 不碰", order)
    check("f" * 40 in brush._state["items"], "还在下的记录保留")

    print("\n[7] 死种：0 进度 + 无源 + 过宽限才删")
    now = time.time()
    base = {"added": now - 8 * 3600, "dl_mbps": 0, "dl_peak": 0}
    check(brush._is_dead(dict(base), {"progress": 0.0, "availability": 0.0,
                                      "state": "stalledDL"}, now),
          "8 小时 0 进度 0 可用 → 死种")
    check(not brush._is_dead(dict(base), {"progress": 0.0, "availability": 2.0,
                                          "state": "stalledDL"}, now),
          "有可用性（有源）→ 不算死种")
    just = dict(base)
    just["added"] = now - 600
    check(not brush._is_dead(just, {"progress": 0.0, "availability": 0.0,
                                    "state": "stalledDL"}, now),
          "刚加 10 分钟 → 还在宽限期")

    print("\n[8] 优胜劣汰：高产保护 + 低产换血 + 抢占式让位")
    # 8a. 满 keep_hours 但仍在高速上传（>= 200KB/s）→ 延期保护不删
    reset({"g" * 40: item("高产神种", size=50 * 1024 ** 3)})
    brush._cfg["keep_hours"] = 24
    hot_row = row("g" * 40, "高产神种", "/data/brush", 1.0, seeding=26 * 3600,
                  state="uploading", size=50 * 1024 ** 3)
    hot_row["upspeed"] = 500 * 1024
    qb = FakeQB([hot_row])
    brush._qb = qb
    brush._drop = fake_drop(qb)
    brush._disk_state = lambda progress=None: [
        {"id": "d1", "root": "/data", "dir": "/data/brush",
         "free": 1000 * 1024 ** 3, "quota": 500 * 1024 ** 3, "used": 50 * 1024 ** 3}]
    check(brush.clean() == 0, "满 24h 但 500KB/s 高速上传 → 保护不删")

    # 8b. 低产种（做种 >= 2h 且连续 30 分钟 < 50KB/s）→ 低产换血
    it_low = {"low_up_since": now - 2000}
    check(brush._is_low_yield_stale(it_low, {"progress": 1.0, "seeding_time": 3 * 3600,
                                             "upspeed": 5 * 1024, "state": "stalledUP"}, now),
          "做种 3h 且持续 30min 低速 → 低产换血")
    check(not brush._is_low_yield_stale(dict(it_low), {"progress": 1.0, "seeding_time": 3 * 3600,
                                                       "upspeed": 300 * 1024, "state": "uploading"}, now),
          "高速上传 300KB/s → 绝不误判低产")

    # 8c. 配额满时抢占式换血：只踢低速老种，绝不踢高速种
    reset({"h" * 40: item("高速种", size=80 * 1024 ** 3),
           "l" * 40: item("低速种", size=80 * 1024 ** 3)})
    r_hi = row("h" * 40, "高速种", "/data/brush", 1.0, seeding=5000, state="uploading", size=80 * 1024 ** 3)
    r_hi["upspeed"] = 800 * 1024
    r_lo = row("l" * 40, "低速种", "/data/brush", 1.0, seeding=5000, state="stalledUP", size=80 * 1024 ** 3)
    r_lo["upspeed"] = 10 * 1024
    qb = FakeQB([r_hi, r_lo])
    brush._qb = qb
    p_order = []
    brush._drop = fake_drop(qb, p_order)
    brush._disk_state = lambda progress=None: [
        {"id": "d1", "root": "/data", "dir": "/data/brush",
         "free": 500 * 1024 ** 3, "quota": 160 * 1024 ** 3, "used": 160 * 1024 ** 3}]
    ok_pre = brush._preempt_for_candidate(60 * 1024 ** 3)
    check(ok_pre and [o[0] for o in p_order] == ["lllll"],
          "配额满时仅淘汰低速种 l、保留高速种 h", p_order)

    print("\n[9] 用户下载优先：topPrio 置顶 + 刷流下载限 1 MB/s + 暂缓拉新 + 下完恢复")
    reset({"b" * 40: item("刷流下载中", size=50 * 1024 ** 3),
           "s" * 40: item("刷流做种中", size=50 * 1024 ** 3)})
    brush._cfg["dl_yield_enabled"] = True
    brush._cfg["dl_yield_mbps"] = 1.0
    brush._cfg["dl_limit_mbps"] = 0
    brush._DL_YIELD["throttled"].clear()
    brush._DL_YIELD["top_priod"].clear()
    brush._DL_YIELD["mode"] = "idle"

    u_dl = {"hash": "u" * 40, "name": "用户电影", "tags": "finder",
            "progress": 0.25, "state": "downloading", "dl_limit": 0}
    b_dl = {"hash": "b" * 40, "name": "刷流下载中", "tags": "brush",
            "progress": 0.4, "state": "downloading", "dl_limit": 0}
    b_up = {"hash": "s" * 40, "name": "刷流做种中", "tags": "brush",
            "progress": 1.0, "state": "uploading", "dl_limit": 0}

    calls = []
    class YieldQB:
        def __init__(self, rows):
            self.rows = rows
        def torrents(self, tag=None):
            return list(self.rows)
        def call(self, path, data=None):
            calls.append((path, dict(data or {})))
            if path == "/api/v2/torrents/setDownloadLimit":
                hs = set((data or {}).get("hashes", "").split("|"))
                lim = int((data or {}).get("limit", "0"))
                for r in self.rows:
                    if r["hash"] in hs:
                        r["dl_limit"] = lim
            return ""

    yqb = YieldQB([u_dl, b_dl, b_up])
    brush._qb = yqb
    brush._dl_yield_tick()
    check(brush._dl_yield_active(), "检测到用户影片下载 → 进入下行避让模式")
    check(("u" * 40) in brush._DL_YIELD["top_priod"] and
          any(c[0] == "/api/v2/torrents/topPrio" and "u" * 40 in c[1].get("hashes", "") for c in calls),
          "用户下载任务已调用 topPrio 置顶", calls)
    check(b_dl["dl_limit"] == 1024 * 1024, "正在下载的刷流种被压到 1 MB/s", b_dl["dl_limit"])
    check(b_up["dl_limit"] == 0, "正在做种的刷流种不受任何影响", b_up["dl_limit"])
    check(brush._auto_fill() == 0 and "避让" in brush._state.get("idle_why", ""),
          "避让期间 _auto_fill 暂缓抢新刷流种", brush._state.get("idle_why"))

    # 用户影片下完 → 自动恢复刷流下载原限速（0 = 不限速）
    u_dl["progress"] = 1.0
    u_dl["state"] = "uploading"
    brush._dl_yield_tick()
    check(not brush._dl_yield_active(), "用户影片下完 → 自动退出避让模式")
    check(b_dl["dl_limit"] == 0, "刷流种自动恢复原限速（0 不限速）", b_dl["dl_limit"])

    # ---- 9. 「刷流并入库」模式：下完即按分区同盘转正入库，不删已完成种；免费过期未下完仍止损 ----
    print("\n== 9. 刷流并入库模式（archive）==")
    r_bad = brush.set_config({"brush_mode": "unknown_mode"})
    check(brush._cfg["brush_mode"] == "recycle", "非法 brush_mode 被拦截，保持 recycle", r_bad)
    brush.set_config({"brush_mode": "archive", "enabled": True})
    check(brush._is_archive_mode(), "切换 brush_mode=archive 成功")

    # 分类自动推导
    check(brush._resolve_archive_cat({"cat_path": "movies", "name": "Test.2025.2160p"}) == "movies",
          "有 cat_path=movies 时直接命中 movies")
    check(brush._resolve_archive_cat({"name": "Some.Show.S01E01.1080p", "mode": "normal"}) == "tv",
          "无 cat_path 的剧集名自动归入 tv")
    adult_cat = brush._resolve_archive_cat({"mode": "adult", "name": "ABC-123 成人测试"})
    check(adult_cat == "adult" or adult_cat.startswith("adult/"), "成人区自动归入 adult 分类", adult_cat)

    # 构造一个独立磁盘 + 刷流并入库 mock qB
    arc_disk = os.path.join(TMP, "arc_disk")
    arc_brush = os.path.join(arc_disk, "brush")
    os.makedirs(arc_brush, exist_ok=True)
    orig_disks = list(organizer.DISKS)
    organizer.DISKS = [{"id": "d1", "root": arc_disk, "label": "D1"}]
    h_done = "a" * 40
    h_exp = "b" * 40
    arc_rows = {
        h_done: {
            "hash": h_done, "name": "Archive.Movie.2025.2160p", "tags": "brush",
            "progress": 1.0, "seeding_time": 999999, "upspeed": 0, "dlspeed": 0,
            "size": 20 * 1024 ** 3, "save_path": arc_brush, "content_path": arc_brush + "/Archive.Movie.2025.2160p",
        },
        h_exp: {
            "hash": h_exp, "name": "Expired.Unfinished.2025.1080p", "tags": "brush",
            "progress": 0.25, "seeding_time": 0, "upspeed": 0, "dlspeed": 1000,
            "size": 10 * 1024 ** 3, "save_path": arc_brush, "content_path": arc_brush + "/Expired.Unfinished.2025.1080p",
        },
    }
    arc_deleted = []

    class ArchiveQB:
        def ensure_category(self, cat, disk_id):
            return True

        def delete(self, hx, delete_files=True):
            arc_deleted.append(hx)
            arc_rows.pop(hx, None)
            return True

        def delete_hashes(self, hs, delete_files=True):
            for hx in hs:
                arc_deleted.append(hx)
                arc_rows.pop(hx, None)
            return True

        def call(self, path, data=None):
            if path.startswith("/api/v2/torrents/info"):
                if "tag=brush" in path:
                    return json.dumps([r for r in arc_rows.values() if "brush" in (r.get("tags") or "")])
                if "hashes=" in path:
                    qs = path.split("hashes=", 1)[1].split("&", 1)[0].split("|")
                    return json.dumps([arc_rows[x] for x in qs if x in arc_rows])
                return json.dumps(list(arc_rows.values()))
            if path == "/api/v2/torrents/setCategory":
                hx = (data or {}).get("hashes", "")
                if hx in arc_rows:
                    arc_rows[hx]["category"] = (data or {}).get("category", "")
                return ""
            if path == "/api/v2/torrents/setLocation":
                hx = (data or {}).get("hashes", "")
                if hx in arc_rows:
                    arc_rows[hx]["save_path"] = (data or {}).get("location", "")
                return ""
            if path == "/api/v2/torrents/removeTags":
                hx = (data or {}).get("hashes", "")
                if hx in arc_rows:
                    arc_rows[hx]["tags"] = ""
                return ""
            return ""

    arc_qb = ArchiveQB()
    brush._qb = arc_qb
    brush._drop = fake_drop(arc_qb)
    brush._keeps.clear()
    brush._state["items"] = {
        h_done: {"hash": h_done, "name": "Archive.Movie.2025.2160p", "size": 20 * 1024 ** 3,
                 "dir": arc_brush, "save_path": arc_brush, "added": time.time() - 999999,
                 "free_end": None, "mode": "normal", "cat_path": "movies", "cat_key": "movies"},
        h_exp: {"hash": h_exp, "name": "Expired.Unfinished.2025.1080p", "size": 10 * 1024 ** 3,
                "dir": arc_brush, "save_path": arc_brush, "added": time.time() - 7200,
                "free_end": time.time() - 60, "mode": "normal", "cat_path": "movies", "cat_key": "movies"},
    }
    try:
        brush.clean()
        check(h_done not in arc_deleted, "刷流并入库模式：已完成且超保种时长的种子绝不被删除", arc_deleted)
        check(h_done not in brush._state["items"], "已完成种子已自动从刷流列表移出")
        kp = brush._keeps.get(h_done) or {}
        check(kp.get("state") == "ingesting" and kp.get("cat") == "movies" and kp.get("auto_archive") is True,
              "已完成种子已自动转正入库队列（state=ingesting, cat=movies, auto_archive=True）", kp)
        check(h_exp in arc_deleted, "免费期已过仍未下完的种子照常止损删除", arc_deleted)
        check(brush._preempt_for_candidate(1024 ** 3) is False,
              "刷流并入库模式下 _preempt_for_candidate 绝不抢占淘汰已完成种子")
    finally:
        organizer.DISKS = orig_disks
        brush.set_config({"brush_mode": "recycle", "enabled": False})

    # ---- 10. 上传稳态优化（模块 A/B/C/D） ----
    print("\n== 10. 上传稳态优化（补汇报 / 保上传让路 / 防红海换血 / qB 参数体检）==")
    # 模块 A：90s 单次安全补汇报
    reann_calls = []

    class ReannQB:
        def call(self, path, data=None):
            if path == "/api/v2/torrents/reannounce":
                reann_calls.append(dict(data or {}))
            return ""

    now_t = time.time()
    h_new = "c" * 40
    h_old = "d" * 40
    brush._qb = ReannQB()
    brush._cfg["auto_reannounce"] = True
    brush._state["items"] = {
        h_new: {"hash": h_new, "name": "New.Hot.2026", "added": now_t - 120},
        h_old: {"hash": h_old, "name": "Old.Seed.2026", "added": now_t - 900},
    }
    alive_ra = {
        h_new: {"hash": h_new, "progress": 0.1, "state": "downloading", "num_seeds": 1, "num_leechs": 0, "dlspeed": 0, "upspeed": 0},
        h_old: {"hash": h_old, "progress": 0.1, "state": "downloading", "num_seeds": 0, "num_leechs": 0, "dlspeed": 0, "upspeed": 0},
    }
    check(brush._reannounce_tick(alive_ra, now=now_t) == 1 and len(reann_calls) == 1 and reann_calls[0].get("hashes") == h_new,
          "模块 A：新种 120s 少 Peer 自动触发 1 次补汇报，老种不打扰", reann_calls)
    check(brush._reannounce_tick(alive_ra, now=now_t + 60) == 0 and len(reann_calls) == 1,
          "模块 A：同一颗种终身最多补汇报 1 次（绝不重复触发）", reann_calls)

    # 模块 B：保上传下行自适应让路
    up_dl_rows = [
        {"hash": "e" * 40, "tags": "brush", "progress": 1.0, "state": "uploading", "upspeed": 4 * 1024 * 1024, "dl_limit": 0},
        {"hash": "f" * 40, "tags": "brush", "progress": 0.3, "state": "downloading", "upspeed": 0, "dl_limit": 0},
    ]

    class UpProtQB:
        def call(self, path, data=None):
            if path == "/api/v2/torrents/info":
                return json.dumps(up_dl_rows)
            if path == "/api/v2/torrents/setDownloadLimit":
                hs = set((data or {}).get("hashes", "").split("|"))
                lim = int((data or {}).get("limit", "0"))
                for r in up_dl_rows:
                    if r["hash"] in hs:
                        r["dl_limit"] = lim
            return ""

    brush._qb = UpProtQB()
    brush._cfg["up_protect_dl"] = True
    brush._cfg["upload_cap_mbps"] = 40
    brush._cfg["dl_limit_mbps"] = 0
    brush._DL_YIELD["mode"] = "idle"
    brush._UP_PROTECT_DL["throttled"].clear()
    brush._UP_PROTECT_DL["low_streak"] = 0
    brush._up_protect_dl_tick()
    check(brush._UP_PROTECT_DL["mode"] == "protecting" and up_dl_rows[1]["dl_limit"] > 0,
          "模块 B：高上传时自动给刷流下载施加温和下行软限速", (brush._UP_PROTECT_DL["mode"], up_dl_rows[1]["dl_limit"]))
    up_dl_rows[0]["upspeed"] = 100 * 1024
    brush._up_protect_dl_tick()
    brush._up_protect_dl_tick()
    check(brush._UP_PROTECT_DL["mode"] == "idle" and up_dl_rows[1]["dl_limit"] == 0,
          "模块 B：上传回落连续 2 轮后自动恢复全速下载", (brush._UP_PROTECT_DL["mode"], up_dl_rows[1]["dl_limit"]))

    # 模块 C：无 Peer 快速换血 + 下载期红海止损
    brush._cfg["fast_evict_stale"] = True
    it_np = {"added": now_t - 4000}
    info_np = {"progress": 1.0, "seeding_time": 3000, "upspeed": 0, "num_complete": 10, "num_incomplete": 0, "state": "stalledUP"}
    check(not brush._is_low_yield_stale(it_np, info_np, now_t), "模块 C：无 Peer 首次观察记录计时不立刻删")
    check(brush._is_low_yield_stale(it_np, info_np, now_t + 610), "模块 C：做种 50min 且无 Peer 持续 10min 提前换血")
    it_red = {"added": now_t - 3600}
    info_red = {"progress": 0.3, "seeding_time": 0, "upspeed": 1024, "num_complete": 40, "num_incomplete": 5, "state": "downloading"}
    check(not brush._is_low_yield_stale(it_red, info_red, now_t), "模块 C：下载期红海首次观察开始计时")
    check(brush._is_low_yield_stale(it_red, info_red, now_t + 910), "模块 C：下载中变红海持续 15min 提前止损让槽")

    # 模块 D：qB 家宽参数体检与一键优化
    mock_prefs = {
        "upload_choking_algorithm": 0,
        "upload_slots_behavior": 1,
        "max_uploads": 0,
        "max_uploads_per_torrent": 50,
        "max_connec": 2000,
        "max_connec_per_torrent": 200,
        "async_io_threads": 2,
    }

    class TuneQB:
        def call(self, path, data=None):
            if path == "/api/v2/app/preferences":
                return json.dumps(mock_prefs)
            if path == "/api/v2/app/setPreferences":
                patch = json.loads((data or {}).get("json") or "{}")
                mock_prefs.update(patch)
            return ""

    brush._qb = TuneQB()
    rep0 = brush.qb_tune_inspect()
    check(rep0.get("ok") and rep0.get("need_tune") == 7, "模块 D：体检准确识别全部 7 项非最优家宽参数", rep0)
    app_r = brush.qb_tune_apply()
    check(app_r.get("ok") and app_r.get("applied") == 7 and app_r.get("report", {}).get("need_tune") == 0,
          "模块 D：一键优化后全部 7 项参数达标（need_tune=0）", app_r)

    # 模块 E：v2.7.0 刷时魔目标（冷门免费老种打分 + A值单GB效率排序）
    ba_cold, bpg_cold = brush._calc_bonus_metrics(20.0, 60.0, 3)
    ba_hot, bpg_hot = brush._calc_bonus_metrics(20.0, 1.0, 80)
    check(bpg_cold > bpg_hot * 3, "模块 E：60天3人冷门老种单GB时魔显著高于1天80人热门种", (bpg_cold, bpg_hot))
    old_goal = brush._cfg.get("recycle_goal")
    try:
        brush._cfg["brush_mode"] = "recycle"
        brush._cfg["recycle_goal"] = "bonus"
        brush._cfg["bonus_min_seeders"] = 10
        brush._cfg["bonus_max_seeders"] = 50
        brush._cfg["bonus_min_age_days"] = 7
        brush._cfg["size_min_gb"] = 5
        brush._cfg["size_max_gb"] = 100
        from datetime import datetime, timezone, timedelta
        ts_now = datetime(2026, 12, 22, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        lone_free_row = {
            "id": "888000",
            "name": "Lone.Slow.Seed.2025.1080p",
            "size": 20 * 1024 ** 3,
            "createdDate": "2026-10-01 00:00:00",
            "_mode": "normal",
            "status": {"seeders": 4, "leechers": 0, "discount": "FREE", "discountEndTime": None},
        }
        check(brush._score(lone_free_row, ts_now) is None,
              "模块 E：专刷时魔模式自动过滤 <10 人的孤种/慢种")
        old_free_row = {
            "id": "888001",
            "name": "Sweet.Old.Bonus.Seed.2025.1080p",
            "size": 20 * 1024 ** 3,
            "createdDate": "2026-10-01 00:00:00",
            "_mode": "normal",
            "status": {"seeders": 15, "leechers": 0, "discount": "FREE", "discountEndTime": None},
        }
        scored_b = brush._score(old_free_row, ts_now)
        check(scored_b is not None and scored_b.get("bonus_per_gb", 0) > 0.9 and scored_b.get("score", 0) >= 1.0,
              "模块 E：专刷时魔模式接受 10~50 人 0 下载者老种并给出高分", scored_b)
    finally:
        brush._cfg["recycle_goal"] = old_goal or "balanced"

    print("\n" + ("全部通过（通过 %d，失败 0）" % len(PASSED) if not FAILED
                  else "失败 %d 项（通过 %d）" % (len(FAILED), len(PASSED))))
    for m in FAILED:
        print("   ✗ " + m)
    shutil.rmtree(TMP, ignore_errors=True)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
