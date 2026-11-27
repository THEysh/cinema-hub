#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""账本事件驱动写入（迭代 B1）。

背景：`resources.db` 以前只能靠「同步 qB」全量重扫才对得上账 —— 入库、移动、
删除、还原这四件事都只改 `organized.json`（入库记录），账本要等到用户下次点
同步才知道发生了什么。于是界面上会出现「刚删掉的东西还挂在账本里」这类假象。

这里给四个写入口各配一个事件函数，直接把结果并进账本：

    on_organize()   入库/重新整理完成 → 建行或更新 save_path / expected_files
    on_relocate()   移动/改名完成     → 路径键的行跟着改到新位置
    on_delete()     删除完成         → 按 hash + 按路径把这个资源的行清掉
    on_restore()    回收站还原完成   → 把还原回来的落点重新建行

设计约束（很重要）：
  · **fail-soft**：账本只是「仪表盘」，它坏了绝不能连带把删除/移动弄挂。
    每个函数内部 try/except 全包，出问题只打印一行日志。
  · **不假装知道得比实际多**：入库事件只能证明「这些文件已经链进库了」，
    所以只写 disk_exists/disk_status/expected_files，绝不碰 qB 与 PT 字段
    （那些等 L1/L3 自己来写）。
  · **幂等**：同一个事件重放两次结果一样（upsert / delete 本身幂等）。
"""

import os
import time
from typing import Any, Dict, Iterable, List

import resource_ledger as rl


def _ledger():
    try:
        return rl.get_default_ledger()
    except Exception as exc:                    # noqa: BLE001
        print(f"[ledger-events] 取账本失败：{type(exc).__name__}: {exc}")
        return None


def _rel_names(rec: Dict[str, Any], src: str) -> List[str]:
    """入库记录里文件的「相对下载路径」列表，供 L2 核对磁盘时逐个对照。"""
    out: List[str] = []
    src_n = rl.normalize_path(src)
    for f in (rec.get("files") or []):
        if not isinstance(f, dict):
            continue
        p = str(f.get("from") or f.get("to") or "").strip()
        if not p:
            continue
        pn = rl.normalize_path(p)
        rel = ""
        if src_n and pn.startswith(src_n.rstrip("/") + "/"):
            rel = pn[len(src_n.rstrip("/")) + 1:]
        else:
            rel = os.path.basename(pn)
        if rel:
            out.append(rel)
    return out


def _total_size(rec: Dict[str, Any]) -> int:
    total = 0
    for f in (rec.get("files") or []):
        if isinstance(f, dict):
            try:
                total += int(f.get("size") or 0)
            except (TypeError, ValueError):
                pass
    return total


def _write_entry(led, src, rec):
    """把**一条**入库记录写进账本（建行/更新 + 文件明细）。返回 True 表示写了。

    抽出来是为了让「补建账本里缺失的行」也走同一条写入口 —— 自己拼一份 payload
    会绕过这里所有的不变式（save_path 必须是绝对路径、不碰 qB/PT 字段、明细要一起写）。
    2026-11-27 实盘：一条记录在账本里整行缺失（事故期间被删），走这里补回来即可。
    """
    if not isinstance(rec, dict):
        return False
    now = int(time.time())
    h = str(rec.get("hash") or "").strip().lower()
    target = str(rec.get("target") or "").strip()
    # 记录表的键**不一定是绝对路径**（新版记录用条目名做键），而 save_path 必须是
    # 绝对下载路径 —— 否则账本行会存成 save_path="_hs_b1" 这种相对值，按路径删/查全对不上
    # （B1 实盘演练第一次就踩到了）。优先 rec["src"]。
    src_abs = str(rec.get("src") or "").strip()
    if not (src_abs.startswith("/") or (len(src_abs) > 1 and src_abs[1] == ":")):
        src_abs = str(src) if str(src).startswith("/") else src_abs
    rid = h or rl.make_resource_id("", target or src_abs)
    if not rid:
        return False
    names = _rel_names(rec, src_abs)
    _abs = src_abs.startswith("/") or (len(src_abs) > 1 and src_abs[1] == ":")
    payload: Dict[str, Any] = {
        "resource_id": rid,
        "disk_exists": 1,
        "disk_status": "ok",
        "disk_file_count": len(names),
        "last_disk_scan_at": now,
    }
    if _abs:
        payload["save_path"] = src_abs
    else:
        # 拿不到绝对下载路径就别写 save_path —— 写成 "_hs_b1" 这种相对值，
        # 之后「按路径删除/按路径查」全都对不上（会留下删不掉的幽灵行）。
        print(f"[ledger-events] 入库事件缺绝对路径，跳过 save_path（{src!r}）")
    if h:
        payload["info_hash"] = h
    else:
        payload["is_local_only"] = 1
    name = str(rec.get("name") or "").strip()
    if name:
        payload["name"] = name
    size = _total_size(rec)
    if size:
        payload["total_size"] = size
    if names:
        payload["expected_files"] = names
    led.upsert_resource(payload)
    # 库内文件明细（B32）：账本要能自己回答「删这条记录该删哪些库内文件」，
    # 光有 expected_files（qB 声明）不够 —— 那只说明种子里有什么。
    try:
        # ★ 只记「真的在媒体库里」的那些（B4b 实盘发现）：老记录的 `files[]` 里混着
        #   `state=exists` 且 `to` 指向**下载目录源文件**的补登行，那不是库内文件，
        #   记进明细会让「删这条记录该删什么」和记录说法不一致（交叉核对一跑就红）。
        _rows = rec.get("files") or []
        try:
            import organizer as _O
            _keep, _ = _O.lib_paths_of([f.get("to") for f in _rows
                                        if isinstance(f, dict) and f.get("to")])
            _keep = set(_keep)
            if _keep:
                _rows = [f for f in _rows
                         if not f.get("to") or str(f.get("to")) in _keep]
        except Exception:                       # noqa: BLE001 拿不到库根就按原样写
            pass
        led.set_files(rid, _rows, src_abs)
    except Exception as exc:                    # noqa: BLE001 明细失败不拖垮入库事件
        print(f"[ledger-events] 入库事件写文件明细失败（{src}）："
              f"{type(exc).__name__}: {exc}")
    return True


def on_organize(entries: Dict[str, Any], ledger: Any = None) -> int:
    """入库完成后调用：`entries` 是 {下载路径: 记录}，只传**这一次**动过的那些。

    返回写进账本的条数（0 表示没有可写的东西或出错了）。
    """
    led = ledger or _ledger()
    if led is None or not isinstance(entries, dict):
        return 0
    now = int(time.time())
    written = 0
    for src, rec in entries.items():
        try:
            if _write_entry(led, src, rec):
                written += 1
        except Exception as exc:                # noqa: BLE001 fail-soft
            print(f"[ledger-events] 入库事件写账本失败（{src}）："
                  f"{type(exc).__name__}: {exc}")
    return written


def on_relocate(old_target: str, new_target: str, entry: Any = None,
                ledger: Any = None) -> int:
    """移动/改名完成后调用：把「路径键」的行搬到新位置。

    有 info_hash 的行 `save_path` 记的是 qB 的 content_path（下载区），移动媒体库
    不改它，所以这里**不动 hash 行**；只有「纯本地/按路径登记」的行需要跟着走。
    返回改动的行数。
    """
    led = ledger or _ledger()
    old_n = rl.normalize_path(old_target)
    new_n = rl.normalize_path(new_target)
    if led is None or not old_n or not new_n or old_n == new_n:
        return 0
    changed = 0
    try:
        rid = rl.make_resource_id("", old_n)
        row = led.get_resource(rid)
        if row:
            # 路径键的行必须**换键**：resource_id 就是路径哈希，只改 save_path
            # 会留下「键指向老路径、内容指向新路径」的僵尸行（界面按新路径查不到它）。
            new_rid = rl.make_resource_id("", new_n)
            payload = {k: v for k, v in row.items()
                       if k not in ("resource_id", "status", "status_reason", "updated_at")}
            payload["resource_id"] = new_rid
            payload["save_path"] = new_n
            try:
                _files = led.files_of(rid)
            except Exception:                   # noqa: BLE001
                _files = []
            led.delete_resource(rid)
            led.upsert_resource(payload)
            if _files:
                # 明细是按 resource_id 存的行 —— 换了键必须搬过去，否则会跟着老键一起被删掉
                led.set_files(new_rid,
                              [{"to": f.get("path"), "from": f.get("src"),
                                "state": f.get("state")} for f in _files],
                              str(payload.get("save_path") or ""))
            changed += 1
    except Exception as exc:                    # noqa: BLE001 fail-soft
        print(f"[ledger-events] 移动事件写账本失败：{type(exc).__name__}: {exc}")
    return changed


def on_delete(srcs: Iterable[str] = (), hashes: Iterable[str] = (),
              targets: Iterable[str] = (), ledger: Any = None) -> int:
    """删除完成后调用：这个资源的行全部清掉（按 hash + 按落点路径）。

    只删账本行，不动磁盘、不动 qB —— 那些事删除流程自己已经做完了。
    """
    led = ledger or _ledger()
    if led is None:
        return 0
    n = 0
    try:
        for h in (hashes or ()):
            hs = str(h or "").strip().lower()
            if hs and led.delete_resource(hs):
                n += 1
    except Exception as exc:                    # noqa: BLE001 fail-soft
        print(f"[ledger-events] 删除事件（按 hash）失败：{type(exc).__name__}: {exc}")
    try:
        for p in list(srcs or ()) + list(targets or ()):
            if p:
                n += led.delete_by_path(str(p))
    except Exception as exc:                    # noqa: BLE001 fail-soft
        print(f"[ledger-events] 删除事件（按路径）失败：{type(exc).__name__}: {exc}")
    return n


def on_restore(restored: Iterable[str], entries: Any = None,
               ledger: Any = None) -> int:
    """回收站还原完成后调用：把还原回来的落点重新登记进账本。

    `restored` 是还原到原位的绝对路径；`entries` 可以是 organizer 的记录表
    （{src: rec}），用来补齐 hash / 名字 / 文件清单。找不到对应记录就只登记
    「这条路线上有文件」，等下次核对磁盘再补细节。
    """
    led = ledger or _ledger()
    if led is None:
        return 0
    now = int(time.time())
    recs = entries if isinstance(entries, dict) else {}
    # 记录表以「下载路径」为键，而还原的是媒体库路径；先用落点反查一次
    by_target: Dict[str, Dict[str, Any]] = {}
    for src, rec in recs.items():
        if isinstance(rec, dict):
            t = rl.normalize_path(str(rec.get("target") or ""))
            if t:
                by_target[t] = rec
            by_target[rl.normalize_path(str(src))] = rec

    written = 0
    for path in (restored or ()):
        try:
            if isinstance(path, dict):        # 有的调用方给的是 {to: 原路径} 行
                path = path.get("to") or path.get("path") or path.get("dst") or ""
                if not path:
                    continue
            pn = rl.normalize_path(str(path))
            if not pn:
                continue
            rec = by_target.get(pn) or {}
            h = str(rec.get("hash") or "").strip().lower()
            rid = h or rl.make_resource_id("", pn)
            payload: Dict[str, Any] = {
                "resource_id": rid,
                "save_path": str(rec.get("src") or pn) if rec else pn,
                "disk_exists": 1,
                "disk_status": "ok",
                "last_disk_scan_at": now,
            }
            if h:
                payload["info_hash"] = h
            if rec.get("name"):
                payload["name"] = str(rec["name"])
            names = _rel_names(rec, str(rec.get("src") or "")) if rec else []
            if names:
                payload["expected_files"] = names
            led.upsert_resource(payload)
            if rec.get("files"):
                try:
                    led.set_files(rid, rec.get("files") or [],
                                  str(rec.get("src") or ""))
                except Exception as exc:        # noqa: BLE001
                    print(f"[ledger-events] 还原事件写文件明细失败（{path}）："
                          f"{type(exc).__name__}: {exc}")
            written += 1
        except Exception as exc:                # noqa: BLE001 fail-soft
            print(f"[ledger-events] 还原事件写账本失败（{path}）："
                  f"{type(exc).__name__}: {exc}")
    return written


def on_sync_files(entries: Any = None, ledger: Any = None,
                  dry_run: bool = False, only_diff: bool = True,
                  create_missing: bool = False) -> Dict[str, int]:
    """把入库记录里的 `files[]` **对齐**进账本明细表（B32 的定期校准）。

    为什么要它：明细除了事件钩子写，还必须在记录被 organizer 改过之后跟上
    （重新识别、补链、`files[]` 增减）。实盘 2026-11-27：回填完 5 分钟，
    organizer 又给一条记录补了 2 个文件 —— 账本明细立刻落后，深层比对就报不一致。
    与其等下一次手工回填，不如每次差异快照时顺手校准（只在条数不同的时候写）。

    `only_diff=True`（默认）只处理条数对不上的，正常情况下一次都不写。
    返回 `{checked, updated, files, skipped}`；`skipped` 是「账本里没有这一行」的记录数 ——
    不新建行是刻意的（新建行是 L1/L2 的事），但要报出来，否则会像 2026-11-27 那次一样
    静默跳过后看起来「一切正常」。
    """
    led = ledger or _ledger()
    if led is None:
        return {"checked": 0, "updated": 0, "files": 0, "skipped": 0, "created": 0}
    recs = entries if isinstance(entries, dict) else dict(__import__("organizer")._org_items())
    try:
        counts = led.file_counts()
    except Exception as exc:                    # noqa: BLE001
        print(f"[ledger-events] 校准明细：查计数失败 {type(exc).__name__}: {exc}")
        return {"checked": 0, "updated": 0, "files": 0, "skipped": 0, "created": 0}
    checked = updated = files_n = skipped = created = 0
    for key, rec in recs.items():
        if not isinstance(rec, dict):
            continue
        h = str(rec.get("hash") or rec.get("info_hash") or "").strip().lower()
        src_abs = str(rec.get("src") or "").strip()
        if not (src_abs.startswith("/") or (len(src_abs) > 1 and src_abs[1] == ":")):
            src_abs = str(key) if str(key).startswith("/") else src_abs
        rid = h or rl.make_resource_id("", rl.normalize_path(src_abs))
        if not rid or rid not in counts and h not in counts:
            # 账本里没这行。默认不新建（新建行是 L1/L2 的事），但要计数 ——
            # 否则会像 2026-11-27 那次一样静默跳过、看起来「一切正常」。
            # create_missing=True 时走**同一个写入口**（_write_entry）补建：
            # 事故后有一条记录的行整行丢了，补回来不该靠手改数据库。
            if create_missing and not dry_run:
                try:
                    if _write_entry(led, key, rec):
                        created += 1
                        continue
                except Exception as exc:        # noqa: BLE001
                    print(f"[ledger-events] 补建账本行失败（{key}）："
                          f"{type(exc).__name__}: {exc}")
            skipped += 1
            continue
        rid = rid if rid in counts else h
        checked += 1
        want = {rl.normalize_path(str(f.get("to") or ""))
                for f in (rec.get("files") or []) if isinstance(f, dict)}
        want.discard("")
        have = int(counts.get(rid) or 0)
        if only_diff and len(want) == have:
            continue
        if dry_run:
            updated += 1
            files_n += len(want)
            continue
        try:
            n = led.set_files(rid, rec.get("files") or [], src_abs)
            updated += 1
            files_n += n
        except Exception as exc:                # noqa: BLE001 fail-soft
            print(f"[ledger-events] 校准明细失败（{key}）：{type(exc).__name__}: {exc}")
    return {"checked": checked, "updated": updated, "files": files_n,
            "skipped": skipped, "created": created}
