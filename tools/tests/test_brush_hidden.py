# -*- coding: utf-8 -*-
"""第 43 轮：刷流种在「任务面板」里被藏掉，账要能对得上。

2026-11-20 我自己就被这件事骗过一次：`/api/torrents` 只列 19 个种子，
qB 里实际 23 个（多出来 4 个是 tag=brush 的刷流种），于是把「刷流活跃 4」
误判成「4 条僵尸记录」。真实情况是刷流那 4 个种子活得好好的、正在上传，
只是两块面板按设计不显示它们。

这组断言钉住三件事：
  1. 任务面板（`QB.jobs`）与「重下/换目录」下拉（`torrents_payload`）都不列刷流种；
  2. 刷流自己的 `/api/brush/status` 必须把它们列出来（否则就成了「谁都看不见」）；
  3. 数字能对上：jobs 条数 + 刷流条目数 == qB 种子总数。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import server                                  # noqa: E402
import brush                                   # noqa: E402

ok = 0
bad = 0


def check(cond, msg):
    global ok, bad
    if cond:
        ok += 1
        print("  ✓ %s" % msg)
    else:
        bad += 1
        print("  ✗ %s" % msg)


class FakeQB:
    """两个普通种 + 两个刷流种。"""

    # 复用真实实现（它只依赖 self.call），否则「面板藏刷流种」这条判据测不到
    jobs = server.QB.jobs

    def __init__(self):
        self.calls = []

    def call(self, path, form=None, retry=True):
        self.calls.append((path, form))
        if path.startswith("/api/v2/torrents/info"):
            rows = [
                {"hash": "a" * 40, "name": "Normal.One", "tags": "finder",
                 "save_path": "/data/downloads/tv/日番", "content_path": "/data/downloads/tv/日番/Normal.One",
                 "state": "uploading", "progress": 1.0, "size": 100},
                {"hash": "b" * 40, "name": "Normal.Two", "tags": "",
                 "save_path": "/data/downloads/movies", "content_path": "/data/downloads/movies/Normal.Two",
                 "state": "downloading", "progress": 0.5, "size": 200},
                {"hash": "c" * 40, "name": "Brush.One", "tags": "brush",
                 "save_path": "/data/d2/brush", "content_path": "/data/d2/brush/Brush.One",
                 "state": "uploading", "progress": 1.0, "size": 300},
                {"hash": "d" * 40, "name": "Brush.Two", "tags": "brush,finder",
                 "save_path": "/data/d2/brush", "content_path": "/data/d2/brush/Brush.Two",
                 "state": "stalledUP", "progress": 1.0, "size": 400},
            ]
            if "tag=brush" in path:
                rows = [r for r in rows if "brush" in (r.get("tags") or "")]
            return json.dumps(rows)
        return "{}"

    def torrents(self):
        return []


def main():
    qb = FakeQB()
    server.QB_CLIENT = qb
    brush.configure(qb, None, None)

    # 1. 任务面板：刷流种不许出现
    jobs = server.QB_CLIENT.jobs()
    hashes = {j["hash"] for j in jobs}
    check(hashes == {"a" * 40, "b" * 40}, "jobs() 只列非刷流种（2 个）")
    check(not any("brush" in (j.get("name") or "").lower() for j in jobs),
          "jobs() 里没有任何刷流条目")

    # 2. 「重下 / 换目录」下拉：同样不列
    server._TOR_LIST["data"] = None
    tp = server.torrents_payload()
    tp_hashes = {x["hash"] for x in tp}
    check(tp_hashes == {"a" * 40, "b" * 40}, "torrents_payload() 也不列刷流种")

    # 3. 刷流自己必须列出来（否则这些种子谁都看不见）
    brush._state["items"] = {
        "c" * 40: {"name": "Brush.One", "size": 300, "save_path": "/data/d2/brush"},
        "d" * 40: {"name": "Brush.Two", "size": 400, "save_path": "/data/d2/brush"},
    }
    st = brush.status()
    check(len(st["items"]) == 2, "刷流状态列出 2 条")
    check({x["hash"] for x in st["items"]} == {"c" * 40, "d" * 40},
          "刷流状态里正是被面板藏掉的那两个")

    # 4. 数字能对上：面板 + 刷流 == qB 总数
    allrows = json.loads(qb.call("/api/v2/torrents/info"))
    check(len(jobs) + len(st["items"]) == len(allrows),
          "jobs %d + 刷流 %d == qB 总数 %d" % (len(jobs), len(st["items"]), len(allrows)))

    print("\n%d 项通过，%d 项失败" % (ok, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
