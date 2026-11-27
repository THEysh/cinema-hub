#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""站方统计交叉验证（`tools/pt_stats.py`，迭代 B30）。

前一天（B29）修好的是「两套本地源头对不对得上」；这个测试钉的是**跨系统**那一层：
本机觉得在做种、tracker 也连得上，站方统计里到底有没有把上传记到你账上。

  [1] 单位换算（界面文案）
  [2] 判读六态：counted / lagging / no_credit / idle / reset / unknown
  [3] 采样落盘：追加历史、min_gap 节流、超长裁剪
  [4] 取不到就说取不到：没登录态、qB 不通、站方拒绝 → 一律 unknown，不抛给调用方
  [5] 只算馒头种：公开站的种不能混进「本机上传」分子分母
  [6] JWT 存取：`mteam_login.current_token()` 过期不给、没有不给
  [7] 接口/界面/体检契约：/api/pt/stats、定时采样线程、盘忙灯上那一句、doctor 行

跑法：python tools/tests/test_pt_stats.py
"""

import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_ptstat_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"),
                   "QB_URL": "http://127.0.0.1:1",
                   "PROWLARR_URL": "http://127.0.0.1:1",
                   "JELLYFIN_URL": "http://127.0.0.1:1",
                   "STATE_BACKUP_DIR": ""})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import pt_stats as PS          # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


class FakeQB:
    """最小 qB：只实现 call()。"""

    def __init__(self, rows=None, boom=None):
        self.rows = rows if rows is not None else []
        self.boom = boom
        self.paths = []

    def call(self, path, form=None):
        self.paths.append(path)
        if self.boom:
            raise self.boom
        if path == "/api/v2/torrents/info":
            return json.dumps(self.rows)
        return "{}"


def site(uploaded=0, downloaded=0, bonus=0.0, share=1.0, user="demo"):
    return {"uploaded": int(uploaded), "downloaded": int(downloaded),
            "bonus": float(bonus), "share_rate": float(share), "username": user}


def snap(at, site_up, qb_up, n=3):
    return {"at": int(at), "site_uploaded": int(site_up), "site_downloaded": 0,
            "bonus": 0.0, "share_rate": 1.0, "username": "demo",
            "qb_uploaded": int(qb_up), "qb_torrents": n}


def main():
    sd = os.environ["STATE_DIR"]
    tb = PS.STATE_FILE

    print("[1] 单位换算")
    check(PS.human_bytes(0) == "0 B", "0 字节", PS.human_bytes(0))
    check(PS.human_bytes(1536) == "1.5 KB", "1536 → 1.5 KB", PS.human_bytes(1536))
    check(PS.human_bytes(13_266_677_724_785) == "12.1 TB", "13.27 TB",
          PS.human_bytes(13_266_677_724_785))
    check("小时" in PS.human_hours(7200), "7200 秒 → 小时", PS.human_hours(7200))
    check("天" in PS.human_hours(200000), "200000 秒 → 天", PS.human_hours(200000))

    print("[2] 判读六态")
    v, m = PS.assess(None, snap(1000, 500, 500))
    check(v == "unknown" and "一次采样" in m, "只有一次采样 → unknown", (v, m))

    GB = 1 << 30
    v, _ = PS.assess(snap(0, 1000 * GB, 900 * GB), snap(3600, 1100 * GB, 1000 * GB))
    check(v == "counted", "站方涨得和本机一样多 → counted", v)
    v, m = PS.assess(snap(0, 1000 * GB, 900 * GB), snap(3600, 1020 * GB, 1000 * GB))
    check(v == "lagging" and "20%" in m, "站方只记 20% → lagging", (v, m))
    v, _ = PS.assess(snap(0, 1000 * GB, 900 * GB), snap(3600, 1060 * GB, 1000 * GB))
    check(v == "counted", "站方记 60% 算正常（有延迟很正常）", v)
    v, m = PS.assess(snap(0, 1000 * GB, 900 * GB), snap(3600, 1000 * GB, 1000 * GB))
    check(v == "no_credit" and "一分没记" in m, "本机涨了站方纹丝不动 → no_credit", (v, m))
    v, m = PS.assess(snap(0, 1000 * GB, 900 * GB),
                     snap(3600, 1000 * GB, 900 * GB + (1 << 20)))
    check(v == "idle" and "没在上传" in m, "本机几乎没传、站方也没涨 → idle", (v, m))
    v, m = PS.assess(snap(0, 1000 * GB, 900 * GB), snap(3600, 900 * GB, 900 * GB))
    check(v == "reset" and "变小" in m, "站方累计倒退 → reset", (v, m))
    v, m = PS.assess(snap(3600, 1000 * GB, 900 * GB), snap(3600, 1100 * GB, 1000 * GB))
    check(v == "unknown", "时间没往前走 → unknown", v)
    v, m = PS.assess({"at": 0}, snap(3600, 2 * GB, 2 * GB))
    check(v == "unknown" and "残缺" in m, "字段残缺 → unknown", (v, m))

    print("[3] 采样落盘：追加 / 节流 / 裁剪")
    G = 1 << 30                      # 用 GB 量级做样本：几十字节的差值会被判「没在上传」
    if os.path.exists(tb):
        os.remove(tb)
    PS._site_stats = lambda token="": site(uploaded=5 * G)
    fake = FakeQB([{"tracker": "https://tracker.m-team.io/announce/abc",
                    "uploaded": 4 * G},
                   {"tracker": "https://tr.public.example/announce", "uploaded": 999}])
    r1 = PS.record(qb_client=fake, now=10_000)
    check(r1["ok"] and r1["sampled"], "第一次采样成功", r1)
    check(r1["cur"]["qb_uploaded"] == 4 * G, "只算馒头种的 4 GB（公开站的 999 不算）",
          r1["cur"].get("qb_uploaded"))
    check(r1["verdict"] == "unknown", "第一次没有对比对象 → unknown", r1.get("verdict"))
    r2 = PS.record(qb_client=fake, now=10_050)
    check(r2["ok"] and not r2["sampled"], "10 分钟内的第二次不重复采", r2)
    check("先不重复问" in (r2.get("msg") or ""), "节流说明了原因", r2.get("msg"))
    r3 = PS.record(qb_client=fake, now=10_700)
    check(r3["sampled"], "过了节流窗口就采", r3)
    hist = PS.history(50)
    check(len(hist) == 2, "历史里两条", len(hist))
    check(hist[-1]["at"] == 10_700, "最新的在后", hist[-1]["at"])

    # check()：节流窗口内不重复问站方，但仍用已有两点给出判读
    r4 = PS.check(qb_client=fake, now=10_900)
    check(r4["ok"] and r4["sampled"] is False, "check() 在节流窗口内不采样", r4)
    check(r4["verdict"] == "idle", "窗口内仍给出判读（两点都没涨 → idle）", r4.get("verdict"))

    # 站方这次跟上来了（两边都涨），min_gap=0 立刻采
    PS._site_stats = lambda token="": site(uploaded=9 * G)
    fake.rows[0]["uploaded"] = 8 * G
    r5 = PS.check(qb_client=fake, now=11_300, min_gap=0)
    check(r5["sampled"], "min_gap=0 立刻采", r5)
    check(r5["verdict"] == "counted", "站方涨 4 GB vs 本机涨 4 GB → counted", r5.get("verdict"))

    print("[3b] 超长裁剪")
    if os.path.exists(tb):
        os.remove(tb)
    data = {"history": [snap(i, 1000 + i, 1000 + i) for i in range(PS.HISTORY_MAX + 5)]}
    PS._save(data)
    PS.record(qb_client=fake, now=99_999, min_gap=0)
    check(len(PS.history(9999)) <= PS.HISTORY_MAX, "历史被裁到上限以内",
          len(PS.history(9999)))

    print("[4] 取不到就说取不到（一律 unknown，不抛给调用方）")
    if os.path.exists(tb):
        os.remove(tb)
    orig_site = PS._site_stats
    PS._site_stats = lambda token="": (_ for _ in ()).throw(PS.PtStatsError("没有可用的登录态"))
    r = PS.record(qb_client=fake, now=20_000)
    check(r["ok"] is False and r["verdict"] == "unknown", "没登录态 → unknown 不是异常", r)
    check("登录态" in (r["msg"] or ""), "原因写清楚", r.get("msg"))
    PS._site_stats = lambda token="": site(uploaded=1000)
    r = PS.record(qb_client=FakeQB(boom=OSError("qB 挂了")), now=20_100)
    check(r["ok"] is False and "问 qB 失败" in (r["msg"] or ""), "qB 不通 → unknown", r.get("msg"))
    r = PS.record(qb_client=FakeQB([{"tracker": "x", "uploaded": 1}]), now=20_200, min_gap=0)
    check(r["ok"] and r["cur"]["qb_uploaded"] == 0, "非馒头种不进分子", r.get("cur"))
    PS._site_stats = orig_site
    check("查不到" in PS.brief({"ok": False, "msg": "没有可用的登录态"}),
          "brief 说人话", PS.brief({"ok": False, "msg": "没有可用的登录态"}))

    print("[5] 快照字段")
    if os.path.exists(tb):
        os.remove(tb)
    PS._site_stats = lambda token="": site(uploaded=13_266_677_724_785, downloaded=7, bonus=49603.5,
                                           share=18.175)
    s = PS.snapshot(qb_client=fake, now=30_000)
    check(s["site_uploaded"] == 13_266_677_724_785, "站方累计上传原样带出", s)
    check(abs(s["share_rate"] - 18.175) < 1e-6, "分享率带出", s)
    check(s["qb_torrents"] == 1, "只数馒头种的个数", s)

    print("[6] JWT 存取（current_token，独立文件，不怕被状态快照覆盖）")
    import mteam_login as M
    import time as _t
    now_ts = _t.time()
    M._save_token("tok-abc", now_ts, "demo")
    check(M.current_token() == "tok-abc", "刚存下的 token 能用", M.current_token())
    check(M.current_token(max_age=0) == "tok-abc", "max_age=0 表示不判过期", "")
    check(os.path.basename(M.TOKEN_FILE) == "mteam_token.json", "令牌单独一个文件", M.TOKEN_FILE)
    # ★ 关键：另一个进程把整份状态快照重写一遍，令牌不许丢（2026-11-27 真踩过）
    M._save()
    check(M.current_token() == "tok-abc", "状态快照重写后令牌还在", M.current_token())
    M._save_token("tok-abc", now_ts - 99999, "demo")
    check(M.current_token() == "", "过期就不给", M.current_token())
    M._save_token("", now_ts)
    check(M.current_token() == "", "没有就是没有", M.current_token())

    print("[7] 契约：接口 / 定时采样 / 界面 / 体检")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('if path == "/api/pt/stats":' in srv, "/api/pt/stats 路由在", "")
    check("pt_stats.check(" in srv, "路由走 pt_stats.check", "")
    check('name="pt-stats"' in srv, "定时采样线程注册了", "")
    check("PT_STATS_SEC" in srv, "采样间隔可配", "")
    doc = io.open(os.path.join(TOOLS, "doctor.py"), encoding="utf-8").read()
    check("check_site" in doc and "站方统计" in doc, "doctor 有站方统计这一行", "")
    check("pt_stats.assess(" in doc, "doctor 复用同一份判读", "")
    check("还没有采样" in doc, "没采样时 SKIP 并说明", "")

    print()
    if FAILED:
        print("FAILED %d / %d" % (len(FAILED), len(PASSED) + len(FAILED)))
        for m in FAILED:
            print("   - " + m)
        return 1
    print("OK %d 项全部通过" % len(PASSED))
    return 0


if __name__ == "__main__":
    sys.exit(main())
