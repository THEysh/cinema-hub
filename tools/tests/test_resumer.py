#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载出错时「继续」：tools/resumer.py 的行为契约。

钉住的都是「它有权做什么、没权做什么」：
  · 只碰 `error`；`missingFiles` 只列（继续没用）；刷流种、你手动暂停的一律不碰；
  · 自动继续要退避（60s → 5m → 15m → 1h），第 2 次起改用「强制」；
  · 连续 `MAX_TRIES` 次没恢复就停手（parked），不再刷请求；
  · 恢复之后计数清零，下次再出错从头算；
  · 开关关掉后一颗都不动；手动动作不受退避与停手限制；
  · qB 不可达时如实报，不抛、不假装成功。
"""
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import resumer                                                   # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, detail=""):
    (PASSED if cond else FAILED).append(msg)
    line = ("  ✓ " if cond else "  ✗ ") + msg
    if detail:
        line += "  " + str(detail)
    print(line)


class FakeQB:
    """只实现 resumer 用到的两个入口：torrents/info 与三个动作。"""

    def __init__(self, items, boom=None):
        self.items = items
        self.boom = boom
        self.calls = []

    def call(self, path, form=None, **kw):
        if self.boom:
            raise self.boom
        self.calls.append((path, dict(form or {})))
        if path.startswith("/api/v2/torrents/info"):
            return json.dumps(self.items)
        return ""

    def acts(self):
        return [p for p, _f in self.calls if not p.startswith("/api/v2/torrents/info")]


def seed(h, state="error", name=None, tag="", progress=0.42, size=1000):
    return {"hash": h, "name": name or ("任务 " + h[:6]), "state": state,
            "tags": tag, "progress": progress, "size": size, "dlspeed": 0,
            "save_path": "/data/downloads/tv"}


def fresh(qb):
    resumer.reset_memory()
    resumer.configure(qb)
    resumer.set_on(True)
    resumer._LOG.clear()
    resumer._LAST.update({"at": 0.0, "ok": True, "error": "", "acted": 0})
    return qb


def main():
    H1 = "a" * 40
    H2 = "b" * 40
    H3 = "c" * 40
    H4 = "d" * 40

    print("\n[1] 哪些种子归它管")
    qb = fresh(FakeQB([
        seed(H1, "error"),
        seed(H2, "missingFiles"),
        seed(H3, "error", tag="brush"),
        seed(H4, "pausedDL"),
    ]))
    d = resumer.survey(fresh=True, now=1000.0)
    check([r["hash"] for r in d["errors"]] == [H1], "只列 error，且不含刷流种",
          [r["hash"][:4] for r in d["errors"]])
    check([r["hash"] for r in d["need_human"]] == [H2], "missingFiles 归「需要你决定」",
          [r["hash"][:4] for r in d["need_human"]])
    check("继续没用" in (d["need_human"][0]["why"] or ""), "need_human 的行里说清为什么")
    check(d["skipped"] == 1, "刷流种被跳过（记在 skipped 里）", d["skipped"])

    print("\n[2] 自动继续：先普通，退避之内不重复")
    qb = fresh(FakeQB([seed(H1)]))
    check(resumer.tick(now=1000.0) == 1, "第一次巡检动了一个种子")
    check(qb.acts() == ["/api/v2/torrents/start"], "用的是 start（普通继续）", qb.acts())
    check(qb.calls[-1][1].get("hashes") == H1, "hash 传对了", qb.calls[-1][1])
    qb.calls.clear()
    check(resumer.tick(now=1030.0) == 0, "30 秒后还在退避窗口里：不动", qb.acts())
    check(qb.acts() == [], "退避期内一个请求都没发")

    print("\n[3] 第二次起改用「强制」")
    qb.calls.clear()
    n = resumer.tick(now=1000.0 + 61)          # 越过 60 秒窗口
    check(n == 1, "窗口过了会再来一次")
    check(qb.acts() == ["/api/v2/torrents/setForceStart", "/api/v2/torrents/start"],
          "第二次是 setForceStart + start（顺序不能反）", qb.acts())
    fs = [f for p_, f in qb.calls if p_.endswith("setForceStart")]
    check(fs and fs[0].get("value") == "true", "setForceStart 的 value=true",
          fs[0] if fs else None)

    print("\n[4] 连续几次不成就停手")
    qb.calls.clear()
    now = 1000.0
    for i in range(resumer.MAX_TRIES + 2):
        now += 4000                              # 每次都越过退避
        resumer.tick(now=now)
    rows = resumer.survey(fresh=True, now=now)["errors"]
    check(rows and rows[0]["parked_in"] > 0, "到上限后进入「停手」", rows[0]["parked_in"] if rows else None)
    check("停手" in (rows[0]["why"] or "") or "没恢复" in (rows[0]["why"] or ""),
          "行里写明为什么停手", rows[0]["why"])
    before = len(qb.acts())
    resumer.tick(now=now + 30)
    check(len(qb.acts()) == before, "停手期间不再发动作请求（info 照读，很便宜）",
          qb.acts()[before:])

    print("\n[5] 恢复之后计数清零")
    qb = fresh(FakeQB([seed(H1)]))
    resumer.tick(now=1000.0)
    check(resumer._MEM.get(H1, {}).get("tries") == 1, "先记了 1 次")
    qb.items = [seed(H1, "stalledDL")]        # 它恢复了（不再是 error）
    resumer.tick(now=2000.0)
    check(H1 not in resumer._MEM, "恢复后把重试记录清掉（下次再说）", list(resumer._MEM))

    print("\n[6] 开关关掉：一颗都不动")
    qb = fresh(FakeQB([seed(H1)]))
    resumer.set_on(False)
    check(resumer.tick(now=1000.0) == 0 and qb.acts() == [], "关闭后 tick 不动任何种子",
          qb.acts())
    check(resumer.status()["on"] is False, "status 里如实报「关」")
    resumer.set_on(True)

    print("\n[7] 手动继续：不看退避、不看停手")
    qb = fresh(FakeQB([seed(H1), seed(H2, "missingFiles")]))
    resumer.tick(now=1000.0)
    resumer._MEM[H1].update({"parked": 9e12, "tries": resumer.MAX_TRIES})
    qb.calls.clear()
    d = resumer.act([H1], force=False, reason="manual", now=1100.0)
    check(d["ok"] is True and d["done"] == [H1], "手动继续成功", d)
    check(qb.acts() == ["/api/v2/torrents/start"], "手动也走 start", qb.acts())
    check(resumer._MEM[H1]["tries"] == 0 and not resumer._MEM[H1].get("parked"),
          "手动继续把停手与计数清掉", resumer._MEM.get(H1))
    qb.calls.clear()
    d2 = resumer.act([H1], force=True, now=1200.0)
    check(qb.acts() == ["/api/v2/torrents/setForceStart", "/api/v2/torrents/start"],
          "手动「强制」也先 setForceStart", qb.acts())
    d3 = resumer.act(["zz"], now=1300.0)
    check(d3["ok"] is False and "没有要处理的种子" in d3["error"],
          "非法 hash 不往下传", d3.get("error"))
    qb.calls.clear()
    d4 = resumer.act(all_=True, now=1400.0)
    check(d4["ok"] and len(d4["done"]) == 1, "all=true 只处理 error 那些", d4.get("done"))

    print("\n[8] qB 不可达：如实报，不抛")
    qb = fresh(FakeQB([], boom=RuntimeError("cannot connect")))
    d = resumer.survey(fresh=True, now=1000.0)
    check(d["ok"] is False and "cannot connect" in d["error"], "survey 带 error 而不是假装没事",
          d.get("error"))
    check(resumer.tick(now=1000.0) == 0, "qB 挂了 tick 返回 0，不抛异常")
    check(resumer.status()["last_ok"] is False, "status 里 last_ok=false",
          resumer.status().get("last_ok"))

    print("\n[9] 接线：后端两条路由 + 前端那块面板")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    html = io.open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    check("import resumer" in srv, "server 里 import 了 resumer")
    check('if path == "/api/autoresume"' in srv, "有 GET /api/resume")
    check('if parsed.path == "/api/autoresume"' in srv, "有 POST /api/resume")
    check("resumer.configure(QB_CLIENT)" in srv, "main() 里注入了 QB_CLIENT")
    check('name="auto-resume"' in srv, "后台巡检线程起来了")
    check('"resume": resumer.status()' in srv, "/api/ping 带自动继续摘要")
    check('action == "force"' in srv, "/api/task 支持 action=force")
    # ★ finder 的 Handler 没有 _body_json（那是 streamer 的），payload 由 do_POST
    #   顶部统一解析。第一版我写了 self._body_json() → 每次 POST 都直接断连接。
    check("_body_json" not in srv,
          "finder 里不许出现 _body_json（payload 由 do_POST 顶部解析）")
    for frag, why in (('id="arBox"', "出错下载的容器"), ('id="arTgl"', "自动开关"),
                      ('id="arAll"', "继续全部"), ("function arRender", "渲染函数"),
                      ('data-ar="force"', "强制按钮"), ("async function arLoad", "拉数据"),
                      ("arLoad();", "挂进 loadJobs")):
        check(frag in html, "前端有 %s" % why, frag)

    print("\n" + ("全部通过（通过 %d，失败 0）" % len(PASSED) if not FAILED
                  else "失败 %d 项（通过 %d）" % (len(FAILED), len(PASSED))))
    for m in FAILED:
        print("   ✗ " + m)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
