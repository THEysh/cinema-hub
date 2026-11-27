#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tracker 自愈的判定回归测试（纯函数，不碰 qB、不启容器）。

背景（2026-11-09 实测）：qB 的种里常带「伪 tracker」——
`https://cf.trackerslist.com/nohttp.txt` 这类**订阅清单链接**。它们永远不成功，
qB 对它们报 Connection refused / Host not found。旧判定是「任意一条 tracker
status=4 且命中网络关键词就算故障」，于是**好种被误判**：

    reannounce → 240 秒后仍坏 → stop/start 重建会话

每次 stop 期间都不在上传。实测两个种因此每小时被 bounce 多轮，60 分钟 64 行
日志，而它们真实的 tracker 状态一直是 1/2（正常）。

本测试锁住：
  1. 只有带 /announce 的 http(s)/udp 地址才参与自愈判定；
  2. 伪 tracker 的失败消息**不能**把好种判成坏种；
  3. 真 tracker 的 session / net 两类故障仍然要认出来（别修过头）。

跑法：  python tools/tests/test_tracker_heal.py
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import tracker_heal as th                                        # noqa: E402

PASSED = []
FAILED = []


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (f"  {detail}" if detail else ""))
    (PASSED if cond else FAILED).append(msg)


def fake_qb(trackers):
    """返回一个假的 qb_call：只认 /torrents/trackers，其余返回空列表。"""
    def call(path, form=None):
        if "/torrents/trackers" in path:
            return json.dumps(trackers, ensure_ascii=False)
        return "[]"
    return call


def tr(url, status=2, msg=""):
    return {"url": url, "status": status, "msg": msg}


JUNK = [
    "https://cf.trackerslist.com/nohttp.txt",
    "https://cf.trackerslist.com/all.txt",
    "https://cf.trackerslist.com/best.txt",
    "https://cf.trackerslist.com/http.txt",
]


def main():
    print("[1] 什么算 announce 地址")
    for u in ("udp://tracker.opentrackr.org:1337/announce",
              "http://nyaa.tracker.wf:7777/announce",
              "https://tracker.m-team.cc/announce?credential=abc",
              "https://example.com/announce.php",
              "http://x/announce/"):
        check(th._is_announce_url(u), "认 %s" % u[:52])
    for u in ("https://cf.trackerslist.com/nohttp.txt",
              "https://cf.trackerslist.com/all.txt",
              "** [DHT] **", "** [PeX] **", "** [LSD] **",
              "https://example.com/", "", "example.com/announce",
              "wss://example.com/announce"):
        check(not th._is_announce_url(u), "不认 %s" % (u or "(空)")[:52])

    print("\n[2] 伪 tracker 失败不能把好种判成坏种（本次修复的核心）")
    bad = [tr(u, 4, "Connection refused") for u in JUNK]
    good = [tr("udp://tracker.opentrackr.org:1337/announce", 2, "")]
    kind, msg, junk = th._bad_msg(fake_qb(good + bad), "a" * 40)
    check(kind == "", "只有伪 tracker 失败 → 不判定为故障", "kind=%r" % kind)
    check(len(junk) == 4, "伪 tracker 被单独列出来（供日志提示）", "junk=%d" % len(junk))

    # 真实 tracker 正常 + 伪 tracker 报 Host not found（实测那两条种的情形）
    bad2 = [tr(u, 4, "Host not found (non-authoritative)") for u in JUNK]
    kind, _, _ = th._bad_msg(fake_qb(good + bad2), "b" * 40)
    check(kind == "", "Host not found 的伪 tracker 同样忽略")

    print("\n[3] 真 tracker 的两类故障仍然要认出来")
    kind, msg, _ = th._bad_msg(
        fake_qb([tr("https://tracker.m-team.cc/announce?credential=x", 4,
                    "Connection timed out")]), "c" * 40)
    check(kind == "net", "唯一一条 tracker 超时 → net", "kind=%r" % kind)
    check("timed out" in msg.lower(), "带回原始消息", msg[:40])

    kind, _, _ = th._bad_msg(
        fake_qb([tr("https://tracker.m-team.cc/announce?credential=x", 5,
                    "You already are downloading the same torrent. "
                    "You may only leech from one location at a time.")]), "d" * 40)
    check(kind == "session", "重复下载提示 → session", "kind=%r" % kind)

    print("\n[3b] 「部分坏」不能算故障（本次修复的第二个根因）")
    # 实测：3 个零速种全是「部分坏」——ok=3~7 条、bad=1~13 条，没有一个是全坏。
    # 旧口径「任意一条失败就自愈」让它们被无限 reannounce / stop-start。
    mixed = [tr("udp://good.example:1337/announce", 2, ""),
             tr("udp://dead.example:1337/announce", 4, "Connection timed out")]
    kind, _, _ = th._bad_msg(fake_qb(mixed), "e" * 40)
    check(kind == "", "一条 good + 一条 dead → 不处置", "kind=%r" % kind)

    mixed2 = [tr("udp://good.example:1337/announce", 3, "Updating…"),
              tr("udp://dead.example:1337/announce", 4, "Host not found")]
    kind, _, _ = th._bad_msg(fake_qb(mixed2), "f" * 40)
    check(kind == "", "status 3（正在更新）也算好的", "kind=%r" % kind)

    all_dead = [tr("udp://d1.example:1337/announce", 4, "Connection refused"),
                tr("udp://d2.example:1337/announce", 4, "Host not found")]
    kind, msg, _ = th._bad_msg(fake_qb(all_dead), "g" * 40)
    check(kind == "net", "全部 tracker 都坏 → 才处置", "kind=%r" % kind)

    # 会话类不受这条限制：有一条说「重复下载」就够
    kind, _, _ = th._bad_msg(fake_qb([
        tr("udp://good.example:1337/announce", 2, ""),
        tr("https://tracker.m-team.cc/announce?credential=x", 5,
           "You already are downloading the same torrent.")]), "h" * 40)
    check(kind == "session", "有好的 tracker 也照样处理「重复下载」", "kind=%r" % kind)

    print("\n[4] 别的 tracker 错误不能触发自愈（unregistered / 审核中）")
    kind, _, _ = th._bad_msg(
        fake_qb([tr("https://tracker.m-team.cc/announce?credential=x", 4,
                    "torrent not registered")]), "e" * 40)
    check(kind == "", "未注册的种子不动（重启一百次也没用）", "kind=%r" % kind)
    kind, _, _ = th._bad_msg(
        fake_qb([tr("https://tracker.m-team.cc/announce?credential=x", 4, "")]), "f" * 40)
    check(kind == "", "空消息不判故障")

    print("\n[5] qB 抖动不能崩")
    def boom(path, form=None):
        raise RuntimeError("qB down")
    kind, msg, junk = th._bad_msg(boom, "g" * 40)
    check((kind, msg, junk) == ("", "", []), "读 tracker 失败时返回空判定")

    print("\n" + (f"全部通过（通过 {len(PASSED)}，失败 0）" if not FAILED
                  else f"失败 {len(FAILED)} 项（通过 {len(PASSED)}）"))
    for m in FAILED:
        print("   ✗ " + m)
    sys.stdout.flush()
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
