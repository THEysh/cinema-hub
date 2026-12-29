# -*- coding: utf-8 -*-
"""JAV 番号元数据刮削层（工具模块）。

职责单一：「番号 → 元数据」。识别种子/文件名里的番号，从 JavBus 抓取
片名/演员/分类/封面/发行日期等，按番号缓存到本地 JSON。

不做的：写 NFO / 写封面文件 / 改 organized.json —— 这些由 server.py、
organizer.py 按需调用本模块后自己落盘（保持与现有分层一致）。

数据源：JavBus（www.javbus.com）。2026-11-30 在 finder 容器内实测直连
HTTP 200 / 1.43s（无需代理）；JavDB 在容器内 SSL 被重置，暂不接。
"""
from __future__ import annotations

import html as _html
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
JAVBUS = "https://www.javbus.com"
STATE_DIR = os.environ.get("STATE_DIR", "/data/.finder")
CACHE_DIR = os.path.join(STATE_DIR, "jav")

# ---------------------------------------------------------------- 番号识别
# 常见后缀（-C 字幕版 / -UC 无码版 / 4K / HD 等），识别前剥离（支持叠加如 -4K-C）
_VIDEO_EXT_RE = re.compile(r"\.(?:mp4|mkv|avi|wmv|mov|ts|m2ts|flv|iso|rmvb|webm)$", re.I)
_SUFFIX = re.compile(r"(?:[-_ ](?:C|UC|U|4K|HD|FHD|CH|LEAK|LEAKED|UNCENSORED))+$", re.I)
_FC2 = re.compile(r"\bFC2[-_ ]?PPV[-_ ]?(\d{6,8})\b", re.I)
# 无码日期型：1PONDO-010120_001 / Caribbean-010120-001 / 10musume-010120_01
_DATED = re.compile(r"^([A-Z0-9]{2,10})-(\d{6})-(\d{1,4})$")
# 普通型：SSIS-001 / IPX123 / MIDV-001 / HEYZO-1234
_NORMAL = re.compile(r"^([A-Z]{2,6})-?(\d{2,6})$")
# MGS 数字前缀素人型：259LUXU-1000 / 300MIUM-999 / 200GANA-2890 / 261ARA-512
_MGS_TOKEN = re.compile(r"^(\d{3}[A-Z]{2,5})-?(\d{2,5})$")
_MGS_HYPHEN_RE = re.compile(r"(?<![A-Z0-9])(\d{3}[A-Z]{2,5})-(\d{2,5})(?![0-9-])")
_MGS_CODE_RE = re.compile(r"^\d{3}[A-Z]{2,5}-\d{2,5}$")
_BAD_PREFIX = {
    "HD", "SD", "BD", "DVD", "FHD", "UHD", "DL", "ISO", "VR", "MKV", "MP4",
    "HDR", "SDR", "DV", "EP", "OVA", "OAD", "SP", "VOL", "CH", "PT",
    "DD", "DDP", "AAC", "DTS", "AC", "FLAC", "FPS", "AVC", "HEVC",
    "AV", "VP", "CD", "DISC", "PART", "VER", "REV", "NO", "ID",
    "TV", "WEB", "CAM", "TS", "TC", "SCR", "MP", "RM", "WMV", "AVI", "FLV", "MOV",
}


_SITE_PREFIX_RE = re.compile(r"[a-z0-9.\-]+\.(?:com|net|org|tv|cc|me|xyz|club|site|la|io)@", re.I)
_HYPHEN_CODE_RE = re.compile(r"(?<![A-Z0-9])([A-Z]{2,6})-(\d{2,5})(?![0-9])")


def extract_code(text):
    """从任意字符串提取规范番号；认不出返回 None。

    返回统一大写、连字符拼接的规范形式（SSIS-001 / FC2-PPV-1234567 /
    1PONDO-010120-001）。只在高置信度时返回，避免把普通片名误判成番号。
    """
    if not text:
        return None
    s = _VIDEO_EXT_RE.sub("", str(text).strip())
    m = _FC2.search(s)
    if m:
        return f"FC2-PPV-{m.group(1)}"
    # 剥离常见网站前缀（如 489155.com@ABW-366-UC / hhd800.com@SSIS-001）
    s = _SITE_PREFIX_RE.sub(" ", s)
    s = re.sub(r"[【】\[\]()（）《》@]", " ", s)
    s_tok = re.sub(r"[._/]", "-", s)
    for tok in s_tok.split():
        tok = _SUFFIX.sub("", tok.upper())
        m = _DATED.match(tok)
        if m and re.search(r"[A-Z]", m.group(1)):
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        m = _MGS_TOKEN.match(tok)
        if m:
            return f"{m.group(1)}-{m.group(2)}"
        m = _NORMAL.match(tok)
        if m:
            letters, digits = m.group(1), m.group(2)
            if letters in _BAD_PREFIX:
                continue
            return f"{letters}-{digits}"
    # 兜底：处理无空格拼接文件名（如 ABF-399_restoredLTX / 259LUXU-1000.mp4 / MXGS-1398-U.2026.1080p...）
    # 仅匹配显式带连字符的番号（避免误判 H.264 / X265 / S01E01 或合集区间 259LUXU 1000-1099）
    upper = re.sub(r"[._/]", " ", s).upper()
    m = _MGS_HYPHEN_RE.search(upper)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    for m in _HYPHEN_CODE_RE.finditer(upper):
        letters, digits = m.group(1), m.group(2)
        if letters in _BAD_PREFIX:
            continue
        return f"{letters}-{digits}"
    return None


# ---------------------------------------------------------------- 多源抓取与网络层
# 1) 每源并发信号量：避免 /api/meta/batch 的 8 线程同时轰炸 JavBus 触发 503/限流断连
# 2) 按数据源熔断冷却：连续网络失败 5 次后冷却 60 秒（HTTP 404 不触发熔断）
_BREAKER_LOCK = threading.Lock()
_SOURCE_BREAKER: dict[str, dict] = {}
_SOURCE_SEM: dict[str, threading.Semaphore] = {
    "javbus": threading.Semaphore(2),
    "mgstage": threading.Semaphore(2),
    "fc2": threading.Semaphore(2),
}
_BREAKER_FAILS = 5
_BREAKER_COOLDOWN = 60.0


class _SourceTransientError(RuntimeError):
    """临时网络失败或源级熔断跳过（不写入 5 分钟负缓存，避免误杀有效番号）。"""


def _breaker_open(source: str) -> bool:
    if not source:
        return False
    with _BREAKER_LOCK:
        st = _SOURCE_BREAKER.get(source)
        return bool(st and time.time() < float(st.get("until") or 0))


def _breaker_ok(source: str) -> None:
    if not source:
        return
    with _BREAKER_LOCK:
        _SOURCE_BREAKER[source] = {"fails": 0, "until": 0.0}


def _breaker_fail(source: str) -> None:
    if not source:
        return
    with _BREAKER_LOCK:
        st = _SOURCE_BREAKER.setdefault(source, {"fails": 0, "until": 0.0})
        st["fails"] = int(st.get("fails") or 0) + 1
        if st["fails"] >= _BREAKER_FAILS:
            st["until"] = time.time() + _BREAKER_COOLDOWN
            st["fails"] = 0


def _http_get_smart(url, source="", cookie="", timeout=12):
    """自适应直连/代理抓取网页：
    - 每源最多 2 并发（防 batch 8 线程瞬间打爆 JavBus 触发限流/熔断）；
    - 有配置代理时「代理优先，代理不通再快速退直连」（国内环境 0.7s 秒回，避免先等 8s 直连超时）；
    - 无代理时走短超时直连（5s）；
    - 404 返回 None（不记网络故障）；连续网络异常触发源级熔断冷却并抛 _SourceTransientError。
    """
    if _breaker_open(source):
        raise _SourceTransientError(f"{source} breaker open")
    px = _proxy_url()
    hdrs = {
        "User-Agent": UA,
        "Accept-Language": "zh-CN,zh;q=0.9,ja;q=0.8",
    }
    if cookie:
        hdrs["Cookie"] = cookie

    # 有代理先走代理（快、稳），代理本身不可达才退直连；无代理直接短超时直连
    attempts = [(True, timeout), (False, 5)] if px else [(False, 5)]
    sem = _SOURCE_SEM.get(source)
    last_err = None
    if sem is not None:
        sem.acquire()
    try:
        for use_px, tout in attempts:
            req = urllib.request.Request(url, headers=hdrs)
            handlers = [urllib.request.ProxyHandler({"http": px, "https": px} if use_px else {})]
            opener = urllib.request.build_opener(*handlers)
            try:
                with opener.open(req, timeout=tout) as r:
                    body = r.read().decode("utf-8", "replace")
                    _breaker_ok(source)
                    return body
            except urllib.error.HTTPError as exc:
                if exc.code in (404, 410):
                    _breaker_ok(source)
                    return None
                last_err = exc
            except Exception as exc:   # noqa: BLE001
                last_err = exc
    finally:
        if sem is not None:
            sem.release()
    _breaker_fail(source)
    raise _SourceTransientError(str(last_err or "network error"))


def _http_get(url, timeout=15):
    return _http_get_smart(url, timeout=timeout)


_MAX_IMG_BYTES = 15 * 1024 * 1024
_PROXY_FIRST_DOMAINS = ("mgstage.com", "dmm.co.jp", "dmm.com", "fc2.com", "javbus.com")


def _proxy_url():
    """读取容器已配置的代理地址（优先 TMDB_PROXY / HTTP_PROXY，再兜底 PROWLARR_PROXY_HOST:PORT）。"""
    for k in ("JAV_PROXY", "HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "TMDB_PROXY"):
        v = (os.environ.get(k) or "").strip()
        if v:
            return v if "://" in v else f"http://{v}"
    host = (os.environ.get("PROWLARR_PROXY_HOST") or "").strip()
    port = (os.environ.get("PROWLARR_PROXY_PORT") or "").strip()
    if host and port:
        return f"http://{host}:{port}"
    return ""


def _is_image_bytes(head: bytes) -> bool:
    if not head or len(head) < 4:
        return False
    return (
        head.startswith(b"\xff\xd8\xff")               # JPEG
        or head.startswith(b"\x89PNG\r\n\x1a\n")       # PNG
        or head.startswith(b"GIF8")                    # GIF
        or (head[:4] == b"RIFF" and len(head) >= 12 and head[8:12] == b"WEBP")
    )


def _referer_for(url: str) -> str:
    low = (url or "").lower()
    if "mgstage.com" in low:
        return "https://www.mgstage.com/"
    if "fc2.com" in low:
        return "https://adult.contents.fc2.com/"
    return JAVBUS + "/"


def _http_download(url, path, timeout=20, use_proxy=None):
    """下载二进制图片到文件（自动配对应站点 Referer），校验图片魔数与大小上限。
    use_proxy=None 时：有配置代理则先代理、失败退直连；无代理直接直连。
    """
    px = _proxy_url()
    hdrs = {
        "User-Agent": UA,
        "Referer": _referer_for(url),
        "Accept-Language": "zh-CN,zh;q=0.9,ja;q=0.8",
    }
    if use_proxy is True:
        if not px:
            raise RuntimeError("no proxy configured")
        attempts = [(True, timeout)]
    elif use_proxy is False:
        attempts = [(False, timeout)]
    else:
        attempts = [(True, timeout), (False, min(8, timeout))] if px else [(False, min(10, timeout))]

    data = None
    last_err = None
    for via_px, tout in attempts:
        req = urllib.request.Request(url, headers=hdrs)
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": px, "https": px} if via_px else {})
        )
        try:
            with opener.open(req, timeout=tout) as r:
                data = r.read(_MAX_IMG_BYTES + 1)
                break
        except Exception as exc:   # noqa: BLE001
            last_err = exc
    if data is None:
        raise last_err or RuntimeError("image download failed")
    if len(data) > _MAX_IMG_BYTES or not _is_image_bytes(data[:16]):
        raise ValueError("invalid or oversized image payload")
    with open(path, "wb") as fh:
        fh.write(data)


def _field(html, label):
    """取 info 块里某个 <span class="header">label:</span> 后面的文本。"""
    m = re.search(re.escape(label) + r":</span>\s*([\s\S]*?)</p>", html)
    if not m:
        return None
    val = re.sub(r"<[^>]+>", " ", m.group(1))
    val = _html.unescape(val).replace("\xa0", " ")
    return re.sub(r"\s+", " ", val).strip()


def _abs(url):
    return url if url.startswith("http") else JAVBUS + url


def scrape_javbus(code):
    """抓取单个番号的 JavBus 元数据；页面不存在返回 None；网络错误抛异常。"""
    html = _http_get_smart(
        f"{JAVBUS}/{urllib.parse.quote(code)}",
        source="javbus",
        cookie="existmag=all",
    )
    if not html:
        return None
    m = re.search(r"<h3>([\s\S]*?)</h3>", html)
    if not m:
        return None
    h3 = re.sub(r"\s+", " ", _html.unescape(m.group(1)).replace("\xa0", " ")).strip()
    title = re.sub(r"^" + re.escape(code) + r"\s*", "", h3, flags=re.I).strip() or h3

    cm = re.search(r'class="bigImage"[^>]*>\s*<img[^>]+src="([^"]+)"', html)
    cover = _abs(cm.group(1)) if cm else None

    acts = re.findall(r'class="avatar-box"[^>]*>[\s\S]*?title="([^"]+)"', html)
    if not acts:
        acts = re.findall(r'class="avatar-box"[^>]*>[\s\S]*?<span>([^<]+)</span>', html)
    acts = [_html.unescape(a).strip() for a in acts if a.strip()]

    genres = [_html.unescape(g).strip() for g in re.findall(r'href="[^"]*?/genre/\d+"[^>]*>([^<]+)</a>', html) if g.strip()]
    samples = []
    sample_thumbs = []
    for box in re.findall(r'<a[^>]*class="sample-box"[^>]*>[\s\S]*?</a>', html):
        hm = re.search(r'href="([^"]+)"', box)
        im = re.search(r'<img[^>]+src="([^"]+)"', box)
        href_u = _abs(hm.group(1)) if hm else ""
        img_u = _abs(im.group(1)) if im else ""
        if href_u or img_u:
            samples.append(href_u or img_u)
            sample_thumbs.append(img_u or href_u)

    return {
        "code": code,
        "title": title,
        "title_full": h3,
        "actresses": acts,
        "genres": genres,
        "date": _field(html, "發行日期"),
        "length": _field(html, "長度"),
        "director": _field(html, "導演"),
        "maker": _field(html, "製作商"),
        "label": _field(html, "發行商"),
        "series": _field(html, "系列"),
        "cover": cover,
        "samples": samples,
        "sample_thumbs": sample_thumbs,
        "source": "javbus",
        "fetched_at": int(time.time()),
    }


def _mgs_cell(html, label):
    m = re.search(r"<th[^>]*>\s*" + re.escape(label) + r"[\s：:]*</th>\s*<td[^>]*>([\s\S]*?)</td>", html)
    if not m:
        return None
    raw = m.group(1)
    val = re.sub(r"<[^>]+>", " ", raw)
    val = _html.unescape(val).replace("\xa0", " ")
    val = re.sub(r"\s+", " ", val).strip()
    return val or None


def scrape_mgstage(code):
    """抓取 MGStage 素人/独占番号详情页（259LUXU-1000 / 300MIUM-999 / SIRO-5000 等）。"""
    html = _http_get_smart(
        f"https://www.mgstage.com/product/product_detail/{urllib.parse.quote(code)}/",
        source="mgstage",
        cookie="adc=1",
    )
    if not html or "not available in your region" in html.lower():
        return None
    # 标题通常在 <h1 class="tag">...</h1>，跳过顶部空 logo <h1><a href="/"></a></h1>
    title = ""
    for h1 in re.findall(r"<h1[^>]*>([\s\S]*?)</h1>", html):
        t = re.sub(r"<[^>]+>", " ", h1)
        t = re.sub(r"\s+", " ", _html.unescape(t)).strip()
        if t:
            title = t
            break
    if not title:
        return None

    cm = (
        re.search(r'class="link_magnify"[^>]*href="([^"]+)"', html)
        or re.search(r'property="og:image"[^>]*content="([^"]+)"', html)
    )
    cover = cm.group(1).strip() if cm else None

    act_raw = _mgs_cell(html, "出演")
    acts = []
    if act_raw and act_raw != "-":
        # 素人页可能带多个 <a> 或纯文本「上山瑞樹 26歳 研究員」
        td_m = re.search(r"<th[^>]*>\s*出演[\s：:]*</th>\s*<td[^>]*>([\s\S]*?)</td>", html)
        if td_m:
            links = [_html.unescape(a).strip() for a in re.findall(r"<a[^>]*>([^<]+)</a>", td_m.group(1)) if a.strip()]
            acts = links if links else [act_raw]

    genres = []
    g_m = re.search(r"<th[^>]*>\s*ジャンル[\s：:]*</th>\s*<td[^>]*>([\s\S]*?)</td>", html)
    if g_m:
        genres = [_html.unescape(g).strip() for g in re.findall(r"<a[^>]*>([^<]+)</a>", g_m.group(1)) if g.strip()]

    samples = list(dict.fromkeys(re.findall(r'class="sample_image"[^>]*href="([^"]+)"', html)))
    date_raw = _mgs_cell(html, "配信開始日") or _mgs_cell(html, "商品発売日") or ""
    dm = re.search(r"(\d{4})[/-](\d{2})[/-](\d{2})", date_raw)
    date = f"{dm.group(1)}-{dm.group(2)}-{dm.group(3)}" if dm else None

    return {
        "code": code,
        "title": title,
        "title_full": f"{code} {title}",
        "actresses": acts,
        "genres": genres,
        "date": date,
        "length": _mgs_cell(html, "収録時間"),
        "director": None,
        "maker": _mgs_cell(html, "メーカー"),
        "label": _mgs_cell(html, "レーベル"),
        "series": _mgs_cell(html, "シリーズ"),
        "cover": cover,
        "samples": samples,
        "sample_thumbs": samples,
        "source": "mgstage",
        "fetched_at": int(time.time()),
    }


def scrape_fc2(code):
    """抓取 FC2-PPV 官方详情页（adult.contents.fc2.com/article/<id>/）。"""
    m = _FC2.search(code)
    if not m:
        return None
    aid = m.group(1)
    html = _http_get_smart(
        f"https://adult.contents.fc2.com/article/{aid}/",
        source="fc2",
        cookie="wei6H=1",
    )
    if not html:
        return None
    if "お探しの商品が見つかりませんでした" in html or "未找到您要找的商品" in html:
        return None

    tm = re.search(r'property="og:title"[^>]*content="([^"]+)"', html)
    raw_title = _html.unescape(tm.group(1)).strip() if tm else ""
    if not raw_title or "FC2" == raw_title:
        return None
    title = re.sub(r"^FC2[-_ ]?PPV[-_ ]?\d+\s*", "", raw_title, flags=re.I).strip() or raw_title

    cm = re.search(r'property="og:image"[^>]*content="([^"]+)"', html)
    cover = cm.group(1).strip() if cm else None
    if cover and cover.startswith("//"):
        cover = "https:" + cover

    sm = re.search(r'/users/[^"]+">([^<]+)</a>', html)
    seller = _html.unescape(sm.group(1)).strip() if sm else None

    dm = re.search(r"(\d{4})/(\d{2})/(\d{2})", html)
    date = f"{dm.group(1)}-{dm.group(2)}-{dm.group(3)}" if dm else None

    genres = list(dict.fromkeys(
        _html.unescape(g).strip()
        for g in re.findall(r'class="tag tagTag"[^>]*>([^<]+)</a>', html)
        if g.strip()
    ))

    return {
        "code": code,
        "title": title,
        "title_full": f"{code} {title}",
        "actresses": [seller] if seller else [],
        "genres": genres,
        "date": date,
        "length": None,
        "director": None,
        "maker": seller or "FC2",
        "label": "FC2-PPV",
        "series": None,
        "cover": cover,
        "samples": [],
        "sample_thumbs": [],
        "source": "fc2",
        "fetched_at": int(time.time()),
    }


def _scrape_routed(code: str):
    """按番号形态精准路由多源抓取（不发无效请求）。返回 (meta_or_None, had_transient_error)。"""
    if _FC2.search(code):
        chain = (scrape_fc2,)
    elif _MGS_CODE_RE.match(code):
        chain = (scrape_mgstage, scrape_javbus)
    else:
        chain = (scrape_javbus, scrape_mgstage)

    had_transient = False
    for fn in chain:
        try:
            res = fn(code)
            if res and res.get("title"):
                return res, False
        except _SourceTransientError:
            had_transient = True
            continue
        except Exception:          # noqa: BLE001
            had_transient = True
            continue
    return None, had_transient


# ---------------------------------------------------------------- 缓存
_META_LOCK = threading.Lock()
_INFLIGHT: dict[str, threading.Event] = {}
_NEG_CACHE: dict[str, float] = {}
_NEG_TTL = 300.0


def _cache_path(code):
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", code)
    return Path(CACHE_DIR) / (safe + ".json")


def get_meta(code, refresh=False, ttl=7 * 24 * 3600):
    """番号 → 元数据；先读缓存，过期/缺失再抓（单飞去重 + 原子落盘 + 5 分钟负缓存）。"""
    key = (code or "").strip().upper()
    if not key:
        return None
    p = _cache_path(key)
    while True:
        if not refresh:
            if p.exists():
                try:
                    d = json.loads(p.read_text("utf-8"))
                    if time.time() - d.get("fetched_at", 0) < ttl:
                        return d
                except Exception:
                    pass
            with _META_LOCK:
                neg_ts = _NEG_CACHE.get(key)
                if neg_ts is not None and time.time() - neg_ts < _NEG_TTL:
                    return None
                waiter = _INFLIGHT.get(key)
                if waiter is None:
                    ev = threading.Event()
                    _INFLIGHT[key] = ev
                    break
            waiter.wait(timeout=20)
            continue
        else:
            with _META_LOCK:
                _NEG_CACHE.pop(key, None)
                waiter = _INFLIGHT.get(key)
                if waiter is None:
                    ev = threading.Event()
                    _INFLIGHT[key] = ev
                    break
            waiter.wait(timeout=20)
            refresh = False

    stale_cached = None
    if p.exists():
        try:
            stale_cached = json.loads(p.read_text("utf-8"))
        except Exception:
            stale_cached = None

    try:
        try:
            d, had_transient = _scrape_routed(key)
        except Exception:
            d, had_transient = None, True
        if not d:
            # 只有所有源均明确 404/无此番号时才写入 5 分钟负缓存；
            # 若因临时网络抖动/熔断跳过，绝不写入负缓存，避免误杀像 SONE-460 这样的有效番号！
            if not had_transient:
                with _META_LOCK:
                    if len(_NEG_CACHE) > 2048:
                        _NEG_CACHE.clear()
                    _NEG_CACHE[key] = time.time()
            # 极端无网/无代理保底：若本地有旧缓存，降级返回旧缓存而不是空
            return stale_cached if (stale_cached and stale_cached.get("title")) else None
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(f"{p.name}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), "utf-8")
            os.replace(tmp, p)
        except Exception:
            pass
        with _META_LOCK:
            _NEG_CACHE.pop(key, None)
        return d
    finally:
        with _META_LOCK:
            done_ev = _INFLIGHT.pop(key, None)
            if done_ev is not None:
                done_ev.set()


# ---------------------------------------------------------------- NFO 与封面
def build_nfo(meta):
    """生成 Jellyfin/Kodi 标准 movie NFO 文本（存成 movie.nfo）。"""
    code = meta.get("code") or ""
    title = meta.get("title") or code

    def esc(s):
        return (str(s or "").replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;").replace('"', "&quot;"))

    lines = ['<?xml version="1.0" encoding="utf-8" standalone="yes"?>', "<movie>"]
    lines.append(f"  <title>{esc(title)}</title>")
    lines.append(f"  <originaltitle>{esc(meta.get('title_full') or title)}</originaltitle>")
    lines.append(f'  <uniqueid type="jav" default="true">{esc(code)}</uniqueid>')
    if meta.get("date"):
        lines.append(f"  <premiered>{esc(meta['date'])}</premiered>")
    if meta.get("director"):
        lines.append(f"  <director>{esc(meta['director'])}</director>")
    if meta.get("maker"):
        lines.append(f"  <studio>{esc(meta['maker'])}</studio>")
    for a in meta.get("actresses", []):
        lines.append(f"  <actor><name>{esc(a)}</name><role>Actress</role></actor>")
    for g in meta.get("genres", []):
        lines.append(f"  <genre>{esc(g)}</genre>")
    if meta.get("series"):
        lines.append(f"  <tag>系列:{esc(meta['series'])}</tag>")
    lines.append(f"  <tag>{esc(code)}</tag>")
    lines.append("</movie>")
    return "\n".join(lines) + "\n"


_UNCENSORED_CODE_RE = re.compile(
    r"^(?:FC2|1PONDO|HEYZO|CARIB|CARIBBEAN|10MUSUME|PACO|PACOPACOMAMA|TOKYO[-_]?HOT|GACHINCO|LAFORET|C0930|H0930|H4610|KI0)",
    re.I,
)
_UNCENSORED_NAME_RE = re.compile(
    r"(?:[-_ .](?:UC|U|UNCENSORED|LEAK|LEAKED)\b|无码|無碼|破解|流出)",
    re.I,
)
_CENSOR_GENRE_SET = {"无码", "無碼", "有码", "有碼", "uncensored", "censored"}


def _is_genuinely_uncensored(code: str, nfo_path) -> bool:
    """结合番号规则与目录/视频文件名判断是否为真正的无码片（防止 JavSP 旧 NFO 误标）。"""
    if code and _UNCENSORED_CODE_RE.match(code):
        return True
    p = Path(nfo_path).parent
    cands = [p.name]
    try:
        for fn in os.listdir(p):
            if os.path.splitext(fn)[1].lower() in (".mp4", ".mkv", ".wmv", ".avi", ".mov", ".ts", ".m2ts"):
                cands.append(os.path.splitext(fn)[0])
    except OSError:
        pass
    return any(_UNCENSORED_NAME_RE.search(c) for c in cands)


def parse_nfo(nfo_path):
    """解析本地 movie.nfo 里的 JAV 元数据；兼容本站 / JavSP / MDC / AVDC / MetaTube 格式。"""
    try:
        import xml.etree.ElementTree as ET
        tree = ET.parse(str(nfo_path))
        root = tree.getroot()
    except Exception:
        return None
    if root.tag != "movie":
        return None
    code = ""
    # 1. 优先读 <uniqueid type="jav|num|av|javbus|javdb|dmm">
    for uid in root.findall("uniqueid"):
        utype = (uid.attrib.get("type") or "").strip().lower()
        utxt = (uid.text or "").strip()
        if utxt and utype in ("jav", "num", "av", "javbus", "javdb", "dmm", ""):
            code = extract_code(utxt) or utxt.upper()
            break
    # 2. 回落 <num> / <id>（MDC / AVDC / JavSP 常用标签）
    if not code:
        for tag in ("num", "id"):
            val = (root.findtext(tag) or "").strip()
            if val:
                code = extract_code(val) or val.upper()
                break
    # 3. 再从 <title> 或父目录名提取番号（仅当不是 TMDB 电影）
    if not code:
        has_tmdb = any((u.attrib.get("type") or "").lower() in ("tmdb", "imdb") for u in root.findall("uniqueid"))
        if not has_tmdb:
            code = extract_code(root.findtext("title") or "") or extract_code(Path(nfo_path).parent.name) or ""
    if not code:
        return None
    title = (root.findtext("title") or "").strip() or code
    # 去掉标题开头重复的番号前缀（如 "JUR-568 标题" → "标题"），让卡片更清爽
    clean_title = re.sub(r"^(?:\[)?" + re.escape(code) + r"(?:\])?\s*[-:]?\s*", "", title, flags=re.I).strip()
    if clean_title:
        title = clean_title
    date = (root.findtext("premiered") or root.findtext("releasedate") or "").strip()
    studio = (root.findtext("studio") or root.findtext("maker") or "").strip()
    actresses = []
    seen_act = set()
    for act in root.findall("actor"):
        nm = (act.findtext("name") or "").strip()
        if nm and nm not in seen_act:
            seen_act.add(nm)
            actresses.append(nm)
    truly_uc = _is_genuinely_uncensored(code, nfo_path)
    genres = []
    seen_g = set()
    for g in root.findall("genre"):
        gt = (g.text or "").strip()
        # 跳过 JavSP 生成的逗号拼接整行重复标签
        if not gt or "," in gt or "，" in gt:
            continue
        # 过滤旧 JavSP NFO 误标的「无码」标签（仅当番号/文件名确证为无码时才保留）
        if gt.lower() in _CENSOR_GENRE_SET and not truly_uc:
            continue
        if gt not in seen_g:
            seen_g.add(gt)
            genres.append(gt)
    return {
        "code": code,
        "title": title,
        "date": date,
        "studio": studio,
        "actresses": actresses,
        "genres": genres,
    }


def crop_poster(src_path, dst_path, target_ratio=2.0 / 3.0):
    """把 JavBus 的 800×538 横版双面图裁成竖版海报（取右半，再按 2:3 收窄）。"""
    try:
        from PIL import Image
    except ImportError:
        return False
    try:
        with Image.open(src_path) as img:
            w, h = img.size
            out = img
            if w > h:
                right = img.crop((w // 2, 0, w, h))
                tw = int(h * target_ratio)
                if tw <= right.width:
                    right = right.crop((right.width - tw, 0, right.width, h))
                out = right
            if out.mode not in ("RGB", "L"):
                out = out.convert("RGB")
            out.save(dst_path, format="JPEG", quality=90)
        return True
    except Exception:
        return False


POSTER_DIR = os.path.join(CACHE_DIR, "poster")


def _safe_name(code):
    return re.sub(r"[^A-Za-z0-9._-]", "_", code)


def get_poster_path(code, refresh=False):
    """下载并裁出竖版海报，返回本地文件路径；失败返回 None。

    缓存到 STATE_DIR/jav/poster/<番号>.jpg，命中秒回；拉取/裁剪失败不缓存
    错误（下次重试）。JavBus 封面是 800×538 横版双面图，取右半再收成 2:3。
    """
    if not code:
        return None
    p = os.path.join(POSTER_DIR, _safe_name(code) + ".jpg")
    if not refresh and os.path.exists(p) and os.path.getsize(p) > 0:
        return p
    meta = get_meta(code, refresh=refresh)
    if not meta or not meta.get("cover"):
        return None
    tid = threading.get_ident()
    tmp = f"{p}.{tid}.tmp"
    cropped_tmp = f"{p}.{tid}.crop.jpg"
    try:
        os.makedirs(POSTER_DIR, exist_ok=True)
        _http_download(meta["cover"], tmp)
        if crop_poster(tmp, cropped_tmp):
            os.replace(cropped_tmp, p)
            if os.path.exists(tmp):
                os.remove(tmp)
        else:
            # 无 PIL（或裁剪失败）：原图兜底（已校验图片魔数），别让卡片空着。
            os.replace(tmp, p)
        if os.path.exists(p) and os.path.getsize(p) > 0:
            return p
        return None
    except Exception:
        for f in (tmp, cropped_tmp):
            if os.path.exists(f):
                try:
                    os.remove(f)
                except OSError:
                    pass
        return None


FANART_DIR = os.path.join(CACHE_DIR, "fanart")
SAMPLE_DIR = os.path.join(CACHE_DIR, "samples")


def get_sample_path(code, index, quality="thumb"):
    """下载并缓存第 index 张剧照预览图，返回本地路径；失败或越界返回 None。

    双清晰度分流：
    - quality="thumb"（缩略图网格）：优先直取 JavBus 自托管 /pics/sample/（5~15KB，秒开极稳）；
    - quality="full"（点击放大看大图）：按需拉高清原图；若原图在已知被墙域（mgstage.com）
      或超时失败，立刻回落到已缓存的 thumb，保证绝不裂图。
    """
    if not code or index < 0 or index > 30:
        return None
    is_thumb = str(quality or "thumb").lower() != "full"
    suffix = "_t.jpg" if is_thumb else ".jpg"
    p = os.path.join(SAMPLE_DIR, f"{_safe_name(code)}_{index}{suffix}")
    if os.path.exists(p) and os.path.getsize(p) > 0:
        return p

    meta = get_meta(code)
    if meta and "sample_thumbs" not in meta and meta.get("samples"):
        # 兼容旧缓存（未存 sample_thumbs）：单飞刷新一次补齐自托管缩略图地址
        meta = get_meta(code, refresh=True) or meta
    samples = (meta or {}).get("samples") or []
    thumbs = (meta or {}).get("sample_thumbs") or []
    if index >= len(samples) and index >= len(thumbs):
        return None
    full_u = samples[index] if index < len(samples) else ""
    thumb_u = thumbs[index] if index < len(thumbs) else ""

    if is_thumb:
        urls = [u for u in (thumb_u, full_u) if u]
    else:
        urls = [u for u in (full_u, thumb_u) if u]

    seen_u = []
    for u in urls:
        if u not in seen_u:
            seen_u.append(u)
    tmp = f"{p}.{threading.get_ident()}.tmp"
    os.makedirs(SAMPLE_DIR, exist_ok=True)
    has_proxy = bool(_proxy_url())
    for u in seen_u:
        # 缩略图（JavBus 自托管）直连最快；高清原图若在已知被墙域（mgstage/dmm）优先走代理，否则先直连后代理
        proxy_first = (not is_thumb) and has_proxy and any(dom in u for dom in _PROXY_FIRST_DOMAINS)
        attempts = [True, False] if proxy_first else ([False, True] if (not is_thumb and has_proxy) else [False])
        for use_px in attempts:
            try:
                _http_download(u, tmp, timeout=10 if is_thumb else 12, use_proxy=use_px)
                os.replace(tmp, p)
                if os.path.exists(p) and os.path.getsize(p) > 0:
                    return p
            except Exception:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
    if not is_thumb:
        return get_sample_path(code, index, quality="thumb")
    return None


def get_fanart_path(code, refresh=False):
    """下载横版封面原图（不做裁剪），返回本地路径；失败返回 None。"""
    if not code:
        return None
    p = os.path.join(FANART_DIR, _safe_name(code) + ".jpg")
    if not refresh and os.path.exists(p) and os.path.getsize(p) > 0:
        return p
    meta = get_meta(code, refresh=refresh)
    if not meta or not meta.get("cover"):
        return None
    tmp = f"{p}.{threading.get_ident()}.tmp"
    try:
        os.makedirs(FANART_DIR, exist_ok=True)
        _http_download(meta["cover"], tmp)
        os.replace(tmp, p)
        if os.path.exists(p) and os.path.getsize(p) > 0:
            return p
        return None
    except Exception:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        return None


# ---------------------------------------------------------------- 8×8 (64帧) 时间轴拼图预览
PREVIEW_DIR = os.path.join(CACHE_DIR, "previews")
_PREVIEW_LOCK = threading.Lock()
_PREVIEW_GEN_SEM = threading.Semaphore(2)
_PREVIEW_INFLIGHT: dict[str, threading.Event] = {}
_PREVIEW_BG_Q: list[str] = []
_PREVIEW_BG_SET: set[str] = set()
_PREVIEW_BG_EV = threading.Event()
_PREVIEW_BG_STARTED = False


def _preview_cache_key(video_path: str, st, cols: int, rows: int, cell_w: int, cell_h: int) -> str:
    import hashlib
    raw = f"{os.path.abspath(video_path)}|{st.st_size}|{int(st.st_mtime)}|{cols}x{rows}|{cell_w}x{cell_h}"
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:20]


def _probe_video_info(video_path: str):
    """用 ffprobe 读取视频总时长与真实显示宽高比 (duration, dar)。"""
    import subprocess
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "format=duration:stream=width,height,sample_aspect_ratio,display_aspect_ratio",
                "-of", "json",
                video_path,
            ],
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        data = json.loads(out.decode("utf-8", "replace"))
        dur = float((data.get("format") or {}).get("duration") or 0)
        dar = 16.0 / 9.0
        streams = data.get("streams") or []
        if streams:
            st0 = streams[0]
            w = float(st0.get("width") or 0)
            h = float(st0.get("height") or 0)
            dar_str = str(st0.get("display_aspect_ratio") or "")
            sar_str = str(st0.get("sample_aspect_ratio") or "")
            if ":" in dar_str:
                try:
                    a, b = dar_str.split(":", 1)
                    if float(a) > 0 and float(b) > 0:
                        dar = float(a) / float(b)
                except ValueError:
                    pass
            elif w > 0 and h > 0:
                sar = 1.0
                if ":" in sar_str:
                    try:
                        a, b = sar_str.split(":", 1)
                        if float(a) > 0 and float(b) > 0:
                            sar = float(a) / float(b)
                    except ValueError:
                        pass
                dar = (w * sar) / h
        dar = max(0.4, min(3.0, dar))
        return (dur if dur > 0 else 0.0), dar
    except Exception:              # noqa: BLE001
        return 0.0, 16.0 / 9.0


def _cell_dims_for_dar(dar: float, base: int = 720):
    """按视频真实显示比例计算每格偶像素宽高（默认每格 720px 宽 → 8×8 输出 5760×3240 超高清大图），零黑边、零拉伸。"""
    if dar >= 1.0:
        cw = base
        ch = max(160, int(round(base / dar / 2.0) * 2))
    else:
        ch = base
        cw = max(160, int(round(base * dar / 2.0) * 2))
    return cw, ch


def _extract_one_frame(video_path: str, sec: float, cell_w: int, cell_h: int):
    import io
    import subprocess
    from PIL import Image
    # 先校正非方形像素（SAR），再用 lanczos 高清缩放到 (cell_w, cell_h)，-q:v 2 保留最高细节
    vf = f"scale=trunc(iw*sar/2)*2:ih,setsar=1,scale={cell_w}:{cell_h}:flags=lanczos"
    try:
        raw = subprocess.check_output(
            [
                "ffmpeg", "-nostdin", "-loglevel", "error",
                "-ss", f"{max(0.0, sec):.2f}",
                "-i", video_path,
                "-frames:v", "1",
                "-vf", vf,
                "-f", "image2pipe",
                "-vcodec", "mjpeg",
                "-q:v", "2",
                "pipe:1",
            ],
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        if not raw:
            return None
        with Image.open(io.BytesIO(raw)) as im:
            return im.convert("RGB")
    except Exception:              # noqa: BLE001
        return None


def get_preview_sheet(video_path: str, cols: int = 8, rows: int = 8, cell_w: int = 0, cell_h: int = 0, generate: bool = True):
    """生成或读取单张 8×8（64帧）时间轴拼图大图（按原视频真实比例）及对应时间戳元数据。

    返回 dict: {key, img_path, duration, cols, rows, cell_w, cell_h, timestamps, mtime}；
    未命中且 generate=False 时返回 None。
    """
    if not video_path or not os.path.isfile(video_path):
        return None
    try:
        st = os.stat(video_path)
    except OSError:
        return None

    # v4 key：超高清（每格 720px → 5760×3240，lanczos + Q92 4:4:4）
    key = _preview_cache_key(video_path, st, cols, rows, cell_w or -720, cell_h or -720)
    img_path = os.path.join(PREVIEW_DIR, f"{key}.jpg")
    meta_path = os.path.join(PREVIEW_DIR, f"{key}.json")

    def _read_cached():
        if os.path.isfile(img_path) and os.path.getsize(img_path) > 0 and os.path.isfile(meta_path):
            try:
                info = json.loads(Path(meta_path).read_text("utf-8"))
                info["img_path"] = img_path
                info["key"] = key
                info["mtime"] = int(os.path.getmtime(img_path))
                return info
            except Exception:
                pass
        return None

    cached = _read_cached()
    if cached is not None:
        return cached
    if not generate:
        return None

    while True:
        with _PREVIEW_LOCK:
            waiter = _PREVIEW_INFLIGHT.get(key)
            if waiter is None:
                ev = threading.Event()
                _PREVIEW_INFLIGHT[key] = ev
                break
        waiter.wait(timeout=60)
        cached = _read_cached()
        if cached is not None:
            return cached
        return None

    try:
        from concurrent.futures import ThreadPoolExecutor
        from PIL import Image

        duration, dar = _probe_video_info(video_path)
        if duration <= 1.0:
            return None
        if cell_w <= 0 or cell_h <= 0:
            cell_w, cell_h = _cell_dims_for_dar(dar, base=720)
        total = cols * rows
        # 避开片头 3% 与片尾 3%，均匀覆盖全片 64 个时间节点
        start_t = duration * 0.03
        end_t = duration * 0.97
        step = (end_t - start_t) / max(1, total - 1)
        timestamps = [round(start_t + i * step, 1) for i in range(total)]

        frames = [None] * total
        with _PREVIEW_GEN_SEM:
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix="jav-sheet") as pool:
                futs = {pool.submit(_extract_one_frame, video_path, sec, cell_w, cell_h): idx for idx, sec in enumerate(timestamps)}
                for fut, idx in futs.items():
                    try:
                        frames[idx] = fut.result()
                    except Exception:
                        frames[idx] = None

        if not any(f is not None for f in frames):
            return None

        sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (12, 15, 22))
        for idx, im in enumerate(frames):
            if im is None:
                continue
            r, c = divmod(idx, cols)
            sheet.paste(im, (c * cell_w, r * cell_h))

        os.makedirs(PREVIEW_DIR, exist_ok=True)
        tid = threading.get_ident()
        tmp_img = f"{img_path}.{tid}.tmp"
        sheet.save(tmp_img, format="JPEG", quality=92, subsampling=0, optimize=True)
        os.replace(tmp_img, img_path)

        info = {
            "duration": round(duration, 1),
            "cols": cols,
            "rows": rows,
            "cell_w": cell_w,
            "cell_h": cell_h,
            "timestamps": timestamps,
            "created_at": int(time.time()),
        }
        tmp_meta = f"{meta_path}.{tid}.tmp"
        Path(tmp_meta).write_text(json.dumps(info, ensure_ascii=False), "utf-8")
        os.replace(tmp_meta, meta_path)

        info["img_path"] = img_path
        info["key"] = key
        info["mtime"] = int(os.path.getmtime(img_path))
        return info
    except Exception:              # noqa: BLE001
        return None
    finally:
        with _PREVIEW_LOCK:
            done_ev = _PREVIEW_INFLIGHT.pop(key, None)
            if done_ev is not None:
                done_ev.set()


def _preview_bg_worker():
    while True:
        _PREVIEW_BG_EV.wait(timeout=30)
        while True:
            with _PREVIEW_LOCK:
                if not _PREVIEW_BG_Q:
                    _PREVIEW_BG_EV.clear()
                    break
                vp = _PREVIEW_BG_Q.pop(0)
                _PREVIEW_BG_SET.discard(vp)
            try:
                get_preview_sheet(vp, generate=True)
            except Exception:      # noqa: BLE001
                pass
            time.sleep(0.5)


def enqueue_preview_sheet(video_path: str) -> None:
    """新片入库后丢进单线程低优先级后台队列生成 8×8 拼图，绝不阻塞入库。"""
    global _PREVIEW_BG_STARTED
    if not video_path or not os.path.isfile(video_path):
        return
    with _PREVIEW_LOCK:
        if video_path in _PREVIEW_BG_SET or len(_PREVIEW_BG_Q) >= 200:
            return
        _PREVIEW_BG_Q.append(video_path)
        _PREVIEW_BG_SET.add(video_path)
        if not _PREVIEW_BG_STARTED:
            _PREVIEW_BG_STARTED = True
            threading.Thread(target=_preview_bg_worker, name="jav-preview-bg", daemon=True).start()
        _PREVIEW_BG_EV.set()


if __name__ == "__main__":
    import sys
    for arg in sys.argv[1:]:
        code = extract_code(arg)
        print(f"[{arg}] -> {code}")
        if code:
            m = get_meta(code, refresh=True)
            if m:
                print(f"   title     : {m.get('title')}")
                print(f"   actresses : {m.get('actresses')}")
                print(f"   genres    : {m.get('genres', [])[:6]}")
                print(f"   date/length/maker/label/series: {m.get('date')} / {m.get('length')} / {m.get('maker')} / {m.get('label')} / {m.get('series')}")
                print(f"   cover     : {m.get('cover')}")
                nfo = build_nfo(m)
                print(f"   NFO head  : {nfo.splitlines()[1:4]}")
            else:
                print("   -> 未命中/抓取失败")
