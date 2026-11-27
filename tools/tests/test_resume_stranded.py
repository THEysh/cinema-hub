#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「盘上其实齐了、qB 却停着」的种子自愈：`seedguard.resume_stranded()`。

起因（2026-11-27 双盘变 RAW 事故恢复）：文件抢救回来了，qB 却没认出来 ——
种子停在 `stoppedDL` / `missingFiles`，界面上和「真的没文件」长得一样，
做种收益就这么一直白丢。而这类种子的 `progress` 常被 qB 归零，**不能**拿
progress 判「下完没有」，只能看盘。

本测试钉住：
  [1] 盘上齐了 → ok=True，dry_run 只报告不动手
  [2] 缺一个文件 → ok=False，理由说清，**绝不点 start**（否则会把整包拉回来）
  [3] 大小对不上 → 也算不齐
  [4] 刷流临时种（category 含 brush）直接跳过
  [5] apply=true 只对 ok 的那些点 start，其余不动
  [6] progress=0 但盘上齐了 → 仍然认（这是最关键的一条）
  [7] 服务端契约：GET 只读、POST 默认 dry_run、要 apply 才动手
  [8] seedpart：把缺失/大小不符的文件设 priority=0 再 start；全齐时一动不动

跑法：python tools/tests/test_resume_stranded.py
"""

import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_rst_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"),
                   "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
                   "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "",
                   "FINDER_WARM": "0", "SETTLE_SECONDS": "0",
                   "FINDER_DISKS": os.path.join(BASE, "d1")})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import seedguard as SG      # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def mk(path, n):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "wb") as f:
        f.write(b"x" * n)
    return path


class FakeQB:
    """最小 qB：列表 / 文件清单 / start 调用记录。"""

    def __init__(self, torrents, files):
        self.torrents = torrents
        self.files = files
        self.calls = []

    def call(self, path, form=None, retry=True):
        self.calls.append((path, dict(form or {})))
        if path.endswith("/api/v2/torrents/info"):
            return json.dumps(self.torrents)
        if "/api/v2/torrents/files" in path:
            h = ""
            if "hash=" in path:
                h = path.split("hash=", 1)[1]
            return json.dumps(self.files.get(h, []))
        if path.endswith("/api/v2/transfer/info"):
            return json.dumps({"dl_info_speed": 0})
        return ""

    def starts(self):
        return [c[1].get("hashes") for c in self.calls
                if c[0].endswith("/torrents/start")]


def main():
    # 三个种：齐的、缺文件的、刷流的
    good_dir = os.path.join(BASE, "data", "good")
    mk(os.path.join(good_dir, "a.mkv"), 1000)
    mk(os.path.join(good_dir, "sub", "b.srt"), 10)

    bad_dir = os.path.join(BASE, "data", "bad")
    mk(os.path.join(bad_dir, "c.mkv"), 1000)         # 只有一半

    brush_dir = os.path.join(BASE, "data", "brush")
    mk(os.path.join(brush_dir, "d.mkv"), 500)

    qb = FakeQB(
        torrents=[
            {"hash": "g" * 40, "name": "齐的", "state": "stoppedDL",
             "save_path": good_dir, "category": "movies", "progress": 0.0},
            {"hash": "b" * 40, "name": "缺文件的", "state": "missingFiles",
             "save_path": bad_dir, "category": "movies", "progress": 0.0},
            {"hash": "r" * 40, "name": "刷流临时种", "state": "pausedDL",
             "save_path": brush_dir, "category": "brush", "progress": 0.3},
            {"hash": "s" * 40, "name": "正在做种", "state": "stalledUP",
             "save_path": good_dir, "category": "movies", "progress": 1.0},
        ],
        files={
            "g" * 40: [{"name": "a.mkv", "size": 1000},
                       {"name": "sub/b.srt", "size": 10}],
            "b" * 40: [{"name": "c.mkv", "size": 1000},
                       {"name": "d.mkv", "size": 500}],
            "r" * 40: [{"name": "d.mkv", "size": 500}],
        })

    print("[1] dry_run：只报告，不动手")
    r = SG.resume_stranded(qb, dry_run=True)
    check(r["dry_run"] is True, "标了 dry_run")
    hashes = {x["hash"]: x for x in r["rows"]}
    check("s" * 40 not in hashes, "正在做种的种子不进候选")
    check(hashes["g" * 40]["ok"] is True, "齐的那个被判 ok",
          hashes["g" * 40])
    check(r["started"] == [], "dry_run 一个都没 start", r["started"])
    check(qb.starts() == [], "没发 start")

    print()
    print("[2/3] 缺文件、大小不对 → 不齐，且绝不 start")
    check(hashes["b" * 40]["ok"] is False, "缺文件被判不齐")
    check("缺文件" in hashes["b" * 40]["why"] or "大小" in hashes["b" * 40]["why"],
          "理由说清", hashes["b" * 40]["why"])
    mk(os.path.join(bad_dir, "d.mkv"), 500)
    bad2 = os.path.join(BASE, "data", "bad2")
    mk(os.path.join(bad2, "e.mkv"), 640)      # 大小对不上（qB 说 1000）
    qb2 = FakeQB(torrents=[{"hash": "e" * 40, "name": "大小不对", "state": "stoppedDL",
                            "save_path": bad2, "category": "movies",
                            "progress": 0.0}],
                 files={"e" * 40: [{"name": "e.mkv", "size": 1000}]})
    r2 = SG.resume_stranded(qb2, dry_run=False)
    check(r2["ready"] == 0 and qb2.starts() == [], "大小不符 → 不 start",
          (r2, qb2.starts()))

    print()
    print("[4] 刷流临时种跳过")
    check("r" * 40 not in hashes, "brush 分类不进候选")

    print()
    print("[5] apply：只点 ok 的那些")
    bad3 = os.path.join(BASE, "data", "bad3")      # 只有一个文件，另一个没下
    mk(os.path.join(bad3, "c.mkv"), 1000)
    qb3 = FakeQB(torrents=[
        {"hash": "g" * 40, "name": "齐的", "state": "pausedDL",
         "save_path": good_dir, "category": "movies", "progress": 0.0},
        {"hash": "b" * 40, "name": "缺文件的", "state": "stoppedDL",
         "save_path": bad3, "category": "movies", "progress": 0.0},
    ], files={
        "g" * 40: [{"name": "a.mkv", "size": 1000},
                   {"name": "sub/b.srt", "size": 10}],
        "b" * 40: [{"name": "c.mkv", "size": 1000},
                   {"name": "d.mkv", "size": 500}],
    })
    r3 = SG.resume_stranded(qb3, dry_run=False)
    check(r3["started"] == ["g" * 40], "只 start 了齐的那个", r3["started"])
    check(qb3.starts() == ["g" * 40], "真的只发了一次", qb3.starts())

    print()
    print("[6] progress=0 但盘上齐了 → 仍然认（最关键的一条）")
    check(hashes["g" * 40]["progress"] == 0.0, "这个种的 progress 就是 0")
    check(hashes["g" * 40]["ok"] is True, "照样判齐（靠文件系统不靠 progress）")

    print()
    print("[7] 服务端契约")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('path == "/api/seed/stranded"' in srv, "有 GET /api/seed/stranded")
    check('parsed.path == "/api/seed/stranded"' in srv, "有 POST /api/seed/stranded")
    post = srv.split('parsed.path == "/api/seed/stranded"', 1)[1].split(
        '"/api/seed/check"', 1)[0]
    check('dry_run=not bool(payload.get("apply"))' in post,
          "POST 默认 dry_run，要 apply 才动手")
    get_body = srv.split('path == "/api/seed/stranded"', 1)[1].split("return", 1)[0]
    check("dry_run=True" in get_body, "GET 永远只读")

    print("[8] seedpart：只做种盘上已有那部分")
    part_dir = os.path.join(BASE, "data", "part")
    mk(os.path.join(part_dir, "keep1.mkv"), 1000)
    mk(os.path.join(part_dir, "keep2.mkv"), 2000)
    mk(os.path.join(part_dir, "shot.jpg"), 300)      # 盘上 300，种里 800（大小不符）
    hpart = "p" * 40
    part_rows = [{"name": "keep1.mkv", "size": 1000},
                 {"name": "keep2.mkv", "size": 2000},
                 {"name": "shot.jpg", "size": 800},
                 {"name": "gone.jpg", "size": 500}]
    qb2 = FakeQB(torrents=[{"hash": hpart, "name": "只做种部分", "state": "stoppedUP",
                            "save_path": part_dir, "category": "movies",
                            "progress": 1.0}],
                 files={hpart: part_rows})
    old_client, old_torrent = SG._client, SG._torrent
    SG._client = lambda: qb2
    SG._torrent = lambda h: (qb2.torrents[0] if h == hpart else None)
    try:
        r = SG.fix(hpart, "seedpart")
        prio = [c for c in qb2.calls if c[0].endswith("/torrents/filePrio")]
        ids = (prio[0][1].get("id") if prio else "")
        check(r.get("ok") is True, "seedpart 返回 ok", r)
        check(r.get("skipped") == 2, "只把 2 个坏文件设成不下载", r.get("skipped"))
        check(ids == "2|3", "id 用 | 分隔且只含坏文件", ids)
        check(bool(prio) and prio[0][1].get("priority") == "0", "priority=0")
        check(qb2.starts() == [hpart], "设完不下载之后才 start", qb2.starts())
        qb3 = FakeQB(torrents=[{"hash": "q" * 40, "name": "全齐", "state": "stoppedUP",
                                "save_path": good_dir, "category": "movies",
                                "progress": 1.0}],
                     files={"q" * 40: [{"name": "a.mkv", "size": 1000},
                                       {"name": "sub/b.srt", "size": 10}]})
        SG._client = lambda: qb3
        SG._torrent = lambda h: qb3.torrents[0]
        r2 = SG.fix("q" * 40, "seedpart")
        check(r2.get("skipped") == 0, "文件全齐时 skipped=0", r2)
        check(not [c for c in qb3.calls if c[0].endswith("/torrents/filePrio")],
              "全齐时不打 filePrio")
        check(not qb3.starts(), "全齐时不 start（交给 resume_stranded）")
        # 护栏：一个文件都不在盘上时不许「只做种已有部分」（否则等于举空种骗流量）
        empty_dir = os.path.join(BASE, "data", "empty")
        os.makedirs(empty_dir, exist_ok=True)
        qb4 = FakeQB(torrents=[{"hash": "e" * 40, "name": "全丢", "state": "missingFiles",
                                "save_path": empty_dir, "category": "movies",
                                "progress": 1.0}],
                     files={"e" * 40: [{"name": "x.mkv", "size": 1000},
                                       {"name": "y.mkv", "size": 2000}]})
        SG._client = lambda: qb4
        SG._torrent = lambda h: qb4.torrents[0]
        r4 = SG.fix("e" * 40, "seedpart")
        check(r4.get("ok") is False, "文件全丢时拒绝 seedpart", r4)
        check("一个文件都不在盘上" in (r4.get("error") or ""), "拒绝理由说清", r4.get("error"))
        check(not [c for c in qb4.calls if c[0].endswith("/torrents/filePrio")],
              "拒绝时不动文件优先级")
        check(not qb4.starts(), "拒绝时不 start")
    finally:
        SG._client, SG._torrent = old_client, old_torrent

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
