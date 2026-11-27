# -*- coding: utf-8 -*-
"""一条命令把主要路径跑一遍（上线后 / 换域名后 / 大改之后都该跑）。

顺序故意按用户实际用下来的顺序：登录 → 首页 → 检查一次 → 刷流状态 → 任务面板
→ 库 → 发现页翻页 → 详情预取 → 播放一集（建会话/取分片/删会话）→ 再回看前面几个
接口是否还正常（互不干扰 + 没有泄漏）。

只读为主：唯一的写是「建一个播放会话再删掉」，以及「检查一次」触发的缓存刷新。
跑法：
    python tools/smoke.py                      # 默认打本机 8899（容器内）
    python tools/smoke.py --port 44881         # 打宿主机发布的端口
    python tools/smoke.py --port 44881 --no-play   # 不碰播放（只读，不给磁盘加压）

账号取 `FINDER_USER`/`FINDER_PASS` 环境变量，其次读 .env；都没配就只跑不需要登录的部分。
退出码：0 = 全过，1 = 有失败项。
"""
import argparse
import gzip
import http.client
import json
import os
import sys
import time
import io
import urllib.parse

HOST = ["127.0.0.1"]
PORT = [8899]
USER = [os.environ.get("FINDER_USER") or ""]
PASS = [os.environ.get("FINDER_PASS") or ""]
PLAY = [True]


def _env_file(path):
    """.env 里没有引号、KEY=VALUE 一行一条；找不到就当没有。"""
    out = {}
    try:
        with io.open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out
COOKIE = [""]
ROWS = []
SEEN = [False]          # 第一个请求到底通没通（通了之后就不再「一失败就整份退出」）
NOCONN = [0]            # 中途没通的请求数（超时/断开），收尾时报一句


def req(method, path, body=None, ctype="application/json", cookie=None, timeout=180):
    c = http.client.HTTPConnection(HOST[0], PORT[0], timeout=timeout)
    h = {}
    if cookie if cookie is not None else COOKIE[0]:
        h["Cookie"] = cookie if cookie is not None else COOKIE[0]
    h["Accept-Encoding"] = "gzip"
    if body is not None:
        h["Content-Type"] = ctype
    t0 = time.time()
    try:
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        SEEN[0] = True
    except OSError as exc:                    # ConnectionRefused / timeout / DNS
        # 第一个请求就不通：多半是端口/容器问题，直接给三条人话并退出。
        # 中途某一个请求不通（套件在跑、盘在忙时很常见）不能把整份体检结论丢掉 ——
        # 这份工具的价值就是「哪一步不对」，所以记一行、让下面那步自己判红。
        if not SEEN[0]:
            raise SystemExit(_conn_hint(exc, HOST[0], PORT[0]))
        NOCONN[0] += 1
        print("  ! %s %s 没通：%s（%.1fs）" % (method, path, type(exc).__name__,
                                          time.time() - t0))
        return 0, {}, b"", time.time() - t0
    data = r.read()
    hd = dict(r.getheaders())
    if (hd.get("Content-Encoding") or "").lower() == "gzip":
        try:
            data = gzip.decompress(data)
        except OSError:
            pass
    return r.status, hd, data, time.time() - t0


def jget(path, cookie=None, timeout=180):
    st, hd, data, dt = req("GET", path, cookie=cookie, timeout=timeout)
    try:
        return st, json.loads(data.decode()), dt
    except Exception:
        return st, None, dt


def check(cond, msg):
    ROWS.append(bool(cond))
    print(("  ✓ " if cond else "  ✗ ") + msg)


def login():
    if not (USER[0] and PASS[0]):
        return 0, ""
    body = urllib.parse.urlencode({"user": USER[0], "pass": PASS[0]})
    st, hd, _, _ = req("POST", "/login", body, ctype="application/x-www-form-urlencoded")
    ck = (hd.get("Set-Cookie") or "").split(";")[0]
    COOKIE[0] = ck
    return st, ck


def main():
    print("[1] 登录与首页")
    st, ck = login()
    if USER[0] and PASS[0]:
        check(st in (200, 302) and ck.startswith("mpj_token="), "登录拿到 Cookie（%s）" % st)
    else:
        print("  · 没配 FINDER_USER/FINDER_PASS，只跑不需要登录的部分")
    st, hd, page, dt = req("GET", "/")
    html = page.decode("utf-8", "replace")
    check(st == 200 and len(page) > 300000, "首页 %d 字节 / %.0fms" % (len(page), dt * 1000))
    for mark in ('id="rcPlan"', 'id="scopeTag"', 'const errText', 'function fmtDur'):
        check(mark in html, "首页含 %s" % mark)
    check((hd.get("Content-Encoding") or "") == "gzip", "首页 gzip（%s）" % hd.get("Content-Encoding"))

    print("[2] 检查一次（对账 + 找漏）")
    st, plan, dt = jget("/api/reconcile/plan?fresh=1")
    sm = (plan or {}).get("summary") or {}
    check(st == 200 and sm, "对账 200 / %.2fs" % dt)
    check(sm.get("a") == len((plan or {}).get("a") or []), "A 组计数与明细一致")
    check(sm.get("records") and sm.get("records") > 0, "记录数 %r" % sm.get("records"))
    qb_total = (plan or {}).get("qb_total") or sm.get("qb_total")
    seeds = sm.get("seeds")
    check(qb_total is None or seeds is None or qb_total >= seeds,
          "qB 总数 %r >= 对账种子 %r" % (qb_total, seeds))
    st, gaps, dt = jget("/api/scan/gaps?fresh=1")
    gs = (gaps or {}).get("summary") or {}
    check(st == 200 and gs, "找漏 200 / %.2fs" % dt)
    total = sum(int(x) for x in (gs.get("ingested") or 0, len((gaps or {}).get("unclaimed") or []),
                                 len((gaps or {}).get("manual") or []), gs.get("skipped") or 0))
    check(total <= int(gs.get("videos") or 0), "分桶之和 %d <= 视频数 %r" % (total, gs.get("videos")))

    print("[3] 刷流与任务面板")
    st, br, dt = jget("/api/brush/status")
    check(st == 200 and br is not None, "刷流状态 200 / %.2fs" % dt)
    disks = br.get("disks") or []
    if isinstance(disks, list) and disks:
        bad = [d for d in disks if (d.get("used") or 0) > (d.get("quota") or 0) * 1.3 + 1024 ** 3]
        check(not bad, "各盘已用不超配额太多（%d 块盘）" % len(disks))
    st, jobs, dt = jget("/api/jobs")
    check(st == 200 and isinstance(jobs, dict), "任务面板 200 / %.2fs" % dt)
    check((jobs.get("qbtotal") or 0) >= (jobs.get("total") or 0),
          "面板 qbtotal %r >= total %r" % (jobs.get("qbtotal"), jobs.get("total")))

    print("[4] 库与发现页")
    st, lib, dt = jget("/api/library")
    groups = (lib or {}).get("groups") or []
    check(st == 200 and bool(groups), "库 %d 组 / %.0fms" % (len(groups), dt * 1000))
    st, d1, dt1 = jget("/api/discover?p=1&count=20")
    check(st == 200 and (d1 or {}).get("items"), "发现页第 1 页 %d 条 / %.2fs"
          % (len((d1 or {}).get("items") or []), dt1))
    st, d2, dt2 = jget("/api/discover?p=1&count=20")
    # ★ 不要写成 `dt2 <= dt1`：两次都是命中缓存时都在 10~20ms 量级，抖动就能翻盘，
    #   工具会在healthy的系统上报红（我这一轮就跑出了 0.01s → 0.02s 的假失败）。
    #   这里只要求「第二次确实是缓存命中，并且仍然是快的那一档」。
    _fast = dt2 <= max(0.5, dt1 * 2)
    check(st == 200 and (d2 or {}).get("cached") is True and _fast,
          "同一页第二次命中缓存（%.2fs → %.2fs）" % (dt1, dt2))

    print("[5] 详情预取的 NDJSON 流")
    ids = ",".join("movie:%d" % (100 + i) for i in range(6))
    st, hd, data, dt = req("GET", "/api/tmdb/details?ids=" + ids, timeout=120)
    lines = [ln for ln in data.decode("utf-8", "replace").splitlines() if ln.strip()]
    check(st == 200 and len(lines) >= 6, "详情流 %d 行 / %.2fs" % (len(lines), dt))
    try:
        last = json.loads(lines[-1])
    except Exception:
        last = {}
    check(last.get("done") is True, "最后一行是 done（%r）" % (last or {}))

    print("[6] 播放一集（建会话 → 分片 → 删会话）")
    if not PLAY[0]:
        print("  · 按 --no-play 跳过")
        ROWS.append(True)
    st, tl, _ = (jget("/stream/api/list", timeout=60) if PLAY[0] else (0, [], 0))
    pick = None
    for t in (tl or []):
        if (t.get("progress") or 0) < 0.999:
            continue
        st2, fl, _ = jget("/stream/api/files?hash=" + t["hash"], timeout=60)
        for f in (fl or []):
            if str(f.get("name") or "").lower().endswith((".mp4", ".mkv", ".mov")) \
                    and (f.get("size") or 0) > 30 * 1024 * 1024:
                pick = (t["hash"], f["index"], f.get("name"))
                break
        if pick:
            break
    if not PLAY[0]:
        pass                      # ★ --no-play：上面只记了一行说明，这里绝不能去解 None
    elif not pick:
        check(True, "没有可播的样本（跳过，不算失败）")
    else:
        h, idx, name = pick
        body = json.dumps({"hash": h, "index": idx, "mode": "hls"})
        st, _, data, dt = req("POST", "/api/sessions", body, timeout=120)
        try:
            sess = json.loads(data.decode())
        except Exception:
            sess = {}
        sid = sess.get("sid")
        check(st == 200 and sid, "建会话 %s（%s）" % (sid, st))
        if sid:
            st, _, data, dt = req("GET", "/sv/%s/index.m3u8" % sid, timeout=180)
            check(st == 200 and b"#EXTM3U" in data, "playlist 200 / %.2fs" % dt)
            names = [ln.strip() for ln in data.decode("utf-8", "replace").splitlines()
                     if ln.strip() and not ln.startswith("#")]
            if names:
                seg = names[0]
                st, hd, data, dt = req("GET", seg if seg.startswith("/") else "/" + seg,
                                       timeout=180)
                check(st in (200, 206) and len(data) > 1000,
                      "首片 %d 字节 / %.2fs" % (len(data), dt))
            st, _, data, dt = req("DELETE", "/api/sessions/" + sid, timeout=60)
            check(st == 200, "删会话 %s" % st)

    print("[7] 收尾：前面的接口还正常吗")
    st, ping, _ = jget("/api/ping")
    org = (ping or {}).get("organizer") or {}
    check(st == 200 and org.get("ok") is True, "组织器健康（%r）" % (org.get("stages") or {}))
    st, plan2, dt = jget("/api/reconcile/plan")
    check(st == 200, "对账再来一次 200（%.2fs，缓存命中应更快）" % dt)
    st, br2, _ = jget("/api/brush/status")
    check(st == 200, "刷流状态再来一次 200")

    ok = sum(1 for r in ROWS if r)
    if NOCONN[0]:
        print("\n  · 其中 %d 个请求没通（超时/断开）：那几步算没跑成，"
              "不代表接口坏了" % NOCONN[0])
    print("\n通过 %d / %d" % (ok, len(ROWS)))
    return 0 if ok == len(ROWS) else 1


def resolve_port(explicit=None, env=None):
    """这次该连哪个端口。

    ★ 2026-11-21（第六十九轮）：默认值原来是容器内 8899，而这份工具的典型用法是
      **在宿主机上**跑（README 里那条 `python tools/smoke.py`）。于是照着文档敲的
      人第一条就 ConnectionRefused [WinError 10061]，看不出是「端口不对」还是
      「容器没起来」—— 我这一轮就自己踩了一次。现在按「显式参数 > .env 的
      FINDER_PORT > 宿主机发布端口 44881」取，容器内跑的人显式给 8899 即可。
    """
    if explicit:
        return int(explicit)
    val = ((env or {}).get("FINDER_PORT") or "").strip()
    if val.isdigit():
        return int(val)
    return 44881


def _conn_hint(exc, host, port):
    """连不上时把最可能的三种原因直接写出来，别让人对着 WinError 猜。"""
    return (
        "连不上 %s:%d（%s）。常见原因：\n"
        "  1) 端口不对：宿主机发布端口看 .env 的 FINDER_PORT（当前脚本用的是 %d），"
        "在容器里跑才是 8899\n"
        "  2) 容器没起来：docker compose ps 看 finder 是否 Up\n"
        "  3) 只听了别的地址：docker port finder 看发布到哪个地址"
        % (host, port, type(exc).__name__, port)
    )


def cli(argv=None):
    ap = argparse.ArgumentParser(description="finder 主路径体检（只读为主）")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=None,
                    help="默认取 .env 的 FINDER_PORT（宿主机发布端口，常见 44881）；"
                         "在容器里跑时用 8899")
    ap.add_argument("--no-play", action="store_true", help="不碰播放（建会话/取分片都不做）")
    ap.add_argument("--env", default=".env", help="账号从哪个 .env 读（默认 ./.env）")
    a = ap.parse_args(argv)
    env = _env_file(a.env)
    PORT[0] = resolve_port(a.port, env)
    HOST[0], PLAY[0] = a.host, (not a.no_play)
    USER[0] = USER[0] or env.get("FINDER_USER", "")
    PASS[0] = PASS[0] or env.get("FINDER_PASS", "")
    return main()


if __name__ == "__main__":
    raise SystemExit(cli())
