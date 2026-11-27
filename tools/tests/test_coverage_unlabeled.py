# -*- coding: utf-8 -*-
"""第 64 轮：区间定向搜集的「缺集」统计，别把没标集号的资源当成不存在。

用户搜「海贼王 1000-1020」，结果里躺着一条「海贼王 合集 1001-1100 全季蓝光」，
而覆盖条写着「缺 20 集」——自相矛盾。根因：`harvest()` 只给**标了集号**的行算覆盖，
`ep_start is None` 的行既不进 found 也不进 missing，等于被当成「不存在」。

修法不是去猜合集覆盖哪几集（猜错更糟），而是把它单独报出来：
`coverage.unlabeled` = 这类条数，前端提示「另有 N 条没标集号，可能也覆盖」。

这里用假源把三种情形钉住：有合集 / 全都有集号 / 全部找到。
"""
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import server  # noqa: E402

_OK = [0, 0]


def check(cond, msg):
    if cond:
        _OK[0] += 1
        print("✓ %s" % msg)
    else:
        _OK[1] += 1
        print("✗ %s" % msg)


def row(title, h, ep=None, ep_end=None):
    return {"title": title, "url": "magnet:?xt=urn:btih:" + h * 40,
            "source": "馒头", "ep_start": ep, "ep_end": ep_end, "seeders": 8}


def run(rows, q="海贼王 1000-1020"):
    """把源换成假的，跑一次 search_stream，返回 coverage 事件。"""
    saved = (server._search_lanes, server.search_mteam, server._resolve_for_stream,
             server.search_dmhy)
    server._search_lanes = lambda only=None: [
        {"id": "mteam", "name": "馒头", "private": True}]
    server.search_mteam = lambda term, per, mode="normal", pages=1, want_rng=None, \
        stats=None, alt_query=None: list(rows)
    server._resolve_for_stream = lambda q: (None, [])
    # ★ 必须把「直连 dmhy」也堵上：Prowlarr 不可用时 search_stream 会回落直连，
    #   这台机器上 dmhy 是真能连通的（实测一次区间搜索收回 499 行没集号的杂项），
    #   测试就成了「看今天外网通不通」。第 46 轮就是这么红起来的。
    server.search_dmhy = lambda term, *a, **k: []
    try:
        evs = list(server.search_stream(q))
    finally:
        (server._search_lanes, server.search_mteam,
         server._resolve_for_stream, server.search_dmhy) = saved
    return [e for e in evs if e.get("type") == "coverage"]


def main():
    # [1] 有一条没标集号的合集：统计里要看见它
    cov = run([row("海贼王 合集 1001-1100 全季蓝光", "a"),
               row("海贼王 第1005集", "b", 1005, 1005)])
    check(len(cov) == 1, "有 coverage 事件")
    c = cov[0]
    check(c["unlabeled"] == 1, "认识出 1 条没标集号（%r）" % c["unlabeled"])
    check(c["found"] == 1, "标了集号的那条算进 found（%r）" % c["found"])
    check("1000-1004" in c["missing_text"], "缺集文本照旧（%s）" % c["missing_text"])
    check(c["missing_truncated"] is False, "21 集不会被截断")

    # [2] 全都有集号：unlabeled 必须是 0（不许平白多一句提示）
    cov = run([row("海贼王 第1001集", "c", 1001, 1001),
               row("海贼王 第1002集", "d", 1002, 1002)])
    check(cov[0]["unlabeled"] == 0, "全都有集号 → unlabeled=0")
    check(cov[0]["found"] == 2, "found=2")

    # [3] 全部找到：found == total
    rows = [row("海贼王 第%d集" % n, "e", n, n) for n in range(1000, 1021)]
    cov = run(rows)
    check(cov[0]["found"] == cov[0]["total"] == 21, "21 集全找到")
    check(cov[0]["unlabeled"] == 0, "全找到时也不该有多余提示")

    # [4] 只有合集、一条集号都没有：不许说「没找到资源」，要说「没有标着集号的」
    cov = run([row("海贼王 全季合集 1000-1020", "f")])
    c = cov[0]
    check(c["found"] == 0 and c["unlabeled"] == 1, "只有合集：found=0 / unlabeled=1")

    # [5] 单集搜索也算（lo==hi），合集同样计入 unlabeled
    cov = run([row("海贼王 合集", "1"), row("海贼王 第500集", "2", 500, 500)],
              q="海贼王 500")
    check(cov[0]["lo"] == cov[0]["hi"] == 500, "单集搜索 lo==hi")
    check(cov[0]["unlabeled"] == 1, "单集搜索也报 unlabeled")

    # [7] 第 46 轮：没标集号但**和查询词无关**的行不许把数字灌大
    #     （Prowlarr 挂掉回落直连 dmhy 时实测能收进 499 行杂项）
    cov = run([dict(row("海贼王 合集 1001-1100 全季蓝光", "a"), score=0.92),
               dict(row("某部完全无关的日剧 全集", "c"), score=0.05),
               dict(row("另一部无关的动画 全12话", "d"), score=0.11),
               dict(row("海贼王 第1005集", "b", 1005, 1005), score=0.9)])
    check(cov[0]["unlabeled"] == 1, "只数相关的那一条（%r）" % cov[0]["unlabeled"])
    check(cov[0]["found"] == 1, "覆盖统计不受影响")

    # [6] 前端：两种情况的话术都在，且没把 unlabeled 塞进 missing
    html = io.open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    check("cov.unlabeled" in html or "cov.unlabeled || 0" in html or
          "const unlab = cov.unlabeled || 0" in html, "前端读 cov.unlabeled")
    check("没标集号" in html, "前端有「没标集号」话术")
    check("可能也覆盖" in html, "前端说明「可能也覆盖」")
    check("uwarn" in html, "前端单独一条提示（不和缺集混一起）")

    print("ok=%d fail=%d" % (_OK[0], _OK[1]))
    return 1 if _OK[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
