#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分类权威来源（qB）+ 分类名清洗 + 分类目录不被三向删除 的回归。

背景（2026-11-18 事故，用户 m06099 第 2 问的评审起点）：
  `adult/OnlyFans` 在 qB 里是分类、在 finder 的注册表里没有 → 扫描器把
  `downloads/adult/OnlyFans` **整个目录当成一个下载包**入库（一条记录、224 个
  文件，里面其实混了两个包）。拆包时那条「key 恰好是分类目录」的脏记录被
  `_detect_stale` 判成失联，三向删除把整个分类目录连源一起清掉了。

三条硬约束（本文件逐条锁住）：
  1. **qB 分类表是权威来源**：server 注入 provider 之后，qB 里已有的分类会被并进
     注册表（`from:"qb"`），于是它的子目录按「包」扫，不再被整吞；
  2. **分类名必须干净**：零宽空格/方向控制字符/控制字符/首尾空格/结尾点一律拒绝
     —— 它们在界面上与普通名字完全一样，落进磁盘就是两个「看着相同」的目录；
  3. **分类目录本身永不参与三向删除**：那是装包用的文件夹，不是某一条下载。

跑法：python tools/tests/test_cat_sync.py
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
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_cats_"))

import organizer as o                                          # noqa: E402

FAILED = []


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILED.append(msg)


def mkfile(path, size=1024):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"x" * size)


def setup(tmp):
    dl = os.path.join(tmp, "downloads")
    media = os.path.join(tmp, "media")
    o.DISKS[:] = [{"id": "d1", "root": tmp, "label": "d1"}]
    o.DISK_DL.clear()
    o.DISK_DL["d1"] = dl
    o.DISK_TEMP.clear()
    o.DISK_TEMP["d1"] = os.path.join(tmp, "temp_dl")
    for k in list(o.KIND_DIRS):
        o.KIND_DIRS[k] = os.path.join(media, k)
        os.makedirs(o.KIND_DIRS[k], exist_ok=True)
    o.DL_DIR = dl
    o.STATE_FILE = os.path.join(tmp, "organized.json")
    o.USER_CATS_FILE = os.path.join(tmp, "user_cats.json")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set()}
    o.SETTLE_SECONDS = 0
    o.STALE_GRACE = 180
    o._miss.clear()
    o._USER_CATS.clear()
    o._USER_CATS_LOADED = False
    os.makedirs(dl, exist_ok=True)
    return dl, media


def reset_registry():
    with o._cat_lock:
        o._CAT_REG.clear()
    o._USER_CATS.clear()
    o._USER_CATS_LOADED = False


def cleanup(tmp):
    o.set_cat_provider(None)
    reset_registry()
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set()}
    o._snap_refresh()
    shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- [1] qB 并入
def test_qb_merge():
    print("[1] qB 分类表并进注册表（qB 有的分类，子目录不再被整吞）")
    tmp = tempfile.mkdtemp(prefix="cats-qb-")
    setup(tmp)
    try:
        qb = {
            "adult/OnlyFans": "/data/downloads/adult/OnlyFans",
            "adult/里番": "/data/downloads/adult/里番",
            "movies/华语电影": "/data/downloads/movies/华语电影",   # 内置已有
            "movies/x/y/z/w": "",                                  # 超 3 层 → 截到 3 层
            "bogus/thing": "",                                     # 大类不认识 → 跳过
            "": "",
        }
        o.set_cat_provider(lambda: dict(qb))
        o.sync_categories(force=True)
        cats = set(o.cats())
        check("adult/OnlyFans" in cats, "qB 的 adult/OnlyFans 已注册")
        check("adult/里番" in cats, "qB 的 adult/里番 已注册（非 ASCII 也照收）")
        check(o.cat_kind("adult/OnlyFans") == "adult",
              "kind 取自首段：%r" % o.cat_kind("adult/OnlyFans"))
        check(o.is_qb_cat("adult/OnlyFans"), "标记为「来自 qB」，UI 能区分")
        check(o.is_user_cat("adult/OnlyFans"), "qB 分类同时也是用户分类（带层级落库）")
        check("movies/x/y" in cats and "movies/x/y/z/w" not in cats,
              "超 3 层截到大类/一级/二级")
        check(not any(c.startswith("bogus/") for c in cats),
              "未知大类的 qB 分类不注册（否则会污染注册表）")
        check("movies/华语电影" in cats and not o.is_qb_cat("movies/华语电影"),
              "内置已有的不重复登记，也不会被打成 qb")
        with open(o.USER_CATS_FILE, encoding="utf-8") as fh:
            saved = json.load(fh)
        check(saved.get("adult/OnlyFans", {}).get("from") == "qb",
              "user_cats.json 落盘带 from=qb：%s" % saved.get("adult/OnlyFans"))
        check(saved.get("adult/OnlyFans", {}).get("kind") == "adult",
              "落盘保留 kind")

        # 幂等：再同步一次不重复、不报错
        before = set(o.cats())
        o.sync_categories(force=True)
        check(set(o.cats()) == before, "重复同步幂等（注册表不变）")

        # qB 抖动：provider 抛异常只影响本轮，注册表保持
        def boom():
            raise RuntimeError("qB 挂了")
        o.set_cat_provider(boom)
        o.sync_categories(force=True)
        check(set(o.cats()) == before, "qB 读失败时注册表保持（不丢分类）")
        o.set_cat_provider(lambda: dict(qb))   # 恢复，后面要验 info

        info = {i["cat"]: i for i in o.categories_info()}
        check(info.get("adult/OnlyFans", {}).get("qb") is True,
              "categories_info 的 qb 标记 = 「qB 分类表里也有这个名字」")
        check(not o.is_qb_cat("movies/华语电影") and
              info.get("movies/华语电影", {}).get("qb") is True,
              "内置分类同时在 qB 里：自动登记标记为空、展示标记为真（两者语义不同）")
        check(info.get("adult/OnlyFans", {}).get("dir", "").endswith(
            os.path.join("media", "adult", "OnlyFans")),
            "媒体侧目录与下载侧同构：%s" % info.get("adult/OnlyFans", {}).get("dir"))
        o.set_cat_provider(None)
        info2 = {i["cat"]: i for i in o.categories_info()}
        check(info2.get("adult/OnlyFans", {}).get("qb") is False,
              "没有 provider 时 qb 标记为假，接口不会因此报错")
    finally:
        cleanup(tmp)


# ---------------------------------------------------------------- [2] 名字校验
def test_name_guard():
    print("[2] 分类名清洗：零宽/控制字符/首尾空格/结尾点一律拒绝")
    tmp = tempfile.mkdtemp(prefix="cats-name-")
    setup(tmp)
    try:
        o.set_cat_provider(None)
        o.sync_categories(force=True)

        ok, msg = o.register_user_cat("tv/日\u200b番")
        check(not ok and "零宽" in msg, "拒绝零宽空格：%s" % msg)
        ok, msg = o.register_user_cat("tv/日番\u202e")
        check(not ok and "零宽" in msg, "拒绝方向覆盖字符 U+202E：%s" % msg)
        ok, msg = o.register_user_cat("tv/a\x01b")
        check(not ok and "控制字符" in msg, "拒绝控制字符：%s" % msg)
        ok, msg = o.register_user_cat("tv/带空格 ")
        # 末端的空格会被 strip（整体 strip 后再拆段），注册名就是不带空格的那个
        check(ok and "tv/带空格" in set(o.cats()),
              "结尾空格被 strip 掉后照常注册（用户粘进来的常见形态）")
        ok, msg = o.register_user_cat("tv/中 间 /子")
        check(not ok and "空格" in msg, "中间段的首尾空格拒绝：%s" % msg)
        ok, msg = o.register_user_cat("tv/点结尾.")
        check(not ok and "点结尾" in msg, "拒绝结尾点：%s" % msg)
        ok, msg = o.register_user_cat("tv/a:b")
        check(not ok and "不能包含" in msg, "拒绝路径非法字符：%s" % msg)
        ok, msg = o.register_user_cat("tv/隐藏")
        check(ok, "正常名字可以建")
        ok, msg = o.register_user_cat("tv/隐藏")
        check(not ok and "已存在" in msg, "重名拒绝：%s" % msg)
        check(o.bad_cat_name("") == "分类名不能为空", "空名字有专门话术")

        # 大小写/前后斜杠的宽容（用户从 URL 或别处粘进来的常见形态）
        ok, msg = o.register_user_cat("/tv/斜杠/")
        check(ok, "首尾斜杠会被 strip 掉，不报错")
        check("tv/斜杠" in set(o.cats()), "注册名就是 tv/斜杠")
    finally:
        cleanup(tmp)


# ---------------------------------------------------------------- [3] 三向删除
def test_cat_dir_never_deleted():
    print("[3] 分类目录本身永不参与三向删除（历史脏记录不再误删整包）")
    tmp = tempfile.mkdtemp(prefix="cats-stale-")
    dl, media = setup(tmp)
    try:
        o.set_cat_provider(lambda: {"adult/OnlyFans": "/data/downloads/adult/OnlyFans"})
        o.sync_categories(force=True)
        check("adult/OnlyFans" in set(o.cats()), "前置：分类已注册")

        # 脏记录：key 就是分类目录、hash 为空、库里那份不存在
        catdir = os.path.join(dl, "adult", "OnlyFans")
        os.makedirs(catdir, exist_ok=True)
        mkfile(os.path.join(catdir, "pack", "x.mkv"))
        o._state["organized"][catdir] = {
            "ok": True, "src": catdir, "ts": time.time() - 3600, "hash": "",
            "kind": "adult",
            "files": [{"from": "x.mkv",
                       "to": os.path.join(media, "adult", "OnlyFans", "x.mkv")}],
        }
        # 正常记录：普通包，库里那份被删了 → 应该判 gone
        pack = os.path.join(dl, "movies", "Pack2")
        mkfile(os.path.join(pack, "y.mkv"))
        o._state["organized"][pack] = {
            "ok": True, "src": "Pack2", "ts": time.time() - 3600, "hash": "b" * 40,
            "kind": "movies",
            "files": [{"from": "y.mkv",
                       "to": os.path.join(media, "movies", "Pack2", "y.mkv")}],
        }
        o._snap_refresh()
        gone = o._detect_stale()
        check(catdir not in gone.values(), "分类目录那条不会被判 gone")
        check("adult/OnlyFans" not in gone.values(), "也不以 basename 形式出现")
        check(gone.get("Pack2") == "gone", "普通包照旧判定 gone：%s" % gone)
        check(os.path.isdir(catdir), "分类目录还在盘上")
        check(os.path.isfile(os.path.join(catdir, "pack", "x.mkv")), "源文件没被删")
    finally:
        cleanup(tmp)


# ---------------------------------------------------------------- [4] 未注册仍吞
def test_unregistered_still_pack():
    print("[4] 反例：没有 provider 时，未注册目录仍按「一个包」处理（旧行为不变）")
    tmp = tempfile.mkdtemp(prefix="cats-old-")
    dl, media = setup(tmp)
    try:
        o.set_cat_provider(None)
        reset_registry()
        o.sync_categories(force=True)
        check("adult/OnlyFans" not in set(o.cats()), "前置：qB 分类没并进来")
        unreg = o.unregistered_dirs()
        os.makedirs(os.path.join(dl, "adult", "OnlyFans"), exist_ok=True)
        unreg = o.unregistered_dirs()
        check(any("OnlyFans" in x for x in unreg.get("children", [])),
              "未注册目录出现在 unregistered 里（前端可提示）：%r"
              % unreg.get("children"))
    finally:
        cleanup(tmp)


# ---------------------------------------------------------------- [5] 前端合一
def test_ui_single_picker():
    print("[5] 前端：分类树只有一份实现，卡片版也能就地新建")
    path = os.path.join(TOOLS, "index.html")
    with open(path, encoding="utf-8") as fh:
        html = fh.read()
    check("function renderCatPop(" in html, "共享渲染入口 renderCatPop 存在")
    check("function catPopHTML(" in html and "function catPopBind(" in html,
          "渲染与事件各只一份（catPopHTML / catPopBind）")
    # 以前两份实现各写一遍：展开/选中/遮罩逻辑各有一份。现在只在 catPopBind 里。
    check(html.count("function catPopBind(") == 1 and
          html.count("function catPopHTML(") == 1,
          "渲染/绑定各只有一份实现")
    check("magCatOpen.has(key)" not in html and "saveCatOpen.has(key)" not in html,
          "两个旧的 inline 展开处理已删掉（改由 o.opens 统一处理）")
    check(html.count("querySelectorAll('.cp-row')") <= 4,
          "行绑定只剩共享实现 + 高亮（%d 处）" % html.count("querySelectorAll('.cp-row')"))
    check("cp-newline" in html and ".cp-newin" in html,
          "就地新建的输入行 + 样式都在")
    check("function createMagCat(" in html and "'/api/categories'" in html,
          "卡片版新建直接 POST /api/categories")
    check("withAuto: true" in html, "弹窗版仍带「智能推荐」这一行")
    check("newOpen: magNewOpen" in html, "卡片版按状态展开就地输入")
    check("renderSaveCatPop(autoLabel)" in html and "renderMagCatPop()" in html,
          "两个入口都还在（只是都调到共享实现）")



# ---------------------------------------------------------------- [7] 大小写目录
def test_case_dir_not_pack():
    print("\n[7] 目录名大小写与分类不一致：当分类目录，不当下载包")
    tmp = tempfile.mkdtemp(prefix="cats-case-")
    dl, media = setup(tmp)
    try:
        o.sync_categories(force=True)          # 内置分类要先在注册表里
        ok, err = o.register_user_cat("tv/自建剧")
        check(ok, "tv/自建剧 注册成功（%r）" % (err,))
        # 模拟 qB 按 savePath 建目录、大小写照抄分类名
        pack = os.path.join(dl, "TV", "自建剧", "某剧.case")
        for i in (1, 2):
            p_in = os.path.join(pack, "某剧.S01E0%d.mkv" % i)
            os.makedirs(os.path.dirname(p_in), exist_ok=True)
            with open(p_in, "wb") as fh:       # 合法 MKV 头，过魔数闸门
                fh.write(b"\x1a\x45\xdf\xa3" + b"x" * 1024)
        old = time.time() - 7200
        for dp, _dn, fns in os.walk(os.path.join(dl, "TV")):
            os.utime(dp, (old, old))
            for f in fns:
                os.utime(os.path.join(dp, f), (old, old))
        o._CASE_DIR_LOGGED.clear()
        added = o.scan_once(force=True)
        srcs = [r.get("src") for r in added]
        check("TV" not in srcs, "没有把整棵 TV 目录当条目入库（%r）" % (srcs,))
        recs = dict(o._org_items())
        check(not any(os.path.basename(k.rstrip("\\/")) == "TV" for k in recs),
              "台账里没有 key 为 downloads/TV 的记录（%r）"
              % ([os.path.basename(k) for k in recs],))
        other = os.path.join(media, "other", "TV")
        check(not os.path.isdir(other), "media/other 下没有多出一棵 TV 树")
        hit = [r for r in recs.values() if r.get("src") == "某剧.case"]
        check(len(hit) == 1, "真条目只入库一次（%d）" % len(hit))
        if hit:
            check(hit[0].get("kind") == "tv", "仍按 tv 入库（%r）" % (hit[0].get("kind"),))
            tos = [f.get("to") for f in hit[0].get("files") or []]
            check(all(os.path.exists(t) for t in tos), "文件真的进了媒体库")
        logged = list(o._CASE_DIR_LOGGED)
        check(len(logged) == 1, "大小写不一致只提示一次（%r）" % (logged,))
        o.scan_once(force=True)
        check(len(o._CASE_DIR_LOGGED) == 1, "再扫一轮不重复提示")
    finally:
        cleanup(tmp)


# ---------------------------------------------------------------- [8] 文案
def test_case_errmsg():
    print("\n[8] 注册「只差大小写」的分类：报错指向大小写，而不是「大类不存在」")
    tmp = tempfile.mkdtemp(prefix="cats-msg-")
    setup(tmp)
    try:
        o.sync_categories(force=True)
        ok, err = o.register_user_cat("tv/自建剧")
        check(ok, "先注册 tv/自建剧")
        ok2, err2 = o.register_user_cat("TV/自建剧")
        check(not ok2, "TV/自建剧 被拒（%r）" % (err2,))
        check("小写" in (err2 or "") or "大小写" in (err2 or ""),
              "报错说了是大小写问题（%r）" % (err2,))
        check("大类必须是" not in (err2 or ""),
              "不再误导成「大类不存在」（%r）" % (err2,))
    finally:
        cleanup(tmp)


def main():
    test_qb_merge()
    test_name_guard()
    test_cat_dir_never_deleted()
    test_unregistered_still_pack()
    test_ui_single_picker()
    test_case_dir_not_pack()
    test_case_errmsg()
    print()
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for m in FAILED:
            print("  - " + m)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
