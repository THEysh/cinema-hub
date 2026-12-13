#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
入库器 —— 只做搬运，不做任何内容判定

设计原则：
  下载时就已经按索引器给出的分类分好了目录（/data/downloads/<分类>/），
  入库器只把每个条目原样硬链接到对应媒体库目录，**不改名、不猜类型**。
  分类来自 Prowlarr 索引器的 categories 字段，不是从文件名推断的。

目录约定：
  /data/downloads/{movies,tv,books,music,other}/<条目>
        ↓ 硬链接（同一份数据，不占双倍空间，qB 还能继续做种）
  /data/media/{movies,tv,books,music,other}/<条目>

对外接口（由 server.py 调用）：
  start()                启动后台巡检线程
  scan_once()            手动触发一次巡检，返回处理结果
  snapshot()             最近入库记录 + 待处理数量
  delete_entries(srcs)   删除入库项（库文件 + 源文件）
  set_torrent_index_provider(fn)  注入「条目名 → 种子 hash」
  set_stale_handler(fn)  注入「外部删除」回调：在 Jellyfin / 文件夹里删掉
                         条目后，由 check_stale() 发现并交给 server.py
                         删种子，三处状态保持一致
"""

import difflib
import errno
import gzip
import hashlib
import http.client
import json
import os
import queue
import re
import shutil
import select
import socket
import ssl
import threading
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request

try:
    import jav_meta
except ImportError:
    jav_meta = None
try:
    import disk_manager
except ImportError:
    disk_manager = None
from concurrent.futures import ThreadPoolExecutor

# ---------------------------------------------------------------- 配置
DL_DIR = os.environ.get("DL_DIR", "/data/downloads")

# ★ 两个概念必须分开，混用就没法支持细分分类：
#     cat  （下载目录）= downloads 下的相对路径，例如 "tv" / "日番" / "Album/Compilation"，
#                       由 qB 分类或内置分类树决定
#     kind（媒体类型）= movies / tv / books / music / adult / other，决定落到哪个媒体库根目录
# 一个 kind 对应多个 cat（19 个分类 → 3 个媒体库根），所以**不能再拿 cat 当 kind 用**，
# 更不能写 `if cat == "tv"`——「日番」走那个分支会被当成电影。
KIND_DIRS = {
    "movies": os.environ.get("MOVIE_DIR", "/data/media/movies"),
    "tv": os.environ.get("TV_DIR", "/data/media/tv"),
    "books": os.environ.get("BOOK_DIR", "/data/media/books"),
    "music": os.environ.get("MUSIC_DIR", "/data/media/music"),
    # 成人区单独一个库根：不进电影/剧集库，避免和正常片混排、被刮削成条目。
    # Jellyfin 里默认没有这个库，需要在控制台手动加一个指向 /media/adult 的库才看得见；
    # 不加也不影响入库（文件照样硬链接到位），只是 Jellyfin 不显示。
    # ★ 2026-10-30：改成两层结构 —— kind 根 = /data/media/adult，下面分
    #   「里番/」（动画向，mteam 成人区的默认落点）和「movies/」（真人向，
    #   靠 ⇄ 移动手动归）。入库一律进里番：默认落点没法自动区分两类，宁可
    #   都进里番再手动挪，也不做内容猜测。
    "adult": os.environ.get("ADULT_DIR", "/data/media/adult"),
    "other": os.environ.get("OTHER_DIR", "/data/media/other"),
}

# 成人区入库的默认子目录（相对 ADULT_DIR）。空串 = 直接平铺在 adult 根。
ADULT_DEFAULT_SUB = os.environ.get("ADULT_DEFAULT_SUB", "里番").strip("/")

# 零宽空格这类字符肉眼看不见，但目录名里就是不一样的两个名字（这台机器上真有
# ShortVideo​）。配置里写字面量根本没法维护，所以按归一化名字去盘上认。
_INVISIBLE = "​‌‍⁠﻿ "


def bare_name(name):
    """归一化目录名：去掉不可见字符与首尾空白，忽略大小写。"""
    s = name or ""
    for ch in _INVISIBLE:
        s = s.replace(ch, "")
    return s.strip().casefold()


def adult_sub_dir(root, want=None):
    """成人区子目录在盘上的**真实**名字。

    配置里写的是人能打出来的名字（ShortVideo），盘上的目录可能带零宽空格；
    直接 os.path.join 会凭空造出第二个「看着一样、其实不同」的目录 —— 这类
    事故已经出过一次（README「同名目录」那节）。所以先按归一化名字去盘上找
    唯一匹配，找到就用它真实的名字；找不到（或匹配到两个，说明确实有歧义）
    就照配置拼，行为与以前一致。
    """
    want = (want if want is not None else ADULT_DEFAULT_SUB) or ""
    want = want.strip("/").strip()
    if not want:
        return ""
    try:
        cands = [n for n in os.listdir(root)
                 if not n.startswith(".")
                 and os.path.isdir(os.path.join(root, n))]
    except OSError:
        return want
    same = [n for n in cands if bare_name(n) == bare_name(want)]
    return same[0] if len(same) == 1 else want
DEFAULT_KIND = "other"
DEFAULT_CAT = "other"

# 兼容旧名字：CAT_DIRS 一律指「媒体库根目录」
CAT_DIRS = KIND_DIRS

# 六个媒体库根（movies/tv/books/music/adult/other）的公共父目录，
# 以及它在 Jellyfin 容器里的写法。
# Jellyfin 把 data/media 挂在 /media（见 docker-compose 的 jellyfin 卷），
# 它 API 返回的 Path 用的是 /media/...，finder 这边是 /data/media/...，
# 跨容器比较文件是否存在必须先换算，否则整库都会被判成「缺失」。
MEDIA_ROOT = os.environ.get("MEDIA_ROOT") or os.path.commonpath(list(KIND_DIRS.values()))
JF_MEDIA_ROOT = os.environ.get("JF_MEDIA_ROOT", "/media").rstrip("/")


# ---------------------------------------------------------------- 多盘支持
# 每块盘在容器内都是一个根，根下是**完全对称**的 media / downloads / temp_dl
# 骨架。硬链接要求源（downloads）和目标（media）在同一文件系统，所以「盘」是
# 不可再分的物理边界：一条记录的所有文件必须落在同一块盘上。
#
# DISKS 由环境变量 FINDER_DISKS 解析，形如
#   FINDER_DISKS=/data,/data/d2
# 逗号分隔，每项是一个容器内盘根。**第一项（d1）必须是 /data**，这样存量记录
# （都写成 /data/media/...）和 qB 的 savePath / TempPath 全部原样有效，一个字节
# 都不用改。后续加盘只需在 compose 加一行挂载、在这里加一项。
#
# 每块盘根下固定三层（与 d1 现结构一致）：
#   <root>/media      → 媒体库（KIND_DIRS 的每个 kind 在此盘上的副本）
#   <root>/downloads  → 下载完成区（qB savePath 落到这里）
#   <root>/temp_dl    → 下载中的半成品（qB downloadPath，每盘独立，避免跨盘搬运）
_DISK_ROOTS = [r.strip().rstrip("/") for r in
               (os.environ.get("FINDER_DISKS", "/data").split(",")) if r.strip()]
if not _DISK_ROOTS:
    _DISK_ROOTS = ["/data"]
# 保证 d1 就是 /data（存量契约的锚点）；若用户第一项写错，强制纠正并告警。
if _DISK_ROOTS[0] != "/data":
    print(f"[organizer] FINDER_DISKS 第一项必须是 /data（当前 {_DISK_ROOTS[0]}），"
          f"已自动纠正", flush=True)
    _DISK_ROOTS = ["/data"] + [r for r in _DISK_ROOTS if r != "/data"]

# 盘信息表：id（按挂载点稳定推导 d1/d2/d3…，删掉 d2 后 /data3 仍叫 d3 绝不重排）、
# root（容器内路径）、label（默认 dN，可由 FINDER_DISK_LABELS 覆盖，逗号分隔）。
_disk_labels = [s.strip() for s in
                (os.environ.get("FINDER_DISK_LABELS", "").split(",")) if s.strip()]
def _derive_disk_id(root, idx):
    if disk_manager is not None:
        return disk_manager.parse_disk_id_from_root(root, idx)
    r = (root or "").replace("\\", "/").rstrip("/")
    if r == "/data":
        return "d1"
    m = re.match(r"^/data(?:/d)?(\d+)$", r)
    return f"d{int(m.group(1))}" if m else f"d{idx}"

DISKS = []
for _i, _root in enumerate(_DISK_ROOTS):
    _did = _derive_disk_id(_root, _i + 1)
    _lbl = _disk_labels[_i] if _i < len(_disk_labels) else _did
    DISKS.append({"id": _did, "root": _root, "label": _lbl})

# 每块盘的 downloads / temp 根（qB 侧）。media 根按 kind 逐盘拼，见 disk_media_root()。
DISK_DL = {d["id"]: os.path.join(d["root"], "downloads") for d in DISKS}
DISK_TEMP = {d["id"]: os.path.join(d["root"], "temp_dl") for d in DISKS}


def disk_by_id(disk_id):
    """按 id（d1/d2/...）取盘信息，找不到返回 None。"""
    for d in DISKS:
        if d["id"] == disk_id:
            return d
    return None


def disk_of_root(root):
    """按容器内根路径取盘信息（精确匹配），找不到返回 None。"""
    r = (root or "").rstrip("/")
    for d in DISKS:
        if d["root"].rstrip("/") == r:
            return d
    return None


def path_disk_strict(path):
    """容器内绝对路径 → 它属于哪块盘；**不属于任何配置盘根时返回 None**。

    ★ 第 50 轮：`path_disk()` 为了兼容存量把「认不出」回落成 d1 —— 对「老记录都写在
      /data 下」是对的，但对**盘根改过**的记录就错了（USB 盘从 E: 变 F:、把
      `D1_ROOT` 从 `H:/lib` 改成 `H:/media`、少配了一块盘）。回落成 d1 之后
      「盘在线」这道检查形同虚设，接着 `_exists_safe` 因为旧路径真的不存在而返回
      False → 整条判成 `gone` → 三向删除把种子和下载源一起清掉。用户只是改了个
      盘符，代价是「这些片子的种子全没了」。

      所以「认不出」必须一路当成**不知道**：失联/回收/死记录三个判断通道一律跳过，
      界面上交给「找漏」的 `manual` 桶显示，由人决定。
    """
    p = (path or "").replace("\\", "/").rstrip("/")
    if not p:
        return None
    best, best_len = None, -1
    for d in DISKS:
        root = (d.get("root") or "").replace("\\", "/").rstrip("/")
        if not root:
            continue
        if (p == root or p.startswith(root + "/")) and len(root) > best_len:
            best, best_len = d, len(root)
    return best


def skip_unknown_disk(paths, disk_online):
    """这批路径里有「不属于任何盘根」或「落在离线盘上」的 → 本轮没资格判断它。

    返回 (skip, offroot)：offroot=True 表示是「盘根不认识」导致的跳过（要和
    「盘离线」分开报，因为原因和处置完全不同）。
    """
    offroot = False
    for x in paths:
        if not x:
            continue
        d = path_disk_strict(x)
        if d is None:
            offroot = True
            continue
        if not disk_online.get(d["id"], False):
            return True, offroot
    return offroot, offroot


def path_disk(path):
    """容器内绝对路径 → 它属于哪块盘（最长前缀匹配），不属于任何盘返回 d1。

    判定依据是「路径落在哪块盘的根下」。老记录都写在 /data 下，天然命中 d1；
    新盘（d2）的记录写在 /data/d2 下，命中 d2。拿不到路径时保守归 d1（存量
    契约），绝不因此判成「未知盘」而误删。
    """
    p = (path or "").replace("\\", "/").rstrip("/")
    if not p:
        return DISKS[0]
    # ★ 只在「命中的盘」之间比长度：两块盘根一样长（H:/lib 与 I:/lib）时，
    #   以前拿 best 的根去比，第一块盘没命中也会因为「不更长」而永远选它。
    best, best_len = DISKS[0], -1
    for d in DISKS:
        root = d["root"].replace("\\", "/").rstrip("/")
        if (p == root or p.startswith(root + "/")) and len(root) > best_len:
            best, best_len = d, len(root)
    return best


def disk_media_root(disk_id, kind):
    """某块盘上某 media 类型的库根。kind 不合法时退回该盘的 other 根。"""
    d = disk_by_id(disk_id) or DISKS[0]
    k = kind if kind in KIND_DIRS else DEFAULT_KIND
    return os.path.join(d["root"], "media", k)


def kind_dirs(kind):
    """某 media 类型在**所有盘**上的库根列表（扫描/存活性判定/前端都要用）。

    只配 d1 时返回 [KIND_DIRS[kind]]，与旧行为逐字节一致。
    """
    k = kind if kind in KIND_DIRS else DEFAULT_KIND
    return [disk_media_root(d["id"], k) for d in DISKS]


def all_media_roots():
    """所有盘 × 所有 kind 的媒体库根集合（jf_purge_missing / queue_subtitles 用）。"""
    return [disk_media_root(d["id"], k) for d in DISKS for k in KIND_DIRS]


def protected_media_roots():
    """「向上回收空目录」时绝对不许越过的边界。

    all_media_roots() 是各 kind 根（…/media/tv 等），再并上每块盘的 …/media
    作最后一道保险。★ 2026-11-03 实测事故：某处只用 CAT_DIRS（只含 d1 的 6 个
    根），在 d2 上删掉最后一条记录后顺着空目录一路 rmdir，把
    /data/d2/media/tv 甚至 /data/d2/media 整个删了，Jellyfin 的 /media/d2/tv
    从此静默扫不到。凡是「向上删空目录」的地方都必须用这个集合。
    """
    roots = set(all_media_roots())
    roots |= {os.path.join(d["root"], "media") for d in DISKS}
    return roots


def structural_roots():
    """**结构性目录**：任何「向上回收空目录 / 清空壳」都不许越过的完整边界。

    比 protected_media_roots() 多一类：**用户分类的库根**，例如分类
    `adult/movies` → `/data/media/adult/movies`（见 user_cat_media_root）。

    ★ 2026-11-26 事故：adult/movies 这个分类根在最后一条记录收拾完之后被
      「向上回收空目录」一路 rmtree —— 连同里面另两条记录的 26 个文件链接，
      Jellyfin 的真人成人库整个消失，账面上只剩「记录指向不存在的路径」。
      分类根和 kind 根一样是**结构性**的：空了可以留着，自动清理绝不许删。
    """
    roots = set(protected_media_roots())
    # ★ 2026-11-26（第 12 轮）：注册表是**懒加载**的（_load_user_cats），这里
    #   不先加载就直接读 _USER_CATS，在「还没人碰过分类」的进程里恒为空集 ——
    #   等于 B1 的保护在这条路径上根本没生效（任何一次性脚本、或启动早期调用
    #   都会退化成只有 kind 根，adult/movies 照样会被整棵回收）。
    try:
        _load_user_cats()
    except NameError:               # 模块加载早期调用（不该发生）时退回旧边界
        pass
    cats = []
    try:
        cats.extend(list((_USER_CATS or {}).keys()))
    except NameError:
        pass
    # 再补「记录里实际在用的分类」：注册表可能还没落盘或被 qB 合并冲掉，而
    # organized.json 里的 category 才是真正决定库根位置的东西。
    try:
        for _rec in (_state.get("organized") or {}).values():
            if isinstance(_rec, dict):
                _c = _rec.get("category")
                if _c:
                    cats.append(str(_c))
    except NameError:
        pass
    for cat in dict.fromkeys(cats + ["adult/movies", "adult/里番", "adult/OnlyFans", "adult/ShortVideo"]):
        parts = str(cat or "").strip("/").split("/")
        if len(parts) < 2 or parts[0] not in KIND_DIRS:
            continue
        for d in DISKS:
            try:
                roots.add(user_cat_media_root(cat, disk_id=d["id"]))
            except Exception:       # noqa: BLE001  坏分类名不影响其它边界
                continue
    return roots


def _fsdel_note(path, why=""):
    """给「删除类」文件系统操作留一行审计日志（只记录，不改行为）。

    ★ 2026-11-26 事故复盘：库里 `adult/movies` 整棵树（含 25 个文件的链接）和
      `SamplePack13` 的 25 个文件在某几分钟内消失，而日志里只有
      「有 N 个文件库侧不见了」，**没有任何一行说明是谁删的** —— 排查只能靠猜。
      从此所有删目录 / 删库内文件的入口都打一行 `[fsdel]`：路径 + 原因。
      日志里出现 [fsdel] 就说明是程序删的；没有就说明是外部（资源管理器 /
      Jellyfin / qB）删的，方向立刻分开。
    """
    try:
        print(f"[fsdel] {why} :: {path}", flush=True)
    except Exception:           # noqa: BLE001  print 失败也不能影响删除本身
        pass


def _subdir_rel(subdir, kind_root, dest_root):
    """把前端传来的子目录换算成「相对 dest_root」的相对路径。

    两套语义必须同时支持（2026-11-26）：

      · 前端「移动」弹窗的 #mdir 是**相对 kind 根**（adult、tv…）填的，
        例如 adult/movies 这条记录会填 `movies`、tv/日番 那条会填 `日番`;
      · 而库里老调用方传的是**相对 dest_root**（分类根）的目录，例如 `我的收藏`。

    dest_root 对用户分类来说是 user_cat_media_root（adult/movies →
    …/adult/movies），已经含一层分类层级，两边直接拼就会算两遍 ——
    实测 subdir="movies" 落成 /data/media/adult/movies/movies/DEMO-568/…。

    判据：分类根相对 kind 根的那一段（cat_rel）就是「可能被重复的那一段」。
    subdir 以它开头就剥掉（前端语义），否则原样按 dest_root 相对解释（老语义）。
    返回 (rel, err)；rel="" 表示就放 dest_root 本身。
    """
    raw = str(subdir or "").strip().strip("/")
    if not raw:
        return "", None
    abs_kind = os.path.abspath(kind_root)
    abs_root = os.path.abspath(dest_root)
    cat_rel = "" if abs_root == abs_kind else os.path.relpath(abs_root, abs_kind)
    cat_rel = "" if cat_rel in (".", "") else cat_rel.replace(os.sep, "/")
    if cat_rel and (raw == cat_rel or raw.startswith(cat_rel + "/")):
        rel = raw[len(cat_rel):].strip("/")     # 剥掉重复的那段分类层级
    else:
        rel = raw
    if rel.startswith("..") or rel.startswith("/") or ":" in rel:
        return "", f"目录「{subdir}」不合法，请重新选择"
    return rel, None


def disk_dl_root(disk_id):
    """某块盘的下载完成区根。"""
    d = disk_by_id(disk_id) or DISKS[0]
    return os.path.join(d["root"], "downloads")


def disk_temp_root(disk_id):
    """某块盘的下载中半成品根（qB downloadPath）。"""
    d = disk_by_id(disk_id) or DISKS[0]
    return os.path.join(d["root"], "temp_dl")


_DISK_PREF_CACHE = {"ts": 0.0, "val": "auto"}


def _disk_pref_file():
    return os.path.join(STATE_DIR, "disk_pref.json")


def get_media_disk_pref():
    """读取用户手动指定的默认下载盘（'auto' 或 'd1'/'d2'/...），带 2 秒轻缓存。"""
    now = time.time()
    if now - _DISK_PREF_CACHE["ts"] < 2.0:
        return _DISK_PREF_CACHE["val"]
    val = "auto"
    try:
        with open(_disk_pref_file(), "r", encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict):
            cand = str(d.get("disk") or "auto").strip().lower()
            if cand == "auto" or disk_by_id(cand) is not None:
                val = cand
    except (OSError, ValueError):
        pass
    _DISK_PREF_CACHE.update(ts=now, val=val)
    return val


def set_media_disk_pref(disk_id):
    """持久化用户手动指定的默认下载盘（'auto' 或合法的 disk id）。"""
    cand = str(disk_id or "auto").strip().lower()
    if cand != "auto" and disk_by_id(cand) is None:
        raise ValueError(f"未知盘位：{disk_id}")
    path = _disk_pref_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"disk": cand, "updated_at": int(time.time())}, fh, ensure_ascii=False)
    os.replace(tmp, path)
    _DISK_PREF_CACHE.update(ts=time.time(), val=cand)
    return cand


def _is_disk_writable(disk_id):
    if disk_manager is None:
        return True
    try:
        return disk_manager.is_disk_writable(disk_id, state_dir=STATE_DIR)
    except Exception:  # noqa: BLE001
        return True


def pick_disk(kind=None, want_bytes=0, prefer=None):
    """选一块盘存放新条目。

    优先级：
      1. 显式传入 prefer，或用户在 UI 里手动指定的默认盘（get_media_disk_pref()，非 auto）；
         只要该盘在线、可写（非 ro 停写）且剩余 >= need，立刻用它；
      2. 自动模式：默认策略 =「够开工且剩余最多的可写盘」（DISK_STRATEGY=most_free）；
         若设 DISK_STRATEGY=least_free，则退回「装满一块再用下一块」。
    """
    import shutil as _shutil
    strategy = (os.environ.get("DISK_STRATEGY") or "most_free").strip().lower()
    most_free = strategy != "least_free"
    need = max(DISK_FREE_FLOOR, want_bytes + DISK_MIN_FREE)
    want = str(prefer or get_media_disk_pref() or "auto").strip().lower()
    if want and want != "auto":
        pd = disk_by_id(want)
        if pd is not None and _is_disk_writable(pd["id"]):
            try:
                if _shutil.disk_usage(pd["root"]).free >= need:
                    return pd
            except OSError:
                pass
    best, best_free = None, None
    fallback, fallback_free = None, None
    for d in DISKS:
        if not _is_disk_writable(d["id"]):
            continue                       # 只读/停写排空盘，不接新写入
        try:
            free = _shutil.disk_usage(d["root"]).free
        except OSError:
            continue                       # 这块盘读不到（掉线/未挂），跳过
        if fallback is None or free > fallback_free:
            fallback, fallback_free = d, free
        if free < need:
            continue                       # 低于开工水位，跳过这块
        if best is None or (free > best_free if most_free else free < best_free):
            best, best_free = d, free
    return best or fallback or DISKS[0]


# 选盘余量：知道条目大小时，除大小外额外留的保守余量（字节）。避免下到一半撑爆。
DISK_MIN_FREE = int(os.environ.get("DISK_MIN_FREE", str(5 * 1024 ** 3)))
# 开工水位：不知道条目大小时（add 种子的常态），盘剩余低于这个值就不再接新条目。
# 15GiB 覆盖绝大多数单集/电影；想更激进可以调小。
DISK_FREE_FLOOR = int(os.environ.get("DISK_FREE_FLOOR", str(15 * 1024 ** 3)))


def disk_usage(root):
    """某块盘根的剩余/总空间（字节）。读取失败返回 {"free":0,"total":0}。

    容器内 `shutil.disk_usage` 读的是真实挂载（实测与宿主一致），多盘时每块
    盘根都能拿到自己的容量，供前端显示和 pick_disk 选盘。
    """
    import shutil as _shutil
    try:
        u = _shutil.disk_usage(root)
        return {"free": u.free, "total": u.total}
    except OSError:
        return {"free": 0, "total": 0}

# finder 自己下载用的分类：qB 分类名 == 目录名，与 server.py 的 CAT_NAMES 一一对应。
# 搜索结果只知道「电影/剧集/动漫/图书/软件」，不知道题材，所以只分 5 个粗类。
BUILTIN_CATS = {
    "movies": "movies",
    "tv": "tv",
    "books": "books",
    "music": "music",
    # 成人下载分类：一个分类对应一个库根，不做题材细分（站内分类号只在成人区
    # 内部有意义，没有可复用的题材分类）。必须登记，否则 resolve_kind 会归 other，
    # 文件落到 media/other —— Jellyfin 更看不见，等于白下。
    "adult": "adult",
    "other": "other",
}

# 下载区的分类树 = 内置的 19 类（历史沿用，现已彻底固化成
# 本地常量，不再从任何服务拉取）。
# ★ 落点不是 downloads/<分类>，而是 downloads/<媒体类型>/<分类>：
#   好处有三个：① 分类真正生效（分类就是目录）
#              ② 三个「未分类」自动分开（movies/tv/music 各一个，不再同名冲突）
#              ③ 手动下载（没有媒体信息、拿不到分类）落在类型目录，仍然正确
# 值 = kind；None 表示同名目录被多类共用，入库时按内容判（不猜）。
# 改这张表 = 改 downloads 与 media 的目录结构，改完必须同步建目录，
# 否则新落点未注册 → 条目会掉进 media/other（Jellyfin 里看不见）。
CATEGORY_TREE = {
    "movies/动画电影": "movies", "movies/华语电影": "movies",
    "movies/外语电影": "movies", "movies/未分类": "movies",
    "tv/国漫": "tv", "tv/日番": "tv", "tv/其他动画": "tv", "tv/纪录片": "tv",
    "tv/儿童": "tv", "tv/综艺": "tv", "tv/国产剧": "tv", "tv/欧美剧": "tv",
    "tv/亚洲剧": "tv", "tv/未分类": "tv",
    "music/未分类": "music", "music/Album": "music",
    "music/Album/Compilation": "music", "music/EP": "music", "music/Single": "music",
    "adult/movies": "adult", "adult/里番": "adult",
    "adult/OnlyFans": "adult", "adult/ShortVideo": "adult",
}

# 运行时注册表：下载目录 → kind（None = 多种可能，按内容判）
_CAT_REG = dict(BUILTIN_CATS)
_cat_lock = threading.Lock()
_cat_sync_at = 0.0
CATEGORY_SYNC_GAP = int(os.environ.get("CATEGORY_SYNC_GAP", "600"))

# 已按最新注册表复核过的「未知子目录」。见 _maybe_new_category()。
_unknown_synced = set()

# 文件类型判定的兜底依据（共用目录 / 未注册分类用得上）
VIDEO_EXT = {".mp4", ".mkv", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".flv",
             ".webm", ".rmvb", ".rm", ".mpg", ".mpeg", ".m4v", ".iso", ".vob"}
AUDIO_EXT = {".flac", ".mp3", ".m4a", ".aac", ".wav", ".ape", ".ogg", ".dsf",
             ".dff", ".wv", ".opus", ".tta", ".aiff", ".alac"}
EBOOK_EXT = {".epub", ".mobi", ".azw3", ".azw", ".pdf", ".cbz", ".cbr", ".djvu"}

STATE_DIR = os.environ.get("STATE_DIR", "/data/.finder")
STATE_FILE = os.path.join(STATE_DIR, "organized.json")
# 入库失败后的重试间隔（秒）。★ 失败记录以前会被写进 organized 并挡住自己：
# organize_entry 看到「这条路径已有记录」就转 _topup_entry，而失败记录没有
# files/kind/dest，_topup_flat 找不到根目录直接 return None —— 一次瞬时失败
# （磁盘抖动、文件被占用、某个字段让 int() 抛错）就让这条下载**永久**不入库，
# 面板还显示「没有待入库」。现在失败记录带 next_try，到点自动重试。
RETRY_GAP = 300
META_FILE = os.path.join(STATE_DIR, "pending_meta.json")

JF_URL = os.environ.get("JELLYFIN_URL", "http://jellyfin:8096").rstrip("/")
JF_KEY = os.environ.get("JELLYFIN_API_KEY", "")

SCAN_INTERVAL = int(os.environ.get("SCAN_INTERVAL", "30"))
SETTLE_SECONDS = int(os.environ.get("SETTLE_SECONDS", "45"))
JF_REFRESH_GAP = int(os.environ.get("JF_REFRESH_GAP", "300"))

# 入库后自动补中文字幕（OpenSubtitles）。实现见文件下半部分「入库后补字幕」。
# 默认开启；SUBTITLE_AUTO=0 可整体关掉。其余三个参数只影响「等多久 / 重试几次」。
SUB_AUTO = os.environ.get("SUBTITLE_AUTO", "1").strip().lower() not in ("0", "false", "no", "off")
SUB_WAIT = int(os.environ.get("SUBTITLE_WAIT", "300"))      # 等 Jellyfin 索引新文件的上限（秒）
SUB_RETRY = int(os.environ.get("SUBTITLE_RETRY", "2"))      # 等不到时最多重排几次
SUB_QUEUE_MAX = int(os.environ.get("SUBTITLE_QUEUE_MAX", "200"))

# 自动重新识别的退避阶梯（秒）：1 小时 → 6 小时 → 24 小时，最多 3 次。
# 入库时网络恰好抖动是常见情况，一次失败不代表这条永远认不出，
# 但也不能每秒重试 —— 有些资源（番号、小众片）本来就识别不了。
REID_BACKOFF = (3600, 6 * 3600, 24 * 3600)
REID_MAX_TRIES = len(REID_BACKOFF)

# TMDB：入库时把英文剧名反查成中文名（含 tmdb_id 写 nfo），不依赖 Jellyfin 刮削
#
# ★ 支持多把 key（2026-11-11）：`TMDB_API_KEY=key1,key2`（逗号/空格/分号都行）。
#   为什么要多把：TMDB 的限额是「按 key（和 IP）算的 40 req/s 量级」，单把被限/被撤
#   就整条链断（识别、海报、榜单一起挂）。两把的意义**不是提吞吐**（我们的量远没到
#   上限，还有详情/元数据缓存），而是**故障切换**：一把 401/429 立刻换另一把继续跑。
#   轮换策略：正常请求按顺序轮流用（摊开额度），401 冷却 1 小时、429 冷却 60 秒，
#   冷却中的 key 不会被选中；全在冷却时用最早解冻的那把 —— 宁可再吃一次 429，
#   也不让用户的搜索直接失败。
#   ★ 注意：TMDB 一个账号只能签一把 v3 key，第二把要另开账号。
def _parse_tmdb_keys(raw):
    return [k for k in re.split(r"[\s,;]+", (raw or "").strip()) if k]


# 公共体验 Key（来自开源项目 MoviePilot 默认配置）：全新零 .env 部署时默认可用，
# 建议用户在「系统设置 → TMDB」中填入自己申请的免费 Key（themoviedb.org/settings/api）避免公用限流。
DEFAULT_PUBLIC_TMDB_KEY = "db55323b8d3e4154498498a75642b381"
TMDB_KEYS = _parse_tmdb_keys(os.environ.get("TMDB_API_KEY", "")) or [DEFAULT_PUBLIC_TMDB_KEY]
TMDB_API_KEY = TMDB_KEYS[0] if TMDB_KEYS else ""      # 当前在用（最近一次挑中的）
TMDB_TIMEOUT = int(os.environ.get("TMDB_TIMEOUT", "5"))
TMDB_CACHE_FILE = os.path.join(STATE_DIR, "tmdb_cache.json")

TMDB_KEY_BAD_401 = 3600.0        # key 无效/被撤：一小时不再碰
TMDB_KEY_BAD_429 = 60.0          # 被限速：冷却 60 秒（够它恢复，也不至于长期闲置）
_TMDB_KEY_STATE = {}             # key -> {"until": 解冻时间, "status": 最近状态码, "hits": 次数}
_TMDB_KEY_RR = {"i": 0}          # 轮询下标
_TMDB_KEY_LOCK = threading.Lock()
# 把 URL 里的 api_key 换成「当前该用的那把」—— 多 key 的唯一注入点
_TMDB_KEY_RE = re.compile(r"(api_key=)[^&]*")

# ★ MoviePilot 的 app/core/config.py 把这个 key 写死成 `TMDB_API_KEY` 的默认值，
#   也就是「没自己申请 key 的 MP 用户全在用同一把」。本项目的 key 当初就是从 MP
#   容器里 `from app.core.config import settings` 抄出来的（memory 2026-10-25），
#   所以 .env 里如果还是这个值，说明**不是自己的钥匙**：额度全网一起消耗、
#   MP 哪天轮换就一起失效、被 TMDB 判滥用也会一起 429/封。
#   CheckTMDB 那个项目只发 hosts（IP），不发 key —— 跟这件事无关。
#   自己的免费 key：https://www.themoviedb.org/settings/api
#   ★ 这里只存 sha256 指纹，不存 key 原文：仓库里再出现那个字面量，护栏测试
#     test_consistency「历史凭据字面量」会直接红。
_MP_DEFAULT_TMDB_KEY_SHA = \
    "c5126bfc35048bd1642e6ca1d08f908f74c2d1bd0b6d4e46d8dd43581445dec3"
_mp_keys = [k for k in TMDB_KEYS
            if hashlib.sha256(k.encode("utf-8")).hexdigest() == _MP_DEFAULT_TMDB_KEY_SHA]
# ★ 只有当「一把自己的都没有」时才提醒：混着自己的 key 一起轮换时，MP 那把只是
#   备用/分摊，再每次启动都念一遍就是噪音了（用户可能故意留着当 fallback）。
if _mp_keys and len(_mp_keys) == len(TMDB_KEYS):
    print("[find-helper] TMDB_API_KEY 用的是 MoviePilot 内置的默认 key（全网共用、"
          "不是你自己申请的）。建议去 themoviedb.org/settings/api 申请一把免费的填进 "
          ".env，再 docker compose up -d --no-deps finder。", flush=True)


def _tmdb_key_alive(key, now=None):
    """这条 key 现在能用吗（没被标坏，或者冷却已过）。"""
    st = _TMDB_KEY_STATE.get(key) or {}
    return (st.get("until") or 0.0) <= (now if now is not None else time.time())


def tmdb_key_next(skip=None):
    """挑下一条 key（轮询），写回全局 TMDB_API_KEY 并返回。

    skip：刚失败的那条，这一轮先跳过它（只剩一把时仍会返回它）。
    全在冷却时用最早解冻的 —— 请求绝不因为「key 池里没有清醒的」而直接失败。
    """
    global TMDB_API_KEY
    if not TMDB_KEYS:
        TMDB_API_KEY = ""
        return ""
    now = time.time()
    with _TMDB_KEY_LOCK:
        n = len(TMDB_KEYS)
        start = _TMDB_KEY_RR["i"] % n
        pick = None
        for j in range(n):
            k = TMDB_KEYS[(start + j) % n]
            if k == skip or not _tmdb_key_alive(k, now):
                continue
            pick = k
            break
        if pick is None:
            pool = [k for k in TMDB_KEYS if k != skip] or TMDB_KEYS
            pick = min(pool, key=lambda k: (_TMDB_KEY_STATE.get(k) or {}).get("until", 0.0))
        _TMDB_KEY_RR["i"] = (TMDB_KEYS.index(pick) + 1) % n
        TMDB_API_KEY = pick
    return pick


def tmdb_inject_key(path_qs, key):
    """把 path_qs 里的 api_key 换成 key（没有就补一个）。

    调用方拼 URL 时也会带 api_key（历史写法），但那只是「占位」——真正用哪把
    由发送时的选择决定，否则多 key 根本轮不起来。
    """
    if not key:
        return path_qs
    if _TMDB_KEY_RE.search(path_qs):
        return _TMDB_KEY_RE.sub(lambda m: m.group(1) + key, path_qs, count=1)
    return path_qs + ("&" if "?" in path_qs else "?") + "api_key=" + key


def tmdb_key_note_error(status, key=None):
    """401/429 时把这条 key 标坏。返回 True 表示「还有别的 key，值得换一条重试」。

    ★ 不判断「它还是不是当前 key」：多线程并发时每把 key 都可能被几条请求同时
      打到 401，按 key 标记是幂等的，谁标都算数。
    """
    secs = {401: TMDB_KEY_BAD_401, 429: TMDB_KEY_BAD_429}.get(int(status or 0), 0.0)
    if not secs or len(TMDB_KEYS) < 2 or not key:
        return False
    with _TMDB_KEY_LOCK:
        st = _TMDB_KEY_STATE.setdefault(key, {})
        st["until"] = time.time() + secs
        st["status"] = int(status)
        st["hits"] = st.get("hits", 0) + 1
    print("[tmdb] key …%s 返回 HTTP %d，先冷 %d 秒，换其它 key"
          % (key[-4:], int(status), int(secs)), flush=True)
    return True


def tmdb_key_status():
    """key 池状态（给 /api/ping 看）。只回后 4 位，完整 key 绝不出网络接口。"""
    now = time.time()
    with _TMDB_KEY_LOCK:
        items = []
        for k in TMDB_KEYS:
            st = _TMDB_KEY_STATE.get(k) or {}
            cool = max(0.0, (st.get("until") or 0.0) - now)
            items.append({"tail": "…" + k[-4:], "cooling": cool > 0,
                          "cool_for": int(cool), "last_status": st.get("status"),
                          "errors": st.get("hits", 0)})
        active = TMDB_API_KEY
    return {"count": len(items), "active": ("…" + active[-4:]) if active else "",
            "keys": items}

USER_CATS_FILE = os.path.join(STATE_DIR, "user_cats.json")

# ---------------------------------------------------------------- 网络（纯直连）
# 境外媒体站（TMDB / dmhy 等）的连通性交给宿主机 v2rayN 系统代理在 Windows 层
# 兜底，容器内一律直连、不显式走代理（曾用双 opener 按 host 分流，现已回滚，
# 避免依赖一个可能关闭的代理端口）。
# ProxyHandler({}) 的空字典 = 忽略环境变量里的 HTTP_PROXY，强制直连。
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# ★ TMDB 在国内被 **DNS 污染**（不是 IP 封锁）：直连域名会解析到 face:b00c /
#   104.244.x.x 这类 Facebook / Twitter 段，表现就是「识别永远拿不到 tmdb_id」。
#   2026-10-31 实测：把域名指向真实 CloudFront IP 直连，0.7~1.2 秒回 200。
#   所以这里走 tmdb_net（进程内 DNS 绕过 + 多 IP 健康探测），不再依赖代理 ——
#   代理是单点，坏一次全链断，而且坏在哪一环很难查。
#   如果确实要走代理，把 TMDB_PROXY 填上即可，两者互斥（代理优先）。
try:
    import tmdb_net
except Exception:                    # noqa: BLE001 —— 缺文件也不能影响启动
    tmdb_net = None

TMDB_PROXY = os.environ.get("TMDB_PROXY", "").strip()
if TMDB_PROXY:
    TMDB_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler(
        {"http": TMDB_PROXY, "https": TMDB_PROXY}))
    print(f"[find-helper] TMDB 走代理 {TMDB_PROXY}（DNS 绕过未启用）", flush=True)
else:
    if tmdb_net is not None:
        tmdb_net.install()
    TMDB_OPENER = OPENER

# ---------------------------------------------------------------- qB 种子关联
# 入库时把种子 hash 记进记录，删除时按 hash 精确删，不再靠文件名模糊匹配
# （「凡人修仙传」这类同名几十集的，子串匹配会一次删掉一堆）。
# 取索引的函数由 server.py 注入：避免 organizer 反向 import server 造成循环依赖，
# 也避免在这里再造一套 qB 登录逻辑。
_index_provider = None
_index_cache = {"ts": 0.0, "data": {}}
INDEX_TTL = 5.0


def set_torrent_index_provider(fn):
    """server.py 启动时注入：fn() -> {条目名: hash}；失败抛异常。"""
    global _index_provider
    _index_provider = fn


def _torrent_index(max_age=None):
    """带 TTL 的「条目名 → hash」索引。

    只有真的要入库**新条目**时才会调到这里（organize_entry 对已入库路径直接
    return，见下方 _state["organized"] 判断），5 秒缓存保证「一轮扫出多个新条目」
    也只打一次 qB。
    """
    if not _index_provider:
        return {}
    ttl = INDEX_TTL if max_age is None else max_age
    if _index_cache["data"] and time.time() - _index_cache["ts"] < ttl:
        return _index_cache["data"]
    try:
        data = _index_provider() or {}
    except Exception:  # noqa: BLE001 —— qB 抖动时不阻塞入库，退回上次结果
        return _index_cache["data"]
    _index_cache.update(ts=time.time(), data=data)
    return data


def entry_hash(name):
    """按条目名精确取种子 hash（只做精确匹配，不做子串匹配）。"""
    if not name:
        return ""
    return _torrent_index().get(os.path.basename(name), "") or ""


# ★ 2026-11-25：入库成功后保留一份「原名硬链」（tools/seedguard.py）。
#   由 server.py 注入，同样是为了避免 organizer 反向 import server。
_seed_keeper = None
# ★ 同一件事的另一半：organizer 改名之后，qB 按发布原名找文件必然找不到。
#   入库完成时按原名硬链把 qB 的落点对齐一次（tools/seedguard.align_after_organize）。
_seed_aligner = None


def set_seed_aligner(fn):
    """server.py 启动时注入：fn(记录) -> 对齐的文件数（在后台线程里跑）。"""
    global _seed_aligner
    _seed_aligner = fn


def _align_seed_after_organize(rec):
    """入库后把 qB 的落点对齐一次（后台线程，失败绝不影响入库）。"""
    if not _seed_aligner or not isinstance(rec, dict) or not rec.get("ok"):
        return
    def _run():
        # ★ 线程里的异常不会传回调用方，Python 只会往 stderr 甩一段 traceback
        #   （日志里看不出是哪条入库触发的）。这里自己兜住，打一行能读懂的。
        try:
            _seed_aligner(rec)
        except Exception as exc:                  # noqa: BLE001
            print("[organizer] 入库即对齐失败（不影响入库）：%s: %s（%s）"
                  % (type(exc).__name__, exc, (rec or {}).get("src") or ""), flush=True)

    try:
        threading.Thread(target=_run, name="seed-align", daemon=True).start()
    except Exception as exc:                      # noqa: BLE001
        print("[organizer] 入库即对齐启动失败（不影响入库）：%s: %s"
              % (type(exc).__name__, exc), flush=True)


def set_seed_keeper(fn):
    """server.py 启动时注入：fn(条目路径, 记录) -> 保留原名硬链的个数。"""
    global _seed_keeper
    _seed_keeper = fn


def _keep_seed_originals(path, rec):
    """入库拿到记录后，把文件原名硬链一份留档（失败绝不影响入库）。"""
    if not _seed_keeper or not isinstance(rec, dict) or not rec.get("ok"):
        return 0
    try:
        return _seed_keeper(path, rec) or 0
    except Exception as exc:                      # noqa: BLE001
        print(f"[organizer] 保留原名硬链失败（不影响入库）：{type(exc).__name__}: {exc}",
              flush=True)
        return 0


_busy_provider = None


def set_busy_provider(fn):
    """server.py 启动时注入：fn(条目名) -> 该条目是否还在下载（True=没下完）。

    与 entry_hash 同一套路，避免 organizer 反向 import server。没有它时退化成
    只看磁盘，等于把「预分配的空壳文件」当成完整文件。
    """
    global _busy_provider
    _busy_provider = fn

JUNK_EXT = {".!qb", ".part", ".tmp", ".crdownload", ".aria2", ".db"}

# 仅用于前端展示「这条种子大概是第几集」，不参与任何类型判定
RE_EP_HINT = re.compile(
    r"(?i)(?:S(\d{1,2})[\s._-]?E(?:P)?(\d{1,4})"
    r"|第\s?(\d{1,4})\s?[集话話]"
    r"|\bE(?:P)?[\s._-]?(\d{1,4})\b"
    r"|\bEpisode[\s._-]*(\d{1,4})\b)")
RE_TAIL_NUM = re.compile(r"(?:^|\s-\s|\[)(\d{1,4})(?:v\d)?(?:\]|\s|$)")

# ---------------------------------------------------------------- 剧集名解析
# 剧集入库要按「剧名/Season XX/剧名 SxxExx.ext」建目录，Jellyfin 才能识别。
# 这里从文件名里抽「剧名 + 季 + 集」，纯正则，无网络。逻辑与 server.py 的
# episode_info 一致（organizer 独立模块，不能反向 import server）。
_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def _has_cjk(s):
    return bool(_CJK_RE.search(s or ""))


def _norm(s):
    return re.sub(r"[^0-9a-z\u3400-\u9fff\uf900-\ufaff]+", "", (s or "").lower())


_QUALS = ("2160p 1080p 720p 480p 4K UHD 8K BluRay Blu-Ray BDRip BRRip BDREMUX REMUX "
          "HDR DV WEB-DL WEBRip WEB HDTV HDTVRip DVDRip DVD HDrip x264 x265 H264 "
          "H265 HEVC AVC XviD 10bit 10-bit DDP Atmos TrueHD FLAC DTS AC3 AAC HDR10 "
          "Dolby Vision DoVi").split()
_QUALS_RE = re.compile(
    r"(?:^|[\s._\[\]【】()\-])(" + "|".join(_QUALS) +
    r")(?=[\s._\[\]【】()\-]|$)", re.IGNORECASE)

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn_number(text):
    """「十二」「二十一」「一百零五」「两百」→ int；认不出返回 None。

    ★ 2026-11-21（第六十五轮）：国漫/日番的合集里大量用「第一话」「第十话」
      「第十二话」命名。以前只认阿拉伯数字，中文数字一律解析不出集号 —— 结果是
      面板里集号空着、排序按字符串（第十话排在第二话前面），入库还会退化成平铺
      （没有集号就不建「剧名/Season NN」目录，Jellyfin 的剧集库认不出来）。
    """
    s = (text or "").strip()
    if not s or len(s) > 6:
        return None
    if all(ch in _CN_DIGITS for ch in s):
        # 纯数字串：「一二三」这种没有意义的当认不出；「十」单独出现是 10
        if len(s) == 1:
            return _CN_DIGITS[s]
        return None
    total, cur, seen = 0, 0, False
    for ch in s:
        if ch in _CN_DIGITS:
            cur = _CN_DIGITS[ch]
            seen = True
        elif ch in ("十", "百", "千"):
            unit = {"十": 10, "百": 100, "千": 1000}[ch]
            total += (cur or 1) * unit
            cur = 0
            seen = True
        else:
            return None
    if not seen:
        return None
    total += cur
    return total if 0 <= total <= 9999 else None


_EP_PATTERNS = [
    (re.compile(r"(?i)S(\d{1,2})\s*[._-]?\s*E(?:P)?\s*(\d{1,4})"
                r"(?:\s*[-~–—]\s*(?:E(?:P)?\s*)?(\d{1,4}))?"), "s"),
    (re.compile(r"第\s*(\d{1,4})(?:\s*[-~–—至到]\s*(\d{1,4}))?\s*[集话話期]"), "cjk"),
    # 「第一话」「第二十二话」：中文数字集号（国漫/日番合集常见）
    (re.compile(r"第\s*([零〇一二三四五六七八九十百两]{1,6})"
                r"(?:\s*[-~–—至到]\s*([零〇一二三四五六七八九十百两]{1,6}))?\s*[集话話期]"),
     "cjkc"),
    (re.compile(r"(?:全|共)\s*(\d{1,4})\s*[集话話]"), "all"),
    (re.compile(r"[\[\(【]\s*(\d{1,4})\s*[-~–—]\s*(\d{1,4})\s*(?:[集话話])?\s*[\]\)】]"), "br"),
    # EP05 / E05，带可选区间 E0401-E0500（馒头等站的合辑大量用这种，
    # 没有 S 前缀所以走不到上面那条，区间会整个丢掉、只剩起始集）
    (re.compile(r"(?i)(?<![a-z0-9])E(?:P)?\s*\.?\s*(\d{1,4})(?![0-9])"
                r"(?:\s*[-~–—]\s*(?:E(?:P)?\s*)?(\d{1,4})(?![0-9]))?"), "e"),
    # 英文完整单词 Episode 185 / Episode 185-186（FSP DN 等源常用）
    (re.compile(r"(?i)\bEpisode\s*\.?\s*(\d{1,4})"
                r"(?:\s*[-~–—]\s*(?:Episode\s*)?(\d{1,4}))?"), "e"),
    (re.compile(r"[\[\(【]\s*(\d{1,4})\s*[\]\)】]"), "brsingle"),
    # 区间 + 中文后缀：「One Piece 001-1122 合集」这种既没括号也没「集」字，
    # 单集模式（数字后必须紧跟括号/结尾）认不出来；只在「确实是区间」时放行
    # 集/话/合集后缀，避免把「1920x1080」里的 1080 当集号。
    (re.compile(r"(?:^|[\s\-–—_\[（(【])(\d{1,4})\s*[-~–—]\s*(\d{1,4})"
                r"(?=\s*[集话話]|\s*(?:合集|全集|完结|batch|complete)"
                r"|\s*[\]\)）】\[\(【]|\s*$)"), "anr"),
    # 日漫「 - 03 」「[03]」：后面必须跟括号/结尾，且不能是 5.1 声道、2160p、10bit。
    # 上限放到 4 位：「One Piece - 1163」这种长篇集数以前认不出（实测漏掉 191/275 条）。
    # 区间「 - 1000-1020 [1080p]」也要认出来，否则区间搜索看不见这种包。
    (re.compile(r"(?:^|[\s\-–—_\[（(【])(\d{1,4})"
                r"(?:\s*[-~–—]\s*(\d{1,4}))?"
                r"(?=\s*[\]\)）】\[\(【]|\s*$|\s+(?=\d{3,4}p\b))"), "an"),
    (re.compile(r"(?i)(?<![a-z0-9])S(\d{1,2})(?![0-9a-z])"), "season"),
]
_PACK_RE = re.compile(r"(?i)(合集|全集|完结|全\s*\d{1,4}\s*[集话話]|batch|complete)")
_SHOW_JUNK = ("国语 粤语 日语 英语 中字 中文字幕 字幕 简繁 简繁内封 简繁字幕 内封 "
              "内嵌 外挂 双语 高清 超清 蓝光 首发 合集 全集 完结 更新 连载 下载 电影 "
              "剧集 动画 动漫 国产 欧美 日本 韩国 无删减 未删减 修复版 重制版").split()
_JUNK_CONCAT = "".join(_SHOW_JUNK)
_BR_SPLIT = re.compile(r"[\[【（(]([^\[\]【】（）()]*)[\]】）)]")


def _chunks(title):
    out, pos = [], 0
    for m in _BR_SPLIT.finditer(title or ""):
        if m.start() > pos:
            out.append((title[pos:m.start()], pos, m.start()))
        out.append((m.group(1), m.start(1), m.end(1)))
        pos = m.end()
    if pos < len(title or ""):
        out.append((title[pos:], pos, len(title)))
    return out


def _clean_show(s):
    s = re.sub(r"[\._]+", " ", s or "")
    s = re.sub(r"^[\s\-–—·:：\[\]【】()（）]+", "", s)
    s = re.sub(r"[\s\-–—·:：\[\]【】()（）]+$", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if " / " in s or "／" in s:
        parts = [p.strip() for p in re.split(r"\s*[/／]\s*", s) if p.strip()]
        cjk = [p for p in parts if _has_cjk(p)]
        if cjk and len(cjk) < len(parts):
            s = cjk[0]
    s = re.sub(r"[\s\-–—]+(?:19|20)\d{2}$", "", s).strip()
    return s


def _ok_show(s):
    t = (s or "").strip()
    if not t:
        return False
    n = _norm(t)
    if len(n) < 2 or n.isdigit():
        return False
    if n in _JUNK_CONCAT:
        return False
    if _QUALS_RE.fullmatch(t.lower().strip()):
        return False
    return True


_CJK_HEAD_RE = re.compile(r"^([\u4e00-\u9fff][\u4e00-\u9fff0-9０-９：:·、\u3000 ]*?)\s+([A-Za-z0-9].+)$")
_CJK_TAIL_SUFFIX_RE = re.compile(r"(?:年番|特别篇|特別篇|剧场版|劇場版|第[零〇一二三四五六七八九十百\d]+季)$")


def _cjk_en_split(s):
    """把「中文标题 + 英文全名」拆成 (清洗后的中文部分, 英文部分)。

    PT 站常见形态：
      `海贼王 One Piece`（2 词）
      `斗破苍穹年番 Fights Break Sphere`（3 词 + 中文年番后缀）
      `凡人修仙传 A Record of Mortal's Journey to Immortality`（7 词）
    要求英文部分至少 2 个有效词且含字母（避免误拆 `三体 2` / `EVA 01`）。
    """
    t = (s or "").strip()
    m = _CJK_HEAD_RE.match(t)
    if not m:
        return "", ""
    head = m.group(1).strip()
    tail = m.group(2).strip()
    words = [w for w in tail.split() if re.search(r"[A-Za-z]", w)]
    if len(head) < 2 or len(words) < 2:
        return "", ""
    head_clean = _CJK_TAIL_SUFFIX_RE.sub("", head).strip()
    return (head_clean if len(head_clean) >= 2 else head), tail


def _cjk_head(s):
    """兼容旧调用：从「中文标题 + 英文全名」里截出中文部分。"""
    head, _tail = _cjk_en_split(s)
    return head


def _show_name(title, span):
    if not span:
        return ""
    s, e = span
    chunks = _chunks(title)
    ci = None
    for i, (t, a, b) in enumerate(chunks):
        if a <= s < b:
            ci = i
            break
    if ci is None:
        return ""
    left = chunks[ci][0][:max(s - chunks[ci][1], 0)]
    cand = _clean_show(left)
    if _ok_show(cand):
        return cand
    cands = []
    for j in range(ci - 1, max(ci - 4, -1), -1):
        c = _clean_show(chunks[j][0])
        if _ok_show(c):
            cands.append(c)
    if cands:
        cjk = [c for c in cands if _has_cjk(c)]
        return cjk[0] if cjk else cands[0]
    return ""


def parse_episode(title):
    """从文件名解析 {season, ep_start, ep_end, show}，与 server.py 的 episode_info 同源。"""
    t = (title or "").strip()
    season = start = end = None
    span = None
    for rx, kind in _EP_PATTERNS:
        m = rx.search(t)
        if not m:
            continue
        g = m.groups()
        if kind == "s":
            season, start = int(g[0]), int(g[1])
            end = int(g[2]) if g[2] else start
        elif kind == "cjk":
            start = int(g[0])
            end = int(g[1]) if g[1] else start
        elif kind == "cjkc":
            v = cn_number(g[0])
            if v is None:
                continue
            start = v
            e = cn_number(g[1]) if g[1] else None
            end = e if e is not None else start
        elif kind == "br":
            a, b = int(g[0]), int(g[1])
            if 1900 <= a <= 2100 and 1900 <= b <= 2100:
                continue
            start, end = a, b
        elif kind == "all":
            start, end = 1, int(g[0])
        elif kind == "season":
            season = int(g[0])
        elif kind == "brsingle":
            v = int(g[0])
            if 1900 <= v <= 2100:
                continue
            start = end = v
        else:
            v = int(g[0])
            # `(2026)` 这种括号里的年份不是集号。br/brsingle 早就在挡了，
            # 但 an（括号纯数字）和 e（EP 号）之前没挡，会把电影标成「第 2026 集」。
            if 1900 <= v <= 2100:
                continue
            end = int(g[1]) if len(g) > 1 and g[1] else v
            if end < v:
                v, end = end, v
            start = v
        span = m.span(1) if kind in ("br", "an", "anr", "brsingle") else (m.start(), m.end())
        break
    if start is not None and end is not None and end < start:
        start, end = end, start
    show = _show_name(t, span)
    return {"season": season, "ep_start": start, "ep_end": end, "show": show}


def _strip_pack_show(show):
    """从「合集/区间包」的剧名里剥掉季集与年份区间的残留。

    `One Piece 1999-2024 S01+S22E0001-E1122 …` 解析出来的剧名是
    `One Piece 1999-2024 S01+`：直接拿去建目录，Jellyfin 里就多出一部
    根本不存在的剧，正片反而找不回来。

    只在**确实剥掉了 S 残留**的前提下才继续处理年份区间，避免误伤
    `1917 2019-2020` 这类正经片名。
    """
    s = (show or "").strip()
    stripped = re.sub(r"(?i)\s*S\d{1,2}\s*\+?\s*$", "", s).strip()
    if stripped != s:
        s = re.sub(r"\s*\d{4}\s*[-~–—]\s*\d{4}\s*$", "", stripped).strip()
    s = re.sub(r"(?i)\s*(合集|全集|完结|batch|complete)\s*$", "", s)
    return re.sub(r"[\s+\-_]+$", "", s).strip()


_TMDB_SEASONS_CACHE = {}


def _tmdb_season_layout(tmdb_id):
    """TMDB 分季结构 → [(季号, 集数)]，用于把绝对集号换算成「季 + 季内集号」。

    长篇连载的发布组常写 `S21E914` 这种**绝对集号**（OPFans 版海贼王就是这样），
    TMDB 却是分季相对编号（S21 和之国篇只有 197 集）。不换算的话 Jellyfin
    找不到 S21E914，条目会落成「未知集」—— 文件进了库，但等于没入库。
    """
    if not tmdb_id:
        return None
    if tmdb_id in _TMDB_SEASONS_CACHE:
        return _TMDB_SEASONS_CACHE[tmdb_id]
    out = None
    d = _tmdb_detail(tmdb_id)
    # ★ _tmdb_detail 失败返回 None，与「TMDB 说这部剧没有季」无法区分。
    #   以前两种都写进进程内缓存且**无 TTL**，一次抖动就让绝对集号换算
    #   永久失效（重启前一直退化成原样返回 S21E914），长篇连载落错季。
    #   网络失败直接返回，不落缓存 —— 同文件的 _TMDB_SEASON_RANGE_CACHE
    #   就是按失败只记短 TTL 写的。
    if d is None:
        return None
    if d:
        seasons = [(int(s.get("season_number") or 0), int(s.get("episode_count") or 0))
                   for s in (d.get("seasons") or [])]
        seasons = [x for x in seasons if x[0] >= 1 and x[1] > 0]
        if seasons:
            out = sorted(seasons)
    _TMDB_SEASONS_CACHE[tmdb_id] = out
    return out


def _abs_to_se(layout, abs_ep):
    """绝对集号 → (季, 季内集号)；超出全剧总集数返回 None。"""
    acc = 0
    for season, count in layout:
        if abs_ep <= acc + count:
            return season, abs_ep - acc
        acc += count
    return None


# 每季的**真实集号区间**：长篇连载从某一季起改用绝对集号编号（TMDB 上
# 海贼王 S20 是 878-891、S21 是 892-1088、S22 是 1089-1155），只靠
# episode_count 无法区分「第 894 集超过 197 集」和「这一季本来就编到 894」。
_TMDB_SEASON_RANGE_CACHE = {}          # (tid, season) -> (ts, (first, last) | None)
_SEASON_RANGE_FAIL_TTL = 300           # 失败只记 5 分钟，网络恢复后能重试


def _tmdb_season_range(tmdb_id, season):
    """某一季的真实集号区间 (首集号, 末集号)；拿不到返回 None。

    首集号 > 1 就是「这季用绝对集号」的可靠标志（S21 从 892 起）。
    """
    if not tmdb_id or not season:
        return None
    try:
        ck = (str(tmdb_id), int(season))
    except (TypeError, ValueError):
        return None
    hit = _TMDB_SEASON_RANGE_CACHE.get(ck)
    if hit:
        ts, val = hit
        if val is not None or time.time() - ts < _SEASON_RANGE_FAIL_TTL:
            return val
    out = None
    # ★ 走 _tmdb_get_json：跟发现页 / 详情页 / 识别共用连接池，省掉每次 TCP+TLS 握手
    d, _err = _tmdb_get_json(
        "tv/%s/season/%d?%s" % (tmdb_id, int(season), _tmdb_qs({})),
        timeout=TMDB_TIMEOUT)
    try:
        eps = [int(e.get("episode_number")) for e in ((d or {}).get("episodes") or [])
               if isinstance(e, dict) and str(e.get("episode_number", "")).isdigit()]
        if eps:
            out = (min(eps), max(eps))
    except Exception:           # noqa: BLE001
        out = None
    _TMDB_SEASON_RANGE_CACHE[ck] = (time.time(), out)
    return out


def _norm_se(tmdb_id, season, ep):
    """把种子里解析出的 (季, 集) 归一成 Jellyfin/TMDB 认得的那套编号。

    同一个库里混着两种编号方式：
      · 季内相对号——绝大多数番剧，S21 就是 1..197；
      · 绝对集号——长篇连载从某季起 TMDB 自己也用累加号（海贼王 S21 = 892..1088），
        发布组跟着写 `S21E914`。
    只看「集号 > 该季集数」会把后者一律当成绝对号换算成 `S21E03`，而 Jellyfin
    这一季根本没有第 3 集（它的集号是 892 起）—— 文件进了库却显示「未知集」，
    简介/时长全空。所以先问该季的真实集号区间：落在区间内就是对的，原样保留；
    真超出才按累加换算。

    换算后还要再看一眼目标季：如果目标季也用绝对集号，集号必须保持绝对号，
    写成季内序号又会扑空。
    """
    try:
        s_i, e_i = int(season), int(ep)
    except (TypeError, ValueError):
        return season, ep
    if not (1 <= s_i <= 100 and 1 <= e_i <= 9999):
        return season, ep
    layout = _tmdb_season_layout(tmdb_id)
    if not layout:
        return s_i, e_i
    counts = dict(layout)
    if e_i <= counts.get(s_i, 0):
        return s_i, e_i                       # 季内集号，本来就对
    rng = _tmdb_season_range(tmdb_id, s_i)
    if not rng:
        # ★ 2026-11-21（长测第 42 轮）：区间取不到时**这轮不改名**，绝不按
        #   「每季集数均分」猜。`_tmdb_season_range()` 要多打一次季详情接口，
        #   429 / 超时 / 没网时拿不到；那时按均分算，海贼王 `S21E894` 会变成
        #   `S15E54` —— 正是这个 bug 当初的形态，只是触发条件从「判据写错」
        #   换成了「接口偶尔不通」。名字丑一点不要紧，改错会让 Jellyfin 认不出集。
        return s_i, e_i
    if rng[0] > 1 and rng[0] <= e_i <= rng[1]:
        return s_i, e_i                       # 这季用绝对集号，原名即正确
    abs_ep = e_i
    mapped = _abs_to_se(layout, abs_ep)
    if not mapped:
        return s_i, e_i                       # 超出全剧总集数：不动，留原名
    t_s, t_e = mapped
    trng = _tmdb_season_range(tmdb_id, t_s)
    if trng and trng[0] > 1:
        t_e = abs_ep                          # 目标季也用绝对号 → 保留绝对集号
    return t_s, t_e


def _per_file_targets(show, vids, files, season_guess, dest_root, tmdb_id=None):
    """多视频条目：每个文件认自己的季集，返回 {源文件绝对路径: 目标绝对路径}。

    区间搜索下载回来的合集包就属于这一类：种子名写着 `S01+S22E0001-E1122`，
    实际只勾选了第 914~1002 集，目录里躺着 38 个各自带 `S21Exxx` 的文件。
    整包套用同一个季集号必然全错（38 个文件会拼成同一个目标名），只能逐文件认。

    认不出单集号的、以及本身就是「E01-E12 合一」的多集文件，一律不进 map，
    由调用方保留原名 —— 名字丑一点，但文件不会丢。
    """
    out = {}
    used = set()
    for p in vids:
        pe = parse_episode(os.path.basename(p))
        a, b = pe.get("ep_start"), pe.get("ep_end")
        s = pe.get("season")
        if s is None:
            s = season_guess
        if a is None or b is None or a != b or s is None:
            continue
        try:
            s_i, e_i = int(s), int(a)
        except (TypeError, ValueError):
            continue
        # ★ 0 也是合法季号（Season 00 = 特别篇 / OVA / SP）。
        #   以前用 `pe.get("season") or season_guess` 把 0 当假值，再加 `1 <= s_i` 拒收，
        #   导致 S00E01 全部漏过逐集命名并保留原始子目录（如 `斗破苍穹S00/`）。
        if not (0 <= s_i <= 100 and 1 <= e_i <= 9999):
            continue
        # 季/集归一：仅正片季（s_i >= 1）做绝对集号换算，Season 00 特别篇原样保留。
        if s_i >= 1:
            s_i, e_i = _norm_se(tmdb_id, s_i, e_i)
        name = f"{show} S{s_i:02d}E{e_i:02d}{os.path.splitext(p)[1]}"
        dst = os.path.join(dest_root, f"Season {s_i:02d}", name)
        if dst.lower() in used:
            continue                     # 同一目标出现两次 → 这个保留原名，别再抢
        used.add(dst.lower())
        out[p] = dst

    # 字幕/音轨：stem 与某个视频完全相同的，跟着它改名 + 同一个季目录。
    # 否则视频进了 `Season 21/`、字幕还留在 `[海贼王ONE PIECE][season 21]/`，
    # Jellyfin 认不上这份外挂字幕。
    stem_map = {os.path.splitext(os.path.basename(src))[0].lower(): d for src, d in out.items()}
    for p in files:
        if p in out:
            continue
        key = os.path.splitext(os.path.basename(p))[0].lower()
        vid_dst = stem_map.get(key)
        if not vid_dst:
            continue
        dst = os.path.splitext(vid_dst)[0] + os.path.splitext(p)[1]
        if dst.lower() in used:
            continue
        used.add(dst.lower())
        out[p] = dst
    return out


_lock = threading.RLock()

# ---------------------------------------------------------------- 9P I/O 闸门（C1）
# 这块盘（Docker Desktop 9P）单次 stat ≈ 3.4ms、os.remove ≈ 50ms，任何「全盘扫描」
# 都要几万个系统调用。以前回收统计 / 坏文件清单 / 幽灵扫描 / 冷扫描各起线程，
# 撞在一起时用户点删除要排队几十秒（前端于是显示「连不上服务」）。
#
# 规矩：
#   · 同一时刻只允许 **一个** 全盘扫描（`_IO_SCAN_LOCK`）；
#   · 用户动作（删除/移动/整理/还原）只记账、不排队——扫描看到有人在动手就让路；
#   · 用户动作绝不等待闸门，所以这里没有反向加锁，不会死锁。
_IO_MU = threading.Lock()
_IO_SCAN_LOCK = threading.Lock()
_IO_STATE = {"users": 0, "user": "", "scan": "", "since": 0.0, "skipped": 0}
_IO_TLS = threading.local()


def io_user(name):
    """用户动作标记（上下文管理器）：扫描看到它就让路。只记账，不阻塞。"""
    return _IoUser(name)


class _IoUser(object):
    def __init__(self, name):
        self.name = name or "用户动作"

    def __enter__(self):
        with _IO_MU:
            _IO_STATE["users"] += 1
            _IO_STATE["user"] = self.name
        return self

    def __exit__(self, *exc):
        with _IO_MU:
            _IO_STATE["users"] = max(0, _IO_STATE["users"] - 1)
            if not _IO_STATE["users"]:
                _IO_STATE["user"] = ""
        return False


def io_scan(name, wait_sec=0.0):
    """全盘扫描名额（上下文管理器）：同一时刻只允许一个，用户动作优先。

    用法：
        with io_scan("回收统计", 0.2) as got:
            if not got:
                return None      # 盘忙 / 有人在动手：本轮不算，交给预算与重试
    """
    return _IoScan(name, wait_sec)


class _IoScan(object):
    def __init__(self, name, wait_sec=0.0):
        self.name = name or "全盘扫描"
        self.wait = max(0.0, float(wait_sec or 0.0))
        self.ok = False

    def __enter__(self):
        depth = getattr(_IO_TLS, "depth", 0)
        if depth:                      # 同一线程已经在扫：不再排队（防自锁）
            _IO_TLS.depth = depth + 1
            self.ok = True
            return True
        deadline = time.time() + self.wait
        while True:
            if not _IO_STATE["users"] and _IO_SCAN_LOCK.acquire(False):
                break
            if time.time() >= deadline:
                with _IO_MU:
                    _IO_STATE["skipped"] += 1
                self.ok = False
                return False
            time.sleep(0.02)
        _IO_TLS.depth = 1
        with _IO_MU:
            _IO_STATE["scan"] = self.name
            _IO_STATE["since"] = time.time()
        self.ok = True
        return True

    def __exit__(self, *exc):
        if not self.ok:            # 没拿到名额：什么都没占，别去减计数
            return False
        depth = max(0, getattr(_IO_TLS, "depth", 1) - 1)
        _IO_TLS.depth = depth
        if not depth:
            with _IO_MU:
                _IO_STATE["scan"] = ""
                _IO_STATE["since"] = 0.0
            try:
                _IO_SCAN_LOCK.release()
            except RuntimeError:
                pass
        return False


def io_busy():
    """给界面用的盘忙快照（C3）：现在在扫什么、扫了多久、用户动作是否在进行。"""
    with _IO_MU:
        scan, since, user = _IO_STATE["scan"], _IO_STATE["since"], _IO_STATE["user"]
        busy = _IO_STATE["users"] > 0 or bool(scan)
        return {
            "busy": busy,
            "scan": scan,
            "user": user,
            "elapsed": round(time.time() - since, 1) if since else 0.0,
            "users": _IO_STATE["users"],
            "skipped": _IO_STATE["skipped"],
        }
_io_lock = threading.Lock()     # 串行化状态文件写入（多线程 + Windows 文件锁）
# ignored：早期「仅删除记录」功能留下的历史名单（现删除已统一三处全清，不再新增写入），
# 保留仅为兼容 organized.json 旧数据，防止旧文件被重新扫回来入库
_state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}

# ---------------------------------------------------------------- 读快照
#
# ★ 为什么要有这层：`_lock` 同时被「写操作」和「读接口」用。
#   写操作（scan_once / reidentify / delete_entries）在持锁期间要读盘、打 TMDB、
#   建硬链接，H:/I: 又是 USB 盘，一次可能就是 1~3 秒；所有读接口
#   （/api/jobs 每 3 秒、/api/library、/api/organized、/api/eps 每 2.5 秒）
#   也要这把锁，于是跟着卡。容器内实测：/api/ping 恒 1ms，
#   /api/jobs 却出现 2784ms、/api/organized 2324ms（2026-11-09）。
#
#   现在读接口只读 `_SNAP`（写操作收尾时换上去的一份浅拷贝），**永不等待写操作**；
#   写操作之间仍然由 `_lock` 串行 —— 并发语义一点没变，只是读者不再排队。
#
# ★ 一致性取舍：读接口最多看到「某个写操作完成前」的版本，几百毫秒到几秒的陈旧。
#   本系统所有界面本来就是轮询，且写操作结束必走 _save_state → _snap_refresh，
#   所以在「操作完成后立即刷新」的路径上永远是新数据（有测试锁住，见
#   tests/test_lock_scope.py）。
_SNAP = {"organized": {}, "ignored": frozenset()}


def _clean_files(rec):
    """把一条记录的 `files` 规整成「只含带 str `to` 的 dict」，原地改并返回。

    ★ 2026-11-21（第 77 轮）：`organized.json` 是长期累积的状态文件、跨过好几个
      版本（`files` 从名字列表变成 dict 列表，又加了 `dropped`/`state`/`dest`）。
      只要里面混进**一条**畸形记录（`files` 里有 None/字符串、`to` 是数字或列表、
      或 `files` 本身就是 None），`dead_entries()` / `missing_files()` /
      `reconcile_plan()` 会一起抛 `AttributeError: 'NoneType' object has no attribute
      'get'` —— 对账、找漏、回收三张卡同时空白，而真正该清理的东西一个都看不见。

      这里在放进快照前统一规整：判不准的条目一律**丢掉**（不猜、不修），
      留下的每条都保证 `to` 是非空字符串。下一次 `_save_state()` 会顺手落成干净形状。
    """
    files = rec.get("files")
    if not isinstance(files, list):
        rec["files"] = []
        return rec["files"]
    out = []
    for f in files:
        if not isinstance(f, dict):
            continue
        to = f.get("to")
        if not isinstance(to, str) or not to:
            continue
        out.append(f)
    if len(out) != len(files):
        rec["files"] = out
    return rec["files"]


# 记录里「下游都当数字/字符串用」的字段。脏一脏就整片崩，所以放进快照前统一收口。
_REC_NUM = ("ts", "reid_next", "file_count", "size", "bytes")
_REC_STR = ("src", "target", "dest", "category", "kind", "naming", "hash", "title")
_REC_LIST = ("dropped", "files")


def _clean_rec(rec):
    """把一条记录规整成「下游可以放心用」的形状（就地改）。

    ★ 2026-11-21（第 79 轮）：第 77 轮只清了 `files`，第 78 轮发现标量也脏。这一轮把
      「读记录」的入口排成表（get_entry / snapshot / missing_files / dead_entries /
      stale_now / eps_payload / library_payload / reconcile_plan / reconcile_items /
      reclaim_preview），用一份「所有字段都错类型」的记录一次打完，结果是**七个入口一起
      崩**，而且全都是同一个原因：`now - rec["ts"]` 里 `ts` 是字符串。

      这里按「下游怎么用」分类收口：
        · 数字字段（ts/reid_next/file_count/size/bytes）→ float/int，坏值归一；
        · 字符串字段（src/target/dest/category/kind/naming/hash/title）→ str；
        · 列表字段（dropped/files）→ list，元素能用的留下；
        · meta/poster → dict。
      判不准的一律**归零/清空**，不猜原意 —— 下游拿到的是「没有这个值」而不是一个
      看起来像值的字符串。
    """
    rec["files"] = _clean_files(rec)
    for k in _REC_NUM:
        if k in rec:
            v = rec.get(k)
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                try:
                    rec[k] = float(str(v)) if str(v).strip() else 0
                except (TypeError, ValueError):
                    rec[k] = 0
    for k in _REC_STR:
        if k in rec and not isinstance(rec.get(k), str):
            rec[k] = ""
    for k in ("meta", "poster"):
        if k in rec and not isinstance(rec.get(k), dict):
            rec[k] = {}
    # ★ 2026-11-21（第 80 轮）：`ok` 也是「下游按真假用」的字段，而且有两处写法很挑：
    #   `if not rec.get("ok")`（"false" 这种字符串是**真**，会被当成入库成功）、
    #   `rec.get("ok") is False`（"false" 不是 False，判断直接失效）。
    #   所以非 bool 时按「看起来像不像否定」来解释，其余一律当真。
    if "ok" in rec and not isinstance(rec.get("ok"), bool):
        _ov = rec.get("ok")
        rec["ok"] = str(_ov).strip().lower() not in ("false", "no", "0", "", "none", "null")
    # `cat` / `jf_seen` 只做展示与「有没有推送过」用，非字符串一律清空。
    for k in ("cat", "jf_seen"):
        if k in rec and not isinstance(rec.get(k), str):
            rec[k] = ""
    # `files[].state` 会被 `_topup_entry`（state == "conflict" 跳过）与 relayout
    # （state == "kept" 不删）读到；非字符串会让这两处判断落到「不是 conflict」，
    # 也就是把一个建链失败的条目当成正常文件。这里统一成字符串，认不出当 "ok"。
    for _f in rec["files"]:
        if not isinstance(_f.get("state"), str):
            _f["state"] = "ok"
    _d = rec.get("dropped")
    if "dropped" in rec and not isinstance(_d, (list, tuple, set)):
        rec["dropped"] = []
    elif isinstance(_d, (list, tuple, set)):
        rec["dropped"] = [str(x) for x in _d if isinstance(x, (str, int, float))]
    return rec


def _snap_refresh():
    """把内存状态复制一份给读接口用。**必须在持 `_lock` 的写操作里调用**。"""
    for _rec in _state["organized"].values():
        if isinstance(_rec, dict):
            _clean_rec(_rec)
    _SNAP["organized"] = dict(_state["organized"])
    _SNAP["ignored"] = frozenset(_state["ignored"])
    _SNAP["ver"] = int(_SNAP.get("ver") or 0) + 1
    _SNAP.pop("owners", None)


def _to_owners():
    """`to`（库内绝对路径）→ 跟踪它的记录 key 集合。随快照版本失效。

    ★ 2026-11-21（第 81 轮）：两条记录跟踪同一个库内文件时（历史事故留下的形状），
      从 A 的视角删这一集会把文件删掉，B 那条记录随即变成「文件都没了」→
      三向删除把 **B 的下载源和种子一起清掉**。删之前必须先问一句「还有人要它吗」。
    """
    cache = _SNAP.get("owners")
    ver = _SNAP.get("ver")
    if cache is not None and cache.get("ver") == ver:
        return cache["map"]
    m = {}
    for k, r in (_SNAP.get("organized") or {}).items():
        if not isinstance(r, dict):
            continue
        for f in (r.get("files") or []):
            if isinstance(f, dict):
                t = f.get("to")
                if isinstance(t, str) and t:
                    m.setdefault(os.path.normpath(t), set()).add(k)
    _SNAP["owners"] = {"ver": ver, "map": m}
    return m


def _shared_to(to, key):
    """这个库内文件是不是还有**别的**记录在跟踪。（True → 不许删文件）"""
    if not isinstance(to, str) or not to:
        return False
    others = _to_owners().get(os.path.normpath(to)) or set()
    return bool(others - {key})


# Jellyfin 刷新被节流时置 True，由主循环在节流窗口放开后补发，
# 否则「入库了但 Jellyfin 永不刷新」——旧逻辑只靠 added 非空触发，漏了就再没机会。
_jf_pending = {"flag": False}
_started = False

# 用户在详情卡确认过的元数据：name_hint(归一化) → {title,year,tmdb_id,season,episode,kind}
# 入库时按它建目录 + 写 nfo，让 Jellyfin 直接显示正确片名和海报。
_pending_meta = {}


def _norm_key(s):
    return re.sub(r"[^0-9a-zA-Z\u3400-\u9fff\uf900-\ufaff]+", "", (s or "").lower())


def _load_meta():
    global _pending_meta
    try:
        with open(META_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            # 值必须是 dict：形状不对的条目在入库时 .get() 会炸，宁可当没有
            _pending_meta = {k: v for k, v in data.items() if isinstance(v, dict)}
    except (OSError, ValueError):
        _pending_meta = {}


def _save_meta():
    with _io_lock:
        _atomic_json(META_FILE, _pending_meta)


META_MAX = 200


def set_pending_meta(name_hint, meta):
    """server.py 在用户确认片名后调用，记录待入库的元数据。

    ★ 条目数有上限（`META_MAX`）：确认过片名的条目如果一直没入库成功（用户删了下载、
      改了名字），这些键没有任何东西会来消费。第 42 轮起「成功才消费」意味着失败
      路径会留着它们，所以必须有个上限兜底，否则文件只增不减。
      按插入顺序丢最旧的（dict 保序，够用；不引入时间戳是为了不把额外字段写进
      organized.json 的 meta 里）。
    """
    global _pending_meta
    with _lock:
        _pending_meta[_norm_key(name_hint)] = meta
        while len(_pending_meta) > META_MAX:
            _pending_meta.pop(next(iter(_pending_meta)), None)
        _save_meta()


# 发布名「尾巴」里会出现的token。前缀匹配只在多出来的那一段**确实是这种尾巴**时
# 才认，否则宁可不命中 —— 见 _lookup_meta 的说明。
_RELEASE_TAIL = (
    # 分辨率 / 片源
    "2160p", "1080p", "720p", "480p", "4k", "8k", "uhd", "hd", "sd",
    "bluray", "blu", "webrip", "webdl", "web", "hdtv", "bdrip", "brrip",
    "dvdrip", "hdrip", "remux", "repack", "proper", "complete",
    # 编码 / 位深 / HDR
    "x264", "x265", "h264", "h265", "hevc", "avc", "av1", "10bit", "8bit",
    "hdr", "dovi", "dolby", "sdr",
    # 音频
    "aac", "ac3", "eac3", "dts", "flac", "truehd", "atmos", "ddp", "dd51",
    "dd71", "opus", "mp3", "dualaudio",
    # 语言 / 字幕
    "chs", "cht", "gb", "big5", "jpn", "eng", "简", "繁", "中字", "双语",
    "国语", "粤语", "内嵌", "外挂", "简繁",
)


def _is_release_tail(extra):
    """多出来的那一段像不像「发布组/画质/语言」尾巴，而不是另一个片名。

    ★ 为什么需要这一层：`onepiece1999` 是所有 `onepiece1999s22e1156...`、
      `onepiece19992024s01s22...` 的前缀，旧代码直接 startswith 就命中，
      于是「海贼王」的元数据会被塞给任意一集，海报/片名全串。实测生产
      pending_meta 13 条里有 3 条这样的互撞。
      判据只看「有没有画质/编码/语言这类标志词」，命中才认 —— 也就是说
      错误方向偏向「不命中」（退回原名，片子照样入库、Jellyfin 照样能看），
      而不是「命中错的」（显示成另一部片）。
    """
    e = extra.strip()
    if not e:
        return False
    if e.isdigit():                    # 年份 / 纯集号，比如 onepiece → onepiece1999
        return len(e) >= 4
    return any(t in e for t in _RELEASE_TAIL)


def _lookup_meta(name):
    """按条目名匹配已确认的元数据。

    返回 (meta, matched_key) —— matched_key 是真正命中的 key，供调用方精确消费，
    避免前缀匹配命中时 pop 错 key 导致元数据残留。

    匹配顺序：完全相等 → 前后缀兜底（多出的那一段必须像发布尾巴）。
    兜底有多个候选时取「多出来最少」的那个（最像同一个条目）。
    """
    key = _norm_key(name)
    meta = _pending_meta.get(key)
    if meta:
        # 返回副本：调用方（入库 / 详情卡）会往 meta 里塞东西，别让它改到缓存的头上
        return dict(meta), key
    best = None                        # (多出来的长度, 候选 key)
    for k in list(_pending_meta.keys()):
        if len(k) < 4:
            continue
        if k.startswith(key):
            extra = k[len(key):]
        elif key.startswith(k):
            extra = key[len(k):]
        else:
            continue
        if not _is_release_tail(extra):
            continue
        cand = (len(extra), k)
        if best is None or cand < best:
            best = cand
    if best is not None:
        k = best[1]
        print(f"[organizer] 元数据按发布尾巴匹配：{name[:40]!r} → {k[:40]!r}"
              f"（多出 {best[0]} 字符）")
        return dict(_pending_meta[k]), k
    return None, key


# ---------------------------------------------------------------- 基础工具
def _restore_from_backup():
    """挑最近一份能解析的 `organized.json.bak-YYYYmmdd-HHMMSS` 快照。

    只在主文件**读不出来**时才用（见 _load_state）。人工命名的里程碑备份
    （`.bak-premigrate`）不参与：它们没有时间戳，顺序无从判断。
    """
    stem = os.path.basename(STATE_FILE)
    root = os.path.dirname(STATE_FILE) or "."
    try:
        cands = [f for f in os.listdir(root) if _bak_stamp(stem, f)]
    except OSError:
        return None
    cands.sort(key=lambda f: _bak_stamp(stem, f), reverse=True)
    for f in cands:
        try:
            with open(os.path.join(root, f), "r", encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(d, dict):
            print(f"[organizer] 已从快照恢复状态：{f}")
            return d
    return None


def _load_state():
    global _state
    bad = ""
    data = None
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            bad = "顶层不是对象（%s）" % type(data).__name__
            data = None
    except FileNotFoundError:
        data = None
    except (OSError, ValueError) as exc:
        bad = "%s: %s" % (type(exc).__name__, exc)
        data = None
    if bad:
        # ★ 以前这里是静默 `pass`（当空库继续跑）：下一次 _save_state 就会把
        #   空库原子地盖上唯一那份文件 —— 记录不是「丢在读取失败」，是被自己
        #   覆盖掉的，而磁盘上明明还躺着 7 份快照。现在大声报出来并自动顶一份。
        print(f"[organizer] 状态文件读不出来（{bad}）：{STATE_FILE}")
        data = _restore_from_backup()
        if isinstance(data, dict):
            _STATE_UNSAFE.update({"unsafe": False, "error": "", "at": 0.0,
                                  "backup": "snapshot", "path": STATE_FILE})
        else:
            # 连快照都读不出来：内存只能是空库，此刻**写盘就是灾难**。
            _STATE_UNSAFE.update({"unsafe": True, "error": bad,
                                  "at": time.time(), "backup": "",
                                  "path": STATE_FILE})
            print(f"[organizer] ⛔ 状态文件与快照都读不出来（{bad}）——"
                  f" 已进入只读保护：本次进程不会写 organized.json，"
                  f"删除/移动/入库都会被拒绝。请先修盘（chkdsk / 查 SMART），"
                  f"修好后重启服务即可恢复。")
    if isinstance(data, dict):
        # ★ 字段类型也要验：这个文件可能被手工改过、被别的脚本写过，或断电写残。
        #   `"organized": [1,2]` 这种「JSON 合法但形状不对」的值，会在
        #   _snap_refresh 的 dict(...) 或后面的 .get() 上炸，而且是在启动时炸 ——
        #   整个服务起不来。宁可丢字段，也要起来。
        org = data.get("organized")
        if not isinstance(org, dict):
            if org:
                print(f"[organizer] organized 字段形状不对（{type(org).__name__}），按空库处理")
            org = {}
        _state["organized"] = org
        try:
            _state["jf_ts"] = float(data.get("jf_ts") or 0)
        except (TypeError, ValueError):
            _state["jf_ts"] = 0
        ign = data.get("ignored") or []
        if not isinstance(ign, (list, tuple, set)):
            ign = []
        _state["ignored"] = {x for x in ign if isinstance(x, str)}
        # 坏文件登记表：形状不对就当空表（它只是提示，丢了不影响入库）
        bf = data.get("bad_files")
        if not isinstance(bf, dict):
            if bf:
                print(f"[organizer] bad_files 字段形状不对（{type(bf).__name__}），按空表处理")
            bf = {}
        _state["bad_files"] = {str(k): v for k, v in bf.items() if isinstance(v, dict)}
    # 启动时先把读快照建好，否则进程刚起来那几十毫秒里读接口看到的是空库
    _snap_refresh()


# 最近一次「写状态失败」（磁盘满 / 权限 / 9p 掉线）。界面靠它把「这次改动没存下来」说出来 ——
# 不记录的话，用户看到的是「分类建好了」，重启之后发现没了。
_SAVE_FAIL = {"at": 0.0, "file": "", "error": ""}

# ---------------------------------------------------------------- 状态文件安全闸门
# ★ 为什么需要它（2026-11-26 H: 盘故障现场）：盘坏的时候 `organized.json` 可能
#   「存在但读不出来」（NTFS 1392 / EIO）。`_load_state` 读失败会退到快照；如果
#   连快照也读不出来（同一块坏盘，全都在上面），内存里就是空库。
#   这时候只要有任何一次 `_save_state()`（扫描、入库、删除都会触发），空库就会
#   原子地盖上那份**本来还能救**的原文件 —— 5330 个文件条目瞬间变成 0。
#   所以：读失败且没恢复到快照 = 进入「不安全」状态，**一律不写盘**，
#   并且把写操作挡在路由层；等盘修好、人工确认后再清这个标志。
_STATE_UNSAFE = {"unsafe": False, "error": "", "at": 0.0, "backup": "",
                 "path": ""}


def state_health():
    """状态文件当前是否可安全写入（给界面/接口/闸门用）。"""
    d = dict(_STATE_UNSAFE)
    d["path"] = STATE_FILE
    return d


def state_unsafe():
    return bool(_STATE_UNSAFE.get("unsafe"))


def clear_state_unsafe():
    """人工确认盘已修好后调用（只清标志，不动数据）。"""
    _STATE_UNSAFE.update({"unsafe": False, "error": "", "at": 0.0})
    return True
SAVE_FAIL_WINDOW = 120.0     # 多久之内算「现在还在出问题」


def migrate_roots(old_root, new_root, dry=True):
    """把台账里所有「以 old_root 开头」的路径改写成 new_root（盘根迁移）。

    为什么需要它（第 50 轮把 F-108 止血之后留下的洞）：盘根一改（USB 盘从 E: 变 F:、
    `D1_ROOT` 从 `H:/lib` 改成 `H:/media`），老记录里的绝对路径就不属于任何盘根了。
    止血的做法是「判不出 → 一律不删」，代价是那批记录**哪块盘都不算**：不进库卡片、
    不进对账、只在「找漏 → 库里没记录」里露面，得一条条手工处理。

    这个函数把「新盘根 = 旧盘根搬过去」这件事一次做完：`organized` 的键（下载目录）、
    每条记录的 `target`/`dest`、`files[].to`，以及 `bad_files` 的路径，凡是落在旧盘根
    下的，统一换成新前缀。库内文件本来就在新位置上，改完立刻自洽。

    几条硬约束：
      - `dry=True` 只算不改（返回会改多少条/多少处，以及前 5 个样例）；
      - 新盘根必须是**已配置的盘根**（`path_disk_strict` 认得出来），否则迁完还是
        「不属于任何盘根」，白干；
      - 旧盘根下**不存在**也没关系（盘已经拔了照样能迁台账），但不许 old==new；
      - 只改路径字符串，不动 `dropped`（那是名字）、不动 `src`（也是名字）。
    """
    def _norm(root):
        r = os.path.normpath(_norm_sep(str(root or ""))).rstrip("/")
        return r

    # ★ 先看原文：`os.path.normpath("")` 会返回 "."，空值会被当成「当前目录」
    #   静默通过校验（第 51 轮测试抓到）。"." 与 "/" 也一律拒 —— 那等于「整盘迁移」。
    if not str(old_root or "").strip() or not str(new_root or "").strip():
        return {"ok": False, "error": "旧盘根和新盘根都要填"}
    old, new = _norm(old_root), _norm(new_root)
    if old in (".", "/", "\\") or new in (".", "/", "\\"):
        return {"ok": False, "error": "盘根不能是 . 或 /（那等于整盘迁移，太危险）"}
    if os.path.normcase(old) == os.path.normcase(new):
        return {"ok": False, "error": "新旧盘根是同一个路径，不用迁"}
    nd = path_disk_strict(new)
    if nd is None:
        return {"ok": False,
                "error": "新盘根不在任何已配置的盘根里（先改 .env 的 D1_ROOT/D2_ROOT "
                         "并重建 finder，再来迁）"}
    old_c, new_sep = os.path.normcase(old), _norm_sep(new)

    def swap(p):
        """返回新路径；不在旧盘根下就返回 None。"""
        if not isinstance(p, str) or not p.strip():
            return None
        q = os.path.normpath(_norm_sep(p))
        qc = os.path.normcase(q)
        if qc == old_c:
            return new_sep
        if qc.startswith(old_c + os.sep) or qc.startswith(old_c + "/"):
            tail = q[len(old):].lstrip("\\/")
            # ★ 拼完要 normpath：`new_sep` 是正斜杠风格、`tail` 来自记录（反斜杠），
            #   不归一就会写出 `C:/x/new\downloads\...` 这种混合分隔符的键 ——
            #   和 `os.path.join` 拼出来的键比不相等，台账里就出现「同一条记录两个名字」。
            return os.path.normpath(os.path.join(new_sep, tail))
        return None

    recs, paths = 0, 0
    samples = []
    new_org = {}
    for key, rec in _org_items():
        nk = swap(key)
        if not isinstance(rec, dict):
            new_org[nk or key] = rec
            continue
        changed = nk is not None
        paths += 1 if changed else 0
        r2 = dict(rec)
        for fld in ("target", "dest"):
            v = swap(rec.get(fld))
            if v is not None:
                r2[fld] = v
                changed = True
                paths += 1
        files = []
        for f in (rec.get("files") or []):
            if not isinstance(f, dict):
                files.append(f)
                continue
            f2 = dict(f)
            v = swap(f.get("to"))
            if v is not None:
                f2["to"] = v
                changed = True
                paths += 1
            files.append(f2)
        r2["files"] = files
        if changed:
            recs += 1
            if len(samples) < 5:
                samples.append({"key": key, "new_key": nk or key,
                                "target": r2.get("target") or ""})
        new_org[nk or key] = r2

    bad_new, bad_hits = {}, 0
    for bp, bv in (_state.get("bad_files") or {}).items():
        nb = swap(bp)
        if nb is not None:
            bad_hits += 1
        bad_new[nb or bp] = bv

    out = {"ok": True, "dry": bool(dry), "old": old, "new": new, "disk": nd.get("id"),
           "records": recs, "paths": paths + bad_hits, "bad_files": bad_hits,
           "samples": samples,
           "qb_hint": "qB 里这些种子仍指向旧目录；迁完用「重下 / 换下载目录」或 qB 的 "
                      "Set location 把它们指到新位置（finder 不替 qB 改保存路径）"}
    if dry or (not recs and not bad_hits):
        return out
    with _lock:
        _state["organized"] = new_org
        _state["bad_files"] = bad_new
        _snap_refresh()
    saved = _save_state()
    out["saved"] = bool(saved)
    print(f"[organizer] 盘根迁移 {old} → {new}：{recs} 条记录、{paths + bad_hits} 处路径"
          f"{'' if saved else '（落盘失败！）'}", flush=True)
    return out


def save_health():
    """落盘健康快照：`ok=False` 表示最近 SAVE_FAIL_WINDOW 秒内写过失败。"""
    at = float(_SAVE_FAIL.get("at") or 0.0)
    age = max(0.0, time.time() - at) if at else 0.0
    ok = (not at) or age > SAVE_FAIL_WINDOW
    return {"ok": ok, "at": round(at, 3), "age": round(age, 1),
            "file": _SAVE_FAIL.get("file") or "",
            "error": _SAVE_FAIL.get("error") or ""}


def _save_ready(op):
    """破坏性操作动手前的落盘体检。

    ★ 为什么要这一步（2026-11-21，第 43 轮实测）：`ep_prune` 先删库内链接、
      再 `_save_state()` 落盘。盘满/权限/挂载异常时落盘**静默失败**，函数照样
      返回 ok=True —— 磁盘台账还是「2 个文件都在」，而盘上已经一个不剩。
      重启后读回来一看：target 全没了 → `_detect_stale` 判 gone → 三向删除把
      下载源和 qB 种子一起清掉。用户什么都没做，种子自己消失了。

    所以：动手前先试着把**当前**状态落一次盘（内容不变，纯体检）。写不进去
    就直接拒绝，比「改了但没记住」安全得多。
    """
    if _save_state():
        return True, ""
    h = save_health()
    return False, (f"台账写不进去（{h.get('error') or '未知原因'}，{h.get('file') or ''}）——"
                   f"{op}这会改盘上的文件，而台账没记住的话，重启后会被当成「你删了」"
                   f"而把源文件和种子清掉。先看盘空间 / 挂载 / 权限，恢复后再操作")


def _save_after(out, what="这次改动"):
    """破坏性操作做完之后的收尾：把落盘结果如实写进返回值。

    返回 False 时不改 `out["ok"]`（盘上确实动了，说「失败」也不对），
    而是补 `saved=False` 和一句警告，由界面提示「重启后状态可能不一致」。
    """
    ok = _save_state()
    out["saved"] = bool(ok)
    if not ok:
        h = save_health()
        out["save_error"] = (f"{what}已经改到盘上了，但台账没写进去"
                             f"（{h.get('error') or '未知原因'}）——重启后状态会不一致，"
                             f"先看盘空间 / 挂载 / 权限")
    return ok


def _atomic_json(path, obj):
    """原子写 JSON。Windows 上 os.replace 会因杀软/索引器瞬时占用而失败，
    单次失败就静默丢状态（记录莫名消失就是这么来的），所以重试几次并报错。

    ★ 编码要兜一层：容器里 qB 的文件名不是 UTF-8 时，Python 用 surrogateescape
      还原（U+DC80 这类孤立代理对）。这种字符串能进 dict，却**没法编码成 UTF-8**，
      `fh.write()` 直接抛 UnicodeEncodeError —— 而下面只捕 OSError，异常会一路
      冲出调用方，一次落盘失败就是条目静默丢失。退回 ensure_ascii=True
      （JSON 用反斜杠 u 转义写代理对），json.load 能把原串一字不差读回来。
    """
    text = json.dumps(obj, ensure_ascii=False, indent=1)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        text = json.dumps(obj, ensure_ascii=True, indent=1)
    want = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
    last = None
    for i in range(6):
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
                fh.flush()
                # ★ fsync：USB 桥/9P 上「写完就断电」会让文件长度对、内容空
                #   （2026-11-26 那次 `resources.db` / `organized.json` 全没就是这类）。
                #   flush 只到内核，fsync 才要求设备落盘。
                if STATE_FSYNC:
                    try:
                        os.fsync(fh.fileno())
                    except OSError:
                        pass
            # ★ 读回校验：先把刚写的临时文件读回来比 sha256，**对不上就不替换**，
            #   旧文件原样留着。这一条挡住的是「写进去的数据被静默改坏」，
            #   与我们这次事故里实测到的失败模式（同一份字节写 F: 好、写 I: 坏）一致。
            if STATE_VERIFY_WRITE:
                got = _sha256_file(tmp)
                if got != want:
                    _SAVE_STATS["verify_bad"] += 1
                    raise OSError("读回校验不符（写进去的数据被改坏）"
                                  f" want={want[:12]} got={(got or '')[:12]}")
            os.replace(tmp, path)
            _write_state_sha(path, want)
            _SAVE_STATS["ok"] += 1
            return True
        except OSError as exc:
            last = exc
            time.sleep(0.05 * (i + 1))
    print(f"[organizer] 状态写入失败 {os.path.basename(path)}: "
          f"{type(last).__name__}: {last}")
    _SAVE_STATS["fail"] += 1
    _SAVE_FAIL["at"] = time.time()
    _SAVE_FAIL["file"] = os.path.basename(path)
    _SAVE_FAIL["error"] = f"{type(last).__name__}: {last}"
    return False


def _sha256_file(path):
    """文件的 sha256；读不出来返回空串（调用方自己判）。"""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            while True:
                b = fh.read(1 << 20)
                if not b:
                    break
                h.update(b)
        return h.hexdigest()
    except OSError:
        return ""


def _write_state_sha(path, digest):
    """在主文件旁边记一份 sha256（`organized.json.sha256`）。

    用途只有一个：**事后判断这份文件有没有被改坏**。`doctor` 拿它对账，
    `state_restore` 装回去之后也能验一遍；没有它就只能「能不能解析」，
    而解析成功但内容被改过（少几条记录）是看不出来的。
    """
    try:
        tmp = path + ".sha256.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(digest + "  " + os.path.basename(path) + "\n")
        os.replace(tmp, path + ".sha256")
    except OSError:
        pass          # sidecar 只是锦上添花，写不上不能影响主流程


def state_sha_status(path):
    """给 doctor 用：`{ok, want, got, why}`。

    - 主文件不存在 → `ok=None`（没这个文件，不是「坏了」）；
    - 没有 sidecar → `ok=None, why="没有校验文件"`（旧库/刚手工同步过）；
    - 有 sidecar 且对不上 → `ok=False`（**这是真故障**：文件被改坏了）。
    """
    if not os.path.exists(path):
        return {"ok": None, "want": "", "got": "", "why": "文件不存在"}
    side = path + ".sha256"
    try:
        want = open(side, "r", encoding="utf-8").read().split()[0].strip()
    except (OSError, IndexError):
        return {"ok": None, "want": "", "got": "", "why": "没有校验文件"}
    got = _sha256_file(path)
    if not got:
        return {"ok": False, "want": want, "got": "", "why": "主文件读不出来"}
    if got != want:
        return {"ok": False, "want": want, "got": got,
                "why": "内容与校验文件不符（被改坏了）"}
    return {"ok": True, "want": want, "got": got, "why": ""}


# 状态快照：organize.json 是全项目**唯一不可重建**的文件，必须自动留版本。
#
# ★ 为什么不能只靠 `_atomic_json`：它保证「写坏不会覆盖旧的」，但保证不了
#   「昨天还是好的、今天被逻辑 bug 写成了错的」——`_load_state` 读失败是静默
#   `pass`（当空库处理），而一次错误的 `_save_state` 会把错的内容原子地盖上
#   唯一那份。这时候没有任何东西能回滚。
#
# ★ 丢了会怎样（实测推演，不是删库）：媒体库里的硬链接还在，Jellyfin 照常能看；
#   但 finder 不知道「哪些文件属于同一个条目、对应哪个种子」→ downloads 里的
#   源目录被当成新条目重新入库 → 与已有 target 全部撞 conflict → 三向删除同步
#   也不知道该跟踪什么。数据不丢，但整理功能瘫掉，只能人工一条条收拾。
#
# 节流 6 小时、保留最近 7 份（约 10MB）。`STATE_BACKUP_KEEP=0` 可关。
# 落盘加固开关（B4c，2026-11-27）：
#   STATE_FSYNC=0        关掉 fsync（不推荐：USB 桥写完断电会留空文件）
#   STATE_VERIFY_WRITE=0 关掉「读回校验」（写完后把临时文件读回来比 sha256）
STATE_FSYNC = (os.environ.get("STATE_FSYNC") or "1").strip().lower() not in ("0", "false", "no", "off")
STATE_VERIFY_WRITE = (os.environ.get("STATE_VERIFY_WRITE") or "1").strip().lower() not in ("0", "false", "no", "off")
_SAVE_STATS = {"ok": 0, "fail": 0, "verify_bad": 0}


def save_stats():
    """给 doctor / 接口用的落盘计数（ok / fail / 读回校验不符）。"""
    return dict(_SAVE_STATS)


STATE_BACKUP_KEEP = int(os.environ.get("STATE_BACKUP_KEEP", "7") or 7)
STATE_BACKUP_GAP = float(os.environ.get("STATE_BACKUP_GAP", "21600") or 21600)
_backup_ts = {"at": 0.0}


def _bak_stamp(stem, name):
    """从 `organized.json.bak-20261108-034953` 里解析出时间戳（秒）。

    解析不出来返回 None —— 人工命名的里程碑备份（`.bak-premigrate` /
    `.bak-relayout`）走这条，它们**永不参与轮转清理**。
    ★ 为什么不用文件 mtime：`shutil.copy2` 会把源文件的 mtime 一起复制过来，
      于是「这份快照是什么时候拍的」在磁盘上看不出来（实测：刚拍的快照 mtime
      还是源文件前一天的）。名字里的时间戳才可靠。
    """
    if not name.startswith(stem + ".bak-"):
        return None
    tail = name[len(stem) + 5:]
    try:
        return time.mktime(time.strptime(tail, "%Y%m%d-%H%M%S"))
    except ValueError:
        return None


def _newest_backup_ts(root, stem):
    best = 0.0
    try:
        names = os.listdir(root)
    except OSError:
        return 0.0
    for f in names:
        ts = _bak_stamp(stem, f)
        if ts and ts > best:
            best = ts
    return best


def _backup_state(path):
    """按时间节流给状态文件留一份带时间戳的快照，并清理超量的旧份。"""
    if STATE_BACKUP_KEEP <= 0:
        return
    now = time.time()
    if now - _backup_ts["at"] < STATE_BACKUP_GAP:
        return
    import shutil
    try:
        root = os.path.dirname(path) or "."
        stem = os.path.basename(path)
        dst = os.path.join(root, "%s.bak-%s" % (stem, time.strftime("%Y%m%d-%H%M%S")))
        # copyfile 而不是 copy2：不要继承源 mtime，快照的 mtime 就该是拍摄时间
        shutil.copyfile(path, dst)
        _backup_ts["at"] = now
        # 只轮转「时间戳命名」的那些；人工里程碑备份由人自己管
        olds = [f for f in os.listdir(root) if _bak_stamp(stem, f)]
        olds.sort(key=lambda f: _bak_stamp(stem, f))
        for f in olds[:-STATE_BACKUP_KEEP]:
            os.remove(os.path.join(root, f))
    except OSError as exc:
        # 备份失败绝不能影响主流程 —— 它只是保险，不是依赖
        print(f"[organizer] 状态备份失败：{type(exc).__name__}: {exc}")


def _backup_on_start(path):
    """启动时补一份快照 —— 但磁盘上已有新鲜的就跳过。

    ★ 为什么不用「重启就备份」：这台机器一天可能重启十几次（改代码验证），
      7 份名额一天就被今天的快照占满，等于失去「回溯到前天」的意义。
      所以看磁盘上最新那份的 mtime，仍在 GAP 内就把节流时间对齐过去。
    """
    if STATE_BACKUP_KEEP <= 0:
        return
    stem = os.path.basename(path)
    root = os.path.dirname(path) or "."
    newest = _newest_backup_ts(root, stem)
    if newest and time.time() - newest < STATE_BACKUP_GAP:
        _backup_ts["at"] = newest
        return
    _backup_ts["at"] = 0.0
    _backup_state(path)


def dedupe_all_files(dry_run=True):
    """把**已有记录**的 `files[]` 全部按落点去重（B34 的一次性清理入口）。

    为什么要有这个入口：`_dedupe_file_rows()` 只能阻止以后继续长，
    已经长出来的重复行得清一次 —— 实盘 `Blades.of.the.Guardians…` 那条
    25 行里只有 5 个真实落点。返回 `{records, dropped, kept}`。

    ★ 必须持 `_lock` 并在进程内调用（不要停容器后手改 organized.json，
      内存快照会覆盖磁盘，详见 docs/RECOVERY.md）。
    """
    out = {"records": 0, "dropped": 0, "kept": 0, "dry_run": bool(dry_run)}
    with _lock:
        changed = False
        for key, rec in _org_items():
            if not isinstance(rec, dict) or not isinstance(rec.get("files"), list):
                continue
            before = len(rec["files"])
            new, dropped = _dedupe_file_rows(rec["files"], "清理 %s" % str(key)[-28:])
            if dropped:
                out["records"] += 1
                out["dropped"] += dropped
                if not dry_run:
                    rec["files"] = new
                    changed = True
            out["kept"] += len(rec["files"])
        if changed:
            _save_state()
            _snap_refresh()
    return out


_DEDUPE_LOG = {}                # 落盘前去重的日志节流（10 分钟一次）


def _save_state():
    # 调用方都在 _lock 内，快照与内存状态一致；_io_lock 只用来串行化写盘
    if _STATE_UNSAFE.get("unsafe"):
        # 空库/半库绝不落盘（见 _STATE_UNSAFE 的注释）：宁可这次整理失败，
        # 也不能把「本来还能救」的原文件盖上。
        if not _STATE_UNSAFE.get("warned"):
            _STATE_UNSAFE["warned"] = True
            print(f"[organizer] ⛔ 拒写 organized.json：状态文件读不出来"
                  f"（{_STATE_UNSAFE.get('error') or '未知原因'}），"
                  f"先修盘。")
        _SAVE_FAIL.update({"at": time.time(),
                           "file": os.path.basename(STATE_FILE),
                           "error": "状态文件读不出来，已进入只读保护（先修盘）"})
        return False
    # ★ 落盘前统一按落点去重（B34 的**不变式**）：不管哪条代码路径往 `files[]` 里
    #   追加了重复行，写出去的那一刻一定没有。实测 `2026年6月…合集1` 每轮被补集逻辑
    #   重新追加 2176 行重复（4128 → 去重后 1952），只在 `_topup_flat` 里拦住是不够的。
    #   代价：16 条记录 4400 行的一次字典遍历，比一次 JSON 序列化便宜得多。
    _dd_total = 0
    for _k, _rec in (_state.get("organized") or {}).items():
        if isinstance(_rec, dict) and isinstance(_rec.get("files"), list):
            _new, _drop = _dedupe_file_rows(_rec["files"], "")
            if _drop:
                _rec["files"] = _new
                _dd_total += _drop
    if _dd_total:
        _now2 = time.time()
        if _now2 - _DEDUPE_LOG.get("at", 0) > 600:      # 10 分钟最多提示一次
            _DEDUPE_LOG["at"] = _now2
            print(f"[organizer] 落盘前去重：丢掉 {_dd_total} 行重复文件记录"
                  f"（同一落点被重复追加，见 _dedupe_file_rows）", flush=True)
    out = dict(_state)
    out["ignored"] = sorted(out.get("ignored") or ())   # set 不能直接 JSON
    # 先换读快照再写盘：读者要的是「这次写操作的结果」，不必等磁盘落完
    _snap_refresh()
    with _io_lock:
        ok = _atomic_json(STATE_FILE, out)
        if ok:
            _backup_state(STATE_FILE)
        elif not _SAVE_FAIL.get("at"):
            # `_atomic_json` 内部会记原因；但如果它被别人替掉/没走到那段，
            # 这里补一条「没原因」的记录，好过界面上只说「未知原因」。
            _SAVE_FAIL["at"] = time.time()
            _SAVE_FAIL["file"] = os.path.basename(STATE_FILE)
            _SAVE_FAIL.setdefault("error", "")
        return ok


def cats():
    """当前注册的下载目录。父目录排在子目录前，扫描时便于跳过子分类目录。"""
    with _cat_lock:
        return sorted(_CAT_REG, key=lambda c: (c.count("/"), c))


def _root_cats():
    return {c.split("/")[0] for c in cats()}


def cat_kind(cat):
    """下载目录 → 媒体类型。未注册返回 None；注册为「多义」也返回 None。"""
    c = (cat or "").strip("/")
    with _cat_lock:
        k = _CAT_REG.get(c)
        if k is not None or not c:
            return k
        # 次选：洗掉零宽字符再比一次（注册表里可能还留着带 U+200B 的旧键，
        # 而新记录/前端传来的是干净名字；不做这一步会给它落到 DEFAULT_KIND）。
        t = _zs_clean(c)
        for kk, kd in _CAT_REG.items():
            if _zs_clean(kk) == t:
                return kd
        return None


def kind_dir(kind):
    return KIND_DIRS.get(kind) or KIND_DIRS[DEFAULT_KIND]


def cat_dir(cat):
    return kind_dir(cat_kind(cat) or DEFAULT_KIND)


# ---------------------------------------------------------------- 用户自建分类
# 「保存到位置」弹窗里用户手动新建的分类（如 tv/日番/长篇连载）。与内置分类树
# 分开存放：sync_categories 每 10 分钟重建注册表，用户分类在合并阶段加回去，
# 不会冲掉。只允许进程内接口写（与
# organized.json 同一红线：手改状态文件会被判「外部删除」，连种子一起删）。
_USER_CATS = {}              # cat -> {"kind": 大类, "ts": 创建时间}
_USER_CATS_LOADED = False
_USER_CAT_MAX_DEPTH = 3      # 大类/一级/二级，再深目录就失去导航意义


# 用户分类注册表与 organized.json 是同一类风险：读不出来时内存里是空表，
# 一旦落盘就把「用户自己建的分类」整批覆盖掉（而这些分类还决定媒体库根位置，
# 见 structural_roots —— 丢了它们，B1 的「别删分类根」保护也跟着变弱）。
_USER_CATS_UNSAFE = {"unsafe": False, "error": ""}


def _load_user_cats():
    global _USER_CATS_LOADED
    if _USER_CATS_LOADED:
        return
    _USER_CATS_LOADED = True
    _USER_CATS_UNSAFE.update({"unsafe": False, "error": ""})
    try:
        with open(USER_CATS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            _USER_CATS.update({str(k): dict(v) for k, v in d.items()})
    except FileNotFoundError:
        pass                       # 首次运行：真的还没有这个文件，可以放心建
    except Exception as exc:  # noqa: BLE001  坏文件不阻断启动，只报一条
        _USER_CATS_UNSAFE.update({"unsafe": True,
                                  "error": "%s: %s" % (type(exc).__name__, exc)})
        print(f"[organizer] user_cats.json 读取失败（本次进程不再写它）：{exc}",
              flush=True)


def user_cats_unsafe():
    return bool(_USER_CATS_UNSAFE.get("unsafe"))


def _save_user_cats():
    if _USER_CATS_UNSAFE.get("unsafe"):
        # 空表落盘 = 把用户建的分类全删掉，且它们在磁盘上明明还躺着。
        print(f"[organizer] ⛔ 拒写 user_cats.json：读不出来"
              f"（{_USER_CATS_UNSAFE.get('error') or '未知原因'}），先修盘。",
              flush=True)
        return False
    return _atomic_json(USER_CATS_FILE, dict(_USER_CATS))


def is_user_cat(cat):
    c = (cat or "").strip("/")
    if c in _USER_CATS:
        return True
    if not c:
        return False
    t = _zs_clean(c)
    return any(_zs_clean(k) == t for k in _USER_CATS)


def is_qb_cat(cat):
    """这条分类是不是从 qB 分类表自动并进来的（不是用户在 finder 里手建的）。"""
    return ((_USER_CATS.get((cat or "").strip("/")) or {}).get("from") == "qb")


# ---------------------------------------------------------------- qB 分类表
# qB 的分类表才是「下载目录」的权威来源：用户在 qB 里建了 adult/OnlyFans，
# 下载就真的落在 downloads/adult/OnlyFans。以前注册表只认内置树 + user_cats.json，
# 于是这种目录会被 _scan_category 当成**一个下载包**整吞 —— 2026-11-18 的事故：
# 整个 downloads/adult/OnlyFans 变成一条 224 文件的记录，落点跑到
# media/adult/里番/OnlyFans/…，拆包时又被三向删除连源一起清掉。
# 现在由 server.py 注入 provider，sync_categories 每轮把 qB 分类并进注册表。
_qb_cat_provider = None


def set_cat_provider(fn):
    """server.py 启动时注入：fn() -> {分类名: savePath}。没有它时行为退回旧版。

    与 set_busy_provider / set_index_provider 同一套路：organizer 不反向 import
    server，qB 读失败时返回 {} 就好（下一轮再试，不会把已有注册表弄丢）。
    """
    global _qb_cat_provider
    _qb_cat_provider = fn


# 盘上路径索引（一次 walk 建集合）。server.py 注入，因为「容器里的 /data 是 9p
# 挂载、一次 stat 3 毫秒」是部署细节，organizer 不该知道；单元测试里没有它时
# 会退回逐个 os.path.exists（结果一样，只是慢）。
_DISK_WALKER = [None]
_LIB_ROOTS = [None]             # 媒体库根列表（启动期常量，算一次就缓存）


def set_disk_walker(fn):
    """fn(roots) -> (paths:set, bad_roots:set)，见 server.disk_paths()。"""
    _DISK_WALKER[0] = fn


_LIB_CACHE = {"at": 0.0, "paths": None}
LIB_INDEX_SEC = float(os.environ.get("LIB_INDEX_SEC") or "30")
_TWIN_CACHE = {"at": 0.0, "idx": None, "n": 0, "secs": 0.0}
TWIN_INDEX_SEC = float(os.environ.get("TWIN_INDEX_SEC") or "300")


def lib_drop():
    """让下一次 lib_paths() 重新 walk（刚搬家/刚删完文件时用）。"""
    _LIB_CACHE["at"] = 0.0
    _LIB_CACHE["paths"] = None
    _INO_CACHE["at"] = 0.0
    _INO_CACHE["val"] = None
    _TWIN_CACHE["at"] = 0.0
    _TWIN_CACHE["idx"] = None


def lib_paths():
    """整棵媒体库的路径集合；拿不到（没注入/盘全离线/走不完）时返回 None。

    ★ 为什么要它：容器里 /data 是 9p 挂载，**一次 stat 3 毫秒**。记录里跟踪着
      三千多个文件，逐个 `os.path.exists` 要 10 秒 —— 每分钟查一轮就是 16% CPU，
      主循环还会被卡住十几秒（看门狗报「主循环 N 秒没动静」）。一次 walk 建集合
      只要 0.7 秒，server 那边还有 30 秒缓存。
    """
    walker = _DISK_WALKER[0]
    if not walker:
        return None
    # ★ 这里必须有自己的缓存：主循环 1 秒一轮，每轮都调一次 walker 的话，
    #   server 那张 30 秒缓存会因为「根组合不同」被反复顶掉（只有 4 个槽），
    #   于是每分钟白 walk 好几次媒体库（实测 check_stale 每轮 1.4 秒）。
    now = time.time()
    if _LIB_CACHE["paths"] is not None and now - _LIB_CACHE["at"] < LIB_INDEX_SEC:
        return _LIB_CACHE["paths"]
    roots = _LIB_ROOTS[0]
    if roots is None:
        # 盘和分类都是启动期常量：算一次就够了（每轮十几个 isdir 也是白花时间）
        roots = tuple(r.rstrip("/") for r in all_media_roots() if os.path.isdir(r))
        _LIB_ROOTS[0] = roots
    if not roots:
        return None
    try:
        paths, bad = walker(list(roots))
        # ★ 走不全就别用这份索引：9p 掉线时 walker 能列出一部分目录、另一部分抛
        #   EIO，索引于是「缺一块」。拿缺块的索引判存在 → 缺的那块全成了「用户删了」
        #   （2026-11-20 事故：库侧 1131 个视频被误判成失联，回收通道把记录摘空）。
        #   返回 None 后调用方回落到真 stat，再由 _exists_safe 判出 None（读不了）。
        if bad:
            if not _LIB_BAD_ONCE[0]:
                _LIB_BAD_ONCE[0] = True
                print("[organizer] 媒体库有目录读不动（%d 个根），本轮不建索引，"
                      "也不会据此判断「被删了」：%s"
                      % (len(bad), ", ".join(sorted(str(x) for x in bad)[:3])), flush=True)
            _LIB_BAD_ONCE[1] = time.time()
            return None
        _LIB_BAD_ONCE[0] = False
        _LIB_CACHE["paths"] = paths
        _LIB_CACHE["at"] = now
        return paths
    except Exception as exc:                                    # noqa: BLE001
        print("[organizer] 建盘上路径索引失败（退回逐个 stat）：%r" % (exc,))
        return None


_LIB_BAD_ONCE = [False, 0.0]      # [这一轮已经报过没有, 最近一次读不动的时刻]
_INO_CACHE = {"at": 0.0, "val": None}   # 全库 (dev,ino) 索引缓存，见 _media_inodes()


def _exists_soft(path):
    """存在吗？**永不抛异常**：读不了返回 None。

    ★ 用在「改记录」的路径上（reclaim / ep_remove / ep_prune）：那里只是拿它决定
      `target` 要不要换个指向，读不到时**保持原样**才是对的；抛出去会让整次操作
      变成 500，而前面可能已经删了文件、改了内存里的记录 —— 状态就半截了。
    """
    if not path:
        return False
    try:
        return bool(os.path.exists(path))
    except OSError:
        return None


def _lib_blind():
    """媒体库现在是不是「读不全」（最近 3 分钟内有目录读不动）。"""
    return bool(_LIB_BAD_ONCE[1] and time.time() - _LIB_BAD_ONCE[1] < 180)


def _exists_safe(path, paths=None):
    """True / False / **None（读不了，不知道）**。

    ★ 为什么要三态：9p 挂载失联时 `os.path.exists` 对每个文件都返回 False，
      与「用户删了」完全一样。回收通道拿 False 去删源，就是「盘读不到 → 把整库
      当成被用户删光 → 删掉全部源文件」—— 11-17 那次事故的同一类错误。
      读不到时必须返回 None，调用方一律跳过。
    """
    if not path:
        return False
    if paths is not None and path in paths:
        return True
    try:
        os.stat(path)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return None


def _exists_any(path, paths=None):
    """路径是否存在：先查整树索引，**查不到再真 stat**。

    ★ 索引里没有 ≠ 不存在：索引是几十秒前的快照，刚硬链接进来的文件还不在里面，
      而调用方（回收/失联判定）拿 False 会去删文件 —— 这种地方一律回落真 stat，
      宁可多花 3 毫秒，也不能误判成「已被用户删除」。
    """
    if not path:
        return False
    if paths is not None and path in paths:
        return True
    return os.path.exists(path)


# 看不见但会被粘进分类名的字符：零宽连接符、方向标记、BOM……
# 这些字符在 UI 上与普通名字完全一样，落进磁盘就是两个「看着相同」的目录。
_ZERO_WIDTH = "\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d" \
              "\u202e\u2060\u2061\u2062\u2063\u2064\ufeff"


def bad_cat_name(seg):
    """分类名某一段的合法性检查，返回原因（"" 表示没问题）。"""
    if not seg:
        return "分类名不能为空"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in seg):
        return "分类名不能含控制字符"
    if any(ch in _ZERO_WIDTH for ch in seg):
        return "分类名里有看不见的零宽/方向控制字符（从别处粘贴时容易带上）"
    if seg != seg.strip():
        return "分类名首尾不能有空格"
    if seg.endswith("."):
        return "分类名不能以点结尾"
    if any(ch in seg for ch in '\\/:*?"<>|'):
        return '分类名不能包含 \\ / : * ? " < > |'
    return ""


def register_user_cat(cat):
    """注册一个用户自建分类，立即生效并落盘。返回 (ok, 错误信息)。

    规则：
      - 形如 kind/一级 或 kind/一级/二级，最多 3 层；除末级外的父级必须已注册
      - 大类必须是 KIND_DIRS 之一；各级名字不能为空 / . 开头 / 含路径非法字符
      - 不能与现有分类（含 19 个细分类）重名
    """
    cat = (cat or "").strip().strip("/")
    parts = [p for p in cat.split("/") if p]
    if not parts:
        return False, "分类名不能为空"
    if len(parts) > _USER_CAT_MAX_DEPTH:
        return False, f"最多 {_USER_CAT_MAX_DEPTH} 层（大类/一级/二级）"
    if parts[0] not in KIND_DIRS:
        # ★ 2026-11-21（第三十七轮）：`TV/日番` 这种「只有大类大小写不同」的输入，
        #   原来报的是「大类必须是 movies、tv… 之一」—— 用户看到的是「大类写错了」，
        #   真正原因却是只差大小写（NTFS 上两个目录其实是同一个）。
        _low = {k.lower(): k for k in KIND_DIRS}
        if parts[0].lower() in _low:
            return False, (f"大类要写小写「{_low[parts[0].lower()]}」"
                           f"（只改大小写会被当成同一个目录）")
        return False, f"大类必须是 {'、'.join(KIND_DIRS)} 之一"
    for p in parts[1:]:
        if p.startswith("."):
            return False, "分类名不能以 . 开头"
        why = bad_cat_name(p)
        if why:
            return False, why
    if cat in _CAT_REG:
        return False, f"分类「{cat}」已存在"
    # ★ 2026-11-21（第四十三轮）：媒体库在 NTFS 上（大小写不敏感），`tv/Anime`
    #   和 `tv/anime` 其实是**同一个目录**，却会在注册表里成为两个分类：选择器
    #   里出现两条几乎一样的项，扫描还会把同一个目录按两个分类各扫一遍。
    _same = {c for c in _CAT_REG if c.lower() == cat.lower()}
    if _same:
        return False, f"已经有「{sorted(_same)[0]}」这个分类了（只差大小写）"
    if len(parts) > 1 and "/".join(parts[:-1]) not in _CAT_REG:
        return False, f"父级分类「{'/'.join(parts[:-1])}」不存在，请从已有分类里选"
    _USER_CATS[cat] = {"kind": parts[0], "ts": time.time()}
    saved = _save_user_cats()
    if not saved:
        # 内存里能用的，但没落盘：重启就没了。如实说不成功，别让用户以为建好了。
        h = save_health()
        return False, ("分类在内存里生效了，但**没存下来**（%s）—— "
                       "重启后会丢。先看盘空间/权限/挂载（/data 还能写吗）"
                       % (h.get("error") or "写入失败"))
    with _cat_lock:
        _CAT_REG[cat] = parts[0]
    return True, ""


def _zs_clean(s):
    """去掉零宽/不可见字符（U+200B 等）。

    ★ 2026-11-26 事故：qB 分类名 `ShortVideo` 末尾带了一个**不可见的 U+200B**，
    分类注册表照抄 → media 下多出一个肉眼完全相同的第二个 `ShortVideo`
    目录：同一个合集被拆成两半（2426 + 1704 个文件），Jellyfin 里出现两份。
    根因就在「分类名 → 目录路径」这一跳，所以凡是要拼目录名的地方都先洗一遍。
    只洗路径，不改注册表键（改键会影响 qB 分类名匹配）。
    """
    s = str(s or "")
    for ch in ("\u200b", "\u200c", "\u200d", "\u2060", "\ufeff"):
        s = s.replace(ch, "")
    return s


def user_cat_media_root(cat, disk_id="d1"):
    """用户分类条目在 media 侧的库根：该盘的 kind_dir + 分类层级（kind 后面的段）。

    「下载目录与媒体目录同构」方案 A 的核心：只有用户自建分类会在 media 里
    保留目录层级（media/tv/日番/长篇连载/<剧名>/Season XX/），内置的 19 个
    分类维持旧行为（直接放 kind 根），已入库内容不用搬家。
    disk_id 决定落哪块盘（默认 d1 = 现状）；多盘时按条目所属盘传入。
    """
    parts = [_zs_clean(x) for x in (cat or "").strip("/").split("/")]
    parts = [p for p in parts if p]
    if not parts:
        return disk_media_root(disk_id, DEFAULT_KIND)
    return os.path.join(disk_media_root(disk_id, parts[0]), *parts[1:])


def resolve_kind(cat):
    """下载目录 → 媒体类型。**没注册的目录一律归 other，不按内容猜。**

    规则只有两条，不要在这里加例外：
      ① cat 在注册表里 → 用注册的 kind（null 表示多义，也归 other）
      ② cat 不在注册表里 → other（`media/other`，Jellyfin 无库、看不见）

    为什么不再按内容猜：分类是「谁决定落点」的问题，不是「文件长什么样」的问题。
    猜错（例如把日番包猜成电影）比放进 other 更难发现——文件还在，只是位置错了。
    """
    k = cat_kind(cat)
    if k:
        return k
    return DEFAULT_KIND


def cat_of_path(path):
    """绝对路径 → 它所属的下载目录（最长前缀匹配），不属于任何目录返回 ""。"""
    if not path:
        return ""
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(DL_DIR))
    except ValueError:
        return ""
    if rel == "." or rel.startswith(".."):
        return ""
    rel = rel.replace(os.sep, "/")
    best = ""
    for c in cats():
        if rel == c or rel.startswith(c + "/"):
            if len(c) > len(best):
                best = c
    return best


def categories_info():
    # qB 现在有哪些分类：用来给每一行打「qB 里也有这条」的标记。取不到就算了，
    # 不能因为 qB 抖动让分类列表整个挂掉（用户正在挑落点）。
    qbnames = set()
    if _qb_cat_provider:
        try:
            qbnames = {str(k).strip().strip("/") for k in (_qb_cat_provider() or {})}
        except Exception:  # noqa: BLE001
            qbnames = set()
    out = []
    _seen_clean = {}
    for c in cats():
        # ★ 2026-11-26（第 12 轮）：qB 分类名里可能藏着零宽字符（`ShortVideo​`），
        #   于是注册表里会同时出现「干净名」和「看不见的脏名」两条，选择器里
        #   显示成两个一模一样的项，落点却是同一个目录。这里按洗过的名字去重，
        #   优先保留干净的那条。
        _ck = _zs_clean(c)
        _prev = _seen_clean.get(_ck)
        if _prev is not None:
            _keep_clean = (_ck == c) and (_ck != _prev)
            if not _keep_clean:
                continue
            out = [x for x in out if x["cat"] != _prev]
        _seen_clean[_ck] = c
        k = cat_kind(c)
        # 用户分类的 media 侧目录带层级（media/tv/日番/长篇连载），与下载侧同构
        out.append({"cat": c, "kind": k, "dir": user_cat_media_root(c) if is_user_cat(c) else cat_dir(c),
                    "ambiguous": k is None, "user": is_user_cat(c),
                    # qb=True：qB 分类表里也有这个名字（可能是自动并进来的，也可能是
                    # 用户两边都建过）。前端据此标一下「这条 qB 里也有」。
                    "qb": c in qbnames})
    return out


# 各媒体类型的「未分类」叶子名（与内置分类树一致，做映射兜底）。
_UNCAT_LEAF = {"movies": "未分类", "tv": "未分类", "music": "未分类",
               "books": "未分类", "other": "其他"}


# 分类树是常量，构建一次就够（以前要从外部服务拉、所以带 TTL，现在没这回事了）
_CAT_TREE_CACHE = None


def cat_tree(force=False):
    """分类树的「媒体类型 → 有序叶子名」视图，供搜索分类对齐用。

    直接由 `CATEGORY_TREE` 常量构建，**不发任何网络请求**。返回
    {kind: [叶子名…]}，叶子名即 rel 的最后一段（tv/国漫 → 国漫；
    music/Album/Compilation → Compilation）。

    ★ 结果仍然必须缓存：server.py 的 `_rows_from` / `search_mteam` 是**每行结果**
    调一次 `leaf_of`，不缓存时 100 条结果要重复构建 100 次树（纯内存操作，
      但乘以结果数仍然可观）。这里缓存一次终身有效，`force=True` 可重建。
    """
    global _CAT_TREE_CACHE
    if _CAT_TREE_CACHE is not None and not force:
        return _CAT_TREE_CACHE
    tree = {}
    for rel, kind in CATEGORY_TREE.items():
        if not kind or not rel:
            continue
        leaf = rel.split("/")[-1].strip()
        if not leaf:
            continue
        tree.setdefault(kind, [])
        if leaf not in tree[kind]:
            tree[kind].append(leaf)
    for k in ("movies", "tv", "music", "books"):
        tree.setdefault(k, [])
    _CAT_TREE_CACHE = tree
    return tree



def leaf_of(kind, source_cat):
    """把某个源给的分类文本映射到该媒体类型下的叶子名。

    规则（方案 A）：
      1. 精确同名（含繁体归一）→ 用该叶子；
      2. 否则回退该 kind 的「未分类」叶子。
    这样 Prowlarr 只给「TV/Anime」这类粗分类时，统一进「未分类」；dmhy 给了
    「国漫」「日番」时，精确对上 tv/国漫、tv/日番 —— 搜索标签与落点目录同源。
    """
    tree = cat_tree()
    leaves = tree.get(kind) or []
    src = (source_cat or "").strip()
    if not src:
        return _UNCAT_LEAF.get(kind, "其他")
    for leaf in leaves:
        if _norm_leaf(src) == _norm_leaf(leaf):
            return leaf
    return _UNCAT_LEAF.get(kind, "其他")


def _norm_leaf(s):
    """叶子名归一：去空格、繁简互转（只覆盖常见的国漫/日番/动画/剧集等）。"""
    s = (s or "").strip()
    t = str.maketrans("動畫劇集音樂電影", "动画剧集音乐电影")
    return s.translate(t)


def unregistered_dirs():
    """对齐检查用：downloads 下没进注册表的目录。只报告，不改变行为。

    top      —— 顶层未知目录：会被整条当条目入库到 media/other
    children —— 已注册根目录下的未知子目录：会被当成一个下载条目，
                沿用父级的 kind（整季包长这样很正常，所以不能当成分类递归扫）
    """
    out = {"top": [], "children": []}
    try:
        names = sorted(os.listdir(DL_DIR))
    except OSError:
        return out
    roots = _root_cats()
    reg = set(cats())
    for n in names:
        if n in roots:
            continue
        if os.path.isdir(os.path.join(DL_DIR, n)):
            out["top"].append(n)
    for r in sorted(roots):
        base = os.path.join(DL_DIR, r)
        if not os.path.isdir(base):
            continue
        try:
            subs = sorted(os.listdir(base))
        except OSError:
            continue
        for n in subs:
            if f"{r}/{n}" in reg:
                continue
            if os.path.isdir(os.path.join(base, n)):
                out["children"].append(f"{r}/{n}")
    return out




def sync_categories(force=False):
    """把内置分类树并入注册表。

    start() 里同步一次，之后主循环每 CATEGORY_SYNC_GAP 秒刷一次 —— 保留这个
    周期是因为用户自建分类（user_cats.json）是热加载的，改完不用重启就能跟上。
    分类表本身是常量 `CATEGORY_TREE`，不再从任何外部服务拉取。
    """
    global _cat_sync_at
    now = time.time()
    if not force and _cat_sync_at and now - _cat_sync_at < CATEGORY_SYNC_GAP:
        return False
    _cat_sync_at = now

    tree = dict(CATEGORY_TREE)
    origin = "内置"

    # 按「目录 → 出现过的所有 kind」合并，只有一个就定死，多个就交给内容判定
    kinds = {rel: ({k} if k else set()) for rel, k in BUILTIN_CATS.items()}
    for rel, kind in (tree or {}).items():
        kinds.setdefault(rel, set())
        if kind:
            kinds[rel].add(kind)
    reg = {rel: (next(iter(ks)) if len(ks) == 1 else None) for rel, ks in kinds.items()}
    # 用户自建分类最后合并：进程重启不会丢；万一同名，用户定义获胜
    # （否则两个 kind 会把注册表打成「多义」→ other）。
    _load_user_cats()
    for uc, info in _USER_CATS.items():
        reg[uc] = info.get("kind") or uc.split("/")[0]

    # qB 里已有的分类也并进注册表：它决定了下载真的落在哪个目录，不注册就会被
    # 当成一个「包」整吞（见 set_cat_provider 上方的注释）。只补不删 —— qB 那边
    # 删了分类，只要磁盘目录还在，我们的记录和媒体库不该跟着消失。
    qb_new = []
    if _qb_cat_provider:
        try:
            qbs = _qb_cat_provider() or {}
        except Exception:  # noqa: BLE001  qB 抖动不影响本轮同步
            qbs = {}
        for name in sorted(qbs):
            cat = str(name or "").strip().strip("/")
            if not cat or cat in reg:
                continue
            parts = cat.split("/")
            if len(parts) > _USER_CAT_MAX_DEPTH:
                # 更深的分类没法在 UI 里导航，但**仍要登记**：不登记就会被当包吞
                parts = parts[:_USER_CAT_MAX_DEPTH]
                cat = "/".join(parts)
                if cat in reg:
                    continue
            if parts[0] not in KIND_DIRS:
                continue
            # 只差大小写的分类在 NTFS 上是同一个目录，别再登记一份
            if any(x.lower() == cat.lower() for x in reg):
                continue
            _USER_CATS.setdefault(cat, {"kind": parts[0], "ts": time.time(),
                                        "from": "qb"})
            reg[cat] = _USER_CATS[cat].get("kind") or parts[0]
            qb_new.append(cat)
    if qb_new:
        _save_user_cats()
        print(f"[organizer] 从 qB 分类表并入 {len(qb_new)} 个目录："
              f"{'、'.join(qb_new[:6])}{' …' if len(qb_new) > 6 else ''}", flush=True)

    with _cat_lock:
        changed = (set(reg) != set(_CAT_REG)
                   or any(_CAT_REG.get(k) != v for k, v in reg.items()))
        _CAT_REG.clear()
        _CAT_REG.update(reg)
    if changed:
        kd = sorted({v for v in reg.values() if v})
        amb = [r for r, v in reg.items() if v is None]
        print(f"[organizer] 分类目录已同步（{origin}）：{len(reg)} 个目录 → {len(kd)} 种媒体类型"
              + (f"，多义目录按内容判定：{'、'.join(amb)}" if amb else ""))
    return changed


def _iter_files(root):
    if os.path.isfile(root):
        yield root
        return
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            yield os.path.join(dirpath, f)


def _is_junk(name):
    base = os.path.basename(name)
    return base.startswith(".") or os.path.splitext(base)[1].lower() in JUNK_EXT


def _entry_ready(path):
    """条目是否已经写完（qB 不再往里写）。

    三道判断：
    0. 条目对应的种子在 qB 里还没 100% → 直接判定未就绪。**这是最关键的一道**：
       qB 预分配会让文件一进队列就是完整尺寸（内容大半是零），`.!qB` 后缀只有
       开「临时目录」才出现，光看磁盘「文件存在且大小对」必然误判。
       实测区间搜索补的 10 集在 40% 时被链进媒体库，Jellyfin 扫到的是截断文件。
    1. 存在 qBittorrent 的未完成标记 `xxx.!qB` → 直接判定未就绪。
       这比静置计时可靠得多，是防止半成品入库的硬保险。
    2. 有内容的文件 mtime 已静置 SETTLE_SECONDS 秒（防抖）。
    因为 qB 走 temp_dl，落到 downloads 时文件本来就完整，静置期可以很短。
    """
    if _busy_provider and _busy_provider(os.path.basename(path)):
        return False
    newest = 0.0
    for p in _iter_files(path):
        if os.path.basename(p).lower().endswith(".!qb"):
            return False
        if _is_junk(p):
            continue
        try:
            newest = max(newest, os.path.getmtime(p))
        except OSError:
            pass
    if not newest:
        return False
    # ★ 2026-11-21（第 56 轮）：mtime 落在未来 = 机器时钟不一致，不可能「还在写」。
    #   现实三种来源都真实发生过：从 NAS / 别的机器拷来的文件带着原 mtime、NTP 把
    #   时钟往回调过、时区错配。以前这里只做 `time.time() - newest >= SETTLE_SECONDS`，
    #   这种文件差值永远是负数 → **永远不入库**，界面还安慰用户「等 45 秒后再点一次」。
    #   给 1 秒余量吸收文件系统时间戳精度（刚写完的文件 mtime 会落在 now 之后几微秒）。
    if newest > time.time() + 1.0:
        return True
    if SETTLE_SECONDS <= 0:
        # 显式关掉静置期（测试与「立刻入库」模式）时，不要再去比时间：
        # 文件系统时间戳的精度会让刚写完的文件 mtime 落在 now 之后几微秒，
        # 那样「等到时间」永远不成立，表现为偶发不入库（实测约 4% 概率）。
        return True
    return (time.time() - newest) >= SETTLE_SECONDS


def _real_files(root):
    """目录里真正有内容的文件（排除 .!qB、隐藏文件等）。"""
    return [p for p in _iter_files(root) if not _is_junk(p)]


# ------------------------------------------------------- 容器魔数闸门（入库前）
# 为什么要有这一道：2026-11-17 实测过一次「USB 桥接器把写入整体偏移 7168 字节」——
# qB 全程显示 100%（它校验的是**自己写下去的那一刻**），盘上当天完成的 178 个文件
# 头 7KB 全是别人的数据、整段 mkv 参数文本或随机字节。入库器照旧把它们硬链接进库，
# 结果 Jellyfin 里 178 个条目全是「致命错误 / moov atom not found」，用户是播放时
# 才发现的。判据只有一条，但足够硬：
#
#   **文件头认不出任何已知容器 = 这个文件坏了，不入库。**
#
# 三条设计约束：
#   1. 只看头 512 字节 —— 每个文件一次 open+read(512)，入库路径上这点开销可以忽略；
#   2. **全 0 头不算坏**：qB 预分配/未写完的文件就是这样，判成「还没写完」跳过，
#      下一轮再看。否则半成品会被永久拉黑，种子下完之后还得手动清；
#   3. 认不出扩展名（.srt/.nfo/海报）的文件根本不检查 —— 它们的判据不是魔数。
_MEDIA_MAGIC = (
    (0, b"\x1a\x45\xdf\xa3", "mkv"),            # EBML：mkv / webm
    (4, b"ftyp", "mp4"),                        # ISO BMFF：mp4 / mov / m4a / 3gp
    (0, b"RIFF", "riff"),                       # avi / wav（第 8 字节区分）
    (0, b"FLV\x01", "flv"),
    (0, b"\x30\x26\xb2\x75\x8e\x66\xcf\x11", "wmv"),   # ASF
    (0, b".RMF", "rmvb"),
    (0, b"OggS", "ogg"),
    (0, b"fLaC", "flac"),
    (0, b"ID3", "mp3"),
    (0, b"MAC ", "ape"),
    (0, b"DSD ", "dsf"),
    (0, b"\x00\x00\x01\xba", "mpeg"),           # MPEG-PS（.mpg/.mpeg/.vob）
    (0, b"\x00\x00\x01\xb3", "mpeg"),
    (0, b"%PDF", "pdf"),
    (0, b"PK\x03\x04", "zip"),                  # epub / cbz
    (0, b"Rar!", "rar"),                        # cbr
    (0, b"AT&TFORM", "djvu"),
    # ★ 2026-11-21（第六十三轮）：下面这五种以前**在扩展名表里、却不在魔数表里**
    #   —— 也就是说真正的这类文件会被判成「文件头坏了」，永远进不了库，界面上只写
    #   「文件头不对」，用户会以为是下载坏了。aiff/alac/dff/tta/wv 都是真实存在的
    #   音频容器，各自的签名都很短、很稳定：
    (0, b"FORM", "aiff"),                       # AIFF / AIFC（第 8 字节是 AIFF/AIFC）
    (0, b"caff", "alac"),                       # Apple CAF（.alac 常见于此）
    (0, b"FRM8", "dff"),                        # DSDIFF（SACD rip 的 .dff）
    (0, b"TTA1", "tta"),                        # TTA 无损
    (0, b"wvpk", "wv"),                         # WavPack
)
# 「文档类容器」出现在视频扩展名下（或反过来）也算装错，别往库里塞
_DOC_KINDS = {"pdf", "zip", "rar", "djvu"}
_AV_KINDS = {"mkv", "mp4", "riff", "flv", "wmv", "rmvb", "ogg", "flac", "mp3",
             "ape", "dsf", "mpeg", "ts", "aiff", "alac", "dff", "tta", "wv"}
# ★ ISO（光盘镜像）没有「头 512 字节内的可靠魔数」：ISO9600 的 `CD001` 在偏移
#   32769、UDF 的 `BEA01` 也在那一带。为它每次多读 32KB 不值（这个判据每轮扫描
#   都要跑一遍），而且 ISO 本来也不进 Jellyfin 播放。所以它只查「不是空、不是全 0」，
#   不要求认得出容器 —— 写坏那种情况对 ISO 检测不出来，接受这个盲区。
_NO_MAGIC_EXT = {".iso"}
_CHECK_EXT = VIDEO_EXT | AUDIO_EXT | EBOOK_EXT


def _head_kind(head):
    """文件头像哪种容器；认不出来返回 ""。"""
    if not head:
        return ""
    for off, magic, name in _MEDIA_MAGIC:
        if head[off:off + len(magic)] == magic:
            return name
    # MPEG-TS / M2TS：同步字节 0x47 每隔 188（或 192）字节出现一次
    for start, step in ((0, 188), (4, 192)):
        if len(head) >= start + step * 2 + 1:
            if all(head[start + step * i] == 0x47 for i in range(3)):
                return "ts"
    # MP3 / AAC(ADTS) 帧同步：0xFFEx
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return "mp3"
    # MPEG-PS 的任意 start code（0x000001xx）：.mpg/.mpeg/.vob 的第一包不一定
    # 恰好是 pack header（BA），拷出来的片段可能从 B3（sequence）或 B9 起头。
    if head[:3] == b"\x00\x00\x01":
        return "mpeg"
    # MOBI / AZW3：偏移 60 处是 BOOKMOBI
    if head[60:68] == b"BOOKMOBI":
        return "mobi"
    return ""


def container_verdict(path):
    """(verdict, reason)：ok 可用 / pending 还没写完 / bad 文件头坏了。"""
    ext = os.path.splitext(str(path))[1].lower()
    if ext not in _CHECK_EXT:
        return "ok", ""
    try:
        st = os.stat(path)
    except OSError as exc:
        return "pending", f"读不出来（{type(exc).__name__}）"
    if st.st_size == 0:
        return "pending", "还是 0 字节"
    try:
        with open(path, "rb") as fh:
            head = fh.read(512)
    except OSError as exc:
        return "pending", f"读不出来（{type(exc).__name__}）"
    if not head.strip(b"\x00"):
        return "pending", "前 %d 字节全是 0（多半还没写完）" % len(head)
    kind = _head_kind(head)
    if not kind and ext in _NO_MAGIC_EXT:
        return "ok", ""      # ISO：只要求不是空文件/全 0（见 _NO_MAGIC_EXT 注释）
    if not kind:
        return "bad", "文件头不是任何已知容器（前 8 字节 %s）" % head[:8].hex(" ")
    if ext in VIDEO_EXT and kind in _DOC_KINDS:
        return "bad", f"扩展名是 {ext}，内容却是 {kind}"
    if ext in EBOOK_EXT and kind in _AV_KINDS:
        return "bad", f"扩展名是 {ext}，内容却是 {kind}"
    return "ok", ""


def _bad_map():
    """坏文件登记表：路径 → {name,size,reason,ts,first_ts}。"""
    d = _state.get("bad_files")
    if not isinstance(d, dict):
        d = {}
        _state["bad_files"] = d
    return d


def _note_bad(path, reason):
    """登记一个「头不对」的文件。

    ★ 同一个文件会被**每一轮扫描**（`SCAN_INTERVAL` 默认 1 秒）判一次，所以这里
    必须幂等：原因和大小都没变时只更新 ts，**不写盘、不打日志** —— 否则一份坏文件
    能让状态文件每秒重写一次、日志每秒刷一行（实测：一个 20KB 的假文件 8 秒刷了 17 行）。
    """
    key = str(path)
    now = time.time()
    with _lock:
        d = _bad_map()
        old = d.get(key) if isinstance(d.get(key), dict) else {}
        try:
            size = os.path.getsize(path)
        except OSError:
            size = int(old.get("size") or 0)
        if old and old.get("reason") == reason and int(old.get("size") or 0) == size:
            d[key]["ts"] = now
            return
        d[key] = {"name": os.path.basename(key), "size": size, "reason": reason,
                  "ts": now, "first_ts": float(old.get("first_ts") or now)}
        _save_state()
    print(f"[organizer] 文件头不对，拒绝入库：{os.path.basename(key)}（{reason}）", flush=True)


def gate_files(files):
    """入库前的闸门：返回 (可用文件, [(被拒文件, 原因)])。

    pending（0 字节 / 全 0 头）**静默跳过**，不登记、不告警 —— 那是还没下完，
    下一轮还会再看一次。只有「头认不出来」才算坏并登记到 bad_files。
    """
    good, rejected = [], []
    for p in files:
        verdict, reason = container_verdict(p)
        if verdict == "ok":
            good.append(p)
        elif verdict == "bad":
            _note_bad(p, reason)
            rejected.append((p, reason))
    return good, rejected


def bad_files():
    """给接口用的坏文件清单（按最近发现时间倒序）。"""
    with _lock:
        items = [dict(v, path=k) for k, v in _bad_map().items() if isinstance(v, dict)]
    items.sort(key=lambda x: -(x.get("ts") or 0))
    return items


def clear_bad(paths=None):
    """清掉坏文件登记（paths 为 None 时全清）。返回清掉的条数。"""
    with _lock:
        d = _bad_map()
        if paths is None:
            n = len(d)
            d.clear()
        else:
            keys = {str(p) for p in paths}
            keep = {k: v for k, v in d.items() if k not in keys}
            n = len(d) - len(keep)
            d.clear()
            d.update(keep)
        if n:
            _save_state()
    return n


# 附属文件：Jellyfin 刮削产物 / 字幕 / 海报。删掉视频后只剩这些的目录
# 在库里就是个空白条目，应当连目录一起清掉。
AUX_EXT = {".nfo", ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif",
           ".srt", ".ass", ".ssa", ".sub", ".idx", ".sup", ".vtt", ".smi",
           ".txt", ".xml", ".tbn", ".url", ".db", ".json", ".sfv", ".md5"}


def _only_aux(folder):
    """目录里除了附属文件什么都没有（没有视频，也没有别的子目录）。"""
    try:
        for e in os.scandir(folder):
            if e.is_dir():
                return False        # 还有子目录（Season 02 等），别动
            if os.path.splitext(e.name)[1].lower() not in AUX_EXT:
                return False        # 还有真文件，别动
        return True
    except OSError:
        return False


def _only_aux_deep(folder, depth=0):
    """递归版 _only_aux：整个目录树里没有任何非附属文件（也没有软链）。

    ★ 深度上限原来是 3，于是「下载失败留下的空壳」只要嵌套 4 层以上就永远清不掉：
      实测 H:/lib/media/other/2026精品收藏 …413V316P/精选情侣自拍 4/泄密/<空目录>
      在库里挂成 Jellyfin 的空白条目，开机清理一万次也扫不到它（du 为 0，纯空目录）。
      放宽到 8 层（和 delete_entries 里回收空壳的上限一致）—— 判据本来就不看深度，
      只看「有没有非附属文件/软链」，多层空目录没有任何风险。
    """
    if depth > 8:
        return False
    try:
        for e in os.scandir(folder):
            if e.is_symlink():
                return False        # 软链可能指向别处的真视频，别碰
            if e.is_dir():
                if not _only_aux_deep(e.path, depth + 1):
                    return False
            elif os.path.splitext(e.name)[1].lower() not in AUX_EXT:
                return False
        return True
    except OSError:
        return False


def cleanup_orphan_dirs():
    """清掉媒体库里只剩刮削残留的「空壳目录」。

    「在 Jellyfin 里删掉视频、nfo 和海报却留下了」是最常见的残渣：记录早就
    同步清掉了，目录还在库里挂着，显示成一个空白条目。
    条件卡得很死才动手：整个目录树里没有任何视频/软链，全是 nfo/海报/字幕。
    """
    if os.environ.get("CLEAN_ORPHAN_DIRS", "1") not in ("1", "true", "yes"):
        return []
    roots = [r for r in all_media_roots() if os.path.isdir(r)]
    known = set()
    with _lock:
        for rec in _state["organized"].values():
            if isinstance(rec, dict):
                for p in _media_targets(rec):
                    # ★ 保护的是「这条记录占用的整条祖先链」，不只是文件所在的那一层。
                    #   下面按 kind 根的**直接子目录**逐个判空壳，而剧集/BDMV 的
                    #   to 往往是 片名/Season 01/xxx.mkv —— 只记 dirname 的话
                    #   「片名」这一层不在 known 里：刚建好目录、链接还没落地的那一瞬间
                    #   就会被这里当空壳整棵删掉（实测 test_orphan_depth 第 5 项）。
                    d = os.path.dirname(p)
                    for _ in range(10):
                        if not d:
                            break
                        known.add(d)
                        if d in roots:
                            break
                        up = os.path.dirname(d)
                        if up == d:
                            break
                        d = up
    removed = []
    # ★ 必须扫所有盘的 kind 根：只扫 CAT_DIRS（d1）的话，d2 上「视频删了、
    #   nfo/海报还在」的空壳目录永远清不掉，Jellyfin 里一直挂着空白条目。
    # ★ 2026-11-26：这一层扫的是 kind 根的**直接子目录**，而用户分类根
    #   （adult/movies 这种）正好就在这一层 —— 它一旦「只剩附属文件/空了」，
    #   以前会被当空壳整棵删掉（连同别的记录的链接）。结构性目录一律跳过。
    struct = structural_roots()
    for root in all_media_roots():
        if not os.path.isdir(root):
            continue
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        for name in names:
            d = os.path.join(root, name)
            if not os.path.isdir(d) or os.path.islink(d) or d in known:
                continue
            if d in struct:
                continue        # 分类根是结构性的：空了也留着，绝不自动删
            if not _only_aux_deep(d):
                continue
            try:
                _fsdel_note(d, "清空壳目录（cleanup_orphan_dirs）")
                shutil.rmtree(d)
                removed.append(d)
            except OSError:
                pass
    return removed


_DIR_INO = {}            # 目录 -> (时间戳, {inode: 名字})；见 _dir_inodes()
_DIR_INO_TTL = 2.0


def _dir_inodes(parent):
    """某目录里「inode -> 名字」的快照（最多缓存 _DIR_INO_TTL 秒）。

    ★ 2026-11-26：hardlink() 原来为了「同目录已有同 inode 文件就跳过」这一步，
      对**每一个**要建链的文件都 `os.listdir(parent)` + 逐个 `os.stat`。
      合集包目录里有三千多个文件时，这就是 3573 × (listdir + 3573 次 stat) ——
      实测「移动」一次 110 秒，日志里 `POST /api/relocate 110674ms` 就是它。
      改成：`os.scandir` 一次拿全（DirEntry.inode() 在 Linux/9P 上直接来自
      dirent，不用额外 stat），结果缓存 2 秒，建链成功时**增量**写回。
      语义完全不变（仍然只回答「这个 inode 在这个目录里有没有名字」）。
    """
    now = time.time()
    hit = _DIR_INO.get(parent)
    if hit and now - hit[0] < _DIR_INO_TTL:
        return hit[1]
    idx = {}
    try:
        with os.scandir(parent) as it:
            for e in it:
                try:
                    idx[e.inode()] = e.name
                except OSError:
                    continue
    except OSError:
        return None
    _DIR_INO[parent] = (now, idx)
    return idx


def rebuild_links(keys=None, dry_run=True, limit=0):
    """把媒体库里**缺失**的文件，从下载区按记录重新链接回来。

    为什么需要它（两个真实场景）：
      · 换盘（docs/MIGRATE-TO-I.md）：硬链接不能跨卷，下载区复制到新盘之后，
        媒体库那一侧必须重建 —— 5330 个文件，`os.link` 一遍约 2–3 分钟；
      · 库侧被外部删掉（资源管理器、Jellyfin、误操作）：记录还在、下载区还在，
        但库内那一份没了，Jellyfin 里就整集消失。

    匹配方式：用记录里 `files[]` 的 `to` 反推「下载条目内的相对路径」
    （`_rec_prefix` + `_disk_rel`），**不用 basename** —— 合集包里
    `预览/GIF-115 (3).jpg` 这种同名文件一大堆，按名字配必然张冠李戴。

    安全边界：
      · 只建不删；`to` 已存在就跳过（不覆盖、不改内容）；
      · 大小对不上就跳过并计入 `mismatch`（宁可少修一个，也不把错的链进去）；
      · 同卷用 `os.link`（真正的硬链接、不占双份空间），跨卷退化成 `copy2` 并计数；
      · 全程持 `_lock`，与扫描/删除互斥。

    返回 {checked, exists, rebuilt, nosrc, mismatch, errors, dry_run, keys}。
    """
    out = {"checked": 0, "exists": 0, "rebuilt": 0, "nosrc": 0, "mismatch": 0,
           "copied": 0, "errors": [], "dry_run": bool(dry_run), "keys": 0}
    want = set(keys) if keys else None
    with _lock:
        items = [(k, v) for k, v in (_state["organized"] or {}).items()
                 if isinstance(v, dict)]
        for key, rec in items:
            if want is not None and key not in want:
                continue
            files = [f for f in (rec.get("files") or []) if isinstance(f, dict)]
            if not files:
                continue
            out["keys"] += 1
            prefix = _rec_prefix(files)
            dl_rel = _disk_rel(key) if os.path.isdir(key) else {}
            dl_idx = None
            for f in files:
                to = str(f.get("to") or "")
                if not to:
                    continue
                out["checked"] += 1
                if os.path.exists(to):
                    out["exists"] += 1
                    continue
                src = ""
                if prefix:
                    try:
                        rel = _norm_sep(os.path.relpath(to, prefix))
                    except (ValueError, OSError):
                        rel = ""
                    if rel:
                        src = dl_rel.get(rel) or ""
                if not src:
                    # 相对路径对不上（入库时改过名）→ 退回 basename，但只在唯一时才用
                    fr = str(f.get("from") or "")
                    if fr and os.path.isabs(fr) and os.path.isfile(fr):
                        src = fr
                    else:
                        if dl_idx is None:
                            dl_idx = _dl_index(key)
                        name = os.path.basename(fr or to)
                        hits = dl_idx.get(name) or []
                        src = hits[0] if len(hits) == 1 else ""
                if not src or not os.path.isfile(src):
                    out["nosrc"] += 1
                    continue
                want_size = int(f.get("size") or 0)
                try:
                    got = os.path.getsize(src)
                except OSError:
                    out["nosrc"] += 1
                    continue
                if want_size and got != want_size:
                    out["mismatch"] += 1
                    continue
                if dry_run:
                    out["rebuilt"] += 1
                    if limit and out["rebuilt"] >= limit:
                        return out
                    continue
                try:
                    d = os.path.dirname(to)
                    if d:
                        os.makedirs(d, exist_ok=True)
                    try:
                        os.link(src, to)
                    except OSError as exc:
                        # 跨卷（EXDEV / Windows 17）没有硬链接可用 → 复制一份，
                        # 并在结果里单独计数，让用户知道这份是副本不是链接。
                        if getattr(exc, "errno", None) in (18, 1) or getattr(exc, "winerror", None) == 17:
                            shutil.copy2(src, to)
                            out["copied"] += 1
                        else:
                            raise
                    out["rebuilt"] += 1
                except OSError as exc:
                    out["errors"].append("%s → %s：%s" % (src, to, exc))
                if limit and out["rebuilt"] >= limit:
                    return out
    return out


def hardlink(src, dst, force=False, why=None):
    """硬链接；跨盘时退化为复制。返回 linked/copied/exists/conflict/failed。

    why 传一个 dict 进来时，失败会把原因写进 why["error"]：调用方必须区分
    「目标被别人占着（conflict）」和「建链本身失败（ENOSPC/EACCES…）」——
    以前两者混成一个列表，磁盘满会被写成「目标重名、没进库」，用户照着改名也修不好。

    force=True 关掉「同目录已有同 inode 文件就跳过」这条优化。
    **改名场景必须用 force**：目标名和现有链接名不同、但 inode 相同，
    跳过的话新名字根本不会建出来，调用方以为建好了就去删旧的 —— 结果目标为空。
    硬链接多一个名字不占额外空间，改名时多建一个是对的。
    """
    if os.path.exists(dst):
        try:
            same = os.path.samefile(src, dst)
        except OSError:
            same = False
        # 同名但不同 inode = 真冲突（两个源文件抢同一个目标名）。
        # 以前这里一律返回 exists，调用方当成「已经建好了」，文件就这么静默丢了；
        # 现在单独标出来，入库记录里能看见、日志里会告警。
        return "exists" if same else "conflict"
    parent = os.path.dirname(dst)
    st_src = None
    if os.path.isdir(parent) and not force:
        try:
            st_src = os.stat(src)
            idx = _dir_inodes(parent)
            name = idx.get(st_src.st_ino) if idx else None
            if name:
                # ★ 缓存只当提示，必须确认那个名字现在还在、还是同一个 inode：
                #   文件刚被删掉时（摘链接、改名、回收）缓存里还留着它，直接信缓存
                #   会把「该补回来的链接」判成 exists 而不建 —— test_reclaim 的
                #   「两集的库内链接都补回来了」就是这么暴出来的。
                st2 = os.stat(os.path.join(parent, name))
                if st2.st_ino == st_src.st_ino and st2.st_dev == st_src.st_dev:
                    return "exists"
        except OSError:
            pass
    os.makedirs(parent, exist_ok=True)
    try:
        os.link(src, dst)
        hit = _DIR_INO.get(parent)
        if hit and st_src is not None:
            hit[1].setdefault(st_src.st_ino, os.path.basename(dst))
        return "linked"
    except FileExistsError:
        # 并发：刚判过 dst 不存在，另一个线程先建好了。看是不是同一个文件。
        try:
            return "exists" if os.path.samefile(src, dst) else "conflict"
        except OSError:
            return "conflict"
    except OSError as exc:
        # ★ 2026-11-21 并发实测：`os.link` 在 dst 已存在且与 src 同 inode 时抛的是
        #   `SameFileError`（不是 FileExistsError）。以前这里一律退化成 copy2，于是
        #   复制出一个**不同 inode 的副本**，而且并发的另一半会把它当失败写进台账。
        #   目标本来就是「链接已经存在」，直接当成功。
        if isinstance(exc, OSError) and type(exc).__name__ == "SameFileError":
            return "exists"
        try:
            if os.path.exists(dst) and os.path.samefile(src, dst):
                return "exists"
        except OSError:
            pass
        # ★ 2026-11-21（第三十六轮）：**只有跨卷才允许退化成复制**。
        #   以前这里对任何 OSError 都 copy2 —— 实测两种后果都很糟：
        #     · 并发移库时 Windows 上 `os.link` 会因「文件被占用 / unlink 挂起」
        #       抛 PermissionError，于是悄悄复制出一份**不同 inode 的副本**
        #       （20 GB 的剧集账上多占一倍空间，库里还多一个条目）；
        #     · 9p / USB 抖动时同样静默复制，而 qB 那边仍认为只有一份。
        #   跨卷（EXDEV）是唯一「复制是对的」的情形；其余一律如实失败，
        #   由调用方回滚并报错 —— 让用户看见，比静默多占几十 GB 好。
        if getattr(exc, "errno", None) == errno.EXDEV or getattr(exc, "winerror", None) == 17:
            print(f"[organizer] 跨卷（EXDEV），改用原子复制：{os.path.basename(src)} → "
                  f"{os.path.basename(dst)}（会多占一份空间）", flush=True)
            tmp_dst = dst + ".part.tmp"
            try:
                shutil.copy2(src, tmp_dst)
                os.replace(tmp_dst, dst)
                return "copied"
            except OSError as cexc:
                try:
                    if os.path.exists(tmp_dst):
                        os.remove(tmp_dst)
                except OSError:
                    pass
                print(f"[organizer] 跨卷复制失败 {os.path.basename(src)}: "
                      f"{type(cexc).__name__}: {cexc}", flush=True)
                if why is not None:
                    why["error"] = f"{type(cexc).__name__}: {cexc}"
                return "failed"
        print(f"[organizer] 建链接失败 {os.path.basename(src)}: "
              f"{type(exc).__name__}: {exc}", flush=True)
        if why is not None:
            why["error"] = f"{type(exc).__name__}: {exc}"
        return "failed"


# ---------------------------------------------------------------- 入库
# Windows 的「设备名」：不管带什么扩展名都不能当文件名（CON.mkv 一样失败），
# 而媒体库就落在 Windows 盘上 —— 片名恰好叫「CON」「NUL」时，整条入库永远失败。
_WIN_RESERVED = ({"CON", "PRN", "AUX", "NUL"}
                 | {"COM%d" % i for i in range(1, 10)}
                 | {"LPT%d" % i for i in range(1, 10)})
_NAME_MAX_BYTES = 200          # 255 是硬上限，留出「.part」「.tmp」这类后缀的余量


def _safe_name(s):
    """清理目录/文件名里的非法字符，并让结果在 Windows 上真的能建出来。

    除了 `\\/:*?"<>|`，还有三个 Windows 自己的坑（都实测会建目录失败/串库）：
      · CON / NUL / COM1 … 是设备名（带扩展名也算）→ 追加下划线；
      · 结尾的点和空格会被系统**静默剥掉**，「片名.」和「片名」会互相覆盖；
      · 单个名字超过 255 个 UTF-8 字节 → 直接 OSError（中文 3 字节一个字）。
    """
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", (s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    if not s.strip(". "):
        return ""
    s = s.strip(". ")
    if s.split(".")[0].strip().upper() in _WIN_RESERVED:
        s += "_"
    raw = s.encode("utf-8")
    if len(raw) > _NAME_MAX_BYTES:
        s = raw[:_NAME_MAX_BYTES].decode("utf-8", "ignore").strip(". ") or s[:20]
    return s


def _retitle(base, folder, video_stem):
    """把附属文件（字幕/音轨）改名成「片名 + 语言后缀 + 原扩展名」。

    主视频 `Transformers...TPTV.mkv` → `变形金刚 (2023).mkv`；
    同名字幕 `Transformers...TPTV.chs.srt` → `变形金刚 (2023).chs.srt`，
    语言后缀靠「stem 与主视频 stem 的公共前缀」切出来，切不出就只留扩展名。
    """
    stem, ext = os.path.splitext(base)
    tail = ""
    if video_stem and stem.lower().startswith(video_stem.lower()):
        tail = stem[len(video_stem):]
    if tail and not re.match(r"^[.\-_ ]", tail):
        tail = "." + tail        # 防止拼出「片名CHS」这种粘在一起的怪名字
    return f"{folder}{tail}{ext}"


# ------------------------------------------------------------ TMDB 剧名本地化
# 英文源（如 FSP DN）解出来的剧名是英文，直接建目录 Jellyfin 只能显示英文，
# 要等刮削才变中文。这里入库前用 TMDB 反查一次中文名 + tmdb_id，
# 目录直接用中文名，并把 tmdb_id 写进 tvshow.nfo，Jellyfin 无需猜。
_tmdb_cache = {}
_tmdb_fail_until = 0.0

# 缓存版本：**每次改「怎么认」的逻辑都要 +1**，否则历史错配会跟着复用一辈子。
# 这里存的是「一条片名 → 认成哪部剧」的结论，结论错了光改代码没用 ——
# tmdb_show() 先读缓存，读到旧结论就直接 return，新逻辑一次都不会跑到。
# 不用版本号清缓存，是因为那份文件里还有别的条目，整体删掉代价更大。
TMDB_CACHE_V = 2


def _load_tmdb_cache():
    global _tmdb_cache
    try:
        with open(TMDB_CACHE_FILE, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict):
            _tmdb_cache = d
    except (OSError, ValueError):
        _tmdb_cache = {}


def _save_tmdb_cache():
    with _io_lock:
        _atomic_json(TMDB_CACHE_FILE, _tmdb_cache)


def _tmdb_search(query, lang, media_type="tv", year=None):
    """search/{tv|movie} 一次；网络/解析失败返回 None（与「搜到了但没结果」区分开）。

    `year` 只对 movie 有效（TMDB 的 primary_release_year）。同名电影多的片名
    靠它一次过滤干净：`The Message` 有 183 条同名，加上 year=2009 就剩一条。
    """
    mt = "movie" if media_type in ("movie", "movies") else "tv"
    # ★ 走 _tmdb_get_json（连接池 + gzip + 重试），跟发现页 / 详情页同一条链路。
    #   以前这里每次 TMDB_OPENER.open 都是一次全新 TCP+TLS 握手。
    params = {"language": lang, "include_adult": "false", "query": query}
    if year and mt == "movie":
        params["year"] = str(year)
    data, _err = _tmdb_get_json("search/%s?%s" % (mt, _tmdb_qs(params)),
                                timeout=TMDB_TIMEOUT)
    if not isinstance(data, dict):
        return None
    res = data.get("results")
    return res if isinstance(res, list) else None


def _tmdb_detail(tid, lang="zh-CN"):
    """取单个剧的详情（用来把搜索结果里的英文名换成中文名）。

    ★ 走 _tmdb_get_json（连接池 + gzip + 重试）。
    """
    d, _err = _tmdb_get_json("tv/%s?%s" % (tid, _tmdb_qs({"language": lang})),
                             timeout=TMDB_TIMEOUT)
    return d if isinstance(d, dict) else None


# ---------------------------------------------------------------- TMDB 发现
# 与识别用途完全分开：这里只「浏览」，不参与入库判断，失败返回错误串而不抛。
# 缓存必须做在服务端 —— TMDB 免费 key 有速率限制（约 40 次/10 秒），前端拖动
# 评分滑杆、连点风格会连打请求，不限流很容易 429。
TMDB_DISC_TTL = int(os.environ.get("TMDB_DISC_TTL", "600"))     # 10 分钟
TMDB_DISC_MAX = 120
_tmdb_disc_cache = {}          # (kind,mode,sort,genre,lang,vote,page) -> (ts, payload)

# 排序键 → TMDB sort_by。★ 剧集的上映日期字段是 first_air_date，不是 release_date，
# 用错会让「上映日期」排序变成按字母序（TMDB 直接忽略非法 sort_by）。
_TMDB_SORT = {
    "movie": {"popularity": "popularity.desc",
              "date": "primary_release_date.desc",
              "rating": "vote_average.desc"},
    "tv": {"popularity": "popularity.desc",
           "date": "first_air_date.desc",
           "rating": "vote_average.desc"},
}


# ---------------------------------------------------------------- TMDB 连接池
# 为什么要有：api.themoviedb.org 每次新建连接要先付 TCP(~220ms) + TLS(532~1191ms)，
# 而一个 79KB 的详情响应体传输只要 ~700ms —— **握手占了单次请求一半以上**。
# urllib 的 build_opener().open() 不复用连接，这笔开销每次重付。
# 实测（同一 IP 连发 10 次 79KB 详情）：新建连接中位 ~2600ms → 复用后中位 ~885ms。
#
# 三条保险（缺一不可）：
#   ① TMDB_KEEPALIVE=0 一键关；配了 TMDB_PROXY 时自动关（代理链路口径不同）；
#   ② 连接异常（RemoteDisconnected / BadStatusLine / 握手超时）→ 丢弃并重建，
#      重建时 getaddrinfo 会重新 _pick()，**保留 tmdb_net 的 IP 换路能力**；
#   ③ 连续失败 KA_FAIL_LIMIT 次 → 永久降级回 urllib 原路径，
#      绝不让池子的 bug 把入库识别 / 发现页 / 详情页一起拖死。
TMDB_KEEPALIVE = os.environ.get("TMDB_KEEPALIVE", "1").lower() not in ("0", "false", "no", "")
TMDB_POOL_SIZE = max(1, int(os.environ.get("TMDB_POOL_SIZE", "8") or 8))
TMDB_POOL_IDLE = float(os.environ.get("TMDB_POOL_IDLE", "90"))  # 空闲超时就关，防被对端 RST
KA_FAIL_LIMIT = 5

_TMDB_HOST = "api.themoviedb.org"
_pool_lock = threading.Lock()
_pool_idle = {}                     # host -> [(conn, last_used_ts), ...]
# 配置层关闭（TMDB_KEEPALIVE=0 或走代理）永不自愈；运行期失败降级会自愈。
_KA_FORCED_OFF = (not TMDB_KEEPALIVE) or bool(TMDB_PROXY)
_ka_state = {"fail": 0, "off": _KA_FORCED_OFF, "off_ts": 0.0}
KA_RETRY_AFTER = 300.0              # 失败降级后 5 分钟再试一次（半开），别被一次抖动钉死
_ka_ssl = ssl.create_default_context()


def _ka_pool_get(host):
    """借一条空闲连接；没有可用的就返回 None（调用方负责新建）。

    借出即独占：http.client 一条连接同一时刻只能跑一个请求，
    所以必须「借—用—还」，不能让多线程共用同一条。
    """
    now = time.time()
    with _pool_lock:
        items = _pool_idle.get(host) or []
        while items:
            conn, ts = items.pop()
            sock = conn.sock
            if (sock is not None and sock.fileno() != -1
                    and now - ts <= TMDB_POOL_IDLE):
                return conn
            try:
                conn.close()
            except Exception:       # noqa: BLE001
                pass
    return None


def _ka_pool_put(host, conn):
    """归还一条可复用的连接；池已满就直接关掉（多出来的不攒）。"""
    with _pool_lock:
        items = _pool_idle.setdefault(host, [])
        if len(items) < TMDB_POOL_SIZE:
            items.append((conn, time.time()))
            return
    try:
        conn.close()
    except Exception:               # noqa: BLE001
        pass


def _ka_drop(host):
    """清空该 host 的空闲连接。失败后用 —— 同一 IP 上剩下的多半也坏了。"""
    with _pool_lock:
        items = _pool_idle.pop(host, [])
    for conn, _ in items:
        try:
            conn.close()
        except Exception:           # noqa: BLE001
            pass


def _ka_request(path_qs, timeout):
    """走连接池发一次 GET，返回 (dict|None, status)；网络层异常向上抛。

    status >= 400 时 dict 为 None，由调用方决定重不重试。
    """
    host = _TMDB_HOST
    path = "/3/" + path_qs
    conn = _ka_pool_get(host)
    if conn is not None:
        # ★ 借出的是 idle 连接，两个坑必须在这里堵掉：
        #   ① 对端可能已静默关掉它（CloudFront keep-alive 到点就断），而 fileno()
        #      依旧有效 → 直接发请求会一直阻塞到 socket 超时。实测偶发卡 6~10 秒，
        #      明细里就是「一个请求 2.7s、另一个 read timed out 6.3s」。
        #      用零超时 select 探一下：可读 = 有 FIN 或脏数据，这条不能再用。
        #   ② socket 超时是建连时写死的旧值，本次调用的 timeout 根本不会生效。
        sock = conn.sock
        dead = sock is None
        if not dead:
            try:
                dead = bool(select.select([sock], [], [], 0)[0])
            except Exception:       # noqa: BLE001
                dead = True
        if dead:
            try:
                conn.close()
            except Exception:       # noqa: BLE001
                pass
            conn = None
        elif timeout:
            try:
                sock.settimeout(timeout)
            except Exception:       # noqa: BLE001
                pass
    if conn is None:
        conn = http.client.HTTPSConnection(host, timeout=timeout, context=_ka_ssl)
        conn.connect()              # 这里走 tmdb_net 打过补丁的 getaddrinfo
    try:
        conn.request("GET", path, headers={
            "User-Agent": "find-helper/1.0",
            # ★ 必须开 gzip：credits 那份 JSON 明文 79KB，压缩后只要 20KB。
            #   实测同一连接上 中位 1133ms -> 735ms（传输占单次请求近一半）。
            "Accept-Encoding": "gzip",
        })
        resp = conn.getresponse()
        raw = resp.read()
        status = resp.status
        will_close = resp.will_close
        if will_close:
            conn.close()
            conn = None
        else:
            _ka_pool_put(host, conn)
            conn = None             # 已交出，别在 except 里重复关
        if status >= 400:
            return None, status
        if "gzip" in (resp.getheader("Content-Encoding") or "").lower():
            # 解压失败必须抛出去让上层重试 —— 吞掉的话 raw 是压缩数据，
            # json.loads 会失败，最后静默返回「成功但空」，比报错难查得多。
            raw = gzip.decompress(raw)
        try:
            d = json.loads(raw.decode("utf-8", "replace"))
        except Exception:           # noqa: BLE001
            return None, status
        return (d if isinstance(d, dict) else None), status
    except Exception:
        if conn is not None:
            try:
                conn.close()
            except Exception:       # noqa: BLE001
                pass
        raise


def _tmdb_get_json(path_qs, timeout=None, retries=3):
    """GET api.themoviedb.org/3/<path>?<qs>，返回 (dict|None, 错误串)。

    默认走连接池（省掉每次 0.5~1.2s 的 TCP+TLS 握手，实测 2.6s → 0.89s）；
    池子连续失败会自动降级回 urllib 原路径，见上面 TMDB_KEEPALIVE 那段的说明。

    ★ 必须重试：实测 6 个连续请求里 2 个抛 TimeoutError / SSL handshake
      timeout —— api.themoviedb.org 是多边缘 IP，单次成功率约 70%。
      重试前会清空连接池，逼下一次重建连接、由 tmdb_net 重新挑 IP。
      4xx **不重试**（key 错、路径错，重试一万次也一样）—— **只有 401/429 例外**：
      那说明是 key 的问题，换一把 key 重试一次是值得的（多 key 池，见文件开头）。
    """
    # ★ 多 key 的唯一注入点：调用方拼 URL 时带的 api_key 只是占位，这里按
    #   「当前该用的那把」覆盖掉；每次请求轮一把（摊开额度），401/429 马上标坏换人。
    key_used = tmdb_key_next()
    path_qs = tmdb_inject_key(path_qs, key_used)
    url = "https://api.themoviedb.org/3/" + path_qs
    # ★ 7 秒太长：实测 24 次连续请求 p50=248ms、p90=272ms，而失败的那批会一直
    #   挂到超时才断（max=7091ms，单次成功率只有 58%）。也就是说「慢」从来不是
    #   慢在正常请求上，而是慢在死连接上 —— 每次白等 7 秒，重试 3 次最坏 22 秒，
    #   前端看到的就是「榜单转圈十几秒」。压到 4 秒后最坏约 13 秒，且 99% 的正常
    #   请求（<300ms）完全不受影响。
    tmo = timeout or 4
    last = ""
    # 熔断器半开：运行期降级过一段时间再试一次，避免一次网络抖动把池子永久钉死
    if (_ka_state["off"] and not _KA_FORCED_OFF
            and time.time() - _ka_state["off_ts"] > KA_RETRY_AFTER):
        with _pool_lock:
            _ka_state["off"] = False
            _ka_state["fail"] = 0
            _ka_state["off_ts"] = 0.0
    for attempt in range(max(1, retries)):
        # ★ 首次尝试用短超时（2 秒），失败再给满额 4 秒（2026-11-11）：
        #   慢的从来不是正常请求（实测 p90=272ms），而是**已经死掉的 keep-alive 连接**
        #   —— 它会一直挂到超时才断。首次等 2 秒就能把死连接筛掉，重试再给足时间，
        #   最坏从 4+4+4=12 秒降到 2+4+4=10 秒，冷启动那一次明显快一截。
        t_at = min(tmo, 2.0) if attempt == 0 and tmo > 2.0 else tmo
        try:
            if not _ka_state["off"]:
                try:
                    d, status = _ka_request(path_qs, t_at)
                except Exception:           # noqa: BLE001 —— 池子这条路走不通
                    _ka_state["fail"] += 1
                    if _ka_state["fail"] >= KA_FAIL_LIMIT:
                        _ka_state["off"] = True
                        _ka_state["off_ts"] = time.time()
                        print("[tmdb] 连接池连续失败 %d 次，降级为每次新建连接"
                              % KA_FAIL_LIMIT, flush=True)
                    raise
                if status >= 400:
                    if status < 500:
                        _ka_state["fail"] = 0
                        # 401/429 = key 的问题，换一把还有救；其它 4xx 直接返回
                        if (status in (401, 429)
                                and tmdb_key_note_error(status, key_used)):
                            key_used = tmdb_key_next(skip=key_used)
                            path_qs = tmdb_inject_key(path_qs, key_used)
                            url = "https://api.themoviedb.org/3/" + path_qs
                            last = "HTTP %d" % status
                            continue
                        return None, "HTTP %d" % status   # 4xx 不重试
                    last = "HTTP %d" % status
                else:
                    _ka_state["fail"] = 0             # 成功即清零
                    return d, ""
            # 降级路径 / 5xx 之后的兜底：原来的 urllib 一次性连接
            req = urllib.request.Request(url, headers={"User-Agent": "find-helper/1.0"})
            with TMDB_OPENER.open(req, timeout=t_at) as resp:
                d = json.loads(resp.read().decode("utf-8", "replace"))
            return (d if isinstance(d, dict) else None), ""
        except urllib.error.HTTPError as exc:
            if 400 <= exc.code < 500:
                if (exc.code in (401, 429)
                        and tmdb_key_note_error(exc.code, key_used)):
                    key_used = tmdb_key_next(skip=key_used)
                    path_qs = tmdb_inject_key(path_qs, key_used)
                    url = "https://api.themoviedb.org/3/" + path_qs
                    last = "HTTP %d" % exc.code
                    continue
                return None, "HTTP %d" % exc.code
            last = "HTTP %d" % exc.code
        except Exception as exc:        # noqa: BLE001
            last = "%s: %s" % (type(exc).__name__, exc)
        if attempt + 1 < max(1, retries):
            _ka_drop(_TMDB_HOST)        # 清掉坏连接，逼重建时换 IP
            time.sleep(0.3 * (attempt + 1))
    return None, last


def _ka_warmup(delay=30.0):
    """启动后预热一条 TMDB 连接，让容器重启后的第一个请求不用付建连成本。

    为什么等 30 秒：finder 起来后 tmdb_net 要先跑一轮 IP 探测（实测约 21 秒），
    太早建连会挑到还没探过速的 IP，等于把坏 IP 塞进池子。
    ★ 只由 start() 起线程调用；模块导入时**绝不触发**（import organizer 必须无副作用）。
    """
    if _ka_state["off"]:
        return
    time.sleep(delay)
    if _ka_state["off"]:
        return
    try:
        conn = http.client.HTTPSConnection(_TMDB_HOST, timeout=8, context=_ka_ssl)
        conn.connect()                  # 只做 TCP+TLS，不发请求，不消耗 API 配额
        _ka_pool_put(_TMDB_HOST, conn)
        print("[tmdb] 连接池已预热 1 条（重启后首个请求走它）", flush=True)
    except Exception as exc:            # noqa: BLE001
        print("[tmdb] 连接池预热失败（不影响使用）: %s" % type(exc).__name__, flush=True)


def _tmdb_qs(params):
    """拼 query string，自动带 api_key / language，丢掉空值。"""
    p = {"api_key": TMDB_API_KEY, "language": "zh-CN"}
    for k, v in (params or {}).items():
        if v not in (None, "", 0):
            p[k] = v
    return urllib.parse.urlencode(p)


def lib_tmdb_index():
    """{tmdb_id: {"eps": n, "kind": k, "title": t}} —— 发现页「已在库」标记用。

    ★ 只读内存 `_state`，**绝不落盘**：这条路径不经过任何写操作，触发
      `_save_state()` 会把内存状态覆盖到磁盘，是删库级事故。
    集数用 max(1, len(files)) 累加 —— 整季单条记录的 files 里可能装很多集。
    """
    out = {}
    try:
        with _lock:
            items = list((_state.get("organized") or {}).items())
    except Exception:                   # noqa: BLE001
        return out
    for _k, v in items:
        if not isinstance(v, dict):
            continue
        m = v.get("meta") if isinstance(v.get("meta"), dict) else {}
        tid = str(m.get("tmdb_id") or "").strip()
        if not tid:
            continue
        rec = out.get(tid)
        if rec is None:
            rec = {"eps": 0, "kind": m.get("kind") or v.get("kind") or "",
                   "title": m.get("title") or ""}
            out[tid] = rec
        rec["eps"] += max(1, len(v.get("files") or []))
    return out


_DISC_MISS_LOCK = threading.Lock()          # 兼容旧引用（已不用于串行化）
_DISC_MISS_LOCKS = {}                       # ckey → Lock，按 key 单飞
_DISC_MISS_GUARD = threading.Lock()
_DISC_MISS_LOCKS_MAX = 256


def _disc_norm(kind, mode, sort, genre, lang, vote, page, query, count):
    """发现页参数归一化。**tmdb_discover（选哪把锁）和 _tmdb_discover_impl
    （查哪条缓存）必须用同一份归一化**，否则两边算出的 key 不一致，
    锁就形同虚设。"""
    k = "tv" if str(kind).lower() in ("tv", "tvshows", "series") else "movie"
    try:
        page = max(1, min(500, int(page)))
    except (TypeError, ValueError):
        page = 1
    try:
        vote = max(0.0, min(10.0, float(vote or 0)))
    except (TypeError, ValueError):
        vote = 0.0
    mode = str(mode).lower()
    if mode not in ("trending", "search"):
        mode = "discover"
    try:
        count = max(20, int(count))
    except (TypeError, ValueError):
        count = 20
    sort = str(sort or "")
    genre = str(genre or "")
    lang = str(lang or "")
    query = (query or "").strip()
    return (k, mode, sort, genre, lang, round(vote, 1), page, query, count)


def _disc_miss_lock(ckey):
    """取该 key 专属的单飞锁（同一页只算一次；**不同页不再互相排队**）。"""
    with _DISC_MISS_GUARD:
        lk = _DISC_MISS_LOCKS.get(ckey)
        if lk is None:
            if len(_DISC_MISS_LOCKS) >= _DISC_MISS_LOCKS_MAX:
                # 只清没人在用的，别把人正等着的锁删了
                for dead in [k for k, v in _DISC_MISS_LOCKS.items()
                             if not v.locked()]:
                    _DISC_MISS_LOCKS.pop(dead, None)
                    if len(_DISC_MISS_LOCKS) < _DISC_MISS_LOCKS_MAX:
                        break
            lk = threading.Lock()
            _DISC_MISS_LOCKS[ckey] = lk
        return lk


def tmdb_discover(kind="movie", mode="discover", sort="popularity",
                  genre="", lang="", vote=0.0, page=1, query="", count=20,
                  _warm=True, _force=False):
    """发现页入口：**同一条缓存键同一时刻只允许一个未命中在算**。

    ★ 为什么要有这道锁（第 58 轮实测）：发现页是「往下滚加载更多」，手机和电脑
      各开一个、或者手抖连点两下，都会并发打同一页。之前每个未命中都各自去问
      TMDB —— 一批是 4 个物理页，实测 **6 个并发 = 24 次请求**。共享的 TMDB key
      有速率限制，这种浪费直接换来 429（然后发现页整块空）。

    命中缓存只是 dict 查表 + 拷一份，串行化的代价在微秒级；真正省下的是
    「同一页被 N 个人同时要」时的 N× 请求。
    """
    ck = _disc_norm(kind, mode, sort, genre, lang, vote, page, query, count)
    now = time.time()
    hit = _tmdb_disc_cache.get(ck)
    fresh = bool(hit) and now - hit[0] < TMDB_DISC_TTL
    if _force or fresh:
        # 有新鲜结果 / 调用方明确要求重算：直接算（_force 的后台刷新自己控并发）
        lk = _disc_miss_lock(ck)
        if lk.acquire(timeout=25):
            try:
                return _tmdb_discover_impl(kind, mode, sort, genre, lang, vote,
                                           page, query, count, _warm, _force)
            finally:
                lk.release()
        return _tmdb_discover_impl(kind, mode, sort, genre, lang, vote, page,
                                   query, count, _warm, _force)

    # ★ 冷未命中必须有时间预算（2026-11-26 第 11 轮实盘）：TMDB 是共享 key、
    #   多边缘 IP，实测偶发单次请求挂到 10 秒（2+4+4 三次超时），一批 4 个物理页
    #   并发也要等到最慢那页；日志里出现过 `GET /api/discover 39046ms`。
    #   这种一次性的「冷」不该让浏览器干等：把计算放到后台线程里，最多等
    #   DISCOVER_BUDGET_SEC 秒，超时就先回一个 warming 占位（前端稍后自动重试），
    #   算完的结果会落进缓存，下一次请求就是毫秒级。
    with _DISC_INFLIGHT_LOCK:
        busy = ck in _DISC_INFLIGHT
        if not busy:
            _DISC_INFLIGHT.add(ck)
    if busy:
        if hit:                       # 过期值也比空屏强
            payload = dict(hit[1])
            payload["cached"] = True
            payload["stale"] = round(now - hit[0], 1)
            return payload
        return _disc_warming_stub(page)

    box = {}

    def _run():
        try:
            box["v"] = _tmdb_discover_impl(kind, mode, sort, genre, lang, vote,
                                           page, query, count, _warm, False)
        except Exception as exc:      # noqa: BLE001 后台算失败只记下来
            box["e"] = exc
        finally:
            with _DISC_INFLIGHT_LOCK:
                _DISC_INFLIGHT.discard(ck)

    th = threading.Thread(target=_run, name="discover-cold", daemon=True)
    th.start()
    th.join(DISCOVER_BUDGET_SEC)
    if "v" in box:
        return box["v"]
    if "e" in box:
        return {"error": "TMDB 请求失败：%s: %s" % (type(box["e"]).__name__, box["e"])}
    return _disc_warming_stub(page)   # 后台还在算，算完写缓存，前端稍后重试


# 冷未命中的时间预算：超过就先回占位，别让浏览器干等（见 tmdb_discover 注释）
DISCOVER_BUDGET_SEC = float(os.environ.get("DISCOVER_BUDGET_SEC", "8") or 8)
_DISC_INFLIGHT = set()
_DISC_INFLIGHT_LOCK = threading.Lock()


def _disc_warming_stub(page=1):
    """冷未命中还在算时先回这个：前端拿到 warming=True 就过两秒再来问。"""
    return {"items": [], "page": page, "total_pages": 0, "total_results": 0,
            "cached": False, "warming": True, "error": ""}


_DISC_BG = {"lock": threading.Lock(), "keys": set()}


def _disc_refresh_bg(k, mode, sort, genre, lang, vote, page, query, count):
    """发现页缓存过期后的后台重算（同一 key 只跑一个，避免翻页时惊群）。"""
    key = _disc_norm(k, mode, sort, genre, lang, vote, page, query, count)
    with _DISC_BG["lock"]:
        if key in _DISC_BG["keys"]:
            return
        _DISC_BG["keys"].add(key)

    def _run():
        try:
            # 走 tmdb_discover（串行化的未命中锁），不直接调 impl：
            # 后台重算与前台未命中必须共用同一道单飞闸门。
            # ★ _force=True：不加这个，重算会再撞上「过期 → 起后台重算」那条分支，
            #   于是永远只起线程、永远不算 —— 陈旧数据自我循环。
            tmdb_discover(kind=k, mode=mode, sort=sort, genre=genre, lang=lang,
                          vote=vote, page=page, query=query, count=count,
                          _warm=False, _force=True)
        except Exception as exc:            # noqa: BLE001 后台失败不打扰用户
            print(f"[tmdb] 发现页后台重算失败：{type(exc).__name__}: {exc}")
        finally:
            with _DISC_BG["lock"]:
                _DISC_BG["keys"].discard(key)

    threading.Thread(target=_run, name="disc-refresh", daemon=True).start()


def _tmdb_discover_impl(kind="movie", mode="discover", sort="popularity",
                        genre="", lang="", vote=0.0, page=1, query="", count=20,
                        _warm=True, _force=False):
    """发现页数据。成功返回
    {"items":[...], "page", "total_pages", "total_results", "cached", "error": ""}；
    失败返回 {"error": "原因"}。

    mode="trending" 走 /trending/{movie|tv}/week（近期热门，不吃筛选条件）；
    mode="discover" 走 /discover（按风格/语言/评分筛）；
    mode="search"  走 /search/multi（发现页搜索框：按片名搜电影+剧集混合结果）。

    ★ TMDB 列表类接口**强制每页 20 条、不可配置**（官方 staff 明确答复）。所以
      前端要「每页 80」只能靠这里聚合：`count` 每批返回多少条，默认 20。count>20
      时把 1 个逻辑页拆成 count/20 个物理页**并发**拉取再合并，`total_pages` 也按
      批重算，前端无需感知物理分页。

    ★ 按评分排序**必须**带 vote_count 门槛：TMDB 里「1 个人打 10 分」的冷门片
      有一大堆，不加门槛时 vote_average.desc 出来的全是没人看过的东西。
    """
    if not TMDB_API_KEY:
        return {"error": "未配置 TMDB_API_KEY"}
    # 每批条数：TMDB 每页 20，count 向上取整到 20 的整数倍，最少 20
    k, mode, sort, genre, lang, vote, page, query, count = _disc_norm(
        kind, mode, sort, genre, lang, vote, page, query, count)
    ckey = (k, mode, sort, genre, lang, vote, page, query, count)
    pages_per_batch = max(1, (count + 19) // 20)   # 80 → 4 个物理页
    now = time.time()
    hit = None if _force else _tmdb_disc_cache.get(ckey)
    if hit and now - hit[0] < TMDB_DISC_TTL:
        payload = dict(hit[1])
        payload["cached"] = True
        # 命中缓存也要预热下一页：发现页是连续翻的，第 N 页热不代表第 N+1 页热
        if _warm and payload.get("total_pages") and page < payload["total_pages"]:
            _warm_discover_next(k, mode, sort, genre, lang, vote, page + 1,
                                query, count)
        return payload
    if hit:
        # ★ 2026-11-26：过期了但手里有旧数据 → 先回旧的，后台重算（SWR）。
        #   以前过期就同步重算：一批 4 个物理页、每页最坏 8 秒超时，冷启动实测
        #   `GET /api/discover 25267ms` —— 打开首页要干等半分钟，正是「连不上服务器」
        #   那类观感的来源。发现页的内容是「热门推荐」，晚 30 秒更新毫无影响。
        payload = dict(hit[1])
        payload["cached"] = True
        payload["stale"] = round(now - hit[0], 1)
        _disc_refresh_bg(k, mode, sort, genre, lang, vote, page, query, count)
        return payload

    # 先构造「不含 page」的模板参数，再按物理页号并发请求
    if mode == "trending":
        path = "trending/%s/week" % k
        params = {}
    elif mode == "search":
        if not query:
            return {"error": "缺少搜索词"}
        path = "search/multi"
        params = {"query": query, "include_adult": "false"}
    else:
        sort_by = _TMDB_SORT[k].get(str(sort)) or _TMDB_SORT[k]["popularity"]
        # 评分排序要 200 票才信；其余排序 50 票兜底，滤掉 0 人评分的占位条目。
        # ★ 指定语言时必须放宽：TMDB 上中文剧集票数普遍很低 —— 实测「剧集 + 中文 +
        #   评分排序」在 200 票门槛下只剩 8 部，再加一个风格就是 0 条。门槛不降到
        #   50，「选中文 + 按评分」会永远空列表（看着像坏了，其实是门槛卡死）。
        min_votes = 200 if sort == "rating" else 50
        if str(lang or ""):
            min_votes = min(min_votes, 50)
        params = {"sort_by": sort_by, "vote_count.gte": min_votes}
        if genre:
            params["with_genres"] = genre
        if lang:
            params["with_original_language"] = lang
        if vote > 0:
            params["vote_average.gte"] = vote
        path = "discover/%s" % k

    # 逻辑页 → 物理页区间。逻辑第 1 批 = 物理页 1..pages_per_batch。
    # TMDB 只允许访问前 500 物理页，超出直接裁掉（去请求会 422）。
    first_phys = (page - 1) * pages_per_batch + 1
    phys_pages = [pp for pp in range(first_phys, first_phys + pages_per_batch)
                  if pp <= 500]

    def _fetch_one(pp):
        pp_params = dict(params)
        pp_params["page"] = pp
        return _tmdb_get_json(path + "?" + _tmdb_qs(pp_params))

    results, total_pages, total_results = [], 0, 0
    last_err = ""
    if not phys_pages:
        # 已越过 500 物理页边界，返回空结果让前端显示「没有更多」而不是报错
        return {"items": [], "page": page, "total_pages": min(
                    max(1, (500 + pages_per_batch - 1) // pages_per_batch), 500),
                "total_results": 0, "cached": False, "error": ""}
    if len(phys_pages) == 1:
        data, last_err = _fetch_one(phys_pages[0])
        if data:
            results = data.get("results") or []
            total_pages = int(data.get("total_pages") or 0)
            total_results = int(data.get("total_results") or 0)
    else:
        # 并发拉多个物理页；任一页失败不拖垮整批，记下错误、保留已成功的页。
        with ThreadPoolExecutor(max_workers=len(phys_pages)) as ex:
            for data, err in ex.map(_fetch_one, phys_pages):
                if err and not data:
                    last_err = last_err or err
                    continue
                if data:
                    results.extend(data.get("results") or [])
                    total_pages = max(total_pages, int(data.get("total_pages") or 0))
                    total_results = max(total_results,
                                        int(data.get("total_results") or 0))

    if not results and last_err:
        return {"error": "TMDB 请求失败：" + last_err}

    # total_pages 是物理页数。TMDB 硬性只允许访问前 500 物理页（超过回 422），
    # 所以逻辑页数也要卡在 500 物理页的范围内，否则前端会显示「还有下一页」、
    # 翻过去却 422。按批换算成逻辑页数给前端。
    physical_max = min(total_pages, 500) if total_pages else 0
    logical_pages = max(1, (physical_max + pages_per_batch - 1) // pages_per_batch) \
        if physical_max else 0

    lib = lib_tmdb_index()
    items = []
    for r in results:
        if not isinstance(r, dict):
            continue
        mt = r.get("media_type")
        if mt in ("person", "collection"):
            continue                    # trending 混合类型里会混进人物，直接丢
        ik = "tv" if (mt == "tv" or (not mt and k == "tv")) else "movie"
        tid = str(r.get("id") or "")
        title = (r.get("title") or r.get("name")
                 or r.get("original_title") or r.get("original_name") or "").strip()
        date = str(r.get("release_date") or r.get("first_air_date") or "")
        poster = r.get("poster_path")
        rec = lib.get(tid)
        items.append({
            "id": tid,
            "kind": ik,
            "title": title,
            "original": str(r.get("original_title") or r.get("original_name") or ""),
            "year": date[:4],
            "date": date,
            "vote": round(float(r.get("vote_average") or 0), 1),
            "votes": int(r.get("vote_count") or 0),
            "poster": ("https://image.tmdb.org/t/p/w342" + poster) if poster else "",
            "overview": str(r.get("overview") or "").strip(),
            "lang": str(r.get("original_language") or ""),
            "in_lib": bool(rec),
            "lib_eps": int(rec["eps"]) if rec else 0,
        })

    payload = {"items": items,
               "page": page,
               "total_pages": min(logical_pages, 500),
               "total_results": total_results,
               "cached": False, "error": ""}
    if len(_tmdb_disc_cache) >= TMDB_DISC_MAX:
        _tmdb_disc_cache.pop(next(iter(_tmdb_disc_cache)))
    _tmdb_disc_cache[ckey] = (now, payload)
    # ★ 顺手把「下一页」在后台预热（2026-11-11）：
    #   发现页滚到底会**自动**翻页（IntersectionObserver 直接点「加载更多」），
    #   而每一页都是新的物理页号 → 必然缓存未命中 → 2 个 TMDB 请求。
    #   冷连接时单次要等 4 秒超时再重试，实测整页 11~14 秒，用户体感就是「滚下去卡死」。
    #   提前拉好下一页，翻页时直接命中缓存（实测 2ms）。
    #   只预热一格、且同一组合同时只允许一个预热线程，不会滚雪球。
    if _warm and logical_pages and page < logical_pages:
        _warm_discover_next(k, mode, sort, genre, lang, vote, page + 1,
                            query, count)
    return payload


_DISC_WARM = {"lock": threading.Lock(), "keys": set(), "busy": 0}
DISC_WARM_MAX = int(os.environ.get("TMDB_DISC_WARM_MAX", "2"))


def _warm_discover_next(kind, mode, sort, genre, lang, vote, page, query, count):
    """后台预热下一页。失败静默（用户真翻到那一页时会自己重试）。"""
    ckey = (kind, mode, str(sort), str(genre), str(lang), round(vote, 1),
            page, query, count)
    with _DISC_WARM["lock"]:
        if ckey in _DISC_WARM["keys"]:
            return
        if _DISC_WARM["busy"] >= DISC_WARM_MAX:
            return
        hit = _tmdb_disc_cache.get(ckey)
        if hit and time.time() - hit[0] < TMDB_DISC_TTL:
            return                       # 已经热了，不用再拉
        _DISC_WARM["keys"].add(ckey)
        _DISC_WARM["busy"] += 1
        if len(_DISC_WARM["keys"]) > 200:
            _DISC_WARM["keys"].clear()

    def run():
        try:
            p = tmdb_discover(kind=kind, mode=mode, sort=sort, genre=genre,
                              lang=lang, vote=vote, page=page, query=query,
                              count=count, _warm=False)
            if p.get("error"):
                print("[tmdb] 预热第 %d 页失败：%s"
                      % (page, str(p.get("error"))[:80]), flush=True)
        except Exception as exc:         # noqa: BLE001  预热失败不影响任何人
            print("[tmdb] 预热第 %d 页异常：%r" % (page, exc), flush=True)
        finally:
            with _DISC_WARM["lock"]:
                _DISC_WARM["busy"] -= 1
                _DISC_WARM["keys"].discard(ckey)

    threading.Thread(target=run, name="disc-warm", daemon=True).start()


# 详情缓存：详情页字段（导演/演员/工作室…）不怎么变，10 分钟 TTL 足够。
TMDB_DETAIL_TTL = int(os.environ.get("TMDB_DETAIL_TTL", "600"))
_tmdb_detail_cache = {}        # (kind, tid) -> (ts, payload)


_DET_FLIGHT = {"lock": threading.Lock(), "wait": {}}


def tmdb_detail(tid, kind="movie"):
    """详情入口：**同一个 id 同一时刻只算一次**。

    ★ 为什么（第 59 轮实测）：`/api/detail` 与发现页的 `/api/tmdb/details` 预取
      都会并发要同一批 id —— 多开标签页、页面重连、滚动时前一批还没算完就又发
      一批。实测 4 个并发要同一批 10 个 id 时，TMDB 被问了 **17 次**（本该 10 次），
      60 个 id × 4 个标签就是几百次，共享 key 直接 429。

    做法与 `tmdb_discover()` 一致：第一个进来的算，其余等它算完直接命中缓存；
    等不到（对方挂了/超时 20 秒）就自己算，宁可重复也不卡。
    """
    k = "tv" if str(kind).lower() in ("tv", "tvshows", "series") else "movie"
    key = (k, str(tid or "").strip())
    ev = None
    owner = False
    if key[1]:
        with _DET_FLIGHT["lock"]:
            ev = _DET_FLIGHT["wait"].get(key)
            if ev is None:
                ev = threading.Event()
                _DET_FLIGHT["wait"][key] = ev
                owner = True
    if not owner:
        ev.wait(20)
        hit = _tmdb_detail_cache.get(key)
        if hit and time.time() - hit[0] < TMDB_DETAIL_TTL:
            payload = dict(hit[1])
            payload["cached"] = True
            return payload
    try:
        return _tmdb_detail_impl(tid, kind)
    finally:
        if owner:
            with _DET_FLIGHT["lock"]:
                _DET_FLIGHT["wait"].pop(key, None)
            ev.set()


def _tmdb_detail_impl(tid, kind="movie"):
    """发现页详情：取一部电影/剧的完整元数据，供 Jellyfin 风格详情页展示。

    走 /movie/{id} 或 /tv/{id} + `append_to_response=credits,images` —— credits
    一次带回导演/编剧/演员，images 带回 backdrop（横幅背景）和 logo，且 append
    不计入速率限制。返回 {"detail": {...}} 或 {"error": "原因"}。

    字段（与发现列表对齐 + 详情专属）：
      title/original/year/date/vote/votes/poster/backdrop/overview/lang
      runtime（电影分钟；剧集用单集时长 episode_run_time）
      genres / directors / writers / cast / studios / countries
      in_lib / lib_eps
    """
    if not TMDB_API_KEY:
        return {"error": "未配置 TMDB_API_KEY"}
    tid = str(tid or "").strip()
    if not tid:
        return {"error": "缺少 tid"}
    if not tid.isdigit():
        # TMDB 的 id 一律是数字。不拦的话 "abc" 会白跑一次外呼、回一句
        # 「TMDB 请求失败：HTTP 404」，把「参数错了」说成「TMDB 挂了」。
        return {"error": "TMDB id 必须是数字", "bad": True}
    k = "tv" if str(kind).lower() in ("tv", "tvshows", "series") else "movie"

    ckey = (k, tid)
    now = time.time()
    hit = _tmdb_detail_cache.get(ckey)
    if hit and now - hit[0] < TMDB_DETAIL_TTL:
        payload = dict(hit[1])
        payload["cached"] = True
        return payload

    params = {"append_to_response": "credits"}
    data, err = _tmdb_get_json("%s/%s" % (k, tid) + "?" + _tmdb_qs(params))
    degraded = False
    if err and "404" in str(err):
        # ★ TMDB 的边缘节点偶尔会有「子资源缺失」的数据不一致：实测
        #   /tv/312359?append_to_response=credits 连续 4 次返回真实 404
        #   （status_code 34），而裸 /tv/312359 正常 200、content_ratings 也正常。
        #   这种情况下 TMDB 会把整个 append 请求判 404，不重试就整页报错、
        #   海报简介全没。退回裸请求：少演员表，但海报/简介/季数都在。
        data, err = _tmdb_get_json("%s/%s" % (k, tid) + "?" + _tmdb_qs({}))
        degraded = True
    if err:
        return {"error": "TMDB 请求失败：" + err}
    if not data:
        return {"error": "TMDB 返回异常"}

    def _pick(names):
        return str(data.get(names[0]) or data.get(names[1]) or "")

    title = _pick(("title", "name"))
    original = _pick(("original_title", "original_name"))
    date = _pick(("release_date", "first_air_date"))

    # 时长：电影 runtime（分钟）；剧集用 episode_run_time 首个值（单集分钟）
    runtime = data.get("runtime") if k == "movie" else None
    if runtime in (None, 0) and k == "tv":
        ert = data.get("episode_run_time")
        if isinstance(ert, list) and ert:
            runtime = ert[0]

    credits = data.get("credits") if isinstance(data.get("credits"), dict) else {}
    crew = credits.get("crew") or []
    cast = credits.get("cast") or []

    def _crew_by(job):
        return [c.get("name") for c in crew
                if isinstance(c, dict) and c.get("job") == job and c.get("name")]

    genres = [g.get("name") for g in (data.get("genres") or [])
              if isinstance(g, dict) and g.get("name")]
    studios = sorted({c.get("name") for c in (data.get("production_companies") or [])
                      if isinstance(c, dict) and c.get("name")})
    countries = sorted({c for c in (data.get("production_countries") or [])
                        if isinstance(c, dict) and c.get("name")
                        for c in [c.get("name")] if c})
    cast_top = [{"name": a.get("name"), "character": a.get("character"),
                 "profile": ("https://image.tmdb.org/t/p/w185" + a["profile_path"])
                            if a.get("profile_path") else ""}
                for a in cast if isinstance(a, dict) and a.get("name")][:12]

    # 横幅背景：直接用官方 backdrop_path 字段（详情接口本就返回）。
    bd_path = data.get("backdrop_path")
    backdrop = ("https://image.tmdb.org/t/p/w1280" + bd_path) if bd_path else ""

    lib = lib_tmdb_index().get(tid)

    # 季概要（只有剧集有）。**不含分集**——分集要另打 /tv/{id}/season/{n}，
    # 按「点哪季才拉哪季」的节奏拉，避免一进详情就把 20 多季的剧拆成几十个请求。
    seasons = []
    if k == "tv":
        for s in (data.get("seasons") or []):
            if not isinstance(s, dict):
                continue
            sn = s.get("season_number")
            if sn is None:
                continue
            try:
                sn = int(sn)
            except (TypeError, ValueError):
                continue
            seasons.append({
                "n": sn,
                "name": str(s.get("name") or ("第 %d 季" % sn)),
                "eps": int(s.get("episode_count") or 0),
                "date": str(s.get("air_date") or ""),
                "poster": ("https://image.tmdb.org/t/p/w185" + s["poster_path"])
                          if s.get("poster_path") else "",
            })
        # 特别篇（第 0 季）排到最后：用户点开一部剧是来看正片的，权游的
        # Specials 有 300 条，摆第一位会让「分集」第一屏全是花絮。
        seasons.sort(key=lambda s: (1 if s["n"] == 0 else 0, s["n"]))

    payload = {"detail": {
        "id": tid, "kind": k, "title": title, "original": original,
        "year": date[:4], "date": date,
        "vote": round(float(data.get("vote_average") or 0), 1),
        "votes": int(data.get("vote_count") or 0),
        "runtime": int(runtime) if runtime else 0,
        "poster": ("https://image.tmdb.org/t/p/w500" + data["poster_path"])
                  if data.get("poster_path") else "",
        "backdrop": backdrop,
        "overview": str(data.get("overview") or "").strip(),
        "lang": str(data.get("original_language") or ""),
        "genres": genres,
        "directors": _crew_by("Director"),
        "writers": _crew_by("Writer") or _crew_by("Screenplay"),
        "cast": cast_top,
        "studios": studios,
        "countries": countries,
        "in_lib": bool(lib),
        "lib_eps": int(lib["eps"]) if lib else 0,
        "seasons": seasons,
        "degraded": degraded,
    }, "cached": False, "error": ""}
    if len(_tmdb_detail_cache) >= TMDB_DISC_MAX:
        _tmdb_detail_cache.pop(next(iter(_tmdb_detail_cache)))
    _tmdb_detail_cache[ckey] = (now, payload)
    return payload


# ---------------------------------------------------------------- 分集（季详情）
# /tv/{id}/season/{n} 一次返回整季所有集，不用一集一个请求。但每集都带完整的
# crew + guest_stars —— 实测海贼王 S21（197 集）原始 666 KB，砍掉这两个字段
# 后只有 170 KB；常规季番 100 KB → 2 KB。所以必须按需裁剪，只留前端要显示的。
TMDB_SEASON_TTL = int(os.environ.get("TMDB_SEASON_TTL", "1800"))   # 30 分钟
TMDB_SEASON_MAX = 200
_tmdb_season_cache = {}        # (tid, sn) -> (ts, payload)


def tmdb_season(tid, sn):
    """取某部剧某一季的分集列表，供详情页「分集」区块按需展开。

    只输出前端真正要显示的 6 个字段：集号 / 标题 / 播出日期 / 简介 / 剧照 / 时长。
    返回 {"season": {...}} 或 {"error": "原因"}。

    ★ 中文简介不是每集都有（TMDB 翻译滞后）：实测龙珠超 S1 只有 5/19 集有中文
    简介、4/19 有剧照，老剧（权游 S1）10/10 全有。前端必须把空值当正常情况显示
    「暂无简介」，不能留空行。
    """
    if not TMDB_API_KEY:
        return {"error": "未配置 TMDB_API_KEY"}
    tid = str(tid or "").strip()
    if not tid:
        return {"error": "缺少 tid"}
    if not tid.isdigit():
        return {"error": "TMDB id 必须是数字", "bad": True}
    try:
        sn = int(sn)
    except (TypeError, ValueError):
        return {"error": "季号必须是整数"}

    ckey = (tid, sn)
    now = time.time()
    hit = _tmdb_season_cache.get(ckey)
    if hit and now - hit[0] < TMDB_SEASON_TTL:
        payload = dict(hit[1])
        payload["cached"] = True
        return payload

    data, err = _tmdb_get_json("/tv/%s/season/%d?%s" % (tid, sn, _tmdb_qs({})))
    lang_fallback = False
    if err == "HTTP 404":
        # ★ TMDB 的坑（2026-11-05 实测）：**某季在请求语言下没有翻译时，接口直接回
        #   404，而不是回落英文**。实测 `tv/popular` 前 20 部有 4 部中招
        #   （1408 豪斯医生 / 1421 摩登家庭 / 1695 神探阿蒙 / 5920 超感神探）：
        #   同一部剧 S1 带 language=zh-CN → 404，去掉 language → 200 / 23 集。
        #   所以 404 不能直接报错，退一步拿「原文语言」的数据 —— 集号、日期、剧照
        #   完全一样，只有标题和简介变原文，总比点开「第 1 季」是一个红字好。
        data, err = _tmdb_get_json("/tv/%s/season/%d?api_key=%s" % (
            tid, sn, urllib.parse.quote(TMDB_API_KEY)))
        lang_fallback = not err
    if err:
        if err == "HTTP 404":
            return {"error": "TMDB 上没有这一季的数据（可能只有预告/花絮，未建分集）"}
        return {"error": "TMDB 请求失败：" + err}
    if not data:
        return {"error": "TMDB 返回异常"}

    eps = []
    for e in (data.get("episodes") or []):
        if not isinstance(e, dict):
            continue
        try:
            num = int(e.get("episode_number") or 0)
        except (TypeError, ValueError):
            num = 0
        still = e.get("still_path")
        eps.append({
            "e": num,
            "n": str(e.get("name") or ""),
            "d": str(e.get("air_date") or ""),
            "o": str(e.get("overview") or "").strip(),
            "s": ("https://image.tmdb.org/t/p/w300" + still) if still else "",
            "r": int(e.get("runtime") or 0) if e.get("runtime") else 0,
        })

    payload = {"season": {
        "id": tid, "n": sn,
        "name": str(data.get("name") or ("第 %d 季" % sn)),
        "overview": str(data.get("overview") or "").strip(),
        "date": str(data.get("air_date") or ""),
        "episodes": eps,
        "lang_fallback": lang_fallback,     # True = 该季无中文翻译，标题/简介是原文
    }, "cached": False, "error": ""}
    if len(_tmdb_season_cache) >= TMDB_SEASON_MAX:
        _tmdb_season_cache.pop(next(iter(_tmdb_season_cache)))
    _tmdb_season_cache[ckey] = (now, payload)
    return payload


# ---------------------------------------------------------------- 热门榜单
# TMDB 官方给了 9 个现成榜单，但**没有一个能直接当「中文用户的热门页」用**。
# 2026-11-04 实测各榜单首页 20 条的 original_language：
#   trending/all/day  中文 0/20（en 12、ko 2、es 2）
#   trending/all/week  中文 0/20
#   movie/popular     中文 0/20
#   tv/popular        中文 0/20（20 条全英文）
#   tv/top_rated      中文 0/20（en 9、ko 5、ja 4）
#   tv/airing_today   中文 2/20（还有南非/法语剧，全球一盘散沙）
# → 官方榜只能当「国际视野」，中文内容必须自己用 discover + with_original_language=zh
#   拉一个榜（实测 20/20 全是中文，质量也正常：捕风追影 / 轧戏 / 仙逆剧场版）。
#
# 所以：官方 7 个 + 自建 2 个华语榜，统一成同一个结构给前端。
HOT_BOARDS = {
    # id: (TMDB path, 类型, 额外参数)
    "trending_day": ("trending/all/day", "mixed", {}),
    "trending_week": ("trending/all/week", "mixed", {}),
    "now_playing": ("movie/now_playing", "movie", {"region": "CN"}),
    "upcoming": ("movie/upcoming", "movie", {"region": "CN"}),
    "movie_top": ("movie/top_rated", "movie", {}),
    "tv_popular": ("tv/popular", "tv", {}),
    "tv_top": ("tv/top_rated", "tv", {}),
    "tv_today": ("tv/airing_today", "tv", {}),
    # ★ 自建华语榜：vote_count.gte 门槛别省 —— 没有它，popularity.desc 会混进
    #   一堆 0 票的新条目（和发现页「1 人打 10 分」是同一个坑）。
    "zh_movie": ("discover/movie", "movie",
                 {"with_original_language": "zh", "sort_by": "popularity.desc",
                  "vote_count.gte": 10}),
    "zh_tv": ("discover/tv", "tv",
              {"with_original_language": "zh", "sort_by": "popularity.desc",
               "vote_count.gte": 10}),
}
TMDB_HOT_TTL = int(os.environ.get("TMDB_HOT_TTL", "600"))     # 10 分钟
TMDB_HOT_MAX = 200
_tmdb_hot_cache = {}           # (board, page) -> (ts, payload)

# 热门页冷未命中的时间预算（C2）：和发现页一个思路（见 tmdb_discover）。
# 一个榜单 = 1 次 TMDB 调用 + 一次本地库比对，正常 300ms 内；但 TMDB 走共享 key、
# 多边缘 IP，实测偶发挂到 10 秒（2+4+4 三次超时），一批板块 7 个榜串起来就是几十秒。
HOT_BUDGET_SEC = float(os.environ.get("HOT_BUDGET_SEC") or "8")
_HOT_INFLIGHT = set()          # 正在后台算的 (board, page)，保证同 key 只算一次
_HOT_INFLIGHT_LOCK = threading.Lock()


def _hot_claim(ckey):
    """抢「这个榜单由我来算」的名额，拿到返回 True。"""
    with _HOT_INFLIGHT_LOCK:
        if ckey in _HOT_INFLIGHT:
            return False
        _HOT_INFLIGHT.add(ckey)
        return True


def _hot_release(ckey):
    with _HOT_INFLIGHT_LOCK:
        _HOT_INFLIGHT.discard(ckey)


def _hot_warming_stub(board, page):
    return {"board": board, "items": [], "page": page,
            "warming": True, "cached": False, "error": ""}


def _hot_refresh_bg(board, page):
    """过期旧值已经在手：起一个线程去刷新，同 key 只有一个。"""
    ckey = (board, page)
    if not _hot_claim(ckey):
        return False

    def _run():
        try:
            _tmdb_hot_board_impl(board, page, _force=True)
        except Exception as exc:            # noqa: BLE001
            print("[tmdb-hot] 后台刷新失败 %s/%s: %s" % (board, page, exc))
        finally:
            _hot_release(ckey)

    threading.Thread(target=_run, name="hot-refresh-%s-%s" % (board, page),
                     daemon=True).start()
    return True


def tmdb_hot_board(board, page=1, _force=False):
    """取一个热门榜单（20 条），字段与发现列表对齐，前端可复用同一套卡片。

    返回 {"board":.., "items":[..], "page":.., "cached":.., "error":""}。

    三种路径（镜像 tmdb_discover 的 B16 方案）：
      ① 缓存新鲜 → 直接回；
      ② 有旧值但过期 → 立刻回旧值（带 stale 秒数）+ 后台刷新；
      ③ 从没算过 → 后台线程算，前台最多等 HOT_BUDGET_SEC（默认 8 秒），
         超时回 `warming: true` 的空壳，前端 2 秒后自动重问。
    """
    if not TMDB_API_KEY:
        return {"error": "未配置 TMDB_API_KEY"}
    b = str(board or "").strip()
    if b not in HOT_BOARDS:
        return {"error": "未知榜单：" + (b or "(空)")}
    try:
        page = max(1, min(500, int(page)))
    except (TypeError, ValueError):
        page = 1

    if _force:
        return _tmdb_hot_board_impl(b, page, _force=True)

    ckey = (b, page)
    now = time.time()
    hit = _tmdb_hot_cache.get(ckey)
    if hit and now - hit[0] < TMDB_HOT_TTL:
        payload = dict(hit[1])
        payload["cached"] = True
        return payload
    if hit:
        _hot_refresh_bg(b, page)
        payload = dict(hit[1])
        payload["cached"] = True
        payload["stale"] = int(now - hit[0])
        return payload

    # 冷未命中：预算内等，超时给占位
    if not _hot_claim(ckey):
        return _hot_warming_stub(b, page)
    done = threading.Event()

    def _run():
        try:
            _tmdb_hot_board_impl(b, page, _force=True)
        except Exception as exc:            # noqa: BLE001
            print("[tmdb-hot] 首次计算失败 %s/%s: %s" % (b, page, exc))
        finally:
            _hot_release(ckey)
            done.set()

    threading.Thread(target=_run, name="hot-warm-%s-%s" % (b, page),
                     daemon=True).start()
    done.wait(HOT_BUDGET_SEC)
    hit = _tmdb_hot_cache.get(ckey)
    if hit:
        payload = dict(hit[1])
        payload["cached"] = False
        return payload
    return _hot_warming_stub(b, page)


def _tmdb_hot_board_impl(board, page=1, _force=False):
    """真算一个热门榜单（拉 TMDB + 落缓存）。

    `_force=True` 时**跳过缓存读取**：后台刷新线程必须这么调，否则它又会撞上
    「缓存过期 → 起后台刷新」的分支，只起线程、永远算不完（B9 踩过的坑）。
    """
    if not TMDB_API_KEY:
        return {"error": "未配置 TMDB_API_KEY"}
    b = str(board or "").strip()
    if b not in HOT_BOARDS:
        return {"error": "未知榜单：" + (b or "(空)")}
    path, kind, extra = HOT_BOARDS[b]
    try:
        page = max(1, min(500, int(page)))
    except (TypeError, ValueError):
        page = 1

    ckey = (b, page)
    now = time.time()
    hit = None if _force else _tmdb_hot_cache.get(ckey)
    if hit and now - hit[0] < TMDB_HOT_TTL:
        payload = dict(hit[1])
        payload["cached"] = True
        return payload

    params = dict(extra)
    params["page"] = page
    data, err = _tmdb_get_json("%s?%s" % (path, _tmdb_qs(params)))
    if err:
        return {"error": "TMDB 请求失败：" + err}
    if not data:
        return {"error": "TMDB 返回异常"}

    lib = lib_tmdb_index()
    items = []
    for r in (data.get("results") or []):
        if not isinstance(r, dict):
            continue
        ik = kind
        if ik == "mixed":
            mt = r.get("media_type")
            if mt not in ("movie", "tv"):
                continue        # trending 里会混进 person / collection，直接丢
            ik = mt
        tid = str(r.get("id") or "")
        title = (r.get("title") or r.get("name")
                 or r.get("original_title") or r.get("original_name") or "").strip()
        date = str(r.get("release_date") or r.get("first_air_date") or "")
        poster = r.get("poster_path")
        bd = r.get("backdrop_path")
        rec = lib.get(tid)
        items.append({
            "id": tid,
            "kind": ik,
            "title": title,
            "original": str(r.get("original_title") or r.get("original_name") or ""),
            "year": date[:4],
            "date": date,
            "vote": round(float(r.get("vote_average") or 0), 1),
            "votes": int(r.get("vote_count") or 0),
            "poster": ("https://image.tmdb.org/t/p/w342" + poster) if poster else "",
            "backdrop": ("https://image.tmdb.org/t/p/w780" + bd) if bd else "",
            "overview": str(r.get("overview") or "").strip(),
            "lang": str(r.get("original_language") or ""),
            "in_lib": bool(rec),
            "lib_eps": int(rec["eps"]) if rec else 0,
        })

    payload = {"board": b, "items": items, "page": page,
               "total_pages": int(data.get("total_pages") or 0),
               "cached": False, "error": ""}
    if len(_tmdb_hot_cache) >= TMDB_HOT_MAX:
        _tmdb_hot_cache.pop(next(iter(_tmdb_hot_cache)))
    _tmdb_hot_cache[ckey] = (now, payload)
    return payload


def _tmdb_score(query, names):
    """查询名与候选名（可能有多个语言的别名）的最大相似度，防止同名错配。"""
    q = _norm(query)
    if not q:
        return 0.0
    best = 0.0
    for cand in names:
        c = _norm(cand or "")
        if not c:
            continue
        if c == q:
            return 1.0
        r = difflib.SequenceMatcher(None, q, c).ratio()
        if q in c or c in q:
            r = max(r, 0.9)
        best = max(best, r)
    return best


# ------------------------------------------------- 下载落点分类
# 目标：finder 下载时也落到 downloads/<类型>/<细分>（tv/国漫），与
# 媒体库分类完全一致，而不是只落 downloads/tv。判定规则见下方 _classify_tv / _classify_movie
# （/app/app/application/classification/configuration.py 的 _build_builtin_*_rules，
# 优先级 first_match），数据源同样是 TMDB：
#   genre_ids + origin_country（剧）/ original_language（电影）。
# 这套规则原本来自外部服务的内置实现（配置里没有可比对的标签，规则写死在
# 它代码里），现在已固化成本模块自己的逻辑，改这里就等于改分类行为。
_TMDB_GENRE = {"animation": 16, "documentary": 99, "kids": 10762,
               "reality": 10764, "talk": 10767}
_CN_REGION = {"CN", "TW", "HK"}
_WEST_REGION = {"US", "CA", "FR", "GB", "DE", "ES", "IT", "NL", "PT", "RU",
                "IE", "BE", "CH", "AT", "SE", "NO", "DK", "FI", "IS", "PL",
                "CZ", "HU", "GR", "RO", "UA"}
_ASIA_REGION = {"JP", "KP", "KR", "TH", "IN", "SG"}
_ZH_LANGS = {"zh", "cn", "bo", "za"}

_classify_cache = {}
CLASSIFY_CACHE_FILE = os.path.join(STATE_DIR, "classify_cache.json")
_classify_fail_until = 0.0


def _load_classify_cache():
    global _classify_cache
    try:
        with open(CLASSIFY_CACHE_FILE, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict):
            _classify_cache = d
    except (OSError, ValueError):
        _classify_cache = {}


def _save_classify_cache():
    with _io_lock:
        _atomic_json(CLASSIFY_CACHE_FILE, _classify_cache)


def _as_genre_set(genre_ids):
    out = set()
    for x in genre_ids or []:
        try:
            out.add(int(x))
        except (TypeError, ValueError):
            continue
    return out


def _classify_tv(genre_ids, countries):
    """剧集 → 分类叶子名。优先级与内置规则一致（first_match）。"""
    g = _as_genre_set(genre_ids)
    c = {str(x).upper() for x in (countries or [])}
    if _TMDB_GENRE["animation"] in g and c & _CN_REGION:
        return "国漫"
    if _TMDB_GENRE["animation"] in g and "JP" in c:
        return "日番"
    if _TMDB_GENRE["animation"] in g:
        return "其他动画"
    if _TMDB_GENRE["documentary"] in g:
        return "纪录片"
    if _TMDB_GENRE["kids"] in g:
        return "儿童"
    if g & {_TMDB_GENRE["reality"], _TMDB_GENRE["talk"]}:
        return "综艺"
    if c & _CN_REGION:
        return "国产剧"
    if c & _WEST_REGION:
        return "欧美剧"
    if c & _ASIA_REGION:
        return "亚洲剧"
    return "未分类"


def _classify_movie(genre_ids, lang):
    """电影 → 分类叶子名。优先级：动画 > 华语 > 外语。"""
    g = _as_genre_set(genre_ids)
    if _TMDB_GENRE["animation"] in g:
        return "动画电影"
    if (lang or "").lower() in _ZH_LANGS:
        return "华语电影"
    if lang:
        return "外语电影"
    return "未分类"


def classify_leaf(name, kind="tv"):
    """剧名/片名 → 分类叶子名（国漫/日番/华语电影…）。

    只做「这是哪一类」这一件事，识别不出/服务不可达返回 None，由调用方回落。
    结果落盘缓存，同一名字不会重复请求（点下载只多一次网络往返，之后走缓存）。
    """
    global _classify_fail_until
    if not TMDB_API_KEY:
        return None
    if kind in ("movie", "movies"):
        mt = "movie"
    elif kind in ("tv", "anime"):
        mt = "tv"
    else:
        # 音乐/图书：音乐/图书没有题材规则（只有 Album/EP/Single 这类载体分类），
        # 查 TMDB 判不出来，白耗一次请求，直接放弃让调用方退回一层目录。
        return None
    base = re.sub(r"[^\w]+", "", (name or "").lower())
    if len(base) < 3:
        return None
    # 缓存 key 带媒体类型前缀：同名电影/剧集不能互相污染
    key = mt + ":" + base
    if key in _classify_cache:
        return _classify_cache[key] or None
    if time.time() < _classify_fail_until:
        return None

    best, best_score = None, 0.0
    for lang in ("zh-CN", "en-US"):
        res = _tmdb_search(name, lang, mt)
        if res is None:                 # 网络失败：整轮放弃，短暂冷却避免逐条超时
            _classify_fail_until = time.time() + 60
            return None
        for it in res:
            if not isinstance(it, dict):
                continue
            names = [it.get("name") or it.get("title") or "",
                     it.get("original_name") or it.get("original_title") or ""]
            s = _tmdb_score(name, names)
            if s > best_score:
                best_score, best = s, it

    leaf = None
    # 0.6 阈值：防止同名无关条目（纪录片/花絮）被错认后落错目录。
    # 认错了比不认更糟——打错分类会让文件进错媒体库。
    if best is not None and best_score >= 0.6:
        if mt == "tv":
            leaf = _classify_tv(best.get("genre_ids"), best.get("origin_country"))
        else:
            leaf = _classify_movie(best.get("genre_ids"),
                                   best.get("original_language"))
    _classify_cache[key] = leaf or ""
    _save_classify_cache()
    return leaf


_ADULT_ANIME_RE = re.compile(r"(?:里番|裏番|hentai|h[-_ ]?anime|动画|動畫|动漫|動漫|OVA)", re.I)
_ADULT_OF_RE = re.compile(r"(?:onlyfans|fansly|myclub|myfans|fantia|candfans)", re.I)


def classify_adult_leaf(name, source_cat=None):
    """成人资源智能二级分类（零网络请求）：
      1. 含合法番号 或 站内标签为有码/无码/AV → movies（进番号影片墙）
      2. H-动漫 / 里番 → 里番
      3. OnlyFans / Fansly / 写真 → OnlyFans
      4. 其余 → 默认成人子目录（ShortVideo 等）
    """
    src = str(source_cat or "").strip()
    title = str(name or "").strip()
    if src in ("H-动漫", "里番", "动漫", "动画") or _ADULT_ANIME_RE.search(title):
        return "里番"
    if _ADULT_OF_RE.search(title) or src in ("写真影集", "写真图集", "OnlyFans"):
        return "OnlyFans"
    if src in ("有码", "无码", "AV", "movies"):
        return "movies"
    if jav_meta and title and jav_meta.extract_code(title):
        return "movies"
    return ADULT_DEFAULT_SUB or "ShortVideo"


def dl_target(kind, leaf=None, name=None):
    """算出下载落点目录（downloads 下的相对路径）。

    规则（顺序不能改）：
      ① 若 leaf 已带 `kind/` 前缀（如前端传 `adult/movies` / `tv/日番`），先剥离前缀；
      ② 叶子缺失或只是「未分类/其他」→ 成人走 classify_adult_leaf，影视走 classify_leaf；
      ③ 拼出 kind/leaf，**必须已在分类注册表里**才用；
      ④ 否则退回 kind（一层）。
    ★ 任何情况下都不会返回未注册目录 —— 未注册会落到 media/other，
      Jellyfin 直接看不见，等于白下。这是硬约束。
    """
    kind = (kind or "").strip().strip("/")
    if kind not in KIND_DIRS:
        return DEFAULT_KIND
    leaf = (leaf or "").strip().strip("/")
    if leaf == kind:
        leaf = ""
    elif leaf.startswith(kind + "/"):
        leaf = leaf[len(kind) + 1:].strip("/")
    if (not leaf) or leaf in ("未分类", "其他"):
        if kind == "adult":
            leaf = classify_adult_leaf(name)
        else:
            got = classify_leaf(name, kind) if name else None
            if got:
                leaf = got
    if leaf and cat_kind(kind + "/" + leaf) is not None:
        return kind + "/" + leaf
    return kind


# ------------------------------------------------------ TMDB 别名词表
# 名字对不上时，**加一条别名比调打分权重有效**：打分只能在已经返回的结果里挑，
# 而这里的问题是「用原词根本搜不到正确结果」。
#
# 实测（2026-10-31）：「海贼王」在 TMDB 简体中文里的正式片名是「航海王」(37854)。
# 拿「海贼王」搜 zh-CN 和 en-US，**37854 都不在返回列表里**，第一条是
# 106480《海贼王女》(Fena: Pirate Princess) —— 查询名是候选名的前缀，
# 被 `_tmdb_score` 的「包含即 0.9」判成高度相似，于是整部 One Piece 的每一集
# 都会被写进「海贼王女」的目录。这种错配调权重救不回来（正确结果不在候选池），
# 只能换词再搜。
#
# 内置几条实测过的，其余走 data/.finder/tmdb_alias.json 热加载（改完不用重启）：
#   {"某剧": ["官方译名", "English Title"]}
# 键与值都会归一化（去空格标点、转小写）后比较，所以「海贼王」「海賊王」都能命中。
TMDB_ALIAS_FILE = os.path.join(STATE_DIR, "tmdb_alias.json")
_ALIAS_BUILTIN = {
    "海贼王": ("One Piece",),
    "航海王": ("One Piece",),
    "ワンピース": ("One Piece",),
}
_alias_state = {"key": None, "map": {}}


def _alias_key(s):
    """别名表的归一化键。与 tmdb_show 的缓存 key 同规则：日文假名要保留，
    否则「ワンピース」和无数条纯符号的脏名字会撞成同一个空串。"""
    return re.sub(r"[^0-9a-z\u3400-\u9fff\uf900-\ufaff]+", "", (s or "").lower())


def _aliases():
    """归一化名 → 候选查询词元组。文件变了自动重载（按 mtime + size 判断）。"""
    try:
        st = os.stat(TMDB_ALIAS_FILE)
        key = (st.st_mtime, st.st_size)
    except OSError:
        key = None
    with _lock:
        if key is not None and key == _alias_state["key"]:
            return _alias_state["map"]
        if key is None and _alias_state["key"] is None and _alias_state["map"]:
            return _alias_state["map"]

    table = {_alias_key(k): tuple(v) for k, v in _ALIAS_BUILTIN.items()}
    if key:
        try:
            with open(TMDB_ALIAS_FILE, "r", encoding="utf-8") as fh:
                extra = json.load(fh)
        except (OSError, ValueError):
            extra = {}      # 文件写坏了就只用内置表，绝不因为一条别名影响入库
        if isinstance(extra, dict):
            for name, vals in extra.items():
                if isinstance(vals, str):
                    vals = [vals]
                words = tuple(x.strip() for x in (vals or [])
                              if isinstance(x, str) and x.strip())
                k = _alias_key(name)
                if k and words:
                    table[k] = words

    with _lock:
        _alias_state["key"] = key
        _alias_state["map"] = table
    return table


def _show_candidates(name):
    """把 `show` 拆成「从长到短」的候选查询词，供 tmdb_show 逐级回退。

    顺序有讲究：先试整串（最精确，能区分同名衍生剧），失败了再截短。
    中英混排的名字要额外先试**纯中文那段** —— 「中文名在前、英文副标题在后」
    是这个片源库里的常态，而且英文部分常被发布组写坏（`tommortality`），
    整串喂给 TMDB 会直接 0 条。

    ★ 别名（`_aliases`）排在最前面：命中别名说明「这个叫法在 TMDB 里搜不到
      正确结果」，必须先用权威译名查。原词保留在后面兜底 —— 别名也可能过时，
      但那种情况至少还能落回原词，不会比不带别名时更差。
    """
    name = (name or "").strip()
    if not name:
        return []
    out = []
    alias = _aliases().get(_alias_key(name))
    if alias:
        out.extend(alias)
    if name not in out:
        out.append(name)
    parts = name.split()
    if len(parts) > 1:
        head = []
        for p in parts:
            if re.search(r"[\u4e00-\u9fff\u3040-\u30ff]", p):
                head.append(p)
            else:
                break
        if head and len(head) < len(parts):
            q = " ".join(head)
            if q not in out:
                out.append(q)
        for k in (3, 2, 1):
            if len(parts) > k:
                q = " ".join(parts[:k])
                if q not in out:
                    out.append(q)
    return out


def _tmdb_show_query(q):
    """查一次剧集；返回 (info, answered)。

    `answered=False` 专指**网络层失败**，调用方据此决定是「换词再试」
    还是「整体冷却」—— 这两种情况必须区分开，否则一次超时会把整轮扫描拖死。
    """
    merged, answered = {}, False
    for lang in ("en-US", "zh-CN"):
        res = _tmdb_search(q, lang)
        if res is None:
            continue
        answered = True
        for it in res[:20]:
            if not isinstance(it, dict) or not it.get("id"):
                continue
            slot = merged.setdefault(it["id"], {"item": it, "names": []})
            for k in ("name", "original_name"):
                v = (it.get(k) or "").strip()
                if v and v not in slot["names"]:
                    slot["names"].append(v)
    if not answered:
        return None, False

    best_id, best_score = None, 0.0
    for tid, slot in merged.items():
        score = _tmdb_score(q, slot["names"]) \
            + min(float(slot["item"].get("popularity") or 0) / 500.0, 0.1)
        if score > best_score:
            best_id, best_score = tid, score
    if not best_id or best_score < 0.62:
        return None, True

    base = merged[best_id]["item"]
    detail = _tmdb_detail(best_id, "zh-CN") or {}
    zh = (detail.get("name") or "").strip()
    orig = (detail.get("original_name") or base.get("original_name") or "").strip()
    first = detail.get("first_air_date") or base.get("first_air_date") or ""
    return {
        "title": zh or (base.get("name") or "").strip(),
        "original": orig,
        "year": first[:4] if first else "",
        "tmdb_id": str(best_id),
        "poster": ("https://image.tmdb.org/t/p/w500" + detail["poster_path"])
                  if detail.get("poster_path") else "",
    }, True


def tmdb_show(name):
    """按剧名查 TMDB，返回 {title, original, year, tmdb_id}；查不到返回 None。

    - 中英各搜一次再按 id 合并：英文源给的是 a.k.a. 英文名，只搜 zh-CN 时
      TMDB 返回的 name 全是中文，跟查询词打不上分（会误判为不相关）
    - 选中后再拉一次 zh-CN 详情，把 title 换成中文译名
    - 相似度 0.62 以下视为不相关，宁可不改也不改错
    - 结果落盘 tmdb_cache.json，重扫/重整理不重复请求网络

    ★ 查询词逐级回退（`_show_candidates`）。`parse_episode` 切出来的 show
      常带英文副标题，而且拼写会被发布组写坏 —— 实测「凡人修仙传 A Record
      of Mortal s Journey tommortality」整串搜 TMDB 是 0 条，截成
      「凡人修仙传」一次就中（106449）。以前这类脏名字会一路走到归 other，
      文件在 Jellyfin 里直接消失。
    """
    global _tmdb_fail_until
    # 缓存 key 用 Unicode 感知归一化：日文假名/韩文也要保留，否则不同剧会撞 key
    key = re.sub(r"[^\w]+", "", (name or "").lower())
    if not key:
        return None
    hit = _tmdb_cache.get(key)
    if isinstance(hit, dict) and hit.get("_v") == TMDB_CACHE_V:
        # 空 dict = 查过但没结果，不再重复请求；版本不符 = 旧结论，当没查过
        return {k: v for k, v in hit.items() if not k.startswith("_")} or None
    if not TMDB_API_KEY:
        return None
    if time.time() < _tmdb_fail_until:
        return None

    info, answered = None, False
    for q in _show_candidates(name):
        info, answered = _tmdb_show_query(q)
        if info:
            break
        if not answered:        # 网络层失败：换词也没用，冷却别拖慢扫描
            _tmdb_fail_until = time.time() + 600
            break

    # ★ answered=False 是「网络没通、根本没拿到答案」，不是「TMDB 说没这部剧」。
    #   以前这里不区分，照样写 {"_v":2} 进缓存 —— 之后每次调用都在缓存里命中
    #   None，连 600 秒冷却都不用等，也永远不会再查，这部剧就被**永久**钉成
    #   「查不到」，而且空结果会污染所有同名条目。_tmdb_movie 那边就是这么判的。
    if info is None and not answered:
        return None

    with _lock:
        _tmdb_cache[key] = (dict(info, _v=TMDB_CACHE_V) if info
                            else {"_v": TMDB_CACHE_V})
        _save_tmdb_cache()
    return info




_CUT_TAGS = re.compile(
    r"(?i)\b(2160p|1080p|1080i|720p|576p|480p|4k|uhd|blu-?ray|bdrip|brrip|web-?dl|"
    r"webrip|hdtv|dvdrip|dvd|remux|hdr|x26[45]|h\.?26[45]|hevc|avc|xvid|divx|"
    r"aac|ac3|eac3|ddp?|dts|truehd|flac|10bit|8bit|hdr10|sdr|proper|repack|"
    r"internal|complete|multi|chs|cht|gb|big5)\b")


def _query_name(name):
    """原始文件名/目录名 → 能拿去 TMDB 搜的短查询（去掉分辨率、编码、年份、组名）。

    直接用 `片名.2024.1080p.BluRay.x265-GRP` 搜 TMDB 基本搜不到 —— 关键词太多，
    相似度被稀释。这里砍到只剩片名，是「根目录条目能不能认出类型」的关键一步。
    """
    s = os.path.splitext(name)[0]
    s = re.sub(r"[\[\]\(\)【】{}]", " ", s)
    s = s.replace(".", " ").replace("_", " ")
    m = _CUT_TAGS.search(s)
    if m:
        s = s[:m.start()]
    s = re.sub(r"\b(19|20)\d{2}\b", " ", s)          # 年份对搜索没帮助，反而拉低相似度
    s = re.sub(r"\s+", " ", s).strip(" -~")
    return s.strip()


# 明显不是片名的文件名主干：海报 / 封面 / 截图 / 分卷卷号。
# 它们拿去搜 TMDB 会命中同名电影 —— "P2" 是 2007 年的恐怖片，"CD1" 也不是片名。
# ★ 2026-11-25 实测事故：一份 onlyfans 合集（内部只有 p/P1.jpg、p/P2.jpg 两张图）
#   被认出成电影 "P2"，整包按电影入库到 media/movies/P2 (2007)/，随后每个文件
#   都报「建链接失败 FileNotFoundError」（源在合集子目录里、目标按电影目录算），
#   72 小时日志里同一条重试了 16 次，库里还留下一个空壳电影目录。
_JUNK_PROBE = re.compile(
    r"(?i)^(?:(?:poster|cover|folder|fanart|thumbnail|thumb|sample|screenshot|"
    r"screen|preview|banner|logo|backdrop|disc|cd|part|vol|img|image|dsc|pic|"
    r"photo|scan)\d*|[a-z]\d{1,3}|\d{1,4})$")


def _probe_ok(text):
    """这个文件名能不能当 TMDB 查询词（只有「拿文件挨个探」的那条路要用它）。

    只挡「明显不是片名」的：海报图、截图、分卷卷号、纯数字。
    包名（种子目录名）这一路不受限 —— "Up" / "Her" 这种两三个字母的真片名都在包名里。
    """
    q = _query_name(text or "")
    core = re.sub(r"[^0-9A-Za-z\u3400-\u9fff]+", "", q)
    if len(core) < 3 or core.isdigit():
        return False
    return not _JUNK_PROBE.match(core)


def _name_years(name):
    """从原始文件名里取出所有像年份的数字（按出现顺序去重）。

    供打分时做「同名不同年」消歧。为什么不在 `_query_name` 里保留年份：
    那会把搜索词变长、相似度被稀释，搜索质量反而下降。分工是 ——
    **搜索用干净片名，筛选用年份**（走 TMDB 的 year 参数 + 打分加权）。

    返回列表而不是单值：「1917.2019.1080p」这种片名本身就是数字的，
    第一个 1917 是片名、第二个才是发行年，所以取「最后一个」当发行年更准。
    """
    s = os.path.splitext(os.path.basename(name or ""))[0]
    out = []
    for y in re.findall(r"\b(19[3-9]\d|20[0-4]\d)\b", s):
        if y not in out:
            out.append(y)
    return out


def _tmdb_movie(name):
    """按片名查 TMDB（movie）。返回 {title, year, tmdb_id}，查不到返回 None。

    ★ 必须中英各搜一次再按 id 合并 —— zh-CN 的 search/movie 只回中文片名，
      拿英文发布名（`Rumble in the Bronx`）去搜，命中的是「红番区」，
      相似度算出来是 0，直接被门槛挡掉（实测）。两个语言合并后，
      英文名和中文名都进候选名单，才能既认得出、又拿到中文标题。
    相似度门槛与 tmdb_show 一致（0.62），宁可不认也不认错。

    ★ 年份参与**筛选和排序**，但不放宽门槛。同名电影是真实存在的坑：
      「The.Message.2009」在 TMDB 有 183 条同名，而《风声》(32582) 在 en-US
      搜索结果里排第 **13** 位 —— 以前只取前 10 条候选，它压根没进池子，
      于是认成了排第一的 1976 年《使命》，建错目录、写错 nfo（在 Jellyfin
      里显示成阿拉伯半岛传记片的封面）。
      现在两层一起用：① 先带 `year` 参数搜（183 条直接过滤到 1 条）；
      ② 打分时年份命中再 +0.5。门槛仍只看「相似度 + popularity」，
      避免年份把不相关的片子也拉过线。
    """
    key = "mv:" + re.sub(r"[^\w]+", "", (name or "").lower())
    if not key[3:]:
        return None
    hit = _tmdb_cache.get(key)
    if isinstance(hit, dict) and hit.get("_v") == TMDB_CACHE_V:
        return {k: v for k, v in hit.items() if not k.startswith("_")} or None
    if not TMDB_API_KEY:
        return None
    q = _query_name(name)
    years = _name_years(name)
    info = None
    if q:
        merged, answered = {}, False
        # 第一轮带年份，第二轮不带（兜底）。
        # 为什么需要兜底：TMDB 的 year 是「主要发行年」，有些片子文件名里的
        # 年份是上映地/压制年份，对不上就会 0 结果 —— 那种只能靠第二轮找回来。
        rounds = ([years[-1]] if years else []) + [None]
        for year in rounds:
            for lang in ("en-US", "zh-CN"):
                res = None
                for _ in range(2):      # 网络失败（None）≠ 搜不到（[]）：可重试
                    res = _tmdb_search(q, lang, "movie", year=year)
                    if res is not None:
                        break
                if res is None:
                    continue
                answered = True
                for it in res[:20]:     # TMDB 一页 20 条，取满；截断会把真答案漏掉
                    if not isinstance(it, dict) or not it.get("id"):
                        continue
                    slot = merged.setdefault(it["id"], {"item": it, "names": [], "zh": ""})
                    for k in ("title", "original_title"):
                        v = (it.get(k) or "").strip()
                        if v and v not in slot["names"]:
                            slot["names"].append(v)
                    if lang == "zh-CN" and not slot["zh"]:
                        slot["zh"] = (it.get("title") or "").strip()
            if merged:
                break                   # 带年份那轮已经有候选了，不必再全量搜
        if not answered:               # 两种语言都没拿到响应 → 不写空缓存（否则永久归 other）
            return None
        best, best_score, best_base = None, 0.0, 0.0
        for _tid, slot in merged.items():
            item = slot["item"]
            base = _tmdb_score(q, slot["names"]) \
                + min(float(item.get("popularity") or 0) / 500.0, 0.1)
            bonus = 0.0
            rel = (item.get("release_date") or "")[:4]
            if years and rel and rel in years:
                bonus = 0.5            # 年份对上：优先，但不算进门槛
            if base + bonus > best_score:
                best, best_score, best_base = slot, base + bonus, base
        if best and best_base >= 0.62:
            it = best["item"]
            info = {"title": best["zh"] or (it.get("title") or it.get("original_title") or "").strip(),
                    "year": (it.get("release_date") or "")[:4],
                    "tmdb_id": str(it["id"]),
                    # 顺带存海报地址：入库时拿它落一份 poster.jpg，Jellyfin 就不必
                    # 等它自己去图片 CDN 下载（那是异步的，海报会晚几秒才出现）。
                    "poster": ("https://image.tmdb.org/t/p/w500" + it["poster_path"])
                              if it.get("poster_path") else ""}
    with _lock:
        _tmdb_cache[key] = (dict(info, _v=TMDB_CACHE_V) if info
                            else {"_v": TMDB_CACHE_V})
        _save_tmdb_cache()
    return info


def _infer_kind(name, files=None):
    """downloads **根目录**下的条目：靠识别结果反推媒体类型（movies / tv / other）。

    只有真正拿到 **tmdb_id** 才采信。为什么卡这么死：
      - 根目录的条目没有分类信息（qB 默认路径不填分类），不猜就只能全归 other，
        Jellyfin 里永远看不见；
      - 但「猜错的代价」是把片放进错的库 —— 文件在、位置错，比留在 other 更难发现。
    所以：TMDB 给了 id 才算认出，只给了名字、或相似度不够，
    一律回落 `other`，行为与改动前完全一致。

    返回 `(kind, meta)`：meta 顺带上，让 organize_entry 直接拿它建「片名 (年份)/」
    并写 nfo。

    ★ 只问 TMDB：TMDB 认不出
      的它同样认不出，却要多花 3~33 秒，而且是在入库锁里等（scan_once 持锁）。
    """
    # ★ 2026-11-25：文件名不能无脑当查询词。以前这里是「包名 + 前 2 个文件名」，
    #   于是 p/P1.jpg 这种海报图会被当成片名 P1 去搜 TMDB，命中同名电影后整包
    #   搬进电影库（见 _JUNK_PROBE）。现在只留下「像片名」的文件名，最多补两个。
    probes = [name]
    for _p in (files or [])[:6]:
        _b = os.path.basename(_p)
        if _probe_ok(_b):
            probes.append(_b)
        if len(probes) >= 3:
            break

    # ① 剧集：能解析出「剧名 + 集号」，且 TMDB 确认这部剧存在。
    #    逐个 probe 试（目录名认不出时，内部文件名往往写着 SxxEyy），任一命中即可。
    for probe in probes:
        ep = parse_episode(probe)
        show = (ep.get("show") or "").strip()
        if not show or ep.get("ep_start") is None or len(show) < 2:
            continue
        info = tmdb_show(show)
        if info and info.get("tmdb_id"):
            return "tv", dict(info, kind="tv")

    # ② 电影：根目录下一个条目通常就是一部片（或一部片 + 花絮）。
    for probe in probes:
        info = _tmdb_movie(probe)
        if info and info.get("tmdb_id"):
            return "movies", dict(info, kind="movies")
    return DEFAULT_KIND, {}


def _xesc(text):
    """把值塞进 XML 文本节点前转义。

    ★ 2026-11-21（第四十五轮）：`_safe_name()` 只清掉文件系统非法字符
      （`\\ / : * ? " < > |` 与控制字符），**`&` 是合法文件名**，于是
      「Tom & Jerry」「Fast & Furious」「Beauty & the Beast」这类片名写进 nfo 就成了
      `<title>Tom & Jerry</title>` —— 裸 `&` 不是合法 XML，Jellyfin 的 nfo 解析器
      直接失败，退回按文件名猜：海报、评分、集列表全没了。实测 4 个片名里 3 个解析失败。
    """
    return (str(text if text is not None else "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _write_nfo(folder, meta):
    """在条目目录下写一个最小 Kodi/Jellyfin 能识别的 tvshow/movie nfo。

    uniqueid 必须带 default="true"，否则 Jellyfin 不会把它当主 ProviderIds，
    刮削时还会自己再猜一次。
    """
    title = _safe_name(meta.get("title") or "")
    if not title:
        return
    year = meta.get("year") or ""
    tmdb_id = str(meta.get("tmdb_id") or "")
    kind = meta.get("kind") or "movie"
    orig = _safe_name(meta.get("original") or "") or title
    root = "tvshow" if kind == "tv" else "movie"
    lines = [
        '<?xml version="1.0" encoding="utf-8" standalone="yes"?>',
        f"<{root}>",
        f"  <title>{_xesc(title)}</title>",
        f"  <originaltitle>{_xesc(orig)}</originaltitle>",
    ]
    if year:
        lines.append(f"  <year>{_xesc(year)}</year>")
    if tmdb_id:
        lines.append(f"  <tmdbid>{_xesc(tmdb_id)}</tmdbid>")
        lines.append(f'  <uniqueid type="tmdb" default="true">{_xesc(tmdb_id)}</uniqueid>')
    lines.append(f"</{root}>")
    name = "tvshow.nfo" if kind == "tv" else "movie.nfo"
    try:
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name), "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    except OSError:
        pass


JAV_SCRAPE = (os.environ.get("JAV_SCRAPE") or "1").strip()


def _extract_jav_code(name, files):
    """从条目名/内部文件名提取番号；认不出返回 None（jav_meta 缺失也回 None）。"""
    if not jav_meta:
        return None
    for cand in (name, os.path.basename(files[0]) if files else None):
        if not cand:
            continue
        code = jav_meta.extract_code(os.path.splitext(cand)[0])
        if code:
            return code
    return None


def _write_jav_nfo(folder, code, refresh=False):
    """成人番号条目：写 JAV movie.nfo + 竖版 poster + 横版 fanart（原子写）。失败静默。"""
    if not jav_meta or not code:
        return
    try:
        jm = jav_meta.get_meta(code, refresh=refresh)
    except Exception:
        return
    if not jm:
        return
    try:
        os.makedirs(folder, exist_ok=True)
        nfo_p = os.path.join(folder, "movie.nfo")
        tmp_nfo = nfo_p + ".tmp"
        with open(tmp_nfo, "w", encoding="utf-8") as fh:
            fh.write(jav_meta.build_nfo(jm))
        os.replace(tmp_nfo, nfo_p)
    except OSError:
        return
    try:
        p = jav_meta.get_poster_path(code, refresh=refresh)
        if p:
            dst_p = os.path.join(folder, "poster.jpg")
            shutil.copyfile(p, dst_p + ".tmp")
            os.replace(dst_p + ".tmp", dst_p)
    except Exception:
        pass
    try:
        f = jav_meta.get_fanart_path(code, refresh=refresh)
        if f:
            dst_f = os.path.join(folder, "fanart.jpg")
            shutil.copyfile(f, dst_f + ".tmp")
            os.replace(dst_f + ".tmp", dst_f)
    except Exception:
        pass
    # 后台低优先级生成 8×8（64帧）时间轴拼图预览（单线程队列，绝不阻塞入库）
    try:
        vids = []
        for fn in os.listdir(folder):
            if os.path.splitext(fn)[1].lower() in (".mp4", ".mkv", ".wmv", ".avi", ".mov", ".ts", ".m2ts"):
                fp = os.path.join(folder, fn)
                if os.path.isfile(fp):
                    vids.append((os.path.getsize(fp), fp))
        if vids:
            vids.sort(reverse=True)
            jav_meta.enqueue_preview_sheet(vids[0][1])
    except Exception:
        pass


# 海报下载的熔断状态：连续失败 3 次就歇 10 分钟（见 _save_local_poster）
_POSTER_FAIL = {"n": 0, "until": 0.0}


def _save_local_poster(folder, meta):
    """把海报落一份到条目目录（poster.jpg），Jellyfin 刷新时立刻就有图。

    为什么值得多存一份：finder 只写 nfo，图要靠 Jellyfin 自己去 TMDB 的图片 CDN
    下载，而那条链是**异步**的 —— 条目先出现、图后面才有，本机到 image.tmdb.org
    的网络又不稳，于是变成「识别完了，海报过一会儿才出来」。

    实测（2026-11-09，探针片 + 一张 123x456 纯蓝图）：
      往片目录放 poster.jpg → Refresh 条目 → `/Items/{id}/Images/Primary`
      返回的 Content-Length 正好是本地文件的字节数（572），说明 Jellyfin 的
      **本地图片读取器是内置且生效的**（它不出现在 ImageFetchers 列表里，
      所以从库设置上看不出来）。有本地图就不必等 CDN。
    同一次实验里还确认：条目刚被扫进来时 `ImageTags` 是空的，Refresh 之后才有
    —— 这就是用户看到的「要等一会」。

    三条约束：
      1. 绝不影响入库：任何异常都吃掉，只返回 False；
      2. 已经有一张像样的图就跳过（重识别不重下，省 TMDB 流量）；
      3. 只落**非空**文件，且原子替换 —— 下载中断留下 0 字节会让 Jellyfin 记一张
         破图，比没有更糟（之后 GetImage 一直回空，海报永久空白）。

    ★ 熔断：这个函数是在入库锁内跑的（organize_entry 由 scan_once 在 with _lock
      里调用，TMDB 识别本来就在锁内）。图片 CDN 一旦不通，每部片都要白等满超时，
      几十部就是几分钟的锁 —— 所以连续失败 3 次就歇 10 分钟，宁可不落图也不能
      把入库拖死。成功一次就把计数清零。
    """
    folder = (folder or "").strip()
    if not folder:
        return False
    now = time.time()
    if now < _POSTER_FAIL["until"]:
        return False
    for nm in ("poster.jpg", "folder.jpg"):
        p = os.path.join(folder, nm)
        try:
            if os.path.isfile(p) and os.path.getsize(p) > 2048:
                return True
        except OSError:
            pass
    url = str((meta or {}).get("poster") or "").strip()
    if not url:
        # 老缓存里没有 poster 字段：按 id 现查一次详情（只在这种情况下多一次请求）
        tid = str((meta or {}).get("tmdb_id") or "")
        if tid.isdigit():
            t = "tv" if str((meta or {}).get("kind") or "") == "tv" else "movie"
            d, err = _tmdb_get_json("%s/%s?%s" % (t, tid, _tmdb_qs({"language": "zh-CN"})))
            if not err and isinstance(d, dict) and d.get("poster_path"):
                url = "https://image.tmdb.org/t/p/w500" + d["poster_path"]
    if not url.startswith("http"):
        return False

    def _fail():
        _POSTER_FAIL["n"] += 1
        if _POSTER_FAIL["n"] >= 3:
            _POSTER_FAIL["until"] = time.time() + 600
            print("[organizer] 海报连续下载失败，10 分钟内不再尝试（不影响入库与刮削）",
                  flush=True)
        return False

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "find-helper/1.0"})
        with OPENER.open(req, timeout=6) as resp:
            data = resp.read()
    except Exception:                  # noqa: BLE001 —— 图下不下来都不该影响入库
        return _fail()
    if not data or len(data) < 1024:
        return _fail()
    dst = os.path.join(folder, "poster.jpg")
    tmp = dst + ".part"
    try:
        os.makedirs(folder, exist_ok=True)
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, dst)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return _fail()
    _POSTER_FAIL["n"] = 0
    return True


def _entry_dest_root(path, prev):
    """非剧集条目在 media 侧的「根目录」——downloads 与 media 镜像的那一层。

    新记录会直接写 `dest`；老记录没有这个字段，就用已有链接反推：
    `to` 去掉该源文件相对条目的路径。反推失败才退回「主文件所在目录」
    （丢掉子目录层级，但绝不丢文件——层级错可以 relocate，文件没了没法补）。
    """
    d = (prev or {}).get("dest")
    if d:
        return d
    rel_by_name = {}
    if os.path.isdir(path):
        for p in _iter_files(path):
            rel_by_name.setdefault(os.path.basename(p), os.path.relpath(p, path))
    for f in ((prev or {}).get("files") or []):
        to = str(f.get("to") or "")
        rel = rel_by_name.get(os.path.basename(str(f.get("from") or "")))
        if not to or not rel:
            continue
        # 记录里的 to 永远是容器里的 /，本地 rel 在 Windows 上是 \：
        # 统一成 / 比尾巴，切的时候用原始 len(rel)（两种分隔符都是 1 字符）
        if to.replace("\\", "/").endswith("/" + rel.replace("\\", "/")):
            return to[: -(len(rel) + 1)]
    tgt = (prev or {}).get("target") or ""
    return os.path.dirname(tgt) if tgt else ""


def _merge_conflicts(prev, new):
    """把「目标路径已被别的条目占用」记进记录里。

    以前 _topup_flat/_topup_entry 结尾是 `prev.pop("conflicts", None)`：
    冲突痕迹被抹掉，记录看起来完全正常，实际有文件根本没进库。
    """
    if not new:
        return
    old = prev.get("conflicts")
    merged = [c for c in old if isinstance(c, dict)] if isinstance(old, list) else []
    have = {c.get("to") for c in merged}
    for c in new:
        if c.get("to") not in have:
            merged.append(c)
    prev["conflicts"] = merged[:20]


def _merge_link_fails(prev, new):
    """把「链接根本没建出来」（盘满/没权限）记进记录，和 conflicts 分开。

    以前这两类混在一个列表里，ENOSPC 会被写成「目标重名、没进库（这些路径
    属于别的条目）」—— 用户照着去改名字也修不好，真正的原因是盘满。
    """
    if not new:
        return
    old = prev.get("link_fails")
    merged = [c for c in old if isinstance(c, dict)] if isinstance(old, list) else []
    have = {c.get("to") for c in merged}
    for c in new:
        if c.get("to") not in have:
            merged.append(c)
    prev["link_fails"] = merged[:20]


def _dedupe_file_rows(files, why=""):
    """把 `files[]` 按落点去重（同一条记录里同一目标只留一行）。

    为什么必须有：2026-11-27 实盘发现 `Blades.of.the.Guardians…` 这条记录的
    `files[]` 每轮扫描长大 2–4 行（19 → 21 → 25 …），`state` 全是 `exists`。
    后果有三层：①`organized.json` 白白膨胀（1.7 MB 里近一半是重复行）；
    ②账本明细跟着抖（同一记录一会儿 3 个文件一会儿 5 个，影子比对报差异）；
    ③这一条永远被判「待处理」，organizer 每分钟白扫一遍整个包。

    去重口径：以 `to`（库内落点）为键，一条只留一个；同一键出现多次时
    **保留最强的状态**（linked > copied > exists > conflict），并优先保留
    带 `size`/`from` 信息更全的那行 —— 删掉的那行如果信息更全，就把缺的字段补上。
    """
    if not isinstance(files, list):
        return files, 0
    rank = {"linked": 4, "copied": 3, "exists": 2, "conflict": 1}
    keep = {}
    order = []
    for row in files:
        if not isinstance(row, dict):
            continue
        key = _norm_sep(str(row.get("to") or "")).strip().lower()
        if not key:
            # 没有落点的行（有的版本用来存说明/占位）不能因为去重被吃掉：
            # 给它一个唯一键原样保留，顺序也不打乱。
            key = "\x00nokey-%d" % len(order)
            keep[key] = dict(row)
            order.append(key)
            continue
        cur = keep.get(key)
        if cur is None:
            keep[key] = dict(row)
            order.append(key)
            continue
        # 同一目标重复出现：留状态更强的，缺的字段补上
        if rank.get(str(row.get("state") or ""), 0) > rank.get(str(cur.get("state") or ""), 0):
            merged = dict(row)
            for k2, v2 in cur.items():
                merged.setdefault(k2, v2)
            keep[key] = merged
        else:
            for k2, v2 in row.items():
                cur.setdefault(k2, v2)
    out = []
    for k in order:
        v = keep.get(k)
        if isinstance(v, dict):
            out.append(v)
    dropped = len(files) - len(out)
    if dropped > 0 and why:
        print(f"[organizer] 记录里的文件清单去重（{why}）：{len(files)} 行 → {len(out)} 行",
              flush=True)
    return out, dropped


def _topup_flat(path, prev, fresh):
    """非剧集（电影 / 成人合集 / 音乐 / 书籍）的增量入库：按原有镜像层级补链接。

    为什么必须支持：库里一旦有记录，organize_entry 就转到 _topup_entry，
    以前非 tv 直接 `return None` —— 等于「首次扫到几个文件就永久定格」。
    实测 `2026年06月合集` 首次扫描时只有 25 个文件（海报 + 2 个 CHS 字幕版），
    种子下完后又多出 25 个视频（7 CHS + 9 CHT + 9 RAW），因为 kind=adult
    被这条闸门挡住，永远不会入库 —— Jellyfin 里直接少一半集数。
    """
    root = _entry_dest_root(path, prev)
    if not root:
        return None
    used = {str(f.get("to") or "").lower() for f in (prev.get("files") or [])}
    isdir = os.path.isdir(path)
    links, clash, fails = [], [], []
    for p in sorted(fresh, key=lambda x: 0 if os.path.splitext(x)[1].lower() in VIDEO_EXT else 1):
        rel = os.path.relpath(p, path) if isdir else os.path.basename(p)
        dst = os.path.join(root, rel)
        if dst.lower() in used:      # 目标已被别的源占用 → 加序号，绝不静默丢文件
            stem, ext = os.path.splitext(dst)
            i = 2
            while ("%s (%d)%s" % (stem, i, ext)).lower() in used:
                i += 1
            dst = "%s (%d)%s" % (stem, i, ext)
        used.add(dst.lower())
        why = {}
        try:
            state = hardlink(p, dst, force=False, why=why)
        except OSError as exc:
            print(f"[organizer] 增量入库失败 {os.path.basename(p)}: "
                  f"{type(exc).__name__}: {exc}", flush=True)
            continue
        # conflict = 目标上是别的条目的文件；failed = 链接根本没建出来。
        # 两者都不能记成自己的文件，但也不能混成一类：以前把 ENOSPC 也写成
        # 「重名冲突」，用户照着改名永远修不好。
        if state == "conflict":
            clash.append({"from": os.path.basename(p), "to": dst})
            continue
        if state == "failed":
            fails.append({"from": os.path.basename(p), "to": dst,
                          "error": why.get("error") or "建链接失败"})
            continue
        links.append({"from": _norm_sep(rel), "to": dst, "state": state})
    if fails:
        # 增量入库的失败原因要留下：否则「补了 0 个文件」看起来像「源里没有新文件」，
        # 实际是盘满/没权限，用户永远查不到。
        _merge_link_fails(prev, fails)
        print(f"[organizer] ⚠ 增量入库有 {len(fails)} 个文件建链接失败、没进库："
              f"{', '.join(f['from'] for f in fails[:3])}"
              f"{' …' if len(fails) > 3 else ''}"
              f"（{fails[0]['error']}；多半是盘满或没权限）", flush=True)
    if not links:
        # 一个新文件都没补上：返回 None 让调用方保持原记录（下一轮还会重试），
        # 但失败原因已经写进 prev，不再是「看着像源里没新文件」。
        _merge_conflicts(prev, clash)
        return None
    prev.setdefault("files", []).extend(links)
    # 平铺路径同样要按落点去重（电影/合集包最容易在这里膨胀），见 _dedupe_file_rows。
    prev["files"], _dd = _dedupe_file_rows(prev["files"], "增量入库（平铺）")
    if _dd:
        links = [r for r in links if r in prev["files"]]
    prev["dest"] = root
    prev["added_files"] = links      # 只为补字幕去重：老文件别重复排
    prev["ts"] = time.time()
    _merge_conflicts(prev, clash)
    print(f"[organizer] 增量入库 {len(links)} 个文件（{prev.get('src') or os.path.basename(path)}）",
          flush=True)
    return prev


_DUP_LOG = {}                  # (剧名, 相对路径) → 上次打「重名跳过」的时间
_DUP_TTL = 6 * 3600            # 同一句日志 6 小时只打一次
# ★ 早退只信 10 分钟：日志可以少打，但「这批文件确实都撞名」这个结论不能信太久 ——
#   万一之后记录里少了一条（用户逐集摘除、重新识别改名），那批文件就该重新评估了。
_DUP_SKIP_TTL = 600


def _log_dup(show, rels):
    """补集时「目标已存在」的跳过日志：同一个文件 6 小时只记一次，一轮只打一行。

    ★ 生产 SCAN_INTERVAL=1 秒，一个包里十几个重名文件就是每秒十几行 ——
      2026-11-18 实测 **10 秒 483 行**，日志很快涨到几个 GB，真正的错误全被埋掉。
    """
    now = time.time()
    fresh = sorted({r for r in rels if now - _DUP_LOG.get((show, r), 0) > _DUP_TTL})
    if not fresh:
        return
    for r in fresh:
        _DUP_LOG[(show, r)] = now
    if len(_DUP_LOG) > 5000:
        for k in [k for k, v in list(_DUP_LOG.items()) if now - v > _DUP_TTL]:
            _DUP_LOG.pop(k, None)
    head = "、".join(os.path.basename(r) for r in fresh[:3])
    more = "" if len(fresh) <= 3 else (" 等 %d 个" % len(fresh))
    print("[organizer] 补集跳过重名目标：%s（%s）" % (head + more, show), flush=True)


def _topup_entry(path, prev, only=None, allow_busy=False):
    """已入库条目后来又补进来的文件 → 增量入库。

    区间搜索是**分批**下的：先勾 914-950，过几天再勾 1003-1012，两批文件落在
    **同一个**下载目录里。以前 organize_entry 对已入库路径直接 return，于是
    organized.json 里那条记录成了「永久免检」——补的集下完、库里永远没有，
    表现就是「任务明明 100%，Jellyfin 里却少好几集」。

    only / allow_busy 是给「收回已移出的集」用的：那时种子可能整体还在下载
    （_entry_ready 会挡住整条），但用户要收回的那几集其实早就下完了。调用方
    确认过完整性后传 only=[这些文件名] + allow_busy=True，只补这几条 ——
    绝不能放开整条判定，否则半成品（0% 空壳）会被链进库。
    """
    files = _real_files(path)
    if not files:
        return None
    # 增量入库同样要过闸门：补进来的那一批里混着坏文件时，只跳过坏的那个，
    # 好的照旧补链接（不能因为一个坏文件把整批补集停掉）。
    files, _rejected = gate_files(files)
    if not files:
        return None
    have = {str(f.get("from") or "") for f in (prev.get("files") or [])}
    # ★ 同名不同目录：合集包里 `V-115/mp4_ (1).mp4` 这种泛型名在几十个子目录里
    #   各有一份，而记录里的 `from` 只存 basename。只按 basename 去重的话，除第一份
    #   以外全部被判成「已经有了」→ 那些视频永远不会入库（2026-11-18 实测一个合集
    #   少了 174 个文件，回收面板却把它们当成「库侧已删」的可回收文件）。
    #   能算出相对路径时一律按相对路径去重；算不出来（老记录既没有 dest、`from`
    #   也不带目录）才退回 basename 判断。
    have_rel = set()
    if os.path.isdir(path):
        _root0 = _entry_dest_root(path, prev) or ""
        for f in (prev.get("files") or []):
            to = str(f.get("to") or "")
            if _root0 and to.startswith(_root0.rstrip("/") + "/"):
                have_rel.add(_norm_sep(os.path.relpath(to, _root0)))
            fr = _norm_sep(str(f.get("from") or ""))
            if "/" in fr:
                have_rel.add(fr)
    # 用户主动摘掉的集（ep_remove 写进来的 dropped 名单）绝不补回来：
    # 记录里已经没有它们，不挡的话每轮扫描都会当成「新补的文件」重新链一次，
    # 表现就是「在库里删掉一集，半分钟后又自己长回来」。
    dropped = {os.path.basename(str(d)) for d in (prev.get("dropped") or [])}
    only = {os.path.basename(str(o)) for o in only} if only else None
    isdir = os.path.isdir(path)
    fresh = []
    for p in files:
        base = os.path.basename(p)
        rel = os.path.relpath(p, path) if isdir else base
        reln = _norm_sep(rel)
        # 能算出相对路径就按相对路径去重（同名不同目录算两个文件）；
        # 但根目录下的平级文件（reln 不含 /）不会撞子目录名，且电影入库时往往已改名
        # （例如 Blades...nfo → 镖人 (2026).nfo），此时 have_rel 里是改后的名，必须同时
        # 检查 base/reln in have，否则每轮扫描都会反复把它当成新文件死循环增量入库。
        if have_rel:
            if reln in have_rel or ("/" not in reln and base in have):
                continue
        elif base in have or rel in have:
            continue
        if base in dropped or reln in dropped:
            continue
        if only is not None and base not in only:
            continue
        fresh.append(p)
    if not fresh:
        return None
    if not allow_busy and not _entry_ready(path):   # 还在下 / 刚写完，等下一轮
        return None

    # 非剧集（电影 / 成人合集 / 音乐 / 书籍）：没有季集语义，按镜像层级平铺补链接。
    # 以前这里直接 return None，导致「首次扫描落了几个文件 → 剩下的永久不入库」。
    if (prev or {}).get("kind") != "tv":
        return _topup_flat(path, prev, fresh)

    meta = prev.get("meta") or {}
    target0 = prev.get("target") or ""
    dest0 = (prev.get("dest") or "").rstrip("/\\")
    season_dir = os.path.dirname(target0) or dest0 or ""
    if not season_dir:
        return None
    # ★ 剧名根目录：优先用记录里的 prev["dest"]（当它是剧名目录而非裸 media/tv 库根时）。
    #   以前只从 target0 往上剥一层 `Season NN`；当首次入库落进非标准子目录（如 `斗破苍穹/斗破苍穹S00/xxx.mp4`）
    #   时，`os.path.dirname(target0)` 会停在 `斗破苍穹/斗破苍穹S00`，后续补集就会在里面套娃建出
    #   `斗破苍穹/斗破苍穹S00/Season 01..04`，而真正的 `斗破苍穹/Season 01..04` 变成空目录。
    root = season_dir
    if re.match(r"(?i)^season\s*\d+$", os.path.basename(season_dir)):
        root = os.path.dirname(season_dir)
    if dest0:
        d_cand = dest0
        if re.match(r"(?i)^season\s*\d+$", os.path.basename(d_cand)):
            d_cand = os.path.dirname(d_cand)
        disk_id = path_disk(path)["id"]
        tv_lib_root = disk_media_root(disk_id, "tv").rstrip("/\\")
        dn = d_cand.replace("\\", "/").rstrip("/")
        tn = target0.replace("\\", "/")
        # dest0 是 media/tv 下的具体剧名目录，且是 target0 的祖先 → 权威剧名根
        if dn != tv_lib_root.replace("\\", "/") and (not tn or tn.startswith(dn + "/")):
            root = d_cand
    show = (meta.get("title") or _safe_name(os.path.basename(root)) or "").strip()
    if not show:
        return None

    # ★ 上一轮已经确认「这些文件的目标都在库里了」的那批，这一轮直接收工。
    #   合集包动辄两三百个文件，1 秒一轮地重算目标只是白烧 CPU（实测 17%），
    #   而它们本来也只会被判成重名跳过（见 _log_dup）。
    _now = time.time()
    if fresh and all(_now - _DUP_LOG.get(
            (show, _norm_sep(os.path.relpath(p, path) if isdir
                             else os.path.basename(p))), 0) <= _DUP_SKIP_TTL
                     for p in fresh):
        return None

    vids = [p for p in fresh if os.path.splitext(p)[1].lower() in VIDEO_EXT]
    per = _per_file_targets(show, vids, fresh, None, root,
                            tmdb_id=meta.get("tmdb_id"))
    used = {str(f.get("to") or "").lower() for f in (prev.get("files") or [])}
    plan = []
    dups = []
    for p in sorted(fresh, key=lambda x: 0 if os.path.splitext(x)[1].lower() in VIDEO_EXT else 1):
        dst = per.get(p) or os.path.join(season_dir, os.path.basename(p))
        if dst.lower() in used:
            dups.append(os.path.relpath(p, path) if isdir else os.path.basename(p))
            continue
        used.add(dst.lower())
        plan.append((p, dst, p in per))
    if dups:
        _log_dup(show, dups)

    links, clash, fails = [], [], []
    for f_src, f_dst, f_renamed in plan:
        why = {}
        try:
            state = hardlink(f_src, f_dst, force=f_renamed, why=why)
        except OSError as exc:
            print(f"[organizer] 补集失败 {os.path.basename(f_src)}: "
                  f"{type(exc).__name__}: {exc}", flush=True)
            continue
        # conflict（目标上是别人的文件）与 failed（ENOSPC/EACCES 建不出来）
        # 不能混成一类：混了就会把「盘满」写成「重名冲突」，用户永远修不好。
        if state == "conflict":
            clash.append({"from": os.path.basename(f_src), "to": f_dst})
            continue
        if state == "failed":
            fails.append({"from": os.path.basename(f_src), "to": f_dst,
                          "error": why.get("error") or "建链接失败"})
            continue
        links.append({"from": os.path.basename(f_src), "to": f_dst, "state": state})
    if fails:
        _merge_link_fails(prev, fails)
        print(f"[organizer] ⚠ 增量补集有 {len(fails)} 个文件建链接失败、没进库："
              f"{', '.join(f['from'] for f in fails[:3])}"
              f"{' …' if len(fails) > 3 else ''}"
              f"（{fails[0]['error']}；多半是盘满或没权限）", flush=True)
    if not links:
        if fails or clash:
            _merge_conflicts(prev, clash)
        return None

    prev.setdefault("files", []).extend(links)
    # ★ 追加后立刻按落点去重：同一目标重复出现的行只会让记录膨胀，
    #   还会让这条记录永远「待处理」（每轮都像有新文件），见 _dedupe_file_rows。
    prev["files"], _dd = _dedupe_file_rows(prev["files"], "增量入库")
    if _dd:
        links = [r for r in links if r in prev["files"]]
    prev["added_files"] = links      # 只为补字幕去重：老文件别重复排
    prev["ts"] = time.time()
    _merge_conflicts(prev, clash)
    print(f"[organizer] 增量入库 {len(links)} 个文件（{show}，此前 {len(have)} 个）",
          flush=True)
    return prev


def _dedupe_linked(rec):
    """同一个源文件在库里被链了两次时，只留一份（target 优先）。

    来由：第一次入库时还没识别出片名，按原名平铺链了一份
    （`Blades.of.the.Guardians….mkv`）；之后补上元数据重新入库，又把主视频
    改成「片名 (年份).mkv」链了第二份 —— 两份指向同一个 inode，Jellyfin 于是
    把同一部片子显示成两个条目。修法：按 `from` 同名分组（纯字符串判断，
    不 stat），只对可疑组 stat 确认 inode 相同，然后保留 `target` 那条，
    把多余的库内链接摘掉。

    ★ 摘掉的名字必须写进 `dropped`：不写的话下一轮 `_topup_entry` 会按
      「文件还在、记录里没有」把它链回来，等于白摘。
    """
    files = rec.get("files") or []
    groups = {}
    for f in files:
        to = str(f.get("to") or "")
        if os.path.splitext(to)[1].lower() not in VIDEO_EXT:
            continue
        base = os.path.basename(str(f.get("from") or ""))
        if base:
            groups.setdefault(base, []).append(f)
    dups = {b: rows for b, rows in groups.items() if len(rows) > 1}
    if not dups:
        return rec          # 绝大多数记录走到这里就返回，一个 stat 都不做

    target = str(rec.get("target") or "")
    keep, gone = [], []
    for f in files:
        base = os.path.basename(str(f.get("from") or ""))
        rows = dups.get(base)
        if not rows:
            keep.append(f)
            continue
        to = str(f.get("to") or "")
        if to == target:
            keep.append(f)      # 正名那份永远留着
            continue
        same = False
        try:
            st = os.stat(to)
        except OSError:
            keep.append(f)
            continue
        for r in rows:
            if r is f:
                continue
            try:
                st2 = os.stat(str(r.get("to") or ""))
            except OSError:
                continue
            if (st.st_dev, st.st_ino) == (st2.st_dev, st2.st_ino):
                same = True
                break
        if not same:
            keep.append(f)
            continue
        try:
            os.unlink(to)
        except OSError:
            keep.append(f)
            continue
        gone.append(base)

    if not gone:
        return rec
    rec["files"] = keep
    rec["dropped"] = sorted(set(list(rec.get("dropped") or []) + gone) - {""})
    if not any(str(f.get("to")) == target for f in keep):
        vids = [f for f in keep
                if os.path.splitext(str(f.get("to")))[1].lower() in VIDEO_EXT]
        if vids:
            rec["target"] = str(vids[0].get("to"))
    print("[organizer] 「%s」有 %d 份重复链接指向同一个文件，已只留一份（%s）"
          % (rec.get("src") or "?", len(gone),
             ", ".join(sorted(set(gone))[:3])), flush=True)
    return rec


def _media_file_name(name):
    """这个文件名本身是不是一个媒体文件（而不是字幕/海报/nfo 这类附属文件）。

    下载目录里出现「散装」文件有两种来路：单文件种子（.mkv/.mp4，该入库）、
    以及用户/刮削器丢进去的字幕海报（.srt/.nfo/.jpg，不该单独成条）。
    文件夹条目里的附属文件走 _real_files，不受这里影响。
    """
    return os.path.splitext(os.path.basename(name))[1].lower() in (
        VIDEO_EXT | AUDIO_EXT | EBOOK_EXT)


def _store_entry(key, rec, base_ts=None):
    """把一条刚算好的记录写进台账，但**不许拿旧基线覆盖别处的并发修改**。

    ★ 2026-11-21（第 86 轮）：所有写回都是「读快照（prev）→ 算新列表 → 整份写回」。
      `_topup_entry` 与 `reclaim` 各自持锁串行，但**基线是在更早的时刻取的**（
      `missing_files()` 的快照、扫描开始时的 prev）。于是「后写的一方用旧基线覆盖」
      就会把另一方才摘掉的条目**重新加回来** —— 记录里多出一条指向已删文件的条目
      （`test_concurrency.py [3]` 偶发红的签名：`记录里有、盘上没有`）。

      这里的规矩：
        · 基线没变（`cur["ts"] == base_ts`）→ 正常整份写回；
        · 基线变了 → 以**现存记录**为底，只把「它没有、而且盘上确实还在」的条目并进来，
          绝不用旧列表覆盖（并进来的条目必须是存在的文件，避免把已删的加回来）。
    """
    with _lock:
        cur = _state["organized"].get(key)
        if isinstance(cur, dict) and cur is not rec and base_ts is not None:
            try:
                same = float(cur.get("ts") or 0) == float(base_ts)
            except (TypeError, ValueError):
                same = False
            if not same:
                have = {str(f.get("to") or "") for f in (cur.get("files") or [])
                        if isinstance(f, dict)}
                add = [f for f in (rec.get("files") or [])
                       if isinstance(f, dict)
                       and str(f.get("to") or "") not in have
                       and _exists_soft(str(f.get("to") or "")) is True]
                if add:
                    merged = dict(cur)
                    merged["files"] = list(cur.get("files") or []) + add
                    _state["organized"][key] = merged
                    _save_state()
                    print(f"[organizer] 记录「{os.path.basename(str(key))}」在此期间被别处改过，"
                          f"按现存版本并进 {len(add)} 个文件（不用旧列表覆盖）", flush=True)
                return _state["organized"].get(key) or cur
        _state["organized"][key] = rec
        _save_state()
        _keep_seed_originals(key, rec)
        _align_seed_after_organize(rec)
        return rec


def ingest_now(path, cat, infer_kind=False):
    """立即入库**并落台账**，返回记录（失败 None）。

    ★ `organize_entry()` 只负责算（硬链接 + 拼记录），**不写 `_state`** ——
      主循环里是 `scan_once()` 负责落盘。任何人手工调它（「重试入库」
      「移入下载区」这类按钮）都必须自己 `_state["organized"][path] = rec`，
      否则界面上回「入库成功」、台账里没有这条，下一轮扫描又当成新的重来。
      以前这两个按钮就漏了这一步，统一走这里。
    """
    # 位置传参（不传关键字）：测试里替换 `organize_entry` 的替身多半写成
    # `def fake(path, cat)`，关键字参数会让它们直接 TypeError。
    base = _state["organized"].get(path)
    base_ts = base.get("ts") if isinstance(base, dict) else None
    rec = organize_entry(path, cat, True) if infer_kind else organize_entry(path, cat)
    if isinstance(rec, dict) and rec.get("ok"):
        _store_entry(path, rec, base_ts)
    return rec


def _organize_entry_impl(path, cat, infer_kind=False):
    """把一个下载条目搬进 media/<cat>/。

    默认原样硬链接（不改名、不猜类型）；若用户在搜索详情卡确认过片名，
    则按「确认名 (年份)/」建目录并写 nfo，Jellyfin 直接识别。
    """
    name = os.path.basename(path)
    if _is_junk(name) or name in ("lost+found",):
        return None
    prev = _state["organized"].get(path)
    if prev is not None and prev.get("ok", True):
        # Mode A 开启时：如果原媒体库目标已不存在（说明用户改名/移动/主动删除了），
        # 绝不再自动补链把旧名字文件夹「复活」回媒体库！
        _prev_t = prev.get("target") or ""
        if _prev_t and not os.path.exists(_prev_t):
            return prev
        # 已入库条目：可能是同一个合集包后来又补了几集（区间搜索分批下）。
        # 新文件要接着入库，不能因为「这条记录存在」就整条跳过。
        # `_dedupe_linked` 兜住「先按原名链、识别后再改成正名」留下的双链接。
        res = _topup_entry(path, prev) or prev
        # ★ 2026-11-21 并发实测：补集里有个「正在后台处理」的早退分支，返回的是
        #   `{"ok": True, "pending": True, "async": True, "busy": True}` 这种**没有 files 的
        #   骨架**。调用方拿到它会直接写进台账 —— 十个线程同时点「扫描」时，最后写入的
        #   那条记录就变成「ok 但一个文件都没有」，库里那份链接还在、台账里却空了
        #   （Jellyfin 照样能播，但回收/对账/分组全都不认这一条）。
        #   正在处理就原样返回旧记录，谁也别拿骨架覆盖真数据。
        if isinstance(res, dict) and (res.get("busy") or res.get("pending")):
            return prev
        return _dedupe_linked(res)
    # ★ 失败记录（ok=False）不能走上面的短路：它没有 files/kind/dest，
    #   _topup_flat 找不到根目录会静默返回 None，等于永远不再尝试。
    #   但也不能每轮（30 秒）重跑一次失败的任务，所以按 next_try 退避。
    if prev is not None and time.time() < (prev.get("next_try") or 0):
        return None
    if not os.path.exists(path):
        return None
    if os.path.isfile(path) and not _media_file_name(name):
        # ★ 散装文件只在它**本身是媒体**时才入库。字幕 / 海报 / nfo 单独成条
        #   的后果实测过：media/movies 里出现一条叫「…chs.srt」的电影，
        #   入库记录里也是一个独立条目，Jellyfin 扫出一个空壳。
        #   它们正确的归属是某个文件夹条目里的附属文件（见 _real_files）。
        return None
    if not _entry_ready(path):
        return None

    files = _real_files(path)
    # ★ 闸门放在最前面：坏文件（头都认不出来）不能进 files 列表 —— 否则它会一路
    #   走到 renaming / plan / hardlink，最终在库里留下一个 Jellyfin 播不了的条目。
    files, _rejected = gate_files(files)
    if not files:
        return None
    # ★ 同一份内容不许入库两次：qB 换保存位置 / 有人把包硬链接到另一处目录时，
    #   扫描器会把同一批 inode 当成新条目 —— 库里的同一份文件被链两次，
    #   Jellyfin 就显示两个条目，而两条记录都「有效」，谁也清不掉谁。
    _dup = duplicate_of(path, files)
    if _dup:
        _SCAN_DUP["n"] += 1
        print(f"[organizer] 这个包的内容已经入库过了（记录：{_dup}），跳过："
              f"{os.path.basename(path)}", flush=True)
        return None

    # ★ 条目落在哪块盘的 downloads 下，就落到哪块盘的 media 下：硬链接要求源
    #   （downloads）和目标（media）同卷，盘是不可再分的物理边界。d1 时
    #   path_disk 恒返回 d1，行为与旧版一致。
    disk_id = path_disk(path)["id"]

    # 用户确认过的元数据（一次性消费，但**成功之后**才消费）
    # ★ 2026-11-21（第 42 轮）：原来是查到了就 pop。可这一轮后面的步骤照样可能失败
    #   （目标名被别人占着、建链接失败、写 nfo 出错……），一失败用户确认过的片名就
    #   永久丢了 —— 再点「重试入库」只能退回按文件名猜，落成 media/movies/<原名>.mkv
    #   这种「Jellyfin 认不出来」的平铺条目。实测：目标名冲突那一次把 pending 吃空，
    #   第二次入库 naming=flat、meta 为空。
    #   现在只在真正返回 rec 的那一刻消费（见函数末尾），失败路径一律留着，
    #   下次重试还能用上。
    meta, meta_key = _lookup_meta(name)
    used_meta_key = meta_key if meta else None

    # 分类只用来定媒体库根目录。日番/国漫/国产剧/欧美剧 全都是 tv，
    # 所以这里判的是 kind，不是 cat —— 判断 cat == "tv" 会让这些分类全走错分支。
    # 未注册的分类不猜内容，直接 other（见 resolve_kind 的说明）。
    kind = resolve_kind(cat)
    # ★ 例外：downloads **根目录**和 **other 兜底目录**下的条目没有可靠的分类
    #   信息（qB 默认保存路径不填分类、种子板块没映射上都在这儿），不猜就只能
    #   全归 other、Jellyfin 永远看不见。只在调用方明确要求（infer_kind=True，
    #   由 scan_once 对根目录/other 传入、reidentify 对 other 记录传入）时才靠
    #   识别结果反推，且必须拿到 tmdb_id；认不出仍按 other 入库，行为不变。
    if infer_kind and kind == DEFAULT_KIND:
        inferred, inf_meta = _infer_kind(name, files)
        if inferred != DEFAULT_KIND:
            kind = inferred
            # category 必须同步改成 kind：记录里的 category 会被 reidentify /
            # _auto_reid 拿去重跑 organize_entry，留着 "other" 会在下一轮把
            # 文件又搬回 media/other（而且 nfo 也写错目录）。
            cat = kind
            # 用户没在详情卡确认过片名时，直接用识别到的元数据建目录 + 写 nfo
            if not meta and inf_meta and inf_meta.get("title"):
                meta = dict(inf_meta)
            print(f"[organizer] 根目录条目「{name}」识别为 {kind}"
                  f"（{(meta or {}).get('title') or '—'}）→ {disk_media_root(disk_id, kind)}", flush=True)
    dest_root = disk_media_root(disk_id, kind)
    if kind == "adult":
        # 成人区带二级分类（adult/movies、adult/里番、adult/OnlyFans、adult/ShortVideo）时
        # media 侧镜像保留该二级目录，避免因在 CATEGORY_TREE 中而退回默认 ShortVideo。
        _cparts = [p for p in str(cat or "").strip("/").split("/") if p]
        if len(_cparts) >= 2 and _cparts[0] == "adult":
            dest_root = user_cat_media_root(cat, disk_id=disk_id)
        elif ADULT_DEFAULT_SUB:
            dest_root = os.path.join(dest_root, adult_sub_dir(dest_root))
    # 用户自建分类：media 侧保留分类层级（media/tv/日番/长篇连载/<剧名>/…）。
    # 放在 adult 默认子目录之后 —— 用户显式选的分类优先于「成人默认进里番」。
    if is_user_cat(cat):
        dest_root = user_cat_media_root(cat, disk_id=disk_id)
    folder = ""
    # 有没有**靠识别**定下目录名（剧名 / 片名）。注意不能直接看 `folder`：
    # 下面的「统一兜底」会拿种子名建一层镜像目录，那时 folder 也有值，但
    # Jellyfin 认不出这部剧/这部片 —— 两种情况必须分开记（见 rec["naming"]）。
    recognized = False
    renamed = {}      # 源文件名 → 目标文件名（剧集转 SxxExx 时用）
    per_target = {}   # 源文件绝对路径 → 目标绝对路径（逐集命名时用，可跨季目录）

    if kind == "tv":
        # 剧集：按「剧名/Season XX/剧名 SxxExx.ext」建目录，Jellyfin 才能识别
        ep = parse_episode(name)
        # qB 的目录名常常只是发布组/种子名（`[Nekomoe kissaten][Frieren][28]`），
        # 真正的剧集命名在内部文件名里。目录名解析缺剧名或集号时，用第一个
        # 视频文件名再解析一次补上——这条几乎零成本，能救回不少「整目录入库
        # 却认不出是哪一集」的情况。
        if files and (not ep.get("show") or ep.get("ep_start") is None):
            ep2 = parse_episode(os.path.basename(files[0]))
            if ep2.get("show") or ep2.get("ep_start") is not None:
                ep = {
                    "show": ep.get("show") or ep2.get("show"),
                    "season": ep.get("season") if ep.get("season") is not None else ep2.get("season"),
                    "ep_start": ep.get("ep_start") if ep.get("ep_start") is not None
                    else ep2.get("ep_start"),
                    "ep_end": ep.get("ep_end") if ep.get("ep_start") is not None
                    else ep2.get("ep_end"),
                }
        # 合集包的剧名残留（`One Piece 1999-2024 S01+`）在建目录之前剥掉，
        # 否则 Jellyfin 里会多一部不存在的剧。用户确认过的片名同样过一遍 ——
        # 真名不会以 `S01+` 结尾，能被这条误伤的只有发布名。
        if meta and meta.get("title"):
            cleaned = _strip_pack_show(meta["title"])
            if cleaned and cleaned != meta["title"]:
                print(f"[organizer] 剥离合集残留：{meta['title']!r} → {cleaned!r}", flush=True)
                meta["title"] = cleaned
        show = (meta.get("title") if meta and meta.get("title") else "") or ep.get("show") or ""
        show = _strip_pack_show(_safe_name(show))
        # ★ 「中文标题 + 英文全名」先截出中文再查一次 TMDB。
        # 不截的话整段既搜不到 TMDB、又因为含中文被判成「已是中文名」而跳过
        # 外部识别，最后拿发布名建目录（Jellyfin 里多一部不存在的剧）。
        # meta 里已有用户确认的片名时不动它。
        if show and not (meta and meta.get("title")):
            head, en_tail = _cjk_en_split(show)
            info_head = None
            if head:
                info_head = tmdb_show(head)
            if (not info_head or not info_head.get("title")) and en_tail:
                info_head = tmdb_show(en_tail)
            if info_head and info_head.get("title"):
                show = _safe_name(info_head["title"])
                fill = {"title": show, "year": info_head.get("year") or "",
                        "original": info_head.get("original") or "",
                        "tmdb_id": info_head.get("tmdb_id") or "", "kind": "tv"}
                if meta:
                    for k, v in fill.items():
                        if not meta.get(k):
                            meta[k] = v
                else:
                    meta = fill
        season = (meta.get("season") if (meta and meta.get("season") is not None) else ep.get("season"))
        # 英文剧名 → TMDB 反查中文名 + tmdb_id：目录直接用中文，不必等 Jellyfin 刮削
        if show and not (meta and meta.get("tmdb_id")):
            info = tmdb_show(show)
            # 已经是中文名时，只有 TMDB 名称基本一致才采信它的 tmdb_id，避免错配
            if info and _has_cjk(show) and _norm(info.get("title")) != _norm(show):
                info = None
            if info:
                zh = _safe_name(info.get("title") or "")
                if zh and _has_cjk(zh) and not _has_cjk(show):
                    show = zh
                fill = {"title": show, "year": info.get("year") or "",
                        "original": info.get("original") or "",
                        "tmdb_id": info.get("tmdb_id") or "", "kind": "tv"}
                if meta:
                    for k, v in fill.items():
                        if not meta.get(k):
                            meta[k] = v
                else:
                    meta = fill
        # 识别到此为止：本地正则 + TMDB 就是全部手段。都拿不下中文名时
        # 按原名建目录 —— 宁可目录名难看，也不能不入库（Jellyfin 里至少看得见，
        # 之后可以用「重新识别」补救）。
        if show:
            dest_root = os.path.join(dest_root, show)
            folder = show
            recognized = True
            vids = [p for p in files if os.path.splitext(p)[1].lower() in VIDEO_EXT]
            epnum = (meta.get("episode") if meta else None) or ep.get("ep_start")
            # ★ 分水岭：整包有多个视频时，**每个文件认自己的季集**。
            #   以前这里不分青红皂白复用一个 epnum —— 区间搜索选了 38 集、
            #   每个文件都带 `S21Exxx`，却被拼成同一个 `… S22E01.mkv`；
            #   硬链接从第二个开始返回 exists 被静默跳过，表现就是
            #   「下载完了、库里只有一集，季集号还是种子名里那个假的」。
            if len(vids) > 1:
                per_target.update(_per_file_targets(
                    show, vids, files, season, dest_root,
                    tmdb_id=(meta or {}).get("tmdb_id")))
                if per_target:
                    print(f"[organizer] 逐集命名：{len(per_target)}/{len(files)} 个文件"
                          f"（{show}）", flush=True)
            # 单集（整包只有一个视频）才走「统一 SxxExx」重命名 + 单季目录
            elif epnum is not None and (ep.get("ep_start") is None
                                        or ep.get("ep_start") == ep.get("ep_end")):
                if season is None:
                    season = 1
                # 与多文件路径同一条判据：绝对集号 vs 季内相对号由 _norm_se 决定。
                # 单集种子写 `S21E914` 而这一季本来就编到 892-1088 时保持原样，
                # 真正超出的才换算成季内号 —— 以前这里原文照抄，两个方向都会错。
                season, epnum = _norm_se((meta or {}).get("tmdb_id"), season, epnum)
                season_dir = os.path.join(dest_root, f"Season {int(season):02d}")
                dest_root = season_dir
                new_stem = f"{show} S{int(season):02d}E{int(epnum):02d}"
                # ★ 主视频用统一名，附属文件（chs/cht 字幕、音轨）必须保留语言
                #   后缀。以前这里对**所有**文件都拼 `new_stem + ext`，于是
                #   `x.chs.srt` 和 `x.cht.srt` 算出同一个 `Show S01E01.srt`，
                #   plan 阶段的 seen_dst 把第二个退回原名落进 Season 目录 ——
                #   Jellyfin 靠文件名 stem 关联外挂字幕，`x.cht.srt` 对不上
                #   `Show S01E01.mkv`，等于这几轨根本没入库（中文字幕就此消失）。
                #   语言后缀靠 `_retitle` 从「与原视频 stem 的公共前缀」切出来。
                _vids = [p for p in files
                         if os.path.splitext(p)[1].lower() in VIDEO_EXT]
                _vstem = ""
                if _vids:
                    _vstem = os.path.splitext(os.path.basename(_vids[0]))[0]
                for p in files:
                    base = os.path.basename(p)
                    if p in _vids:
                        renamed[base] = new_stem + os.path.splitext(p)[1]
                    else:
                        renamed[base] = _retitle(base, new_stem, _vstem)
    else:
        # 电影：没有确认过片名时，用 TMDB 试识别一次 —— 识别出来就能建
        # 「片名 (年份)/」目录并写 nfo，比原名散落在 movies 根下更好刮削。
        # 识别不出（番号、小众片）就维持原样硬链接，行为与改动前一致。
        # ★ 成人区跳过识别：番号在 TMDB 里不存在，硬查只会认成一个不相干的同名
        #   电影，把目录名换成错的中文片名还写一份错 nfo（比原名更难认）。
        if kind != "adult" and not (meta and meta.get("title")):
            tm = _tmdb_movie(name)
            # 与剧集分支一致：目录名可能只是个种子标题（`_sim_mv`、`Movie.2023`），
            # 真正的片名在内部文件名里。目录名认不出就再拿文件名试一次。
            if not tm and files:
                inner = os.path.basename(files[0])
                if inner and inner != name:
                    tm = _tmdb_movie(inner)
            if tm and tm.get("title"):
                meta = {"title": _safe_name(tm["title"]),
                        "year": tm.get("year") or "",
                        "original": tm.get("original") or "",
                        "tmdb_id": tm.get("tmdb_id") or "",
                        "kind": "movies"}
        # JAV 番号识别（成人区）：番号在 TMDB 不存在（见上），改走 JavBus ——
        # 确认番号存在才建「番号/」目录并写 JAV nfo+海报（渐进增强），
        # 认不出/查不到维持原样平铺，绝不动普通成人条目。
        # ★ 单文件与单/双视频文件夹（如 SSIS-001/SSIS-001.mp4 + sample）都支持；
        #   多视频合集（>3 个视频，如月度合集）跳过，保持原样目录。
        # ★ 成人番号优先识别：哪怕前面通用电影解析器从「ABP-159 片名...」里拆出了 title，
        #   只要 kind == "adult" 且能抽出规范番号，必须优先走 JAV 刮削并归入 adult/movies/<女优>/<番号>/，
        #   绝不能被普通电影标题拦截而掉进 ShortVideo！
        if kind == "adult" and JAV_SCRAPE == "1" and not (meta and meta.get("jav")):
            _av_vids = [p for p in files if os.path.splitext(p)[1].lower() in VIDEO_EXT]
            if len(_av_vids) <= 3:
                _jc = _extract_jav_code(name, _av_vids or files)
                if _jc:
                    _jm = None
                    try:
                        _jm = jav_meta.get_meta(_jc) if jav_meta else None
                    except Exception:
                        _jm = None
                    if _jm and _jm.get("title"):
                        _acts = [str(a).strip() for a in (_jm.get("actresses") or []) if str(a).strip()]
                        _actor_dir = _safe_name(_acts[0]) if _acts else "未知"
                        if not _actor_dir:
                            _actor_dir = "未知"
                    else:
                        # 即使 JavBus 暂时超时/未收录，只要确认是番号片，也归入 adult/movies/未知/<番号>/
                        # 供影片墙「扫描补刮」后续补齐，绝不丢进 ShortVideo
                        _actor_dir = "未知"
                    meta = {"title": _jc, "year": "", "kind": "adult",
                            "jav": True, "jav_code": _jc, "jav_actor": _actor_dir}
        if meta and meta.get("title"):
            folder = meta["title"]
            recognized = True
            if meta.get("year"):
                folder = f"{folder} ({meta['year']})"
            folder = _safe_name(folder)
            if meta.get("jav") and meta.get("jav_actor"):
                # 兜底纠偏：哪怕番号片被下在顶层 downloads/adult/ 或 downloads/adult/ShortVideo/，
                # 只要确认是 JAV 番号片，整理时直接归入 media/adult/movies/<女优>/<番号>/，
                # 不让它掉进 ShortVideo 导致影片墙扫不到。
                cat_clean = _zs_clean(str(cat or "")).strip("/")
                if cat_clean in ("adult", "adult/ShortVideo", "adult/短视频"):
                    dest_root = os.path.join(disk_media_root(disk_id, "adult"), "movies")
                    cat = "adult/movies"
                dest_root = os.path.join(dest_root, meta["jav_actor"], folder)
            else:
                dest_root = os.path.join(dest_root, folder)
            # 视频主文件也改名成「片名 (年份).ext」。Jellyfin 本来靠目录名就能认，
            # 但规范文件名让「下载区 ↔ 媒体库」一眼对得上，也避免只读文件名的
            # 客户端把一串发布组标签当标题。
            # 只在「恰好一个视频」时改：多个视频（正片 + 花絮 / 多版本）保持原名，
            # 否则会互相覆盖 —— 硬链接的目标已存在时 hardlink() 直接返回 exists 跳过，
            # 结果就是丢文件。
            vids = [p for p in files if os.path.splitext(p)[1].lower() in VIDEO_EXT]
            if len(vids) == 1:
                vid = vids[0]
                vid_stem = os.path.splitext(os.path.basename(vid))[0]
                used = set()
                for p in files:
                    base = os.path.basename(p)
                    low = os.path.splitext(base)[1].lower()
                    if low in JUNK_EXT or low in EBOOK_EXT:
                        continue
                    new = _retitle(base, folder, vid_stem)
                    if new.lower() in used or new == base:
                        continue        # 撞名就别改，宁可保留原名也不能覆盖
                    used.add(new.lower())
                    renamed[base] = new
        elif kind == "adult" and os.path.isdir(path):
            # 成人区跳过识别 → 永远拿不到「片名 (年份)」，目录型条目（月度合集）
            # 此前直接平铺进 里番/ 根：种子内部的 CHS/CHT/RAW、海报目录全散在
            # 观看区顶层。改为按种子名建一层目录，media 与 downloads 完全镜像
            # （downloads/adult/里番/2026年07月合集 → media/adult/里番/2026年07月合集/），
            # 子目录内部结构原样保留；单文件条目仍平铺，不套同名目录。
            folder = _safe_name(name)
            dest_root = os.path.join(dest_root, folder)

    # 统一兜底：目录型条目识别失败（tv/movies 四级兜底都没认出）或跳过识别
    # （adult），且还没建目录 → 按种子名建一层目录，media 与 downloads 完全镜像，
    # 不再平铺库根。这样「下载区 ↔ 媒体区」逐字节对得上，Jellyfin 靠目录名/文件名
    # 自行刮削（不写 nfo，与 adult 合集现状一致）。
    #   ① 单文件条目（os.path.isfile）不套目录 —— 镜像无意义，保持平铺；
    #   ② music 平铺：Jellyfin 音乐库靠音频 tag 刮削，套种子名目录反而干扰；
    #   ③ books 镜像：无库、天然不可见，镜像只让两侧逐字节对上、零副作用。
    if not folder and os.path.isdir(path) and kind != "music":
        folder = _safe_name(name)
        dest_root = os.path.join(dest_root, folder)

    plan, seen_dst = [], {}
    if os.path.isfile(path):
        dst_name = renamed.get(name, name)
        dst = os.path.join(dest_root, dst_name)
        seen_dst[dst.lower()] = path
        plan.append((path, dst, name in renamed))
    else:
        for p in files:
            rel = os.path.relpath(p, path)
            base = os.path.basename(p)
            dst = per_target.get(p)
            if dst is None:
                dst_name = renamed.get(base, base)
                dst_dir = os.path.dirname(rel)
                dst = (os.path.join(dest_root, dst_dir, dst_name) if dst_dir
                       else os.path.join(dest_root, dst_name))
            # 目标去重：两个源文件算出同一个目标时，后来的退回原名；
            # 原名也被占就加序号。宁可多一个丑名字，也绝不静默丢文件 ——
            # 「38 集只进库 1 集」就是没有这道闸门造成的。
            key = dst.lower()
            if key in seen_dst:
                alt = os.path.join(dest_root, rel)
                if alt.lower() in seen_dst:
                    stem, ext = os.path.splitext(alt)
                    i = 2
                    while f"{stem} ({i}){ext}".lower() in seen_dst:
                        i += 1
                    alt = f"{stem} ({i}){ext}"
                print(f"[organizer] 目标重名，改落 {os.path.basename(alt)}（源 {base}）", flush=True)
                dst = alt
                key = dst.lower()
            seen_dst[key] = p
            plan.append((p, dst, base in renamed or p in per_target))

    # 主视频排最前：target 必须指向视频文件，否则会落在字幕/音轨上，
    # 前端「路径」按钮、Jellyfin 条目定位都会指错地方。
    plan.sort(key=lambda x: 0 if os.path.splitext(x[0])[1].lower() in VIDEO_EXT else 1)

    linked, conflicts, link_fails, target = [], [], [], ""
    for f_src, f_dst, f_renamed in plan:
        why = {}
        try:
            # 改过名的必须 force：目录里已经有指向同一 inode 的旧链接时，
            # 普通模式会误判成「已存在」直接返回，新名字根本建不出来
            state = hardlink(f_src, f_dst, force=f_renamed, why=why)
        except OSError as exc:
            return {"src": name, "category": cat, "ok": False,
                    "error": f"{type(exc).__name__}: {exc}", "ts": time.time(),
                    "next_try": time.time() + RETRY_GAP}
        # ★ conflict = 目标路径上已经是**别人的**文件（inode 不同），我们一个
        #   字节都没建。以前这种情况照样写进 files/target，等于替别人认领了
        #   这份文件 —— 之后删本条记录会把另一条记录的库文件删掉，target 随之
        #   消失、_detect_stale 判 gone，连那条的种子和下载源一起删。
        #   冲突文件一律不进 files、不当 target，单独记到 conflicts 里给人看。
        # ★ conflict 与 failed 是两件事，以前混成一个 conflicts 列表：磁盘满
        #   （ENOSPC）/没权限（EACCES）都会被写成「目标重名、没进库（这些路径属于
        #   别的条目）」，用户照着去改名字也修不好，因为真正的原因是盘满。
        if state == "conflict":
            conflicts.append({"from": os.path.basename(f_src), "to": f_dst})
            continue
        if state == "failed":
            link_fails.append({"from": os.path.basename(f_src), "to": f_dst,
                               "error": why.get("error") or "建链接失败"})
            continue
        linked.append({"from": os.path.basename(f_src), "to": f_dst, "state": state})

    # target 优先主视频：plan 已按「视频在前」排过序，但主视频可能整条冲突被
    # 剔掉，这时不能再顺手拿第一个字幕当 target（前端「路径」按钮会指到字幕上）。
    for x in linked:
        if os.path.splitext(x["to"])[1].lower() in VIDEO_EXT:
            target = x["to"]
            break
    if not target and linked:
        target = linked[0]["to"]

    # ★ 主视频没进库（ENOSPC / EACCES…）却把辅助文件建成了 → 不能当成功：target
    #   会落到 nfo/字幕上，Jellyfin 里留下一个打不开的条目，而且记录一旦存在就算
    #   「已入库」，再也不会重试（只有 stale 检测才可能发现）。把刚建的链接摘掉，
    #   按失败返回，到点重试。只在「确实该有视频」时才这么做 —— 纯图片包不算。
    plan_has_video = any(os.path.splitext(x[0])[1].lower() in VIDEO_EXT for x in plan)
    video_linked = any(os.path.splitext(x["to"])[1].lower() in VIDEO_EXT for x in linked)
    if plan_has_video and not video_linked and (link_fails or conflicts):
        reason = (link_fails[0]["error"] if link_fails
                  else "目标路径已被别的条目占用（重名冲突）")
        for x in linked:
            try:
                os.remove(x["to"])
            except OSError:
                pass
        print(f"[organizer] ⚠ 「{name}」主视频没进库（{reason}），"
              f"已摘掉刚建的 {len(linked)} 个链接，等下一轮重试", flush=True)
        return {"src": name, "category": cat, "ok": False,
                "error": f"主视频没进库（{reason}），本次没有入库",
                "conflicts": conflicts[:20], "link_fails": link_fails[:20],
                "ts": time.time(), "next_try": time.time() + RETRY_GAP}

    # 一个文件都没建成（全部重名冲突）→ 明确记成失败，不留下一条「有 src 没
    # target」的假成功记录。带 next_try，到点会重试。
    if not linked:
        return {"src": name, "category": cat, "ok": False,
                "error": "所有目标路径都已被其它条目占用（重名冲突），本次没有入库",
                "conflicts": conflicts[:20], "ts": time.time(),
                "next_try": time.time() + RETRY_GAP}

    if conflicts:
        print(f"[organizer] ⚠ 「{name}」有 {len(conflicts)} 个文件目标重名、没进库："
              f"{', '.join(c['from'] for c in conflicts[:3])}"
              f"{' …' if len(conflicts) > 3 else ''}"
              f"（这些路径属于别的条目，本条记录不会去动它）", flush=True)

    if link_fails:
        print(f"[organizer] ⚠ 「{name}」有 {len(link_fails)} 个文件建链接失败、没进库："
              f"{', '.join(f['from'] for f in link_fails[:3])}"
              f"{' …' if len(link_fails) > 3 else ''}"
              f"（{link_fails[0]['error']}；多半是盘满或没权限，不是重名）", flush=True)

    # 确认过片名的条目写 nfo。剧集结构化入库时 nfo 要写在「剧名目录」，
    # 而不是 Season 子目录（Jellyfin 的 tvshow.nfo 在剧名根下）。
    # ★ nfo 目录必须从 target 反推，不能退回 kind_dir(kind)：kind_dir 恒返
    #   **d1** 的 /data/media/<kind>，于是 d2 上的剧、以及用户自建分类
    #   （media/tv/日番/…）的 nfo 会写到 d1 去 —— _write_nfo 里有
    #   makedirs(exist_ok=True)，结果是 d1 凭空多出一部 0 集的幽灵剧集，
    #   而 d2 上真正有集的目录反而没有 nfo、丢了 tmdbid。
    if meta and meta.get("title"):
        if kind == "tv" and folder:
            nfo_dir = os.path.dirname(target) if target else dest_root
            # target 在 Season 子目录里 → 上跳到剧名根
            if re.match(r"(?i)^season\s*\d+$", os.path.basename(nfo_dir)):
                nfo_dir = os.path.dirname(nfo_dir)
        else:
            nfo_dir = os.path.dirname(target) if target else dest_root
        if meta.get("jav"):
            _write_jav_nfo(nfo_dir, meta.get("jav_code") or meta["title"])
        else:
            _write_nfo(nfo_dir, meta)
            # 顺手落一张 poster.jpg：Jellyfin 的本地图片读取器会直接用它，不必等它
            # 去 TMDB 的图片 CDN 慢慢下（那条链是异步的，这正是「海报晚几秒才出」
            # 的原因）。失败静默 —— 图没有也能刮，不能让入库因为一张图失败。
            _save_local_poster(nfo_dir, meta)

    rec = {"src": name, "category": cat, "kind": kind, "target": target,
           "files": linked, "ts": time.time(), "ok": True,
           # media 侧镜像根目录：增量入库（_topup_flat）靠它定位，
           # 不用再从 target 反推——反推在子目录很深时会猜错
           "dest": dest_root}
    # ★ 「入库了，但 Jellyfin 大概认不出来」的标记。tv 条目如果没从名字里解析出
    #   剧名/集号，就只能平铺链接（media/tv/日番/<文件名>）；Jellyfin 的剧集库要的是
    #   「剧名目录 + Season NN」或文件名里的 SxxEyy，认不出来的条目会永远躺在库里，
    #   而且**任何清单都不列它**（第二十七轮实测：一个 5 文件的包在
    #   unclaimed / weak / C 三处全都不出现）。打了标之后由「找漏」清单列出来，
    #   至少有人看得见、能重新识别或只删记录。
    if kind in ("tv", "movies") and not recognized:
        rec["naming"] = "flat"
    if conflicts:
        rec["conflicts"] = conflicts[:20]
    if link_fails:
        rec["link_fails"] = link_fails[:20]
    # 记录种子 hash：删除时按 hash 精确删，不再靠文件名猜。
    # 索引带 5 秒 TTL，批量入库也只打一次 qB；qB 不可用则留空，删除时再实时补查。
    h = entry_hash(name)
    if h:
        rec["hash"] = h
    if meta:
        rec["meta"] = meta
    if used_meta_key:
        with _lock:
            _pending_meta.pop(used_meta_key, None)
        _save_meta()
    return rec


def _maybe_new_category(cat, name):
    """下载目录下的未知子目录，会不会是一条还没进注册表的新分类？

    返回 True 表示确实新注册了 —— 调用方应该跳过它，等下一轮按分类扫。
    每个进程对同一个名字只复核一次：注册表变化只可能来自 user_cats.json 热加载
    或内置表更新，1 秒一轮重算没有意义。
    复核后仍不在注册表里，就是普通下载条目（整季包、单集目录都长这样）。
    """
    key = f"{cat}/{name}"
    if key in _unknown_synced:
        return False
    _unknown_synced.add(key)
    before = set(cats())
    try:
        sync_categories(force=True)
    except Exception:  # noqa: BLE001
        return False
    after = set(cats())
    if key in after and key not in before:
        print(f"[organizer] 检测到新增分类 {key}，本轮跳过，下一轮按分类入库")
        return True
    return False


# ★ 扫描提速：目录没动过就跳过这一条。
#
# 为什么需要：`_real_files()` 要为每个文件取一次 size/mtime，容器里 /data 是 9p
# 挂载，一次 stat 2.3ms —— 三千多个文件就是 6 秒。而主循环 `SCAN_INTERVAL` 默认
# 1 秒，于是**一轮扫描 6.2 秒、下一轮紧接着又开始**：organizer 长期占着全局锁
# （接口跟着变慢），文件系统也一直在被扫（2026-11-18 实测）。
#
# 为什么安全：qB 下载中的文件是 `xxx.!qB`，下完才改名成正式名 —— 改名会改父目录
# 的 mtime。所以「父目录 mtime + size 都没变」就等于「这一条没有新文件进来」。
# 另外每 SCAN_FULL_SEC 秒（默认 120）无条件全量扫一次兜底，防止任何边角情况
# （比如某些文件系统 mtime 不刷新）导致漏扫。
_SCAN_SEEN = {}                 # 条目路径 -> ((mtime, size), 上次扫描时刻)
SCAN_FULL_SEC = float(os.environ.get("SCAN_FULL_SEC") or "120")


def _scan_skip(path, prev):
    """这一条上轮扫过、之后目录没动 → 返回 True（跳过本轮）。

    `prev` 是已有记录：识别失败（ok=False）的条目一律重扫，它会靠 next_try 重试。
    """
    if not prev or not prev.get("ok"):
        return False
    try:
        st = os.stat(path)
    except OSError:
        return False                # stat 不动就老实扫一遍（让 organize_entry 报错）
    cur = (st.st_mtime, st.st_size)
    now = time.time()
    old = _SCAN_SEEN.get(path)
    if old and old[0] == cur and now - old[1] < SCAN_FULL_SEC:
        return True
    _SCAN_SEEN[path] = (cur, now)
    return False


# 本轮扫描里「因为刚变动过而跳过」的条目数（用户点一次「立即整理」看不到东西时，
# 得有人告诉他为什么 —— 2026-11-21 实测：刚下完立刻点，界面只回「新入库 0 项」）。
_SCAN_PENDING = {"n": 0}


def scan_pending():
    """上一轮扫描里被「刚变动过」挡下的条目数（≥1 说明还得再等几十秒）。"""
    return int(_SCAN_PENDING["n"])


_SCAN_DUP = {"n": 0}


def scan_duplicate():
    """上一轮因为「内容和另一条记录是同一份」而被跳过的条目数。"""
    return int(_SCAN_DUP["n"])


def _ino_set(paths):
    out = set()
    for p in paths:
        try:
            st = os.stat(p)
        except OSError:
            continue
        if st.st_ino:
            out.add((st.st_dev, st.st_ino))
    return out


def duplicate_of(path, files):
    """这个条目是不是「已经入库过的那份内容的另一个路径」。

    只在**同名**记录之间比（目录名相同才可能是同一次搬移/硬链接副本），
    再按 inode 全等确认 —— 不做全库 stat（9p 上一次 2.3 毫秒，全库要 7 秒）。

    为什么需要：qB 换了保存位置、或者有人把同一个包硬链接到另一处，
    扫描器会把它当成新条目再入库一次 → 库里同一个 inode 被链两份，
    Jellyfin 出现两个条目，而且两条记录都「有效」，谁也清不掉谁。
    """
    base = os.path.basename(path).rstrip("/\\").lower()
    if not base:
        return ""
    mine = _ino_set([str(x if isinstance(x, str) else (x or {}).get("path") or "")
                     for x in files])
    if not mine:
        return ""
    me = os.path.normpath(path)
    for key, rec in _org_items():
        if not isinstance(rec, dict):
            continue
        if os.path.normpath(key) == me:      # 自己那条不算重复（键的斜杠风格可能不同）
            continue
        if os.path.basename(key).rstrip("/\\").lower() != base:
            continue
        if not rec.get("ok"):
            continue
        # 旧记录的下载区路径在「整包搬走」之后就不存在了，所以还要拿
        # 库内那份（`to`）来比 —— 它和搬过去的源文件是同一批 inode（硬链接）。
        cands = []
        for f in (rec.get("files") or []):
            dl = f.get("dl") or os.path.join(key, str(f.get("from") or ""))
            if dl:
                cands.append(str(dl))
            if f.get("to"):
                cands.append(str(f["to"]))
        theirs = _ino_set(cands)
        if theirs and mine <= theirs:
            return rec.get("src") or os.path.basename(key)
    return ""


def _organize_tracked(path, cat, infer_kind=False):
    """organize_entry 的记账版本：返回 None 时区分「刚变动过」和「真的没事可做」。"""
    rec = organize_entry(path, cat, infer_kind=infer_kind)
    if rec is None:
        try:
            if os.path.exists(path) and not _entry_ready(path):
                _SCAN_PENDING["n"] += 1
        except OSError:
            pass
    return rec



# 目录名大小写与分类不一致：每条路径只提醒一次（不然每秒刷一行）
_CASE_DIR_LOGGED = set()


def _warn_case_dir(root, name, want):
    """下载根下的目录名只差大小写：当分类目录处理，并提醒一次。"""
    ck = (os.path.normcase(os.path.normpath(root)), name)
    if ck in _CASE_DIR_LOGGED:
        return
    _CASE_DIR_LOGGED.add(ck)
    print(f"[organizer] 目录名大小写与分类不一致：「{os.path.join(root, name)}」"
          f"按分类「{want}」处理（NTFS 上两者是同一个目录，没有重复入库）", flush=True)



def _scan_category(cat, added, infer=False, disk_id="d1"):
    """扫某块盘上一个下载分类目录。infer=True 时靠识别结果反推媒体类型。"""
    base = os.path.join(disk_dl_root(disk_id), *cat.split("/"))
    if not os.path.isdir(base):
        return
    reg = set(cats())          # 子分类目录（如 Album/Compilation）单独扫，别当条目
    for name in sorted(os.listdir(base)):
        if f"{cat}/{name}" in reg:
            continue
        if name in _state["ignored"]:      # 用户只删了记录，别再把它扫回来
            continue
        path = os.path.join(base, name)
        # 未知子目录先确认不是「新增分类」：是的话整条跳过，
        # 否则整个分类会被当成一个下载条目吞掉（名字和集号全错）。
        if os.path.isdir(path) and _maybe_new_category(cat, name):
            continue
        if _scan_skip(path, _state["organized"].get(path)):
            continue
        try:
            rec = _organize_tracked(path, cat, infer_kind=infer)
        except Exception as exc:  # noqa: BLE001 —— 单个条目失败不影响其它
            rec = {"src": name, "category": cat, "ok": False,
                   "error": f"{type(exc).__name__}: {exc}", "ts": time.time(),
                   "next_try": time.time() + RETRY_GAP}
        if not rec:
            continue
        # ★ 别用「失败记录」覆盖一条已经能用的记录：并发（用户连点两下扫描、
        #   后台主循环同时进来）时，后跑的那次可能因为别的原因报错，
        #   而旧记录里文件明明都还在。覆盖的后果是台账变成「ok=false、零文件」，
        #   库里那份链接还在 → 回收/对账/分组全都不认这一条（实测十个线程同时
        #   扫描一个包，最后可能只剩一条空记录）。
        old = _state["organized"].get(path)
        if (isinstance(rec, dict) and rec.get("ok") is False
                and isinstance(old, dict) and old.get("ok", True)
                and (old.get("files") or [])):
            _log_keep_good(path, rec.get("error") or "")
            continue
        # ★ 第 86 轮：扫描这一轮的 `prev` 也是早先取的快照，写回同样要走「基线校验」
        _store_entry(path, rec, old.get("ts") if isinstance(old, dict) else None)
        added.append(rec)


_KEEP_LOG = {}
_KEEP_TTL = 6 * 3600


def _log_keep_good(path, err):
    """「这一轮入库失败、但旧记录是好的」按 6 小时去重打一行（扫描可能每秒重来）。"""
    now = time.time()
    if now - _KEEP_LOG.get(path, 0) <= _KEEP_TTL:
        return
    _KEEP_LOG[path] = now
    print("[organizer] 入库这一轮失败了（%s），台账里这条记录还是好的，先不覆盖：%s"
          % ((err or "没有给原因")[:120], os.path.basename(path)), flush=True)


def scan_once(force=False):
    """扫一遍下载目录（所有盘）。返回新增记录列表。"""
    added = []
    _SCAN_PENDING["n"] = 0
    _SCAN_DUP["n"] = 0
    # 至少有一块盘的 downloads 存在才继续（d1 恒存在；多盘时某块盘掉线就跳过它）。
    if not any(os.path.isdir(disk_dl_root(d["id"])) for d in DISKS):
        return added
    # 加盘后 Jellyfin 库路径要跟着补，否则新盘内容在 Jellyfin 里静默不显示。
    # 必须在 _lock 外调（里面有网络请求），签名没变时是零成本。
    try:
        jf_sync_library_paths()
    except Exception as exc:  # noqa: BLE001
        print(f"[organizer] 同步 Jellyfin 库路径失败（不影响入库）："
              f"{type(exc).__name__}: {exc}")
    with _lock:
        # 注册表里的每个下载目录 × 每块盘都要扫：finder 自己的 5 个 + 细分
        # 的 19 个分类。例外：`other` 是「没归到任何分类」的兜底目录（种子板块
        # 没映射上、或手动加种没选分类都会落到这），和 downloads 根目录一样没有
        # 可靠分类信息——这里也走识别反推：认出 tmdb_id → movies/tv，认不出仍按
        # other 入库（2026-10-30 用户拍板：只放开 other 这一个目录）。
        for disk in DISKS:
            for cat in cats():
                _scan_category(cat, added, infer=(cat == "other"),
                               disk_id=disk["id"])
        # 每块盘 downloads 根目录下的条目（qB 用默认保存路径、没填分类）。
        # 这里没有分类可依，只能靠识别结果反推类型：认出 tmdb_id → movies/tv，
        # 认不出仍归 other（media/other，Jellyfin 无库）。
        roots = _root_cats()
        _roots_low = {}
        for _r in roots:
            _roots_low.setdefault(_r.lower(), _r)
        for disk in DISKS:
            dl_root = disk_dl_root(disk["id"])
            if not os.path.isdir(dl_root):
                continue
            for name in sorted(os.listdir(dl_root)):
                if name in roots:
                    continue
                # ★ 2026-11-21（第三十七轮）：分类目录判断必须**大小写不敏感**。
                #   NTFS 上 `TV/` 与 `tv/` 是同一个目录，`name in roots` 判不出来 →
                #   整棵 `TV` 目录被当成一个下载条目入库到 media/other/TV/…：
                #   同一份内容两条记录、库里两套链接，删掉一条另一条还挂着，
                #   Jellyfin 的 other 库里还多出一棵看不懂的树。
                if name.lower() in _roots_low:
                    _warn_case_dir(dl_root, name, _roots_low[name.lower()])
                    continue
                if name in _state["ignored"]:
                    continue
                path = os.path.join(dl_root, name)
                if not os.path.isdir(path) and not os.path.isfile(path):
                    continue
                old_rec = _state["organized"].get(path)
                if _scan_skip(path, old_rec):
                    continue
                try:
                    rec = _organize_tracked(path, DEFAULT_CAT, infer_kind=True)
                except Exception as exc:  # noqa: BLE001
                    rec = {"src": name, "category": DEFAULT_CAT, "ok": False,
                           "error": f"{type(exc).__name__}: {exc}", "ts": time.time(),
                           "next_try": time.time() + RETRY_GAP}
                if not rec:
                    continue
                # 好记录保护：不要用瞬时失败覆盖已成功的入库记录
                if isinstance(old_rec, dict) and old_rec.get("ok") and not rec.get("ok"):
                    continue
                _state["organized"][path] = rec
                if rec.get("ok"):
                    added.append(rec)
        if added:
            _save_state()
    if added:
        notify_jellyfin()
        # 补字幕排在刷新之后：Jellyfin 得先知道有新文件，才谈得上「索引到它」。
        # 这里只是入队，真正的网络请求在工作线程里，不会拖慢本轮入库。
        try:
            queue_subtitles(added)
        except Exception as exc:  # noqa: BLE001
            print(f"[organizer] 补字幕入队失败（不影响入库）：{type(exc).__name__}: {exc}")
    return added


def notify_jellyfin(force=False):
    """通知 Jellyfin 刷新媒体库，JF_REFRESH_GAP 秒内最多一次。

    被节流或请求失败时记下 pending，主循环会在窗口放开后自动补发，
    避免出现「入库成功了、Jellyfin 却一直不刷新」的漏刷。
    """
    if not JF_KEY:
        return False
    now = time.time()
    if not force and now - (_state.get("jf_ts") or 0) < JF_REFRESH_GAP:
        _jf_pending["flag"] = True
        return False
    try:
        req = urllib.request.Request(
            JF_URL + "/Library/Refresh", data=b"", method="POST",
            headers={"Authorization": f'MediaBrowser Token="{JF_KEY}"'})
        with OPENER.open(req, timeout=15) as resp:
            resp.read()
        with _lock:                 # 快照必须在锁内取，否则可能写到旧状态
            _state["jf_ts"] = now
            _save_state()
        _jf_pending["flag"] = False
        return True
    except Exception:  # noqa: BLE001
        _jf_pending["flag"] = True
        return False


# ---------------------------------------------------------------- 入库后补字幕
# 为什么挂在这里：外部订阅/整理工具的字幕插件都挂在「它自己整理完成」这个
# 事件上，而整理归本模块，那个事件永远收不到（历史实测：transferhistory 里
# 只有两条失败记录），所以那些插件对现有媒体库完全无效——不是配置问题。
# 真正知道「哪个文件刚入库」的只有这里，所以由入库器触发一次。
#
# 三条硬约束，缺一条都会出事：
#   1. 绝不能拖慢入库：只往队列塞路径，所有网络请求在单独的 daemon 线程里做。
#      _lock 里一行网络代码都不许有——三向删除用同一把锁，卡住就等于停服。
#   2. 绝不能把入库搞崩：整轮异常在线程里吃掉、只记日志；SUBTITLE_AUTO=0 关闭。
#   3. 新链接的文件此刻 Jellyfin 还没索引，拿不到 ProviderIds 和时长，必须等它被
#      扫进库再搜（subtitle_fetch.run(wait_seconds=...) 轮询），不能当场就查。
_sub_q = queue.Queue(maxsize=SUB_QUEUE_MAX)


def _subtitle_job(job):
    """处理一个文件：跑一遍字幕搜索。失败只记日志，不影响任何入库状态。"""
    # 延迟导入：脚本缺失/依赖缺失时入库照常工作，只是没有字幕功能
    import subtitle_fetch as sf

    path = job.get("path") or ""
    tries = job.get("tries") or 0
    if _SUB_NO_CRED[0]:
        # 已经确认没凭据：这条任务不可能成功，直接丢（别每分钟跑一个空转的搜索）
        return
    if not path or not os.path.exists(path):
        return
    res = sf.run(
        paths=[path], wait_seconds=SUB_WAIT,
        jf_base=JF_URL, jf_token=JF_KEY,
    )
    # `run()` 现在会**先判凭据再扫库**，没凭据直接回 skipped=no_credentials（不抛异常）。
    # 这条分支必须在这里接住：否则标志永远不置位，队列会被下一轮入库重新灌满，
    # 每个任务虽然秒退，但日志里还是会有「排队 N 个」这种无意义动作。
    if (res or {}).get("skipped") == "no_credentials":
        if not _SUB_NO_CRED[0]:
            _SUB_NO_CRED[0] = True
            print("[organizer] 没配 OpenSubtitles 凭据，先不补字幕了"
                  "（配好 OS_API_KEY 或 data/.subtitle/conf.json 后重启 finder）", flush=True)
        _drop_subtitle_backlog()
        return
    pending = res.get("pending") or []
    if pending and tries < SUB_RETRY:
        # 不在这里 sleep：排到队尾，让其它条目先处理，等它再轮到时 Jellyfin
        # 多半已经扫完了。整季包一次塞十几个文件时也不会互相堵住。
        _subtitle_enqueue(path, tries + 1)


_SUB_NO_CRED = [False]      # 已经提示过「没配字幕凭据」，别再排队刷屏


def _subtitle_enqueue(path, tries=0):
    if _SUB_NO_CRED[0]:
        return
    return _subtitle_enqueue_impl(path, tries)


def _drop_subtitle_backlog():
    """把补字幕队列里还没处理的任务全部丢掉（没凭据时的唯一正确做法）。返回丢掉几个。"""
    n = 0
    while True:
        try:
            _sub_q.get_nowait()
        except queue.Empty:
            break
        try:
            _sub_q.task_done()
        except ValueError:          # 计数本来就不对，忽略
            pass
        n += 1
    if n:
        print(f"[organizer] 补字幕队列已清空（{n} 个任务，没有凭据做不了）", flush=True)
    return n


def subtitle_state():
    """补字幕的当前状态（给 doctor / 界面看）：凭据有没有、队列里排了多少。"""
    # ★ `creds` 必须是「真的有没有凭据」，不是「之前那次是不是被判没凭据」：
    #   标志位只在任务真跑过一次之后才置位，重启后永远先是 False；而 doctor 要回答的
    #   是「字幕会不会自动补」，那取决于凭据本身（实盘第一次实现就答错了）。
    try:
        import subtitle_fetch as _sf
        _has = bool(_sf.has_credentials())
    except Exception:                           # noqa: BLE001 探测失败就当没有
        _has = False
    return {"creds": _has and not _SUB_NO_CRED[0], "queued": _sub_q.qsize(),
            "auto": bool(SUB_AUTO), "max": SUB_QUEUE_MAX}


def _subtitle_worker():
    while True:
        job = _sub_q.get()
        try:
            _subtitle_job(job)
        except BaseException as exc:  # noqa: BLE001  线程内兜底，绝不让它冒出去
            msg = str(exc)
            if "OpenSubtitles 凭据" in msg:
                # 没配凭据是**恒久**状态：每部片子都打一遍四行说明只会把日志淹掉。
                # 一行说清楚，然后不再为字幕排队（配置好后重启即恢复）。
                if not _SUB_NO_CRED[0]:
                    _SUB_NO_CRED[0] = True
                    print("[organizer] 没配 OpenSubtitles 凭据，先不补字幕了"
                          "（配好 OS_API_KEY 或 data/.subtitle/conf.json 后重启 finder）", flush=True)
                # ★ 队列必须排空：实盘 2026-11-27 一次排进 201 个文件，不排空的话
                #   每条约一分钟地空转（先等 Jellyfin 索引、再发现没凭据），
                #   日志里连刷几小时「待处理 1 个」，而它们永远完成不了。
                _drop_subtitle_backlog()
                continue
            print(f"[organizer] 补字幕异常（不影响入库）：{type(exc).__name__}: {msg}")
        finally:
            _sub_q.task_done()


def _subtitle_enqueue_impl(path, tries=0):
    if not SUB_AUTO or not path:
        return False
    if os.path.splitext(path)[1].lower() not in VIDEO_EXT:
        return False
    try:
        _sub_q.put_nowait({"path": path, "tries": tries})
        return True
    except queue.Full:
        print(f"[organizer] 补字幕队列已满，跳过 {os.path.basename(path)}")
        return False


def queue_subtitles(recs):
    """入库成功后调用：把本次新增的视频文件排进补字幕队列。

    必须按 rec["files"] 逐个排，不能只看 rec["target"]——整季包里一条记录对应
    十几集文件，target 只指向第一个视频，那样就只有第一集能补字幕。
    """
    if not SUB_AUTO or not recs:
        return 0
    # ★ 每轮入库前先问一句「有凭据吗」（一次探测，不是每个文件一次）：
    #   没凭据时把 201 个文件排进队列、再被 worker 全部丢掉，纯属白折腾
    #   （2026-11-27 实测重启一次就演一遍）。
    if _SUB_NO_CRED[0]:
        return 0
    try:
        import subtitle_fetch as _sf
        if not _sf.has_credentials():
            _SUB_NO_CRED[0] = True
            print("[organizer] 没配 OpenSubtitles 凭据，入库后不排补字幕"
                  "（配好 OS_API_KEY 或 data/.subtitle/conf.json 后重启 finder）", flush=True)
            _drop_subtitle_backlog()
            return 0
    except Exception:                           # noqa: BLE001 探测失败就当没有
        pass
    # 这两个库在 Jellyfin 里没有条目（adult 需用户自己加库、other 从来不加），
    # 永远等不到索引，补字幕只会白耗 OpenSubtitles 配额（20 次/天）。
    skip_roots = tuple(os.path.abspath(r).rstrip("/") + "/"
                       for k in ("adult", "other") for r in kind_dirs(k))
    n = 0
    skipped_native = 0
    for rec in recs:
        if not rec or not rec.get("ok"):
            continue
        # 国漫 / 国产剧 / 华语电影 / 内嵌硬字：跳过后台自动补字幕，避免白烧 OpenSubtitles 每日额度
        try:
            import subtitle_fetch as _sf2
            if _sf2.is_native_zh_or_hardsub(cat=rec.get("category") or "", src=rec.get("src") or ""):
                skipped_native += 1
                continue
        except Exception:  # noqa: BLE001
            pass
        # 增量入库的记录里 files 已经是累计全量，只给本次新补的排字幕，
        # 否则每补一次都会把几十集老文件重新排一遍（浪费 OpenSubtitles 配额）。
        for f in (rec.get("added_files") or rec.get("files") or []):
            dst = f.get("to") or ""
            if not dst or os.path.splitext(dst)[1].lower() not in VIDEO_EXT:
                continue
            if os.path.abspath(dst).startswith(skip_roots):
                continue
            if _subtitle_enqueue(dst):
                n += 1
    if n or skipped_native:
        extra = f"（跳过国语/硬字 {skipped_native} 条）" if skipped_native else ""
        print(f"[organizer] 已排入补字幕队列 {n} 个文件{extra}")
    return n


def _jf_disk_root(d):
    """某块盘在 Jellyfin 容器内的媒体根路径。

    d1（/data）恒为 /media；
    平级挂载 d2（/data2、/data3…）→ /media2、/media3…；
    兼容旧版嵌套挂载（/data/d2）→ /media/d2。
    """
    if not d or d.get("root") == "/data":
        return JF_MEDIA_ROOT
    root = (d.get("root") or "").replace("\\", "/").rstrip("/")
    did = str(d.get("id") or "")
    if root.startswith("/data/"):
        return JF_MEDIA_ROOT + "/" + did
    if did.startswith("d") and did[1:].isdigit():
        return JF_MEDIA_ROOT + did[1:]
    return JF_MEDIA_ROOT + "/" + did


def _jf_path_to_local(p):
    """Jellyfin 报的路径 → finder 眼里的路径（同时支持平级 /media2 与旧版 /media/d2）。"""
    if not p:
        return ""
    pp = p.replace("\\", "/")
    # 先匹配非 d1 盘的平级 Jellyfin 根（如 /media2 → /data2/media）
    for d in DISKS:
        if d.get("root") == "/data":
            continue
        jr = _jf_disk_root(d).rstrip("/")
        if pp == jr:
            return os.path.join(d["root"], "media")
        if pp.startswith(jr + "/"):
            return os.path.join(d["root"], "media", pp[len(jr) + 1:])
    if pp == JF_MEDIA_ROOT:
        return MEDIA_ROOT
    if pp.startswith(JF_MEDIA_ROOT + "/"):
        rest = pp[len(JF_MEDIA_ROOT):]          # 去掉 /media 后的剩余段
        head = rest.lstrip("/").split("/", 1)[0] if rest.strip("/") else ""
        d = disk_by_id(head)                    # 兼容旧版 /media/d2/xxx
        if d and d["root"] != "/data":
            return os.path.join(d["root"], "media",
                                rest.lstrip("/")[len(head):].lstrip("/"))
        return MEDIA_ROOT + rest
    return p


def _local_to_jf(p):
    """finder 路径 → Jellyfin 路径（_jf_path_to_local 的逆，逐盘映射）。"""
    if not p:
        return ""
    pp = p.replace("\\", "/").rstrip("/")
    # 按最长前缀优先匹配，防止嵌套配置下 /data/media 抢先命中
    ordered = sorted(DISKS, key=lambda d: -len((d.get("root") or "").rstrip("/")))
    for d in ordered:
        mroot = os.path.join(d["root"], "media").replace("\\", "/").rstrip("/")
        if pp == mroot or pp.startswith(mroot + "/"):
            return _jf_disk_root(d).rstrip("/") + pp[len(mroot):]
    return p


# ------------------------------------------------------- Jellyfin 库路径自动同步
# 为什么需要：Jellyfin 的一个「库」可以挂多个物理路径（Locations 是数组），加盘后
# 如果不在库设置里补上 /media2/<kind>，新盘入库的文件在 Jellyfin 里**完全不显示**
# —— 不报错、不提示、全库刷新也没用，是典型的静默故障。这里让它跟着 FINDER_DISKS
# 自动补齐，把「手动点一次添加文件夹」这一步彻底去掉。
#
# 三条安全约束（缺一条都可能伤到媒体库）：
#   1. **只 POST 新增，绝不 DELETE**。删掉一个 Location 会让库里对应条目直接从界面
#      消失，Jellyfin 没有任何「撤销」。
#   2. **只处理能认出 kind 的库**：从库现有 Locations 的最后一段反推（/media/tv → tv、
#      /media2/tv → tv），认不出（用户自建的其他库）整库跳过，绝不按库名去猜。
#   3. 失败只记日志、绝不抛；签名没变就零请求，不会每轮去打 Jellyfin。
_JF_LIB_SIG = {"sig": None}


def _jf_lib_expected():
    """「每块盘 × 每个 kind」在 Jellyfin 里应有的媒体根：{(kind, jf_path)}。"""
    out = set()
    jf_roots = tuple(_jf_disk_root(d).rstrip("/") for d in DISKS)
    for kind in KIND_DIRS:
        for d in DISKS:
            jf = (_local_to_jf(os.path.join(d["root"], "media", kind)) or "")
            jf = jf.replace("\\", "/").rstrip("/")
            if jf and any(jf == r or jf.startswith(r + "/") for r in jf_roots):
                out.add((kind, jf))
    return out


def jf_sync_library_paths(force=False):
    """把每块活跃盘 × 每个 kind 的媒体根补进 Jellyfin 对应库的 Locations，
    并安全摘除已在 disk_manager 中显式退役且卸载的旧盘路径（/mediaN/<kind>）。
    返回新增 + 摘除的变更条数。

    force=True 跳过签名缓存（手动核对/刚改完磁盘配置想立刻生效时用）。
    """
    if not JF_KEY:
        return 0
    want = _jf_lib_expected()
    prune_roots = tuple(
        disk_manager.removed_jf_roots(DISKS, state_dir=STATE_DIR)
        if disk_manager is not None else ()
    )
    sig = (tuple(sorted(want)), prune_roots)
    if not force and _JF_LIB_SIG["sig"] == sig:
        return 0                       # 盘配置没变，本进程已同步过，零请求
    hdrs = {"Authorization": f'MediaBrowser Token="{JF_KEY}"'}
    try:
        req = urllib.request.Request(JF_URL + "/Library/VirtualFolders", headers=hdrs)
        with OPENER.open(req, timeout=15) as resp:
            folders = json.loads(resp.read().decode("utf-8") or "[]")
    except Exception as exc:  # noqa: BLE001
        print(f"[organizer] 读 Jellyfin 库列表失败（不影响入库）："
              f"{type(exc).__name__}: {exc}")
        return 0                       # 不写签名，下一轮继续试
    added = 0
    removed = 0
    failed = 0
    for f in folders or []:
        if not isinstance(f, dict):
            continue
        name = f.get("Name") or ""
        locs = [str(x).replace("\\", "/").rstrip("/")
                for x in (f.get("Locations") or [])]
        if not name or not locs:
            continue
        # 从现有 Locations 反推 kind：取路径最后一段，必须正好命中 KIND_DIRS 的键。
        # 这样用户把库改名也不影响（不认库名，只认路径）。
        kind = ""
        for loc in locs:
            tail = loc.rsplit("/", 1)[-1]
            if tail in KIND_DIRS:
                kind = tail
                break
        if not kind:
            continue                   # 认不出的库（用户自建）一律不碰
        for k, jf in sorted(want):
            if k != kind or jf in locs:
                continue
            local = _jf_path_to_local(jf)
            try:
                if local and not os.path.isdir(local):
                    os.makedirs(local, exist_ok=True)
                    print(f"[organizer] 建媒体库目录 {local}（补 Jellyfin 路径前必需）")
            except OSError as exc:
                failed += 1
                print(f"[organizer] 建目录 {local} 失败，跳过补路径 {jf}："
                      f"{type(exc).__name__}: {exc}")
                continue
            try:
                body = json.dumps({"Name": name, "Path": jf}).encode("utf-8")
                req = urllib.request.Request(
                    JF_URL + "/Library/VirtualFolders/Paths", data=body, method="POST",
                    headers={**hdrs, "Content-Type": "application/json"})
                with OPENER.open(req, timeout=15) as resp:
                    resp.read()
                added += 1
                locs.append(jf)        # 同库多盘时不重复加
                print(f"[organizer] Jellyfin 库「{name}」补路径 {jf}")
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"[organizer] Jellyfin 库「{name}」补路径 {jf} 失败："
                      f"{type(exc).__name__}: {exc}")
        # 安全摘除：只删「用户在 UI 显式移除且当前确实已卸载」的旧盘路径，且绝不删空库
        if prune_roots and len(locs) > 1:
            for loc in list(locs):
                if len(locs) <= 1:
                    break
                if (kind, loc) in want:
                    continue
                if not any(loc == pr or loc.startswith(pr + "/") for pr in prune_roots):
                    continue
                try:
                    qs = urllib.parse.urlencode({"name": name, "path": loc, "refreshLibrary": "false"})
                    req = urllib.request.Request(
                        JF_URL + "/Library/VirtualFolders/Paths?" + qs,
                        method="DELETE", headers=hdrs)
                    with OPENER.open(req, timeout=15) as resp:
                        resp.read()
                    removed += 1
                    locs.remove(loc)
                    print(f"[organizer] Jellyfin 库「{name}」摘除退役盘路径 {loc}")
                except Exception as exc:  # noqa: BLE001
                    failed += 1
                    print(f"[organizer] Jellyfin 库「{name}」摘除路径 {loc} 失败："
                          f"{type(exc).__name__}: {exc}")
    if failed == 0:
        _JF_LIB_SIG["sig"] = sig
    if added or removed:
        notify_jellyfin(force=True)
    return added + removed


# Jellyfin 里算「媒体条目」的类型。**Photo / PhotoAlbum / Folder 必须算进来**：
# 成人库那种「一堆目录 + 成百上千张 jpg」的合集，文件删掉之后条目会一直挂在
# 库里 —— 2026-11-18 实测 1268 个 Photo + 38 个 PhotoAlbum + 90 个 Folder 全是
# 幽灵（封面还在、视频早没了），就是被这份白名单漏在外面。
JF_GHOST_TYPES = ("Movie,Series,Season,Episode,Audio,Video,MusicVideo,Book,"
                  "Photo,PhotoAlbum,Folder,BoxSet")
# 一次最多清多少条。用户主动点按钮时按这个上限；自动通道（删除/重识别之后）
# 另用更小的 200，避免哪次路径配错把整库扫光。
JF_GHOST_MAX = int(os.environ.get("JF_GHOST_MAX") or "5000")
# 删除顺序：叶子先、父级后。父级先删掉，子条目的 DELETE 会回 404 噪声。
_JF_GHOST_ORDER = {"Photo": 0, "Episode": 0, "Audio": 0, "Video": 0, "MusicVideo": 0,
                   "Season": 1, "Book": 1, "Movie": 2, "Series": 2, "PhotoAlbum": 2,
                   "BoxSet": 2, "Folder": 3}


# 「幽灵条目」预览的短缓存：刷流页每次进来都会问一次，而一次扫描要拉 3000+ 条
# Jellyfin 条目再把整棵媒体库走一遍。真正动手时走 fresh=True 重扫。
_JF_GHOST = {"at": 0.0, "val": None}
JF_GHOST_TTL = 30.0
# 幽灵扫描的后台重算闸门（同一时刻只跑一个）
_JF_GHOST_BG = {"lock": threading.Lock(), "busy": False}


def _jf_ghost_refresh_bg():
    """后台重扫幽灵条目：扫描要拉 3000+ 条 Jellyfin 条目 + walk 整棵媒体库
    （9P 上实测 15 秒），不能让用户点开页面就干等。"""
    with _JF_GHOST_BG["lock"]:
        if _JF_GHOST_BG["busy"]:
            return
        _JF_GHOST_BG["busy"] = True

    def _run():
        try:
            with io_scan("幽灵条目扫描", 1.0) as got:
                if not got:
                    print("[jf] 幽灵条目扫描让路（盘忙或在跑用户动作），下一轮再来")
                    return
                jf_ghost_preview(fresh=True)
        except Exception as exc:            # noqa: BLE001 后台失败不打扰用户
            print(f"[jf] 幽灵条目后台重扫失败：{type(exc).__name__}: {exc}")
        finally:
            with _JF_GHOST_BG["lock"]:
                _JF_GHOST_BG["busy"] = False

    threading.Thread(target=_run, name="jf-ghost-refresh", daemon=True).start()


# 容器类条目：删它会级联删掉子条目（连磁盘文件），所以「没有 Path」绝不能当幽灵。
_JF_CONTAINER_TYPES = ("Series", "Season", "Folder", "CollectionFolder", "BoxSet",
                       "PhotoAlbum", "MusicAlbum", "MusicArtist", "Playlist")


def jf_ghost_scan():
    """扫一遍 Jellyfin，找出「指向的文件已经不在本地」的幽灵条目。

    范围严格限定在我们自己的媒体库根（`all_media_roots()`）下，用户自己挂进
    Jellyfin 的其它库一概不碰。

    ★ 盘掉线 ≠ 文件被删：某块盘的库根目录根本不存在时，那底下所有条目一律
      跳过（记进 `skipped`）。否则拔一次盘就能把整个库清空。
    """
    if not JF_KEY:
        return {"ok": False, "error": "未配置 Jellyfin", "items": [], "ours": 0,
                "skipped": 0, "roots": []}
    roots = tuple(sorted({p.rstrip("/") for p in all_media_roots()}))
    alive = [r for r in roots if os.path.isdir(r)]
    info = [{"path": r, "exists": r in alive} for r in roots]
    # ★ 盘上路径用「一次 walk 建的集合」查，不要逐条 os.path.exists：
    #   容器里 /data 是 9p 挂载，一次 stat 3ms，三千个条目就是 9 秒。
    #   这一步由 server 注入（organizer 不认识 Docker 细节），没注入就退回 exists。
    walker = _DISK_WALKER[0]
    have, walked_bad = (None, set())
    if walker and alive:
        try:
            have, walked_bad = walker(alive)
        except Exception as exc:                              # noqa: BLE001
            print("[organizer] 建盘上路径索引失败（退回逐个 stat）：%r" % (exc,))
    try:
        q = ("/Items?Recursive=true&Limit=20000&Fields=Path,Type"
             # 关掉这两项只是省 Jellyfin 自己的开销：实测 3.1s → 0.9s，条目数不变
             "&EnableTotalRecordCount=false&ImageTypeLimit=0"
             "&CollapseBoxSetItems=false"
             "&IncludeItemTypes=" + JF_GHOST_TYPES)
        req = urllib.request.Request(
            JF_URL + q, headers={"Authorization": f'MediaBrowser Token="{JF_KEY}"'})
        with OPENER.open(req, timeout=45) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "items": [],
                "ours": 0, "skipped": 0, "roots": info}
    # ★ 2026-11-20（第十八轮）：`/Items` 回的**不是对象**时（反代给 JSON 数组、
    #   登录页给裸字符串、老版本给 null），下面 `data.get(...)` 直接 AttributeError，
    #   而这条链挂在 `/api/jf/purge` 与主循环上 —— 一次抛出去就是「清理按钮 500」。
    if not isinstance(data, dict):
        return {"ok": False,
                "error": "Jellyfin 返回的不是对象（%s）" % type(data).__name__,
                "items": [], "ours": 0, "skipped": 0, "roots": info}
    items = data.get("Items")
    if items is not None and not isinstance(items, list):
        return {"ok": False, "error": "Jellyfin 的 Items 不是列表", "items": [],
                "ours": 0, "skipped": 0, "roots": info}

    ours, skipped, ghosts, no_path = 0, 0, [], 0
    for it in items or []:
        if not isinstance(it, dict):
            continue
        # Path 可能是数字/null（Jellyfin 少数版本对失联条目会给 0）——只有字符串才认
        raw = it.get("Path")
        raw = raw.strip() if isinstance(raw, str) else ""
        typ = it.get("Type") or ""
        if not raw:
            # ★ 2026-11-21（第四十一轮）：只有**叶子**条目能凭「没有 Path」判幽灵。
            #   Series / Season / Folder / BoxSet / PhotoAlbum 这些是容器：它们的
            #   Path 为空可能只是因为 Jellyfin 正在扫库、或者是虚拟目录，而它们的
            #   子条目文件好好地在盘上。Jellyfin 的 DELETE /Items 会**连磁盘文件一起删**
            #   并向下级联 —— 删一个「没有 Path 的父级」等于把整季的视频删掉。
            #   容器条目一律跳过，交给「子条目自己的 Path 是否还在」去判。
            if typ in _JF_CONTAINER_TYPES:
                ours += 1
                skipped += 1
                no_path += 1
                continue
            ours += 1
            ghosts.append(it)
            continue
        p = _jf_path_to_local(raw)           # /media/... → /data/media/...
        root = next((r for r in roots if p == r or p.startswith(r + "/")), "")
        if not root:
            continue                          # 不是我们的库
        if root not in alive or root in walked_bad:
            # 盘掉线、或这棵树没走完（权限/IO 错）→ 一律跳过。
            # ★ 没走到 ≠ 不存在：拿它当删除会把整个库清空。
            skipped += 1
            continue
        ours += 1
        exists = (p in have) if have is not None else os.path.exists(p)
        if not exists:
            ghosts.append(it)
    return {"ok": True, "items": ghosts, "ours": ours, "skipped": skipped,
            "no_path": no_path, "roots": info}


def jf_ghost_preview(fresh=False):
    """`jf_ghost_scan()` 的只读摘要（给接口/界面用，不带原始条目）。

    30 秒缓存：刷流页每次进来都会问一次，而一次扫描要拉 3000+ 条 Jellyfin 条目
    并把整棵媒体库 walk 一遍。真正要动手时传 `fresh=True` 重扫（见 POST 路由）。
    """
    now = time.time()
    if not fresh and _JF_GHOST["val"] is not None:
        age = now - _JF_GHOST["at"]
        if age < JF_GHOST_TTL:
            return dict(_JF_GHOST["val"])
        # ★ 过期但手里有旧结果：先回旧结果 + 后台重扫（同 reclaim / badfiles 的做法）。
        #   扫描 15 秒，而「幽灵条目」这种信息晚 15 秒毫无影响。
        out = dict(_JF_GHOST["val"])
        out["stale"] = round(age, 1)
        _jf_ghost_refresh_bg()
        return out
    g = jf_ghost_scan()
    items = g.get("items") or []
    by_type = {}
    for it in items:
        t = it.get("Type") or "?"
        by_type[t] = by_type.get(t, 0) + 1
    out = {
        "ok": bool(g.get("ok")),
        "error": g.get("error") or "",
        "total": len(items),
        "ours": g.get("ours") or 0,
        "skipped": g.get("skipped") or 0,
        "no_path": g.get("no_path") or 0,
        "cap": JF_GHOST_MAX,
        "by_type": by_type,
        "roots": g.get("roots") or [],
        "sample": [{"id": it.get("Id") or "", "name": it.get("Name") or "",
                    "type": it.get("Type") or "",
                    "path": _jf_path_to_local(it.get("Path") or "")}
                   for it in items[:30]],
    }
    if out["ok"]:
        _JF_GHOST.update({"at": now, "val": dict(out)})
    return out


def jf_purge_missing(dry_run=False, cap=None):
    """删掉 `jf_ghost_scan()` 报出来的幽灵条目（`DELETE /Items/{id}`）。

    这些条目的文件已经不存在，删条目不会碰盘上任何文件 —— 但 Jellyfin 的删除
    接口对**存在**的文件是会连文件一起删的，所以调用前必须已经用
    `jf_ghost_scan()` 确认过路径为空/不存在（见 HANDOVER 里那次事故）。
    """
    g = jf_ghost_scan()
    if not g.get("ok"):
        return {"deleted": [], "failed": [], "skipped": g.get("error") or "扫描失败"}
    gone = g.get("items") or []
    limit = JF_GHOST_MAX if cap is None else int(cap)
    if not gone:
        return {"deleted": [], "failed": [], "total": 0}
    if len(gone) > limit:
        return {"deleted": [], "failed": [], "total": len(gone), "aborted": True,
                "error": f"待清理条目 {len(gone)} 个，超过 {limit} 上限，已放弃"
                         f"（先确认媒体库路径没配错，或调大 JF_GHOST_MAX）"}
    if dry_run:
        return {"deleted": [], "failed": [], "total": len(gone),
                "would": [i.get("Name") or "" for i in gone]}

    gone.sort(key=lambda i: _JF_GHOST_ORDER.get(i.get("Type") or "", 1))
    deleted, failed = [], []
    for it in gone:
        iid, nm = it.get("Id"), it.get("Name") or ""
        if not iid:
            continue
        try:
            dreq = urllib.request.Request(
                f"{JF_URL}/Items/{iid}", method="DELETE",
                headers={"Authorization": f'MediaBrowser Token="{JF_KEY}"'})
            with OPENER.open(dreq, timeout=20) as resp:
                resp.read()
            deleted.append(nm)
        except Exception as exc:  # noqa: BLE001
            failed.append(f"{nm}: {type(exc).__name__}")
    return {"deleted": deleted, "failed": failed, "total": len(gone)}


def schedule_jf_purge(delay=8, reason=""):
    """删除/重识别之后延迟清一次幽灵条目（后台线程，不阻塞接口返回）。"""
    if not JF_KEY:
        return False

    def run():
        time.sleep(delay)
        try:
            r = jf_purge_missing(cap=200)
            if r.get("deleted"):
                print(f"[organizer] 清理 Jellyfin 幽灵条目 {len(r['deleted'])} 个"
                      + (f"（{reason}）" if reason else ""))
            elif r.get("aborted"):
                print(f"[organizer] 幽灵条目清理已放弃：{r.get('error')}")
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=run, daemon=True, name="jf-purge").start()
    return True


# ------------------------------------------- Jellyfin 侧的识别跟不跟得上 finder
# finder 与 Jellyfin 是**两套各自独立的 TMDB 搜索**：finder 自己认片、自己决定
# 目录名；Jellyfin 扫到目录之后自己再认一次。两边唯一的桥只有两样东西 ——
#   ① 目录名「片名 (年份)」（Jellyfin 拿它去搜 TMDB）
#   ② 我们写的 movie.nfo / tvshow.nfo（`<uniqueid default="true">` 会被当主
#      ProviderIds；本机库的 LocalMetadataReaderOrder = ["Nfo"]，读取器是开的）
# 所以「同步」不是天然的：
#   · 目录名 + nfo 都对 → Jellyfin 扫完就一致（实测 18 条全对得上）
#   · 换了 nfo 里的 id 但目录名没变 → **全库扫描不会重刮老条目**（扫描只管新增/
#     改过的文件，元数据重刮是另一条 API），Jellyfin 会一直挂着旧识别
# 结论：手动识别 / 重新识别之后，必须**点名让那一个条目重刮**，再回来核对它的
# ProviderIds.Tmdb。光调 /Library/Refresh 不够。
_JF_ITEMS = {"rows": [], "ts": 0.0}


def jf_items(force=False):
    """列一遍库里的 Movie/Series（要 Path 与 ProviderIds），缓存 20 秒。

    一次全库列表在 18 条时是 20ms 级、上千条也就几百毫秒，但手动识别会连着问
    好几次「条目出来了吗」，所以缓存一下；`force=True` 跳过缓存。
    """
    if not JF_KEY:
        return []
    if not force and time.time() - _JF_ITEMS["ts"] < 20:
        return _JF_ITEMS["rows"]
    q = ("/Items?Recursive=true&Limit=20000&IncludeItemTypes=Movie,Series"
         "&Fields=Path,ProviderIds,ProductionYear")
    try:
        req = urllib.request.Request(
            JF_URL + q, headers={"Authorization": f'MediaBrowser Token="{JF_KEY}"'})
        with OPENER.open(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore") or "{}")
    except Exception:                  # noqa: BLE001 —— Jellyfin 不可达就当没有
        return _JF_ITEMS["rows"]
    rows = [it for it in (data.get("Items") or []) if it.get("Id")]
    _JF_ITEMS.update(rows=rows, ts=time.time())
    return rows


def jf_locate(target, kind=""):
    """按 finder 的库内路径找 Jellyfin 条目；找不到返回 None。

    电影比到**文件**（同一目录里可能有多条，比如 CD1/CD2 两个文件不同条目），
    剧集比到**目录**（Jellyfin 的 Series.Path 是 /media/tv/剧名）。
    路径要先经 _local_to_jf 换算：finder 是 /data/media/…，Jellyfin 看到的是
    /media/…（多盘再带 /d2、/d3）。
    """
    want = _local_to_jf(target or "")
    if not want:
        return None
    want = want.replace("\\", "/").rstrip("/")
    is_tv = str(kind or "") == "tv" or "/tv/" in want + "/"
    best = None
    for it in jf_items():
        p = (it.get("Path") or "").replace("\\", "/").rstrip("/")
        if not p:
            continue
        if p == want:
            return it
        if is_tv and (want == p or want.startswith(p + "/")):
            best = best or it          # 剧集：文件的上级就是剧名目录
    return best


def jf_remote_search(kind, name, year="", item_id=""):
    """用 Jellyfin 自己的「识别」搜索（网页里点「识别」时用的就是这个接口）。

    比我们自己猜文件名靠谱：它走 Jellyfin 的 TMDB 客户端、语言设置、以及它自
    己的匹配逻辑，返回的每一条都带 ProviderIds，能直接拿来套用。
    """
    typ = "Series" if str(kind or "") == "tv" else "Movie"
    info = {"Name": name or ""}
    if year:
        try:
            info["Year"] = int(str(year)[:4])
        except (TypeError, ValueError):
            pass
    body = json.dumps({"SearchInfo": info, "ItemId": item_id or ""}).encode()
    try:
        req = urllib.request.Request(
            JF_URL + "/Items/RemoteSearch/" + typ, data=body, method="POST",
            headers={"Authorization": f'MediaBrowser Token="{JF_KEY}"',
                     "Content-Type": "application/json"})
        with OPENER.open(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore") or "[]")
    except Exception:                  # noqa: BLE001
        return []
    return data if isinstance(data, list) else []


def jf_apply_identify(item_id, result):
    """把选中的那一条搜索结果套到条目上（= 网页里点「识别」→ 选中 → 确定）。

    `replaceAllImages=false`：不换已经存在的手工图片。这是 Jellyfin 自己的
    识别通道，所以比「改 nfo + 重刮」可靠 —— 后者实测对**已存在**的条目无效
    （改完 movie.nfo 再 FullRefresh，ProviderIds 一动不动）。
    """
    body = json.dumps(result or {}).encode()
    try:
        req = urllib.request.Request(
            JF_URL + f"/Items/RemoteSearch/Apply/{item_id}?replaceAllImages=false",
            data=body, method="POST",
            headers={"Authorization": f'MediaBrowser Token="{JF_KEY}"',
                     "Content-Type": "application/json"})
        with OPENER.open(req, timeout=20) as resp:
            resp.read()
    except Exception as exc:           # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return {"ok": True}


def jf_force_identify(item_id, kind, title, year, want_tmdb, wait=12.0, alt=""):
    """把 Jellyfin 的一个条目「认」成指定 tmdb id，并回读核对。

    先按片名+年份搜一遍（Jellyfin 的识别通道），挑 ProviderIds.Tmdb 等于目标
    的那一条套上去；搜不到就退到「重刮一次」。两种都失败时如实返回，不假装成功。

    ★ 搜索要**重试**：实测偶发返回空列表（Jellyfin 那边的 TMDB 请求抖一下），
      而空列表会被当成「它没有这个 id」，把条目留在错误状态还说成功了。
      中文名搜不到时再拿原名试一次（有些条目在 TMDB 里只有原名能命中）。
    """
    want = str(want_tmdb or "")
    if not JF_KEY or not item_id or not want:
        return {"ok": False, "error": "参数不全"}
    hit = None
    for attempt in range(3):
        for q in ([title] + ([alt] if alt and alt != title else [])):
            for r in jf_remote_search(kind, q, year, item_id):
                if str(((r or {}).get("ProviderIds") or {}).get("Tmdb") or "") == want:
                    hit = r
                    break
            if hit:
                break
        if hit:
            break
        time.sleep(1.0)
    applied = False
    if hit:
        applied = jf_apply_identify(item_id, hit).get("ok", False)
    if not applied:
        # 兜底：让 Jellyfin 重刮这一条（nfo 里若写了 id，某些版本会重读）
        jf_refresh_item(item_id)
    deadline = time.time() + max(0.0, wait)
    cur = ""
    while True:
        for it in jf_items(force=True):
            if str(it.get("Id") or "") == str(item_id):
                cur = str((it.get("ProviderIds") or {}).get("Tmdb") or "")
                break
        if cur == want:
            return {"ok": True, "synced": True, "tmdb_id": cur,
                    "action": "identify" if applied else "refresh",
                    "name": (hit or {}).get("Name") or ""}
        if time.time() >= deadline:
            break
        time.sleep(0.8)
    return {"ok": True, "synced": False, "tmdb_id": cur, "pending": True,
            "action": "identify" if applied else "refresh",
            "note": "" if applied else "Jellyfin 的识别搜索里没有这个 id"}


def jf_refresh_item(item_id, want_tmdb="", wait=15.0):
    """只重刮这一个条目（jf_force_identify 的兜底手段）。

    ★ 实测：**对已经存在的条目，改 nfo + FullRefresh 不会改 ProviderIds**
      （把 movie.nfo 的 tmdbid 从 1089654 改成 940721，刷新后仍是 1089654）。
      所以真正能让 Jellyfin 改口的是识别通道（jf_apply_identify），不是这个。
      留着它是因为「条目识别对了、只是简介/海报没刮到」时它有用。
    `replaceAllMetadata=false` 是硬约束：传 true 会冲掉用户在 Jellyfin 里手工
    改过的字段。
    """
    if not JF_KEY or not item_id:
        return {"ok": False, "error": "未配置 Jellyfin"}
    q = ("/Items/%s/Refresh?metadataRefreshMode=FullRefresh"
         "&imageRefreshMode=Default&replaceAllMetadata=false&replaceAllImages=false")
    try:
        req = urllib.request.Request(
            JF_URL + (q % item_id), data=b"", method="POST",
            headers={"Authorization": f'MediaBrowser Token="{JF_KEY}"'})
        with OPENER.open(req, timeout=15) as resp:
            resp.read()
    except Exception as exc:           # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if not want_tmdb:
        return {"ok": True, "triggered": True}
    deadline = time.time() + max(0.0, wait)
    cur = ""
    while time.time() < deadline:
        time.sleep(0.8)
        for it in jf_items(force=True):
            if str(it.get("Id") or "") == str(item_id):
                cur = str((it.get("ProviderIds") or {}).get("Tmdb") or "")
                break
        if cur == str(want_tmdb):
            return {"ok": True, "triggered": True, "tmdb_id": cur}
    return {"ok": True, "triggered": True, "tmdb_id": cur, "pending": True}


def _jf_sync_lost(exc):
    """Jellyfin 连不上时的统一答复（第 76 轮）。

    以前这里不接异常：`jf_locate` 抛 `OSError/WinError` 会一路穿出 `jf_sync_meta`。
    后果分两种，都不好看：
      · 走 `/api/reidentify`、`/api/library/match` 的同步路径时，**目录已经改好、
        nfo 已经重写**，然后整个请求 500 —— 用户看到「失败」，其实文件都动过了；
      · 走异步路径时，前端拿到的是裸 `error`，话术里带 `WinError 10061`。

    所以统一成一句话：说清「连不上」「这次没核对成」，以及最要紧的
    「文件/目录已经改好了，恢复后点一次同步即可」—— 免得用户以为白干了再点一遍识别。
    """
    # ★ 话术要人话：把常见的连接类异常翻成一句原因，其余只留类型名 ——
    #   原来的 `OSError: [WinError 10061] Connection refused` 摆在界面上，用户
    #   既看不懂也不知道该干什么（第 76 轮实测）。
    raw = f"{type(exc).__name__}: {exc}"
    low = raw.lower()
    if "401" in low or "unauthor" in low:
        why = "拒绝了这次请求（API key 不对？）"
    elif "refused" in low or "10061" in low or "10054" in low or "10053" in low:
        why = "端口上没人应答（连接被拒绝）"
    elif "timeout" in low or "timed out" in low:
        why = "没有响应（超时）"
    elif "name or service" in low or "getaddrinfo" in low or "urlopen" in low:
        why = "解析不到这个地址"
    else:
        why = f"出错（{type(exc).__name__}）"
    short = why
    return {"ok": False, "found": None, "synced": False,
            "error": "连不上 Jellyfin（%s）。这次没核对成 —— 目录与 nfo 已经改好了，"
                     "等 Jellyfin 恢复后点一次「同步 Jellyfin」就行" % short}


def jf_sync_meta(target, meta=None, wait=15.0):
    """把 finder 认下的这部片「推」给 Jellyfin，并回来核对它有没有跟上。

    调用时机：重新识别 / 手动识别成功之后（那时目录名已改、nfo 已重写、全库刷新
    也已排上）。返回给前端的 `synced` 就是「两处识别一致吗」的答案：

      found=False        Jellyfin 里还没扫到这一条（刚改名，扫描还没跑完）
      found=True, synced=True   两边 tmdb id 一致
      found=True, synced=False  条目在但 id 不同 —— 已经走识别通道纠正过，仍没跟上

    识别失败（meta 空）时只做「现状回报」，绝不去动 Jellyfin 的条目。
    """
    want = str((meta or {}).get("tmdb_id") or "")
    kind = str((meta or {}).get("kind") or "")
    if not JF_KEY:
        return {"ok": False, "error": "未配置 Jellyfin"}
    if not want:
        # 认不出片（没有 tmdb_id）时没有任何「应该是什么」可比，只回报现状。
        # 这里绝不能等满 15 秒 —— 未识别条目每轮都可能被点一次。
        try:
            it = jf_locate(target, kind)
        except Exception as exc:       # noqa: BLE001 —— 见下方 _jf_sync_lost
            return _jf_sync_lost(exc)
        return {"ok": True, "found": bool(it), "synced": False, "wanted": "",
                "item_id": (it or {}).get("Id") if it else None,
                "name": (it or {}).get("Name") or "",
                "tmdb_id": str(((it or {}).get("ProviderIds") or {}).get("Tmdb") or ""),
                "action": "none"}
    title = str((meta or {}).get("title") or "")
    year = str((meta or {}).get("year") or "")
    deadline = time.time() + max(0.0, wait)
    it, acted, cur = None, "", ""
    while True:
        try:
            it = jf_locate(target, kind)
        except Exception as exc:       # noqa: BLE001
            return _jf_sync_lost(exc)
        if it:
            cur = str((it.get("ProviderIds") or {}).get("Tmdb") or "")
            if cur == want:
                return {"ok": True, "found": True, "synced": True,
                        "item_id": it.get("Id"), "name": it.get("Name") or "",
                        "tmdb_id": cur, "wanted": want, "action": acted or "none"}
            if not acted:
                # 条目在、id 不对 → 走 Jellyfin 的识别通道把它纠正过来
                try:
                    r = jf_force_identify(it.get("Id"), kind, title, year, want,
                                          wait=min(12.0, max(0.0, deadline - time.time())),
                                          alt=str((meta or {}).get("original") or ""))
                except Exception as exc:       # noqa: BLE001
                    return _jf_sync_lost(exc)
                acted = str(r.get("action") or "identify")
                cur = str(r.get("tmdb_id") or "")
                if cur == want:
                    return {"ok": True, "found": True, "synced": True,
                            "item_id": it.get("Id"), "name": it.get("Name") or "",
                            "tmdb_id": cur, "wanted": want, "action": acted}
        if time.time() >= deadline:
            break
        time.sleep(1.2)
    return {"ok": True, "found": bool(it), "synced": False, "pending": True,
            "item_id": (it or {}).get("Id") if it else None,
            "name": (it or {}).get("Name") or "",
            "tmdb_id": cur, "wanted": want, "action": acted or "none"}


# ---------------------------------------------------------------- 异步同步
# 为什么必须异步：jf_sync_meta 里的等待是**必要**的 —— 改名/换目录之后 Jellyfin
# 要几秒到几十秒才扫到新路径，我们必须等它出现才能比对 ProviderIds。但把它放在
# HTTP 请求线程里同步等，用户点一次「确认」就得干站十几秒。实测（2026-11-09）：
#   · 条目已经一致        → 2.07s
#   · 条目还没被扫到      → 15.44s（固定等满 wait）
#   · 扫到了但 id 不对    → 15s + 走识别通道 12s ≈ 27s
# 而「刚改完目录名」恰恰是最典型的场景，也就是永远命中 15 秒那条慢路径。
# 所以：请求线程只做本地入库（几百毫秒），起个线程去等 Jellyfin，前端轮询状态。
_JF_SYNC = {}               # target → {"state": running|done, "ts": 开始时间, "result": …}
_JF_SYNC_TTL = 600.0        # 结果留 10 分钟，够前端一轮轮询
_jf_sync_guard = threading.Lock()


def _jf_sync_gc():
    """顺手清掉过期结果（调用方持 _jf_sync_guard）。"""
    now = time.time()
    for k, v in list(_JF_SYNC.items()):
        if now - (v.get("ts") or 0) > _JF_SYNC_TTL:
            _JF_SYNC.pop(k, None)


def jf_sync_meta_async(target, meta=None, wait=15.0):
    """后台跑一次 jf_sync_meta 并立刻返回，前端用 jf_sync_status 取结果。

    同一个 target 已经在跑时不重复起线程 —— 用户连点两下「同步 Jellyfin」
    不该产生两条并行任务（它们会同时往 Jellyfin 发识别请求）。
    """
    if not JF_KEY:
        return {"ok": False, "error": "未配置 Jellyfin"}
    with _jf_sync_guard:
        _jf_sync_gc()
        cur = _JF_SYNC.get(target)
        if cur and cur.get("state") == "running":
            return {"ok": True, "pending": True, "async": True, "busy": True}
        _JF_SYNC[target] = {"state": "running", "ts": time.time(), "result": None}

    def run():
        try:
            res = jf_sync_meta(target, meta or {}, wait=wait)
        except Exception as exc:       # noqa: BLE001 —— 后台线程绝不能把异常抛给主循环
            res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        with _jf_sync_guard:
            _JF_SYNC[target] = {"state": "done", "ts": time.time(), "result": res}

    threading.Thread(target=run, daemon=True, name="jf-sync").start()
    return {"ok": True, "pending": True, "async": True}


def jf_sync_status(target):
    """查一次后台同步的进度。idle = 没跑过（或结果已过期被清）。"""
    with _jf_sync_guard:
        cur = _JF_SYNC.get(target)
        if not cur:
            return {"ok": True, "state": "idle"}
        if cur.get("state") == "running":
            return {"ok": True, "state": "running",
                    "waited": round(time.time() - (cur.get("ts") or 0), 1)}
        return {"ok": True, "state": "done", "result": cur.get("result") or {}}


def _ep_hint(name):
    """从文件名里猜集数，仅用于前端展示「这条大概是第几集」。"""
    stem = os.path.splitext(os.path.basename(name))[0]
    m = RE_EP_HINT.search(stem)
    if m:
        for g in (m.group(2), m.group(3), m.group(4), m.group(5)):
            if g:
                return int(g)
    m = RE_TAIL_NUM.search(stem)
    if m:
        n = int(m.group(1))
        if 0 < n < 1000:
            return n
    return None


_NFO_CACHE = {}          # nfo 路径 → (mtime, meta|None)
_RE_NFO_TMDB = re.compile(r"<tmdbid>\s*(\d+)\s*</tmdbid>", re.I)


def _nfo_tag(txt, name):
    m = re.search(r"<%s>\s*(.*?)\s*</%s>" % (name, name), txt, re.I | re.S)
    return m.group(1).strip() if m else ""


def meta_from_nfo(target):
    """从媒体库里的 nfo 反查元数据（找不到返回 None）。

    我们自己在入库时写 nfo（`_write_nfo`），Jellyfin 也会写。它比「重新识别一遍」
    划算得多：不用网络、不会因为 TMDB 抖动改片名，而这正是入库页分组与海报需要的
    那三个字段。向上最多找两层目录：`Season 01/x.mkv` 的 nfo 在剧名根，
    `剧名 (2024)/x.mkv` 的就在同一层。
    """
    if not target:
        return None
    d = os.path.dirname(target)
    for _ in range(3):
        if not d or d.rstrip("/") in ("", "/"):
            break
        for name, kind in (("tvshow.nfo", "tv"), ("movie.nfo", "movie")):
            p = os.path.join(d, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            hit = _NFO_CACHE.get(p)
            if hit and hit[0] == st.st_mtime:
                return hit[1]
            meta = None
            try:
                with open(p, encoding="utf-8", errors="replace") as fh:
                    txt = fh.read(8192)
                m = _RE_NFO_TMDB.search(txt)
                if m:
                    meta = {"title": _nfo_tag(txt, "title"),
                            "year": _nfo_tag(txt, "year"),
                            "tmdb_id": m.group(1), "kind": kind}
            except OSError:
                meta = None
            _NFO_CACHE[p] = (st.st_mtime, meta)
            if meta:
                return meta
        d = os.path.dirname(d)
    return None


def _enrich(rec):
    """为前端补充展示字段：分集提示、媒体库路径。"""
    r = dict(rec)
    r.setdefault("category", DEFAULT_CAT)
    # 老记录兼容：以前用 kind=movie/tv
    if "kind" in r and r["category"] == DEFAULT_CAT:
        r["category"] = {"movie": "movies", "tv": "tv"}.get(r.get("kind"), DEFAULT_CAT)
    # 「移动」弹窗的预填值：主文件相对库根的目录与文件名。
    # 不让前端自己切路径——库根可能被 env 改过（MOVIE_DIR/TV_DIR/ADULT_DIR），
    # 只有这里知道真实值。库根按「最长前缀匹配」找，比查 kind 更可靠
    # （老记录有 kind=movie 这种写法，也有 kind 与 target 曾经不一致的情况）。
    # ★ 2026-11-21（第 78 轮）：`target` / `dest` / `meta` 可能是脏值（早期版本写进过
    #   数字、字符串形式的 meta）。下游全都当它们是字符串/对象用，这里统一规整 ——
    #   否则 `library_payload()` 会抛 `AttributeError: 'int' object has no attribute
    #   'startswith'`，整个入库页空白。
    if not isinstance(r.get("target"), str):
        r["target"] = ""
    if not isinstance(r.get("dest"), str):
        r["dest"] = ""
    if not isinstance(r.get("meta"), dict):
        r["meta"] = {}
    if not isinstance(r.get("src"), str):
        r["src"] = ""
    if not isinstance(r.get("category"), str):
        r["category"] = DEFAULT_CAT
    tgt = r.get("target") or ""
    root = ""
    root_kind = ""
    for _k, _d in KIND_DIRS.items():
        for _dr in kind_dirs(_k):
            if tgt.startswith(_dr.rstrip("/") + "/") and len(_dr) > len(root):
                root, root_kind = _dr, _k
    # 分组用的类型：以 target **实际落在哪个库根**为准。老记录可能没有 kind 字段
    # （或 relocate 后没跟上），信 kind 会把 media/tv/ 里的文件分到「其他」。
    r["root_kind"] = root_kind or r.get("kind") or "other"
    # 落点盘位：按 target 反推（多盘时前端要显示 d1/d2）。d1 单盘时恒为 d1。
    r["disk"] = path_disk(tgt)["id"] if tgt else (path_disk(r.get("dest") or "")["id"])
    # 集号提示：成人区一律不算。番号（COSH-304、091416-256、260703）里的数字
    # 会被 _ep_hint 当成集号，显示成「第 1-2,7-8 集」——纯噪声，还占掉副行。
    eps = []
    if r["root_kind"] != "adult":
        for f in (r.get("files") or []):
            e = _ep_hint(f.get("from") or f.get("to") or "")
            if e:
                eps.append(e)
    if eps:
        r["episodes"] = sorted(set(eps))
    if tgt and root:
        relp = os.path.relpath(tgt, root)
    else:
        relp = os.path.basename(tgt) if tgt else ""
    r["rel_dir"] = os.path.dirname(relp).replace(os.sep, "/")
    r["rel_name"] = os.path.basename(relp)
    r["file_count"] = len([f for f in (r.get("files") or []) if f.get("to")]) or (1 if tgt else 0)
    # 老记录可能没有 meta（入库时 TMDB 不可达，或记录是手工迁移来的）：媒体库里的
    # tvshow.nfo / movie.nfo 里写着 tmdbid，就近读回来兜底 —— 入库页的分组和海报
    # 全靠它，否则同一部剧会按「入库记录」裂成两张卡（Jellyfin 里却是一部）。
    if not r.get("meta"):
        _mk = meta_from_nfo(tgt)
        if _mk:
            r["meta"] = _mk
    # 记录根目录 = 这条记录所有文件相对库根的**公共目录前缀**。
    # 前端按媒体目录分组要用它，而不是主文件所在目录：整季包/合集的主文件常躺在
    # CHS/、BDMV/STREAM/ 这类子目录里，用 dirname(target) 分组会凭空多出一层
    # 「CHS」节点，看起来像另一个分类；用公共前缀则整条记录只归到它真正的根目录。
    dirs = []
    if tgt and root:
        for f in (r.get("files") or []):
            to = f.get("to") or ""
            if to and to.startswith(root.rstrip("/") + "/"):
                dirs.append(os.path.dirname(os.path.relpath(to, root)).replace(os.sep, "/"))
    if dirs:
        try:
            common = os.path.commonpath(dirs) if len(dirs) > 1 else dirs[0]
        except ValueError:      # 跨盘符等异常，退回主文件目录
            common = r["rel_dir"]
        r["root_rel"] = common.replace(os.sep, "/")
    else:
        r["root_rel"] = r["rel_dir"]
    return r


def _org_items():
    """organized 的 (key, rec) 快照 —— **跨线程遍历一律走这里**。

    读的是 `_SNAP`（写操作收尾时换上的浅拷贝），**不加 `_lock`**：
    写操作可能在锁内读盘好几秒，读接口不能陪着等（实测 1~3 秒）。
    scan_once 往 `_state["organized"]` 增删 key 时也不会影响正在遍历的这份副本，
    所以同样不会撞 `RuntimeError: dictionary changed size during iteration`。
    """
    return list(_SNAP["organized"].items())


def _org_recs():
    """organized 里所有 dict 记录的快照（读快照，见 _org_items）。"""
    return [r for r in _SNAP["organized"].values() if isinstance(r, dict)]


def snapshot(limit=500, slim=True):
    """入库记录 + 待入库数。

    ★ limit 以前默认 20，结果「入库记录」面板只显示最近 20 条：一条剧集攒到
      14 集、再加别的片，最旧的几集就被挤出面板（看着像「丢了集数」，其实是
      被截断）。默认放大到 500，接口仍可用 ?limit= 调。

    ★ slim：去掉每条记录的 `files` 数组。50 条记录带 files 是 365KB，而列表页只
      用 root_rel / episodes / target / file_count —— files 一个字段都没读。这个
      接口每 10 秒被轮询一次，白传的字节全是要抢的浏览器连接。要给完整文件清单
      的调用方（将来若有）传 slim=False。
    """
    rows = _org_recs()
    rows.sort(key=lambda r: r.get("ts") or 0, reverse=True)
    ok = [r for r in rows if r.get("ok")]
    pending = 0
    try:
        reg = set(cats())
        roots = _root_cats()
        roots_low = {r.lower() for r in roots}
        for disk in DISKS:
            dl_root = disk_dl_root(disk["id"])
            for cat in list(cats()) + [""]:
                base = os.path.join(dl_root, *cat.split("/")) if cat else dl_root
                if not os.path.isdir(base):
                    continue
                for name in os.listdir(base):
                    # 隐藏/内部目录与文件（如 .seed / .seed_vault / .trash / .DS_Store）绝不算待整理
                    if name.startswith("."):
                        continue
                    if cat and f"{cat}/{name}" in reg:
                        continue           # 子分类目录，不是条目
                    if not cat and (name in roots or name.lower() in roots_low):
                        continue
                    if name in _SNAP["ignored"]:
                        continue
                    p = os.path.join(base, name)
                    if p in _SNAP["organized"]:
                        continue
                    if os.path.isdir(p):
                        if cat and _maybe_new_category(cat, name):
                            continue
                        if _real_files(p):
                            pending += 1
                    else:
                        # 散装文件只有本身是媒体文件才会被入库器整理，非媒体文件不计入待整理
                        if not _is_junk(p) and _media_file_name(name):
                            pending += 1
    except OSError:
        pass
    recent = [_enrich(r) for r in rows[:limit]]
    if slim:
        # 浅拷贝丢掉 files：_enrich 是原地改记录，直接 pop 会污染内存里的正式状态。
        recent = [{k: v for k, v in r.items() if k != "files"} for r in recent]
    # shown/records 让前端能判断「是否被截断」：total 是成功入库条数，
    # records 是全部记录（含失败），口径不同不能混着当「还有多少条」用。
    return {"total": len(ok), "pending": pending, "recent": recent,
            "shown": len(recent), "records": len(rows), "limit": limit}


def organized_names():
    """返回已入库条目的 src 名集合，供 jobs 接口判断下载任务是否已入库。"""
    return {r.get("src") for r in _org_recs()}


def organized_hashes():
    """已入库条目的种子 hash 集合，/api/jobs 按 hash 过滤用。

    比名字比对可靠：种子在 qB 里被改名/移动后，名字对不上但 hash 永远对得上。
    """
    return {r.get("hash") for r in _org_recs() if r.get("hash")}


# ------------------------------------------------------ 对账「就这样」忽略名单
# 用户在「三边对账」里对一个种子点过「就这样」之后，就不该每天再拿它来烦人。
# 只按**种子 hash** 记。条目带一个到期时间 `until`（0 = 永久）：
#   · 默认点一次忽略 30 天 —— 盘上的事会变（换盘、重新下、站方恢复），
#     永久忽略等于把这条线索永久掐掉，30 天后自己回来再看一眼更稳妥；
#   · 用户明确点「永久」才写 0（真不想再看到）；
#   · 到期条目在读取时就被滤掉，不用等谁去清理文件。
# 想立刻让它回来，点「恢复」把这一条删掉即可（`recon_ignore_drop`）。
RECON_IGNORE_FILE = os.path.join(STATE_DIR, "reconcile_ignore.json")
_recon_ign = {"map": None}
# ★ 两份忽略名单共用一把锁：写盘是「改内存 → 写 tmp → os.replace」，
#   两个请求同时点（浏览器连点、手机与电脑同时开）会撞在 replace 上
#   （WinError 32），而且改名失败时老代码照样回「已记下」—— 用户看着成功、
#   下次刷新它又冒出来。所以改成：锁内完成「读-改-写」，写失败如实返回 False。
_IGN_LOCK = threading.RLock()


def _recon_ign_load():
    if _recon_ign["map"] is None:
        data = {}
        try:
            with open(RECON_IGNORE_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            data = {}
        except Exception as exc:  # noqa: BLE001  坏文件当空名单，不阻断
            print(f"[organizer] 忽略名单读不出来（{exc}），按空处理")
            data = {}
        if not isinstance(data, dict):
            data = {}
        _recon_ign["map"] = {str(k): v for k, v in data.items()
                             if isinstance(v, dict)}
    return _recon_ign["map"]


def _recon_ign_save():
    """写盘，成功 True。调用方必须已经在 `_IGN_LOCK` 里。"""
    data = _recon_ign_load()
    tmp = RECON_IGNORE_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=1))
        os.replace(tmp, RECON_IGNORE_FILE)
        return True
    except OSError as exc:
        print(f"[organizer] 忽略名单写不进去（{exc}）")
        return False


def _ign_live(v, now=None):
    """这一条还在不在有效期内（老数据没有 until 字段 = 永久，照旧算在内）。"""
    until = float((v or {}).get("until") or 0)
    return until <= 0 or until > (now if now is not None else time.time())


def recon_ignored():
    """{hash: {ts, name, until}} —— 用户点过「就这样」且还没到期的种子。"""
    now = time.time()
    return {k: v for k, v in _recon_ign_load().items() if _ign_live(v, now)}


IGNORE_DEFAULT_DAYS = 30


def recon_ignore_add(hash_, name="", days=IGNORE_DEFAULT_DAYS):
    """记一条忽略。days=0 表示永久，其余按天算到期时间。"""
    h = (hash_ or "").strip().lower()
    if len(h) != 40:
        return False
    try:
        d = float(days or 0)
    except (TypeError, ValueError):
        d = IGNORE_DEFAULT_DAYS
    now = time.time()
    until = now + d * 86400.0 if d > 0 else 0.0
    with _IGN_LOCK:
        _recon_ign_load()[h] = {"ts": now, "name": str(name or ""),
                                "until": until}
        if _recon_ign_save():
            return True
        _recon_ign_load().pop(h, None)   # 写不进去就把内存也退回去，别两边不一致
        return False


def recon_ignore_drop(hash_):
    h = (hash_ or "").strip().lower()
    with _IGN_LOCK:
        old = _recon_ign_load().pop(h, None)
        if old is None:
            return False
        if _recon_ign_save():
            return True
        _recon_ign_load()[h] = old
        return False


def organized_count():
    """记录总条数（不含「有没有种子 hash」这个条件）。

    汇总条要给用户看「记录 N 条」，那是入库台账的总数；`organized_hash_map()`
    只数「带种子的记录」，用它会把 56 条显示成 15 条。
    """
    return len(_org_items())


def organized_hash_map():
    """hash → 记录 src。/api/jobs 给它留下的「补集任务」挂一个入口，
    前端点「⧉ 集」就能直接打开这条记录的集管理面板。

    键统一小写：qB 有时回大写 hash，记录里存的可能也是大写，两边必须归一化后
    才能对上（对不上就会把正在补集的种子当成外部任务，或者反过来漏掉）。
    """
    out = {}
    for r in _org_recs():
        h = (r.get("hash") or "").lower()
        if h and r.get("src"):
            out.setdefault(h, r["src"])
    return out


def hidden_names():
    """不该出现在「下载进度」里的条目名：已入库的 + 历史 ignored 名单。

    ignored 是早期「仅删记录」功能留下的历史名单（现删除已统一为三处全清，
    不再新增写入），保留它只为兼容 organized.json 里的旧数据，防止那些
    早已「只删记录」的文件被重新扫回来。
    """
    out = {r.get("src") for r in _org_recs() if r.get("src")}
    out |= set(_SNAP["ignored"])
    return out


def get_entry(src):
    """按 src 名（或 downloads 下的绝对路径）取入库记录 dict；找不到返回 None。"""
    key = find_key(src)
    return _SNAP["organized"].get(key) if key else None


def find_keys_by_hash(hashes):
    """按 qB hash 反查入库记录（返回 [{hash, src, key}]）。

    下载任务页只拿得到 hash（它面对的是 qB 种子，不是入库条目），而「三项删除」
    要先知道这条种子落在了哪几条入库记录上，才能连媒体库硬链接和记录一起清。
    ★ 一个种子可能对应多条记录（合集包按文件夹分组），所以返回列表、不取首个。
    """
    want = {str(h).strip().lower() for h in (hashes or []) if str(h).strip()}
    if not want:
        return []
    out = []
    # 读快照：删除入口不能因为后台正在扫描/识别就排队几秒
    for key, rec in _SNAP["organized"].items():
        if not isinstance(rec, dict):
            continue
        if str(rec.get("hash") or "").strip().lower() in want:
            out.append({"hash": str(rec.get("hash")).strip().lower(),
                        "src": rec.get("src") or os.path.basename(key or ""),
                        "key": key})
    return out


def _dl_roots():
    """所有盘的 downloads 根（realpath）。`_is_entry_path` 的安全边界按它划。"""
    out = []
    for d in DISKS:
        try:
            # ★ 传 id，不是 dict：`disk_dl_root()` 走 `disk_by_id()`，
            #   传 dict 会匹配不上、静默回落到 d1 —— 这条 bug 只在多盘测试里
            #   才暴露（单盘时「回落」恰好是对的答案）。
            out.append(os.path.realpath(disk_dl_root(d.get("id") or "d1")))
        except OSError:
            continue
    if not out:
        try:
            out = [os.path.realpath(DL_DIR)]
        except OSError:
            out = []
    return out


def _is_entry_path(path):
    """path 是否真的是 `downloads/` 下的**一个条目**（而不是分类目录、更不是别的地方）。

    ★ 这是删除路径的最后一道闸。前端传来的是「条目名」，但 `find_key` 也接受
      绝对路径，而 `delete_entries` 拿到 key 之后会无条件 `shutil.rmtree(key)`：
      只要有人传 `/data/media`（或 `../../`），整个媒体库连同所有硬链接就会被
      一次清空，随后 `_detect_stale` 把它们判成 gone，再连锁删掉全部种子。
      `/api/delete` 无鉴权、也不校验 Origin，一个跨站表单就能触发。

    判定：realpath 必须落在 DL_DIR 之内、**不能等于 DL_DIR**、也不能等于任何一个
    分类目录（`downloads/tv`、`downloads/adult` 这种），且父目录必须是分类目录
    （或 DL_DIR 本身 = 未分类条目）。分类目录的集合 = 已注册分类 + 记录里出现过
    的父目录，这样 `downloads/tv/国漫` 这种二级分类也能被正确识别成「容器」。
    """
    if not path:
        return False
    try:
        real = os.path.realpath(path)
    except OSError:
        return False
    # ★ 多盘（2026-11-20 长期测试第十一轮）：这里原来只认 `DL_DIR`（d1 的
    #   downloads），于是**第二块盘上的条目**永远过不了这道闸 ——
    #   `find_key(绝对路径)` 返回 ""，`/api/relocate`、`/api/delete`、
    #   集管理全部报「未找到该条目的入库记录」。安全边界不该按「第几块盘」划，
    #   而该按「是不是某块盘的 downloads 下的一个条目」划。
    roots = _dl_roots()
    root = ""
    for r in roots:
        if real == r or real.startswith(r + os.sep):
            root = r
            break
    if not root or real == root:
        return False
    # 读快照而不是 _lock：这个函数在删除/集管理的入口上，写操作正忙时
    # 不能把用户的操作一起卡住（_SNAP 是写操作收尾时换上的副本）。
    dirs = {root}
    for c in cats():
        try:
            dirs.add(os.path.realpath(os.path.join(root, c)))
        except OSError:
            pass
    for k in list(_SNAP["organized"]):
        if isinstance(k, str) and k:
            try:
                dirs.add(os.path.realpath(os.path.dirname(k)))
            except OSError:
                pass
    if real in dirs:
        return False
    return os.path.dirname(real) in dirs


def _same_key(snap, path):
    """在台账快照里找「同一个路径」的规范写法（分隔符/大小写不敏感）。

    只按字符串精确匹配会在 Windows 上漏：分类名带 `/` 时拼出来的路径是混合分隔符，
    而记录里的 key 是规范形式；NTFS 还不区分大小写。
    """
    want = os.path.normcase(os.path.normpath(path))
    if path in snap:
        return path
    for k in snap:
        if isinstance(k, str) and os.path.normcase(os.path.normpath(k)) == want:
            return k
    return ""


def find_key(src):
    """把前端传来的条目名解析成 organized 里的 key（绝对路径）；找不到返回 ""。

    前端传的是条目名（不含分类），要在各分类目录下找到真正的位置。
    磁盘上已不存在、但记录还在的「幽灵条目」也要能定位（否则永远删不掉）。

    ★ 只认 downloads 下的**条目**：绝对路径 / `../` 这类输入一律当非法
      （返回 ""），否则调用方（尤其是 delete_entries 的 rmtree）会被
      一个请求打掉整个媒体库。详见 `_is_entry_path`。
    """
    if not src:
        return ""
    snap = _SNAP["organized"]
    if os.path.isabs(src):
        if not _is_entry_path(src):
            return ""                 # 媒体库根 / 分类目录 / 穿越 → 一律拒绝
        if src in snap or os.path.exists(src):
            return _same_key(snap, src) or src
        base = os.path.basename(src)
    else:
        base = src
        if "/" in src or "\\" in src or src in (".", ".."):
            return ""                 # 只接受单段条目名
        # ★ 2026-11-21（第四十六轮）：名字查找原来只看 DL_DIR（d1 的下载根），
        #   第二块盘上的条目（/data/d2/downloads/…）按名字永远找不到 —— 与
        #   第十一轮 `_is_entry_path` 那个 bug 同源。这里改成遍历**每块盘**的下载根。
        for root in _dl_roots():
            key = os.path.normpath(os.path.join(root, src))
            hit = _same_key(snap, key)
            if hit:
                return hit
            if os.path.exists(key):
                return key
        for c in cats():
            # ★ 2026-11-21（第四十六轮）：分类名本身带 `/`（tv/日番、adult/OnlyFans），
            #   Windows 上 os.path.join 会拼出 `…\\downloads\\tv/日番\\X` 这种混合分隔符，
            #   而记录里的 key 全是规范反斜杠 —— `key in snap` 永远 False，于是
            #   `find_key()` 返回一个**不在台账里**的路径，调用方 `_state.get(key)`
            #   拿到 None，报「未找到该条目的入库记录」。容器里 DL_DIR 是 POSIX 路径
            #   所以只在 Windows 上暴露（探针与回归都跑在 Windows 上）。
            for root in _dl_roots():
                cand = os.path.normpath(os.path.join(root, c, src))
                hit = _same_key(snap, cand)
                if hit:
                    return hit
                if os.path.exists(cand):
                    return cand
    # 兜底：记录里有、磁盘上已不在的条目，按 src 名反查 key
    for k, rec in _org_items():
        if isinstance(rec, dict) and rec.get("src") == base:
            return k
    return ""



def organize_entry(path, cat, infer_kind=False):
    """入库一条下载条目。

    ★ 2026-11-21（第三十六轮）：整条加 `_lock`。`relocate` 本来就整条持锁，
      扫描线程原来只在自己的小段里拿锁 —— 于是「算好目标 → 移库 → 再按旧目标
      建链接」能交错，库里同一份内容两条链接、记录指向旧库。
      用**同一把** RLock 把两边整条串起来，顺带避免两把锁的 ABBA 死锁
      （实测用独立锁会死锁：扫描线程持 state 锁等条目锁，移库线程持条目锁等
      state 锁）。锁内都是硬链接级别的操作，不涉及长耗时 IO。
    """
    with _lock:
        return _organize_entry_impl(path, cat, infer_kind=infer_kind)


def relocate(src, kind=None, cat=None, subdir=None, filename=None, preserve=False):
    """换库 / 换落点（整条持 `_lock`，与扫描互斥）。"""
    # 入参留痕：2026-11-26 那次「移动到 movies/movies/」排查时，日志里只有结果
    # 路径，看不出是前端传了哪一层 —— 出问题只能靠猜。三个参数都打出来。
    print(f"[organizer] relocate 入参 src={src!r} kind={kind!r} cat={cat!r} "
          f"subdir={subdir!r} filename={filename!r} preserve={bool(preserve)}",
          flush=True)
    _t_wait = time.time()
    with _lock:
        # 「移动」实测 110 秒那次，日志只有结果没有任何分段耗时，看不出是等锁
        # 还是自己在 I/O。这里把等锁时间单独打出来：>1 秒就说明被扫描挡住了。
        _waited = time.time() - _t_wait
        if _waited > 1.0:
            print(f"[organizer] relocate 等锁 {_waited:.1f}s（有扫描在跑），"
                  f"下面是真正的动作", flush=True)
        return _relocate_impl(src, kind=kind, cat=cat, subdir=subdir,
                              filename=filename, preserve=preserve)


def backfill_hashes():
    """启动时给历史记录补 hash（这些记录入库时还没有 hash 字段）。

    只打一次 qB；qB 不可用则跳过，删除时还有实时兜底，不影响正确性。
    """
    idx = _torrent_index(max_age=0)
    if not idx:
        return 0
    n = 0
    with _lock:
        for rec in _state["organized"].values():
            if isinstance(rec, dict) and not rec.get("hash"):
                h = idx.get(rec.get("src") or "")
                if h:
                    rec["hash"] = h
                    n += 1
        if n:
            _save_state()
    return n


def find_entry(src):
    """按 src（条目名）查找入库记录，返回其 target（媒体库路径）或 None。"""
    for rec in _org_recs():
        if rec.get("src") == src:
            return rec.get("target")
    return None


def _media_targets(rec):
    """记录对应的媒体库目标文件列表。"""
    t = [f.get("to") for f in (rec.get("files") or []) if f.get("to")]
    if not t and rec.get("target"):
        t = [rec["target"]]
    return t


def _src_alive(path):
    """下载源是否还在（目录里至少要有一个真实文件，空目录也算没了）。"""
    if not path:
        return False
    try:
        if os.path.isfile(path):
            return not _is_junk(path)
        if os.path.isdir(path):
            for e in os.scandir(path):
                if not _is_junk(e.name):
                    return True
            return False
    except OSError:
        return True         # 读不了就当还在，宁可不动手
    return False


# ---------------------------------------------------------------- 外部删除同步
# 用户可能在三个地方删东西，三处状态必须一致：
#   ① 找片助手「入库记录」    → /api/delete 主动删（一次清三处，立即生效）
#   ② Jellyfin / media 文件夹 → 媒体库目标文件消失（gone）
#   ③ qB / downloads 文件夹   → 下载源路径消失（orphan）
# ②③ 没法直接收到事件，只能靠轮询比对磁盘。这里只负责「发现」，真正的
# 删种子 / 删硬链接由 server.py 注入的回调完成（qB 逻辑不该塞进入库器）。
_stale = {}             # src -> {"kind": "gone"|"orphan", "hits": n}
STALE_CONFIRM = 2       # 连续命中几轮才动手

# 主循环心跳：每轮末尾更新。server 的兜底线程据此判断「organizer 是不是真的停了」，
# 而不是无脑再调一次 check_stale —— check_stale 的确认计数是**按调用次数**累加的，
# 两个线程各调一次会让「连续 STALE_CONFIRM 轮」在一瞬间就满足，把防抖动保护削掉。
_LOOP_BEAT = {"ts": 0.0}
# 主循环各阶段的最近一次失败（2026-11-20 长期测试第九轮）。
# ★ 原来的 `except Exception: pass` 是**完全静默**的：某一阶段每轮都抛，
#   循环照旧更新心跳、看门狗照旧认为它活着，于是「扫描不动了」这件事
#   在日志、在 /api/ping 里都看不到 —— 用户只会觉得「新下的片一直不进库」。
_STAGE_ERR = {}          # name -> {"msg": str, "ts": float, "n": int}
_STAGE_LOG = {}          # name -> 上次打印时间（同一原因 10 分钟一行）


def _stage_ok(name):
    """某一阶段这一轮跑成功了：把它之前的失败清掉（自愈要能被看到）。"""
    if name in _STAGE_ERR:
        was = _STAGE_ERR.pop(name, None)
        _STAGE_LOG.pop(name, None)
        if was:
            print(f"[organizer] {name} 恢复正常（之前连续失败 {was.get('n') or 1} 次）",
                  flush=True)


def _stage_fail(name, exc):
    """记下失败：首次立刻打印，之后同一阶段 10 分钟一行，避免刷屏。"""
    now = time.time()
    rec = _STAGE_ERR.get(name) or {"n": 0}
    rec["msg"] = "%s: %s" % (type(exc).__name__, exc)
    rec["ts"] = now
    rec["n"] = int(rec.get("n") or 0) + 1
    _STAGE_ERR[name] = rec
    last = float(_STAGE_LOG.get(name) or 0)
    if now - last >= 600 or rec["n"] == 1:
        _STAGE_LOG[name] = now
        print(f"[organizer] {name} 失败（连续 {rec['n']} 次）：{rec['msg']}", flush=True)


def loop_health():
    """主循环的健康快照，给 /api/ping 用（只读，不触发任何工作）。"""
    out = {"beat_age": loop_beat_age(), "stages": {}}
    for name, rec in list(_STAGE_ERR.items()):
        out["stages"][name] = {"error": rec["msg"], "age": round(max(0.0, time.time() - float(rec["ts"])), 1),
                               "fails": rec["n"]}
    out["save"] = save_health()
    out["ok"] = (not out["stages"]) and out["save"]["ok"]
    return out


def loop_beat_age():
    """主循环最近一次跑完距今多少秒。

    ★ 从来没跑过（刚启动、第一轮还在扫）返回 **None**，不要返回 inf：
      调用方会把「不知道」当成「肯定停了」而去补跑 check_stale，而
      check_stale 的确认计数是按调用次数累加的 —— 首轮扫描超过兜底间隔时
      正好凑出「两轮确认」，把防磁盘抖动的保护削掉。
    """
    ts = _LOOP_BEAT["ts"]
    if not ts:
        return None
    return max(0.0, time.time() - ts)

_purge_guard_log = {"at": 0.0}
STALE_GRACE = int(os.environ.get("STALE_GRACE", "180"))

# ---------------------------------------------------------------- 已删记录账本
# 「记录」是媒体库路径的唯一来源：记录一摘，那堆文件就再也没人认得出来（库里没记录）。
# 所以每次不可逆地摘记录之前，先整条写进一本 append-only 账本：
#   <STATE_DIR>/records_bye.jsonl   一行一条 {at, reason, key, src, hash, rec}
# 用途只有两个，都必须有人（或回收站还原）明确触发，绝不自动动手：
#   ① 回收站还原后按 src 把记录接回去（restore_records）；
#   ② 界面「接回记录」（adopt_record）：盘上文件又回来了、台账里没有。
BYE_FILE = os.path.join(STATE_DIR, "records_bye.jsonl")
BYE_KEEP_DAYS = max(1, int(os.environ.get("BYE_KEEP_DAYS") or "30"))
_BYE_LOCK = threading.Lock()


def bye_save(rec, key="", reason=""):
    """把一条入库记录写进「已删记录」账本（先落盘，再摘记录）。"""
    if not isinstance(rec, dict):
        return False
    row = {"at": round(time.time(), 3), "reason": str(reason or ""),
           "key": str(key or rec.get("key") or ""),
           "src": str(rec.get("src") or ""),
           "hash": str(rec.get("hash") or ""), "rec": rec}
    try:
        with _BYE_LOCK:
            os.makedirs(STATE_DIR, exist_ok=True)
            with open(BYE_FILE, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True
    except (OSError, TypeError, ValueError) as exc:
        print("[organizer] 记录没能存档（不影响这次删除，但还原后接不回来）：%s" % exc,
              flush=True)
        return False


def bye_rows(days=None):
    """读账本（默认只看最近 BYE_KEEP_DAYS 天，新的在后）。只读，不动盘。"""
    try:
        with open(BYE_FILE, encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return []
    cut = time.time() - float(BYE_KEEP_DAYS if days is None else days) * 86400.0
    out = []
    for ln in lines[-5000:]:
        ln = ln.strip()
        if not ln:
            continue
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(row, dict) or not isinstance(row.get("rec"), dict):
            continue
        try:
            at = float(row.get("at") or 0)
        except (TypeError, ValueError):
            continue
        if at < cut:
            continue
        out.append(row)
    return out


def bye_find(name="", hash_="", path=""):
    """按下载名 / 哈希 / 库内路径找一条「已删记录」（有多条时取最新那条）。"""
    want = os.path.basename(str(name or "").strip().rstrip("/\\"))
    h = str(hash_ or "").strip().lower()
    p = os.path.normpath(str(path or "")).rstrip("/\\") if path else ""
    hit = None
    for row in bye_rows():
        rec = row.get("rec") or {}
        if h and str(rec.get("hash") or "").lower() == h:
            hit = row
        elif want and os.path.basename(str(rec.get("src") or row.get("key") or "")) == want:
            hit = row
        elif p and os.path.normpath(str(row.get("key") or "")).rstrip("/\\") == p:
            hit = row
        elif p and any(os.path.normpath(str(f.get("to") or "")).rstrip("/\\") == p
                       for f in (rec.get("files") or [])):
            hit = row
    return hit


def bye_targets():
    """账本里出现过的库内路径：(文件路径集合, 所在目录集合)。给「找漏」标「可接回」。"""
    files, dirs = set(), set()
    for row in bye_rows():
        for f in ((row.get("rec") or {}).get("files") or []):
            to = str(f.get("to") or "")
            if not to:
                continue
            files.add(os.path.normpath(to))
            d = os.path.dirname(os.path.normpath(to))
            if d:
                dirs.add(d)
    return files, dirs


def adopt_record(path):
    """把「盘上有、台账里没有」的文件/目录，按已删记录账本接回台账。

    只做一件事：把记录放回 organized（已有同名记录就拒绝）。库内链接由调用方
    触发一次扫描来补，种子由调用方发 recheck。返回 {ok, key, src, hash, files}。
    """
    one = os.path.normpath(str(path or "")).rstrip("/\\")
    if not one:
        return {"ok": False, "error": "没给路径"}
    row = bye_find(path=one)
    if not row:
        pre = one + os.sep
        best, best_n = None, 0
        for r in bye_rows():
            n = sum(1 for f in ((r.get("rec") or {}).get("files") or [])
                    if str(f.get("to") or "")
                    and os.path.normpath(str(f["to"])).startswith(pre))
            if n > best_n:
                best, best_n = r, n
        row = best if best_n else None
    rec = (row or {}).get("rec") or {}
    if not isinstance(rec, dict) or not rec:
        return {"ok": False, "error": "账本里没有对得上的已删记录"}
    key = str(row.get("key") or rec.get("key") or rec.get("src") or "")
    if not key:
        return {"ok": False, "error": "这条记录没有可用的 key"}
    with _lock:
        if key in _state["organized"]:
            return {"ok": False, "error": "这条记录已经在台账里了"}
        rec = dict(rec)
        rec["ts"] = time.time()
        rec["adopted_at"] = time.time()
        _state["organized"][key] = rec
        _save_state()
    print("[organizer] 按已删记录账本接回「%s」（%d 个文件）"
          % (os.path.basename(key), len(rec.get("files") or [])), flush=True)
    return {"ok": True, "key": key, "src": rec.get("src") or "",
            "hash": rec.get("hash") or "", "files": len(rec.get("files") or [])}


def restore_records(paths):
    """回收站还原之后，按「已删记录」账本把记录接回来（不触发扫描）。"""
    got = []
    for p in paths or ():
        name = os.path.basename(str(p or "").rstrip("/\\"))
        if not name:
            continue
        row = bye_find(name=name) or bye_find(path=str(p or ""))
        rec = (row or {}).get("rec") or {}
        key = str((row or {}).get("key") or rec.get("key") or rec.get("src") or "")
        if not isinstance(rec, dict) or not rec or not key:
            continue
        with _lock:
            if key in _state["organized"]:
                continue
            rec2 = dict(rec)
            rec2["ts"] = time.time()
            rec2["restored_at"] = time.time()
            _state["organized"][key] = rec2
        got.append({"key": key, "src": rec2.get("src") or "",
                    "hash": rec2.get("hash") or ""})
    if got:
        _save_state()
        print("[organizer] 还原时按已删记录账本接回 %d 条记录（下一轮扫描补回库内链接）"
              % len(got), flush=True)
    return got
def _disk_alive(disk_id):
    """某块盘的 media 根是否可访问（挂载是否在线、能否列出条目）。

    ``os.path.exists`` 对「文件真没了」和「整个目录读不了」都返回 False，不分。
    这里判的是**挂载状态**，不是内容多少：只要盘的 media 目录还在且能列目录，
    就认为盘在线。USB 盘掉线/休眠时挂载点变空目录，`os.scandir` 返回空迭代，
    `any()` 为 False，于是判为「盘离线」——这是逐盘隔离的判据来源。
    """
    d = disk_by_id(disk_id)
    if not d:
        return True                      # 未知盘号，保守判在线，别误删
    try:
        root = os.path.join(d["root"], "media")
        # ★ 必须要求 media 里**至少有一个条目**：9p/USB 掉线时挂载点会变成空目录，
        #   而空目录骗过 `isdir`。这里宁可把「全新空库」也判成离线（那一轮什么都不做，
        #   安全方向），也不能把「盘掉了」判成在线 —— 后者会让所有 `to` 都 stat 不到、
        #   整库看起来都像「被用户删了」，然后去回收全部源文件（11-17 的教训）。
        return os.path.isdir(root) and any(True for _ in os.scandir(root))
    except OSError:
        return False


def _media_root_alive():
    """是否**至少有一块盘**的媒体库在线。

    多盘时整体判定放宽成「任一盘在线即可继续」：逐盘隔离（见 _detect_stale）
    会单独跳过离线盘上的记录，所以这里不需要「全盘在线」这么苛刻。
    单盘（现状）时行为与旧版完全一致：唯一那块盘掉线 → 返回 False → 整轮不删。
    """
    return any(_disk_alive(d["id"]) for d in DISKS)


def _guard_warn(msg):
    """熔断告警按 60 秒节流，免得 1 秒一轮的主循环把日志刷爆。"""
    now = time.time()
    if now - _purge_guard_log["at"] < 60:
        return
    _purge_guard_log["at"] = now
    print(f"[organizer] {msg}")


def purge_entries(srcs):
    """把已消失条目的记录从 organized 里移除（文件已不在，只清理状态）。"""
    removed = []
    with _lock:
        for path, rec in list(_state["organized"].items()):
            if isinstance(rec, dict) and rec.get("src") in srcs:
                bye_save(rec, key=path, reason="purge")
                _state["organized"].pop(path, None)
                removed.append(rec.get("src"))
    if removed:
        _save_state()
    return removed


# 媒体库 inode 索引（B40）：把「哪些库内路径是同一份数据（硬链接兄弟）」查一次缓存起来。
#
# ★ 为什么要缓存：`_twin_media_links` 原来是**每次删除**都整棵媒体库 walk 一遍 + 逐个
#   stat。库小的时候是「一秒」，现在 5722 个文件、9P 上 3.4ms/stat 就变成二三十秒，
#   而删除本来就在持 organizer 的锁。
#
# ★ 为什么敢缓存：它只用来「**多删**几条同 inode 的别名」，不是用来判断文件在不在。
#   缓存过期最多让我们漏摘一条别名（下一轮删除/回收还会再扫到），绝不会误删别人的文件。
def twin_index(force=False):
    """`{ino: [库内路径, …]}`；只收 ≥ `_TWIN_SCAN_MIN` 的文件。

    用 `os.scandir` + `entry.inode()`：目录项自带的 inode 优先，拿不到才补一次
    `stat`（9P 上这个差别很大）。整棵媒体库一次约几秒，缓 5 分钟。

    ★ 键只用 inode，不带 `st_dev`：Windows 上 `DirEntry.stat()` 的 `st_dev` 会返回
      0（实测），而 `os.stat()` 给的是卷序列号 —— 两个键永远对不上。改成只用 inode
      后，命中时再 stat 一下候选路径确认 dev/ino 真的相同（候选通常只有 1–3 条）。
    """
    now = time.time()
    if not force and _TWIN_CACHE["idx"] is not None \
            and now - _TWIN_CACHE["at"] < TWIN_INDEX_SEC:
        return _TWIN_CACHE["idx"]
    t0 = time.time()
    idx = {}
    for root in (os.path.join(d["root"], "media") for d in DISKS):
        if not os.path.isdir(root):
            continue
        stack = [root]
        while stack:
            d = stack.pop()
            try:
                with os.scandir(d) as it:
                    for e in it:
                        try:
                            if e.is_dir(follow_symlinks=False):
                                stack.append(e.path)
                                continue
                        except OSError:
                            continue
                        try:
                            ino = e.inode()
                        except OSError:
                            continue
                        # 小于阈值的（字幕/海报/图片）不进索引：它们孪生的概率低，
                        # 而数量最多，全收进来只会拖慢扫描。
                        try:
                            if e.stat(follow_symlinks=False).st_size < _TWIN_SCAN_MIN:
                                continue
                        except OSError:
                            continue
                        idx.setdefault(ino, []).append(e.path)
            except OSError:
                continue
    _TWIN_CACHE.update({"at": now, "idx": idx, "n": len(idx),
                        "secs": round(time.time() - t0, 2)})
    return idx


def twin_stats():
    """给 doctor / 接口看：索引有没有建、多少条目、上次建用了多久。"""
    return {"built": _TWIN_CACHE["idx"] is not None,
            "groups": _TWIN_CACHE["n"] or 0,
            "secs": _TWIN_CACHE["secs"] or 0.0,
            "age": round(time.time() - _TWIN_CACHE["at"], 1)
            if _TWIN_CACHE["at"] else None,
            "ttl": TWIN_INDEX_SEC}


_TWIN_SCAN_MIN = 50 * 1024 * 1024      # 小于这个的（字幕/海报）不必按 inode 扫


def _twin_media_links(paths):
    """找出媒体库里与 paths **同一 inode** 的其它路径（硬链接兄弟）。

    为什么需要：同一条入库记录常同时存在两条媒体库路径——
      · 整理前：``media/other/<原始下载名>``（成人区还有 ``adult/里番/...``）
      · 整理后：``media/movies/<中文名 (年份)>/``
    它们是同一个 inode（不额外占空间），但 ``delete_entries`` 只按记录里的
    ``files[].to`` 删，另一条会残留成 nlink=1 且无记录的孤儿：既没人引用，
    也没有任何同步能发现它（orphan/gone 同步全靠种子和记录驱动）。
    这就是「删了电影、空间不返还」的结构性原因。

    只 stat 不读内容；范围是每个盘 media 根下的全部文件（实测 700 个文件量级，
    一次删除多花约一秒）。同 inode 就是同一份数据，摘掉一条不影响另一条。
    """
    inos, seen = set(), set()
    for p in paths:
        ap = os.path.abspath(p)
        seen.add(ap)
        try:
            st = os.stat(p)
        except OSError:
            continue
        if st.st_size >= _TWIN_SCAN_MIN:
            inos.add((st.st_dev, st.st_ino))
    if not inos:
        return []
    idx = twin_index()
    out = []
    for key in inos:
        for fp in idx.get(key[1]) or []:
            ap = os.path.abspath(fp)
            if ap in seen:
                continue
            # 只用 inode 做键，命中后再确认 dev/ino 真的一样（跨卷同号会撞）
            try:
                st2 = os.stat(fp)
            except OSError:
                continue
            if (st2.st_dev, st2.st_ino) != key:
                continue
            out.append(fp)
            seen.add(ap)
    return out


def forget_record(src):
    """只把这个入库记录从台账里摘掉，**盘上一根汗毛都不动**。

    专给「有记录但没人用」（weak）用：记录删掉之后，那个文件会重新出现在
    「库里没记录」里，用户还能继续决定怎么处置 —— 而不是被记录绑着看不见。
    """
    key = str(src or "").strip()
    if not key:
        return False
    with _lock:
        rec = _state.get("organized", {}).get(key)
        if not rec:
            return False
        _state["organized"].pop(key, None)
        _save_state()
    print("[organizer] 只摘记录（不动盘）：%s" % key)
    try:
        notify_jellyfin(force=True)
    except Exception:  # noqa: BLE001
        pass
    return True


def lib_paths_of(paths, roots=None):
    """筛出「真的在媒体库里」的路径 —— 返回 `(库内路径, 被丢掉的条数)`。

    ★ 2026-11-27 实盘（B4b 交叉核对第一次跑起来就抓到的）：
      `Blades.of.the.Guardians…` 那条记录有 5 个 `files[]`，其中 2 条的 `to`
      根本不在媒体库里，而是**下载目录里的源文件**（`state=exists`，`from` 和
      `to` 是同一个 basename）。删除时它们会被当成「库内文件」去删 —— 而下载源
      本该由 qB 的 deleteFiles 处理；这里再删一次，等于绕开 qB 直接删源文件。
      账本那边只记了 3 条（`_write_entry` 的写法），两边一核对就露出来了。
    所以「库内文件」必须有明确定义：在 `all_media_roots()` 之下才算。
    """
    rs = roots if roots is not None else all_media_roots()
    rs = [os.path.normpath(r) for r in rs if r]
    keep, dropped = [], 0
    for p in (paths or []):
        if not p:
            continue
        np = os.path.normpath(str(p))
        hit = False
        for r in rs:
            if np == r or np.startswith(r + os.sep):
                hit = True
                break
        if hit:
            keep.append(p)
        else:
            dropped += 1
    return keep, dropped


def scrub_file_rows(dry_run=True):
    """清掉 `files[]` 里**不属于库内文件**的补登行（B39）。

    背景（B4b 交叉核对第一次跑真数据就暴露的）：`Blades.of.the.Guardians…` 那条记录
    有 5 条 `files[]`，其中 2 条 `state=exists` 的 `to` 指向**下载目录里的源文件**
    （`from` 与 `to` 同名）。这类行有几个坏处：

      · 删除时会被当「库内文件」再删一次（我们已经用 `lib_paths_of` 挡住了，
        但记录本身还是脏的）；
      · 账本明细按同口径过滤后少两条 → `ledger_diff` 的 `ledger_behind` 永远差一点；
      · 深层比对（文件条数）也会一直报不一致。

    判据很简单：`to` 不在 `all_media_roots()` 之下 = 不是库内文件。**只删记录行，
    绝不动盘上文件**（这些行本来就不代表库内链接）。

    返回 `{records, rows, sample, dry_run, keys}`。
    """
    roots = [os.path.normpath(r) for r in all_media_roots() if r]
    out = {"records": 0, "rows": 0, "sample": [], "dry_run": bool(dry_run), "keys": []}
    with _lock:
        for key, rec in list(_state["organized"].items()):
            if not isinstance(rec, dict):
                continue
            rows = rec.get("files") or []
            keep, drop = [], []
            for f in rows:
                if not isinstance(f, dict):
                    keep.append(f)
                    continue
                to = str(f.get("to") or "")
                if not to:
                    keep.append(f)
                    continue
                np = os.path.normpath(to)
                inside = any(np == r or np.startswith(r + os.sep) for r in roots)
                (keep if inside else drop).append(f)
            if not drop:
                continue
            out["records"] += 1
            out["rows"] += len(drop)
            if len(out["sample"]) < 5:
                out["sample"].append({"key": str(key)[:70],
                                      "rows": [os.path.basename(str(f.get("to")))[:50]
                                               for f in drop[:3]]})
            if dry_run:
                continue
            rec["files"] = keep
            out["keys"].append(key)
        if not dry_run and out["rows"]:
            _save_state()
            lib_drop()
    return out


def _guard_paths(paths, led_paths):
    """删除前用账本明细做一次**交叉核对**，并把结论带回给调用方。

    这一版（B4b 第二稿）只核对、**不改变删除范围**。第一稿曾试过「账本没记过的
    路径先不删」，测试当场暴露出后果：记录删了、文件留在盘上、账本又不认它 ——
    那个文件从此没有任何人知道（我们自己造了个孤儿）。而写入权威本来就是记录
    （2026-11-27 B4 决策），拿一个可能落后的镜像去否决权威，方向是反的。

    所以这里的定位是「多一双眼睛」：
    - `no_detail`   账本这条记录没明细（老行/没同步过）—— 常见，不是问题；
    - `agree`       两边一致 —— 说明这轮的删除范围可信；
    - `ledger_behind` 记录有、账本没有 —— 账本落后，**值得打印出来**（B28 那类
                     「sync 把落点改回去」的毛病就是从这种不一致里看出来的）；
    - `ledger_ahead`  账本有、记录没有 —— 记录被改小了，同样值得看一眼。
    """
    rec = [p for p in (paths or []) if p]
    if not rec:
        return rec, {"verdict": "empty"}
    if not led_paths:
        return rec, {"verdict": "no_detail"}
    led = {os.path.normpath(p) for p in led_paths if p}
    rec_n = {os.path.normpath(p) for p in rec}
    behind = rec_n - led
    ahead = led - rec_n
    if not behind and not ahead:
        return rec, {"verdict": "agree", "count": len(rec_n)}
    out = {"verdict": "ledger_behind" if behind and not ahead else
                      ("ledger_ahead" if ahead and not behind else "both_ways"),
           "record": len(rec_n), "ledger": len(led),
           "behind": len(behind), "ahead": len(ahead)}
    sample = sorted(behind or ahead)[:1]
    print("[shadow] 删除前交叉核对：%s（记录 %d / 账本 %d，例：%s）"
          % (out["verdict"], len(rec_n), len(led),
             os.path.basename(sample[0]) if sample else "-"))
    return rec, out


def delete_entries(srcs, drop_files=True, guard=None):
    """删除指定入库项，一律「种子 + 源文件 + 入库记录」全清。

    清媒体库硬链接 + 下载源残留 + 入库记录。
    （源文件的正式删除由 qB 的 deleteFiles=true 完成，这里只清 qB 没管到的
    残留，删不到是正常情况。）

    srcs 为 downloads 下的条目名（或绝对路径）列表。
    返回 {"deleted": [src...], "failed": [{"src":..., "error":...}],
          "partial": [src...]}。
    partial 是「记录和库内链接都清了、但下载区残留删不掉」的那几条 —— 它们同时出现
    在 failed 里（带原因），绝不出现在 deleted 里，否则又是一次假成功。

    guard（B4b）：`{条目绝对路径: [账本明细里的库内路径, …]}`。传了就用它做护栏 ——
    只可能少删、不可能多删（见 `_guard_paths`）。返回里多一个 `guard` 键说明每条用了
    哪个口径。
    """
    deleted, failed, partial = [], [], []
    guard_report = {}
    # ★ 多盘：必须覆盖**所有盘**的 kind 根 + 各盘 media 根，否则删掉某盘最后一条
    #   记录时，会顺着空目录上溯把 /data/dN/media/<kind> 整个删掉（2026-11-03 实测
    #   /data/d2/media/tv 消失，Jellyfin 的 /media/d2/tv 从此静默扫不到）。
    #   CAT_DIRS 只含 d1 的 6 个根，单盘时够用，多盘就是漏洞。
    cat_roots = structural_roots()
    with _lock:
        for src in srcs:
            key = find_key(src)
            # ★ 二次确认（defense in depth）：find_key 已经挡过，但这里直接
            #   shutil.rmtree，值得再问一遍 —— 一个 `/data/media` 就是整个库。
            if key and not _is_entry_path(key):
                failed.append({"src": src, "error": "非法条目路径，已拒绝删除"})
                continue
            rec = _state["organized"].get(key) if key else None
            # 删媒体库硬链接
            removed_paths = []
            if rec:
                # ★ state=conflict 的文件不是我们的：目标路径上原本是**别的
                #   条目**的文件，我们一个字节都没建。老版本的记录可能还残留
                #   这类条目，照删就是删别人的片子（再连带触发对方的种子清理）。
                removed_paths = [f.get("to") for f in (rec.get("files") or [])
                                 if f.get("to") and f.get("state") != "conflict"]
                if not removed_paths and rec.get("target"):
                    removed_paths = [rec["target"]]
                # ★ 库内文件才删：`to` 落在下载区（state=exists 的补登行）不算库内
                _lp, _jd = lib_paths_of(removed_paths)
                if _jd:
                    print("[shadow] 记录里有 %d 条 `to` 不在媒体库根下（不是库内文件，跳过）"
                          % _jd)
                    guard_report.setdefault(key, {})["not_library"] = _jd
                removed_paths = _lp
                # B4b：账本明细当护栏（只少删、不多删）
                if guard and removed_paths:
                    _kp, _gwhy = _guard_paths(
                        removed_paths, (guard or {}).get(os.path.normpath(key)))
                    if _gwhy:
                        guard_report[key] = _gwhy
                    removed_paths = _kp
            # ★ 媒体库文件删不掉时**不能**继续 pop 记录：记录一没，这堆文件就
            #   再也没人知道它在哪（入库记录是媒体库路径的唯一来源），会变成永久
            #   孤儿。《生日快乐》/《生死停留》正是「记录没了 + 文件还在」的产物。
            #   这里保留记录直接跳过本条，下一轮 _detect_stale 还会判 gone 再试一次。
            # ★ 同一 inode 的多条库内路径一并摘掉：整理前落在 other/<原始下载名>、
            #   整理后落在 movies/<中文名>/，是同一个 inode 的两条硬链接。
            #   只删记录里那条的话，另一条会变成 nlink=1、无记录的永久孤儿。
            twins = _twin_media_links(removed_paths) if removed_paths else []
            if twins:
                removed_paths = removed_paths + twins
            # ★ 2026-11-21（第三十八轮）：库里那份可能已经被别的文件换掉了
            #   （同名不同 inode）。按路径 os.remove() 删的就是别人的片子，
            #   而我们那条链接其实早就不在了 —— 这种一律留着不删。
            _dlmap = {}
            if rec:
                # ★ 迭代 C4：一条记录里下载目录**只走一遍**（`_dl_index` 在 9P 上
                #   1–9 秒）。`_dl_locate` 的 direct 命中只要 1 次 stat，但种子带
                #   子目录时 `from` 只是 basename → 每次都 miss → 每个文件走一遍
                #   目录，合集包三千多个文件就是几小时。对账里踩过同一个坑
                #   （495 次走查白花 214 秒），这里照同样的办法办。
                _dlidx = {"v": None}
                for f in (rec.get("files") or []):
                    _t = str(f.get("to") or "")
                    if not _t:
                        continue
                    _frm = str(f.get("from") or "")
                    if _dlidx["v"] is None and _frm and not os.path.isfile(
                            os.path.join(key, _frm)):
                        _dlidx["v"] = _dl_index(key)
                    _dlmap[os.path.normpath(_t)] = _dl_locate(key, _frm, _dlidx["v"])
            _foreign = []
            lib_err = ""
            _shared = []
            _logged = 0
            for p in removed_paths:
                if _shared_to(str(p), key):
                    _shared.append(p)
                    continue
                if _foreign_link(p, _dlmap.get(os.path.normpath(str(p)))):
                    _foreign.append(p)
                    continue
                try:
                    # ★ 2026-11-26：不再先 os.path.exists 再删 —— 9P 上每次 stat
                    #   10 毫秒，合集包三千多个文件等于白多花三十秒（实测删除 73 s）。
                    #   直接删、ENOENT 当成功：文件本来就不在，结果一样。
                    if _logged < 20:
                        _fsdel_note(p, f"删除库内文件（{src}）")
                        _logged += 1
                    os.remove(p)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    lib_err = f"媒体库文件删除失败: {exc}"
                    failed.append({"src": src, "error": lib_err})
                    break
            if len(removed_paths) > 20:
                print(f"[fsdel] 删除库内文件（{src}）:: 共 {len(removed_paths)} 个，"
                      f"前 20 个已逐条打印", flush=True)
            if _shared:
                print(f"[organizer] 「{src}」有 {len(_shared)} 个库内文件还有别的记录在跟踪，"
                      f"只摘记录、没有删文件", flush=True)
            if _foreign:
                print(f"[organizer] 「{src}」有 {len(_foreign)} 个库内文件已被换成别的文件，"
                      f"没有删除（删了就是删别人的片子）", flush=True)
            if lib_err:
                continue
            # 回收目录，但绝不删分类根目录（media/movies 等）。
            # 不只是「空目录」——Jellyfin 删媒体时常留下 nfo/海报/字幕，
            # 只剩这些附属文件的目录在库里就是个空白条目，一并清掉；
            # 里面只要还有别的视频（同剧其它集/别的条目）就停手。
            # ★ 以前固定只回收两级（剧集够用），但 BDMV 结构是
            #   片名/WVSS_xxx/BDMV/STREAM/xxx.m2ts 四层，删完留下整条空壳
            #   （实测 Index (1977) 残骸）。改成逐级向上回收，上限 8 层兜底；
            #   _only_aux 保证只要任何一层还有真文件/别的子目录就立即停手。
            def _recycle_folder(folder):
                for _ in range(8):
                    if not folder or folder in cat_roots:
                        break
                    if not os.path.isdir(folder):
                        break
                    if not _only_aux(folder):
                        break
                    try:
                        _fsdel_note(folder, f"删条目后回收空目录（{src}）")
                        shutil.rmtree(folder, ignore_errors=True)
                    except OSError:
                        break
                    folder = os.path.dirname(folder)

            if rec:
                _recycle_folder(os.path.dirname(rec.get("target") or ""))
            # 兄弟链接所在的目录（整理前的 other/<下载名>、adult/里番/<合集>/）
            # 同样回收，否则删完只剩 nfo/海报的空壳挂在库里
            for d0 in {os.path.dirname(t) for t in (twins if rec else [])}:
                _recycle_folder(d0)
            # 清下载源残留（qB 已删的话这里是 no-op）
            src_err = ""
            try:
                if key and os.path.isdir(key):
                    shutil.rmtree(key)
                elif key and os.path.isfile(key):
                    os.remove(key)
            except OSError as exc:
                src_err = f"下载区残留没删掉（{exc}）"
            if key:
                # ★ 摘记录之前先存档：记录是媒体库路径的唯一来源，摘了就再没人认得
                #   那堆文件（还原 / 手动接回都靠这本账）。
                if rec:
                    bye_save(rec, key=key, reason="删除")
                _state["organized"].pop(key, None)
                _stale.pop(os.path.basename(src), None)
                # ★ 同一个 src 不许既算「删掉」又算「失败」：以前两条路都 append，
                #   前端只说「清掉入库记录」，用户根本不知道下载区那份还在 ——
                #   下一轮扫到又会入库，看起来就是「删了怎么又回来了」。
                #   这种归 partial：库内链接和记录都清了，但残留在下载区。
                if src_err:
                    failed.append({"src": src,
                                   "error": src_err + "；库内链接与记录已清，"
                                            "但下次扫到会重新入库"})
                    partial.append(src)
                else:
                    deleted.append(src)
            else:
                # 既没有记录、也定位不到下载源 → 一个字节都没动。
                # 绝不能算「删除成功」：以前这里无条件 deleted.append(src)，
                # 于是前端显示「已删除 N 项」而磁盘纹丝不动——假成功比报错更坑人。
                failed.append({"src": src,
                               "error": "未找到该条目（记录与下载源都不存在），未改动任何文件"})
    if deleted or partial:
        _save_state()
        # 兜底再扫一遍空壳目录：上面只回收记录里 target 的祖先链，记录之外
        # 可能还有别的残骸（比如更早版本留下的深层空壳）。空壳清理只在启动时
        # 跑过一次，删除后不补扫的话，这种目录会一直挂在库里（实测遗留）。
        try:
            cleanup_orphan_dirs()
        except Exception as exc:  # noqa: BLE001 —— 清理失败不影响删除本身
            print(f"[organizer] 删除后空壳目录清理失败: {type(exc).__name__}: {exc}")
        # 删除必须强制刷新：notify_jellyfin() 默认按 JF_REFRESH_GAP（300 秒）节流，
        # 而删除是用户主动、低频的操作，被节流就会让 Jellyfin 里挂着「幽灵条目」
        # ——文件没了、条目还在，点进去报错，最多要等 5 分钟才消失。
        # 循环外只调一次，批量删除也不会连刷 N 次库。
        notify_jellyfin(force=True)
        # Jellyfin 对「文件已删」的条目清理很慢（音频尤其），刷新只是让它重扫，
        # 不保证真的把条目摘掉。延迟几秒主动清一次，避免留幽灵条目。
        schedule_jf_purge(reason=f"删除 {len(deleted)} 项")
    out = {"deleted": deleted, "failed": failed, "partial": partial}
    if guard_report:
        out["guard"] = guard_report
    return out


def _dl_locate(key, name, idx=None):
    """在下载条目目录里按文件名找回「源」那份文件。

    种子里常带子目录（`CHS/xxx.mp4`、`Season 01/xxx.mkv`），记录里的 `from`
    一直是 basename，直接 join(key, from) 会找不到 —— 这时按名字在条目目录里
    兜一圈。★ 同名多义（合集包里大量 `预览-115/GIF-115 (3).jpg` 这种重复文件名）
    一律返回空：猜错了就是删掉用户还在库里的另一个文件。

    idx: 已经走完同一个条目目录的索引（`_dl_index`）。批量场景必须传进来 —— 9p 上
    走一遍目录要 1–9 秒，不传就是「每问一个文件走一遍」：2026-11-26 实测一次对账
    里同一个目录被走了 495 次、白花 214 秒，检查页从 3 秒变成 4 分钟。
    ★ 索引只在**一次判定**里复用，不做跨请求缓存：刚建/刚删的文件必须立刻看得见，
      判「同名多义」靠的就是这份现场（缓存一版当场被 test_reclaim 抓红）。
    """
    if not key or not name:
        return ""
    direct = os.path.join(key, name)
    if os.path.isfile(direct):
        return direct
    if idx is None:
        idx = _dl_index(key)
    hits = idx.get(os.path.basename(name)) or []
    return hits[0] if len(hits) == 1 else ""


def _dl_index(key):
    """条目目录下 「basename -> [路径...]」。

    ★ 走一遍目录在 9p 上要 1–9 秒，所以**批量场景由调用方自己拿着这份索引复用**
      （见 `_dl_locate` 的 idx 参数），这里不做跨请求缓存 —— 缓存会让「刚建/刚删的
      文件」看不见，而判「同名多义」靠的正是现场。
    """
    idx = {}
    try:
        for dp, _dn, fns in os.walk(key):
            for f in fns:
                idx.setdefault(f, []).append(os.path.join(dp, f))
    except OSError:
        pass
    return idx


def _norm_sep(p):
    """路径统一成正斜杠再比：Windows 上 relpath 给的是反斜杠。"""
    return str(p or "").replace("\\", "/")


def _disk_rel(key):
    """条目目录下 「相对路径(正斜杠) -> 真实路径」 全表（一次 walk）。"""
    out = {}
    try:
        for dp, _dn, fns in os.walk(key):
            for f in fns:
                p = os.path.join(dp, f)
                out[_norm_sep(os.path.relpath(p, key))] = p
    except OSError:
        pass
    return out


def _rec_prefix(files):
    """一条记录里所有库文件的公共目录：库里的「这一包的根」。

    用它把库内路径还原成**下载条目内的相对路径** —— 合集包里同名文件极多
    （每个子文件夹都有 `预览/GIF-115 (3).jpg`），只按 basename 找必然张冠李戴。
    """
    dirs = []
    for f in files:
        to = str(f.get("to") or "")
        if to:
            d = os.path.dirname(to)
            if d:
                dirs.append(d)
    if not dirs:
        return ""
    try:
        return os.path.commonpath(dirs)
    except (ValueError, OSError):
        return ""


def _lib_prefix(files, disk_rels):
    """推断「库里这一包的根」，返回 (prefix, ratio)。

    做法：拿下载区的**相对路径**去对每个库文件的结尾。
      · 成人合集包（库里照抄下载区结构）：`.../Pack/甲/a.mp4` 的结尾 `甲/a.mp4`
        正好是磁盘相对路径 → prefix = `.../Pack`；
      · 剧集（入库时改过名）：`某剧 S01E01.mkv` 对不上 `ShowPack.S01E01.mkv`
        → 一个都对不上，ratio≈0；
      · 电影：`.../疯狂动物城2 (2025)/Samples/Sample1.mkv` → prefix 是片名目录。
    ratio 是「能对上的库文件占比」，只有接近 1 才说明整包镜像、可以按相对路径
    推断库里应该在哪 —— 否则一律不推断（改名入库的剧集就是这么被挡掉的）。
    """
    tos = [str(f.get("to") or "") for f in files if f.get("to")]
    if not tos or not disk_rels:
        return "", 0.0
    counts = {}
    for to in tos:
        p = _norm_sep(to)
        lead = "/" if p.startswith("/") else ""
        seg = [x for x in p.split("/") if x]
        pref = None
        for i in range(len(seg)):       # i 越小 = 匹配的后缀越长
            if "/".join(seg[i:]) in disk_rels:
                pref = lead + "/".join(seg[:i])     # ★ 别丢掉开头的 "/"
                break
        if pref is not None:
            counts[pref] = counts.get(pref, 0) + 1
    if not counts:
        return "", 0.0
    best, n = max(counts.items(), key=lambda kv: kv[1])
    return best, n / len(tos)


# ---- 回收站：手选清理的正确默认是「先移走、过几天再真删」 --------------------
# 为什么不是直接删：勾选界面解决的是「勾错」，解决不了「勾对了却后悔」。
# 同卷 rename 是秒级的、不额外占空间，代价只是空间晚几天释放。
# 每条盘各有一个 .trash（跨卷 rename 会 EXDEV，搬不动就等于没保护）。
TRASH_DIR = os.environ.get("TRASH_DIR") or "/data/.trash"
TRASH_KEEP_DAYS = max(1.0, float(os.environ.get("TRASH_KEEP_DAYS") or "7"))
_trash_last = {"ts": 0.0}
# ★ 2026-11-21（第四十四轮）：`trash_restore()` 与 `trash_sweep()` 必须互斥。
#   实测两个线程同时跑 20 轮：清理正在 rmtree 一批时，还原正好把其中几个
#   文件 os.replace 走了 —— 剩下的被 rmtree 删掉，出现「既不在原位、也不在
#   回收站」的文件（用户点了还原，以为救回来了，其实少了几个）。
_TRASH_LOCK = threading.Lock()
# 正在被「还原」的批次 + 最近还原过的时刻：清理这一轮先跳过它们。
# 光有锁不够 —— restore 每搬一个文件才拿一次锁，中间的缝隙里 sweep 照样能
# 把整批 rmtree 掉，于是「已经搬走的回到原位了，没搬走的被删了」。
_TRASH_BUSY = set()
_TRASH_TOUCH = {}
TRASH_TOUCH_SEC = 600          # 还原过后 10 分钟内不自动清理这批


def _trash_root_for(path):
    """这条路径所在的那块盘上的回收站根（找不到就用默认 TRASH_DIR）。"""
    p = _norm_sep(path)
    best = ""
    for d in DISKS:
        r = _norm_sep(d["root"]).rstrip("/")
        if r and (p + "/").startswith(r + "/") and len(r) > len(best):
            best = r
    if not best:
        return TRASH_DIR
    return os.path.join(best, ".trash")


def _trash_stamp():
    """批次目录名：秒级时间戳 + 4 位随机。

    ★ 只到秒不够：同一秒里连做两次「回收」（批量删、或清理与回收同时跑）会撞进
      同一个批次目录，两批文件混在一起 —— 之后「还原这一批」会把另一批也带回来。
      2026-11-23 的回归里正是这样偶发红了一次。
    """
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]


def _trash_put(path, root, batch, seen):
    """把文件移进回收站，返回回收站里的新路径（失败返回 ""）。

    文件名前面加 8 位路径哈希：同一个包里几十个同名文件（`V-115.mp4`）放进
    同一个批次目录才不会互相覆盖，同时还能一眼看出是哪个文件。
    """
    name = os.path.basename(path)
    h8 = hashlib.sha1(_norm_sep(path).encode("utf-8", "surrogateescape")).hexdigest()[:8]
    dst_dir = os.path.join(root, batch)
    dst = os.path.join(dst_dir, "%s-%s" % (h8, name))
    n = 1
    while dst in seen or os.path.exists(dst):
        n += 1
        dst = os.path.join(dst_dir, "%s-%d-%s" % (h8, n, name))
    try:
        os.makedirs(dst_dir, exist_ok=True)
        os.replace(path, dst)  # 同卷 rename，不搬数据
        seen.add(dst)
        _trash_root_remember(root)      # 记下这个根，配置变了也还认得它（第 49 轮）
        return dst
    except OSError:
        return ""


def _trash_manifest_add(root, batch, row):
    """**每挪走一个文件就立刻记一行**（`manifest.jsonl`，追加 + flush）。

    ★ 为什么不是最后一次性写：2026-11-20 查「重启时正在跑的操作」这一面时发现，
      `reclaim()` / `trash_paths()` 都是「先把文件全挪进去、最后写一份
      `manifest.json`」。挪到一半进程被杀（容器重启、OOM、我手动 restart），
      那批文件就躺在回收站里**没有任何清单**：界面显示 0 个文件，7 天后被
      `trash_sweep()` 当过期垃圾删掉 —— 用户以为「还能还原」，其实早就没了。
      改成逐条追加之后，最坏只丢「正在挪的那一个」。
    """
    p = os.path.join(root, batch, "manifest.jsonl")
    try:
        os.makedirs(os.path.join(root, batch), exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            fh.flush()
        return p
    except OSError:
        return ""


def _trash_manifest_read(batch_dir):
    """读一个批次的清单：优先 `manifest.jsonl`（逐条追加），兼容老的 `manifest.json`。"""
    items = []
    jl = os.path.join(batch_dir, "manifest.jsonl")
    if os.path.exists(jl):
        try:
            with open(jl, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        it = json.loads(line)
                    except ValueError:
                        continue          # 半行（写到一半崩了）直接跳过
                    if isinstance(it, dict):
                        items.append(it)
        except OSError:
            pass
    mp = os.path.join(batch_dir, "manifest.json")
    if os.path.exists(mp):
        try:
            items.extend((json.load(open(mp, encoding="utf-8")) or {}).get("items") or [])
        except (OSError, ValueError):
            pass
    out, seen = [], set()
    for x in items:
        if not isinstance(x, dict):
            continue
        key = str(x.get("trashed") or x.get("to") or "") or json.dumps(x, sort_keys=True)
        if key in seen:
            continue                      # jsonl 与老 manifest.json 说的是同一个文件
        seen.add(key)
        out.append(x)
    return out


def _trash_manifest_write(root, batch, rows):
    """（保留但不再被回收链路调用）一次性写 `manifest.json`，只用于手工修复老批次。"""
    if not rows:
        return ""
    p = os.path.join(root, batch, "manifest.json")
    try:
        with open(p, "w", encoding="utf-8") as fh:
            json.dump({"batch": batch, "at": time.time(),
                       "items": rows}, fh, ensure_ascii=False, indent=1,
                      default=str)
        return p
    except OSError:
        return ""


def _trash_prune_restored(batch_dir, restored):
    """把「已经还原成功」的行从批次清单里摘掉；一条不剩就整批删掉。

    ★ 2026-11-26（第 15 轮实盘演练发现）：整批还原之后，批次目录和清单原样
      留在盘上 —— `/api/trash` 里于是多一个「5 个文件 / 1.3MB」的批次，
      点还原却回「回收站里这一份已经不在了」，而「回收站 N 个文件」也长期虚高。
    """
    restored = {os.path.normpath(str(p)) for p in (restored or []) if p}
    if not restored or not os.path.isdir(batch_dir):
        return "skip"
    items = _trash_manifest_read(batch_dir)
    keep = []
    for it in items:
        if not isinstance(it, dict):
            continue
        dl = str(it.get("dl") or it.get("from") or "")
        trashed = str(it.get("trashed") or it.get("to") or "")
        if dl and os.path.normpath(dl) in restored:
            continue                      # 这一份已经搬回去了
        if trashed and not os.path.exists(trashed):
            continue                      # 回收站里早就没有这一份了（别让数量虚高）
        keep.append(it)
    jl = os.path.join(batch_dir, "manifest.jsonl")
    mp = os.path.join(batch_dir, "manifest.json")
    try:
        if keep:
            with open(jl, "w", encoding="utf-8") as fh:
                for it in keep:
                    fh.write(json.dumps(it, ensure_ascii=False, default=str) + "\n")
            try:
                os.remove(mp)
            except OSError:
                pass
            return "pruned"
        # 一条都不剩：批次里还有没归属的文件就留着（绝不 rmtree 别人放的东西）
        rest = [fn for fn in os.listdir(batch_dir)
                if fn not in ("manifest.json", "manifest.jsonl")]
        if not rest:
            shutil.rmtree(batch_dir, ignore_errors=True)
            return "removed"
        return "kept"
    except OSError:
        return "error"


GAP_IGNORE_FILE = os.path.join(STATE_DIR, "gap_ignore.json")
_gap_ign = {"map": None}


def _gap_ign_load():
    if _gap_ign["map"] is None:
        try:
            with open(GAP_IGNORE_FILE, encoding="utf-8") as fh:
                raw = json.load(fh)
            _gap_ign["map"] = raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            _gap_ign["map"] = {}
    return _gap_ign["map"]


def _gap_ign_save():
    """写盘，成功 True。调用方必须已经在 `_IGN_LOCK` 里。

    ★ 原来这里完全不捕异常：两个请求同时点「忽略」时，第二个会在
      `os.replace` 上抛 WinError 32 直接冲出接口层变成 500。
    """
    m = _gap_ign_load()
    tmp = GAP_IGNORE_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(m, ensure_ascii=False, indent=1))
        os.replace(tmp, GAP_IGNORE_FILE)
        return True
    except OSError as exc:
        print(f"[organizer] 找漏忽略名单写不进去（{exc}）")
        return False


def gap_ignored():
    """「找漏」里点过「忽略」的路径 → {路径: {ts, why}}。"""
    return dict(_gap_ign_load())


def gap_ignore_add(path, why=""):
    p = os.path.normpath(str(path or ""))
    if not p:
        return False
    with _IGN_LOCK:
        _gap_ign_load()[p] = {"ts": time.time(), "why": str(why or "")[:200]}
        if _gap_ign_save():
            return True
        _gap_ign_load().pop(p, None)
        return False


def gap_ignore_drop(path):
    p = os.path.normpath(str(path or ""))
    with _IGN_LOCK:
        old = _gap_ign_load().pop(p, None)
        if old is None:
            return False
        if _gap_ign_save():
            return True
        _gap_ign_load()[p] = old
        return False


def trash_paths(paths):
    """把一批文件挪进回收站（同卷 rename，秒级），返回 {batch, moved, bytes, failed}。

    ★ 只做「同盘 rename」，不跨盘搬：跨盘会退化成 copy（几 GB 的片子要搬几分钟，
      而这几个 USB 盘正是写坏的当事人）。落在别的盘的路径会被如实记进 failed。
    """
    batch = _trash_stamp()
    seen = set()
    rows = {}
    moved, size, failed = 0, 0, []
    for it in (paths or []):
        p = os.path.normpath(str(it or ""))
        if not p:
            continue
        try:
            st = os.stat(p)
        except OSError as exc:
            failed.append({"path": p, "why": "读不到：%s" % exc})
            continue
        root = _trash_root_for(p)
        if not root:
            failed.append({"path": p, "why": "这块盘没有回收站目录"})
            continue
        dst = _trash_put(p, root, batch, seen)
        if dst:
            moved += 1
            size += st.st_size
            row = {"from": p, "to": dst, "size": st.st_size}
            _trash_manifest_add(root, batch, row)      # 逐条落盘，崩了也只丢这一条
            rows.setdefault(root, []).append(row)
        else:
            failed.append({"path": p, "why": "挪不进回收站（跨盘或权限）"})
    # ★ 不再回头写一份 `manifest.json`：jsonl 已经是唯一真值，双写会被
    #   `_trash_manifest_read()` 读成两份重复条目（还原时同一行算两次）。
    return {"batch": batch, "moved": moved, "bytes": size, "failed": failed}


TRASH_ROOTS_FILE = os.path.join(STATE_DIR, "trash_roots.json")
_TRASH_SEEN_ROOTS = {"list": None}


def _trash_roots_saved():
    """读出「历史上用过的回收站根」。

    ★ 第 49 轮：根以前只来自「当前配置」（`TRASH_DIR` + 每块盘的 `<根>/.trash`）。
      于是配置一变，老回收站就成了孤儿：`trash_batches()` 看不见它（界面显示「回收站
      是空的」）、`trash_restore()` 回「这批已经不在了」、`trash_sweep()` 也永远扫不到
      → 里面的文件躺在盘上占空间，谁也不知道。
      能触发它的日常操作：清空 `D2_ROOT`（不挂第二块盘了）、换盘、把盘根从
      `H:/lib` 改成 `H:/media`、把 `TRASH_DIR` 指到别处。
      修法：每建一个批次就把根记进 `STATE_DIR/trash_roots.json`，`_trash_roots()` 取
      「记过的 ∪ 当前配置」——配置怎么变，老批次都还看得见、还原得了、到点也清得掉。
    """
    if _TRASH_SEEN_ROOTS["list"] is not None:
        return _TRASH_SEEN_ROOTS["list"]
    out = []
    try:
        with open(TRASH_ROOTS_FILE, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        raw = None
    items = raw.get("roots") if isinstance(raw, dict) else raw
    if isinstance(items, list):
        for x in items:
            if isinstance(x, str) and x.strip():
                out.append(os.path.normpath(_norm_sep(x)))
    _TRASH_SEEN_ROOTS["list"] = out
    return out


def _trash_root_remember(root):
    """把一个回收站根记下来（幂等，落盘失败只告警）。"""
    roots = _trash_roots_saved()
    key = os.path.normcase(os.path.normpath(_norm_sep(root)))
    if any(os.path.normcase(os.path.normpath(_norm_sep(x))) == key for x in roots):
        return
    roots.append(os.path.normpath(_norm_sep(root)))
    if len(roots) > 16:                 # 换过很多次盘也不会无限长
        del roots[:-16]
    try:
        _atomic_json(TRASH_ROOTS_FILE, {"roots": roots})
    except Exception as exc:            # noqa: BLE001
        print(f"[organizer] 回收站根记录写入失败（{exc}）")


def _trash_roots():
    """所有回收站根（每块盘一个 + TRASH_DIR），去重后的规范路径。

    ★ 2026-11-21（第四十四轮）：生产上 `TRASH_DIR=/data/.trash`，而 d1 盘根是
      `/data` —— 两者指向**同一个目录**，但一个是 env 原样、一个由盘根拼出来
      （还混了正反斜杠）。以前直接用 `set()` 去重，字符串不同就都留下 → 同一批
      在列表里出现两次、清理时 rmtree 两次（第二次报「系统找不到指定的路径」，
      日志里像出事了），`/api/trash` 的文件数也跟着翻倍。
    """
    out, seen = [], set()
    cands = list(_trash_roots_saved()) + [TRASH_DIR]
    for d in DISKS:
        cands.append(os.path.join(_norm_sep(d.get("root") or "").rstrip("/"), ".trash"))
    for r in cands:
        if not r:
            continue
        key = os.path.normcase(os.path.normpath(_norm_sep(r)))
        if key in seen:
            continue
        seen.add(key)
        out.append(os.path.normpath(r))
    return out


def trash_batches():
    """列出回收站里的批次（只读），按时间倒序。"""
    out = []
    for root in _trash_roots():
        if not os.path.isdir(root):
            continue
        _remembered = False
        for name in sorted(os.listdir(root), reverse=True):
            bd = os.path.join(root, name)
            if not os.path.isdir(bd):
                continue
            # ★ 第 49 轮：**看到的根也记下来**。升级前建的批次（比如线上那批 29 个文件）
            #   当时没记过根，只有「恰好还在配置里」才看得见；配置一改就成孤儿。
            #   列一次就落一次记录，等于把存量就地转正。
            if not _remembered:
                _trash_root_remember(root)
                _remembered = True
            items = _trash_manifest_read(bd)
            n = len(items)
            size = sum(int(x.get("size") or 0) for x in items if isinstance(x, dict))
            # 盘上真实文件数（不含两份清单）：多于清单条目 = 有文件没有归属，
            # 这种批次绝不自动清掉（见 trash_sweep）。
            on_disk = 0
            try:
                for fn in os.listdir(bd):
                    if fn in ("manifest.json", "manifest.jsonl"):
                        continue
                    if os.path.isfile(os.path.join(bd, fn)):
                        on_disk += 1
            except OSError:
                pass
            unknown = max(0, on_disk - n)
            try:
                at = os.path.getmtime(bd)
            except OSError:
                at = 0.0
            out.append({"root": root, "batch": name, "dir": bd,
                        "files": n, "bytes": size, "at": at,
                        "on_disk": on_disk, "unknown": unknown,
                        "days": round((time.time() - at) / 86400.0, 1) if at else 0})
    out.sort(key=lambda x: x["at"], reverse=True)
    return out


def trash_roots_state():
    """每个回收站根的状态（只读）。

    ★ 2026-11-21（第 83 轮）：`trash_batches()` 会**跳过**读不到的根
      （`if not os.path.isdir(root): continue`）。盘掉线时界面上就成了「回收站里没有
      东西」——而那块盘里可能正躺着一批还能还原的文件。这就是「读不到写成 0」
      （红线 R2）换个地方复现，所以单独把根的在线状态报出来，由界面明说。
    """
    out = []
    for root in _trash_roots():
        # ★ 判的是**那块盘**在不在，不是「这个 .trash 目录建没建」：
        #   回收站目录要到第一次回收才创建，全新装好的环境里它本来就不存在，
        #   那种情况不该被当成「盘掉线」报警。
        rn = os.path.normcase(os.path.normpath(root))
        parent = os.path.dirname(rn)
        online = os.path.isdir(parent) if parent else os.path.isdir(rn)
        exists = os.path.isdir(root)
        n = 0
        if exists:
            try:
                n = len([x for x in os.listdir(root)
                         if os.path.isdir(os.path.join(root, x))])
            except OSError:
                online, n = False, 0        # 盘在、但读不动
        out.append({"root": root, "online": online, "exists": exists, "batches": n})
    return out


def trash_restore(batch=None, root=None, names=None):
    """把回收站里的文件搬回原位。返回 {ok, restored, skipped, errors}。

    `names` 给了就只还原这些文件（按原路径匹配），否则整批还原。
    还原只负责「文件回到原位」；记录那边的补链由调用方触发一次扫描完成。
    """
    rows, done, skipped, errs, owners = [], 0, [], [], set()
    hit_batch = False
    cands = [b for b in trash_batches()
             if (not batch or b["batch"] == batch) and (not root or b["root"] == root)]
    # ★ 第 49 轮：批次名是「秒级时间戳」，同一秒在两块盘上各建一个批次会同名。
    #   不带 root 时以前会把同名的**全部**还原（用户只点了一个批次，却动了两块盘）。
    #   现在只挑最新的那一批；要精确指定就带 root（界面会带）。
    if batch and not root and len(cands) > 1:
        newest = max(cands, key=lambda b: b.get("at") or 0)
        print(f"[organizer] 同名批次有 {len(cands)} 个，只还原最新的那个（{newest['root']}）")
        cands = [newest]
    per_batch = {}                     # 批次目录 -> 已还原的原路径（用于修剪清单）
    for b in cands:
        hit_batch = True
        _TRASH_BUSY.add(b["dir"])
        _TRASH_TOUCH[b["dir"]] = time.time()
        items = _trash_manifest_read(b["dir"])
        for it in items:
            if not isinstance(it, dict):
                continue
            # ★ 2026-11-19 测试：清单有两套字段名 —— `reclaim()` 写的是
            #   `{dl, trashed, root}`，「找漏」的 `trash_paths()` 写的是
            #   `{from, to, size}`。原来这里只认前者，于是**「找漏」删掉的文件
            #   永远还原不了**（点了还原回「已还原 0 个文件」）。两套都认。
            dl = str(it.get("dl") or it.get("from") or "")
            trashed = str(it.get("trashed") or it.get("to") or "")
            # ★ 2026-11-19 测试：原来只认完整原路径，而界面上写的是文件名；
            #   传文件名进来会「还原 0 个」却回 ok:true，看起来像成功了。
            #   现在四种写法都认：原路径 / 原文件名 / 回收站里的路径 / 回收站里的名字。
            if names:
                cand = {dl, os.path.basename(dl), trashed, os.path.basename(trashed)}
                if not (cand & set(names)):
                    continue
            if not dl or not trashed:
                continue
            _own = str(it.get("src") or "")
            if _own:
                owners.add(_own)
            if os.path.exists(dl):
                skipped.append({"dl": dl, "why": "原位置已经有文件了"})
                continue
            if not os.path.exists(trashed):
                skipped.append({"dl": dl, "why": "回收站里这一份已经不在了"})
                continue
            try:
                with _TRASH_LOCK:       # 与 trash_sweep 互斥：不让 rmtree 抢走文件
                    if not os.path.exists(trashed):
                        skipped.append({"dl": dl, "why": "回收站里这一份已经不在了"})
                        continue
                    os.makedirs(os.path.dirname(dl), exist_ok=True)
                    os.replace(trashed, dl)
                done += 1
                rows.append(dl)
                per_batch.setdefault(b["dir"], []).append(dl)
            except OSError as exc:
                errs.append("%s: %s" % (dl, exc))
    for _bd in list(_TRASH_BUSY):
        _TRASH_BUSY.discard(_bd)
    # 已还原的行从清单里摘掉（整批还原完就删掉空批次），别让回收站列表虚高
    for _bd, _paths in per_batch.items():
        try:
            with _TRASH_LOCK:
                _how = _trash_prune_restored(_bd, _paths)
            if _how in ("removed", "pruned"):
                print(f"[organizer] 还原后整理了批次清单：{os.path.basename(_bd)} -> {_how}",
                      flush=True)
        except Exception as exc:          # noqa: BLE001 —— 整理失败不影响「文件已还原」
            print(f"[organizer] 还原后整理批次清单失败：{exc}", flush=True)
    out = {"ok": not errs, "restored": done, "paths": rows,
           "skipped": skipped[:20], "errors": errs[:10]}
    if done:
        # ★ 还原完必须把名字从 dropped 里放出来，否则补扫也会跳过它们
        out["undropped"] = undrop_paths(rows, only=owners or None)
        # ★ 文件回来了、记录在删除时已经摘掉的话，这里按账本把记录接回去
        #   （记录一在，下一轮扫描就会把库内链接补回来，种子也能重新对上）。
        try:
            out["records"] = restore_records(rows)
        except Exception as exc:          # noqa: BLE001 —— 接不回也不影响文件已还原
            print("[organizer] 还原后接回记录失败：%s: %s" % (type(exc).__name__, exc),
                  flush=True)
            out["records"] = []
    if batch and not hit_batch:
        # 批次本身已经不在了（过期清理删掉、或换了台机器）：必须如实说，
        # 不能回一个 ok:true 让用户以为「已经还原了」。
        out["ok"] = False
        out["msg"] = "这批已经不在了（过期清理会删掉超过 %d 天的批次）" % TRASH_KEEP_DAYS
        return out
    if names and not done and not skipped and not errs:
        # 点了「还原」却什么都没发生，必须说清为什么，不能回一个 ok:true。
        out["ok"] = False
        out["msg"] = "这批里没有对得上的文件（可以按文件名还原，或整批还原）"
    return out


def undrop_paths(paths, only=None):
    """把「刚还原回来」的文件名从 `dropped` 名单里摘掉。

    ★ 2026-11-21（第 82 轮）：`only` 是「这些文件属于哪几条记录」。不给就退回旧行为
      （清所有记录里的同名文件）—— 那是**错的**：合集包里 `V-115.mp4` 这种名字到处都是，
      还原 A 的批次会把 B 的 `dropped` 一起清掉，于是用户在 B 里删过的集会被补扫
      **重新链回库**（qB 还在为它做种）。调用方（`trash_restore`）从清单行的 `src`
      字段拿到归属，命中不了（老批次没有这个字段）才退回旧行为。

    ★ 2026-11-19 L3 测试：回收（`reclaim`/`ep_remove`）会把文件名写进 `dropped`
      防补集立刻链回来；但**从回收站还原**之后没人把它摘掉，于是文件回到下载区、
      却永远进不了库（`_topup_entry` 见名字在 `dropped` 就跳过）——「还原」变成
      半成品：文件在、库里没有、对账还说「未入库」。这里在还原成功时把名单清掉，
      随后的补扫就能重新链回原位。

    只按「文件名」匹配（`dropped` 里存的就是文件名），返回摘掉的名字数。
    """
    names = {os.path.basename(str(p or "")) for p in (paths or []) if p}
    names.discard("")
    if not names:
        return 0
    hit = 0
    scope = None
    if only:
        scope = {str(x) for x in only if str(x or "").strip()}
    with _lock:
        for _key, rec in list(_state["organized"].items()):
            if not isinstance(rec, dict):
                continue
            if scope is not None and _key not in scope:
                continue
            drop = rec.get("dropped") or []
            if not drop:
                continue
            keep = [d for d in drop if os.path.basename(str(d or "")) not in names]
            if len(keep) != len(drop):
                hit += len(drop) - len(keep)
                rec["dropped"] = keep
        if hit:
            _save_state()
    if hit:
        print("[organizer] 还原后把 %d 个文件名从 dropped 名单里摘掉（补扫会重新入库）" % hit)
    return hit


def trash_sweep(force=False):
    """删掉超过 TRASH_KEEP_DAYS 的批次（默认每 6 小时跑一次）。"""
    now = time.time()
    if not force and now - _trash_last["ts"] < 6 * 3600:
        return 0
    _trash_last["ts"] = now
    # +1 秒容差：批次的 at 取自目录 mtime，而目录 mtime 是「最后一次追加清单」那一刻，
    # 与这里的 now 可能只差几毫秒（NTFS/9p 上还可能被向上取整）。TRASH_KEEP_DAYS=0
    # （测试与「清空全部过期批次」）时 cut 正好等于 now，肉眼看是「刚建就该删」，
    # 实际却取决于浮点先后 —— 实测 8 轮里偶发 1 轮返回 0 批。keep 以天计，1 秒无关紧要。
    cut = now - TRASH_KEEP_DAYS * 86400 + 1.0
    n = 0
    for b in trash_batches():
        if b["at"] and b["at"] > cut:
            continue
        if b.get("unknown"):
            # 盘上有文件但清单里没有（挪到一半进程被杀）—— 自动删等于把用户
            # 「以为还能还原」的东西悄悄抹掉。多给一个完整周期（2× keep）让人
            # 反应过来；过了这个窗口才清，免得回收站只增不减。
            grace = now - 2 * TRASH_KEEP_DAYS * 86400
            if b["at"] and b["at"] > grace:
                print(f"[organizer] 回收站这批有 {b['unknown']} 个文件没有清单，"
                      f"先不自动清（再多留一个周期）：{b['dir']}", flush=True)
                continue
            print(f"[organizer] 回收站这批有 {b['unknown']} 个文件没有清单，"
                  f"已经超过两个周期，清掉：{b['dir']}", flush=True)
        if not os.path.isdir(b["dir"]):
            continue                    # 刚被还原/别的线程清掉了
        # 两种保护不一样：
        #   _TRASH_BUSY —— 正在还原（rmtree 会把还原到一半的文件删掉）→ 任何情况都不许清；
        #   刚还原过（TRASH_TOUCH_SEC 冷却）—— 只是防抖，force=True（人点「清空过期批次」/
        #   维护脚本）必须能压过去，否则「刚点过还原的那批」会在 10 分钟内谁也清不掉。
        if b["dir"] in _TRASH_BUSY:
            print(f"[organizer] 这批正在被还原，这一轮先不清：{b['dir']}", flush=True)
            continue
        if not force and (now - _TRASH_TOUCH.get(b["dir"], 0.0)) < TRASH_TOUCH_SEC:
            print(f"[organizer] 这批刚还原过（防抖窗口内），这一轮先不清：{b['dir']}",
                  flush=True)
            continue
        try:
            with _TRASH_LOCK:           # 与 trash_restore 互斥（见 _TRASH_LOCK 注释）
                if not os.path.isdir(b["dir"]):
                    continue
            # ★ 日志必须报「真的删掉了什么」：没有清单的批次（挪到一半被杀）
            #   b["files"]/b["bytes"] 是 0，可 rmtree 照样把盘上的文件抹掉 ——
            #   照清单报数等于在审计日志里写「什么都没删」。所以这里一律现数。
            disk_files, disk_bytes = 0, 0
            with _TRASH_LOCK:
                for dirpath, _dirnames, filenames in os.walk(b["dir"]):
                    for fn in filenames:
                        if fn in ("manifest.json", "manifest.jsonl"):
                            continue
                        try:
                            disk_bytes += os.path.getsize(os.path.join(dirpath, fn))
                            disk_files += 1
                        except OSError:
                            pass
                shutil.rmtree(b["dir"])
            n += 1
            lost = disk_files if disk_files else b["files"]
            lost_b = disk_bytes if disk_files else b["bytes"]
            print(f"[organizer] 回收站清掉一批：{b['dir']}"
                  f"（{lost} 个文件，{round(lost_b / 2 ** 30, 2)} GB）",
                  flush=True)
        except OSError as exc:
            print(f"[organizer] 回收站清理失败 {b['dir']}: {exc}", flush=True)
    return n


# ---------------------------------------------------------------- 删除认领
# 同一个源文件被两个线程同时回收时，`os.path.isfile()` 两次都可能为真，
# 于是两次 `os.remove()` 都"成功"（Windows 上删 delete-pending 的文件尤其如此），
# 结果是**统计里删了 2 个、实际只有 1 个**，并发跑 `tests/test_concurrency.py`
# 会偶发「十次调用总共只删 1 个」变红（长期测试第 51 轮复现：12 轮里 1 次）。
# 认领表让同一路径同一时刻只有一个线程在删，其余线程直接跳过。
_DEL_INFLIGHT = set()
_DEL_LOCK = threading.Lock()


def _del_key(path):
    return os.path.normcase(os.path.normpath(str(path or "")))


def _claim_del(path):
    k = _del_key(path)
    if not k:
        return False
    with _DEL_LOCK:
        if k in _DEL_INFLIGHT:
            return False
        _DEL_INFLIGHT.add(k)
        return True


def _release_del(path):
    k = _del_key(path)
    if not k:
        return
    with _DEL_LOCK:
        _DEL_INFLIGHT.discard(k)


# ---------------------------------------------------------------- 单集摘除
# 「删一集不能把整个合集清掉」。delete_entries 是**整条**的三向删除（种子 +
# 下载源 + 记录），粒度对合集包根本不可用：197 集的种子只想删掉其中 3 集重下，
# 走它等于把 60 GiB 连同做种一起干掉（海贼王 61 GiB 事故就是这么放大的）。
#
# 所以这里做集级操作，边界很硬：
#   · 只 os.remove 那一条**媒体库硬链接**，下载区那份原封不动（nlink 2→1），
#     qB 继续做种，磁盘一个字节都没少；
#   · 记录里 files 摘掉对应项、target 改指向剩下的第一集（不改的话
#     _needs_reid 会因为「主文件不存在」被触发，_detect_stale 也可能整条判 gone）；
#   · 摘掉的名字进 `dropped` 名单，_topup_entry 见到就跳过 —— 否则下一轮
#     「补集」会把它当成新文件，30 秒后又链回来（「删了又长回来」）。
# 只有把一集一集删空，才轮到调用方走整条删除。

def _name_key(name):
    """比较文件名时用的归一化键：去掉扩展名与空格/点/下划线/连字符，全小写。

    ★ 为什么需要：同一集在两边名字不一样 —— 下载区是发布名（`某剧.S01E02.mkv`），
    库里是重命名后的名字（`某剧 S01E02.mkv`）。用户在界面上「收回」传的是库里那个，
    而 `dropped` 名单里可能同时记着两种形态。按「去分隔符 + 小写」比，才能一次
    把同一集的全部别名清掉（第二十九轮：只按字面比清不干净，补链依然被跳过）。
    """
    stem = os.path.splitext(os.path.basename(str(name or "")))[0]
    return re.sub(r"[\s._\-]+", "", stem).lower()


def _drop_names(f):
    """一个文件进 `dropped` 名单时该记哪些名字。

    ★ 两边都要记：`from` 是下载区那份的名字（发布名，`某剧.S01E02.mkv`），
    `to` 是库里那份的名字（`某剧 S01E02.mkv`）。用户在界面上「收回这一集」
    时传的是**库内名字**，只记 `from` 会让 `ep_restore` 永远匹配不上 ——
    第二十九轮实测：摘掉再收回，界面回「这几集不在「已移出」名单里」。
    """
    out = []
    for nm in (f.get("from"), f.get("to")):
        nm = str(nm or "")
        if not nm:
            continue
        out.append(nm)
        base = os.path.basename(nm)
        if base and base != nm:
            out.append(base)
    return out


def _ep_hit(f, names):
    """记录的 files 项是否命中 names（下载侧 basename 或媒体库侧路径/basename）。"""
    frm = os.path.basename(str(f.get("from") or ""))
    to = str(f.get("to") or "")
    return frm in names or to in names or os.path.basename(to) in names


def _ep_names(names):
    """归一化待匹配的文件名：原文 + basename 两种形态都收进来。

    前端面板传的是 qB 的 `files[].name`（种子内相对路径，可能带子目录），而
    记录里的 `files[].from` 一直是 **basename**（见 _topup_entry）。只留原文的话
    带子目录的种子永远匹配不上，界面会报「没有匹配到要移除的文件」。
    """
    out = {str(n) for n in (names or []) if str(n).strip()}
    out |= {os.path.basename(n) for n in list(out)}
    return out


def ep_remove(src, names, drop_src=False):
    """从条目里摘掉指定的集，不动种子、不动其余集。

    names: 下载侧文件名（files[].from 的 basename）或媒体库侧路径，
           见 /api/eps 返回的每个文件的 `name` / `lib`。
    drop_src: 连下载区那份一起删（默认 False = 保留做种）。
    返回 {ok, removed:[...], kept, target, empty}；empty=True 表示一集不剩，
    由调用方决定是否整条删除（这里绝不擅自删种子）。
    """
    names = _ep_names(names)
    if not names:
        return {"ok": False, "error": "没有指定要移除的集"}
    _ok, _why = _save_ready("移除这一集")
    if not _ok:
        return {"ok": False, "error": _why, "saved": False}
    removed, errs, empty, foreign = [], [], False, []
    shared_logged = False
    with _lock:
        key = find_key(src)
        rec = _state["organized"].get(key) if key else None
        if not isinstance(rec, dict):
            return {"ok": False, "error": "找不到这条入库记录"}
        old_target = rec.get("target") or ""
        files = list(rec.get("files") or [])
        rest = []
        _dlidx2 = {"v": None}      # ★ C4：同一条记录只走一遍下载目录
        for f in files:
            if not _ep_hit(f, names):
                rest.append(f)
                continue
            to = str(f.get("to") or "")
            if to and _shared_to(to, key):
                # 还有别的记录要这份文件：摘记录、留文件（删了就是删别人的片子）
                if not shared_logged:
                    print(f"[organizer] 「{src}」里有库内文件还有别的记录在跟踪，"
                          f"只摘记录、没有删文件", flush=True)
                    shared_logged = True
            elif to:
                try:
                    if os.path.isfile(to) or os.path.islink(to):
                        os.remove(to)
                except OSError as exc:
                    errs.append(f"{os.path.basename(to)}: {exc}")
                    rest.append(f)          # 删不掉就留着，记录别和磁盘对不上
                    continue
            if drop_src and key and os.path.isdir(key):
                _frm2 = str(f.get("from") or "")
                if _dlidx2["v"] is None and _frm2 and not os.path.isfile(
                        os.path.join(key, _frm2)):
                    _dlidx2["v"] = _dl_index(key)
                sp = _dl_locate(key, _frm2, _dlidx2["v"])
                try:
                    if sp and os.path.isfile(sp):
                        os.remove(sp)
                except OSError as exc:
                    errs.append(f"{os.path.basename(sp)}: {exc}")
            removed.append({"from": f.get("from"), "to": to})
        if not removed:
            return {"ok": False, "error": "没有匹配到要移除的文件（记录里可能已经没有了）"}
        drop_list = [nm for f in files if _ep_hit(f, names) for nm in _drop_names(f)]
        rec["files"] = rest
        # dropped 名单：不进这个名单，下一轮 _topup_entry 会当成新文件链回来
        rec["dropped"] = sorted(set(list(rec.get("dropped") or []) + drop_list) - {""})
        # target 必须改指向**还存在**的那一集：留着旧值会让 _needs_reid /
        # _detect_stale 以为主文件被外部删除。
        new_target = next((str(f.get("to")) for f in rest
                           if f.get("to") and _exists_soft(f["to"]) is True), "")
        if _exists_soft(rec.get("target") or "") is False:
            rec["target"] = new_target
        rec["ts"] = time.time()          # 刚变动过，跳过 STALE_GRACE 内的失联判定
        _state["organized"][key] = rec
        _sv = {}
        _save_after(_sv, "移除这一集")
        empty = not rest
    # 媒体库少了几集，让 Jellyfin 重扫（低频用户操作，强制刷新即可）
    try:
        notify_jellyfin(force=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[organizer] 摘集后通知 Jellyfin 失败: {exc}", flush=True)
    print(f"[organizer] 摘除 {len(removed)} 集（{src}），记录剩余 {len(rest)} 个文件",
          flush=True)
    out = {"ok": True, "removed": removed, "kept": len(rest),
           "target": rec.get("target") or "", "empty": empty,
           "saved": bool(_sv.get("saved"))}
    if not _sv.get("saved"):
        out["save_error"] = _sv.get("save_error")
    if errs:
        out["failed"] = errs
    return out



def _foreign_link(to, dl):
    """库内那一份还是不是我们链的那一份？

    返回 True 表示**同名但不同 inode** —— 说明库里那份已经被别的文件换掉了
    （Jellyfin / 播放器 / 手工覆盖、或重新下载写了新文件），我们那条硬链接
    其实早就不在了。这种文件**不能**按路径删：删的是别人的片子。

    拿不到 `dl`（下载区那份也没了）或者读不了时返回 False —— 那时候没有对照物，
    按老行为处理（该删就删，由调用方的其它护栏兜）。
    """
    if not to or not dl:
        return False
    try:
        a = os.stat(to)
        b = os.stat(dl)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) != (b.st_dev, b.st_ino)



def ep_prune(src, tos):
    """按**媒体库路径**精确摘掉一批记录（不动种子、不动其余文件）。

    为什么单开一个函数：`ep_remove` 是按名字匹配的（`_ep_hit`），合集包里同名
    文件极多（每个子目录都有 `预览-115/GIF-115 (3).jpg`、`V-115 (1).mp4`），
    批量清理「库侧已经没了」的文件时，名字匹配会把还活着的那几条一起摘掉
    （实测：277 个目标摘了 284 条记录）。按 `to` 精确摘才是安全的。

    tos: 媒体库侧的绝对路径列表（`files[].to`）。库里还在的会顺手删掉。
    返回 {ok, removed:[{from,to}], kept, target, empty}；empty=True 表示这条
    记录空了，由调用方决定要不要连种子一起清（这里绝不擅自删种子）。
    """
    want = {os.path.normpath(str(t)) for t in (tos or []) if str(t or "").strip()}
    if not want:
        return {"ok": False, "error": "没有指定要摘的文件"}
    _ok, _why = _save_ready("按路径清理")
    if not _ok:
        return {"ok": False, "error": _why, "saved": False}
    removed, errs, empty, foreign, shared = [], [], False, [], []
    with _lock:
        key = find_key(src)
        rec = _state["organized"].get(key) if key else None
        if not isinstance(rec, dict):
            return {"ok": False, "error": "找不到这条入库记录"}
        files = list(rec.get("files") or [])
        rest, drop_list = [], []
        _dlidx3 = {"v": None}      # ★ C4：同一条记录只走一遍下载目录
        for f in files:
            to = str(f.get("to") or "")
            if not to or os.path.normpath(to) not in want:
                rest.append(f)
                continue
            _ex = _exists_soft(to)
            if _ex is None:
                # ★ `os.path.isfile()` 内部把 OSError 吞掉返回 False —— 读不了的时候
                #   它会说「不存在」，于是记录被摘掉、文件却还在盘上（就成了「库里有、
                #   没人认领」）。读不了必须停下：这条不摘。
                errs.append(f"{os.path.basename(to)}: 读不了（挂载/磁盘问题），这条先不摘")
                rest.append(f)
                continue
            if _ex is True:
                # ★ 2026-11-21（第三十八轮）：库里那份被换成了别的文件时，
                #   `to` 还在、但我们那条链接早没了 —— 按路径 os.remove() 删的是
                #   别人的片子。记录照摘（我们确实不再跟踪它），文件留着。
                _frm3 = str(f.get("from") or "")
                if _dlidx3["v"] is None and _frm3 and not os.path.isfile(
                        os.path.join(key, _frm3)):
                    _dlidx3["v"] = _dl_index(key)
                dl_here = _dl_locate(key, _frm3, _dlidx3["v"])
                if _shared_to(to, key):
                    shared.append({"to": to,
                                   "why": "还有别的记录在跟踪这个文件，没有删除"})
                elif _foreign_link(to, dl_here):
                    foreign.append({"to": to,
                                    "why": "库里那份已被换成别的文件（同名不同一份），没有删除"})
                else:
                    try:
                        os.remove(to)
                    except OSError as exc:
                        # 删不掉就留着：记录不能和磁盘对不上
                        errs.append(f"{os.path.basename(to)}: {exc}")
                        rest.append(f)
                        continue
            drop_list.extend(_drop_names(f))
            removed.append({"from": f.get("from"), "to": to})
        if not removed:
            return {"ok": False, "error": "没有匹配到要摘的文件（记录里可能已经没有了）"}
        rec["files"] = rest
        # dropped 名单照旧要写：不写的话下一轮 _topup_entry 会把链接建回来
        rec["dropped"] = sorted(set(list(rec.get("dropped") or []) + drop_list) - {""})
        _fset = {os.path.normpath(str(x.get("to") or "")) for x in foreign}
        _tgt_foreign = os.path.normpath(str(rec.get("target") or "")) in _fset
        if _tgt_foreign or _exists_soft(rec.get("target") or "") is False:
            rec["target"] = next((str(f.get("to")) for f in rest
                                  if f.get("to") and _exists_soft(f["to"]) is True), "")
        rec["ts"] = time.time()
        _state["organized"][key] = rec
        _sv = {}
        _save_after(_sv, "按路径清理")
        empty = not rest
    try:
        notify_jellyfin(force=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[organizer] 清理后通知 Jellyfin 失败: {exc}", flush=True)
    print(f"[organizer] 按路径摘除 {len(removed)} 个文件（{src}），记录剩余 {len(rest)} 个",
          flush=True)
    if foreign:
        print(f"[organizer] 其中 {len(foreign)} 个库内文件已被换成别的文件，"
              f"只摘记录、没有删文件", flush=True)
    if shared:
        print(f"[organizer] 其中 {len(shared)} 个库内文件还有别的记录在跟踪，"
              f"只摘记录、没有删文件", flush=True)
    out = {"ok": True, "removed": removed, "kept": len(rest),
           "target": rec.get("target") or "", "empty": empty,
           "saved": bool(_sv.get("saved"))}
    if not _sv.get("saved"):
        out["save_error"] = _sv.get("save_error")
    if errs:
        out["failed"] = errs
    if foreign:
        out["foreign"] = foreign
    if shared:
        out["shared"] = shared
    return out


def dead_entries():
    """记录里「库侧和下载侧都没了」的条目（只读）。

    这是多轮回收之后留下来的账：文件早就不在盘上，名字还留在 `files[]` 里。
    不清掉的话面板数字虚高、补集逻辑会反复尝试、qB 那边也一直报「文件缺失」。

    返回 [{src, key, to, from, hash}]。判据（两条都满足才算死条目）：
      1. `to` 不存在；
      2. 下载区也找不到（先按 `key/from` 直拼，再按 basename 在下载树里**唯一**匹配）。
    源还在的那些属于「可回收」（`missing_files`），绝不在这里返回 —— 两条通道
    的判据必须互斥，否则删源的事会被当成只是记账。
    """
    out = []
    now = time.time()
    if not _media_root_alive():
        _guard_warn("所有媒体库盘都不可访问，本轮不做死条目检查")
        return out
    disk_online = {d["id"]: _disk_alive(d["id"]) for d in DISKS}
    paths = lib_paths()             # 同上：一次 walk，别逐条 stat
    for key, rec in _org_items():
        if not isinstance(rec, dict) or not rec.get("ok") or not key:
            continue
        if now - (rec.get("ts") or 0) < STALE_GRACE:
            continue
        files = [f for f in (rec.get("files") or []) if isinstance(f, dict)]
        if not files:
            continue
        targets = _media_targets(rec)
        if skip_unknown_disk(([key] if key else []) + list(targets), disk_online)[0]:
            continue                    # 有盘离线 → 整条跳过
        gone = [f for f in files if not _exists_any(str(f.get("to") or ""), paths)]
        if not gone:
            continue
        if len(gone) >= len(files):
            # 整条都没了 → 那是 _detect_stale 的活（它连种子一起清，另有熔断）。
            # 这条规则让两条通道的判据互斥：这里只处理「删了一部分」的记录。
            continue
        idx = None                  # 一条记录里只走一遍目录（见 _dl_locate 的 idx）
        for f in gone:
            to = str(f.get("to") or "")
            frm = str(f.get("from") or os.path.basename(to))
            if idx is None and not os.path.isfile(os.path.join(key, frm)):
                idx = _dl_index(key)
            dl = _dl_locate(key, frm, idx)
            if not dl:
                if idx is None:
                    idx = _dl_index(key)
                cand = idx.get(os.path.basename(frm)) or []
                if len(cand) == 1:
                    dl = cand[0]
            if dl and os.path.isfile(dl):
                continue                # 源还在 → 交给 missing_files 去回收
            out.append({"src": rec.get("src") or os.path.basename(key), "key": key,
                        "to": to, "from": frm, "hash": (rec.get("hash") or "").lower()})
    return out


def prune_dead_files(src, dry_run=False):
    """把记录里「库侧和下载侧都没了」的文件条目摘掉 —— 记录保留，活文件一个不动。

    为什么需要它：一条记录里常有一批文件被删干净了（用户自己删的、或者清理重复
    副本），而记录仍给每个文件挂着一个不存在的路径。它们既不能「回收」（源文件
    早没了），也不是整条失联（同一条记录还有几百个活文件），于是只剩两个坏选择：
    留着当噪声（每轮对账都要重新算一遍），或者把整条记录删掉（连活文件一起变成
    孤儿）。这里给出第三个：只摘空账。

    边界（与 dead_entries 的判据一致）：
      · to 在盘上（或整树索引里）→ 活文件，保留；
      · to 不在、但下载区还找得到源 → 那是「可回收」，留给 reclaim，保留；
      · 两边都没有 → 摘掉；
      · 整条记录全是空账时拒绝：那属于「整条失联」，该走删除，这里绝不把记录摘空。
    返回 {"ok": bool, "pruned": n, "left": m, "error"/"msg": str}。
    """
    key = find_key(str(src or "").strip())
    if not key:
        return {"ok": False, "pruned": 0, "left": 0, "error": "没找到这条记录"}
    snap = _SNAP["organized"].get(key)
    if not isinstance(snap, dict):
        return {"ok": False, "pruned": 0, "left": 0, "error": "没找到这条记录"}
    files = list(snap.get("files") or [])
    if not files:
        return {"ok": False, "pruned": 0, "left": 0,
                "error": "这条记录里没有文件清单"}
    # ★ 判定在锁外做：lib_paths() 与 _dl_index() 都可能走一遍目录（9p 上几秒），
    #   拿 _lock 干这个会把主循环和读接口一起卡住 —— 只把「改账 + 落盘」放进锁里。
    paths = lib_paths()                 # 一次 walk 的路径集合（逐条 stat 太慢）
    idx = None                          # 下载区索引：一次判定只走一遍（见 _dl_locate）
    dead_ids, alive = set(), 0
    for f in files:
        if not isinstance(f, dict):
            alive += 1
            continue
        to = str(f.get("to") or "")
        if to and _exists_any(to, paths):
            alive += 1                  # 库内还在 → 活文件
            continue
        frm = str(f.get("from") or os.path.basename(to))
        if frm:
            if idx is None:
                idx = _dl_index(key)
            dl = _dl_locate(key, frm, idx)
            if dl and os.path.isfile(dl):
                alive += 1              # 源还在 → 交给 reclaim（它自己会再确认）
                continue
        dead_ids.add((to, frm))
    if not dead_ids:
        return {"ok": True, "pruned": 0, "left": alive, "msg": "没有空账可摘"}
    if not alive:
        return {"ok": False, "pruned": 0, "left": len(files),
                "error": "这条记录整条都没了，摘空账会把记录清空 —— 请用「删除」"}
    if dry_run:
        # 只报「能摘多少」，一个字节都不改：接口默认就是 dry_run，
        # 盘坏过之后用户最想知道的是「会动多少」，而不是先动完再问。
        return {"ok": True, "dry_run": True, "pruned": len(dead_ids),
                "left": alive, "msg": "可摘 %d 条空账（还没动）" % len(dead_ids)}
    with _lock:
        rec = _state.get("organized", {}).get(key)
        if not isinstance(rec, dict):
            return {"ok": False, "pruned": 0, "left": 0, "error": "没找到这条记录"}
        keep, dead = [], 0
        for f in (rec.get("files") or []):
            if isinstance(f, dict):
                pair = (str(f.get("to") or ""),
                        str(f.get("from") or os.path.basename(str(f.get("to") or ""))))
                if pair in dead_ids:
                    dead += 1
                    continue
            keep.append(f)
        if not dead:
            return {"ok": True, "pruned": 0, "left": len(keep), "msg": "没有空账可摘"}
        if not keep:
            return {"ok": False, "pruned": 0, "left": len(rec.get("files") or []),
                    "error": "这条记录整条都没了，摘空账会把记录清空 —— 请用「删除」"}
        rec["files"] = keep
        rec["pruned_at"] = time.time()
        rec["pruned_n"] = int(rec.get("pruned_n") or 0) + dead
        _save_state()
    print("[organizer] 摘掉 %d 条空账（记录还在，剩 %d 个活文件）：%s"
          % (dead, len(keep), os.path.basename(key)), flush=True)
    return {"ok": True, "pruned": dead, "left": len(keep)}


def ep_restore(src, names, ready=None):
    """把之前摘掉的集放回媒体库（从 dropped 名单移除并立刻补链）。

    ready: 已确认「文件本身是完整的」的那部分文件名。给了就只补这几条并跳过
    整条种子的「还在下载」闸门 —— 否则一个 197 集的种子正在补集时，用户
    「收回」早就下完的那一集也得干等两小时。
    """
    names = _ep_names(names)
    if not names:
        return {"ok": False, "error": "没有指定要恢复的集"}
    relinked, freed = False, 0
    with _lock:
        key = find_key(src)
        rec = _state["organized"].get(key) if key else None
        if not isinstance(rec, dict):
            return {"ok": False, "error": "找不到这条入库记录"}
        before = len(rec.get("dropped") or [])
        # 按归一化键清：同一集在下载区/库里名字不同（点 vs 空格），只按字面比
        # 会留下另一种形态，`_topup_entry` 见到它仍然跳过，补链白做。
        keys = {_name_key(n) for n in names}
        rec["dropped"] = [d for d in (rec.get("dropped") or [])
                          if d not in names and os.path.basename(d) not in names
                          and _name_key(d) not in keys]
        freed = before - len(rec["dropped"])
        if freed:
            rec["ts"] = time.time()
            _state["organized"][key] = rec
            _save_state()
    if not freed:
        return {"ok": False, "error": "这几集不在「已移出」名单里"}
    # ★ 补链必须放在锁外：_per_file_targets 会打 TMDB，锁内做网络
    #   调用会把整个扫描线程卡住（这条红线在 _lock 上已经踩过一次）。
    try:
        if ready:
            new = _topup_entry(key, rec, only=ready, allow_busy=True)
        else:
            new = _topup_entry(key, rec)
    except Exception as exc:  # noqa: BLE001
        print(f"[organizer] 恢复补链失败 {src}: {exc}", flush=True)
        new = None
    if new:
        with _lock:
            # ★ 补链期间这条记录可能已经被删掉了（另一个标签页点「删除」）。
            #   原来无条件写回，等于把刚删掉的记录复活成一条「跟踪 3 个文件、
            #   盘上一个都没有」的幽灵 —— 界面看着有条目，点进去全是空的。
            kept = key in _state["organized"]
            if kept:
                _state["organized"][key] = new
                _save_state()
        if kept:
            relinked = True
            try:
                notify_jellyfin(force=True)
            except Exception:  # noqa: BLE001
                pass
            return {"ok": True, "freed": freed, "relinked": relinked}
        # 记录没了：把这次刚建出来的库内链接撤掉（只撤 to，绝不动下载区那份）
        keys = {_name_key(n) for n in names}
        undone = 0
        for f in (new.get("files") or []):
            nm = str(f.get("from") or "")
            if _name_key(nm) not in keys and _name_key(os.path.basename(str(f.get("to") or ""))) not in keys:
                continue
            to = str(f.get("to") or "")
            if to and os.path.isfile(to):
                try:
                    os.unlink(to)
                    undone += 1
                except OSError:
                    pass
        print(f"[organizer] 「{src}」在收回过程中被删掉了，已撤销刚建的 {undone} 个链接",
              flush=True)
        return {"ok": False, "freed": freed, "relinked": False,
                "error": "这条记录刚被删掉了（可能另一个标签页在删除），收回已取消"}
    return {"ok": True, "freed": freed, "relinked": relinked}


def _drop_tmdb_cache(names):
    """把某几个名字的 TMDB 识别缓存清掉（含「识别过但没结果」的空结果）。

    空 dict 是「查过、没命中」的标记，不清掉的话「重新识别」会直接拿到同一个
    空结果，看起来像「重试了但依然认不出」。返回清掉的条数。

    ★ key 规则必须和 `_tmdb_show` / `_tmdb_movie` 完全一致
      （非单词字符全剥掉 + 小写），否则清了等于没清。
    """
    keys = {re.sub(r"[^\w]+", "", (n or "").lower()) for n in names if n}
    keys.discard("")
    # ★ 电影缓存 key 带 "mv:" 前缀（_tmdb_movie 写的是 "mv:" + norm），TV 是裸
    #   key。以前这里只生成裸 key，`k in keys` 对电影恒为 False —— 「重新识别」
    #   清不掉电影的负缓存，TMDB 恢复后照样命中当年那条 {"_v":2} 直接返回 None，
    #   用户看到的就是「重新识别了仍然认不出」。两种 key 一起清。
    keys |= {"mv:" + k for k in keys}
    hit = [k for k in list(_tmdb_cache) if k in keys and k]
    with _lock:
        for k in hit:
            _tmdb_cache.pop(k, None)
        if hit:
            try:
                _save_tmdb_cache()
            except (OSError, ValueError):
                pass
    return len(hit)


def _reidentify_from_media(key, rec, media_files, sync=False):
    """当 downloads/ 原始下载源已被删除或迁入做种仓库，但 media/ 硬链接完好时，
    直接基于媒体库现存文件重跑 TMDB 识别、重写 NFO 与封面，并按需纠正目录。
    必须在持有 _lock 的上下文中调用。
    """
    global _tmdb_fail_until
    cat = rec.get("category") or DEFAULT_CAT
    kind = rec.get("kind") or resolve_kind(cat)
    old_target = rec.get("target") or media_files[0]
    name = os.path.basename(key or rec.get("src") or old_target)
    probes = [name] + [os.path.basename(p) for p in media_files[:20]]
    cleared = _drop_tmdb_cache(probes)
    _tmdb_fail_until = 0.0

    meta = None
    if kind == "tv":
        ep = parse_episode(name)
        show_q = (ep.get("show") or "").strip() if isinstance(ep, dict) else ""
        if not show_q:
            ep2 = parse_episode(os.path.basename(media_files[0]))
            show_q = (ep2.get("show") or "").strip() if isinstance(ep2, dict) else ""
        if not show_q:
            show_q = name
        tm = _tmdb_tv(show_q)
        if tm and tm.get("title"):
            meta = {
                "title": _safe_name(tm["title"]),
                "year": tm.get("year") or "",
                "original": tm.get("original") or "",
                "tmdb_id": tm.get("tmdb_id") or "",
                "kind": "tv",
            }
    elif kind == "movies":
        tm = _tmdb_movie(name)
        if not tm and media_files:
            tm = _tmdb_movie(os.path.basename(media_files[0]))
        if tm and tm.get("title"):
            meta = {
                "title": _safe_name(tm["title"]),
                "year": tm.get("year") or "",
                "original": tm.get("original") or "",
                "tmdb_id": tm.get("tmdb_id") or "",
                "kind": "movies",
            }
    else:
        return {"ok": False, "error": f"当前类型（{kind}）不支持无下载源重新识别"}

    if not meta or not meta.get("title"):
        return {
            "ok": False,
            "cleared_cache": cleared,
            "error": "基于媒体库现存文件重新识别未匹配到 TMDB 元数据（TMDB 可能不可达或片名无法匹配）",
        }

    # 定位 NFO 根目录：剧集在「剧名/」（跳过 Season XX），电影在「片名 (年份)/」
    nfo_dir = os.path.dirname(old_target)
    if kind == "tv" and re.match(r"(?i)^season\s*\d+$", os.path.basename(nfo_dir)):
        nfo_dir = os.path.dirname(nfo_dir)

    _write_nfo(nfo_dir, meta)
    _save_local_poster(nfo_dir, meta)

    rec["meta"] = meta
    rec["ts"] = time.time()
    rec.pop("naming", None)
    _state["organized"][key] = rec
    _save_state()

    if sync:
        try:
            jf_sync_meta(rec)
        except Exception:  # noqa: BLE001
            notify_jellyfin(force=True)
    else:
        notify_jellyfin()

    return {
        "ok": True,
        "from_media": True,
        "cleared_cache": cleared,
        "old_target": old_target,
        "new_target": rec.get("target") or old_target,
        "meta": meta,
        "msg": f"已基于媒体库现存文件重新识别为「{meta['title']}」并刷新元数据",
    }


def reidentify(src, sync=False):
    """重新识别一条已入库记录：重新跑识别链 → 建规范目录 → 摘掉旧链接。

    `sync=True` 时，成功后再点名让 Jellyfin 重刮这一条并核对结果（见
    jf_sync_meta）。默认关：自动重试线程（_reid_scan_loop）也走这个函数，
    那里一次最多 3 条，每条都等 Jellyfin 十几秒会把主循环拖垮；自动重试的场景
    是「原来没认出来、现在认出来了」，目录名必然变，Jellyfin 建新条目时就会读
    新 nfo，本来就跟得上。只有用户手点的两处（重新识别 / 手动识别）需要 sync。

    为什么要这个入口：入库那一刻 TMDB 恰好不可用（超时/冷却），
    meta 就是空的，文件按原名平铺进库根，既没有「片名 (年份)/」目录也没有
    nfo，Jellyfin 只能显示一个乱名字。而 organize_entry 遇到「已在 organized
    里」直接返回 None，/api/organize 又只重扫**未入库**的条目 —— 原本只能
    手动删了重下。这个函数补的就是那个洞。

    执行顺序刻意是「先建新的，再删旧的」：
      成功 → 新链接建好后才删旧链接，中间任何一步失败，旧文件都还在原处；
      失败 → 记录原样写回，磁盘零变化，可以反复重试。
    绝不先删后建 —— 那样识别再失败一次，条目就变成「记录在、文件没了」的幽灵。

    只动媒体库（record 里明确列出的 to 路径 + 只剩附属文件的空壳目录），
    下载源文件一个字节都不碰，qB 那边也完全无感。
    """
    with _lock:
        key = find_key(src)
        rec = _state["organized"].get(key) if key else None
        if not rec:
            return {"ok": False, "error": "未找到该条目的入库记录"}
        if not key or not os.path.exists(key):
            # 兜底：下载源已删或已迁入做种仓库（vault），但媒体库硬链接文件完好 → 直接基于媒体库现存文件重识别！
            existing_media = [
                f.get("to") for f in (rec.get("files") or [])
                if isinstance(f, dict) and f.get("to") and os.path.exists(f["to"])
            ]
            if not existing_media and rec.get("target") and os.path.exists(rec["target"]):
                existing_media = [rec["target"]]
            if not existing_media:
                return {"ok": False, "error": "下载源与媒体库文件均已不在磁盘上，无法重新识别（请重新下载）"}
            return _reidentify_from_media(key, rec, existing_media, sync=sync)
        if not _entry_ready(key):
            return {"ok": False, "error": "下载源还没下完，稍后再试"}

        cat = rec.get("category") or DEFAULT_CAT
        old_files = {f.get("to") for f in (rec.get("files") or []) if f.get("to")}
        if not old_files and rec.get("target"):
            old_files = {rec["target"]}
        old_target = rec.get("target") or ""
        had_meta = bool(rec.get("meta"))
        tries = int(rec.get("reid_tries") or 0)
        name = os.path.basename(key)

        # 识别链要重跑，两处状态必须先清：
        #   ① TMDB 缓存里这条的空结果（否则永远拿到同一个「认不出」）
        #   ② _tmdb_fail_until 冷却（上次 TMDB 不可达留下的，不清就静默返回 None）
        probes = [name] + [os.path.basename(p) for p in (_real_files(key) or [])]
        cleared = _drop_tmdb_cache(probes)
        global _tmdb_fail_until
        _tmdb_fail_until = 0.0

        # 从注册表里摘掉，organize_entry 才会真的重新处理（否则它直接返回 None）
        _state["organized"].pop(key, None)
        try:
            # other 兜底目录的记录重跑识别时也允许反推：入库那会儿 TMDB 恰好
            # 挂了才落到 other 的条目，「重新识别」就是它们的救援通道。
            new_rec = organize_entry(key, cat, infer_kind=(cat == "other"))
            err = ""
        except Exception as exc:  # noqa: BLE001
            new_rec, err = None, f"{type(exc).__name__}: {exc}"

        if not new_rec:
            # 失败：记录写回，磁盘上旧链接还完好，等于什么都没发生。
            # 同时记一笔退避时间，自动重试不会每轮都去敲 TMDB。
            rec["reid_tries"] = tries + 1
            rec["reid_next"] = time.time() + REID_BACKOFF[min(tries, len(REID_BACKOFF) - 1)]
            _state["organized"][key] = rec
            _save_state()
            return {"ok": False, "cleared_cache": cleared,
                    "error": err or "重新识别仍失败（TMDB 可能不可达，或这条确实没有可匹配的元数据）"}

        # ★ 安全闸：新链接必须真的落盘，才允许往下走（删旧链接）。
        # hardlink 在「同目录已有同 inode 文件」时会返回 exists 却不建新名字，
        # 这种时候 new_rec["target"] 指向一个不存在的路径。以前这里没校验，
        # 删掉旧链接后 target 就空了，接着 check_stale 判「媒体库文件被外部删除」，
        # 连锁把种子的**下载文件**也删了 —— 真实事故，10G 电影没了。
        new_target = new_rec.get("target") or ""
        missing = [f.get("to") for f in (new_rec.get("files") or [])
                   if f.get("to") and not os.path.exists(f["to"])]
        if not new_target or not os.path.exists(new_target) or missing:
            _state["organized"][key] = rec      # 回滚：旧文件、旧记录都还完好
            _save_state()
            return {"ok": False,
                    "error": "新链接没有真正生成（目标路径不存在），已保留原文件与记录。"
                             "请检查磁盘空间 / 挂载状态后重试"}

        # ★ 降级保护：旧记录已经识别成功（有 meta）、旧文件也还在，这次却认不
        # 出来了 —— 说明是识别链这一次没走通（TMDB 超时 / 网络抖动 / 词条不匹配），
        # 拿「发布名」当剧名建了个新目录。这不是修复，是把好数据改坏：
        # 实测 `凡人修仙传.A.Record.of.Mortal's.Journey...` 被重识别成
        # `凡人修仙传 A Record of Mortal s Journey tommortality` 这么一部「新剧」，
        # 正确目录里的 E195 被摘走，Jellyfin 里那集直接消失。
        # 判据只在「旧的好、新的差」时触发；纯链接重建（旧 target 已不存在）
        # 不受影响，那种情况本来就该重建。
        if had_meta and not new_rec.get("meta") and os.path.exists(old_target):
            _new_files = {f.get("to") for f in (new_rec.get("files") or []) if f.get("to")}
            # ★ 必须是「所有盘」的边界：以前这里用 CAT_DIRS（只含 d1），
            #   在 d2 上会顺着空目录一路 rmdir 到 /data/d2/media，把整个
            #   Jellyfin 库根删掉（2026-11-03 同一类事故）。delete_entries /
            #   _prune_empty_dirs 早就改成 all_media_roots()，这里是漏改的一处。
            roots = protected_media_roots()
            for p in _new_files - old_files:
                try:
                    if os.path.exists(p):
                        os.remove(p)
                    d = os.path.dirname(p)
                    while d and d not in roots and os.path.isdir(d) and _only_aux(d):
                        os.rmdir(d)
                        d = os.path.dirname(d)
                except OSError:
                    pass
            _state["organized"][key] = rec      # 记录原样写回，磁盘恢复原状
            _save_state()
            return {"ok": False, "cleared_cache": cleared,
                    "error": "重新识别结果不如原来（这次没能识别出元数据），"
                             "已保持原状，原目录与文件未改动"}

        # 「能入库」不等于「识别成功」：认不出的时候 organize_entry 照样会返回
        # 一条原样平铺的记录（ok=True、没有 meta）。这种情况要让退避生效，
        # 否则每一轮都会重试，把 TMDB 打爆，日志也刷屏。
        identified = not _needs_reid(new_rec)
        new_rec["reid_tries"] = tries + 1
        if not identified:
            new_rec["reid_next"] = time.time() + REID_BACKOFF[min(tries, len(REID_BACKOFF) - 1)]
        _state["organized"][key] = new_rec
        _save_state()

        # 新链接已就位，才动手摘旧的。同 inode 的两个目录项互不影响，
        # 新路径和旧路径恰好相同时 hardlink() 会返回 exists，两者是同一个文件。
        new_files = {f.get("to") for f in (new_rec.get("files") or []) if f.get("to")}
        stale = [p for p in old_files if p and p not in new_files]
        removed = []
        for p in stale:
            try:
                if os.path.exists(p):
                    os.remove(p)
                    removed.append(p)
            except OSError:
                pass

        # 回收被摘空的目录（最多两级，绝不碰 media/movies 这类库根）。
        # 旧路径和新路径常常同在「片名 (年份)/」下，这时目录不空，不会误删。
        # ★ 多盘：必须覆盖**所有盘**的 kind 根 + 各盘 media 根，否则删掉某盘最后一条
        #   记录时，会顺着空目录上溯把 /data/dN/media/<kind> 整个删掉（2026-11-03 实测
        #   /data/d2/media/tv 消失，Jellyfin 的 /media/d2/tv 从此静默扫不到）。
        #   CAT_DIRS 只含 d1 的 6 个根，单盘时够用，多盘就是漏洞。
        cat_roots = structural_roots()
        for p in removed:
            folder = os.path.dirname(p)
            for _ in range(2):
                if not folder or folder in cat_roots or not os.path.isdir(folder):
                    break
                if not _only_aux(folder):
                    break
                try:
                    _fsdel_note(folder, f"重新识别后回滚目录（{name}）")
                    shutil.rmtree(folder, ignore_errors=True)
                except OSError:
                    break
                folder = os.path.dirname(folder)

    notify_jellyfin(force=True)
    if removed:
        # 摘掉的旧链接在 Jellyfin 里可能还挂着条目（改名/换目录都会产生），
        # 刷新之后再主动清一次，避免「点进去报错」的幽灵
        schedule_jf_purge(reason=f"重识别 {name}")
    out = {"ok": True, "src": name, "category": cat, "kind": new_rec.get("kind"),
           "old_target": old_target, "new_target": new_rec.get("target") or "",
           "removed": removed, "meta": new_rec.get("meta") or {},
           "cleared_cache": cleared, "was_identified": had_meta,
           "identified": identified,
           "improved": bool(new_rec.get("meta")) and not had_meta}
    if sync:
        # 全库刷新只管「发现新文件」，不会重刮路径没变的老条目，所以这里点名
        # 让那一个条目重刮，并回读它的 ProviderIds 核对 —— 前端据此告诉用户
        # 「Jellyfin 也改了」还是「Jellyfin 还没跟上」。
        #
        # ★ 异步：这段要等 Jellyfin 扫到新目录（实测最坏 15.44s，走识别通道再
        #   加 12s），放在请求里同步等就等于让用户干站十几秒。请求线程只做本地
        #   入库，前端拿 `pending` 后轮询 /api/jf/sync 取结论。
        try:
            out["jellyfin"] = jf_sync_meta_async(out["new_target"], out["meta"])
        except Exception as exc:       # noqa: BLE001 —— 同步失败不能影响入库结果
            out["jellyfin"] = {"ok": False,
                               "error": f"{type(exc).__name__}: {exc}"}
    return out


def manual_match(src, tid, kind="movie"):
    """用户手动指定 TMDB 条目：按 id 取权威元数据 → 记进 pending_meta → 重跑入库。

    和「重新识别」的区别：那个是把同一条自动识别链再跑一遍，**名字本身认不出来**
    时跑一百遍结果都一样（TMDB 里搜「哥斯拉-1.0.2023.JPN.1080p.日语.简繁中字」
    永远匹配不上）。这里换成「人来搜、人来选」，id 一旦定下来，剩下的目录名、
    nfo、海报全按这个 id 来。

    为什么只信 id、不接前端传的 title/year：搜索结果里的片名是那一刻的快照，
    而目录名和 nfo 里的 tmdbid 一旦对不上，Jellyfin 会刮成另一部片 —— 这种错
    在库列表里几乎看不出来（片名是对的，海报和简介是别人的）。所以标题、年份、
    原名统统以这次 TMDB 请求返回的为准，前端只说「我选的是哪个 id」。

    失败时走 reidentify 原路返回：记录原样写回、磁盘零变化，可以反复重试。
    """
    src = (src or "").strip().rstrip("/\\")
    tid = str(tid or "").strip()
    if not src:
        return {"ok": False, "error": "缺少 src"}
    if not tid.isdigit():
        return {"ok": False, "error": "TMDB id 必须是数字"}
    k = "tv" if str(kind or "").lower() in ("tv", "tvshows", "series") else "movie"
    data, err = _tmdb_get_json("%s/%s?%s" % (k, tid, _tmdb_qs({"language": "zh-CN"})))
    if err or not isinstance(data, dict):
        return {"ok": False, "error": "取不到 TMDB 条目（%s）" % (err or "返回异常")}
    if data.get("success") is False:
        return {"ok": False, "error": "TMDB 里没有这个条目（id=%s）" % tid}
    title = (data.get("title") or data.get("name") or "").strip()
    if not title:
        return {"ok": False, "error": "这个 TMDB 条目没有标题"}
    orig = (data.get("original_title") or data.get("original_name") or "").strip()
    date = (data.get("release_date") or data.get("first_air_date") or "").strip()
    meta = {"title": _safe_name(title), "year": date[:4],
            "original": _safe_name(orig), "tmdb_id": tid,
            # 这里写的是**媒体库那一层的 kind**（movies / tv），不是 TMDB 的
            # movie/tv：organize_entry 判的就是它，写成 "movie" 会被当电影放进
            # movies 根（对），但 nfo 的根节点与 Jellyfin 库的对应关系也会跟着错。
            "kind": "tv" if k == "tv" else "movies",
            # 手动识别顺手把海报地址带上：入库时落一份 poster.jpg，Jellyfin
            # 刷新时立刻有图，不用等它自己去图片 CDN 下。
            "poster": ("https://image.tmdb.org/t/p/w500" + data["poster_path"])
                      if data.get("poster_path") else ""}

    # ★ 必须在 reidentify 之外先落 pending_meta：reidentify 内部持 _lock，
    #   而 organize_entry 拿 meta 的唯一入口就是 _lookup_meta（按条目名匹配），
    #   所以键必须是 basename(src) —— 与 organize_entry 里的 name 逐字一致。
    set_pending_meta(os.path.basename(src), meta)

    res = reidentify(src, sync=True)
    res["match"] = {"tmdb_id": tid, "kind": k, "title": title, "year": date[:4]}
    if not res.get("ok"):
        # ★ 2026-11-21（第 75 轮）：失败时**必须把刚写进去的 pending_meta 撤掉**。
        #   它是按 basename 归一化存的，而 `_lookup_meta` 还做前后缀兜底匹配 ——
        #   留一个键，若干轮之后可能被**另一条名字相近**的条目吃掉，结果正是这段
        #   注释开头反复警告的那种错配：目录名是 A、nfo 里是 B（片名对、海报简介
        #   是别人的，在库列表里几乎看不出来）。第 75 轮实测：对一个不存在的条目
        #   做手动识别，它会留下 {'根本不存在的条目': {...}} 永久赖在 pending 里。
        with _lock:
            _pending_meta.pop(_norm_key(os.path.basename(src)), None)
            _save_meta()
        res["error"] = res.get("error") or "重新入库失败"
    return res


def _bad_component(name):
    """判断一段名字能不能当文件名/目录名（返回原因，"" = 没问题）。

    ★ 媒体库落在 NTFS 盘上（Docker 里是 /media/dN 的 bind mount），
      但规则校验发生在 Linux 用户态：`a:b` 在 Linux 是合法名字，写进 NTFS
      就成了「数据流」；`CON.mkv` 在 NTFS 是设备名，makedirs/open 直接
      Error 87/267。这些失败都发生在「记录已经写进 organized.json」之后，
      表现就是「移动/改名说成功，盘上没有」。所以先按**最严**的那套挡在前面。
    """
    if not name or not name.strip():
        return "是空名字"
    if any(ord(c) < 32 for c in name):
        return "含控制字符"
    if ":" in name:
        return "含冒号（Windows 盘上会被当成数据流）"
    bad = [c for c in '\\/*?"<>|' if c in name]
    if bad:
        return "含 %s" % " ".join(bad)
    if name != name.rstrip(" ."):
        return "以空格或点结尾（Windows 会把它抹掉）"
    if name.split(".")[0].strip().upper() in _WIN_RESERVED:
        return "是 Windows 保留设备名"
    return ""


def _safe_subdir(subdir, dest_root):
    """校验「目标库下的相对子目录」，返回 (规范化相对路径, 错误)。

    空字符串是合法的 —— 表示直接放库根（用户可能就是想把片子从子目录挪出来）。
    必须挡住 `..` 和绝对路径：这两个能让硬链接跑到媒体库外面去，
    而库外的文件 Jellyfin 看不见、check_stale 又会判「目标消失」直接三向删除。
    """
    s = (subdir or "").strip().replace("\\", "/").strip("/")
    parts = [p for p in s.split("/") if p not in ("", ".")]
    if not parts:
        return "", None
    if any(p == ".." for p in parts):
        return "", "目录名不合法：不能含 .."
    # 每一级都要能真的建在媒体盘上（NTFS）：挡控制字符、冒号、保留名、
    # 结尾点/空格。这些在 Linux 里能 makedirs，一写到媒体盘就 Error 87/267，
    # 而记录已经进了状态 —— 正是「移动失败但界面说成功」的来源之一。
    for p in parts:
        why = _bad_component(p)
        if why:
            return "", f"目录名不合法：{p} {why}"
        if len(p) > 255:
            return "", f"目录名太长：{p[:20]}…（{len(p)} 个字符，上限 255）"
    rel = "/".join(parts)
    real = os.path.abspath(os.path.join(dest_root, rel))
    # ★ 用 os.sep 拼前缀：Windows 下 abspath 回的是反斜杠，写死 "/" 会让
    #   每一级合法子目录都判成「跑出媒体库根了」（Host 跑测试时就是如此）。
    root_abs = os.path.abspath(dest_root).rstrip("/\\")
    if real != root_abs and not real.startswith(root_abs + os.sep):
        return "", "目录名不合法：跑出媒体库根了"
    return rel, None


# 「移动」弹窗里判断用户是不是真想换格式用。必须限定为已知媒体扩展名，
# 不能拿 splitext 的结果当扩展名（`剧名.S01E01` 会被误切）。
_MEDIA_EXT_GUARD = (VIDEO_EXT | AUDIO_EXT | EBOOK_EXT
                    | {".srt", ".ass", ".ssa", ".sub", ".idx", ".sup",
                       ".nfo", ".jpg", ".png", ".webp", ".torrent"})


def _safe_filename(name, old_path):
    """校验新文件名，返回 (文件名, 错误)。

    扩展名强制沿用旧的：改了它播放器按后缀选解码器，mkv 改 mp4 会直接放不出来，
    而文件内容其实一点没变。省掉这个坑，界面也不给改后缀。

    传进来的可以是完整文件名，也可以只是名字主体（前端就是传主体）。
    ★ 不能用 splitext 判断「用户是不是换了扩展名」：`剧名.S01E01` 会被切成
      扩展名 `.S01E01`，正常的剧集改名会被误判成「改格式」直接拒掉。
      所以只认「末尾是另一种**已知媒体**扩展名」这一种情况。
    """
    s = (name or "").strip()
    if not s:
        return os.path.basename(old_path), None
    if "/" in s or "\\" in s or s in (".", ".."):
        return "", "文件名不合法：不能含路径分隔符"
    old_ext = os.path.splitext(old_path)[1]
    low = s.lower()
    if old_ext and low.endswith(old_ext.lower()):
        final = s                        # 已经是完整文件名，原样用
    else:
        for ext in _MEDIA_EXT_GUARD:
            if low.endswith(ext):
                return "", f"扩展名不能改（原文件是 {old_ext}）——改了播放器会认不出格式"
        final = s + old_ext
    why = _bad_component(final)
    if why:
        return "", f"文件名不合法：{why}"
    # ★ 2026-11-21（第四十三轮）：NTFS 单段上限 255 个字符（不是字节）。不提前挡
    #   的话会把 300 字符的名字一路带到 os.link，最后抛 `OSError: [Errno 22]
    #   Invalid argument: '<整条路径>'` —— 报错里把这个长名字重复两遍，Toast 和
    #   日志都被刷满，用户也看不出「是名字太长」。
    if len(final) > 255:
        return "", f"文件名太长（上限 255 个字符，现在 {len(final)} 个）"
    return final, None


def renumber_episodes(src, apply=False, tmdb_id=None):
    """按**下载源文件名**里的集号重排一条记录的季集命名（默认只 dry-run）。

    治的是历史伤：多文件合集入库时，`_per_file_targets` 曾把「集号 > 该季
    集数」的文件一律当绝对集号换算，海贼王 `S21E894` 被写成 `S21E03`。而
    TMDB 第 21 季的集号是 892-1088，没有第 3 集 —— 文件在库里，Jellyfin 却
    显示「未知集」，简介/时长全空。命名判据已在 `_norm_se` 修好，新下载不会
    再错，但已经落错的名字得回填。

    ★ 回填**绝不能手工 mv**：记录里存的还是旧路径，盘上名字一变，下一轮
      `_detect_stale` 就判「库文件被外部删除」，60 秒内连 qB 种子和下载数据
      一起清掉。必须走进程内接口，让它同时改记录。

    做法与 `relocate` 同源，只是按文件粒度批量做：
      ① 每个视频用 `from`（源文件名）解析季集 → `_norm_se` 归一（与入库同一判据）
      ② 只建**新硬链接**（同 inode，不复制数据）
      ③ 校验全部存在 → ④ 改记录并落盘 → ⑤ 最后才摘旧链接
    任何一步失败都回滚新链接、记录保持原样。

    `apply=False` 只返回映射表，不动磁盘。
    """
    with _lock:
        key = find_key(src)
        rec = _state["organized"].get(key) if key else None
        if not rec:
            return {"ok": False, "error": "未找到该条目的入库记录"}
        tid = tmdb_id or (rec.get("meta") or {}).get("tmdb_id")
        entries = [f for f in (rec.get("files") or []) if f.get("to")]
        if not entries:
            return {"ok": False, "error": "这条记录里没有文件"}

        plan, skipped, conflicts = [], [], []
        targets = set()
        for f in entries:
            old = f["to"]
            ext = os.path.splitext(old)[1].lower()
            if ext not in VIDEO_EXT:
                continue
            disp = f.get("from") or os.path.basename(old)
            # 源文件名里的季集才是权威 —— 记录里的名字正是可能被改错的那一份
            pe = parse_episode(disp)
            a, b = pe.get("ep_start"), pe.get("ep_end")
            s = pe.get("season")
            if a is None or b is None or a != b or s is None:
                skipped.append(os.path.basename(old))
                continue
            try:
                ns, ne = _norm_se(tid, int(s), int(a))
            except (TypeError, ValueError):
                skipped.append(os.path.basename(old))
                continue
            base = os.path.basename(old)
            newbase = re.sub(r"(?i)S\d{1,2}E\d{1,4}",
                             f"S{ns:02d}E{ne:02d}", base, count=1)
            if not newbase or newbase == base:
                continue
            new = os.path.join(os.path.dirname(old), newbase)
            if os.path.abspath(new) == os.path.abspath(old):
                continue
            low = new.lower()
            if low in targets or (os.path.exists(new)
                                  and os.path.abspath(new) != os.path.abspath(old)):
                conflicts.append({"to": newbase, "from": base})
                continue
            targets.add(low)
            plan.append({"entry": f, "old": old, "new": new,
                         "from_name": base, "to_name": newbase,
                         "src_ep": int(a), "cur_ep": ne})
        if conflicts:
            return {"ok": False,
                    "error": f"有 {len(conflicts)} 个目标名已被占用，先人工确认",
                    "conflicts": conflicts}
        if not plan:
            return {"ok": True, "changed": 0, "skipped": skipped,
                    "note": "没有需要改名的文件"}

        if not apply:
            return {"ok": True, "dry_run": True, "changed": len(plan),
                    "skipped": skipped,
                    "plan": [{"from": p["from_name"], "to": p["to_name"],
                              "dir": os.path.dirname(p["new"])} for p in plan]}

        # ① 建新链接。失败就把这次建的全摘掉，一个字节都不动旧的。
        linked = []
        for p in plan:
            old, new = p["old"], p["new"]
            base = old if os.path.exists(old) else ""
            if not base and os.path.isdir(key):
                cand = os.path.join(key, os.path.basename(old))
                if os.path.exists(cand):
                    base = cand
            if not base:
                for x in linked:
                    try:
                        os.remove(x["new"])
                    except OSError:
                        pass
                return {"ok": False,
                        "error": f"找不到可链接的宿主：{p['from_name']}（已回滚）"}
            why = {}
            try:
                os.makedirs(os.path.dirname(new), exist_ok=True)
                state = hardlink(base, new, force=True, why=why)
            except OSError as exc:
                for x in linked:
                    try:
                        os.remove(x["new"])
                    except OSError:
                        pass
                return {"ok": False,
                        "error": f"{type(exc).__name__}: {exc}（{p['to_name']}，已回滚）"}
            if state == "failed":        # 链接根本没建出来：整批回滚
                for x in linked:
                    try:
                        os.remove(x["new"])
                    except OSError:
                        pass
                return {"ok": False,
                        "error": f"建链接失败（{os.path.basename(new)}），已回滚："
                                 f"{why.get('error') or '原因见日志'}"}
            if state == "conflict":      # 目标名被别人占着：整批回滚，别改成指向别人
                for x in linked:
                    try:
                        os.remove(x["new"])
                    except OSError:
                        pass
                return {"ok": False,
                        "error": f"目标名已经被另一个文件占着：{p['to_name']}（已回滚）"}
            if not os.path.exists(new):
                for x in linked:
                    try:
                        os.remove(x["new"])
                    except OSError:
                        pass
                return {"ok": False, "error": f"新链接没建成：{p['to_name']}（已回滚）"}
            linked.append({"old": old, "new": new, "state": state})

        # ② 记录落盘。摘旧链接之前必须先落盘：万一这里之后崩了，下一轮
        #    _detect_stale 看到的是「新路径存在」，不会误判外部删除。
        by_old = {os.path.abspath(x["old"]): x["new"] for x in linked}
        for f in rec.get("files") or []:
            p = os.path.abspath(f.get("to") or "")
            if p in by_old:
                f["to"] = by_old[p]
        if rec.get("target") and os.path.abspath(rec["target"]) in by_old:
            rec["target"] = by_old[os.path.abspath(rec["target"])]
        rec["ts"] = rec.get("ts") or time.time()
        rec["renumbered_at"] = time.time()
        if key:
            _state["organized"][key] = rec
        _save_state()

        # ③ 最后摘旧链接（nlink 从 3 回到 2：下载区 + 媒体库）
        removed, failed = 0, []
        for x in linked:
            try:
                os.remove(x["old"])
                removed += 1
            except OSError as exc:
                failed.append(f"{os.path.basename(x['old'])}: {exc}")
        print(f"[organizer] 集号回填 {removed}/{len(linked)} 个文件"
              + (f"，{len(failed)} 个旧链接没删掉" if failed else ""), flush=True)
        try:
            notify_jellyfin(force=True)
        except Exception:       # noqa: BLE001
            pass
        return {"ok": True, "changed": removed,
                "skipped": skipped,
                "failed": failed,
                "total": len(linked),
                "sample": [{"from": p["from_name"], "to": p["to_name"]}
                           for p in plan[:5]]}


def _relocate_impl(src, kind=None, cat=None, subdir=None, filename=None, preserve=False):
    """把一条已入库记录整体换到另一个媒体类型根下（例：other → adult）。

    场景：入库时分类没注册（或分类映射改过），文件落在 media/other ——
    Jellyfin 里根本没有这个库，等于「下载成功但看不见」。重下几十 GB 不值当，
    这里就地迁移：

      ① 按新 kind 的库根算新路径：保留原文件名与相对子目录结构
         （重命名规则不重跑 —— 成人区故意不识别，movie 的「片名 (年份)/」也
          不该在 kind 之间被搬来搬去）
      ② 先从**现有媒体库文件**建新硬链接（同 inode，零拷贝零磁盘开销），
         旧文件不在了才回落到下载源
      ③ 校验每个新路径真的存在，才摘旧链接、改记录

    顺序同样是「先建后删」，任何一步失败都回滚记录、磁盘不留半成品。
    ★ 绝不手改 organized.json：进程持有内存快照，磁盘与内存不一致会被
      check_stale 判成「外部删除」，连 qB 种子带下载源一起删掉（E187 事故）。

    除了换库，还能手动指定落点（前端「移动」弹窗走的就是这条路）：

      - `subdir`：目标库下的相对目录，如 `我的收藏` 或 `凡人修仙传/Season 01`。
        `None` = 保持原有相对路径（换库时目录与文件名原样跟着走，默认行为）；
        `""`   = 直接放库根。
      - `filename`：**主文件**的新文件名，扩展名必须与原文件一致。
        只作用于 `rec["target"]` 那条主文件，同一记录里的其他文件（整季包、
        花絮）保留原名，避免一次改名把 12 集改成同一个名字。

    两个都传 `None` 时，行为与只有 kind 参数时完全一致。
    """
    with _lock:
        key = find_key(src)
        rec = _state["organized"].get(key) if key else None
        if not rec:
            return {"ok": False, "error": "未找到该条目的入库记录"}

        new_kind = (kind or "").strip() or resolve_kind(cat or rec.get("category") or "")
        if new_kind not in KIND_DIRS:
            return {"ok": False, "error": f"未知的媒体类型：{new_kind}"}
        # ★ 多盘（2026-11-05）：库根必须跟着**条目当前所在的盘**走。
        #   kind_dir() 恒返回 d1 的库根，d2 上的条目会被搬到 d1 —— 硬链接跨卷
        #   直接 EXDEV(18)，整条回滚（数据不丢，但「移动」永远不生效）。
        #   old_root 也必须逐盘：d2 的 /data/d2/media/tv/x 不以 /data/media/tv
        #   开头，算 rel 时会退化成 basename，整条被拍平到库根。
        #   d1 条目 path_disk 返回 d1，disk_media_root 与 kind_dir 逐字节相同。
        disk_id = path_disk(rec.get("target") or "").get("id", DISKS[0]["id"])
        dest_root = disk_media_root(disk_id, new_kind)
        # 目标分类是用户自建分类时，库根带上分类层级（与 organize_entry 同一
        # 规则），保证移动后 media 侧目录仍与下载目录同构。
        eff_cat = (cat or "").strip("/") or rec.get("category") or ""
        # ★ 2026-11-21（第三十六轮）：只有「分类的媒体类型 == 新类型」时才把分类
        #   层级带到库根上。否则「移到电影库」这种只改 kind 的调用会被旧分类的
        #   用户目录顶掉：条目在 tv/日番 里、kind 改成 movies，文件却仍然落在
        #   media/tv/日番/… —— 记录说在电影库，Jellyfin 的电影库里一个条目都
        #   没有，界面上看起来「移动成功了，但电影库里找不到」。
        if is_user_cat(eff_cat) and resolve_kind(eff_cat) == new_kind:
            dest_root = user_cat_media_root(eff_cat, disk_id=disk_id)
        old_kind = rec.get("kind") or DEFAULT_KIND
        old_root = disk_media_root(disk_id, old_kind)
        old_target = rec.get("target") or ""

        entries = [f for f in (rec.get("files") or []) if f.get("to")]
        if not entries and old_target:
            entries = [{"to": old_target, "from": os.path.basename(old_target), "state": ""}]
        if not entries:
            return {"ok": False, "error": "这条记录里没有可迁移的文件"}

        # 手动指定子目录：先校验，必须在建链接之前挡住 ../ 和绝对路径
        if subdir is None:
            sub_rel = None
        else:
            # ★ 2026-11-26 修 B2：前端「移动」弹窗里的子目录一律是**相对 kind 根**
            #   （adult、movies…）的路径，而 dest_root 对用户分类来说是
            #   user_cat_media_root（adult/movies → /data/media/adult/movies），
            #   已经含了一层分类层级。两边直接拼接就会算两遍：
            #   实测 subdir="movies" 落成 /data/media/adult/movies/movies/DEMO-568/…。
            #   先把 subdir 按 kind 根解析成绝对路径，再换算成相对 dest_root。
            sub_rel, err = _subdir_rel(subdir, disk_media_root(disk_id, new_kind),
                                       dest_root)
            if err:
                return {"ok": False, "error": err}
            if sub_rel:
                sub_rel, err = _safe_subdir(sub_rel, dest_root)
                if err:
                    return {"ok": False, "error": err}

        # preserve=True：subdir 指定的目录**之下**保留各文件原有的相对子目录
        # 结构（合集种子内部本来就有 CHS/CHT/RAW、海报子目录，默认的平铺会
        # 把结构打散）。以所有旧路径的共同父目录为结构基点；全部同目录时
        # 退化为默认平铺，行为一致。
        struct_base = ""
        if preserve and sub_rel and len(entries) > 1:
            try:
                struct_base = os.path.commonpath(
                    [os.path.dirname(os.path.abspath(f["to"])) for f in entries])
            except ValueError:
                struct_base = ""

        # 主文件 = 记录里的 target（界面上显示的那个）。找不到就退回第一条。
        main_idx = 0
        if old_target:
            for i, f in enumerate(entries):
                if os.path.abspath(f["to"]) == os.path.abspath(old_target):
                    main_idx = i
                    break

        # 主文件改名后，同一集的附属文件（字幕 / nfo）要跟着改成同一个主干，
        # 否则 `剧名 S01E01.srt` 对不上 `新名字.mkv`，Jellyfin 就找不到字幕了。
        # ★ 这些字幕本身也在 rec["files"] 里，所以必须在 plan 阶段一起算好 ——
        #   放到后面的 aux 搬运里会被 plan_olds 当成「已处理」直接跳掉。
        new_main = ""
        if filename:
            new_main, err = _safe_filename(filename, entries[main_idx]["to"])
            if err:
                return {"ok": False, "error": err}
        main_stem = os.path.splitext(os.path.basename(entries[main_idx]["to"]))[0]
        new_stem = os.path.splitext(new_main)[0] if new_main else ""

        plan, missing_src = [], []
        for i, f in enumerate(entries):
            old = f["to"]
            if sub_rel is not None:
                if preserve and struct_base:
                    # 保留子目录结构：合集名/CHS/x.mp4 这种镜像布局
                    rel = os.path.join(sub_rel, os.path.relpath(old, struct_base))
                else:
                    # 手动指定目录时所有文件都收进这个目录：整季包本来散在各自子目录里，
                    # 也一起拉平——用户既然手填了目录，就以他填的为准。
                    rel = (os.path.join(sub_rel, os.path.basename(old))
                           if sub_rel else os.path.basename(old))
            elif old_root and old.startswith(old_root.rstrip("/") + "/"):
                rel = os.path.relpath(old, old_root)
            else:
                rel = os.path.basename(old)          # 记录里的路径不在预期库根下
            if new_main:
                b = os.path.basename(old)
                stem, ext = os.path.splitext(b)
                if i == main_idx:
                    b = new_main
                elif stem == main_stem and ext.lower() not in VIDEO_EXT:
                    b = new_stem + ext               # 同集的字幕 / nfo 跟着改名
                else:
                    b = ""                           # 其他集、其他文件：保持原名
                if b:
                    rel = (os.path.join(os.path.dirname(rel), b)
                           if os.path.dirname(rel) else b)
            new = os.path.join(dest_root, rel)
            src_file = os.path.join(key, os.path.basename(old)) if os.path.isdir(key) else key
            plan.append((f, old, new, src_file))

        if plan and all(os.path.abspath(p[1]) == os.path.abspath(p[2]) for p in plan):
            return {"ok": False, "error": f"这条已经在 {dest_root} 下的这个位置了，无需移动"}

        # 目录条目的下载源回落：旧媒体链接断了时，先按「相对旧库根的完整相对
        # 路径」去下载目录找（合集里的子目录文件如 09月预告/x.png 就在那儿），
        # 找不到再退回按裸文件名找（散在合集根的 txt/zip 就是这种）。
        # 只按裸文件名找会漏掉所有「在下载目录子目录里」的文件，导致整条
        # relocate 因少数断链文件而全盘失败回滚。
        def _src_candidates(k, old_path, old_rt):
            if not os.path.isdir(k):
                return [k]
            cands = []
            if old_rt and old_path.startswith(old_rt.rstrip("/") + "/"):
                cands.append(os.path.join(k, os.path.relpath(old_path, old_rt)))
            cands.append(os.path.join(k, os.path.basename(old_path)))
            return cands

        linked = []
        for f, old, new, src_file in plan:
            # 优先从现有媒体库文件建链：它一定和下载源同 inode，而且不会因为
            # qB 那边还没下完/改名而找不到文件。
            base = old if os.path.exists(old) else ""
            if not base:
                for cand in _src_candidates(key, old, old_root):
                    if os.path.exists(cand):
                        base = cand
                        break
            if not base:
                missing_src.append(old)
                continue
            why = {}
            try:
                os.makedirs(os.path.dirname(new), exist_ok=True)
                state = hardlink(base, new, force=True, why=why)
            except OSError as exc:
                # 回滚：本次已建的新链接都摘掉，记录与旧文件保持原样
                for x in linked:
                    try:
                        os.remove(x["to"])
                    except OSError:
                        pass
                # ★ 把「刚建出来的 new」也算进来：第一个文件就冲突时 linked 还是空的，
                #   只清「已建链接」的目录会留下一个空壳（第 6 轮 e2e 回归抓到的）。
                _prune_empty_dirs({x["to"] for x in linked} | {new}, dest_root)
                return {"ok": False,
                        "error": f"{type(exc).__name__}: {exc}（{os.path.basename(new)}）"}
            if state == "failed":
                for x in linked:
                    try:
                        os.remove(x["to"])
                    except OSError:
                        pass
                # ★ 把「刚建出来的 new」也算进来：第一个文件就冲突时 linked 还是空的，
                #   只清「已建链接」的目录会留下一个空壳（第 6 轮 e2e 回归抓到的）。
                _prune_empty_dirs({x["to"] for x in linked} | {new}, dest_root)
                return {"ok": False,
                        "error": f"建链接失败（{os.path.basename(new)}），已回滚："
                                 f"{why.get('error') or '原因见日志'}"}
            if state == "conflict":      # 目标名被别人占着：整批回滚
                for x in linked:
                    try:
                        os.remove(x["to"])
                    except OSError:
                        pass
                # ★ 把「刚建出来的 new」也算进来：第一个文件就冲突时 linked 还是空的，
                #   只清「已建链接」的目录会留下一个空壳（第 6 轮 e2e 回归抓到的）。
                _prune_empty_dirs({x["to"] for x in linked} | {new}, dest_root)
                return {"ok": False,
                        "error": f"目标名已经被另一个文件占着：{os.path.basename(new)}（已回滚）"}
            if not os.path.exists(new):
                missing_src.append(new)
                continue
            linked.append({"from": f.get("from") or os.path.basename(old),
                           "to": new, "state": state})

        if missing_src:
            # 回滚本次已建的新链接（记录没动过，旧文件仍在原处）
            new_set = {x["to"] for x in linked}
            for p in new_set:
                try:
                    os.remove(p)
                except OSError:
                    pass
            _prune_empty_dirs(new_set, dest_root)
            return {"ok": False,
                    "error": "有文件找不到可链接的宿主（下载源与媒体库副本都不在），已回滚",
                    "missing": missing_src}

        # 记录先按新信息改好并落盘，再摘旧链接 —— 摘链接这一步如果崩了，
        # 下一轮 check_stale 看到的就是「新路径存在」，不会误判成外部删除。
        # 只改目录/文件名（kind 没变）时保留原分类，别把 `tv/日番` 冲成 `tv`。
        cat_given = (cat or "").strip()
        if cat_given:
            cat_new = cat_given
        elif new_kind != old_kind:
            cat_new = new_kind if new_kind in _CAT_REG else (rec.get("category") or "")
        else:
            cat_new = rec.get("category") or ""
        rec["category"] = cat_new or rec.get("category")
        rec["kind"] = new_kind
        rec["files"] = linked
        # ★ target 是「这条记录的主文件」，**不是 files[0]**。单文件种子里两者恰好
        #   相同，但整季包/合集包的 files 是按遍历顺序排的（poster.jpg、.nfo 可能
        #   排在最前面），入库时 target 由 _store_entry 单独挑（第一条视频）。
        #   这里若写死 linked[0]，一次「移动」就会把 target 指到封面图上：界面显示
        #   成图片、path_disk 算到错的盘、三向删除也会把封面当主文件处理。
        #   plan 与 linked 一一对应（任何一步失败都整批回滚返回），所以直接用 main_idx。
        rec["target"] = linked[main_idx]["to"] if linked else ""
        # dest 也要跟着换：它是「这条记录落在哪个媒体库根」的权威字段，
        # 换库后还留着旧根会让 _entry_dest_root / 去重判断都对错地方。
        rec["dest"] = dest_root
        rec["ts"] = rec.get("ts") or time.time()
        rec["relocated_at"] = time.time()
        if key:
            _state["organized"][key] = rec
        _save_state()

        # 附属文件（nfo / 字幕 / 海报）跟着走。只搬旧目录里「不是本次迁移的主文件、
        # 也不是子目录」的普通文件；旧目录恰好是库根时不动（那是别人的东西）。
        # 不搬的话 _prune_empty_dirs 会把只含 nfo 的目录整个删掉，Jellyfin 就没
        # ProviderIds 了，只能靠目录名重新猜。
        plan_olds = {os.path.abspath(p[1]) for p in plan}
        # 主文件改名时，附属文件（nfo / 字幕 / 海报）跟着改名，否则
        # `凡人修仙传 S01E195.nfo` 留在旧名字上，Jellyfin 就当新文件没有元数据了。
        # 注意：rec["files"] 里的字幕已在 plan 阶段改过名，这里管的是**没被记录**的文件
        # （用户自己丢进去的字幕、Jellyfin 生成的海报等）。
        rename_map = {}
        if filename and plan:
            old_bn = os.path.basename(plan[main_idx][1])
            new_bn = os.path.basename(plan[main_idx][2])
            if old_bn != new_bn:
                rename_map[os.path.splitext(old_bn)[0]] = os.path.splitext(new_bn)[0]

        moved_aux = []
        # ★ 2026-11-26（第 8 轮实测）：这里原来是 **O(N²)** —— 每个 plan 条目都把
        #   同一个旧目录 listdir 一遍、再对每个名字 isfile 一遍。合集包 40 个文件
        #   就是 1600 次 stat，9P 上 3.4 ms/stat，光这一小段就 5.4 秒；3573 个文件的
        #   合集按 O(N²) 外推要几十分钟（这就是「移动 110 秒」的真凶之一）。
        #   两处都省掉：①同一个 (old_dir,new_dir) 只扫一次；②先用**内存集合**判断
        #   「这个名字是不是 plan 里的」再决定要不要 stat（plan 里的文件占目录里
        #   绝大多数，能省掉几乎全部 stat）。
        # ★ 另一个记录的库内文件绝不能被这条记录的「移动」卷走（第 9 轮独立代码评审
        #   指出的 HIGH 风险）：补集/追加包和首包常常落在同一个目录
        #   （剧名/Season 01/ 下有两份记录），原来只有「旧目录 == 库根」这一道保护，
        #   共享的标题/季目录根本挡不住 —— 搬走别人记录的 files[].to 之后，
        #   那条记录就会在几轮之后被判「失联」，连种子带下载源一起被清掉。
        #   这里先把**其他记录**声明的所有库内路径收成一个集合，逐个跳过。
        _foreign_to = set()
        try:
            for _k2, _r2 in (_state.get("organized") or {}).items():
                if _k2 == key or not isinstance(_r2, dict):
                    continue
                for _f2 in (_r2.get("files") or []):
                    _t2 = (_f2 or {}).get("to") if isinstance(_f2, dict) else ""
                    if _t2:
                        _foreign_to.add(os.path.abspath(_t2))
        except Exception:                  # noqa: BLE001 拿不到就退回老行为（有库根保护）
            _foreign_to = set()

        _seen_dirs = set()
        for _f, old, new, _src in plan:
            old_dir, new_dir = os.path.dirname(old), os.path.dirname(new)
            same_dir = os.path.abspath(old_dir) == os.path.abspath(new_dir)
            if not os.path.isdir(old_dir):
                continue
            if same_dir and not rename_map:
                continue          # 目录没变、也没改名，没什么可搬的
            dir_key = (os.path.abspath(old_dir), os.path.abspath(new_dir))
            if dir_key in _seen_dirs:
                continue          # 这个 (旧目录 → 新目录) 已经扫过了
            _seen_dirs.add(dir_key)
            # 换目录时，旧目录若是**库根**就只处理与主文件同名的附属文件——
            # 库根里躺着的是其他条目的东西，整目录搬会把别人的字幕一起卷走。
            # 同一目录内改名（same_dir）本来就是按 stem 精确匹配，库根下也安全。
            move_all = (not same_dir) and (old_dir.rstrip("/") != old_root.rstrip("/"))
            try:
                names = os.listdir(old_dir)
            except OSError:
                continue
            for fn in names:
                sp = os.path.join(old_dir, fn)
                _sp_abs = os.path.abspath(sp)
                if _sp_abs in plan_olds:
                    continue      # 先做便宜的集合判断，别为 plan 里的文件白 stat
                if _sp_abs in _foreign_to:
                    continue      # 别的记录的库内文件，动它就会把那条记录搞成失联
                if not os.path.isfile(sp):
                    continue
                stem, ext = os.path.splitext(fn)
                if stem in rename_map:
                    dp = os.path.join(new_dir, rename_map[stem] + ext)
                elif move_all:
                    dp = os.path.join(new_dir, fn)
                else:
                    continue          # 与主文件无关的文件：原地不动
                if os.path.abspath(dp) == os.path.abspath(sp) or os.path.exists(dp):
                    continue
                try:
                    os.makedirs(new_dir, exist_ok=True)
                    shutil.move(sp, dp)
                    moved_aux.append(dp)
                except OSError:
                    pass

        removed = []
        for f, old, new, _src in plan:
            if os.path.abspath(old) == os.path.abspath(new):
                continue
            try:
                if os.path.exists(old):
                    os.remove(old)
                    removed.append(old)
            except OSError:
                pass
        _prune_empty_dirs(removed, old_root)

    notify_jellyfin(force=True)
    if removed:
        schedule_jf_purge(reason=f"迁移 {os.path.basename(key) if key else src}")
    return {"ok": True, "src": os.path.basename(key) if key else src,
            "old_kind": old_kind, "kind": new_kind,
            "old_target": old_target, "new_target": rec.get("target") or "",
            "dir": dest_root, "removed": removed, "moved_aux": moved_aux,
            "renamed": [{"from": os.path.basename(p[1]), "to": os.path.basename(p[2])}
                        for p in plan if os.path.basename(p[1]) != os.path.basename(p[2])]}


def relayout_by_source(src, subdir=""):
    """按**下载源**的目录结构，把一条记录的媒体库链接整套重建到 `subdir` 下。

    与 `relocate(preserve=True)` 的区别：后者以「旧媒体库路径的共同父目录」为
    结构基点，对**已经拍平**的记录无能为力 —— 8 月/9 月合集的 CHS/CHT/RAW 三层
    视频全塞在合集根里，结构信息在旧路径里已经不存在了，怎么 preserve 都是平的。

    这里改以下载源为准：逐文件在下载目录里递归找它的真实相对路径
    （`CHS/x.chs.mp4` → `CHS/x.chs.mp4`），目标 = `kind_dir(kind)/subdir/<相对路径>`。
    这样「媒体库 ↔ 下载区」重新逐字节同构，和 5/6/7 月一致。

    顺序仍是「先建新链 → 校验 → 改记录落盘 → 才摘旧链」，任何一步失败回滚。
    ★ 只能在进程内调用：手改 organized.json 会被 check_stale 判成外部删除，
      连 qB 种子带下载源一起清掉。
    """
    with _lock:
        key = find_key(src)
        rec = _state["organized"].get(key) if key else None
        if not rec:
            return {"ok": False, "error": "未找到该条目的入库记录"}
        kind = rec.get("kind") or DEFAULT_KIND
        # ★ 多盘：同 relocate，库根跟条目所在盘走（跨卷硬链接必 EXDEV）。
        disk_id = path_disk(rec.get("target") or "").get("id", DISKS[0]["id"])
        dest_root = disk_media_root(disk_id, kind)
        sub_rel, err = _safe_subdir(subdir or "", dest_root)
        if err:
            return {"ok": False, "error": err}
        target_root = os.path.join(dest_root, *sub_rel.split("/")) if sub_rel else dest_root

        entries = [f for f in (rec.get("files") or []) if f.get("to")]
        if not entries:
            return {"ok": False, "error": "这条记录里没有可迁移的文件"}

        # ★ 2026-11-21（长测第 41 轮）：下载源索引不能是「basename → 一个路径」。
        #   合集包里 `V-115/mp4_ (15).mp4` 这种泛型名在几十个子目录各一份，
        #   先到先得会让同名的第二份被指到第一份的落点上：要么冲突整批回滚
        #   （实测「目标名已经被另一个文件占着」，整个功能对合集包不可用），
        #   要么把两份内容混成一条。改成 basename → [(rel, ino)]，配对时优先按
        #   inode 认（媒体库那份和下载源是同一个 inode），认不出才按顺序认领。
        by_name = {}
        if key and os.path.isdir(key):
            for dp, _dn, fns in os.walk(key):
                for n in fns:
                    p = os.path.join(dp, n)
                    try:
                        ino = os.stat(p).st_ino
                    except OSError:
                        ino = 0
                    by_name.setdefault(n, []).append((os.path.relpath(p, key), ino))

        def _pick_rel(old, cands, matched):
            """同名多份时，认「媒体库这份」对应下载源里的哪一份。"""
            try:
                ino = os.stat(old).st_ino
            except OSError:
                ino = 0
            if ino:
                same = [rel for rel, i in cands if i == ino]
                if len(same) == 1:
                    return same[0]
            rest = [rel for rel, _i in cands if rel not in matched]
            return rest[0] if rest else None

        plan, keep, matched, unmatched = [], [], set(), []
        for f in entries:
            old = f["to"]
            bn = os.path.basename(old)
            cands = by_name.get(bn) or []
            rel = None
            if len(cands) == 1:
                rel = cands[0][0]
            elif cands:
                rel = _pick_rel(old, cands, matched)
            if rel is None and cands:
                # 同名多份又认不出是哪一份：这份原地不动（动了就可能串内容）
                keep.append(f)
                unmatched.append(bn)
                continue
            if rel is None:
                # 源里没有同名文件（被改过名 / 只有媒体库有），退回旧相对结构
                base_root = disk_media_root(disk_id, rec.get("kind") or DEFAULT_KIND)
                rel = (os.path.relpath(old, base_root)
                       if old.startswith(base_root.rstrip("/") + "/") else bn)
            matched.add(rel)
            plan.append((f, old, os.path.join(target_root, rel)))
        if not plan:
            return {"ok": False,
                    "error": "没能按下载源对上任何一个文件（同包里同名文件太多，"
                             "认不出哪一份对应哪一条）"}

        if all(os.path.abspath(o) == os.path.abspath(n) for _f, o, n in plan):
            return {"ok": False, "error": f"已经在 {target_root} 下且结构一致，无需重建"}

        # 原地不动的那几份也要留在记录里（但不能被回滚删掉）
        linked = [{"from": f.get("from") or os.path.basename(f["to"]),
                   "to": f["to"], "state": "kept"} for f in keep]

        def _rollback():
            for x in linked:
                if x.get("state") == "kept":
                    continue
                try:
                    os.remove(x["to"])
                except OSError:
                    pass
            _prune_empty_dirs({x["to"] for x in linked if x.get("state") != "kept"},
                              dest_root)

        for f, old, new in plan:
            base = old if os.path.exists(old) else ""
            if not base:
                # f["from"] 可能是相对路径（合集包），也可能是裸 basename
                fr = _norm_se(str(f.get("from") or ""))
                cand = os.path.join(key, *fr.split("/")) if (key and fr) else ""
                if cand and os.path.exists(cand):
                    base = cand
            if not base:
                # 最后才按名字找（若同名多份，按本文件的 inode 认）
                cands = by_name.get(os.path.basename(old)) or []
                if len(cands) == 1:
                    cand = os.path.join(key, cands[0][0]) if key else ""
                    if cand and os.path.exists(cand):
                        base = cand
            if not base:
                _rollback()
                return {"ok": False, "error": "有文件找不到可链接的宿主，已回滚",
                        "missing": [old]}
            why = {}
            try:
                os.makedirs(os.path.dirname(new), exist_ok=True)
                state = hardlink(base, new, force=True, why=why)
            except OSError as exc:
                _rollback()
                return {"ok": False,
                        "error": f"{type(exc).__name__}: {exc}"
                                 f"（{os.path.basename(new)}）"}
            # ★ conflict = 目标路径上已经是**别人的**文件（同名但 inode 不同）。
            #   以前这里不看 state，只判「文件在不在」——目标既然有那个文件就
            #   继续往下走，等于把记录改指向别人的文件、再把我们的旧链接摘掉。
            if state == "failed":
                _rollback()
                return {"ok": False,
                        "error": f"建链接失败（{os.path.basename(new)}），已回滚："
                                 f"{why.get('error') or '原因见日志'}"}
            if state == "conflict":
                _rollback()
                return {"ok": False,
                        "error": "目标名已经被另一个文件占着（同名但不是同一份内容）："
                                 f"{os.path.basename(new)}，没有改动任何文件"}
            if not os.path.exists(new):
                _rollback()
                return {"ok": False, "error": f"新链接未落盘：{new}"}
            linked.append({"from": f.get("from") or os.path.basename(old),
                           "to": new, "state": state})

        # 记录先落盘，再摘旧链接：中途崩了下一轮看到的是「新路径存在」，
        # 不会误判成外部删除。
        old_target = rec.get("target") or ""
        main_bn = os.path.basename(old_target)
        new_target = next((x["to"] for x in linked
                           if os.path.basename(x["to"]) == main_bn), linked[0]["to"])
        rec["files"] = linked
        rec["target"] = new_target
        rec["dest"] = target_root
        rec["ts"] = time.time()
        rec["relayout_at"] = time.time()
        rec.pop("conflicts", None)
        _state["organized"][key] = rec
        _save_state()

        new_set = {os.path.abspath(x["to"]) for x in linked}
        removed = []
        for _f, old, _n in plan:
            if os.path.abspath(old) in new_set:
                continue
            try:
                if os.path.exists(old):
                    os.remove(old)
                    removed.append(old)
            except OSError:
                pass
        _prune_empty_dirs(removed, dest_root)

    notify_jellyfin(force=True)
    if removed:
        schedule_jf_purge(reason=f"重排 {os.path.basename(key) if key else src}")
    return {"ok": True, "src": os.path.basename(key) if key else src,
            "dir": target_root, "files": len(linked),
            "old_target": old_target, "new_target": new_target,
            "removed": len(removed),
            "unmatched": sorted(set(unmatched))}


def _prune_empty_dirs(paths, root):
    """回收因摘链接变空的目录（最多两级，绝不碰库根）。"""
    # ★ 多盘：roots 必须覆盖所有盘的 kind 根 + 各盘 media 根（见 sync_deletions 同款注释）。
    roots = structural_roots()
    for p in paths:
        folder = os.path.dirname(p)
        for _ in range(2):
            if not folder or folder in roots or folder.rstrip("/") == (root or "").rstrip("/"):
                break
            if not os.path.isdir(folder) or not _only_aux(folder):
                break
            try:
                _fsdel_note(folder, "摘链接后回收空目录")
                shutil.rmtree(folder, ignore_errors=True)
            except OSError:
                break
            folder = os.path.dirname(folder)


def _needs_reid(rec):
    """这条记录是不是该（重新）识别 / 重建链接。

    两种情况：
      ① 媒体库里的文件不见了 —— 只要源还在，重建一次即可（任何类型都适用，
         包括音乐：链接丢了同样要重建）；
      ② 识别失败：没有 meta，文件直接平铺在库根。已经建了「片名 (年份)/」
         或「剧名/Season XX/」的说明识别成功过，不算。音乐/图书/other 本来
         就按原名平铺、不写 nfo，也不该被反复识别。
      ★ 2026-10-31 起：识别失败的 movie/tv **目录型条目**按种子名建目录镜像
        （不再平铺库根），这属于「有意落定」，同样**不自动重试**——要重识别
        由用户点「↻ 重识别」。判断依据是 target 是否已不在库根（镜像后一定
        多了一层种子名目录），与「识别成功」同判：不重试。
    """
    if not rec.get("ok", True):
        return False
    target = rec.get("target") or ""
    if not target:
        return False
    if not os.path.exists(target):
        # Mode A：媒体库目录消失交由 file_vault 按 st_ino + FastHash 追踪，绝不复活旧目录名
        return False
    if rec.get("meta"):
        return False
    if rec.get("kind") not in ("movies", "tv"):
        return False
    return os.path.dirname(target) == kind_dir(rec["kind"])


_reid_scan_at = 0.0


def _auto_reid():
    """主循环里跑：把「识别失败、平铺进库根」的条目按退避阶梯自动重试。

    用户不需要盯着按钮点 —— 外部服务短暂不可用造成的问题会在 1 小时后自愈，
    而真正认不出的资源（番号、小众片）重试 3 次就彻底放弃，不会一直骚扰。
    """
    global _reid_scan_at
    now = time.time()
    if now - _reid_scan_at < 60:       # 1 分钟内不重复扫，够快也不会打爆 TMDB
        return 0
    _reid_scan_at = now
    pending = []
    with _lock:
        for key, rec in list(_state["organized"].items()):
            if not _needs_reid(rec):
                continue
            if not key or not os.path.exists(key):
                continue           # 源也没了：交给三向删除，不在这里重建
            if int(rec.get("reid_tries") or 0) >= REID_MAX_TRIES:
                continue
            if now < (rec.get("reid_next") or 0):
                continue
            pending.append(os.path.basename(key))
    done = 0
    for name in pending[:3]:           # 一轮最多 3 条，别把 TMDB 打爆
        try:
            res = reidentify(name)
        except Exception:  # noqa: BLE001
            continue
        if res.get("ok") and res.get("identified"):
            done += 1
            print(f"[organizer] 自动重新识别成功：{name}"
                  f" → {os.path.basename(res.get('new_target') or '')}")
        elif res.get("ok"):
            print(f"[organizer] 自动重新识别仍无结果：{name}（按退避稍后再试）")
    return done


_PROFILE = (os.environ.get("ORGANIZER_PROFILE") or "").strip().lower() \
    not in ("", "0", "false", "no", "off")


def one_round():
    """跑一轮全部阶段（`_loop` 每轮调它；测试也直接调这一个函数）。

    ★ 每一段都计时（只在 ORGANIZER_PROFILE=1 且整轮 >300ms 时打一行）。这个循环
      默认 1 秒一轮，哪一段悄悄变慢都会让 finder 常驻高 CPU，而日志里什么都看不到
      —— 2026-11-18 就是靠它定位到「逐文件 stat 三千次」的。
    """
    if True:                     # 保留原来的缩进层级，改动最小
        t0 = time.time()
        # ★ 每一段单独 try：以前一个总 try 包住全部，`sync_categories()` 抛一次
        #   就整轮跳过扫描（用户看到的是「新片一直不进库」），而 `except: pass`
        #   让这件事在日志里完全消失。现在失败会被记下来、打印、并出现在 /api/ping。
        t1 = t2 = t3 = t4 = t5 = t0
        try:
            # 节流刷新分类注册表（默认 10 分钟）：user_cats.json 是热加载的，
            # 改完这里能跟上，不用重启容器。纯内存操作，不阻塞入库。
            try:
                sync_categories()
                _stage_ok("sync_categories")
            except Exception as exc:          # noqa: BLE001
                _stage_fail("sync_categories", exc)
            t1 = time.time()
            try:
                scan_once()
                _stage_ok("scan_once")
            except Exception as exc:          # noqa: BLE001
                _stage_fail("scan_once", exc)
            t2 = time.time()
            t3 = t4 = t2
            # 回收站兜底：默认每 6 小时看一眼有没有过期的批次（内部自己节流）
            try:
                trash_sweep()
                _stage_ok("trash_sweep")
            except Exception as exc:          # noqa: BLE001
                _stage_fail("trash_sweep", exc)
            # 入库时识别失败的条目（TMDB 超时/冷却）按 1h→6h→24h 自动重试
            try:
                _auto_reid()
                _stage_ok("_auto_reid")
            except Exception as exc:          # noqa: BLE001
                _stage_fail("_auto_reid", exc)
            t5 = time.time()
            # 上一轮刷新被节流/失败过 → 这里补发；窗口没放开会再次置 pending，下轮再试
            if _jf_pending["flag"]:
                try:
                    notify_jellyfin()
                except Exception as exc:      # noqa: BLE001
                    _stage_fail("notify_jellyfin", exc)
            if _PROFILE and t4 - t0 > 0.3:
                print("[organizer] 一轮 %.0fms：分类 %.0f / 扫描 %.0f / 失联 %.0f"
                      " / 回收 %.0f / 重识别 %.0f" % (
                          (t4 - t0) * 1000, (t1 - t0) * 1000, (t2 - t1) * 1000,
                          (t3 - t2) * 1000, (t4 - t3) * 1000, (t5 - t4) * 1000),
                      flush=True)
        except Exception as exc:  # noqa: BLE001
            # 兜底的最后一道：上面的分段已经把常见情况吃掉，走到这里说明
            # 失败在分段之外（比如计时/打印），同样别静默。
            _stage_fail("loop", exc)


def _loop():
    """长驻：一轮一轮跑 `one_round()`，每轮更新心跳（server 的兜底线程看它）。"""
    while True:
        try:
            one_round()
        except Exception as exc:      # noqa: BLE001  one_round 自己已经兜过，这里保命
            _stage_fail("loop", exc)
        _LOOP_BEAT["ts"] = time.time()      # 心跳：给 server 的兜底线程判断死活
        time.sleep(SCAN_INTERVAL)


def start():
    global _started
    if _started:
        return
    _started = True
    _load_state()
    _backup_on_start(STATE_FILE)
    _load_meta()
    _load_tmdb_cache()
    _load_classify_cache()
    # 用户自建分类必须在首次分类同步前进内存，否则首轮 sync_categories
    # 重建注册表会把它们当「已删除」丢掉。
    _load_user_cats()
    # 先同步分类注册表，再开始扫 —— 否则首轮扫描会把分类目录
    # （日番、国漫、Album …）当成散落在 downloads 根下的杂项，全归到 other。
    try:
        sync_categories(force=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[organizer] 分类同步失败，用内置清单继续: {type(exc).__name__}: {exc}")
    for d in set(KIND_DIRS.values()):
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass
    t = threading.Thread(target=_loop, name="organizer", daemon=True)
    t.start()

    # TMDB 连接预热：等 tmdb_net 的 IP 探测跑完再建一条，容器重启后
    # 用户第一次点开详情就不用付那 0.5~1.5 秒的 TCP+TLS 握手。
    threading.Thread(target=_ka_warmup, name="tmdb-warmup", daemon=True).start()

    if SUB_AUTO:
        # 补字幕独立线程：入库主循环只负责塞队列，网络与等待全在这里，
        # 慢一点也只影响字幕，不影响「下载完 → Jellyfin 能看到」的时效。
        threading.Thread(target=_subtitle_worker, name="subtitle", daemon=True).start()
        print(f"[organizer] 入库后自动补字幕已启用"
              f"（等 Jellyfin 索引上限 {SUB_WAIT}s，最多重排 {SUB_RETRY} 次）")

    def _boot_clean():
        # 等首轮入库跑完再动，否则可能撞上「nfo 写好、视频刚硬链接」的瞬间
        time.sleep(5)
        try:
            gone = cleanup_orphan_dirs()
            if gone:
                print(f"[organizer] 清理 {len(gone)} 个只剩刮削残留的空壳目录："
                      + "、".join(os.path.basename(p) for p in gone[:6])
                      + ("…" if len(gone) > 6 else ""))
                notify_jellyfin()
        except Exception as exc:  # noqa: BLE001
            print(f"[organizer] 空壳目录清理失败: {type(exc).__name__}: {exc}")

    threading.Thread(target=_boot_clean, name="orphan-clean", daemon=True).start()
