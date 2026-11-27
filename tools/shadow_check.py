#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""影子核对：Jellyfin 里的条目 ↔ 盘上的文件（只读）。

为什么需要第四边：对账（`/api/check/plan`）比的是**台账 / 盘上 / qB**，
Jellyfin 那边的视图**从来没人核**。于是会出现这种局面：finder 三边全绿，
用户在 Jellyfin 里却看到一个打不开的条目（文件被手工挪走 / 硬链接被删 /
大小 0），或者一个文件明明在库里，Jellyfin 却压根没收录（库没扫、被 ignore、
路径含特殊字符）。

做法（两个方向都查）：
  1. Jellyfin → 盘：条目的 Path 映射回 finder 侧路径，必须存在且大小 > 0；
     同一个文件不许被多个条目引用（硬链接重复入库的典型症状）。
  2. 盘 → Jellyfin：库根下的每个视频都要被某个条目引用（否则就是「没收录」）。

映射靠 `JF_MEDIA_ROOT`（Jellyfin 眼里的库根，默认 `/media`）→
`JF_FINDER_ROOT`（finder 眼里的同一棵树，默认 `$D1_ROOT/media`）。
两边前缀不同是常态：finder 挂 `./data:/data`，Jellyfin 挂 `./data/media:/media`。

用法：
    docker exec finder python /app/shadow_check.py          # 容器内
    python tools/shadow_check.py --json                     # 机器可读
退出码：0 一致；1 有不一致（明细打在 stdout）。
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request

JF_URL = os.environ.get("JELLYFIN_URL", "http://jellyfin:8096").rstrip("/")
JF_KEY = os.environ.get("JELLYFIN_API_KEY", "")
JF_MEDIA_ROOT = (os.environ.get("JF_MEDIA_ROOT", "/media") or "/media").rstrip("/")
# ★ 2026-11-25：`D1_ROOT` 在容器里是 **H:/lib**（那是给路径映射用的宿主机路径），
# 容器自己看到的是 /data。所以「用哪个前缀去摸文件」不能照抄 D1_ROOT，必须挑一个
# **当前进程真的看得见**的目录。踩过一次：默认用 D1_ROOT/media → 1576 个条目全被
# 判成「盘上找不到」，而实际上文件都在。
_FINDER_ROOT = [None]


def finder_root():
    if _FINDER_ROOT[0]:
        return _FINDER_ROOT[0]
    cands = [os.environ.get("JF_FINDER_ROOT") or "",
             os.path.join(os.environ.get("D1_ROOT") or "", "media"),
             "/data/media",
             os.path.join(os.path.expanduser("~"), "lib", "media")]
    pick = next((c.rstrip("/") for c in cands if c and os.path.isdir(c)), "")
    if not pick:
        pick = (os.environ.get("JF_FINDER_ROOT") or "/data/media").rstrip("/")
    _FINDER_ROOT[0] = pick
    return pick


def roots():
    """要反查的库目录：优先用 env 里的 MOVIE_DIR/TV_DIR/...（容器里就是 /data/media/*）。"""
    out = []
    for k in ("MOVIE_DIR", "TV_DIR", "ADULT_DIR", "OTHER_DIR"):
        v = os.environ.get(k)
        if v and os.path.isdir(v) and v not in out:
            out.append(v)
    base = finder_root()
    for d in ("movies", "tv", "adult", "other"):
        p = os.path.join(base, d)
        if os.path.isdir(p) and p not in out:
            out.append(p)
    for cand in ("/data2/media", "/data/d2/media", os.path.join(os.environ.get("D2_ROOT") or "", "media")):
        if cand and os.path.isdir(cand) and cand not in out:
            out.append(cand)
            break
    return out

VIDEO_EXT = {".mp4", ".mkv", ".ts", ".avi", ".mov", ".m4v", ".wmv", ".rmvb",
             ".webm", ".mpg", ".mpeg", ".flv"}
PAGE = 1000
SKIP_DIRS = ("@eaDir", "#recycle", ".Trash", "lost+found")


def _api(path, timeout=60):
    req = urllib.request.Request(
        JF_URL + path, headers={"Authorization": 'MediaBrowser Token="%s"' % JF_KEY})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def items(api=None):
    """Jellyfin 里所有视频条目（分页取全）。"""
    api = api or _api
    out, start = [], 0
    for _ in range(2000):
        d = api("/Items?Recursive=true&IncludeItemTypes=Movie,Episode,Video"
                "&Fields=Path&Limit=%d&StartIndex=%d" % (PAGE, start))
        page = d.get("Items") or []
        out += page
        if len(page) < PAGE:
            break
        start += len(page)
    return out


def to_finder(path):
    """Jellyfin 侧路径 → finder 侧路径；不在库根下返回 None。"""
    p = (path or "").replace("\\", "/")
    if not p:
        return None
    if p == JF_MEDIA_ROOT or p.startswith(JF_MEDIA_ROOT + "/"):
        return finder_root() + p[len(JF_MEDIA_ROOT):]
    return None


def _norm(p):
    return p.replace("\\", "/")


def _walk_videos(root):
    out = []
    for cur, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS]
        for f in files:
            if os.path.splitext(f)[1].lower() in VIDEO_EXT:
                out.append(_norm(os.path.join(cur, f)))
    return out


def audit(entries, roots, size_of=None):
    """纯函数：给定条目列表与库根，返回不一致明细。

    entries: [{"Name","Path"}]；roots: finder 侧要反查的目录；size_of: 取文件大小的
    可注入函数（测试用；默认 os.path.getsize）。
    """
    size_of = size_of or (lambda p: os.path.getsize(p))
    out = {"jf_total": len(entries), "no_path": [], "unmapped": [], "missing": [],
           "empty": [], "dup": [], "orphans": [], "disk_total": 0}
    seen = {}
    for it in entries:
        p = it.get("Path") or ""
        if not p:
            out["no_path"].append(it.get("Name") or "?")
            continue
        hp = to_finder(p)
        if not hp:
            out["unmapped"].append(p)
            continue
        seen[_norm(hp)] = seen.get(_norm(hp), 0) + 1
        if not os.path.exists(hp):
            out["missing"].append(hp)
            continue
        try:
            if size_of(hp) == 0:
                out["empty"].append(hp)
        except OSError:
            out["missing"].append(hp)
    out["dup"] = [{"path": k, "items": v} for k, v in seen.items() if v > 1]
    for root in roots or []:
        if not os.path.isdir(root):
            continue
        for p in _walk_videos(root):
            out["disk_total"] += 1
            if p not in seen:
                out["orphans"].append(p)
    return out


def bad_count(a):
    return sum(len(a[k]) for k in ("no_path", "unmapped", "missing", "empty", "dup", "orphans"))


def verdict(a):
    """一句话结论，给「定时核对」用。返回 (不一致处数, 文案)。

    分开成函数是因为定时器只需要两件事：这次要不要吵、吵的话说什么。
    一致时把「几个条目 / 几个文件 / 耗时」带上，这样「安静」本身也是证据
    （而不是「没跑」和「跑了一致」长得一模一样）。
    """
    n = bad_count(a)
    if not n:
        return 0, "一致（Jellyfin %d 条目 / 盘上 %d 个视频，%.1fs）" % (
            int(a.get("jf_total") or 0), int(a.get("disk_total") or 0),
            float(a.get("sec") or 0))
    parts = []
    for key, name in (("missing", "盘上找不到"), ("empty", "0 字节"),
                      ("dup", "重复引用"), ("orphans", "没收录"),
                      ("no_path", "没有 Path"), ("unmapped", "路径不在库根下")):
        cnt = len(a.get(key) or [])
        if cnt:
            parts.append("%s %d" % (name, cnt))
    return n, "不一致 %d 处（%s）" % (n, "、".join(parts))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    if not JF_KEY:
        print("没配 JELLYFIN_API_KEY，跳过（只读核对需要它）")
        return 2
    t0 = time.time()
    try:
        entries = items()
    except Exception as exc:      # noqa: BLE001  Jellyfin 不可达也是结论
        print(f"Jellyfin 连不上（{type(exc).__name__}: {exc}），这轮没法核对")
        return 2
    a = audit(entries, roots())
    a["sec"] = round(time.time() - t0, 1)
    if as_json:
        print(json.dumps(a, ensure_ascii=False, indent=1))
        return 1 if bad_count(a) else 0

    print(f"Jellyfin 视频条目 {a['jf_total']} 个，盘上视频 {a['disk_total']} 个，"
          f"耗时 {a['sec']}s")
    print(f"  没有 Path：{len(a['no_path'])}")
    print(f"  路径不在 {JF_MEDIA_ROOT} 下：{len(a['unmapped'])}")
    print(f"  ★ 盘上找不到文件：{len(a['missing'])}")
    for p in a["missing"][:10]:
        print("     ", p)
    print(f"  ★ 0 字节：{len(a['empty'])}")
    for p in a["empty"][:10]:
        print("     ", p)
    print(f"  ★ 同一文件被多条引用：{len(a['dup'])}")
    for d in a["dup"][:10]:
        print("      %s（%d 条）" % (d["path"], d["items"]))
    print(f"  ★ 盘上有、Jellyfin 没收录：{len(a['orphans'])}")
    for p in a["orphans"][:10]:
        print("     ", p)
    n = bad_count(a)
    print("一致。" if not n else f"不一致 {n} 处。")
    return 0 if not n else 1


if __name__ == "__main__":
    sys.exit(main())
