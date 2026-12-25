# -*- coding: utf-8 -*-
"""TMDB 多语言片名识别与元数据查询客户端（从 server.py 解耦抽离）。

通过 `bind_runtime(server_module)` 动态读取运行时配置（TMDB_DOMAIN / fetch /
organizer / _norm），兼容系统设置热重载与全部单元测试。
"""

from concurrent.futures import ThreadPoolExecutor
import difflib
import json
import os
import re
import urllib.parse

_rt = None


def bind_runtime(mod):
    global _rt
    _rt = mod


def _tmdb_key():
    """当前该用的 key（每次现读：轮换会改 organizer.TMDB_API_KEY）。"""
    return _rt.organizer.TMDB_API_KEY


CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def has_cjk(text):
    return bool(CJK.search(text or ""))


def _sim(a, b):
    """两个名字的相似度，0~1（归一化后比较）。"""
    a, b = _rt._norm(a), _rt._norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.92
    return difflib.SequenceMatcher(None, a, b).ratio()


# TMDB 查询走固定小线程池：双语搜索 + 几个详情请求互相独立，串行会让详情卡
# 等上 10 秒，并行后基本等于单次请求的耗时。
# ★ 4 个 worker 不够用（2026-11-03 实测）：单个 meta_lookup 一次要占 4~5 个任务
#   （alts 1 + 中英双语 search 2 + 详情 1~2），池子只有 4 个 → 自己跟自己抢；
#   而 warm_top_meta 还会一次丢 6 个 meta_lookup（≈30 个任务）进来。
#   实测冷请求 无主之地 3.1s / 沙丘 13.4s，大半时间是在排队而不是在等网络。
#   这些都是纯网络等待任务，16 个线程毫无压力；底层 organizer 只有 8 条
#   keep-alive 连接，借不到就新建、用完即关，不会把 TMDB 打爆。
_TMDB_POOL = ThreadPoolExecutor(max_workers=16, thread_name_prefix="tmdb")

# 后台预热池：搜索一回来就把 Top 命中片的识别结果算好塞进缓存，
# 用户点开详情卡时直接命中缓存、秒出海报/简介，不用再现场等 TMDB。
_WARM_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="warm")
# 预热开关：TMDB 共享 key 有频率上限，极端情况下可设 FINDER_WARM=0 关掉。
_WARM_ON = os.environ.get("FINDER_WARM", "1") not in ("0", "false", "no")


def tmdb_lookup(q, timeout=12, retries=3, year_hint=None, need_ja=True, probe=None):
    """返回最佳匹配：{zh, en, ja, year, kind, tmdb_id, overview, vote_average}；失败返回 None。

    timeout/retries 可调：流式搜索里 TMDB 只用来补英/日文扩展词，不该为它等太久。

    ja 通过 alternative_titles 的 JP 别名获取，供日文源（Nyaa）检索，
    能命中大量以日文原名命名的生肉/字幕资源。

    不再盲取 results[0]：先按与查询词的相似度挑条目，相似度过低直接放弃。
    否则像「空枪」这种 TMDB 数据里英文名只有一个字母的片子，会拿 "V"
    去搜出一堆 VisionQuest，把真正相关的结果全冲掉。

    year_hint：片名解析出的年份，用于在候选里优先挑同年的（同名电影/剧集区分）。

    中英双语各搜一次再按 (media_type, id) 合并后才打分，这点很关键：
    TMDB 上 original_language=zh 的条目（国产剧/国漫、如「凡人修仙传」），
    无论 language 参数是 zh-CN 还是 en-US，name/original_name 回来的都可能是中文，
    而英文源给出的种子名是 "A Record of a Mortal's Journey to Immortality"。
    只搜单一语言时二者归一化了毫无重叠、相似度为 0，会被当成「不相关」直接放弃
    ——这就是「海报/简介识别不出来」的主因。
    """
    # 阶段 1：中英双语搜索并行发出，再合并结果
    search_futs = {lang: _TMDB_POOL.submit(_tmdb_multi, q, lang, timeout, retries)
                   for lang in ("en-US", "zh-CN")}
    merged, answered = {}, False
    zh_results = []                 # zh-CN 原始结果，用来出「不是这部？」候选
    for lang, fut in search_futs.items():
        try:
            res = fut.result()
        except Exception:       # noqa: BLE001
            res = None
        if res is None:
            continue
        answered = True
        if lang == "zh-CN":
            zh_results = res
        for r in res[:10]:
            mt = r.get("media_type")
            if mt not in ("movie", "tv") or not r.get("id"):
                continue
            slot = merged.setdefault((mt, r["id"]), {"item": r, "names": [], "by_lang": {}})
            slot["by_lang"].setdefault(lang, r)
            for f in ("title", "name", "original_title", "original_name"):
                v = (r.get(f) or "").strip()
                if v and v not in slot["names"]:
                    slot["names"].append(v)
    if not answered:            # 两种语言都请求失败
        # probe 用来把「网络失败」和「确实没有这部片」区分开：前者绝不能写进
        # 负缓存，否则一次跨境抖动就让这个片名永久钉成「未识别」（见 meta_lookup）。
        # 这里**只**标 answered，不动 definitive —— 同一片名会连查几轮，
        # 后面某一轮网络抖一下不该抹掉前面已经拿到的结论。
        if probe is not None:
            probe["answered"] = False
        return None

    if probe is not None:
        probe["answered"] = True     # 网络通了，后面的 Conclusion 都算「有结论」
        probe["definitive"] = True
    best, best_sim, best_slot = None, 0.0, {}
    for slot in merged.values():
        r = slot["item"]
        s = max((_sim(q, n) for n in slot["names"]), default=0.0)
        # 年份匹配的候选额外加分，确保同名片能选对年份
        if year_hint:
            ry = (r.get("release_date") or r.get("first_air_date") or "")[:4]
            if ry == year_hint:
                s += 0.2
        if s > best_sim:
            best, best_sim, best_slot = r, s, slot
    if not best or best_sim < 0.55:
        return None

    tmdb_id, kind = best.get("id"), best.get("media_type")
    # 标题按来源语言挑：zh-CN 那次命中就直接用它的名字，省掉一次详情请求
    zh_item = best_slot.get("by_lang", {}).get("zh-CN") or {}
    en_item = best_slot.get("by_lang", {}).get("en-US") or {}
    zh = zh_item.get("title") or zh_item.get("name") or best.get("title") or best.get("name") or q
    en = (en_item.get("title") or en_item.get("name")
          or best.get("original_title") or best.get("original_name") or "")
    ja = ""
    year = (best.get("release_date") or best.get("first_air_date") or "")[:4]
    overview = best.get("overview") or ""
    vote_average = best.get("vote_average")
    # ★ 用 w342 而非 w200：和发现页列表（organizer 里同用 w342）共用同一个
    #   _POSTER_CACHE key。以前是 w200，同一张海报在发现页缓存过，搜索卡还要
    #   再拉一遍 —— 尺寸不同 = 缓存完全不复用。多 16KB 换「第二次秒出」值得。
    poster = (f"https://image.tmdb.org/t/p/w342{best['poster_path']}"
              if best.get("poster_path") else "")
    seasons = episodes = None

    # 阶段 2：详情请求并行（都只依赖 tmdb_id：中文详情、英文名、日文别名）
    # need_ja 为 False 时（详情卡场景）省掉 alternative_titles 这一次请求。
    #
    # ★ 中文详情不是无条件要的：搜索结果已经带了 title/overview/poster/
    #   vote_average/media_type，详情卡要展示的字段一个不缺；详情只多出
    #   「剧集的季集数」和「zh-CN 没命中时的中文名」。以前无条件请求，
    #   等于每点开一张卡都白付一个跨境往返（0.5s 起，网络差时 2~3s）。
    jobs = {}
    if kind == "tv" or not zh_item.get("title") or not overview:
        jobs["zh"] = _TMDB_POOL.submit(
            _tmdb_get, f"{kind}/{tmdb_id}?language=zh-CN", timeout)
    if not en or has_cjk(en):
        jobs["en"] = _TMDB_POOL.submit(
            _tmdb_get, f"{kind}/{tmdb_id}?language=en-US", timeout)
    if need_ja:
        jobs["ja"] = _TMDB_POOL.submit(
            _tmdb_get, f"{kind}/{tmdb_id}/alternative_titles", timeout)

    def _done(k):
        fut = jobs.get(k)
        if fut is None:
            return None
        try:
            return fut.result()
        except Exception:       # noqa: BLE001
            return None

    alt = _done("zh")
    if alt:
        zh = alt.get("title") or alt.get("name") or zh
        overview = alt.get("overview") or overview
        if not poster and alt.get("poster_path"):
            poster = f"https://image.tmdb.org/t/p/w342{alt['poster_path']}"
        if kind == "tv":
            seasons = alt.get("number_of_seasons")
            episodes = alt.get("number_of_episodes")
    alt_en = _done("en")
    if alt_en:                  # 原名可能仍是中文（国产片），需要有英文检索别名
        en = alt_en.get("title") or alt_en.get("name") or en
    at = _done("ja")
    for t in ((at or {}).get("titles") or (at or {}).get("results") or []):
        if t.get("iso_3166_1") == "JP" and t.get("title"):
            ja = t["title"]
            break

    # 「不是这部？」的候选直接复用上面 zh-CN 那次搜索的结果。
    # ★ 以前详情卡另外发一次 _meta_alts()，查询词和语言跟这里**一模一样**，
    #   纯重复请求；一次 meta_lookup 因此要打 3 个 search/multi，
    #   而总耗时取决于最慢那个 —— 白付了 1/3 的等待。
    cands = []
    for r in zh_results[:8]:
        if r.get("media_type") not in ("movie", "tv"):
            continue
        _z = r.get("title") or r.get("name") or ""
        if not _z:
            continue
        cands.append({
            "tmdb_id": r.get("id"),
            "kind": r.get("media_type"),
            "title": _z,
            "year": (r.get("release_date") or r.get("first_air_date") or "")[:4],
            "poster": (f"https://image.tmdb.org/t/p/w200{r['poster_path']}"
                       if r.get("poster_path") else ""),
        })
        if len(cands) >= 4:
            break

    return {"zh": zh, "en": en or zh, "ja": ja, "year": year,
            "overview": overview, "vote_average": vote_average,
            "kind": "movie" if kind == "movie" else "tv",
            "tmdb_id": tmdb_id, "poster": poster,
            "seasons": seasons, "episodes": episodes,
            "candidates": cands}


# ★ 详情卡为什么慢（2026-11-03 实测定位）：
#   发现页走 organizer._tmdb_get_json（8 条 keep-alive + gzip），单请求 ~0.5s；
#   而这一段原来用 fetch(opener=TMDB_OPENER)，urllib 不复用连接，**每次请求都重新
#   TCP+TLS 握手**，单请求 2.6s。详情卡一次要打 4~5 个 TMDB 请求（alts 1 + 双语搜索 2
#   + 详情 1~2），冷启动实测 无主之地 3.1s / 沙丘 13.4s / 奥本海默 5.3s。
#   同一条 TMDB 链路不该有两套速度，统一到 organizer 的池子。
def _tmdb_pool_json(path, timeout, retries=1):
    """把 "tv/123?language=zh-CN" 这类 path 交给 organizer 的连接池通道取 JSON。

    organizer 不可用时（未配 key）返回 None，调用方自行降级。
    """
    try:
        if not _rt.organizer.TMDB_API_KEY:
            return None
        p, _, qs = path.partition("?")
        params = dict(urllib.parse.parse_qsl(qs)) if qs else {}
        d, _err = _rt.organizer._tmdb_get_json(
            p + "?" + _rt.organizer._tmdb_qs(params),
            timeout=timeout, retries=max(1, retries))
        return d if isinstance(d, dict) else None
    except Exception:           # noqa: BLE001 —— 池子这条路不通就交给上层降级
        return None


def _tmdb_get(path, timeout, retries=1):
    """TMDB 单个 GET（path 形如 "tv/123?language=zh-CN"）；失败返回 None。"""
    d = _tmdb_pool_json(path, timeout, retries)
    if d is not None:
        return d
    # 兜底：organizer 通道不可用时仍走原 urllib（慢但能通）
    sep = "&" if "?" in path else "?"
    url = f"https://{_rt.TMDB_DOMAIN}/3/{path}{sep}api_key={_tmdb_key()}"
    try:
        return json.loads(_rt.fetch(url, timeout=timeout, retries=retries,
                                opener=_rt.TMDB_OPENER).decode("utf-8", "ignore"))
    except Exception:           # noqa: BLE001
        return None


def _tmdb_multi(q, lang, timeout, retries):
    """search/multi 单次请求；网络失败返回 None（区别于「搜到了但 0 条」）。"""
    d = _tmdb_pool_json(
        "search/multi?" + urllib.parse.urlencode(
            {"query": q, "language": lang, "include_adult": "false"}),
        timeout, retries)
    if d is not None:
        return d.get("results") or []
    url = (f"https://{_rt.TMDB_DOMAIN}/3/search/multi?api_key={_tmdb_key()}&language={lang}"
           f"&include_adult=false&query={urllib.parse.quote(q)}")
    try:
        data = json.loads(_rt.fetch(url, timeout=timeout, retries=retries,
                                opener=_rt.TMDB_OPENER).decode("utf-8", "ignore"))
    except Exception:           # noqa: BLE001
        return None
    return data.get("results") or []
