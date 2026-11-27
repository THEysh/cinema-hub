#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""存储健康：盘还在不在、读不读得出来。

为什么单独做一层（2026-11-26 现场）：H: 盘出现介质级读取错误时，
`H:\\lib` 目录列举报 1392（文件或目录损坏）、`fsutil dirty query` 报 CRC 错。
而产品里所有「盘上还有没有」的判断都是 `os.path.exists` —— 那个函数在这种
状态下会安静地返回 False。于是：

  * 资源账本把整库文件判成「缺失」；
  * 回收/清理逻辑认为「库侧读不全」→ 保守跳过（这次侥幸没删东西），
    但界面上完全看不出「是盘坏了」还是「文件真没了」；
  * 用户看到一片异常却不知道该去修盘。

这里只做一件事：**把「盘能不能读」变成一个明确、可查询的状态**，界面上直接说
「媒体盘读不出来，先修盘」，写操作在盘不可读时直接拒绝（而不是当成「文件不存在」
去做删除/移动）。

判断方式：`os.stat` 根目录 + 列一层目录（`os.scandir` 只取前几条）——
只有「列目录」能把 NTFS 索引损坏、9P 挂载掉线这类问题逼出来。
"""

import os
import threading
import time
from typing import Any, Dict, List, Optional, Sequence

# 探测结果缓存秒数：盘的状态不会一秒一变，而界面上是 5 秒轮询一次。
DEFAULT_TTL = 30.0
_LIST_LIMIT = 8

_CACHE: Dict[str, Any] = {"data": {}, "lock": threading.Lock()}


def probe_path(path: str, ttl: Optional[float] = None, force: bool = False) -> Dict[str, Any]:
    """探一个路径：能 stat 且能列目录才算「可读」。带 TTL 缓存。

    返回 {path, ok, error, latency_ms, entries, cached, at}
    """
    p = str(path or "")
    if ttl is None:
        try:
            ttl = float(os.environ.get("STORAGE_HEALTH_TTL") or DEFAULT_TTL)
        except (TypeError, ValueError):
            ttl = DEFAULT_TTL
    now = time.time()
    if p and not force and ttl > 0:
        with _CACHE["lock"]:
            hit = _CACHE["data"].get(p)
        if hit and now - hit["at"] < ttl:
            out = dict(hit)
            out["cached"] = True
            return out

    t0 = time.time()
    res: Dict[str, Any] = {"path": p, "ok": False, "error": "", "entries": -1,
                           "latency_ms": 0, "cached": False, "at": now}
    if not p:
        res["error"] = "空路径"
    else:
        try:
            st = os.stat(p)
            if not os.path.isdir(p):
                res["error"] = "不是目录（%d 字节）" % getattr(st, "st_size", -1)
            else:
                n = 0
                with os.scandir(p) as it:
                    for _ in it:
                        n += 1
                        if n >= _LIST_LIMIT:
                            break
                res["entries"] = n
                res["ok"] = True
        except FileNotFoundError:
            res["error"] = "路径不存在"
        except NotADirectoryError:
            res["error"] = "不是目录"
        except OSError as exc:
            # 1392 / EIO / EACCES 都落在这里：**读不出来** 和 **不存在** 必须分开报，
            # 处置完全不同（一个要修盘，一个是文件真没了）。
            res["error"] = "%s（%s）" % (exc.strerror or type(exc).__name__,
                                        getattr(exc, "winerror", None) or exc.errno)
    res["latency_ms"] = int((time.time() - t0) * 1000)
    if p:
        with _CACHE["lock"]:
            _CACHE["data"][p] = dict(res)
    return res


def roots_of(organizer_mod: Any) -> List[Dict[str, str]]:
    """列出所有值得探的根：盘根、各 K 库根、downloads/temp、状态目录。"""
    out: List[Dict[str, str]] = []
    if organizer_mod is None:
        return out
    try:
        for d in getattr(organizer_mod, "DISKS", []) or []:
            out.append({"path": d.get("root", ""), "label": "盘根 %s" % d.get("label", d.get("id")),
                        "kind": "disk"})
        for disk_id, path in (getattr(organizer_mod, "DISK_DL", {}) or {}).items():
            out.append({"path": path, "label": "下载 %s" % disk_id, "kind": "downloads"})
        for path in getattr(organizer_mod, "all_media_roots", lambda: [])() or []:
            out.append({"path": path, "label": "媒体库", "kind": "media"})
    except Exception:            # noqa: BLE001
        pass
    try:
        state = getattr(organizer_mod, "STATE_DIR", "")
        if state:
            out.append({"path": state, "label": "状态目录", "kind": "state"})
    except Exception:            # noqa: BLE001
        pass
    seen = set()
    uniq = []
    for r in out:
        p = (r.get("path") or "").rstrip("/")
        if not p or p in seen:
            continue
        seen.add(p)
        uniq.append(r)
    return uniq


def storage_health(organizer_mod: Any = None, roots: Optional[Sequence[Any]] = None,
                   force: bool = False) -> Dict[str, Any]:
    """探一轮，返回 {ok, bad, items, at}。`ok` 表示所有根都可读。"""
    items = []
    src = roots if roots is not None else roots_of(organizer_mod)
    for r in src:
        if isinstance(r, dict):
            path, label, kind = r.get("path", ""), r.get("label", ""), r.get("kind", "")
        else:
            path, label, kind = str(r), "", ""
        one = probe_path(path, force=force)
        one.update({"label": label or os.path.basename(path.rstrip("/")) or path, "kind": kind})
        items.append(one)
    bad = [x for x in items if not x["ok"]]
    return {"ok": not bad, "at": int(time.time()), "items": items, "bad": bad,
            "checked": len(items)}


def summary_line(health: Dict[str, Any]) -> str:
    """一句话描述，给界面/日志用。"""
    bad = (health or {}).get("bad") or []
    if not bad:
        return "存储正常（%d 个根都可读）" % (health or {}).get("checked", 0)
    first = bad[0]
    more = "（另有 %d 个）" % (len(bad) - 1) if len(bad) > 1 else ""
    return "存储异常：%s 读不出来 —— %s%s" % (first.get("path"), first.get("error"), more)


def ensure_writable_path(path: str, organizer_mod: Any = None,
                         ttl: Optional[float] = None) -> Dict[str, Any]:
    """写操作前置闸门：目标路径所在的盘根读不出来就返回 ok=False。

    只探「盘根」，不探每个文件 —— 盘根读不出来时，底下的结论全都不可信
    （exists=False 可能只是读失败）。这样删除/移动不会在坏盘上照着错的结论动手。
    """
    if organizer_mod is None:
        return {"ok": True}
    try:
        disk = organizer_mod.path_disk(path)
        root = (disk or {}).get("root") or ""
    except Exception:            # noqa: BLE001
        return {"ok": True}
    if not root:
        return {"ok": True}
    res = probe_path(root, ttl=ttl)
    if res.get("ok"):
        return {"ok": True, "root": root}
    return {"ok": False, "root": root,
            "error": "盘根 %s 读不出来（%s）；为避免误删/误移，这次操作没有执行。"
                     "请先修盘（chkdsk / 查 SMART）。" % (root, res.get("error"))}
