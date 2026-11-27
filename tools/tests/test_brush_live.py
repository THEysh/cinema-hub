"""刷流页「实时带宽」：qB 总速度 + 刷流/其他拆分 + 10 分钟曲线。

背景（2026-11-09，用户提出）：
    「显示当前 qB 的总下载/上传的速度」。原来页面上只有四张累计卡（站方上传、
    分享率、本机累计、刷流占用），全是**只涨不动的总量**——看不出这一秒在不在传，
    也看不出「关掉开关之后下载到底停没停」。

本测试盯住六件事：
    1. 头条速度取 `server_state` 的瞬时总量，不是逐种 `upspeed` 相加
       （实测同一刻两者差 30%，拿平滑值当总速度会和 qB 网页页脚对不上）；
    2. 刷流 / 其他的拆分只认 tag **精确等于** `brush`（`brushpaused` 不算）；
    3. 「其他」= 头条 − 刷流，且钳到 0，保证三个数能对上；
    4. 状态计数：seeding / downloading / paused 各归各位（stoppedDL 是暂停，
       checkingDL 是在下载）；
    5. 曲线只在**真拉了一次 qB** 时记一个点（命中缓存不记），120 点截断，
       断档超过 60 秒清空重来（不能拉一条假直线跨过没人看页面的那段时间）；
    6. qB 不可达时不写坏数据（曲线不动、ok=False）。

跑法：python tools/tests/test_brush_live.py
"""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="mpj_brushlive_")
os.environ["STATE_DIR"] = TMP

import brush           # noqa: E402

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print("  ✓   %s" % name)
    else:
        fail += 1
        print("  FAIL %s%s" % (name, ("  ← " + str(detail)) if detail else ""))


def tor(state, up=0, dl=0, tags="", size=1 << 30):
    return {"state": state, "upspeed": up, "dlspeed": dl, "tags": tags, "size": size}


class FakeQB:
    """只答 `sync/maindata` 和 `torrents/info`，其余照旧抛错。"""

    def __init__(self, ss=None, torrents=None):
        self.ss = ss if ss is not None else {}
        self.torrents = torrents or {}
        self.maindata_calls = 0
        self.fail = False

    def call(self, path, form=None):
        if "sync/maindata" in path:
            self.maindata_calls += 1
            if self.fail:
                raise RuntimeError("qB 挂了")
            return json.dumps({"server_state": self.ss, "torrents": self.torrents})
        if "torrents/info" in path:
            return json.dumps(list(self.torrents.values()))
        return ""


SS = {
    "alltime_ul": 457510481112, "alltime_dl": 2444064738571,
    "up_info_data": 108248835243, "dl_info_data": 233151096546,
    # 瞬时总量：故意不等于下面逐种之和（1 000 000 / 40 000），模拟 qB 的两种口径
    "up_info_speed": 1_284_734, "dl_info_speed": 90_000,
    "up_rate_limit": 0, "dl_rate_limit": 4 * 1024 * 1024,
    "total_peer_connections": 34,
}

TORRENTS = {
    # 刷流：一个下完在做种、一个还在下
    "b1": tor("uploading", up=600_000, tags="brush"),
    "b2": tor("downloading", up=100_000, dl=60_000, tags="brush"),
    # 引擎暂停的种：带 brushpaused，速度必须是 0 且算「暂停」
    "b3": tor("stoppedDL", tags="brush, brushpaused"),
    # 用户自己下的片：也在做种上传，但不是刷流
    "u1": tor("stalledUP", up=300_000, tags=""),
    "u2": tor("checkingDL", tags=""),
    # 两个 tag 混一起，必须精确匹配才算刷流
    "u3": tor("uploading", up=0, tags="tv,brush"),
}


def reset(qb=None, hist=None):
    brush._qb = qb or FakeQB(SS, TORRENTS)
    brush._OV_CACHE.update({"ts": 0.0, "data": None})
    brush._SPEED_HIST[:] = list(hist or [])


def main():
    src = open(os.path.join(ROOT, "brush.py"), encoding="utf-8").read()
    html = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()

    print("[1] 头条速度取 server_state 的瞬时总量，不是逐种和")
    reset()
    d = brush._qb_allstats()
    check("ok", d.get("ok") is True, d)
    check("上传用 ss.up_info_speed", d["up_speed"] == 1_284_734, d["up_speed"])
    check("下载用 ss.dl_info_speed", d["dl_speed"] == 90_000, d["dl_speed"])
    check("不是逐种相加(1 000 000)", d["up_speed"] != 1_000_000, d["up_speed"])

    print("\n[2] 刷流 / 其他 拆分只认 tag 精确等于 brush")
    # 逐种刷流：up = 600000 + 100000 = 700000；dl = 60000
    check("刷流上传 = 逐种之和", d["brush_up_speed"] == 700_000, d["brush_up_speed"])
    check("刷流下载 = 逐种之和", d["brush_dl_speed"] == 60_000, d["brush_dl_speed"])
    check("其他 = 头条 - 刷流（上传）",
          d["other_up_speed"] == 1_284_734 - 700_000, d["other_up_speed"])
    check("其他 = 头条 - 刷流（下载）",
          d["other_dl_speed"] == 90_000 - 60_000, d["other_dl_speed"])
    check("tags=b' tv,brush' 也算刷流（按逗号切分）",
          d["brush_up_speed"] == 700_000, d["brush_up_speed"])

    print("\n[3] 逐种刷流超过头条时「其他」钳到 0（不能出负数）")
    reset(FakeQB({"up_info_speed": 10_000, "dl_info_speed": 0},
                 {"b1": tor("uploading", up=500_000, dl=9_000, tags="brush")}))
    d = brush._qb_allstats()
    check("刷流上传被钳到头条值", d["brush_up_speed"] == 10_000, d["brush_up_speed"])
    check("其他上传 = 0", d["other_up_speed"] == 0, d["other_up_speed"])
    check("其他下载 = 0", d["other_dl_speed"] == 0, d["other_dl_speed"])

    print("\n[4] 计数：做种 / 下载中 / 暂停 各归各位")
    reset()
    d = brush._qb_allstats()
    # uploading: b1, u3；stalledUP: u1 → 3 个在做种，其中 b1 与 u3(tv,brush) 是刷流
    check("做种 3 个", d["seeding"] == 3, d["seeding"])
    check("其中刷流 2 个", d["seeding_brush"] == 2, d["seeding_brush"])
    # downloading: b2；checkingDL: u2 → 2 个在下载，其中 b2 是刷流
    check("下载中 2 个", d["downloading"] == 2, d["downloading"])
    check("其中刷流 1 个", d["downloading_brush"] == 1, d["downloading_brush"])
    check("暂停 1 个（stoppedDL 算暂停）", d["paused"] == 1, d["paused"])
    check("总数 6", d["total"] == 6, d["total"])
    check("连接数从 server_state 取", d["conns"] == 34, d["conns"])
    check("全局限速（下载 4MB/s）", d["dl_limit"] == 4 * 1024 * 1024, d["dl_limit"])
    check("全局限速（上传不限 = 0）", d["up_limit"] == 0, d["up_limit"])

    print("\n[5] server_state 缺字段时退回逐种相加（老版本 qB）")
    reset(FakeQB({"alltime_ul": 1}, {"b1": tor("uploading", up=111, dl=22, tags="brush")}))
    d = brush._qb_allstats()
    check("上传回退到逐种和", d["up_speed"] == 111, d["up_speed"])
    check("下载回退到逐种和", d["dl_speed"] == 22, d["dl_speed"])

    print("\n[6] 4 秒缓存：命中缓存不重复打 qB，也不再记点")
    reset(FakeQB(SS, TORRENTS))
    qb = brush._qb
    brush._qb_allstats()
    n1 = qb.maindata_calls
    brush._qb_allstats()
    check("4 秒内第二次命中缓存", qb.maindata_calls == n1, (n1, qb.maindata_calls))
    check("缓存命中不追加曲线点", len(brush._SPEED_HIST) == 1, brush._SPEED_HIST)
    # 手动把缓存时间戳推老，模拟 5 秒后的下一次轮询
    brush._OV_CACHE["ts"] -= 5
    brush._qb_allstats()
    check("过期后重新读 qB", qb.maindata_calls == n1 + 1, qb.maindata_calls)
    check("曲线长到 2 个点", len(brush._SPEED_HIST) == 2, brush._SPEED_HIST)
    check("点里存的是 [ts, 下载, 上传]",
          brush._SPEED_HIST[-1][1] == 90_000 and brush._SPEED_HIST[-1][2] == 1_284_734,
          brush._SPEED_HIST[-1])

    print("\n[7] 曲线：120 点截断；断档超 60 秒清空重来")
    # 先造 119 个点，最后一个点的 ts 设成「刚刚」，这样下一次采样算连续
    hist = [[i, 0, i] for i in range(119)]
    hist[-1][0] = time.time()
    reset(FakeQB(SS, TORRENTS), hist=hist)
    brush._qb_allstats()
    check("加到 120 点", len(brush._SPEED_HIST) == 120, len(brush._SPEED_HIST))
    brush._OV_CACHE["ts"] -= 5
    brush._qb_allstats()
    check("超过 120 点后从头截断", len(brush._SPEED_HIST) == 120, len(brush._SPEED_HIST))
    check("最新的点在末尾",
          brush._SPEED_HIST[-1][2] == 1_284_734, brush._SPEED_HIST[-1])

    reset(FakeQB(SS, TORRENTS), hist=[[time.time() - 3600, 5, 5]])
    brush._qb_allstats()
    check("断档 1 小时后清空（不留假直线）",
          len(brush._SPEED_HIST) == 1 and brush._SPEED_HIST[0][2] == 1_284_734,
          brush._SPEED_HIST)

    print("\n[8] qB 不可达：ok=False，曲线和缓存都不被写坏")
    reset(FakeQB(SS, TORRENTS), hist=[[time.time(), 1, 2]])
    brush._qb.fail = True
    d = brush._qb_allstats()
    check("返回 ok=False", d == {"ok": False}, d)
    check("曲线没动", len(brush._SPEED_HIST) == 1, brush._SPEED_HIST)

    print("\n[9] status() 把这些字段一起下发")
    reset(FakeQB(SS, TORRENTS))
    brush._cfg.update(dict(brush.DEFAULTS))
    brush._state["items"] = {}
    st = brush.status()
    qb = st.get("qb") or {}
    check("有 qb.dl_speed", "dl_speed" in qb, list(qb))
    check("有 qb.up_speed", "up_speed" in qb, list(qb))
    check("有刷流拆分", "brush_up_speed" in qb and "other_up_speed" in qb, list(qb))
    check("有 speed_hist", isinstance(st.get("speed_hist"), list), type(st.get("speed_hist")))
    check("speed_hist 是 [[ts,dl,up]]",
          bool(st["speed_hist"]) and len(st["speed_hist"][-1]) == 3, st.get("speed_hist"))

    print("\n[10] 页面层（静态）")
    check("有 brLive()", "function brLive(" in html)
    check("有 brSpark()", "function brSpark(" in html)
    check("brRenderHead 里渲染了带宽块", "brLive(st) + '<div class=\"brmetrics\">'" in html)
    check("带宽块在指标卡上面（先 bandwidth 后 metrics）",
          html.index("brLive(st)") < html.index("class=\"brmetrics\""))
    check("有 .brlive 样式", ".brlive{" in html)
    check("窄屏改单列", ".brlive-g{grid-template-columns:1fr" in html)
    check("两种方向的箭头都在", ">↓<" in html and ">↑<" in html)
    check("曲线读的是后端 hist", "st.speed_hist" in html)
    check("后端只在真拉一次时记点", "_SPEED_HIST.append(" in src)
    check("缓存 4 秒（比页面 5 秒轮询短）", "def _qb_allstats(max_age=4.0)" in src)
    check("断档阈值 60 秒", "_SPEED_GAP = 60.0" in src)

    print("\n%d 项通过，%d 项失败" % (ok, fail))
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0 if fail == 0 else 1)


if __name__ == "__main__":
    main()
