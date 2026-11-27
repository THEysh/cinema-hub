# -*- coding: utf-8 -*-
"""A1 测试：L3 做种健康度「三源取证」（docs/PROBE-MTEAM-SEEDING.md）。

站方 API key 查不到「我的做种」，所以判据只能从客户端侧证据推：
  ① 本地状态 ② 汇报活动 ③ 上传增量 ④ 种群
这里把 `_seed_evidence()` 的每条判据和 `check_pt()` 的落库行为都钉住，
重点是**证据不足不能报 healthy**（宁可 unknown）。

跑法：python tools/tests/test_seed_evidence.py
"""
import json
import os
import sqlite3
import sys
import tempfile
import time

TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import resource_ledger as rl          # noqa: E402
import resource_sync as rs            # noqa: E402

OK, BAD = [], []


def check(cond, msg, extra=""):
    (OK if cond else BAD).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  → " + str(extra)) if extra and not cond else ""))


NOW = 1795637585


def tor(**kw):
    base = {"hash": "h1", "progress": 1.0, "state": "stalledUP",
            "uploaded": 1000, "last_activity": NOW - 60,
            "num_complete": 10, "num_incomplete": 0}
    base.update(kw)
    return base


def prev(**kw):
    base = {"seed_checked_at": NOW - 3600, "seed_uploaded": 1000,
            "seed_change_at": NOW - 3600}
    base.update(kw)
    return base


def ev(t, p, tracker_ok=True, msg="", now=NOW):
    return rs._seed_evidence(t, p, tracker_ok, msg, now)


def main():
    print("[1] ① 本地状态：不在 qB / 没下完 / 暂停")
    st, why, _f = ev(None, prev())
    check(st == "not_seeding", "不在 qB 中 → not_seeding", st)
    st, why, _f = ev(tor(progress=0.5), prev())
    check(st == "not_seeding" and "未下载完整" in why, "没下完 → not_seeding", why)
    st, why, _f = ev(tor(state="pausedUP"), prev())
    check(st == "not_seeding", "暂停 → not_seeding", why)
    st, _w, _f = ev(tor(state="uploading"), prev(seed_uploaded=900))
    check(st == "healthy", "uploading 属做种态", st)

    print("[2] ② 汇报活动：tracker 报错 / 太久没活动")
    st, why, _f = ev(tor(), prev(), tracker_ok=False, msg="Invalid credential")
    check(st == "no_report" and "tracker" in why, "tracker 报错 → no_report", why)
    st, why, _f = ev(tor(last_activity=NOW - 8 * 3600), prev())
    check(st == "idle" and "最后活动" in why,
          "空闲做种 8 小时没有数据流动 → idle（last_activity 不代表汇报）", why)

    print("[3] ③ 首轮没有可比增量 → unknown（绝不报 healthy）")
    st, why, f = ev(tor(), None)
    check(st == "unknown", "首轮 → unknown", st)
    check(f.get("seed_change_at") == NOW, "首轮把 change_at 设成现在，便于下轮起算", f)
    st, _w, _f = ev(tor(), prev(seed_checked_at=0))
    check(st == "unknown", "上一轮没有检查时间 → unknown", st)

    print("[4] ③ 上传有增量 → healthy")
    st, why, f = ev(tor(uploaded=5000), prev(seed_uploaded=1000))
    check(st == "healthy" and "增长" in why, "增量 > 0 → healthy", why)
    check(f.get("seed_delta_bytes") == 4000, "增量算对了", f.get("seed_delta_bytes"))
    check(f.get("seed_change_at") == NOW, "有增量就刷新 change_at", f.get("seed_change_at"))

    print("[5] ③ 零增量但没人排队 → healthy（不是异常）")
    st, why, f = ev(tor(num_incomplete=0), prev())
    check(st == "idle" and "无人在排队" in why, "无人排队 → idle（不是 healthy）", why)
    check(f.get("seed_delta_bytes") == 0, "增量为 0 如实落库")

    print("[6] ③ 有人在排队 + 零增量：短时间 unknown，久了 no_upload")
    st, why, f = ev(tor(num_incomplete=3), prev(seed_change_at=NOW - 3600))
    check(st == "unknown", "1 小时无增长 → 观察中 unknown", st)
    check(f.get("seed_change_at") == NOW - 3600, "change_at 保持不变（不刷新）", f.get("seed_change_at"))
    st, why, f = ev(tor(num_incomplete=3), prev(seed_change_at=NOW - 30 * 3600))
    check(st == "no_upload" and "排队" in why, "30 小时无增长 → no_upload", why)

    print("[7] last_activity 再旧也不改判定（实盘 30 条误报就是这条来的）")
    st, _w, _f = rs._seed_evidence(tor(last_activity=NOW - 30 * 86400), prev(),
                                   True, "", NOW)
    check(st == "idle", "30 天没数据流动、但 tracker 正常 → 仍然是 idle", st)

    print("[8] check_pt 集成：一次拉全量 + 落库 seed_* 列")
    tmp = tempfile.mkdtemp(prefix="mpj_seed_")
    db = os.path.join(tmp, "resources.db")
    led = rl.ResourceLedger(db)
    h_ok = "a" * 40
    h_bad = "b" * 40
    led.upsert_resource({"resource_id": rl.make_resource_id(h_ok, ""), "info_hash": h_ok,
                         "name": "健康种", "site": "mteam", "qb_exists": 1})
    led.upsert_resource({"resource_id": rl.make_resource_id(h_bad, ""), "info_hash": h_bad,
                         "name": "tracker 坏的种", "site": "mteam", "qb_exists": 1})
    # 先造一轮历史，才能有增量可比
    for h in (h_ok, h_bad):
        led.patch_resource(rl.make_resource_id(h, ""),
                           {"seed_checked_at": int(time.time()) - 3600,
                            "seed_uploaded": 100, "seed_change_at": int(time.time()) - 3600})

    class Q:
        def call(self, path, data=None):
            if path == "/api/v2/torrents/info":
                return json.dumps([
                    {"hash": h_ok, "progress": 1.0, "state": "stalledUP",
                     "uploaded": 900, "last_activity": int(time.time()) - 30,
                     "num_complete": 5, "num_incomplete": 0},
                    {"hash": h_bad, "progress": 1.0, "state": "stalledUP",
                     "uploaded": 100, "last_activity": int(time.time()) - 30,
                     "num_complete": 5, "num_incomplete": 0},
                ])
            if path.startswith("/api/v2/torrents/trackers?hash="):
                h = path.split("=", 1)[1]
                if h == h_bad:
                    return json.dumps([{"url": "https://tracker.m-team.cc/x", "status": 4,
                                        "msg": "Invalid credential"}])
                return json.dumps([{"url": "https://tracker.m-team.cc/x", "status": 2, "msg": "Working"}])
            return "[]"

    res = rs.check_pt(led, Q())
    check(res.get("ok") is True, "check_pt 跑通", res)
    check(res.get("summary", {}).get("checked") == 2, "两条都检查了", res.get("summary"))
    a = led.get_resource(rl.make_resource_id(h_ok, ""))
    b = led.get_resource(rl.make_resource_id(h_bad, ""))
    check(a.get("seed_state") == "healthy", "有增量的那条 → healthy", a.get("seed_state"))
    check(a.get("seed_delta_bytes") == 800, "增量 = 900-100 = 800", a.get("seed_delta_bytes"))
    check(a.get("pt_seeding_ok") == 1, "healthy 与 pt_seeding_ok 一致")
    check(b.get("seed_state") == "no_report", "tracker 报错的那条 → no_report", b.get("seed_state"))
    check(b.get("pt_seeding_ok") == 0, "no_report 不算做种成功")
    check("tracker" in str(b.get("pt_check_msg")).lower()
          and ("凭据" in str(b.get("pt_check_msg")) or "Invalid" in str(b.get("pt_check_msg"))),
          "原因带上了 tracker 的说明：%s" % b.get("pt_check_msg"))

    print("[8b] 证据不足不能冤枉成「做种异常」（实盘一次多报 6 条就是这么来的）")
    h_u = "c" * 40
    led_u = rl.ResourceLedger(os.path.join(tmp, "resources_u.db"))
    led_u.upsert_resource({"resource_id": rl.make_resource_id(h_u, ""), "info_hash": h_u,
                           "name": "还没观察够的种", "site": "mteam", "qb_exists": 1})

    class Q3:
        def call(self, path, data=None):
            if path == "/api/v2/torrents/info":
                return json.dumps([{"hash": h_u, "progress": 1.0, "state": "stalledUP",
                                    "uploaded": 500, "num_complete": 3, "num_incomplete": 0}])
            if path.startswith("/api/v2/torrents/trackers?hash="):
                return json.dumps([{"url": "https://tracker.m-team.cc/x", "status": 2,
                                    "msg": "Working"}])
            return "[]"

    rs.check_pt(led_u, qb_client=Q3())          # 首轮 → unknown
    row_u = led_u.get_resource(rl.make_resource_id(h_u, ""))
    check(row_u.get("seed_state") == "unknown", "首轮判 unknown", row_u.get("seed_state"))
    check(row_u.get("pt_seeding_ok") == -1, "unknown 落库 -1（不下结论）", row_u.get("pt_seeding_ok"))
    st_u, why_u = rl.compute_status(row_u)
    check(st_u != rl.STATUS_SEEDING_ERROR, "unknown 不进 seeding_error", st_u)
    check("尚未证实" in why_u, "原因里说明是观察中", why_u)

    print("[9] 二次运行：uploaded 涨了就该从 unknown/no_upload 变 healthy")
    class Q2(Q):
        def call(self, path, data=None):
            if path == "/api/v2/torrents/info":
                return json.dumps([{"hash": h_bad, "progress": 1.0, "state": "uploading",
                                    "uploaded": 700, "last_activity": int(time.time()) - 10,
                                    "num_complete": 5, "num_incomplete": 2}])
            if path.startswith("/api/v2/torrents/trackers?hash="):
                # 这一轮 tracker 恢复正常，才能测「增量 → healthy」
                return json.dumps([{"url": "https://tracker.m-team.cc/x", "status": 2,
                                    "msg": "Working"}])
            return Q.call(self, path, data)
    led.patch_resource(rl.make_resource_id(h_bad, ""), {"tracker_status": "ok", "tracker_msg": "Working"})
    rs.check_pt(led, Q2())
    b2 = led.get_resource(rl.make_resource_id(h_bad, ""))
    check(b2.get("seed_state") == "healthy", "有增长 → healthy", b2.get("seed_state"))
    a2 = led.get_resource(rl.make_resource_id(h_ok, ""))
    check(a2.get("seed_state") == "not_seeding", "不在 qB 的那条 → not_seeding", a2.get("seed_state"))

    print("[10] 老库自动补列（CREATE TABLE IF NOT EXISTS 不会给老表加列）")
    old_db = os.path.join(tmp, "old.db")
    legacy_sql = "\n".join(
        ln for ln in rl._SCHEMA_SQL.splitlines()
        if not any(ln.strip().startswith(c) for c in
                   ("seed_state", "seed_checked_at", "seed_uploaded", "seed_last_activity",
                    "seed_num_complete", "seed_num_incomplete", "seed_delta_bytes",
                    "seed_change_at")))
    con = sqlite3.connect(old_db)
    con.executescript(legacy_sql)          # 老版本建的库：没有 seed_* 列
    con.execute("INSERT INTO resources (resource_id, name, site) VALUES ('x', 'old', 'mteam')")
    con.commit()
    con.close()
    led2 = rl.ResourceLedger(old_db)
    cols = {r[1] for r in sqlite3.connect(old_db).execute("PRAGMA table_info(resources)")}
    check("seed_state" in cols and "seed_change_at" in cols, "老库补上了 seed_* 列", sorted(cols)[:5])
    check(led2.get_resource("x") is not None, "老数据还在")

    print("[11] 前端把取证结果画出来（不能只在库里躺着）")
    with open(os.path.join(TOOLS_DIR, "index.html"), encoding="utf-8") as _fh:
        html = _fh.read()
    check("SEED_META" in html, "前端有做种状态元数据")
    for k in ("healthy", "idle", "no_report", "no_upload", "not_seeding", "unknown"):
        check(("  %s:" % k) in html or ("%s: {" % k) in html, "SEED_META 覆盖 %s" % k)
    check("做种：${SEED_META[it.seed_state].label}" in html, "行上渲染做种徽章")
    check("做种取证：${_resEsc(it.pt_check_msg)}" in html, "行上显示取证原因")
    check('id="resSeedPills"' in html, "有第二行做种筛选")
    check("function resSetSeed(" in html, "点一下只看某一类做种状态")
    check("params.seed = resState.seed" in html, "请求带上 seed 参数")
    check('"/api/resources"' in html or "api/resources?" in html, "前端仍走资源账本接口")

    print()
    if BAD:
        print("FAILED %d / %d" % (len(BAD), len(OK) + len(BAD)))
        for b in BAD:
            print("   -", b)
        return 1
    print("OK %d 项全部通过" % len(OK))
    return 0


if __name__ == "__main__":
    sys.exit(main())
