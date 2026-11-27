# -*- coding: utf-8 -*-
"""tracker 会话自愈（tools/tracker_heal.py）—— 2026-11-25 的缺陷。

这个模块每 180 秒自己动手改 qB 的状态（reannounce / stop / start），所以它犯错
的代价是「用户正在下的东西被停掉」。这里钉住三件事：

  1. **自愈自己停掉的种，必须自己启动回来**。以前 `_bounce()` 里 start 一失败
     （qB 抖动/重启），种就停在 stoppedDL，而 stoppedDL 在 _FROZEN_STATES 里
     （保护用户手动停的种），下一轮直接被跳过 —— 下载停在半路，日志只有一行
     「处置失败」。
  2. 判定口径：只要还有一条 announce tracker 是好的就不许动（伪 tracker /
     死掉的 UDP tracker 会让好种被反复 stop-start）。
  3. 没钉边缘 IP（TRACKER_EDGE_IPS 为空）时，探不到 IP 不能当成「被墙」。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import tracker_heal as TH                                        # noqa: E402

PASSED, FAILED = [], []

OK_TRACKER = {"url": "https://tracker.m-team.cc/announce/x", "status": 2, "msg": ""}
JUNK = {"url": "https://cf.trackerslist.com/nohttp.txt", "status": 4,
        "msg": "Connection refused"}
SESSION = {"url": "https://tracker.m-team.cc/announce/x", "status": 5,
           "msg": "You already are downloading the same torrent. You may only leech from one location at a time."}
NET_BAD = {"url": "udp://dead.example.org:1337/announce", "status": 4,
           "msg": "Connection timed out"}


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


class Stop(BaseException):
    """打断 _loop 的 while True（用 BaseException 才不会被它自己的 except 吃掉）。"""


class Clock(object):
    def __init__(self, limit_rounds=1, hook=None):
        self.t = 1e7            # 必须远大于 COOLDOWN(1800)，否则第一轮全被冷却挡住
        self.limit = limit_rounds
        self.rounds = 0
        self.sleeps = []
        self.hook = hook        # 每轮结束时回调 hook(已跑轮数)，用来模拟「两轮之间世界变了」

    def time(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s
        if s >= TH.HEAL_SEC - 0.001:                 # 这是「一整轮结束」的那次 sleep
            self.rounds += 1
            if self.hook:
                self.hook(self.rounds)
            if self.rounds >= self.limit:
                raise Stop()


class FakeQB(object):
    """尽量贴近 qB 的行为：stop 之后状态变 stoppedDL，start 之后变 downloading。"""

    def __init__(self, torrents, trackers):
        self.torrents = torrents
        self.trackers = trackers
        self.calls = []
        self.fail_start = 0
        self.fail_stop = 0
        self.bad_info = None      # 设成 dict 就模拟 qB 回「不是列表」的响应

    def _state(self, h, st):
        for t in self.torrents:
            if t.get("hash") == h:
                t["state"] = st

    def __call__(self, path, params=None):
        params = params or {}
        self.calls.append((path, dict(params)))
        if path == "/api/v2/torrents/info":
            return json.dumps(self.bad_info if self.bad_info is not None else self.torrents)
        if path.startswith("/api/v2/torrents/trackers"):
            h = path.split("hash=", 1)[-1]
            return json.dumps(self.trackers.get(h, []))
        if path == "/api/v2/torrents/stop":
            if self.fail_stop > 0:
                self.fail_stop -= 1
                raise RuntimeError("qB 超时")
            self._state(params.get("hashes"), "stoppedDL")
            return ""
        if path == "/api/v2/torrents/start":
            if self.fail_start > 0:
                self.fail_start -= 1
                raise RuntimeError("qB 5xx")
            self._state(params.get("hashes"), "downloading")
            return ""
        if path == "/api/v2/torrents/reannounce":
            return ""
        raise AssertionError("意外的 qB 调用：" + path)

    def kinds(self):
        return [p.rsplit("/", 1)[-1] for p, _ in self.calls if not p.startswith(
            "/api/v2/torrents/trackers") and not p.endswith("/info")]


def drive(qb, rounds=1, edge="", pinned=False, hook=None):
    """跑 rounds 轮 _loop，返回日志行。hook(轮数) 在每轮结束时被调用。"""
    old_time, old_edge, old_ok = TH.time, TH.EDGE_PINNED, TH._edge_ok
    clock = Clock(rounds, hook)
    logs = []
    TH.time = clock
    TH.EDGE_PINNED = pinned
    TH._edge_ok = lambda: edge
    try:
        TH._loop(qb, logs.append)
    except Stop:
        pass
    finally:
        TH.time, TH.EDGE_PINNED, TH._edge_ok = old_time, old_edge, old_ok
    return logs, clock


def torrent(h, state="downloading", dlspeed=0, upspeed=0, name="某片"):
    return {"hash": h, "state": state, "dlspeed": dlspeed, "upspeed": upspeed, "name": name}


def main():
    print("[1] _is_announce_url：只认真的 announce 端点")
    A = TH._is_announce_url
    check(A("https://tracker.m-team.cc/announce/abcdef") is True, "https + /announce")
    check(A("http://x/announce.php") is True, "announce.php")
    check(A("udp://tracker.example.org:6969/announce") is True, "udp announce")
    check(A("https://x/announce?credential=abc") is True, "带 query 也算")
    check(A("https://cf.trackerslist.com/nohttp.txt") is False, "订阅清单链接不算")
    check(A("** [DHT] **") is False and A("** [PeX] **") is False, "占位行不算")
    check(A("") is False, "空串不算")
    check(A("wss://x/announce") is False, "非 http/udp 不算")

    print()
    print("[2] _bad_msg：判定口径（有好的 tracker 就不许动）")
    qb = FakeQB([], {"a": [SESSION], "b": [NET_BAD], "c": [OK_TRACKER, NET_BAD],
                     "d": [OK_TRACKER, JUNK], "e": [JUNK, JUNK]})
    kind, msg, junk = TH._bad_msg(qb, "a")
    check(kind == "session" and "already" in msg.lower(), "重复下载会话 → session", (kind, msg))
    kind, msg, junk = TH._bad_msg(qb, "b")
    check(kind == "net" and "timed out" in msg.lower(), "全部坏且是网络错误 → net", (kind, msg))
    kind, msg, junk = TH._bad_msg(qb, "c")
    check(kind == "", "还有一条好的 → 不动（好种不许被反复 stop/start）", (kind, msg))
    kind, msg, junk = TH._bad_msg(qb, "d")
    check(kind == "" and junk == ["https://cf.trackerslist.com/nohttp.txt"],
          "伪 tracker 不参与判定，只报告", (kind, junk))
    kind, msg, junk = TH._bad_msg(qb, "e")
    check(kind == "" and len(junk) == 1, "伪 tracker 去重", junk)

    class Broken(object):
        def __call__(self, *a, **k):
            raise RuntimeError("qB 抖了")

    check(TH._bad_msg(Broken(), "a") == ("", "", []), "qB 抖动 → 当没毛病，下一轮再看")

    print()
    print("[3] 在动的种、用户停掉的种：一律不碰")
    qb = FakeQB([torrent("aa", dlspeed=1024)], {"aa": [SESSION]})
    logs, _ = drive(qb, 1)
    check(qb.kinds() == [], "有下载速度的种不动", qb.kinds())

    qb = FakeQB([torrent("bb", state="stoppedDL")], {"bb": [SESSION]})
    logs, _ = drive(qb, 1)
    check(qb.kinds() == [], "用户手动停的种不动（不替用户 resume）", qb.kinds())

    qb = FakeQB([torrent("cc", state="pausedUP")], {"cc": [SESSION]})
    logs, _ = drive(qb, 1)
    check(qb.kinds() == [], "pausedUP 也不动", qb.kinds())

    print()
    print("[4] 会话类故障：stop → start，且 30 分钟内不再动它")
    qb = FakeQB([torrent("dd")], {"dd": [SESSION]})
    logs, clock = drive(qb, 1)
    check(qb.kinds() == ["stop", "start"], "先 stop 再 start", qb.kinds())
    check(any("重复下载" in m for m in logs), "日志说清了原因", logs[:2])
    check(qb.torrents[0]["state"] == "downloading", "最后是被启动的")

    qb = FakeQB([torrent("dd")], {"dd": [SESSION]})
    qb.fail_start = 0
    logs, clock = drive(qb, 2)                       # 两轮：第一轮修完，第二轮处在冷却里
    check(qb.kinds() == ["stop", "start"], "冷却期内不重复 stop/start", qb.kinds())

    print()
    print("[5] 网络类故障：先 reannounce（无损），仍坏才 stop/start")
    qb = FakeQB([torrent("ee")], {"ee": [NET_BAD]})
    logs, clock = drive(qb, 1)                       # 未钉 IP：探不到不算被墙
    check(qb.kinds() == ["reannounce"], "第一轮只 reannounce", qb.kinds())
    check(any("已 reannounce" in m for m in logs), "日志说明 240 秒后仍坏才升级", logs)

    qb = FakeQB([torrent("ee")], {"ee": [NET_BAD]})
    logs, clock = drive(qb, 3)                       # 3 轮 ≈ 360 秒 > REANN_WAIT
    check(qb.kinds() == ["reannounce", "stop", "start"], "仍坏才升级到 stop/start", qb.kinds())
    check(any("reannounce 后仍坏" in m for m in logs), "升级时日志写明")

    qb = FakeQB([torrent("ff")], {"ff": [NET_BAD]})
    logs, clock = drive(qb, 2, edge="", pinned=True)
    check(qb.kinds() == [], "钉了 IP 但全不可达 → 只报警不动手", qb.kinds())
    check(any("全部不可达" in m for m in logs), "报的是「IP 可能被墙，要人工换」", logs)

    qb = FakeQB([torrent("gg")], {"gg": [NET_BAD]})
    logs, clock = drive(qb, 1, edge="104.21.1.1", pinned=True)
    check(qb.kinds() == ["reannounce"], "钉了 IP 且可达 → 正常自愈", qb.kinds())
    check(any("104.21.1.1" in m for m in logs), "日志里有那个 IP", logs)

    print()
    print("[6] _bounce：stop 失败也要 start；start 连败两次要抛明确错误")
    calls = []

    def qb_call(path, params=None):
        calls.append(path.rsplit("/", 1)[-1])

    old_time = TH.time
    TH.time = Clock(1)
    try:
        TH.BOUNCE_GAP = 0
        TH._bounce(qb_call, "hh")
        check(calls == ["stop", "start"], "正常路径：stop → start", calls)

        calls[:] = []

        def qb_call_stop_fail(path, params=None):
            calls.append(path.rsplit("/", 1)[-1])
            if path.endswith("/stop"):
                raise RuntimeError("qB 超时")

        check(TH._bounce(qb_call_stop_fail, "ii") is True, "stop 失败也照样去 start")
        check(calls == ["stop", "start"], "start 仍然发出去了", calls)

        calls[:] = []
        tries = {"n": 0}

        def qb_call_start_flaky(path, params=None):
            calls.append(path.rsplit("/", 1)[-1])
            if path.endswith("/start"):
                tries["n"] += 1
                if tries["n"] == 1:
                    raise RuntimeError("qB 5xx")

        check(TH._bounce(qb_call_start_flaky, "jj") is True, "start 抖一次 → 重试成功")
        check(tries["n"] == 2, "确实重试了一次", tries["n"])

        def qb_call_start_dead(path, params=None):
            if path.endswith("/start"):
                raise RuntimeError("qB 5xx")

        try:
            TH._bounce(qb_call_start_dead, "kk")
            check(False, "start 连败两次应当抛异常")
        except RuntimeError as exc:
            txt = str(exc)
            check("手动 resume" in txt and "停着" in txt, "错误信息写明「它还停着，要手动 resume」", txt)
    finally:
        TH.time = old_time

    print()
    print("[7] 自愈自己停掉的种，下一轮必须自己救回来（本轮的核心回归）")
    qb = FakeQB([torrent("ll")], {"ll": [SESSION]})
    qb.fail_start = 2                                 # _bounce 的两次尝试都失败
    logs, clock = drive(qb, 1)
    check(qb.kinds() == ["stop", "start", "start"],
          "stop 之后 start 只试两次就不再打 qB", qb.kinds())
    check(qb.torrents[0]["state"] == "stoppedDL", "第一轮结束时它确实停着（这就是以前的死局）")
    check(any("下一轮再试" in m for m in logs), "日志说了下一轮再试", logs[:4])

    qb = FakeQB([torrent("ll")], {"ll": [SESSION]})
    qb.fail_start = 2
    logs, clock = drive(qb, 2)
    check("start" in qb.kinds()[2:], "第二轮把它启动了", qb.kinds())
    check(qb.torrents[0]["state"] == "downloading", "最终是运行状态")
    check(any("本轮已重新启动" in m for m in logs), "日志写明救了回来", logs[-3:])

    print()
    print("[8] 我们停掉之后用户自己按了暂停：不许替他启动")
    qb = FakeQB([torrent("nn")], {"nn": [SESSION]})
    qb.fail_start = 2                                  # 第一轮：stop 成功，start 两次都失败

    def user_pauses(n):
        if n == 1:                                     # 轮间：用户手动点了暂停
            qb.torrents[0]["state"] = "pausedDL"
            qb.fail_start = 0

    logs, clock = drive(qb, 3, hook=user_pauses)
    check(qb.kinds() == ["stop", "start", "start"],
          "第二轮没有再去 start（暂停是用户的意思表示）", qb.kinds())
    check(qb.torrents[0]["state"] == "pausedDL", "暂停状态原样保持", qb.torrents[0]["state"])
    check(any("被手动暂停" in m for m in logs), "日志记了一笔「不再自动启动」", logs[-4:])
    check(not any("本轮已重新启动" in m for m in logs), "没有替用户启动")

    print()
    print("[9] qB 回了个 dict（不是列表）：线程不许被打死")
    qb = FakeQB([torrent("oo")], {"oo": [SESSION]})
    qb.bad_info = {"error": "internal"}               # /torrents/info 回 dict
    logs, clock = drive(qb, 2)
    check(any("种子列表不是列表" in m for m in logs), "记一行日志并跳过本轮", logs[:2])
    check(qb.kinds() == [], "没有去动任何种（也说明第二轮还活着）", qb.kinds())

    qb = FakeQB([torrent("pp")], {"pp": {"error": "internal"}})
    logs, clock = drive(qb, 2)
    check(qb.kinds() == [], "trackers 回 dict 也不崩、不动手", qb.kinds())

    print()
    print("[10] 伪 tracker 只提示一次")
    qb = FakeQB([torrent("mm")], {"mm": [OK_TRACKER, JUNK]})
    logs, clock = drive(qb, 2)
    n = len([m for m in logs if "不是 announce 地址" in m])
    check(n == 1, "同一个种只提示一次（两轮）", n)
    check(qb.kinds() == [], "有好的 tracker → 不动手", qb.kinds())


try:
    main()
finally:
    pass

print()
if FAILED:
    print("ok=0 fail=%d" % len(FAILED))
    print("失败项：%r" % (FAILED,))
    sys.exit(1)
print("ok=%d fail=0" % len(PASSED))
