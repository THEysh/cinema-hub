# -*- coding: utf-8 -*-
"""发现页缓存过期后「先回旧的、后台重算」（2026-11-26 慢接口）。

现场：容器重启后第一次打开首页，`GET /api/discover 25267ms` —— 一批多个物理页、
每页最坏 8 秒超时，全串在用户打开页面那一下。发现页只是「热门推荐」，晚 30 秒
更新没有任何影响，不值得让人干等半分钟（慢请求还会占住浏览器 6 条同源连接）。

约定：
  [1] 没缓存 → 同步算一次（总得给页面内容）
  [2] 缓存没过期 → 直接回，不重算
  [3] 缓存过期但**有旧数据** → 立刻回旧数据（带 stale 秒数），后台线程重算
  [4] 同一个 key 同时只跑一个后台重算（翻页时不会惊群打爆 TMDB 速率）
  [4b] 不同 key 之间**不**互相排队（锁按 key 分，一把全局锁会让换分类时串行）
  [5] 开机预热发现页（server._discover_warm 已注册到 main()）

跑法：python tools/tests/test_discover_swr.py
"""

import os
import threading
import re
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_disc_")
os.environ.update({
    "STATE_DIR": os.path.join(BASE, "state"),
    "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "JELLYFIN_API_KEY": "",
    "TMDB_API_KEY": "test-key", "FINDER_WARM": "0", "MTEAM_API_KEY": "",
    "FINDER_DISKS": BASE, "MEDIA_ROOT": os.path.join(BASE, "media"),
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)
for _k in ("movies", "tv", "books", "music", "adult", "other"):
    os.makedirs(os.path.join(BASE, "media", _k), exist_ok=True)

import organizer as o          # noqa: E402
import server as S             # noqa: E402

OK, FAILED = [], []


def check(cond, msg, extra=""):
    (OK if cond else FAILED).append(msg)
    print(("  \u2713 " if cond else "  \u2717 ") + msg +
          (("  \u2192 " + str(extra)) if extra and not cond else ""))


# 只替掉网络层：真实现（分页聚合 + 缓存写入 + SWR 分支）照常跑。
calls = {"n": 0, "delay": 0.0}


def fake_get_json(url, *a, **kw):
    calls["n"] += 1
    if calls["delay"]:
        time.sleep(calls["delay"])
    # 真实现里的 _fetch_one 期待 (data, err) 二元组
    return ({"results": [{"id": 1, "title": "某片", "media_type": "movie",
                          "vote_average": 7.5, "vote_count": 1000}],
             "total_pages": 5, "total_results": 100, "page": 1}, "")


o._tmdb_get_json = fake_get_json
o._tmdb_disc_cache.clear()
o._DISC_BG["keys"].clear()

# count=20 → 每批 1 个物理页，于是 calls["n"] 就是「算了几次」
KW = dict(kind="movie", mode="discover", sort="popularity", count=20, _warm=False)

print("[1] 没缓存 → 同步算一次")
d = o.tmdb_discover(**KW)
check(calls["n"] == 1, "确实算了一次", calls["n"])
check(d.get("items") and not d.get("cached"), "返回新数据且不标 cached", d.get("cached"))

print("[2] 缓存没过期 → 直接回，不重算")
before = calls["n"]
d = o.tmdb_discover(**KW)
check(calls["n"] == before, "没有再次请求 TMDB", calls["n"] - before)
check(d.get("cached") is True, "标记 cached")
check(not d.get("stale"), "没过期就不带 stale")

print("[3] 过期但手里有旧数据 → 立刻回旧的 + 后台重算")
o._tmdb_disc_cache.clear()
o._DISC_BG["keys"].clear()
o.tmdb_discover(**KW)                          # 先放一份进缓存
ckey = list(o._tmdb_disc_cache.keys())[0]
ts, val = o._tmdb_disc_cache[ckey]
o._tmdb_disc_cache[ckey] = (ts - o.TMDB_DISC_TTL - 5, val)   # 手工改成「刚过期」
calls["delay"] = 1.0                           # 让重算明显慢于一次返回
before = calls["n"]
t0 = time.time()
d = o.tmdb_discover(**KW)
dur = time.time() - t0
check(dur < 0.4, "过期时立刻返回，不等重算", "%.2fs" % dur)
check(d.get("cached") is True and d.get("stale"), "带上 stale 秒数", d.get("stale"))
time.sleep(1.4)                                # 等后台重算跑完
check(calls["n"] == before + 1, "后台确实重算了一次", calls["n"] - before)

print("[4] 同一 key 的后台重算只跑一个（不惊群）")
o._tmdb_disc_cache.clear()
o._DISC_BG["keys"].clear()
o.tmdb_discover(**KW)                          # 建缓存
ckey = list(o._tmdb_disc_cache.keys())[0]
ts, val = o._tmdb_disc_cache[ckey]
o._tmdb_disc_cache[ckey] = (ts - o.TMDB_DISC_TTL - 5, val)
before = calls["n"]
for _ in range(5):                             # 连点 / 翻页式并发
    o.tmdb_discover(**KW)
time.sleep(1.4)
check(calls["n"] - before == 1, "5 次过期请求只触发 1 次重算", calls["n"] - before)
calls["delay"] = 0.0

print("[4b] 不同 key 不互相排队（按 key 单飞，不是一把全局锁）")
# 第 5 轮实盘：`GET /api/discover 35718ms` = 等全局锁 25s + 自己算 10s。
# 换分类/换类型会并发打不同 key，彼此没有共享资源，不该串行。
calls["delay"] = 0.4
res = {}
def _one(tag, lang):
    t0 = time.time()
    o.tmdb_discover(kind="movie", mode="discover", sort="popularity",
                    lang=lang, count=20, _warm=False)
    res[tag] = time.time() - t0
th = [threading.Thread(target=_one, args=("a", "ja")),
      threading.Thread(target=_one, args=("b", "ko"))]
t0 = time.time()
for t in th:
    t.start()
for t in th:
    t.join()
wall = time.time() - t0
check(max(res.values()) < 0.75, "两个不同 key 并行完成（各自 ~0.4s）", res)
check(wall < 0.75, "总耗时 ≈ 单次耗时，没有 2 倍串行", round(wall, 2))
check(isinstance(o._DISC_MISS_LOCKS, dict), "未命中锁是按 key 分表")
check(o._DISC_MISS_LOCK is not None and
      "_DISC_MISS_LOCK.acquire" not in open(
          os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read(),
      "旧的全局未命中锁已不再用于串行化")
calls["delay"] = 0.0

print("[5] 静态契约：开机预热发现页")
srv = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
org = open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
check("def _discover_warm(" in srv, "有 _discover_warm")
check('name="discover-warm"' in srv, "预热线程已注册")
check("organizer.tmdb_discover(page=1" in srv, "预热调的是同一条实现")
_warm_body = srv[srv.index("def _discover_warm("):srv.index("def _badfiles_warm(")]
check(_warm_body.count('"kind":') >= 4, "预热覆盖电影/剧集 × 热门/发现 四条默认组合",
      _warm_body.count('"kind":'))
check("_disc_refresh_bg(" in org, "过期走后台重算（organizer._disc_refresh_bg）")
check("tmdb_discover(kind=k, mode=mode" in org,
      "后台重算走 tmdb_discover（不绕过单飞闸门）")
check("_force=True" in org, "后台重算带 _force（否则过期会自我循环、永远不算）")
check(not re.search(r"_tmdb_disc_cache\.clear\(\)\s*\n\s*_DISC_BG", srv),
      "server 不直接清发现页缓存（缓存归 organizer 管）")

print()
if FAILED:
    print("FAILED %d / %d" % (len(FAILED), len(OK) + len(FAILED)))
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("OK %d 项全部通过" % len(OK))
