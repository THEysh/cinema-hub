# -*- coding: utf-8 -*-
"""结构性目录保护 + 移动目标路径归一化（2026-11-26 事故回归）。

现场：用户点了「移动」和「删除」，两条都提示「连接不上服务器」（实际是请求
110s / 73s 超时）；随后 /data/media/adult/movies 这整个**分类根**没了，
里面两条记录（SamplePack13 25 个文件、DEMO-568 1 个文件）全部指向空路径。
另一条记录还被移动到 …/adult/movies/movies/DEMO-568/…（分类层级算了两遍）。

这个文件钉住：
  [1] structural_roots() 必须包含用户分类根（adult/movies）
  [2] cleanup_orphan_dirs() 不许删空的分类根（哪怕它看着就是个空壳）
  [3] 但它仍然要能删真正的空壳叶子目录（不能因为怕出事就什么都不清）
  [4] _prune_empty_dirs() 向上回收时不许越过分类根
  [5] _subdir_rel()：前端子目录（相对 kind 根）换算成相对分类根，绝不能算两遍
  [6] delete_entries 的回收边界用的是 structural_roots()

跑法：python tools/tests/test_structural_roots.py
"""

import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_struct_")
# 库根由 disk_media_root() 算：<盘根>/media/<kind>。所以把「盘」指到临时目录，
# 六个 kind 根才会一起落在临时目录里（只改 ADULT_DIR 的话 all_media_roots()
# 仍然返回 /data/media/...，测试会跑在真实库上 —— 这正是要避免的）。
ADULT = os.path.join(BASE, "media", "adult")
os.makedirs(os.path.join(ADULT, "movies"), exist_ok=True)
_kind_env = {}
for _k, _env in (("movies", "MOVIE_DIR"), ("tv", "TV_DIR"), ("books", "BOOK_DIR"),
                 ("music", "MUSIC_DIR"), ("adult", "ADULT_DIR"), ("other", "OTHER_DIR")):
    _kind_env[_env] = os.path.join(BASE, "media", _k)
    os.makedirs(_kind_env[_env], exist_ok=True)
os.environ.update({
    "STATE_DIR": os.path.join(BASE, "state"),
    "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "",
    "FINDER_WARM": "0", "CLEAN_ORPHAN_DIRS": "1",
    "FINDER_DISKS": BASE, "MEDIA_ROOT": os.path.join(BASE, "media"),
})
os.environ.update(_kind_env)
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as o  # noqa: E402

OK, FAILED = [], []


def check(cond, msg, extra=""):
    (OK if cond else FAILED).append(msg)
    print(("  \u2713 " if cond else "  \u2717 ") + msg +
          (("  \u2192 " + str(extra)) if extra and not cond else ""))


def touch(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


print("[1] structural_roots 含用户分类根")
o._USER_CATS["adult/movies"] = {"kind": "adult", "from": "qb"}
roots = o.structural_roots()
check(os.path.join(ADULT, "movies") in roots, "adult/movies 在保护集里", roots)
check(ADULT in roots, "kind 根 adult 仍在保护集里（旧行为不能退化）")
check(os.path.join(BASE, "media", "tv") in roots, "其它 kind 根也在（all_media_roots 未退化）")

print("[2] cleanup_orphan_dirs 不删空的分类根")
shutil.rmtree(os.path.join(ADULT, "movies"), ignore_errors=True)
os.makedirs(os.path.join(ADULT, "movies"), exist_ok=True)      # 空目录 = 看着像空壳
removed = o.cleanup_orphan_dirs()
check(os.path.isdir(os.path.join(ADULT, "movies")), "空分类根保住了", removed)
check(os.path.join(ADULT, "movies") not in removed, "也没进 removed 清单", removed)

print("[3] 真正的空壳叶子目录照样清")
junk = os.path.join(ADULT, "某空壳")
touch(os.path.join(junk, "poster.jpg"))
touch(os.path.join(junk, "movie.nfo"))
removed = o.cleanup_orphan_dirs()
check(not os.path.isdir(junk), "只有附属文件的空壳被清掉", removed)

print("[4] _prune_empty_dirs 不越过分类根")
sub = os.path.join(ADULT, "movies", "某片", "Season 01")
f = touch(os.path.join(sub, "E01.mkv"))
os.remove(f)
o._prune_empty_dirs({f}, "")
check(not os.path.isdir(os.path.join(ADULT, "movies", "某片")), "被摘空的下级目录回收了")
check(os.path.isdir(os.path.join(ADULT, "movies")), "分类根没有被一起 rmtree", list(os.listdir(ADULT)))

print("[5] _subdir_rel：子目录绝不重复分类层级")
cases = [
    # (subdir, kind_root, dest_root, want_rel, want_err)
    ("movies", ADULT, ADULT, "movies", False),                    # 内置分类：相对 kind 根
    ("movies", ADULT, os.path.join(ADULT, "movies"), "", False),   # 分类根：不再叠一层
    ("movies/movies", ADULT, os.path.join(ADULT, "movies"), "movies", False),  # 归一化
    ("movies/DEMO-568", ADULT, os.path.join(ADULT, "movies"), "DEMO-568", False),
    ("", ADULT, os.path.join(ADULT, "movies"), "", False),
    # 老语义（相对分类根）：不剥任何前缀，直接放分类根下的子目录
    ("DEMO-568", ADULT, os.path.join(ADULT, "movies"), "DEMO-568", False),
    ("../越界", ADULT, os.path.join(ADULT, "movies"), "", True),   # 越界：拒绝
    # 用户分类不是最后一层时（tv/日番）同样要能剥掉重复段
    ("日番/我的收藏", os.path.join(BASE, "media", "tv"),
     os.path.join(BASE, "media", "tv", "日番"), "我的收藏", False),
    ("我的收藏", os.path.join(BASE, "media", "tv"),
     os.path.join(BASE, "media", "tv", "日番"), "我的收藏", False),
]
for sub_in, kroot, droot, want, want_err in cases:
    rel, err = o._subdir_rel(sub_in, kroot, droot)
    ok = (bool(err) == want_err) and (want_err or rel == want)
    check(ok, f"subdir={sub_in!r} dest={os.path.basename(droot)!r} → {rel!r} err={bool(err)}",
          f"want={want!r}")

print("[6] delete_entries 的回收边界用 structural_roots")
src = open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
i = src.index("def delete_entries(")
j = src.index("def ", i + 10)
block = src[i:j]
check("cat_roots = structural_roots()" in block, "delete_entries 用 structural_roots()")
check("_fsdel_note(" in block, "删除动作有 [fsdel] 审计日志")

print("[7] 注册表是懒加载的：structural_roots() 必须自己把它读进来")
# 上一段把 _USER_CATS 塞了内存值，这里先把内存清空、并把 registry 落盘，
# 模拟「新进程里还没人碰过分类」——修复前这里恒为空集，分类根完全不受保护。
o._USER_CATS.clear()
o._USER_CATS_LOADED = False
cats_file = o.USER_CATS_FILE
os.makedirs(os.path.dirname(cats_file), exist_ok=True)
import json as _json
with open(cats_file, "w", encoding="utf-8") as fh:
    _json.dump({"adult/movies": {"kind": "adult", "ts": 1.0}}, fh)
roots = o.structural_roots()
check(os.path.join(ADULT, "movies") in roots,
      "空内存 + 有 user_cats.json → 分类根仍被加载进来", sorted(roots))
check(o._USER_CATS_LOADED, "顺带把懒加载标记置上了（不会重复读盘）")

print("[8] 就算注册表完全没有，记录里在用的分类也算结构性根")
o._USER_CATS.clear()
o._USER_CATS_LOADED = True          # 假装读过了、结果是空
try:
    os.remove(cats_file)
except OSError:
    pass
o._state["organized"] = {"/data/downloads/adult/movies/某片": {"category": "adult/movies"}}
roots = o.structural_roots()
check(os.path.join(ADULT, "movies") in roots,
      "organized.json 里出现过的分类 → 库根也是结构性根", sorted(roots))
o._state["organized"] = {}

print("[9] 零宽字符（U+200B）不许造出第二个同名目录")
_d1 = o.DISKS[0]["id"] if o.DISKS else "d1"
_dirty = o.user_cat_media_root("adult/ShortVideo\u200b", disk_id=_d1)
_clean = o.user_cat_media_root("adult/ShortVideo", disk_id=_d1)
check(_dirty == _clean, "分类名末尾的 U+200B 在拼路径前被洗掉（与干净名同一条路径）",
      (_dirty, _clean))
check("\u200b" not in _dirty, "拼出来的路径里不含零宽字符", repr(_dirty))
_dirty2 = o.user_cat_media_root("tv/日番\u200b/我的收藏", disk_id=_d1)
_clean2 = o.user_cat_media_root("tv/日番/我的收藏", disk_id=_d1)
check(_dirty2 == _clean2 and _clean2.endswith(os.path.join("日番", "我的收藏")),
      "中间段带零宽字符也照样洗干净", (_dirty2, _clean2))
check(o._zs_clean("a\u200bb\u200cc\ufeff") == "abc", "_zs_clean 覆盖 ZWSP/ZWNJ/BOM")
o._USER_CATS["adult/ShortVideo\u200b"] = {"kind": "adult"}
check(o.is_user_cat("adult/ShortVideo"), "注册表里是脏名字时，干净名字也认")
check(o.is_user_cat("adult/ShortVideo\u200b"), "脏名字当然也认")
o._CAT_REG["adult/ShortVideo\u200b"] = "adult"
check(o.cat_kind("adult/ShortVideo") == "adult",
      "cat_kind 用干净名字也能在脏注册表里查到 kind", o.cat_kind("adult/ShortVideo"))
o._CAT_REG.pop("adult/ShortVideo\u200b", None)
o._USER_CATS.clear()

print("[10] 分类选择器里不许出现两个同名项（脏名 + 干净名）")
o._CAT_REG.update({"adult/ShortVideo\u200b": "adult", "adult/ShortVideo": "adult"})
info = o.categories_info()
sv = [x for x in info if o._zs_clean(x["cat"]) == "adult/ShortVideo"]
check(len(sv) == 1, "同名（洗过之后相同）的分类只留一条", [repr(x["cat"]) for x in sv])
check(sv and sv[0]["cat"] == "adult/ShortVideo", "留下的那条是干净名字",
      [repr(x["cat"]) for x in sv])
check(len({x["dir"] for x in sv}) == 1, "指向同一个 media 目录（不会再造第二个文件夹）",
      [x["dir"] for x in sv])
o._CAT_REG.pop("adult/ShortVideo\u200b", None)
o._CAT_REG.pop("adult/ShortVideo", None)

shutil.rmtree(BASE, ignore_errors=True)
print()
if FAILED:
    print("FAILED %d / %d" % (len(FAILED), len(OK) + len(FAILED)))
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("OK %d 项全部通过" % len(OK))
