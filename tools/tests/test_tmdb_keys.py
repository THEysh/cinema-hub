#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TMDB 多 key 轮换/故障切换的回归测试（离线，不碰真实 TMDB）。

背景（2026-11-11）：TMDB 一把 key 被限速或被撤，识别/海报/榜单会一起坏，而且
看起来像「网络问题」。两把 key 的意义不是提吞吐（我们的量远没到 40 req/s，
而且详情/元数据都有缓存），而是**故障切换**：一把 401/429 立刻换另一把继续跑。

约束（实现都在 organizer.py 文件开头那段）：
  · `TMDB_API_KEY` 支持逗号/空格/分号分隔的多把 key，单把照旧；
  · 正常请求轮着用（摊开额度）；401 冷 1 小时、429 冷 60 秒，冷却中的不选中；
  · 全在冷却时挑「最早解冻」的那把 —— 请求绝不因为没有清醒的 key 而直接失败；
  · 注入点只有一个（_tmdb_get_json 发送前改写 api_key），否则调用方各拼各的，
    轮换根本轮不起来；
  · 状态接口只回后 4 位，完整 key 不出网络接口。

跑法：python tools/tests/test_tmdb_keys.py
"""

import json
import os
import re
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_tk_"))
# 三把 key：A/B/C，故意长度不同、字符不同，方便断言「换的是另一把」
K1 = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa1"
K2 = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb2"
K3 = "ccccccccccccccccccccccccccccccccccccccc3"
os.environ["TMDB_API_KEY"] = "%s, %s;%s" % (K1, K2, K3)

import organizer                                              # noqa: E402
import server                                                 # noqa: E402

PASSED = []
FAILED = []


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (f"  {detail}" if detail else ""))
    (PASSED if cond else FAILED).append(msg)


def reset():
    organizer._TMDB_KEY_STATE.clear()
    organizer._TMDB_KEY_RR["i"] = 0
    organizer.TMDB_KEYS = [K1, K2, K3]
    organizer.TMDB_API_KEY = K1
    organizer._ka_state["off"] = False


def main():
    print("[1] 解析：单把照旧，多把用 , / 空格 / 分号都能分")
    check(organizer._parse_tmdb_keys("abc") == ["abc"], "单个 key")
    check(organizer._parse_tmdb_keys("a,b") == ["a", "b"], "逗号分隔")
    check(organizer._parse_tmdb_keys("a b;c") == ["a", "b", "c"], "空格 + 分号")
    check(organizer._parse_tmdb_keys(" a , , ") == ["a"], "多余分隔符/空白不产生空 key")
    check(organizer._parse_tmdb_keys("") == [] and organizer._parse_tmdb_keys(None) == [],
          "空值 → 0 把（不是 [\"\"]）")
    check(organizer.TMDB_KEYS == [K1, K2, K3], "环境变量里的三把都进来了",
          str(len(organizer.TMDB_KEYS)))

    print("\n[2] 正常请求轮着用（摊开两把 key 的额度）")
    reset()
    seen = [organizer.tmdb_key_next() for _ in range(4)]
    check(seen[:3] == [K1, K2, K3], "按配置顺序循环", str([k[-1] for k in seen]))
    check(seen[3] == K1, "第 4 次回到第一把")

    print("\n[3] 注入点：URL 里的 api_key 被换成当前那把")
    p = organizer.tmdb_inject_key("movie/550?api_key=old", K2)
    check(p == "movie/550?api_key=" + K2, "覆盖旧值")
    p = organizer.tmdb_inject_key("movie/550?language=zh-CN", K2)
    check(p.endswith("&api_key=" + K2), "没有 api_key 就补一个")
    p = organizer.tmdb_inject_key("x?api_key=A&y=1", K2)
    check(p == "x?api_key=" + K2 + "&y=1", "其它参数不受影响")
    check(organizer.tmdb_inject_key("x?api_key=A", "") == "x?api_key=A",
          "没有 key 时原样返回（不塞空 api_key）")

    print("\n[4] 401：这把冷 1 小时，请求换人")
    reset()
    check(organizer.tmdb_key_note_error(401, K1) is True, "401 → 标坏并告知「可以换一把」")
    check(not organizer._tmdb_key_alive(K1), "这把进入冷却")
    left = organizer._TMDB_KEY_STATE[K1]["until"] - time.time()
    check(left > 3500, "冷却 1 小时", "%.0fs" % left)
    nxt = organizer.tmdb_key_next(skip=K1)
    check(nxt != K1, "换到别的 key", "…" + nxt[-1])
    picked = [organizer.tmdb_key_next() for _ in range(6)]
    check(K1 not in picked, "冷却期间 6 次轮询都没再选中它")

    print("\n[5] 429 只冷 60 秒（限速是暂时的）")
    reset()
    organizer.tmdb_key_note_error(429, K2)
    left = organizer._TMDB_KEY_STATE[K2]["until"] - time.time()
    check(0 < left <= 61, "冷却 60 秒", "%.0fs" % left)
    check(organizer._TMDB_KEY_STATE[K2]["status"] == 429, "记下状态码，便于 /api/ping 看")
    # 冷却结束就回来
    organizer._TMDB_KEY_STATE[K2]["until"] = time.time() - 1
    check(organizer._tmdb_key_alive(K2), "到点自动复活，不用重启")

    print("\n[6] 全在冷却：挑最早解冻的，绝不返回空")
    reset()
    now = time.time()
    organizer._TMDB_KEY_STATE[K1] = {"until": now + 900}
    organizer._TMDB_KEY_STATE[K2] = {"until": now + 100}
    organizer._TMDB_KEY_STATE[K3] = {"until": now + 500}
    pick = organizer.tmdb_key_next()
    check(pick == K2, "挑最早解冻的那把", "…" + pick[-1] if pick else "空")
    check(pick != "", "请求不会因为「没有清醒的 key」直接失败")

    print("\n[7] 5xx 不是 key 的问题；只有一把时没什么可换")
    reset()
    check(organizer.tmdb_key_note_error(500, K1) is False, "500 → 不动 key 池")
    check(not organizer._TMDB_KEY_STATE, "没留下冷却记录")
    organizer.TMDB_KEYS = [K1]
    check(organizer.tmdb_key_note_error(401, K1) is False,
          "只有一把时返回 False（重试同一把没意义）")
    check(not organizer._TMDB_KEY_STATE, "单 key 也不记冷却（免得以后加 key 时莫名跳过）")

    print("\n[8] 集成：真的走 _tmdb_get_json 时，401 → 换 key 重试一次")
    reset()
    calls = []

    def fake_request(path_qs, timeout):
        calls.append(path_qs)
        if len(calls) == 1:
            return None, 401
        return {"ok": True}, 200

    real = organizer._ka_request
    organizer._ka_request = fake_request
    try:
        d, err = organizer._tmdb_get_json("movie/1?api_key=placeholder")
    finally:
        organizer._ka_request = real
    check(d == {"ok": True} and err == "", "换 key 之后这次请求成功了", str(err))
    check(len(calls) == 2, "只多打一次，不无限重试", "%d 次" % len(calls))
    used = [re.search(r"api_key=([^&\s]+)", c).group(1) for c in calls]
    check(used[0] != used[1], "两次请求用的不是同一把 key",
          "…%s → …%s" % (used[0][-1], used[1][-1]))
    check(organizer._TMDB_KEY_STATE.get(used[0], {}).get("status") == 401,
          "坏的那把被记下来了，后面的请求不会再撞它")

    print("\n[9] 4xx 里只有 401/429 换 key（403/404 重试一万次也一样）")
    reset()
    calls.clear()

    def fake_404(path_qs, timeout):
        calls.append(path_qs)
        return None, 404

    organizer._ka_request = fake_404
    try:
        d, err = organizer._tmdb_get_json("movie/999999?api_key=placeholder")
    finally:
        organizer._ka_request = real
    check(d is None and err == "HTTP 404", "404 原样返回")
    check(len(calls) == 1, "不换 key、不重试", "%d 次" % len(calls))

    print("\n[10] 状态接口只回后 4 位（完整 key 不出网络接口）")
    reset()
    organizer.tmdb_key_note_error(429, K1)
    st = organizer.tmdb_key_status()
    blob = json.dumps(st, ensure_ascii=False)
    check(st["count"] == 3, "count 对", str(st["count"]))
    check(st["active"].startswith("…"), "active 是后 4 位", st["active"])
    check(all(k not in blob for k in (K1, K2, K3)), "完整 key 一个都没出现")
    check(any(x["cooling"] for x in st["keys"]), "能看出哪把在冷却")

    print("\n[11] server 侧不再自己存 key（轮换后才不会各用各的）")
    organizer.TMDB_API_KEY = K3
    check(server._tmdb_key() == K3, "server._tmdb_key() 现读 organizer 的当前值")
    organizer.TMDB_API_KEY = K2
    check(server._tmdb_key() == K2, "改了立刻跟着变（不是导入时快照）")
    check("api_key=" + K2 in organizer._tmdb_qs({}), "_tmdb_qs 拼的也是当前 key")

    print("\n" + (f"全部通过（通过 {len(PASSED)}，失败 0）" if not FAILED
                  else f"失败 {len(FAILED)} 项（通过 {len(PASSED)}）"))
    for m in FAILED:
        print("   ✗ " + m)
    sys.stdout.flush()
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
