#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""刷流「保留」：立刻移出刷流区 → 下完自动入库（纯离线）。

用户 2026-11-24 的需求与定稿流程（m24526 + m24735）：

    保留 ──► 立刻从刷流界面去掉（改为普通下载）──► 等下完 ──► 入库中 ──► 已入库
              （失败均可重试）

要点：

1. **立刻挪**，不是等下完再挪：同盘 `setLocation` 到 `downloads/<分类>` 是 rename，
   下载中也能做（只搬已有分片），秒级、不复制。用户点了就当场看到「它已经不是
   刷流种了」，不用盯着进度猜会不会被删。
2. **只允许同盘**：跨盘 setLocation 是真复制（馒头免费种常 50~76GB）。
3. **一下载就能标**；标了一直等（免费期过了继续下、做种到期不删、配额跳过）。
4. **转正后永远做种**，直到用户手动删。
5. 走的是普通下载 → 入库链路：记录落在 downloads/<分类> 下，
   移动 / 删除 / 集管理 / 对账 / Jellyfin 同步全都天然可用（原地入库会全废，F-20）。

跑法：python tools/tests/test_brush_keep.py
"""

import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_bk_")
os.environ["STATE_DIR"] = TMP

import organizer          # noqa: E402
import brush              # noqa: E402

# 两块盘的临时根：d1 / d2 各自带 downloads / media / brush
D1 = os.path.join(TMP, "d1")
D2 = os.path.join(TMP, "d2")
for _root in (D1, D2):
    for _sub in ("downloads", "media", "brush"):
        os.makedirs(os.path.join(_root, _sub), exist_ok=True)
organizer.DISKS = [{"id": "d1", "root": D1, "media": os.path.join(D1, "media")},
                   {"id": "d2", "root": D2, "media": os.path.join(D2, "media")}]
BR1 = brush.disk_brush_root(organizer.DISKS[0])
BR2 = brush.disk_brush_root(organizer.DISKS[1])


def dest_of(disk_id, cat):
    """转正落点（与实现同一个归一函数，避免 Windows/容器路径写法差异）。"""
    return brush._norm_p(organizer.disk_dl_root(disk_id) + "/" + cat)


PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  → " + str(extra)) if extra and not cond else ""))


class FakeQB:
    """只实现保留链路用到的那几个端点（info 支持 `hashes=a|b`）。"""

    def __init__(self, rows, fail="", stay_put=False):
        self.rows = rows
        self.calls = []
        self.fail = fail              # 让哪个端点抛异常
        self.stay_put = stay_put      # setLocation 不生效（qB 没搬）

    def call(self, path, form=None, retry=True):
        self.calls.append((path, dict(form or {})))
        if self.fail and self.fail in path:
            raise RuntimeError("qB 说不行")
        if path.startswith("/api/v2/torrents/info"):
            if "hashes=" in path:
                want = set(path.split("hashes=")[-1].split("&")[0].split("|"))
                return json.dumps([r for r in self.rows if r["hash"] in want])
            if "tag=" in path:
                want = path.split("tag=")[-1].split("&")[0]
                return json.dumps([r for r in self.rows
                                   if want in [t.strip() for t in str(r.get("tags") or "").split(",")]])
            return json.dumps(self.rows)
        if path == "/api/v2/torrents/setLocation":
            if not self.stay_put:
                loc = (form or {}).get("location") or ""
                # ★ 真 qB 的 hashes 是 `h1|h2` 字符串，按 | 切开精确匹配；
                #   旧版这里用「子串包含」，把调用方误传的列表也当成命中，
                #   于是 `_qb_remove_tags([h])` 的 bug 在测试里一直是绿的。
                want = set(str((form or {}).get("hashes") or "").split("|"))
                for r in self.rows:
                    if r["hash"] in want:
                        r["save_path"] = loc
                        # 没下完的种：qB 把分片留在「未完成目录」，content_path 仍在老位置
                        if float(r.get("progress") or 0) >= 1.0:
                            r["content_path"] = loc + "/" + r["name"]
            return ""
        if path == "/api/v2/torrents/removeTags":
            tags = [t.strip() for t in str((form or {}).get("tags") or "").split(",")]
            want = set(str((form or {}).get("hashes") or "").split("|"))
            for r in self.rows:
                if r["hash"] in want:
                    r["tags"] = ",".join(t for t in str(r.get("tags") or "").split(",")
                                         if t.strip() and t.strip() not in tags)
            return ""
        return ""

    def ensure_category(self, cat_key, disk_id="d1"):
        self.calls.append(("ensure_category", {"cat": cat_key, "disk": disk_id}))

    def pause(self, hashes):
        self.calls.append(("pause", hashes))
        return True

    def resume(self, hashes):
        self.calls.append(("resume", hashes))
        return True

    def delete_hashes(self, hashes, delete_files=True):
        self.calls.append(("delete", hashes, delete_files))
        return True

    def paths(self):
        return [c[0] for c in self.calls]


def row(h, name, save, prog, seeding=0, state="downloading", tags="brush",
        size=10 * 1024 ** 3):
    return {"hash": h, "name": name, "save_path": save, "content_path": save + "/" + name,
            "progress": prog, "seeding_time": seeding, "state": state, "tags": tags,
            "size": size, "dlspeed": 0, "upspeed": 0, "uploaded": 0, "ratio": 0,
            "category": "brush"}


def reset(items=None, keeps=None):
    brush._state = {"items": dict(items or {}), "error": "", "last_api": 0,
                    "last_round": 0, "log": [],
                    "stats": {"added": 0, "deleted": 0}, "idle_why": ""}
    brush._cfg = dict(brush.DEFAULTS)
    brush._cfg.update({"enabled": True, "max_active": 4, "keep_hours": 6})
    brush._keeps = dict(keeps or {})
    brush._LAST_CAND = {"ts": 0, "rows": []}


def item(name, dirp=None, size=10 * 1024 ** 3, **kw):
    dirp = dirp or BR1
    d = {"tid": "1", "name": name, "size": size, "dir": dirp,
         "save_path": os.path.join(dirp, name), "added": time.time() - 7200,
         "mode": "normal"}
    d.update(kw)
    return d


def keep(h, cat, state="claiming", **kw):
    d = {"hash": h, "cat": cat, "at": time.time(), "state": state, "error": "",
         "name": "某片", "size": 10, "dest": dest_of("d1", cat),
         "at_state": time.time(), "tries": 0}
    d.update(kw)
    return d


# 测试里把「注册过的分类」固定下来，不去读真实 user_cats.json
CATS = ["movies", "tv", "adult/ShortVideo"]
_orig_cats = organizer.cats
organizer.cats = lambda: list(CATS)

# 入库确认：默认「还没入库」，子用例自己改
_INGESTED = {"keys": []}
_orig_find = organizer.find_keys_by_hash
organizer.find_keys_by_hash = lambda hashes: list(_INGESTED["keys"])


def main():
    brush.STATE_FILE = os.path.join(TMP, "brush.json")
    brush.KEEP_FILE = os.path.join(TMP, "brush_keep.json")
    brush.KEEP_MOVE_WAIT = 1          # 假 qB 改落点是同步的，不用真等 20 秒
    brush._qb = FakeQB([])
    A = "a" * 40
    B = "b" * 40
    C = "c" * 40

    print("\n[1] 标记前的校验（一个字节都不许动）")
    brush._qb = FakeQB([row(A, "某片", BR1, 0.35)])
    reset({A: item("某片")})
    code, out = brush.keep_mark("nope", "movies")
    check(code == 400 and not out.get("ok"), "坏 hash → 400", out)
    code, out = brush.keep_mark(A, "")
    check(code == 400 and "分类" in out.get("error", ""), "没选分类 → 400 且说清", out)
    code, out = brush.keep_mark(A, "不存在的分类")
    check(code == 400 and "没有这个分类" in out.get("error", ""), "分类没注册 → 400", out)
    check(not os.path.exists(brush.KEEP_FILE), "校验失败时不落盘")
    check(not any(c[0] == "/api/v2/torrents/setLocation" for c in brush._qb.calls),
          "校验失败时不碰 qB 落点")
    code, out = brush.keep_mark("d" * 40, "movies")
    check(code == 404, "不在刷流记录里 → 404", out)

    print("\n[2] 标记 = 当场移出刷流区（setCategory + setLocation + 摘标签 + 摘记录）")
    r = row(A, "某片 (2026)", BR1, 0.35)
    qb = FakeQB([r])
    brush._qb = qb
    reset({A: item("某片 (2026)")})
    code, out = brush.keep_mark(A, "movies")
    check(code == 200 and out.get("ok"), "标记成功 → 200", out)
    check(not out.get("note"), "一次就挪走了（没有 note）", out)
    paths = qb.paths()
    check("/api/v2/torrents/setCategory" in paths, "改了 qB 分类")
    check("/api/v2/torrents/setLocation" in paths, "改了 qB 落点")
    loc = [c[1].get("location") for c in qb.calls if c[0] == "/api/v2/torrents/setLocation"]
    check(loc and loc[0] == dest_of("d1", "movies"),
          "落点是同盘的 downloads/movies", loc)
    check("/api/v2/torrents/removeTags" in paths, "摘掉 brush 标签（刷流从此不管它）")
    check("brush" not in str(r.get("tags") or ""), "qB 里标签真的没了", r.get("tags"))
    check(A not in brush._state["items"], "从刷流列表里消失（用户要的「去掉」）")
    kp = brush._keep_get(A)
    check(kp.get("state") == "downloading", "状态 downloading（已是普通下载）", kp)
    check(kp.get("dest") == dest_of("d1", "movies"), "记下落点")
    check(os.path.isdir(dest_of("d1", "movies")),
          "落点目录已经建出来（不然 setLocation 可能直接失败）")
    check(os.path.exists(brush.KEEP_FILE), "名单落盘")
    check(json.load(open(brush.KEEP_FILE, encoding="utf-8"))[A]["cat"] == "movies",
          "盘上记了目标分类")
    check(not any(c[0] == "delete" for c in qb.calls), "全程没有删任何东西")

    print("\n[3] 只允许同盘：d2 上的种落回 d2")
    r2 = row(B, "二盘片", BR2, 0.10)
    brush._qb = FakeQB([r2])
    reset({B: item("二盘片", dirp=BR2)})
    code, out = brush.keep_mark(B, "tv")
    check(code == 200 and not out.get("note"), "d2 的种也能标", out)
    check(brush._keep_get(B).get("dest") == dest_of("d2", "tv"),
          "落点在 d2 自己的 downloads 下（跨盘会复制，绝不跨）",
          brush._keep_get(B).get("dest"))
    check(r2["save_path"] == dest_of("d2", "tv"), "qB 里确实搬到了 d2", r2.get("save_path"))
    brush._keeps = {}
    reset({C: item("不在刷流目录", dirp=dest_of("d1", "movies"))})
    brush._qb = FakeQB([row(C, "不在刷流目录", dest_of("d1", "movies"), 0.5)])
    code, out = brush.keep_mark(C, "movies")
    check(code == 409 and "哪块盘" in out.get("error", ""),
          "找不到落在哪块盘的 brush 目录 → 409（不猜）", out)

    print("\n[4] 移出之后，刷流的四条删除规则都碰不到它")
    r3 = row(A, "某片", BR1, 0.5)
    qb = FakeQB([r3])
    brush._qb = qb
    reset({A: item("某片")})
    brush._state["items"][A]["free_end"] = time.time() - 3600     # 免费期早过了
    brush.keep_mark(A, "movies")
    brush._cfg["keep_hours"] = 0.001
    acted = brush.clean()
    check(acted == 0 and not any(c[0] == "delete" for c in qb.calls),
          "免费期已过、做种到期都不删（它已经不在刷流名单里了）", (acted, qb.paths()))
    check(A not in brush._state["items"], "刷流记录里也没有它了")
    # 还没挪走的（qB 拒绝）留在名单里，clean 也必须跳过
    reset({A: item("某片")}, {A: keep(A, "movies", state="claiming")})
    brush._state["items"][A]["free_end"] = time.time() - 3600
    qb2 = FakeQB([row(A, "某片", BR1, 0.5)])
    brush._qb = qb2
    acted = brush.clean()
    check(acted == 0 and not any(c[0] == "delete" for c in qb2.calls),
          "标记了但还没挪走的，到期也不删", (acted, qb2.paths()))

    print("\n[5] 关闸时不暂停保留中的种（关刷流 ≠ 放弃这部片）")
    reset({A: item("某片")}, {A: keep(A, "movies", state="claiming")})
    brush._cfg["enabled"] = False
    qb3 = FakeQB([row(A, "某片", BR1, 0.4)])
    brush._qb = qb3
    out = brush._apply_engine_switch()
    check(out.get("paused") == 0 and not any(c[0] == "pause" for c in qb3.calls),
          "关掉刷流，保留中的种仍然继续下载", (out, qb3.paths()))

    print("\n[6] 四段状态机：download ing → ingesting → done")
    r4 = row(A, "某片 (2026)", dest_of("d1", "movies"), 0.60)
    brush._qb = FakeQB([r4])
    reset({}, {A: keep(A, "movies", state="downloading")})
    acted = brush._keep_tick()
    check(brush._keep_get(A).get("state") == "downloading", "还没下完 → 继续等", acted)
    r4["progress"] = 1.0
    _INGESTED["keys"] = []
    brush._keep_tick()
    check(brush._keep_get(A).get("state") == "ingesting", "下完 → ingesting（等扫描器）")
    brush._keep_tick()
    check(brush._keep_get(A).get("state") == "ingesting", "扫描器还没接 → 仍等")
    _INGESTED["keys"] = [{"hash": A, "src": "某片 (2026)",
                          "key": dest_of("d1", "movies") + "/某片 (2026)"}]
    brush._keep_tick()
    check(brush._keep_get(A).get("state") == "done", "出现入库记录 → done")

    print("\n[7] 失败路径：qB 拒绝 / 落点没变 / 连续失败 / 种子没了")
    brush._qb = FakeQB([row(B, "二盘片", BR2, 1.0)], fail="setLocation")
    reset({B: item("二盘片", dirp=BR2)})
    code, out = brush.keep_mark(B, "tv")
    kp = brush._keep_get(B)
    check(code == 200 and kp.get("state") == "claiming",
          "标记本身成功，但还没挪走 → claiming", (code, kp))
    check(out.get("note") and "qB" in out.get("note", ""), "把失败原因带回去", out.get("note"))
    check(kp.get("tries") == 1, "记了第 1 次尝试", kp.get("tries"))
    check(B in brush._state["items"], "还没挪走时仍在刷流列表里（还能看见/重试）")
    check("brush" in str(brush._qb.rows[0].get("tags") or ""), "没挪成就不摘标签（否则脱管）")
    for _ in range(5):
        brush._keep_tick()
    check(brush._keep_get(B).get("state") == "failed",
          "连续失败到上限 → failed（停止自动重试，等用户点重试）",
          brush._keep_get(B))
    _INGESTED["keys"] = []
    brush._qb = FakeQB([row(B, "二盘片", BR2, 1.0)], stay_put=True)
    reset({B: item("二盘片", dirp=BR2)}, {B: keep(B, "tv")})
    brush._keep_tick()
    kp = brush._keep_get(B)
    check(kp.get("tries") == 1 and "落点" in kp.get("error", ""),
          "qB 说改了但落点没动 → 记失败原因", kp)
    brush._qb = FakeQB([])
    reset({}, {C: keep(C, "tv", state="downloading")})
    brush._keep_tick()
    check(brush._keep_get(C).get("state") == "gone", "种子被删 → gone（不无限等）")

    print("\n[8] 取消保留 / 手动删除 / status")
    reset({A: item("某片")}, {A: keep(A, "movies", state="claiming")})
    brush._qb = FakeQB([row(A, "某片", BR1, 0.5)])
    code, out = brush.keep_unmark(A)
    check(code == 200 and not brush._keeps, "取消保留 → 名单清空", out)
    code, out = brush.keep_unmark(A)
    check(code == 404, "再取消一次 → 404（不许谎称成功）", out)
    reset({A: item("某片")}, {A: keep(A, "movies", state="claiming")})
    brush._qb = FakeQB([row(A, "某片", BR1, 0.5)])
    ok, msg = brush.drop(A)
    check(ok and A not in brush._keeps, "手动删除优先，同时清掉保留标记", (ok, msg))
    reset({}, {A: keep(A, "movies", state="downloading"), B: keep(B, "tv", state="done")})
    brush._qb = FakeQB([row(A, "某片", dest_of("d1", "movies"), 0.42)])
    st = brush.status()
    check(st.get("keep_count") == 2, "keep_count=2", st.get("keep_count"))
    check(st.get("keep_waiting") == 1, "keep_waiting 只算还在路上的")
    rows = {r["hash"]: r for r in (st.get("keeps") or [])}
    check(rows.get(A, {}).get("progress") == 42.0 and rows.get(A, {}).get("in_qb"),
          "keeps 里带实时进度（已移出的种不在 tag=brush 里，得单独问 qB）",
          rows.get(A))

    print("\n[9] 坏名单自愈")
    bad = os.path.join(TMP, "bad_keep.json")
    open(bad, "w", encoding="utf-8").write("[1,2,3]")
    brush.KEEP_FILE = bad
    brush._keeps = {}
    brush._keep_load()
    check(brush._keeps == {}, "名单是「合法 JSON 但不是对象」→ 当空处理，不抛")
    open(bad, "w", encoding="utf-8").write(json.dumps({"zzz": {"cat": "movies"}}))
    brush._keep_load()
    check(brush._keeps == {}, "坏 hash 的条目丢弃")
    open(bad, "w", encoding="utf-8").write(json.dumps(
        {A: {"cat": "movies", "state": "waiting"}}))
    brush._keep_load()
    check(brush._keep_get(A).get("state") == "claiming",
          "老状态名（waiting）迁移成 claiming，不会卡死")
    brush.KEEP_FILE = os.path.join(TMP, "brush_keep.json")

    print("\n[10] 前端接线（v2 React 版；旧 tools/index.html 已下线）")
    src = open(os.path.join(os.path.dirname(TOOLS), "web", "src", "components", "admin",
                            "BrushSection.tsx"), encoding="utf-8").read()
    for frag, why in (
        ("api.brushKeep(hash, cat)", "前端打的是保留接口"),
        ("api.brushUnkeep(hash)", "有取消保留"),
        ("保留入库", "行内「保留入库」按钮"),
        ("已保留 · 转正入库队列", "保留队列卡片"),
        ("重试移出", "失败态的「重试移出」按钮"),
        ("keptHashes", "点击瞬间就从「正在刷流」收起（不闪烁）"),
        ("!it.keep", "带保留标记的条目不再显示「保留入库」按钮"),
    ):
        check(frag in src, why)
    srv = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('parsed.path == "/api/brush/keep"' in srv, "路由 /api/brush/keep 已接")
    check("brush.keep_mark" in srv and "brush.keep_unmark" in srv, "标记/取消都接了")

    print("\n[11] 回归：点「保留入库」后条目闪一下又回来 / 按钮还在（标签没摘掉）")
    G = "e" * 40
    # 下载中的种：setLocation 后 save_path 变了，但 content_path 仍在 brush 根（未完成目录）
    rg = row(G, "Ghost.in.the.Shell.1995", BR1, 0.48)
    qb = FakeQB([rg])
    brush._qb = qb
    reset({G: item("Ghost.in.the.Shell.1995")})
    code, out = brush.keep_mark(G, "movies")
    check(code == 200 and not out.get("note"), "下载中的种也能一次转正", out)
    check("brush" not in str(rg.get("tags") or ""),
          "qB 里 brush 标签真的摘掉了（hashes 必须是 h1|h2 字符串，传列表 qB 会静默忽略）",
          rg.get("tags"))
    rm = [c[1].get("hashes") for c in qb.calls if c[0] == "/api/v2/torrents/removeTags"]
    check(rm and all(isinstance(x, str) and "[" not in x for x in rm),
          "removeTags 收到的是干净的 hash 字符串", rm)
    check(rg["content_path"].startswith(BR1),
          "（场景复现）qB 下载中 content_path 仍指向 brush 根", rg["content_path"])
    for _ in range(3):
        brush.clean()
    check(G not in brush._state["items"],
          "clean() 多轮之后，保留种也不会被对账「补回」刷流列表（不再闪回）",
          list(brush._state["items"].keys()))
    st = brush.status()
    check(all(i["hash"] != G for i in st["items"]),
          "「正在刷流」列表里没有它（按钮自然也不在）", [i["hash"] for i in st["items"]])
    check(any(k["hash"] == G for k in st["keeps"]),
          "只出现在「保留 · 转正入库队列」", [k["hash"] for k in st["keeps"]])

    print("\n[12] 自愈：历史脏数据（既在保留名单、又在刷流记录里、标签还挂着）")
    rg2 = row(G, "Ghost.in.the.Shell.1995", dest_of("d1", "movies"), 0.50)
    rg2["content_path"] = BR1 + "/Ghost.in.the.Shell.1995"          # 仍在 brush 根
    qb = FakeQB([rg2])
    brush._qb = qb
    reset({G: item("Ghost.in.the.Shell.1995", by="sync")},
          {G: keep(G, "movies", state="downloading")})
    st = brush.status()
    check(all(i["hash"] != G for i in st["items"]),
          "脏数据下 status 也不把保留种当刷流条目展示", [i["hash"] for i in st["items"]])
    brush.clean()
    check(G not in brush._state["items"], "clean() 把它从刷流记录里摘掉")
    check("brush" not in str(rg2.get("tags") or ""), "并补摘 qB 上残留的 brush 标签", rg2.get("tags"))
    check(brush._keep_get(G).get("state") == "downloading", "保留状态不受影响，继续等下载")

    print("\n[13] 摘标签失败时不假装转正（回读校验）")
    class _StubbornQB(FakeQB):
        def call(self, path, form=None, retry=True):
            if path == "/api/v2/torrents/removeTags":
                self.calls.append((path, dict(form or {})))
                return ""                       # 吞掉请求：标签不会变
            return FakeQB.call(self, path, form, retry)
    rg3 = row(G, "Ghost.in.the.Shell.1995", BR1, 0.30)
    brush._qb = _StubbornQB([rg3])
    reset({G: item("Ghost.in.the.Shell.1995")})
    code, out = brush.keep_mark(G, "movies")
    check(code == 200 and "标签" in str(out.get("note") or ""),
          "标签摘不掉 → 报 note（下一轮重试），而不是默默当成功", out)
    check(G in brush._state["items"] and brush._keep_get(G).get("state") == "claiming",
          "仍留在刷流记录里、状态 claiming（不脱管）")

    print("\n[14] _hashes_arg：列表 / 字符串都归一成 h1|h2")
    check(brush._hashes_arg([A, B]) == A + "|" + B, "列表 → a|b")
    check(brush._hashes_arg(A) == A, "字符串原样")
    check(brush._hashes_arg(None) == "" and brush._hashes_arg([]) == "", "空值 → 空串")

    shutil.rmtree(TMP, ignore_errors=True)
    organizer.cats = _orig_cats
    organizer.find_keys_by_hash = _orig_find
    print()
    if FAILED:
        print("✗ %d 项失败 / 共 %d 项" % (len(FAILED), len(PASSED) + len(FAILED)))
        for m in FAILED:
            print("   -", m)
        return 1
    print("✓ 全部通过（%d 项）" % len(PASSED))
    return 0


if __name__ == "__main__":
    sys.exit(main())
