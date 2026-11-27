# -*- coding: utf-8 -*-
"""删除/移动改成后台任务（2026-11-26「连接不上服务器」根因）。

现场：用户点删除/移动，前端报「连不上服务（网络断了，或反代 / 容器没起来）」。
实测不是网络问题 —— 这块盘（Docker Desktop 的 9P 挂载）上
    os.remove 49.7ms、os.link 28.7ms
合集包三千多个文件 → 删除约 3 分钟、移动两三分钟。这种操作放在 HTTP 请求里，
浏览器等到 60 秒以上必然断；用户再点一次就发第二遍，看起来像卡死。

改成「立刻回 job id + 后台线程干活 + 前端轮询进度」，本文件钉住这套机制的契约：
  [1] _job_start 立刻返回 id，任务在后台跑完 → state=done，result 完整
  [2] 任务抛异常 → state=error，error 里有人看得懂的话术，不会静默消失
  [3] _job_note 只在 running 时改 msg（跑完的结论不能被进度盖掉）
  [4] _JobResponder：同一个实现体在后台线程里跑时，_json/_err 变成写任务记录
      （ok=False 或 code>=400 → error；否则 → done+result）
  [5] 老任务会被清掉（_JOB_KEEP），不会无限堆内存
  [6] 静态契约：两条路由都支持 async、实现体只有一份、/api/tasks 不跟 /api/jobs 撞名
  [7] 静态契约：前端 waitTask 真的轮询 /api/tasks，且删除/移动都带 async:true

跑法：python tools/tests/test_async_tasks.py
"""

import os
import re
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_tasks_")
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

import server as S             # noqa: E402

OK, FAILED = [], []


def check(cond, msg, extra=""):
    (OK if cond else FAILED).append(msg)
    print(("  \u2713 " if cond else "  \u2717 ") + msg +
          (("  \u2192 " + str(extra)) if extra and not cond else ""))


def wait_state(jid, want=("done", "error"), timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = S._job_get(jid)
        if j and j["state"] in want:
            return j
        time.sleep(0.02)
    return S._job_get(jid)


print("[1] 立刻返回 + 后台跑完")
S._JOBS.clear()
jit = {"n": 0}


def slow(jid):
    S._job_note(jid, "第一步")
    time.sleep(0.05)
    jit["n"] += 1
    S._job_finish(jid, {"ok": True, "deleted": ["a", "b"]}, None)


t0 = time.time()
jid = S._job_start("delete", "删除 2 项", slow)
dur = time.time() - t0
check(dur < 0.03, "启动立刻返回（不阻塞请求线程）", "%.3fs" % dur)
check(bool(re.match(r"^j[0-9a-f]{12}$", jid)), "job id 形状稳定", jid)
j = S._job_get(jid)
check(j and j["state"] == "running", "刚起时 state=running", j)
j = wait_state(jid)
check(j["state"] == "done", "跑完变 done", j)
check((j["result"] or {}).get("deleted") == ["a", "b"], "result 原样带回", j["result"])
check(jit["n"] == 1, "任务体只执行一次", jit["n"])

print("[2] 任务抛异常 → error，不静默")
def boom(jid):
    raise ValueError("模拟磁盘满")


jid = S._job_start("delete", "会炸的任务", boom)
j = wait_state(jid)
check(j["state"] == "error", "异常被接住并标记 error", j)
check("模拟磁盘满" in (j["error"] or ""), "error 里带原始信息", j["error"])
check(not j["result"], "失败时没有 result", j["result"])

print("[3] 进度只在 running 时改，跑完不被盖掉")
jid = S._job_start("delete", "进度", lambda x: None)
time.sleep(0.02)
S._job_note(jid, "正在删本地文件…")
check("正在删本地" in (S._job_get(jid)["msg"] or ""), "running 时进度可写")
S._job_finish(jid, {"ok": True}, None)
S._job_note(jid, "这条不该生效")
check(S._job_get(jid)["msg"] != "这条不该生效", "done 之后进度不再改写")
check(S._job_get(jid)["state"] == "done", "状态仍是 done")

print("[4] _JobResponder：实现体在后台跑时 _json/_err 写任务记录")
jid = S._job_start("delete", "应答器", lambda x: None)
r = S._JobResponder(jid)
r._progress("干到一半")
check("干到一半" in (S._job_get(jid)["msg"] or ""), "_progress 写进 msg")
r._json({"ok": True, "deleted": ["x"]})
j = S._job_get(jid)
check(j["state"] == "done" and (j["result"] or {}).get("deleted") == ["x"],
      "ok 的 _json → done + result", j)

jid = S._job_start("delete", "应答器2", lambda x: None)
r = S._JobResponder(jid)
r._json({"ok": False, "error": "qBittorrent 未响应"}, 503)
j = S._job_get(jid)
check(j["state"] == "error", "ok=False → error", j)
check("未响应" in (j["error"] or ""), "error 保留原因", j["error"])
check(not j["result"], "失败不写 result")

jid = S._job_start("delete", "应答器3", lambda x: None)
S._JobResponder(jid)._err(RuntimeError("写盘失败"))
j = S._job_get(jid)
check(j["state"] == "error" and "写盘失败" in (j["error"] or ""), "_err → error", j)

print("[5] 老任务会被清掉，不会无限堆内存")
S._JOBS.clear()
S._JOBS["old"] = {"id": "old", "kind": "delete", "label": "old", "state": "done",
                  "msg": "", "t0": time.time() - 3600, "at": time.time() - 3600,
                  "result": {}, "error": None}
S._job_start("delete", "新的", lambda x: None)
check("old" not in S._JOBS, "超过 _JOB_KEEP 的旧任务被回收", list(S._JOBS))
S._JOBS.clear()

print("[6] 静态契约：路由与实现体只有一份")
srv = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
check(srv.count("def _delete_route(") == 1, "/api/delete 的实现体只有一份")
check(srv.count("def _relocate_route(") == 1, "/api/relocate 的实现体只有一份")
check(srv.count('if parsed.path == "/api/delete":') == 1, "delete 路由只有一处")
check(srv.count('if parsed.path == "/api/relocate":') == 1, "relocate 路由只有一处")
check('if path == "/api/tasks":' in srv, "GET /api/tasks 存在")
check('if path == "/api/jobs":' in srv,
      "老 /api/jobs（下载进度）还在，没被新接口顶掉")
for r in ("/api/delete", "/api/relocate", "/api/organize", "/api/trash/restore"):
    m = re.search(r'if parsed\.path == "%s":(.{0,600})' % re.escape(r), srv, re.S)
    body = m.group(1) if m else ""
    check('payload.get("async")' in body, "%s 支持 async" % r)
    check("_job_start(" in body, "%s 走 _job_start" % r)
check(srv.count("job = _job_start(") == 7,
      "七处 async 分支都接了 _job_start"
      "（删除/移动/整理/回收站还原/账本层/坏文件/清非库内行）",
      srv.count("job = _job_start("))
check(srv.count("def _restore_route(") == 1, "/api/trash/restore 的实现体只有一份")
check("self._progress(" in srv, "实现体里会报进度")
check(not re.search(r'if parsed\.path == "/api/jobs":\s*\n\s*# 后台任务进度', srv),
      "新接口没有占用 /api/jobs 这个名字")

print("[7] 静态契约：前端轮询进度")
html = open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
check("async function waitTask(" in html, "前端有 waitTask")
check("/api/tasks?id=" in html, "waitTask 轮询 /api/tasks")
check("body: JSON.stringify({srcs, async: true})" in html, "删除请求带 async:true")
check("Object.assign({}, body, {async: true})" in html, "移动请求带 async:true")
check("waitTask(r0.job, '还原'" in html, "回收站还原等的是后台任务")
check("waitTask(d0.job, '删除'" in html, "删除等的是后台任务")
check("waitTask(d0.job, '移动'" in html, "移动等的是后台任务")
check("移动中 ${sec}s" in html, "移动时按秒报进度（不会看起来像卡死）")
check("删除中 ${sec}s" in html, "删除时按秒报进度")

print("[8] 账本三层与坏文件也走后台任务")
check(srv.count("def _ledger_layer(") == 1, "三层实现体只有一份（_ledger_layer）")
check(srv.count("/api/resources/sync-qb") and
      'if parsed.path in ("/api/resources/sync-qb", "/api/resources/scan-disk",'
      in srv, "三层路由合并成一处（同步/异步共用）")
check('if path == "/api/badfiles":' in srv, "/api/badfiles 还在")
check("def badfiles_preview(" in srv, "坏文件清单走 SWR 缓存")
check('_job_start("badfiles"' in srv, "坏文件支持 ?async=1")
check("def _badfiles_warm(" in srv, "开机预热坏文件清单")
check("badfiles-warm" in srv, "预热线程已注册到 main()")
check("waitTask(r0.job, cfg.text" in html, "账本三层按钮等后台任务")
check(""""async":true'}""" in html or '{"async":true}' in html,
      "账本三层请求带 async:true")

print()
if FAILED:
    print("FAILED %d / %d" % (len(FAILED), len(OK) + len(FAILED)))
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("OK %d 项全部通过" % len(OK))
