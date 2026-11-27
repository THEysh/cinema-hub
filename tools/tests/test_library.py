"""入库页（/api/library）的回归测试。

跑法：
    python tools/tests/test_library.py                 # 宿主机（读 .env 的端口）
    docker exec finder sh -c 'cd /app && python3 tests/test_library.py'

为什么需要这些断言：
  1. 「隐藏成人」如果只是前端 CSS 藏起来，数据仍然会下发到浏览器 —— 那样和
     「把片名写在纸上放桌上」没区别。这里钉住的是**服务端过滤**。
  2. 成人封面接口的参数来自 URL，`rel=../../` 会变成一个随便读宿主机文件的口子。
  3. 入库页把「一条种子一行」换成了「一部片一张卡」，最怕的是聚合键退化成
     一条记录一张卡（58 条记录 = 58 张同名卡），以及成人被误当 TMDB 条目去识别。
  4. 顺带钉住今天发现的那个老 bug：`#brushMain{display:block}` 压过了
     `main[hidden]`，切页时刷流页整块还留在上面。
  5. 手动识别：id 一旦定下来就是目录名与 nfo 的唯一依据，所以「前端传的标题
     不采信、只收 id」这件事必须钉住；「▶」跳 Jellyfin 的 302 也不能退化成
     直接把发布名拼进 Jellyfin 的搜索框（那基本等于搜不到）。

finder 不在线时第三组（真请求）自动跳过。
"""

import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
ROOT = os.path.dirname(TOOLS)

ok = 0
fail = 0
skip = 0


def check(cond, name, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print("  \u2713 %s" % name)
    else:
        fail += 1
        print("  \u2717 %s" % name)
        if detail:
            for line in str(detail).splitlines():
                print("      " + line)


def note(name):
    global skip
    skip += 1
    print("  - %s（跳过）" % name)


def read(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def env_map():
    out = {}
    path = os.path.join(ROOT, ".env")
    if not os.path.exists(path):
        return out
    for line in read(path).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def http_get(port, path, timeout=25):
    url = "http://127.0.0.1:%d%s" % (port, path)
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(url, headers=_auth_headers(port))
        with op.open(req, timeout=timeout) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", ""), exc.read()


_AUTH_CACHE = {}


def _auth_headers(port=None):
    """鉴权头：用 .env 的 FINDER_USER / FINDER_PASS 登录，换成 Cookie。

    ★ 登录方式只有账户密码（2026-11-11 砍掉了令牌兼容），所以这里只需要 POST /login。
    两个都没配时返回空 —— 测试会因为 401 变红，提醒「开了鉴权但没给凭据」。
    """
    if port is None:
        return {}
    if port in _AUTH_CACHE:
        return _AUTH_CACHE[port]
    env = env_map()
    user, pw = env.get("FINDER_USER", ""), env.get("FINDER_PASS", "")
    if not (user and pw):
        return {}
    body = urllib.parse.urlencode({"user": user, "pass": pw}).encode()
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        op.open(urllib.request.Request(
            "http://127.0.0.1:%d/login" % port, data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"}), timeout=10)
        return {}
    except urllib.error.HTTPError as exc:
        set_cookie = exc.headers.get("Set-Cookie", "") if exc.code == 302 else ""
    except Exception:                       # noqa: BLE001
        return {}
    cookie = set_cookie.split(";")[0].strip()
    hdrs = {"Cookie": cookie} if cookie.startswith("mpj_token=") else {}
    _AUTH_CACHE[port] = hdrs
    return hdrs



class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不让 urllib 自动跟随 302 —— /jf 的正确性全在 Location 里。"""

    def redirect_request(self, *a, **kw):
        return None


def http_noredirect(port, path, timeout=25):
    """返回 (status, headers)；不跟随重定向。"""
    url = "http://127.0.0.1:%d%s" % (port, path)
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with op.open(urllib.request.Request(url, headers=_auth_headers(port)),
                     timeout=timeout) as r:
            return r.status, r.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers


def http_post(port, path, obj, timeout=60):
    url = "http://127.0.0.1:%d%s" % (port, path)
    body = json.dumps(obj).encode("utf-8")
    hdrs = {"Content-Type": "application/json"}
    hdrs.update(_auth_headers(port))
    req = urllib.request.Request(url, data=body, method="POST", headers=hdrs)
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def port_open(port):
    s = socket.socket()
    s.settimeout(1.0)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def main():
    srv = read(os.path.join(TOOLS, "server.py"))
    html = read(os.path.join(TOOLS, "index.html"))

    print("[1] 后端：聚合、成人过滤、路由")
    check("def library_payload(include_adult=True)" in srv, "library_payload 存在")
    check('if kind == "adult" and not include_adult:' in srv,
          "成人是在**服务端**过滤的（不是前端藏）")
    # 聚合键：有 tmdb_id 按 id 合（多季/多版本归一张卡）；没有就按剧名根 / 片名目录
    check('key = "%s:%s" % (tmk, tid)' in srv,
          "有 TMDB id 时按 id 聚合")
    check('head = (rel.split("/")[0] if rel else "") if kind in ("tv", "movies")' in srv,
          "没有 id 时剧集/电影按第一段（剧名根）合，同一部剧只出一张卡")
    check('LIB_MAX_ROWS' in srv, "记录上限常量存在（不再默认 20 条截断）")
    check('"paths": dict(organizer.KIND_DIRS)' in srv, "下发媒体库根（移动弹窗要用）")
    for route in ("/api/library", "/api/library/poster", "/api/library/detail",
                  "/api/adult/cover"):
        check('path == "%s"' % route in srv, "路由 %s" % route)
    check("def lib_poster_path(" in srv and "def lib_detail(" in srv,
          "海报路径缓存 / 详情函数存在")
    check("_LIB_POSTER_FILE" in srv and "lib_poster.json" in srv,
          "海报路径落盘（重启不用再问一遍 TMDB）")

    print("\n[2] 成人封面接口不能越界")
    check("def adult_cover_path(" in srv, "adult_cover_path 存在")
    check('any(s in ("", ".", "..") for s in rel.split("/"))' in srv,
          "拒绝 .. 路径段")
    check("p.startswith(base + os.sep)" in srv,
          "realpath 必须落在成人库根内")
    check('_ADULT_COVER_NAMES = ("folder.jpg"' in srv,
          "只认白名单文件名（folder/poster/cover/fanart）")

    print("\n[3] 前端：导航、页面、聚合卡片")
    check('data-v="lib"' in html, "导航多了「入库」入口")
    check('id="orgMain"' in html, "入库页容器存在")
    check("#orgMain[hidden]{display:none}" in html,
          "入库页有自己的 [hidden] 规则（ID 选择器会压过 main[hidden]）")
    check("#brushMain[hidden]{display:none}" in html,
          "刷流页补上了 [hidden]（切页时不再整块留在上面）")
    # 侧栏那个老模块必须彻底消失：搜索页里不该再有 #org 容器
    search_main = html[html.index('<main id="searchMain"'):html.index('<main id="discoverMain"')]
    check('id="org"' not in search_main, "搜索页侧栏不再有入库记录面板")
    check("function loadOrg(force)" in html and "/api/library?adult=" in html,
          "前端从 /api/library 取数据，并带上成人开关")
    check("finder.lib.adult" in html and 'id="orgAdultBtn"' in html,
          "「成人」是独立开关 + 本地记住")
    check("libAdultShown() ? '1' : '0'" in html,
          "没打开开关时请求 adult=0（数据不落地到浏览器）")
    # ★ 成人不能是 chips 的同类项：平铺一个高亮的「成人 18」，投屏/共享屏幕
    #   时等于替用户先展示了一次。chips 只能有「类型」这一个维度。
    libkind_line = html[html.index("const LIBKIND = ["):html.index("const LIB_ADULT_KEY")]
    check("'adult'" not in libkind_line,
          "成人不在类型 chips 里（chips 只有 全部/电影/剧集/其他/失败）")
    check('id="orgAdultWrap"' in html and "libadult-sec" in html,
          "成人单独成块（独立于类型网格）")
    check("function libAdultGroups()" in html and "if (!libAdultShown()) return [];" in html,
          "成人块只在开关打开时才有内容")
    check("function libCard(" in html and "libGroups.find" in html,
          "卡片渲染 / 详情查找存在")
    check("openLibSheet" in html, "详情弹层存在")
    check('data-jf=' in html and "function jfURL(" in html,
          "入库页「▶」走 Jellyfin（同源 /jf 302）")
    check("openMatchSheet" in html and 'id="matchov"' in html,
          "手动识别弹层存在")
    check("'lib'" in html and "v0 === 'lib'" in html,
          "?v=lib 可以直接落到入库页")
    check("libImgFail" in html, "海报拉不到时回落字母块（不是一块空白）")
    check(".libck input{appearance:none" in html,
          "勾选框自绘（原生白方块在深色海报上太扎眼）")

    print("\n[4] 手机端（390px）护栏")
    media = html[html.index("@media (max-width:560px){\n    #orgMain"):]
    check("#orgMain{" in media and "env(safe-area-inset-bottom" in media,
          "入库页给底部 tab 栏留白")
    check(".libbar .dchips{flex:1 1 100%}" in media,
          "筛选 chips 独占整行（不和搜索框挤）")
    check(".libbatch .orgall,.libbatch #orgclr{display:none}" in media,
          "窄屏批量条只留「已选 / 重识别 / 删除」")
    check("bottom:calc(78px + env(safe-area-inset-bottom,0px))" in media,
          "批量条抬到底部 tab 栏上面")
    check("-webkit-line-clamp:5" in media,
          "窄屏简介 5 行截断（滚动截半句看着像坏了）")

    print("\n[5] 手动识别 + Jellyfin 深链（静态）")
    org = read(os.path.join(TOOLS, "organizer.py"))
    check("def manual_match(src, tid, kind=" in org, "organizer.manual_match 存在")
    # ★ 顺序：pending_meta 必须在 reidentify **之前**写进去 —— reidentify 内部
    #   持锁并立刻调用 organize_entry，晚了就赶不上这一次入库。
    seg = org[org.index("def manual_match("):]
    seg = seg[:seg.index("def _safe_subdir(")]
    check("set_pending_meta(os.path.basename(src), meta)" in seg,
          "按 basename(src) 写 pending_meta（与 organize_entry 的 key 一致）")
    check(seg.index("set_pending_meta") < seg.index("reidentify(src"),
          "先写 pending_meta，再 reidentify")
    check("tid.isdigit()" in seg, "tmdb_id 必须是纯数字（不认 URL / 带前缀的 id）")
    check('"kind": "tv" if k == "tv" else "movies"' in seg,
          "meta.kind 用媒体库那一层（movies/tv），不是 TMDB 的 movie")
    check("data.get(\"title\") or data.get(\"name\")" in seg or
          "data.get('title') or data.get('name')" in seg,
          "片名/年份按 id 现查，不采信前端传来的标题")

    check("def tmdb_match_search(" in srv, "tmdb_match_search 存在")
    check("def _match_queries(" in srv, "发布名 → 候选搜索词（_match_queries）存在")
    mq = srv[srv.index("def _match_queries("):srv.index("def search_all(")]
    check("sorted(segs, key=len, reverse=True)" in mq,
          "中文段按长度优先（方括号里的片名会先于「日语/简繁中字」被搜）")
    check("_MATCH_NOISE" in mq, "语言/字幕标签不当片名去搜")
    check('path == "/api/match/search"' in srv, "路由 /api/match/search")
    check('parsed.path == "/api/library/match"' in srv, "路由 POST /api/library/match")

    check("def jf_find_item(" in srv and "def jf_server_id(" in srv,
          "Jellyfin itemId / serverId 查询存在")
    jf = srv[srv.index("def jf_find_item("):srv.index("def search_all(")]
    check('Authorization\': \'MediaBrowser Token="%s"' in jf.replace("\\", "") or
          'MediaBrowser Token="%s"' in jf,
          "用 Authorization 头（Jellyfin 不认 ?api_key=）")
    check('path == "/jf"' in srv, "路由 /jf（302 到 Jellyfin）")
    check('"#/details?id=%s&serverId=%s"' in srv, "命中时跳详情页")
    check('"#/search?query=%s&serverId=%s"' in srv, "没命中退到 Jellyfin 搜索页")
    check("parse_release(t).get(\"title\")" in srv or "parse_release(t).get('title')" in srv,
          "发布名先洗一遍再查 Jellyfin（否则一条都搜不到）")

    # ★ itemId 缓存必须能被改库的动作主动作废：Jellyfin 给「换了路径的文件」发的
    #   是新 id，缓存留 5 分钟，这段时间点「▶」就是打开一个不存在的详情页。
    check("def jf_forget(" in srv, "改动库内路径后能清 itemId 缓存（jf_forget）")
    check("_JF_ITEM.clear()" in srv[srv.index("def jf_forget("):
                                 srv.index("def jf_find_item(")],
          "jf_forget 清的就是 _JF_ITEM")
    def _body(name):
        """取某个实现体/路由段的源码（到下一个 `    def ` 为止）。"""
        i = srv.index(name)
        j = srv.find("\n    def ", i + 1)
        return srv[i:(j if j > 0 else len(srv))]

    # ★ 2026-11-26：删除/移动的实现体已提成 `_delete_route` / `_relocate_route`
    #   （同步与后台任务共用同一份逻辑），所以要看实现体，不能只看路由那几行。
    for seg_src, why in (
            (_body('parsed.path == "/api/reidentify"'), "重新识别后清缓存"),
            (_body('parsed.path == "/api/library/match"'), "手动识别后清缓存"),
            (_body("def _relocate_route("), "移动 / 改名后清缓存"),
            (_body("def _delete_route("), "删除后清缓存"),
    ):
        check("jf_forget()" in seg_src, why)

    # ---- finder 与 Jellyfin 是两套独立刮削，「同步」要靠 Jellyfin 自己的识别通道
    check("def jf_remote_search(" in org, "用 Jellyfin 的识别搜索（RemoteSearch）")
    check('"/Items/RemoteSearch/" + typ' in org, "按 Movie/Series 分派识别搜索")
    check("def jf_apply_identify(" in org, "能把选中的结果套到条目上（Apply）")
    check("replaceAllImages=false" in org,
          "套用识别时不换已有图片（replaceAllImages=false）")
    check("def jf_force_identify(" in org, "把条目强制认成指定 tmdb id")
    check("def jf_sync_meta(" in org, "入库后核对 Jellyfin 是否跟上（jf_sync_meta）")
    # ★ 顺序/语义：nfo 改了不代表 Jellyfin 会改口 —— 实测改 nfo + FullRefresh
    #   ProviderIds 不动，所以主路径必须是识别通道，Refresh 只能当兜底。
    ffi = org[org.index("def jf_force_identify("):org.index("def jf_refresh_item(")]
    check("jf_apply_identify(" in ffi, "主路径走识别通道")
    check(ffi.index("jf_apply_identify(") < ffi.index("jf_refresh_item(item_id)"),
          "先识别、再退回重刮（不是反过来）")
    check("for attempt in range(3)" in ffi, "识别搜索要重试（偶发返回空列表）")
    # ★ 自动重试线程也调 reidentify，绝不能默认带 sync（每条要等十几秒）
    check("def reidentify(src, sync=False)" in org, "reidentify 默认不连 Jellyfin")
    check("reidentify(src, sync=True)" in org, "手动识别时才 sync=True")
    check("organizer.reidentify(src, sync=True)" in srv, "重新识别接口也 sync=True")
    check('parsed.path == "/api/jf/sync"' in srv, "路由 POST /api/jf/sync")

    # ---- 前端：识别完必须把详情重画，而不是留着旧 DOM
    check("libjfsync" in html, "详情里有「同步 Jellyfin」按钮")
    ma = html[html.index("async function matchApply("):]
    ma = ma[:ma.index("\n}\n") + 3]
    check("closeLibSheet()" in ma, "识别完先关掉旧详情（旧 key 已作废）")
    check(ma.index("closeLibSheet()") < ma.index("await loadOrg(true)"),
          "关详情在重新拉数据之前")
    check("openLibSheet(ng.key)" in ma, "拉到新数据后按新的分组重新打开详情")
    check("d.jellyfin" in ma, "把「Jellyfin 是否跟上」透给用户")
    check("querySelectorAll('.libsh')" in html, "弹层里重复的 .libsh 会被清掉")

    # ---- 同步 Jellyfin 必须是后台任务：等待是真需要的（改名后 Jellyfin 要几秒
    #      才扫到新路径），但不该让 HTTP 请求和按钮干等。实测「条目还没被扫到」
    #      这条最典型的路径固定等满 15.44 秒，走识别通道再加 12 秒。
    check("def jf_sync_meta_async(" in org, "同步能后台跑（jf_sync_meta_async）")
    check("def jf_sync_status(" in org, "后台任务有状态可查（jf_sync_status）")
    rid = org[org.index("def reidentify("):org.index("def manual_match(")]
    check('out["jellyfin"] = jf_sync_meta_async(' in rid,
          "重新识别/手动识别走异步同步（不是同步等 Jellyfin）")
    check('out["jellyfin"] = jf_sync_meta(' not in rid,
          "不能在识别请求里同步等 Jellyfin")
    # 「同一个 target 已经在跑就别再起一条」—— 连点两下会同时发两次识别请求
    asy = org[org.index("def jf_sync_meta_async("):org.index("def jf_sync_status(")]
    check('cur.get("state") == "running"' in asy, "同一目标不重复起线程（busy）")
    # 路由：POST 触发、GET 只读状态；sync=1 才同步等（给脚本用）
    seg = srv[srv.index('parsed.path == "/api/jf/sync"'):]
    seg = seg[:seg.index('parsed.path == "/api/relocate"')]
    check("jf_sync_meta_async(" in seg, "POST /api/jf/sync 默认只排队")
    check('in ("1", "true")' in seg, "sync=1 时才同步等（脚本/测试用）")
    check('path == "/api/jf/sync"' in srv, "GET /api/jf/sync 查进度")
    check("organizer.jf_sync_status(" in srv, "GET 分支读的是状态表")

    # 前端：触发 → 轮询 → 出结论；识别完不能 await（那等于换了个地方卡）
    check("async function jfSyncWait(" in html, "前端有「排队+轮询」封装")
    jw = html[html.index("async function jfSyncWait("):html.index("async function watchJfSync(")]
    check("/api/jf/sync?src=" in jw, "轮询走 GET（带 src）")
    check("st.state === 'done'" in jw, "轮询认 done 状态")
    check("45000" in jw, "轮询有上限（不会无限等）")
    check("async function watchJfSync(" in html, "识别完在后台盯 Jellyfin")
    ma = html[html.index("async function matchApply("):]
    ma = ma[:ma.index("\n}\n") + 3]
    check("watchJfSync(" in ma, "识别完起了后台盯梢")
    check("await watchJfSync(" not in ma, "不能 await 它（用户不该等 Jellyfin）")
    check("jf.pending" in ma, "服务端说 pending 时文案要讲清楚")
    jfs = html[html.index("const jfs = $('#libjfsync');"):]
    jfs = jfs[:jfs.index("$('#libdeladd')" if "$('#libdeladd')" in jfs else "$('#libdelall')")]
    check("jfSyncWait(" in jfs, "「同步 Jellyfin」按钮走轮询版")
    check("d.timeout" in jfs, "等超时要说「稍后再点」而不是报错")

    # ---- 海报落盘：Jellyfin 的图是靠它自己去 TMDB 下载的（异步），所以「识别完
    #      海报晚几秒才出」是常态。往片目录放一张 poster.jpg 就能消掉这段等待。
    check("def _save_local_poster(" in org, "识别时把海报落到片目录")
    check("_save_local_poster(nfo_dir, meta)" in org, "写完 nfo 顺手落图（同一个目录）")
    nfo_seg = org[org.index("_write_nfo(nfo_dir, meta)"):]
    nfo_seg = nfo_seg[:nfo_seg.index("rec = {\"src\": name")]
    check(nfo_seg.index("_write_nfo(nfo_dir, meta)") < nfo_seg.index("_save_local_poster(nfo_dir, meta)"),
          "先 nfo 再海报（图晚到不影响条目被认出）")
    slp = org[org.index("def _save_local_poster("):org.index("def _entry_dest_root(")]
    check("os.replace(tmp, dst)" in slp, "海报原子替换（不留半张图）")
    check("len(data) < 1024" in slp, "空/过小的图拒收（破图比没图更糟）")
    check("getsize(p) > 2048" in slp, "已有像样的图就跳过（重识别不重下）")
    check("except Exception:" in slp, "下载失败不影响入库")
    # 这个函数在入库锁内跑（organize_entry 由 scan_once 在 with _lock 里调），
    # 图片 CDN 不通时必须熔断，否则每部片白等满超时 = 锁被占几分钟
    check("_POSTER_FAIL" in slp and '["until"]' in slp, "海报下载有熔断（连败即停）")
    check("600" in slp, "熔断窗口 10 分钟")
    check("https://image.tmdb.org/t/p/w500" in org, "meta 里带海报地址（少一次详情查询）")
    man = org[org.index("def manual_match("):org.index("def _safe_subdir(")]
    check('"poster":' in man, "手动识别的 meta 也带海报")

    print("\n[6] 真请求（finder 在线时）")
    env = env_map()
    port = int(env.get("FINDER_PORT") or 0)
    if not port or not port_open(port):
        note("finder 没有监听 %s，跳过真请求测试" % (port or "?"))
        print("\n%s（通过 %d，失败 %d，跳过 %d）"
              % ("全部通过" if not fail else "有失败项", ok, fail, skip))
        return 1 if fail else 0

    try:
        st, _, body = http_get(port, "/api/library")
        d = json.loads(body.decode("utf-8", "ignore"))
        check(st == 200 and d.get("ok") is True, "GET /api/library 正常",
              body[:300])
        groups = d.get("groups") or []
        # 空库（例如刚重建磁盘、还没入库任何东西）不算失败：结构类检查没东西可查。
        # 但「接口能正常返回」必须过 —— 那一项在上面。
        if not groups and not (d.get("records") or 0):
            note("库里还没有任何入库记录（新盘/空库），跳过分组结构检查")
        else:
            check(len(groups) > 0, "分组非空（%d 组 / %d 条记录）"
                  % (len(groups), d.get("records") or 0))
            g0 = groups[0] if groups else {}
            for k in ("key", "kind", "title", "items", "files", "disks"):
                check(k in g0, "分组字段 %s" % k)
            # 一条记录一张卡 = 聚合失效（除非每条记录本来就是一部独立的片）
            check(len(groups) <= (d.get("records") or 0),
                  "分组数不超过记录数（聚合没把记录变多）")
            check(all("poster" in g or "cover" in g for g in groups),
                  "每张卡都带 poster/cover 字段（可能为空串）")
        n_adult = len([g for g in groups if g.get("kind") == "adult"])
        check(all(not g.get("tmdb_id") for g in groups if g.get("kind") == "adult"),
              "成人的卡片没有 tmdb_id（不做识别）")
    except Exception as exc:  # noqa: BLE001
        check(False, "GET /api/library", "%s: %s" % (type(exc).__name__, exc))
        n_adult = 0

    try:
        st, _, body = http_get(port, "/api/library?adult=0")
        d2 = json.loads(body.decode("utf-8", "ignore"))
        g2 = d2.get("groups") or []
        check(st == 200 and not [g for g in g2 if g.get("kind") == "adult"],
              "adult=0 时一条成人条目都不下发（%d 组）" % len(g2))
        check(len(g2) < len(groups) if n_adult else True,
              "隐藏后分组变少（%d → %d）" % (len(groups), len(g2)))
    except Exception as exc:  # noqa: BLE001
        check(False, "GET /api/library?adult=0", "%s: %s" % (type(exc).__name__, exc))

    try:
        with_tmdb = [g for g in groups if g.get("tmdb_id")]
        if not with_tmdb:
            note("库里没有带 tmdb_id 的条目，跳过海报测试")
        else:
            g = with_tmdb[0]
            st, ctype, body = http_get(port, "/api/library/poster?k=%s&id=%s"
                                       % (g["tmk"], g["tmdb_id"]))
            check(st == 200 and ctype.startswith("image/"), "海报代理返回图片",
                  "%s %s %s" % (st, ctype, body[:80]))
            st2, _, _ = http_get(port, "/api/library/poster?k=xx&id=1")
            check(st2 == 400, "海报接口参数校验（k 只能是 movie/tv）")
            st3, _, body3 = http_get(port, "/api/library/detail?k=%s&id=%s"
                                     % (g["tmk"], g["tmdb_id"]))
            dd = json.loads(body3.decode("utf-8", "ignore")) if st3 == 200 else {}
            check(st3 == 200 and (dd.get("title") or dd.get("vote")),
                  "详情接口返回 TMDB 内容")
    except Exception as exc:  # noqa: BLE001
        check(False, "海报/详情接口", "%s: %s" % (type(exc).__name__, exc))

    for bad in ("../../../../etc/passwd", "..%2F..%2Ftv", "里番/../../movies"):
        try:
            st, _, _ = http_get(port, "/api/adult/cover?rel=" + urllib.parse.quote(bad))
            check(st == 404, "越界封面被拒：%s → %s" % (bad, st))
        except Exception as exc:  # noqa: BLE001
            check(False, "越界封面：%s" % bad, "%s: %s" % (type(exc).__name__, exc))

    # 手动识别：发布名 → 候选。TMDB 不可达时只记跳过（那是网络，不是代码）
    try:
        raw = "[长安三万里].Chang.An.2023.IMAX.2160p.WEB-DL.H265-CMCT"
        st, _, body = http_get(port, "/api/match/search?raw=" + urllib.parse.quote(raw),
                               timeout=35)
        d = json.loads(body.decode("utf-8", "ignore")) if st == 200 else {}
        if st != 200 or not (d.get("items") or []):
            note("TMDB 没返回候选（HTTP %s），跳过手动识别真请求" % st)
        else:
            check(bool(re.search(r"[\u4e00-\u9fff]", d.get("q") or "")),
                  "候选词优先取中文名（%r）" % (d.get("q") or ""))
            first = d["items"][0]
            check(bool(first.get("tmdb_id")) and bool(first.get("title")),
                  "候选带 tmdb_id 与片名")
            check(first.get("kind") in ("movie", "tv"), "候选带媒体类型 movie/tv")
            check("\u957f\u5b89\u4e09\u4e07\u91cc" in
                  json.dumps(d["items"][:3], ensure_ascii=False),
                  "搜「长安三万里」能命中它自己")
    except Exception as exc:  # noqa: BLE001
        check(False, "GET /api/match/search", "%s: %s" % (type(exc).__name__, exc))

    # 「▶」必须落到 Jellyfin 的详情/搜索页，而不是一个 404
    try:
        jfport = int(env_map().get("JELLYFIN_PORT") or 0)
        st, hdrs = http_noredirect(port, "/jf?t=" + urllib.parse.quote("\u54e5\u65af\u62c9-1.0")
                                   + "&y=2023", timeout=20)
        loc = hdrs.get("Location", "") if hdrs else ""
        check(st == 302, "/jf 返回 302（实际 %s）" % st, loc)
        check(loc.startswith("http://127.0.0.1:%d/web/" % jfport) if jfport else True,
              "跳到 Jellyfin 宿主机端口 %s（%s）" % (jfport, loc))
        check(("#/details?id=" in loc) or ("#/search?query=" in loc),
              "落在详情页或搜索页")
    except Exception as exc:  # noqa: BLE001
        check(False, "GET /jf", "%s: %s" % (type(exc).__name__, exc))

    try:
        st, body = http_post(port, "/api/library/match", {"src": ""}, timeout=15)
        check(st == 400, "缺参数时 /api/library/match 回 400（不碰任何文件）",
              body[:200])
    except Exception as exc:  # noqa: BLE001
        check(False, "POST /api/library/match 参数校验",
              "%s: %s" % (type(exc).__name__, exc))

    # 同步 Jellyfin 的接口：POST 必须「立刻回」，不能等 Jellyfin（15 秒起的等待
    # 是必要的，但只能发生在后台线程里）
    try:
        st, body = http_post(port, "/api/jf/sync", {"src": "肯定不存在的片子名字"}, timeout=20)
        check(st == 404, "不存在的 src → /api/jf/sync 回 404（不猜路径）", body[:120])
    except Exception as exc:  # noqa: BLE001
        check(False, "POST /api/jf/sync 参数校验",
              "%s: %s" % (type(exc).__name__, exc))

    # 用真实存在的一条记录：POST 应当秒回 pending/busy，绝不能等到 synced
    real = None
    try:
        _st, _ct, body = http_get(port, "/api/library?adult=0", timeout=60)
        for g in (json.loads(body).get("groups") or []):
            if g.get("kind") == "movies" and g.get("items"):
                real = g["items"][0].get("src")
                break
    except Exception as exc:  # noqa: BLE001
        note("取真实记录失败：%s: %s" % (type(exc).__name__, exc))
        real = None
    if real:
        try:
            t0 = time.time()
            st, body = http_post(port, "/api/jf/sync", {"src": real}, timeout=30)
            dt = time.time() - t0
            d = json.loads(body)
            # ★ 200 也要断言：曾经这里走过 `parsed.command`（urlparse 的结果没有
            #   这个属性），只在「有 target」的成功路径上炸 —— 404 分支在它之前就
            #   return 了，所以只测缺参数永远抓不到。
            check(st == 200, "POST /api/jf/sync 走成功路径不报错（实际 %s）" % st, body[:160])
            check(d.get("pending") is True or d.get("busy") is True,
                  "POST /api/jf/sync 只排队（pending/busy），不同步等结果", body[:160])
            check(dt < 8.0, "POST /api/jf/sync 秒回（%.2fs，不阻塞在 15 秒等待上）" % dt)
            # 排队之后状态接口要能查到：running 或很快 done
            seen = set()
            for _ in range(6):
                time.sleep(1.0)
                _s2, _c2, sb = http_get(port, "/api/jf/sync?src=" + urllib.parse.quote(real), timeout=15)
                seen.add(json.loads(sb).get("state"))
                if "done" in seen:
                    break
            check(seen & {"running", "done"}, "GET /api/jf/sync 能查到任务状态", str(seen))
        except Exception as exc:  # noqa: BLE001
            check(False, "POST /api/jf/sync 异步语义",
                  "%s: %s" % (type(exc).__name__, exc))

    print("\n%s（通过 %d，失败 %d，跳过 %d）"
          % ("全部通过" if not fail else "有失败项", ok, fail, skip))
    return 1 if fail else 0


if __name__ == "__main__":
    # finder 里有后台 daemon 线程，直接 sys.exit 会和它抢 stdout 锁（见
    # test_state_backup.py 的说明）。
    _rc = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(_rc)
