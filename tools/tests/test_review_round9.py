# -*- coding: utf-8 -*-
"""第 9 轮：独立代码评审（subagent, 2026-11-26）挑出的 8 个问题，逐个钉住。

评审读完 server.py / resource_ledger.py / resource_sync.py / organizer.py /
index.html 后给出的高价值结论，本文件把它们变成可回归的断言：
  [1] 后台任务表只回收**已结束**的旧任务（跑着的被清掉 → 干完活却报「失败」）
  [2] 首次算 /api/reclaim 也只允许一个人算（以前 N 个请求各扫一遍 45 秒全库）
  [3] paths_changed() 同时作废坏文件清单缓存（清空提示后旧条目又被画回来）
  [4] 删除「一条都没成功」不再回 ok:true（前端会把选中项清掉，用户以为删了）
  [5] check_runs.running 有超时接管（进程被杀 → 那一层永远 409 busy）
  [6] 资源账本里「带文件删种子」不许连累共用同一 info_hash 的其他资源
  [7] L2 的本地资源补录真的能跑（原来 hasattr(organizer, "list_entries") 恒假）
  [8] 前端资源按钮不再把 resource_id 拼进 onclick 的 JS 字符串
  [9] 移动时不许把**别的记录**的库内文件一起搬走（会导致那条记录被判失联）

跑法：python tools/tests/test_review_round9.py
"""

import json
import os
import re
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_r9_")
os.environ.update({
    "STATE_DIR": os.path.join(BASE, "state"),
    "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "JELLYFIN_API_KEY": "",
    "TMDB_API_KEY": "", "FINDER_WARM": "0", "MTEAM_API_KEY": "",
    "FINDER_DISKS": BASE, "MEDIA_ROOT": os.path.join(BASE, "media"),
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)
for _k in ("movies", "tv", "books", "music", "adult", "other"):
    os.makedirs(os.path.join(BASE, "media", _k), exist_ok=True)

import resource_ledger as rl          # noqa: E402
import resource_sync as rs            # noqa: E402
import server as S                    # noqa: E402

OK, FAILED = [], []


def check(cond, msg, extra=""):
    (OK if cond else FAILED).append(msg)
    print(("  \u2713 " if cond else "  \u2717 ") + msg +
          (("  \u2192 " + str(extra)) if extra and not cond else ""))


def read(path):
    with open(os.path.join(TOOLS, path), encoding="utf-8") as f:
        return f.read()


SRV = read("server.py")
HTML = read("index.html")
ORG = read("organizer.py")
RSRC = read("resource_sync.py")
LEDGER = read("resource_ledger.py")


# ---------------------------------------------------------------- [1] 任务表回收
print("[1] 后台任务表只回收已结束的旧任务")
S._JOBS.clear()
def _long(jid):
    time.sleep(0.6)
    S._job_finish(jid, {"ok": True, "deleted": ["x"]}, None)


long_jid = S._job_start("delete", "很长的删除", _long)
with S._JOB_LOCK:
    S._JOBS[long_jid]["at"] = time.time() - S._JOB_KEEP - 60      # 十分钟没进度
other = S._job_start("badfiles", "别的任务", lambda jid: S._job_finish(jid, {"ok": True}, None))
check(S._job_get(long_jid) is not None,
      "还在跑的老任务不会被下一次 _job_start 回收掉",
      "job 表里已经没了")
# 已经结束的旧任务可以回收
done_jid = S._job_start("x", "短任务", lambda jid: S._job_finish(jid, {"ok": True}, None))
time.sleep(0.15)
with S._JOB_LOCK:
    S._JOBS[done_jid]["at"] = time.time() - S._JOB_KEEP - 60
S._job_start("y", "再起一个", lambda jid: S._job_finish(jid, {"ok": True}, None))
check(S._job_get(done_jid) is None, "已结束的旧任务照旧被回收（不会无限堆内存）")
time.sleep(0.7)
j = S._job_get(long_jid)
check(j and j["state"] == "done", "保住的那个任务结果仍然写得进去", j)


# --------------------------------------------------- [2] 首次 reclaim 单飞
print("[2] 首次 /api/reclaim 只有一个线程真算")
calls = {"n": 0}
real_measure = S._reclaim_measure


def fake_measure(*a, **k):
    # 真的 _reclaim_measure 会自己写回缓存，假的也必须写，否则等待方永远等不到
    calls["n"] += 1
    time.sleep(0.4)
    out = {"files": 3, "bytes": 1024, "items": []}
    S._RECLAIM_PREV.update({"at": time.time(), "val": dict(out)})
    return out


S._reclaim_measure = fake_measure
S._RECLAIM_PREV.update({"at": 0.0, "val": None, "busy": False})
try:
    out = []
    ths = [threading.Thread(target=lambda: out.append(S.reclaim_preview()))
           for _ in range(4)]
    t0 = time.time()
    for t in ths:
        t.start()
    for t in ths:
        t.join(20)
    dur = time.time() - t0
finally:
    S._reclaim_measure = real_measure
check(calls["n"] == 1, "4 个并发请求只触发 1 次全库扫描", "%d 次" % calls["n"])
check(len(out) == 4 and all((o or {}).get("files") == 3 for o in out),
      "4 个请求都拿到了同一份结果", out)
check(dur < 10, "等待不算离谱（拿到别人算好的结果就返回）", "%.1fs" % dur)


# ------------------------------------------- [3] 坏文件清单缓存也要作废
print("[3] paths_changed / 清空提示 都作废坏文件清单缓存")
check("_RECLAIM_PREV, _BADFILES" in SRV,
      "paths_changed() 一次清掉两份预览缓存")
S._BADFILES.update({"at": time.time(), "val": {"total": 9, "items": [1]}})
S.paths_changed()
check(S._BADFILES["val"] is None, "写操作之后坏文件清单立刻失效（不会被旧值盖回来）")
check('_BADFILES.update({"at": 0.0, "val": None})' in SRV,
      "/api/badfiles/clear 之后也立刻失效")


# --------------------------------------------- [4] 删除全失败不再报成功
print("[4] 一条都没删掉时不能回 ok:true")
check("_ok = bool(_del) or not _failed" in SRV,
      "delete 路由按「真的删掉了东西」判 ok")
check("200 if _ok else 500" in SRV, "全失败走 5xx（后台任务据此记 error）")
check('项都没删掉（文件被占用或条目已不存在）' in SRV, "全失败有看得懂的话术")


# ------------------------------------------------ [5] check_runs 超时接管
print("[5] 一层检查卡在 running=1 时会自动接管")
tmpdb = os.path.join(BASE, "runs.db")
rt = rl.ResourceLedger(tmpdb)
check(rt.try_start_run("disk") is True, "第一次能开始")
check(rt.try_start_run("disk") is False, "跑着的时候不能重入")
rt.finish_run("disk", 10, summary={"ok": 1})
check(rt.try_start_run("disk") is True, "正常结束后能再开始")
# 模拟「进程被杀」：running=1 但 started_at 很旧
with rt._lock:
    conn = rt._connect()
    try:
        conn.execute("UPDATE check_runs SET running = 1, started_at = ? WHERE layer = 'disk'",
                     (int(time.time()) - rl.RUN_STALE_SEC - 60,))
        conn.commit()
    finally:
        conn.close()
check(rt.try_start_run("disk") is True, "残留的 running=1 会被超时接管（不会永久 409）")
rt.finish_run("disk", 5)
with rt._lock:
    conn = rt._connect()
    try:
        conn.execute("UPDATE check_runs SET running = 1, started_at = ? WHERE layer = 'disk'",
                     (int(time.time()) - 5,))
        conn.commit()
    finally:
        conn.close()
check(rt.try_start_run("disk") is False, "刚跑起来的不会被误抢")


# ------------------------------------- [6] 共用一个 hash 时不许带文件删种
print("[6] 资源账本「带文件删种子」不许连累共用 hash 的其他资源")
class FakeQB:
    def __init__(self):
        self.calls = []

    def delete_hashes(self, hashes, delete_files=False):
        self.calls.append((list(hashes), delete_files))


db2 = os.path.join(BASE, "shared.db")
led2 = rl.ResourceLedger(db2)
H = "c" * 40
led2.upsert_resource({"resource_id": H, "name": "合集 A", "info_hash": H,
                      "save_path": os.path.join(BASE, "pkg", "A")})
led2.upsert_resource({"resource_id": H + "-b", "name": "合集 B", "info_hash": H,
                      "save_path": os.path.join(BASE, "pkg", "B")})
qb = FakeQB()
code, body = rs.resource_act(led2, {"resource_id": H, "op": "delete",
                                    "delete_qb": True, "delete_files": True},
                             qb_client=qb, seedguard_mod=None)
check(code == 409 and body.get("ok") is False, "共用 hash + delete_files → 409 拒绝", (code, body))
check(not qb.calls, "拒绝时一个 qB 删除调用都没发出去", qb.calls)
check("共用" in (body.get("error") or ""), "拒绝原因说得清楚", body.get("error"))
# 只删种子（不带文件）仍然允许
code2, body2 = rs.resource_act(led2, {"resource_id": H, "op": "delete",
                                      "delete_qb": True, "delete_files": False},
                               qb_client=qb, seedguard_mod=None)
check(code2 == 200 and qb.calls, "只删种子（不带文件）仍然放行", (code2, body2))


# ------------------------------------------------- [7] 本地资源补录真能跑
print("[7] L2 能补录 organized.json 里的无种子本地资源")
work = os.path.join(BASE, "localres")
os.makedirs(work, exist_ok=True)
open(os.path.join(work, "movie.mkv"), "wb").write(b"x" * 16)


class FakeOrganizer:
    def _org_items(self):
        return [(os.path.join(BASE, "downloads", "localonly"), {
            "ok": True, "src": os.path.join(BASE, "downloads", "localonly"),
            "target": work, "files": [{"from": "movie.mkv", "to": os.path.join(work, "movie.mkv")}],
            "hash": "", "kind": "movies",
        })]


db3 = os.path.join(BASE, "local.db")
led3 = rl.ResourceLedger(db3)
out3 = rs.scan_disk(led3, FakeOrganizer())
check(out3.get("ok") is True, "scan_disk 正常结束", out3)
check((out3.get("summary") or {}).get("added_local", 0) >= 1,
      "补录有条数（以前恒为 0）", out3.get("summary"))
rows = led3.list_resources(status="all", include_ignored=True).get("items") or []
check(any(str(r.get("resource_id", "")).startswith(rl.make_resource_id("", os.path.join(
    BASE, "downloads", "localonly"))[:10]) for r in rows),
    "补录用的是 path: 形式的本地 id", [r.get("resource_id") for r in rows])
check('getattr(organizer_mod, "_org_items", None)' in RSRC,
      "补录入口用 organizer._org_items()")
check('if organizer_mod is not None and hasattr(organizer_mod, "list_entries")' not in RSRC,
      "不再用根本不存在的 list_entries 当闸门")


# --------------------------------------------- [8] 前端不再拼 onclick 字符串
print("[8] 资源按钮的 resource_id 只走 data-rid")
check("resAct(this.dataset.rid" in HTML, "按钮用 dataset.rid 传 id")
check(not re.search(r"resAct\('\$\{rid\}'", HTML),
      "没有残留 resAct('${rid}', …) 的内联字符串拼法")
check("data-rid=" in HTML, "按钮带 data-rid 属性")


# ------------------------------- [9] 移动不许卷走别的记录的库内文件
print("[9] 移动时跳过别的记录声明的库内文件")
check("_foreign_to" in ORG, "收集了其他记录的库内路径集合")
check("if _sp_abs in _foreign_to:" in ORG, "逐文件跳过别人的库内文件")
check("_foreign_to.add(os.path.abspath(_t2))" in ORG, "集合按绝对路径归一化后比较")


print()
if FAILED:
    print("FAILED %d / %d" % (len(FAILED), len(OK) + len(FAILED)))
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("OK %d 项全部通过" % len(OK))
