#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""播放会话（P2）：sid 注册表 + `/sv/<sid>/…` 别名路由 + POST/DELETE 接口。

为什么要有 sid（设计背景，别删）：
  以前「一集」的身份是 (种子 hash, 文件序号)，前端只能拼 `/hls/<hash>/<idx>?t=`，
  后端靠 URL 猜「这是不是同一次播放」。续播记忆、音轨/字幕选择、码率档位、连播
  预取、分享链接，每一样都要再往 URL 上加参数 —— 越加越乱，也没地方能回答
  「现在有几个人在看、各自看到哪」。P2 把它升级成会话：`POST /api/sessions` 换一个
  sid，之后所有播放请求都带 sid。**数据面一行没改**（(hash, idx) 仍是底层身份），
  旧路由 `/hls/…`、`/b/…` 继续可用 —— 只是多了一个控制面的把手。

这里锁住的行为：
  [1] sid 的生命周期：创建/复用/触碰/过期回收/上限淘汰；
  [2] playlist 重写的 base（/sv/<sid>/ 前缀 vs 老的 /hls/<hash>/<idx>/）；
  [3] `POST /api/sessions` 的入参校验（hash/index/mode），错的一律 4xx 不落表；
  [4] `DELETE /api/sessions/<sid>` 顺手停掉该集的 HLS 会话；
  [5] 过期 sid 取流回 410（可恢复的人话），不是 404 也不是 500；
  [6] finder 反代白名单里 /sv/ 与 /api/sids 必须被代理、且写请求也走反代。

跑法：python tools/tests/test_stream_sessions.py
"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_sid_"))
os.environ.setdefault("SUBDIR", tempfile.mkdtemp(prefix="mpj_sid_subs_"))

import streamer as S                                           # noqa: E402

PASSED = []
FAILED = []
H1 = "1" * 40
H2 = "2" * 40


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(detail)) if detail else ""))
    (PASSED if cond else FAILED).append(msg)


class FakeQB:
    """只实现 sid_create_api 用到的那几样。"""
    def __init__(self, files=None, torrent=None):
        self.files_map = files or {}
        self.torrent_map = torrent or {}

    def torrent(self, h):
        return self.torrent_map.get(h)

    def files(self, h):
        return self.files_map.get(h) or []


def files_of(n=3, size=1000):
    return [{"index": i, "name": "ep%02d.mkv" % (i + 1), "size": size, "progress": 1.0}
            for i in range(n)]


def req(port, path, method="GET", body=None, headers=None, timeout=10):
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        hdrs.setdefault("Content-Type", "application/json")
    r = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path),
                               data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def main():
    print("[1] sid 生命周期")
    S.SIDS.clear()
    a = S.sid_create(H1, 0, "hls", 12.0, True, "test", "UA/1")
    check(len(a["sid"]) == 16, "sid 是 16 位十六进制", a["sid"])
    b = S.sid_create(H1, 0, "hls")
    check(b["sid"] == a["sid"], "同一 (hash, idx, mode) 复用同一条会话")
    c = S.sid_create(H1, 1, "hls")
    check(c["sid"] != a["sid"], "换一集就是新会话")
    d = S.sid_create(H1, 0, "remux")
    check(d["sid"] != a["sid"], "同集不同通道是两条会话（hls / remux 互不干扰）")
    check(S.sid_touch(a["sid"])["reqs"] == 1, "touch 累加请求数")
    check(S.sid_touch("nope") is None, "touch 不存在的 sid 返回 None")
    lst = S.sid_list()
    check(len(lst) == 3, "列表里 3 条", [x["mode"] for x in lst])
    check(lst[0]["hls"] == "/sv/%s/index.m3u8" % lst[0]["sid"], "列表带取流地址")
    check(S.sid_drop(c["sid"]) is not None, "drop 成功")
    check(S.sid_drop(c["sid"]) is None, "重复 drop 返回 None")

    print("[2] 过期回收与上限淘汰")
    S.SIDS.clear()
    old = S.sid_create(H2, 0)
    with S.SID_LOCK:
        S.SIDS[old["sid"]]["touched"] = time.time() - S.SID_TTL - 5
    check(S.sid_gc() == 1, "超过 SID_TTL 的被回收")
    check(not S.sid_list(), "回收后列表为空")
    saved = S.patch_attr("SID_MAX", 3)
    try:
        S.SIDS.clear()
        for i in range(3):
            s = S.sid_create(H2, i)
            with S.SID_LOCK:                      # 让旧的比新的旧
                S.SIDS[s["sid"]]["touched"] = time.time() - 100 + i
        s4 = S.sid_create(H2, 9)
        check(len(S.SIDS) == 3, "到上限后仍然只有 3 条", len(S.SIDS))
        check(s4["sid"] in S.SIDS, "新会话说得进来（淘汰最久没动的）")
    finally:
        S.restore_attr(saved)
        S.SIDS.clear()

    print("[3] playlist 重写：base 决定分片地址前缀")
    pl = "#EXTM3U\n#EXTINF:2.0,\nseg00000.ts\n#EXTINF:2.0,\nseg00001.ts\n#EXT-X-ENDLIST\n"
    out = S.rewrite_playlist(pl, H1, 3, "/sv/abcd1234abcd1234")
    check("/sv/abcd1234abcd1234/seg00000.ts" in out and
          "/sv/abcd1234abcd1234/seg00001.ts" in out, "/sv/<sid>/ 前缀")
    check(H1 not in out, "会话路由下不再出现 hash")
    legacy = S.rewrite_playlist(pl, H1, 3)
    check(("/hls/%s/3/seg00000.ts" % H1) in legacy, "不传 base 时仍是老前缀")

    print("[4] POST /api/sessions 的入参校验")
    # ★ 拆包后 H 用的是 streamerlib.http 里那份 QB，必须一次改全（见 core.patch_attr）
    saved_qb = S.patch_attr(
        "QB", FakeQB({H1: files_of(3)}, {H1: {"name": "某剧", "progress": 0.42}}))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), S.H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        st, body = req(port, "/api/sessions", "POST",
                       {"hash": "zzz", "index": 0})
        check(st == 400, "hash 不是 40 位十六进制 → 400", st)
        check(b"hash" in body, "错误话术点名 hash")

        st, body = req(port, "/api/sessions", "POST", {"hash": H1, "index": "x"})
        check(st == 400, "index 不是整数 → 400", st)

        st, body = req(port, "/api/sessions", "POST", {"hash": H1, "mode": "dash"})
        check(st == 400, "未知 mode → 400", st)

        st, body = req(port, "/api/sessions", "POST", {"hash": H1, "index": 9})
        check(st == 404, "文件序号越界 → 404", st)

        st, body = req(port, "/api/sessions", "POST", {"hash": H2, "index": 0})
        check(st == 404, "qB 里没有的种子 → 404", st)

        st, body = req(port, "/api/sessions", "POST",
                       {"hash": H1, "index": 1, "mode": "hls", "t": 30, "client": "phone"})
        d = json.loads(body)
        check(st == 200 and d["ok"], "正常创建 200", st)
        sid = d["sid"]
        check(len(sid) == 16, "返回 sid", sid)
        check(d["hls"] == "/sv/%s/index.m3u8" % sid, "返回 hls 地址")
        check(d["remux"] == "/sv/%s/b" % sid, "返回 remux 地址")
        check(d["session"]["start"] == 30.0, "起点被记住", d["session"]["start"])
        check(d["session"]["name"] == "ep02.mkv", "带文件名")
        check(d["session"]["client"] == "phone", "带客户端标记")

        st, body = req(port, "/api/sessions", "POST", {"hash": H1, "index": 1})
        check(json.loads(body)["sid"] == sid, "重复创建复用同一个 sid")

        print("[5] GET /api/sids 与 /sv/<sid> 信息")
        st, body = req(port, "/api/sids")
        lst = json.loads(body)
        check(st == 200 and any(x["sid"] == sid for x in lst), "/api/sids 列出会话")

        st, body = req(port, "/api/sessions")
        check(st == 200 and isinstance(json.loads(body), list),
              "/api/sessions 仍是列表（老契约没改）")

        st, body = req(port, "/sv/%s" % sid)
        info = json.loads(body)
        check(st == 200 and info["session"]["sid"] == sid, "/sv/<sid> 回会话详情")
        check(info["session"]["torrent"] == "某剧", "详情里带种子名")
        check(info["hls"] == "/sv/%s/index.m3u8" % sid, "详情里带取流地址")

        print("[6] 过期 / 不存在的 sid：410 + 人话（可重新开一条，不是永久失败）")
        st, body = req(port, "/sv/0000000000000000/index.m3u8")
        check(st == 410, "过期 sid 取 playlist → 410", st)
        check("重新打开" in body.decode("utf-8", "replace"), "话术告诉用户怎么办",
              body.decode("utf-8", "replace")[:60])
        st, body = req(port, "/sv/0000000000000000/b")
        check(st == 410, "过期 sid 取 /b → 410", st)
        st, body = req(port, "/sv/0000000000000000")
        check(st == 410, "过期 sid 查详情 → 410", st)

        print("[7] DELETE /api/sessions/<sid>")
        S.HLS_SESS.clear()
        # 这一集的分片目录得是真目录：删会话必须把它收掉，否则 /tmp/hls 里
        # 会留下没人认领的垃圾（第二十五轮实测：删两条会话剩 2 个僵尸 + 2 个目录）
        hdir = os.path.join(tempfile.mkdtemp(prefix="hls-sess-"), "cccc_1_0_0")
        os.makedirs(hdir, exist_ok=True)
        with open(os.path.join(hdir, "seg00000.ts"), "wb") as fh:
            fh.write(b"x" * 1024)

        class P:
            waited = False

            def poll(self):
                return None

            def kill(self):
                P.killed = True

            def wait(self, timeout=None):
                P.waited = True
                return 0
        p = P()
        P.killed = False
        S.HLS_SESS[S._hls_pref(H1, 1) + "0_0_0"] = {"proc": p, "dir": hdir,
                                                    "at": time.time()}
        st, body = req(port, "/api/sessions/%s" % sid, "DELETE")
        d = json.loads(body)
        check(st == 200 and d["ok"], "删除成功 200", st)
        check(d["hls_stopped"] == 1, "顺手停掉该集的 HLS 会话", d["hls_stopped"])
        check(P.killed is True, "ffmpeg 进程被 kill")
        check(P.waited is True, "并且 wait 了（不收尸会变僵尸）")
        check(not os.path.exists(hdir), "分片目录被收掉（不留孤儿）")
        check(S.sid_list() == [], "会话表里没了")
        st, body = req(port, "/api/sessions/%s" % sid, "DELETE")
        check(st == 404, "再删一次 → 404", st)
        st, body = req(port, "/sessions/xx", "DELETE")
        check(st == 404, "无关路径的 DELETE → 404（不是 501 HTML）", st)
    finally:
        srv.shutdown()
        srv.server_close()
        S.restore_attr(saved_qb)
        S.SIDS.clear()

    print("[8] finder 反代的接线（静态断言，防止以后被删掉）")
    src = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('"/sv/"' in src, "反代白名单含 /sv/（会话取流）")
    check('"/api/sids"' in src, "反代白名单含 /api/sids")
    check("def do_DELETE" in src, "finder 支持 DELETE 并转给 streamer")
    check("is_stream_path(parsed.path)" in src, "写请求（POST）也走反代")
    check('"/api/meta"' not in src.split("_STREAM_EXACT")[1].split(")")[0],
          "白名单里没有 /api/meta（那是 finder 自己的）")

    print("")
    print("%s（通过 %d，失败 %d）" % ("全部通过" if not FAILED else "有失败项",
                                  len(PASSED), len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
