# -*- coding: utf-8 -*-
"""第 75 轮：手动识别 `/api/library/match`（organizer.manual_match）的语义。

此前只测过它的并发（第 44 轮），没测过**真实误操作**：id 不是数字、id 在 TMDB 里
不存在、TMDB 连不上、要识别的条目根本不在台账里。这些路径的共性是「失败必须零副作用」：

  1. 失败时磁盘零变化、记录原样（可以反复重试）；
  2. 失败时**不许往 pending_meta 里留下垃圾** —— 它是按 `_norm_key` 存、`_lookup_meta`
     还做前后缀兜底匹配的，留一个键就可能在若干轮之后被**另一条**同名相近的条目吃掉
     （结果就是「目录名是 A、nfo 里是 B」的那种错配）；
  3. 成功时 pending_meta 必须被消费掉（pop），否则同一个键下次还会命中；
  4. 成功后目录名 / nfo 里的 tmdbid 必须来自这次 TMDB 返回值，而不是前端传的标题。

跑法：python tools/tests/test_manual_match.py
"""

import io
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_match_")
os.environ.update({
    "STATE_DIR": TMP, "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "x", "FINDER_WARM": "0",
    "SETTLE_SECONDS": "0", "STALE_GRACE": "0", "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
})

import organizer as o  # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def mkvid(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"z" * 512)
    t = time.time() - 7200
    os.utime(path, (t, t))
    return os.path.normpath(path)


def fresh(name="某剧"):
    root = tempfile.mkdtemp(prefix="m-", dir=TMP)
    dl = os.path.join(root, "downloads")
    media = os.path.join(root, "media")
    o.DISKS[:] = [{"id": "d1", "root": root, "label": "d1"}]
    o.DISK_DL.clear()
    o.DISK_DL["d1"] = dl
    o.DISK_TEMP.clear()
    o.DISK_TEMP["d1"] = os.path.join(root, "temp_dl")
    for k in ("tv", "movies", "adult", "other", "books", "music"):
        o.KIND_DIRS[k] = os.path.join(media, k)
        os.makedirs(o.KIND_DIRS[k], exist_ok=True)
    o.DL_DIR = dl
    o.STATE_FILE = os.path.join(root, "organized.json")
    o.TRASH_DIR = os.path.join(root, ".trash")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}
    o._pending_meta.clear()
    o._miss.clear()
    o.set_disk_walker(lambda roots: (
        {os.path.normpath(os.path.join(dp, f)) for r in roots
         for dp, _d, fs in os.walk(r) for f in fs}, []))
    o.lib_drop()
    open(os.path.join(media, "tv", ".keep"), "w").write("x")
    pack = os.path.join(dl, "tv", name)
    for i in range(2):
        mkvid(os.path.join(pack, "%s.S01E0%d.mkv" % (name, i + 1)))
    t = time.time() - 7200
    os.utime(pack, (t, t))
    rec = o.organize_entry(pack, "tv")
    o._state["organized"][pack] = rec
    o._save_state()
    o._snap_refresh()
    return root, pack


def snapshot(root):
    """盘上文件集合（相对路径 + 大小），用来断言「失败零变化」。"""
    out = {}
    for dp, _d, fs in os.walk(root):
        for f in fs:
            p = os.path.join(dp, f)
            try:
                out[os.path.relpath(p, root)] = os.path.getsize(p)
            except OSError:
                out[os.path.relpath(p, root)] = -1
    return out


def main():
    real_get = o._tmdb_get_json
    root, pack = fresh("某剧")
    try:
        print("[1] 非数字 id / 空 id：必须当场拒绝，且不写 pending_meta")
        r = o.manual_match(pack, "abc", "tv")
        check(r.get("ok") is False and "数字" in (r.get("error") or ""), "非数字 id 被拒（%r）"
              % (r.get("error"),))
        check(not o._pending_meta, "没有往 pending_meta 写东西（%r）" % (dict(o._pending_meta),))

        print("[2] TMDB 说没有这个条目：拒绝，不写 pending_meta，磁盘零变化")
        before = snapshot(root)
        o._tmdb_get_json = lambda path, *a, **k: ({"success": False}, None)
        try:
            r = o.manual_match(pack, "999999999", "tv")
        finally:
            o._tmdb_get_json = real_get
        check(r.get("ok") is False and "没有这个条目" in (r.get("error") or ""),
              "TMDB 无此条目被拒（%r）" % (r.get("error"),))
        check(not o._pending_meta, "没有写 pending_meta（%r）" % (dict(o._pending_meta),))
        check(snapshot(root) == before, "磁盘零变化")

        print("[3] TMDB 连不上：拒绝，不写 pending_meta")
        o._tmdb_get_json = lambda path, *a, **k: (None, "URLError: boom")
        try:
            r = o.manual_match(pack, "1399", "tv")
        finally:
            o._tmdb_get_json = real_get
        check(r.get("ok") is False and "取不到" in (r.get("error") or ""), "连不上被拒（%r）"
              % (r.get("error"),))
        check(not o._pending_meta, "没有写 pending_meta（%r）" % (dict(o._pending_meta),))

        print("[4] 台账里根本没有这条：不许留下 pending_meta（否则以后会被别的条目吃掉）")
        before = snapshot(root)
        o._tmdb_get_json = lambda path, *a, **k: ({"title": "幽灵剧", "name": "幽灵剧",
                                                   "first_air_date": "2024-01-01"}, None)
        try:
            r = o.manual_match("根本不存在的条目", "1399", "tv")
        finally:
            o._tmdb_get_json = real_get
        check(r.get("ok") is False, "不存在的条目被拒（%r）" % (r.get("error"),))
        check(not o._pending_meta,
              "没留下 pending_meta 垃圾（实际 %r）" % (dict(o._pending_meta),))
        check(snapshot(root) == before, "磁盘零变化")
        meta_hit, key_hit = o._lookup_meta("根本不存在的条目.2024.1080p.BluRay")
        # ★ `_lookup_meta` 没命中时返回的是 (None, 归一化后的查询键)，不是 (None, None)
        #   —— 我第一版按 (None, None) 断言，白红了一次。
        check(meta_hit is None,
              "失败之后这条 meta 也不会被别的近似名字吃走（命中 %r）" % (key_hit,))

        print("[4c] 反证：这类残留确实会被名字相近的条目吃掉（所以失败时必须撤掉）")
        o.set_pending_meta("不存在的条目", {"title": "幽灵剧", "year": "2024",
                                            "original": "", "tmdb_id": "1399",
                                            "kind": "tv", "poster": ""})
        hit, key = o._lookup_meta("不存在的条目.2024.1080p.BluRay")
        check(hit is not None and hit.get("title") == "幽灵剧",
              "（反证）残留的 meta 会被近似名字命中（命中键 %r）" % (key,))
        with o._lock:
            o._pending_meta.pop(key, None)
            o._save_meta()

        print("[4b] reidentify 的两条拒绝路径：说清是哪一种")
        r = o.reidentify("也不存在的条目")
        check(r.get("ok") is False and "未找到" in (r.get("error") or ""),
              "台账里没有时明说（%r）" % (r.get("error"),))
        import shutil as _sh
        _sh.rmtree(pack, ignore_errors=True)
        r = o.reidentify(pack)
        check(r.get("ok") is False and "下载源" in (r.get("error") or ""),
              "下载源没了时明说（%r）" % (r.get("error"),))
        root2, pack = fresh("某剧2")

        print("[5] 成功路径：目录按 TMDB 返回值改名、nfo 里的 tmdbid 对得上、pending 被消费")
        o._tmdb_get_json = lambda path, *a, **k: ({
            "title": "被选中的剧", "name": "被选中的剧", "original_name": "Chosen Show",
            "first_air_date": "2023-05-06", "poster_path": None}, None)
        try:
            r = o.manual_match(pack, "4242", "tv")
        finally:
            o._tmdb_get_json = real_get
        check(r.get("ok") is True, "手动识别成功（%r）" % (r.get("error"),))
        check(not o._pending_meta, "成功后 pending_meta 被消费掉（%r）"
              % (dict(o._pending_meta),))
        rec = dict(o._org_items()).get(pack) or {}
        target = rec.get("target") or ""
        check("被选中的剧" in target, "落点用了 TMDB 的标题（%r）" % (target[-40:],))
        meta = rec.get("meta") or {}
        check(str(meta.get("tmdb_id")) == "4242", "记录里的 tmdb_id 是 4242（%r）"
              % (meta.get("tmdb_id"),))
        check(str(meta.get("kind")) == "tv", "kind 记成 tv（%r）" % (meta.get("kind"),))
        # tvshow.nfo 在「剧名根」，不是 Season 子目录（Jellyfin 的约定）
        season_dir = os.path.dirname(target)
        nfo_dir = (os.path.dirname(season_dir)
                   if os.path.basename(season_dir).lower().startswith("season")
                   else season_dir)
        nfo = os.path.join(nfo_dir, "tvshow.nfo")
        check(os.path.isfile(nfo), "写出 tvshow.nfo（%r）" % (os.path.basename(nfo),))
        if os.path.isfile(nfo):
            txt = io.open(nfo, encoding="utf-8").read()
            check("<tmdbid>4242</tmdbid>" in txt, "nfo 里的 tmdbid 是 4242")
            check("被选中的剧" in txt, "nfo 里的标题来自 TMDB 返回值")
        files = [f for f in (rec.get("files") or []) if f.get("to")]
        check(len(files) == 2 and all(os.path.exists(f["to"]) for f in files),
              "两集都在新目录下（%d）" % len(files))
        old = [f for f in files if "某剧" in os.path.basename(f["to"])]
        check(not old, "旧名字的文件已经换成新名字（%r）"
              % ([os.path.basename(f["to"]) for f in old],))
    finally:
        o._tmdb_get_json = real_get

    print("ok=%d fail=%d" % (len(FAILED) and 0 or 0, len(FAILED)))
    print("失败项：%r" % (FAILED or None))
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
