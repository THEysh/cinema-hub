# -*- coding: utf-8 -*-
"""文件身份追踪与做种锚点引擎（Mode A：移动/打散不断种 + 主动删除精准识别）。

核心设计（彻底脱离「按路径字符串认文件」的脆弱模式）：
  1. 双层文件身份证：
     - 一级指纹：(st_dev, st_ino, size) —— NTFS 同盘内任意移动、改名、把合集打散到多个目录，
       st_ino 恒定不变；扫描只做 os.scandir / stat，0 字节文件内容读取。
     - 二级指纹：size + FastHash（头 64KB + 中 64KB + 尾 64KB blake2b），仅在首次建档或
       跨物理盘搬家（st_ino 未命中）时懒计算。
  2. 隐藏做种锚点层（.seed_vault/<infohash>/）：
     - 在同盘根下用 0 空间硬链接（os.link）维护种子原始目录树供 qB 做种；
     - 即使媒体库里把 13 部合集打散到 13 个文件夹并全部改名，qB 依然 100% 连续做种；
     - 哪怕旧种子直接在 /downloads 里被打散改名，也能按 st_ino 自动 0 空间重新拼回
       .seed_vault/<infohash>/ 并切 qB setLocation 续种。
  3. Mode A 主动删除语义：
     - 当某个曾入库的文件在媒体库消失，且全盘 st_ino + 跨盘 FastHash 均不存在（确认为主动删除，非移动）：
       · 立刻通知 qB 将该文件设为 priority=0（跳过），确保同一合集其余文件（如剩余 12/13 部）继续做种不红种；
       · 将做种仓里对应的那 1 份移入 <disk>/.trash/vault_deleted/<hash12>/（同卷秒级 rename，保留 7 天）；
       · 账本标记 state='deleted_media'，在运维页高亮提示，供用户选择：
           - 「补」：7 天内从回收站 0 空间硬链接秒恢复回片库+做种仓；超期则把 qB priority 改回 1 重新下载补齐；
           - 「忽略」：标记 ignored=1，剩余文件回归绿色正常做种，不再告警。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any, Dict, List, Optional, Set, Tuple

import resource_ledger as rl


VAULT_DIRNAME = ".seed_vault"
TRASH_SUBDIR = "vault_deleted"
_SKIP_DIRS = frozenset({
    ".trash", ".finder", ".subtitle", "temp_dl", "brush", "$recycle.bin",
    "system volume information", ".git",
})
_FAST_CHUNK = 65536
_GENERIC_MEDIA_DIRS = frozenset({
    "media", "movies", "tv", "adult", "music", "books", "other",
    "shortvideo", "onlyfans", "里番", "国漫", "日番", "美剧", "日剧", "韩剧",
    "华语电影", "欧美电影", "日韩电影", "其他动画", "动画电影", "纪录片",
})


def _meaningful_folder_name(media_path: str) -> str:
    """从媒体库文件路径提炼用户友好的展示目录名（如 .../ShortVideo/SampleCreatorA/a.mp4 → SampleCreatorA，
    .../tv/海贼王/Season 21/E01.mp4 → 海贼王）。"""
    p = _norm(media_path)
    if not p:
        return ""
    # 取 /media/ 之后的相对路径段
    low = p.lower()
    m_idx = low.find("/media/")
    rel = p[m_idx + 7:] if m_idx >= 0 else p.lstrip("/")
    segs = [s for s in rel.split("/") if s]
    if len(segs) <= 1:
        return ""
    # 去掉文件名，自顶向下跳过通用分类目录（adult/ShortVideo/tv/movies 等，忽略零宽字符），
    # 取第一层有意义的合集/片名目录（如 .../ShortVideo/SampleCreatorA/日常视频/a.mp4 → SampleCreatorA，
    # .../ShortVideo/SampleCreatorB/P/1.jpg → SampleCreatorB，.../tv/海贼王/Season 21/E01.mp4 → 海贼王）。
    dir_segs = segs[:-1]
    for seg in dir_segs:
        s_clean = seg
        for ch in "\u200b\u200c\u200d\u2060\ufeff\u00a0":
            s_clean = s_clean.replace(ch, "")
        s_low = s_clean.strip().lower()
        if not s_low or s_low in _GENERIC_MEDIA_DIRS:
            continue
        if s_low.startswith("season ") or s_low.startswith("specials") or (
            s_low.startswith("s") and s_low[1:].isdigit()
        ):
            continue
        return s_clean.strip()
    return ""


def derive_display_name(tracks: List[Dict[str, Any]]) -> str:
    """若一个资源 >=80% 的存活媒体文件落在同一个有意义的片库目录下，则以该目录名作为主展示名
    （用户在片库把文件夹改名成「SampleCreatorA」，运维页自动跟着显示「SampleCreatorA」+ 小字原种名）。"""
    counts: Dict[str, int] = {}
    total = 0
    for t in tracks or ():
        if t.get("state") not in ("ok", "moved", "cross_disk"):
            continue
        mp = str(t.get("media_path") or "")
        if not mp:
            continue
        nm = _meaningful_folder_name(mp)
        if not nm:
            continue
        counts[nm] = counts.get(nm, 0) + 1
        total += 1
    if not total or not counts:
        return ""
    best_name, best_cnt = max(counts.items(), key=lambda kv: kv[1])
    if best_cnt * 100 >= total * 80:
        return best_name
    return ""


def fast_hash(path: str, size: Optional[int] = None, chunk: int = _FAST_CHUNK) -> str:
    """头 64KB + 中 64KB + 尾 64KB 的快速内容指纹（blake2b-128，读取 <= 192KB）。"""
    try:
        st = os.stat(path)
        sz = st.st_size if size is None else int(size)
        if sz <= 0:
            return ""
        h = hashlib.blake2b(digest_size=16)
        h.update(str(sz).encode("ascii"))
        offs = [0]
        if sz > chunk * 3:
            offs.append(max(0, (sz // 2) - (chunk // 2)))
        if sz > chunk:
            offs.append(max(0, sz - chunk))
        with open(path, "rb", buffering=0) as fh:
            for off in offs:
                fh.seek(off)
                h.update(fh.read(chunk))
        return h.hexdigest()
    except OSError:
        return ""


def _norm(p: str) -> str:
    return rl.normalize_path(p)


def _same_prefix(path: str, root: str) -> bool:
    p = _norm(path)
    r = _norm(root)
    if not p or not r:
        return False
    return p == r or p.startswith(r + "/")


def _disk_root_of(path: str, disk_roots: List[str]) -> str:
    """找出路径所属的盘根（按最长前缀匹配，兼容 /data 与 /data/d2）。"""
    p = _norm(path)
    if not p:
        return ""
    best = ""
    for dr in sorted((_norm(x) for x in disk_roots if x), key=len, reverse=True):
        if _same_prefix(p, dr):
            best = dr
            break
    return best


def vault_dir_for(disk_root: str, info_hash: str) -> str:
    """返回指定盘上某个种子的做种锚点目录：<disk_root>/.seed_vault/<hash>。"""
    h = str(info_hash or "").strip().lower()
    dr = _norm(disk_root)
    if not dr or not h:
        return ""
    return f"{dr}/{VAULT_DIRNAME}/{h}"


def _safe_join_rel(base_dir: str, rel: str) -> str:
    clean = str(rel or "").replace("\\", "/").lstrip("/")
    parts = [s for s in clean.split("/") if s not in ("", ".", "..")]
    if not parts:
        return ""
    return os.path.join(base_dir, *parts)


def _hardlink_or_same(src: str, dst: str) -> bool:
    """同卷零空间硬链接：dst 若已是同一 inode 直接返回 True；否则先建临时硬链再原子替换，绝不先删后链。"""
    if not src or not dst or not os.path.isfile(src):
        return False
    try:
        st_s = os.stat(src)
    except OSError:
        return False
    if os.path.exists(dst):
        try:
            st_d = os.stat(dst)
            if (st_d.st_dev, st_d.st_ino) == (st_s.st_dev, st_s.st_ino):
                return True
        except OSError:
            pass
    parent = os.path.dirname(dst)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if not os.path.exists(dst):
        try:
            os.link(src, dst)
            return True
        except OSError:
            return False
    tmp_dst = f"{dst}.linktmp.{os.getpid()}.{time.time_ns()}"
    try:
        os.link(src, tmp_dst)
        os.replace(tmp_dst, dst)
        return True
    except OSError:
        try:
            if os.path.exists(tmp_dst):
                os.unlink(tmp_dst)
        except OSError:
            pass
        return False


class DiskIndex:
    """一次轻量全盘 stat 索引（不读文件内容），支持 O(1) 按 inode 和按 size 反查。"""

    def __init__(self) -> None:
        self.by_ino: Dict[Tuple[int, int], List[str]] = {}
        self.by_size: Dict[int, List[str]] = {}
        self.by_path: Dict[str, Tuple[int, int, int, int]] = {}  # path -> (dev, ino, size, nlink)
        self.media_roots: List[str] = []
        self.disk_roots: List[str] = []
        self.healthy_disks: Set[str] = set()
        self.media_counts: Dict[str, int] = {}

    def is_media_path(self, path: str) -> bool:
        return any(_same_prefix(path, mr) for mr in self.media_roots)

    def media_paths_for_ino(self, dev: int, ino: int) -> List[str]:
        if not ino:
            return []
        return [p for p in self.by_ino.get((dev, ino), ()) if self.is_media_path(p)]

    def all_paths_for_ino(self, dev: int, ino: int) -> List[str]:
        if not ino:
            return []
        return list(self.by_ino.get((dev, ino), ()))

    def find_media_by_fasthash(self, size: int, want_hash: str, prefer_disk: str = "") -> Tuple[str, bool]:
        """全盘内容指纹兜底（覆盖「同盘独立副本改名/移动」与「跨盘搬家」）。

        按精确字节大小缩小候选，再比对 FastHash。
        返回 (匹配到的媒体路径, 是否同盘)；同盘候选优先。
        """
        if size <= 0 or not want_hash:
            return "", False
        cands = [p for p in self.by_size.get(size, ()) if self.is_media_path(p)]
        if not cands:
            return "", False
        if prefer_disk:
            # 同盘候选排前面，优先匹配同盘副本移动
            cands.sort(key=lambda p: (0 if _same_prefix(p, prefer_disk) else 1, p))
        for p in cands:
            if fast_hash(p, size=size) == want_hash:
                same_disk = bool(prefer_disk and _same_prefix(p, prefer_disk))
                return p, same_disk
        return "", False


def build_disk_index(disk_roots: List[str], media_roots: Optional[List[str]] = None) -> DiskIndex:
    """扫描各盘的 media / downloads / .seed_vault，构造内存 inode 索引（只做 stat，0 内容读）。"""
    idx = DiskIndex()
    norm_disks = [_norm(d) for d in disk_roots if d]
    idx.disk_roots = norm_disks
    if media_roots:
        idx.media_roots = [_norm(m) for m in media_roots if m]
    else:
        idx.media_roots = [f"{d}/media" for d in norm_disks]

    def _walk_dir(root_dir: str, disk_root: str, count_media: bool = False) -> int:
        cnt = 0
        stack = [root_dir]
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        nm = entry.name
                        low = nm.lower()
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                if low in _SKIP_DIRS or nm.startswith("."):
                                    # 允许扫 .seed_vault 自身（入口调用），跳过其内部隐藏杂项
                                    if low != VAULT_DIRNAME:
                                        continue
                                stack.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                st = entry.stat(follow_symlinks=False)
                                # Windows 上 DirEntry.stat() 出于性能不取 NTFS FileIndex（st_ino=0），
                                # 退回 os.stat() 即可拿到真实 64 位 st_ino；Linux 容器内 st_ino 非 0，无额外开销。
                                if not st.st_ino:
                                    st = os.stat(entry.path)
                                p = _norm(entry.path)
                                key_ino = (int(st.st_dev), int(st.st_ino))
                                sz = int(st.st_size)
                                nl = int(st.st_nlink)
                                idx.by_path[p] = (key_ino[0], key_ino[1], sz, nl)
                                if key_ino[1]:
                                    idx.by_ino.setdefault(key_ino, []).append(p)
                                if sz > 0:
                                    idx.by_size.setdefault(sz, []).append(p)
                                cnt += 1
                        except OSError:
                            continue
            except OSError:
                continue
        if count_media:
            idx.media_counts[disk_root] = idx.media_counts.get(disk_root, 0) + cnt
        return cnt

    for dr in norm_disks:
        media_dir = f"{dr}/media"
        if not os.path.isdir(media_dir):
            continue
        idx.healthy_disks.add(dr)
        _walk_dir(media_dir, dr, count_media=True)
        for sub in ("downloads", VAULT_DIRNAME):
            sub_dir = f"{dr}/{sub}"
            if os.path.isdir(sub_dir):
                _walk_dir(sub_dir, dr, count_media=False)

    return idx


def _qb_json(qb_client: Any, path: str, default: Any) -> Any:
    if qb_client is None:
        return default
    try:
        raw = qb_client.call(path) or ""
        data = json.loads(raw) if isinstance(raw, str) else (raw or default)
        return data if isinstance(data, type(default)) else default
    except Exception:       # noqa: BLE001
        return default


def _qb_set_file_prio(qb_client: Any, info_hash: str, file_indices: List[int], prio: int) -> bool:
    """设置 qB 种子内指定文件序号的优先级（0=跳过不下载，1=正常下载）。"""
    if qb_client is None or not info_hash or not file_indices:
        return False
    ok_any = False
    for idx in file_indices:
        try:
            qb_client.call(
                "/api/v2/torrents/filePrio",
                {"hash": info_hash, "id": str(int(idx)), "priority": str(int(prio))},
            )
            ok_any = True
        except Exception:       # noqa: BLE001
            continue
    return ok_any


def _qb_set_location(qb_client: Any, info_hash: str, location: str) -> bool:
    if qb_client is None or not info_hash or not location:
        return False
    try:
        qb_client.call(
            "/api/v2/torrents/setLocation",
            {"hashes": info_hash, "location": location},
        )
        return True
    except Exception:       # noqa: BLE001
        return False


def _qb_resume(qb_client: Any, info_hash: str) -> bool:
    if qb_client is None or not info_hash:
        return False
    for ep in ("/api/v2/torrents/start", "/api/v2/torrents/resume"):
        try:
            qb_client.call(ep, {"hashes": info_hash})
            return True
        except Exception:       # noqa: BLE001
            continue
    return False


def _move_to_vault_trash(src_path: str, disk_root: str, info_hash: str, orig_rel: str) -> str:
    """把被主动删除文件的做种仓副本同卷 rename 到 <disk>/.trash/vault_deleted/<hash12>/（7天可秒恢复）。"""
    if not src_path or not os.path.isfile(src_path):
        return ""
    dr = _norm(disk_root)
    if not dr:
        return ""
    trash_base = os.path.join(dr, ".trash", TRASH_SUBDIR, (info_hash or "local")[:12])
    dst = _safe_join_rel(trash_base, orig_rel)
    if not dst:
        return ""
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(dst):
            os.remove(dst)
        os.replace(src_path, dst)
        return _norm(dst)
    except OSError:
        return ""


def _resolve_seed_file_path(save_path: str, orig_rel: str) -> str:
    """解析 qB 种子的某条文件在磁盘上的实际路径（兼容 save_path 是目录或单文件）。"""
    sp = _norm(save_path)
    rel = str(orig_rel or "").replace("\\", "/").lstrip("/")
    if not sp or not rel:
        return ""
    if os.path.isfile(sp):
        return sp
    cand1 = _safe_join_rel(sp, rel)
    if cand1 and os.path.isfile(cand1):
        return _norm(cand1)
    parent = os.path.dirname(sp)
    cand2 = _safe_join_rel(parent, rel) if parent else ""
    if cand2 and os.path.isfile(cand2):
        return _norm(cand2)
    # 即使文件暂不存在，也返回预期的标准路径（便于硬链接回填）
    # 判断 sp 是否已经以种子根文件夹名结尾
    top = rel.split("/", 1)[0]
    if os.path.basename(sp) == top and "/" in rel:
        return _norm(_safe_join_rel(parent, rel))
    return _norm(cand1)


def _is_ignored_torrent(tor: Dict[str, Any]) -> bool:
    """跳过刷流临时种和预览临时种。"""
    tags = {x.strip().lower() for x in str(tor.get("tags") or "").split(",") if x.strip()}
    if "preview" in tags or "brush" in tags:
        return True
    sp = _norm(str(tor.get("save_path") or ""))
    if "/temp_dl/preview/" in sp or "/brush/" in sp or sp.endswith("/brush"):
        return True
    return False


def migrate_torrent_to_vault(
    ledger: rl.ResourceLedger,
    resource_id: str,
    qb_client: Any,
    disk_roots: List[str],
    disk_index: Optional[DiskIndex] = None,
    seedguard_mod: Any = None,
) -> Dict[str, Any]:
    """把指定种子迁移到隐藏做种锚点 .seed_vault/<hash>/（0 空间硬链接，支持打散合集自动重拼）。"""
    item = ledger.get_resource(resource_id)
    if not item:
        return {"ok": False, "error": f"未找到资源：{resource_id}"}
    ih = str(item.get("info_hash") or "").strip().lower()
    if not ih:
        return {"ok": False, "error": "该资源没有种子 info_hash，无需迁移做种锚点"}

    tor_list = _qb_json(qb_client, "/api/v2/torrents/info?hashes=" + ih, [])
    if not tor_list:
        return {"ok": False, "error": "该种子当前不在 qB 中"}
    tor = tor_list[0]
    qb_save = _norm(str(tor.get("save_path") or item.get("save_path") or ""))
    qfiles = _qb_json(qb_client, "/api/v2/torrents/files?hash=" + ih, [])
    if not qfiles:
        return {"ok": False, "error": "读取 qB 种子文件列表失败"}

    idx = disk_index or build_disk_index(disk_roots)
    tracks = {t["orig_rel"]: t for t in ledger.get_file_tracks(resource_id)}

    # 确定目标盘根（优先当前 save_path 所在盘，其次已追踪文件所在盘）
    dr = _disk_root_of(qb_save, idx.disk_roots)
    if not dr:
        for t in tracks.values():
            dr = _disk_root_of(t.get("media_path") or t.get("vault_path") or "", idx.disk_roots)
            if dr:
                break
    if not dr and idx.disk_roots:
        dr = idx.disk_roots[0]
    if not dr:
        return {"ok": False, "error": "无法确定该种子所在数据盘"}

    vdir = vault_dir_for(dr, ih)
    if _same_prefix(qb_save, vdir):
        return {"ok": True, "already": True, "vault_path": vdir, "msg": "该种子已在做种锚点内"}

    linked = 0
    reassembled = 0
    skipped = 0
    missing = 0
    new_tracks: List[Dict[str, Any]] = []
    now = int(time.time())

    # 先检查种子所有活跃文件是否在当前 qb_save 原位完好：
    # - 若全部完好且当前是做种态，不预先硬链接目标文件，直接让 qB setLocation 同卷秒级 rename
    #   （零校验！不会把机械盘推入 checkingUP 校验队列，且 /media 硬链接 st_ino 完全不变）；
    # - 若有缺失/被打散的文件，则先 0 空间硬链接拼回完整目录树再切 setLocation + 排队重校验。
    all_present_in_place = True
    active_files = []
    for f in qfiles:
        rel = _norm(str(f.get("name") or "")).lstrip("/")
        if not rel:
            continue
        fprio = int(f.get("priority") if f.get("priority") is not None else 1)
        tr = tracks.get(rel) or {}
        if fprio == 0 and tr.get("ignored"):
            continue
        src_chk = _resolve_seed_file_path(qb_save, rel)
        if not src_chk or not os.path.isfile(src_chk):
            all_present_in_place = False
            break
        active_files.append((f, rel, src_chk))

    tor_state = str(tor.get("state") or "")
    can_fast_rename = (
        all_present_in_place
        and bool(active_files)
        and tor_state in ("stalledUP", "uploading", "forcedUP", "queuedUP", "stoppedUP", "pausedUP")
        and float(tor.get("progress") or 0.0) >= 0.9999
    )

    if can_fast_rename:
        os.makedirs(vdir, exist_ok=True)
        if not _qb_set_location(qb_client, ih, vdir):
            return {"ok": False, "error": "调用 qB setLocation 切换做种锚点失败"}
        for f, rel, src_old in active_files:
            fidx = int(f.get("index") if f.get("index") is not None else -1)
            fsize = int(f.get("size") or 0)
            tr = tracks.get(rel) or {}
            dst = _safe_join_rel(vdir, rel)
            st_src = None
            try:
                st_src = os.stat(dst) if os.path.isfile(dst) else os.stat(src_old)
            except OSError:
                pass
            cur_dev = int(st_src.st_dev) if st_src else int(tr.get("st_dev") or 0)
            cur_ino = int(st_src.st_ino) if st_src else int(tr.get("st_ino") or 0)
            cur_sz = int(st_src.st_size) if st_src else fsize
            fh = tr.get("fast_hash") or (fast_hash(dst if os.path.isfile(dst) else src_old, size=cur_sz) if cur_sz > 0 else "")
            media_hits = idx.media_paths_for_ino(cur_dev, cur_ino) if cur_ino else []
            mpath = media_hits[0] if media_hits else (tr.get("media_path") or "")
            linked += 1
            new_tracks.append({
                "file_index": fidx,
                "orig_rel": rel,
                "size": cur_sz,
                "st_dev": cur_dev,
                "st_ino": cur_ino,
                "fast_hash": fh,
                "vault_path": _norm(dst),
                "media_path": mpath,
                "state": "ok",
                "trash_path": "",
                "ignored": 0,
                "note": "",
                "updated_at": now,
            })
        ledger.upsert_file_tracks(resource_id, new_tracks)
        ledger.patch_resource(resource_id, {
            "vault_path": vdir,
            "save_path": vdir,
            "disk_exists": 1,
            "disk_status": "ok",
            "disk_file_count": linked,
            "missing_files": [],
            "disk_sig": "",
        })
        return {
            "ok": True,
            "vault_path": vdir,
            "linked": linked,
            "reassembled": 0,
            "missing": 0,
            "skipped": skipped,
            "fast_move": True,
            "msg": f"已无校验秒迁入做种锚点（{linked} 个文件，媒体库硬链接零变动）",
        }

    for f in qfiles:
        rel = _norm(str(f.get("name") or "")).lstrip("/")
        if not rel:
            continue
        fidx = int(f.get("index") if f.get("index") is not None else -1)
        fsize = int(f.get("size") or 0)
        fprio = int(f.get("priority") if f.get("priority") is not None else 1)
        tr = tracks.get(rel) or {}
        if fprio == 0 and tr.get("ignored"):
            skipped += 1
            new_tracks.append({**tr, "file_index": fidx, "orig_rel": rel, "size": fsize, "updated_at": now})
            continue

        dst = _safe_join_rel(vdir, rel)
        src = _resolve_seed_file_path(qb_save, rel)
        used_reassemble = False
        if not src or not os.path.isfile(src):
            # 种子原位置缺失/被打散了：按 st_ino 或 FastHash 在全盘寻回！
            found = ""
            ino = int(tr.get("st_ino") or 0)
            dev = int(tr.get("st_dev") or 0)
            if ino:
                same_disk_hits = [p for p in idx.all_paths_for_ino(dev, ino) if _same_prefix(p, dr)]
                if same_disk_hits:
                    found = same_disk_hits[0]
            if not found and fsize > 0 and tr.get("fast_hash"):
                for cand in idx.by_size.get(fsize, ()):
                    if _same_prefix(cand, dr) and fast_hash(cand, size=fsize) == tr.get("fast_hash"):
                        found = cand
                        break
            if found:
                src = found
                used_reassemble = True

        if src and os.path.isfile(src) and _hardlink_or_same(src, dst):
            st = os.stat(dst)
            fh = tr.get("fast_hash") or fast_hash(dst, size=st.st_size)
            media_hits = idx.media_paths_for_ino(int(st.st_dev), int(st.st_ino))
            mpath = media_hits[0] if media_hits else (tr.get("media_path") or "")
            linked += 1
            if used_reassemble:
                reassembled += 1
            new_tracks.append({
                "file_index": fidx,
                "orig_rel": rel,
                "size": int(st.st_size),
                "st_dev": int(st.st_dev),
                "st_ino": int(st.st_ino),
                "fast_hash": fh,
                "vault_path": _norm(dst),
                "media_path": mpath,
                "state": "ok",
                "trash_path": "",
                "ignored": 0,
                "note": "已从散落路径零空间拼回锚点" if used_reassemble else "",
                "updated_at": now,
            })
        else:
            missing += 1
            new_tracks.append({
                **tr,
                "file_index": fidx,
                "orig_rel": rel,
                "size": fsize,
                "vault_path": _norm(dst),
                "state": "ignored" if tr.get("ignored") else "missing",
                "updated_at": now,
            })

    if linked == 0:
        return {"ok": False, "error": f"未能硬链接任何文件到做种锚点（缺失 {missing} 个）"}

    if not _qb_set_location(qb_client, ih, vdir):
        return {"ok": False, "error": "调用 qB setLocation 切换做种锚点失败"}

    if reassembled > 0 or str(tor.get("state") or "") in ("missingFiles", "error"):
        if seedguard_mod is not None and hasattr(seedguard_mod, "request_recheck"):
            seedguard_mod.request_recheck(qb_client, ih, item.get("name") or ih[:8])
        else:
            _qb_resume(qb_client, ih)

    ledger.upsert_file_tracks(resource_id, new_tracks)
    patch_d: Dict[str, Any] = {
        "vault_path": vdir,
        "save_path": vdir,
        "disk_sig": "",
    }
    if missing == 0 and linked > 0:
        patch_d.update({
            "disk_exists": 1,
            "disk_status": "ok",
            "disk_file_count": linked,
            "missing_files": [],
        })
    ledger.patch_resource(resource_id, patch_d)
    extra = f"（其中 {reassembled} 个从打散/改名位置自动零空间拼回）" if reassembled else ""
    return {
        "ok": True,
        "vault_path": vdir,
        "linked": linked,
        "reassembled": reassembled,
        "missing": missing,
        "skipped": skipped,
        "msg": f"已迁移至做种锚点，零空间硬链接 {linked} 个文件{extra}",
    }


def reconcile_all(
    ledger: rl.ResourceLedger,
    qb_client: Any,
    disk_roots: List[str],
    media_roots: Optional[List[str]] = None,
    organizer_mod: Any = None,
    seedguard_mod: Any = None,
    apply_mode_a: bool = True,
    auto_vault: bool = True,
    disk_index: Optional[DiskIndex] = None,
) -> Dict[str, Any]:
    """Mode A 统一核对与自愈引擎：
      1. 媒体库内文件移动 / 改名 / 合集打散 → 按 st_ino 自动更新映射，0 影响做种；
      2. 做种侧文件被挪走 / 改名 / 打散 → 按 st_ino 自动 0 空间硬链接回填并排队重校验；
      3. 跨盘移动 → 按 size + FastHash 精准识别为 cross_disk，不误判删除；
      4. 片库主动删除（Mode A）→ 将 qB 对应文件设为 priority=0，做种仓副本移入 .trash 保留 7 天，
         剩余文件继续做种不中断，运维页高亮提示供用户「补」或「忽略」。
    """
    t0 = time.time()
    now = int(t0)
    idx = disk_index or build_disk_index(disk_roots, media_roots=media_roots)
    if not idx.healthy_disks:
        return {"ok": False, "error": "未检测到任何在线媒体盘，已熔断跳过核对"}

    # 拉取全量 qB 种子（一次请求）
    tor_map: Dict[str, Dict[str, Any]] = {}
    raw_tors = _qb_json(qb_client, "/api/v2/torrents/info", [])
    for t in raw_tors:
        if _is_ignored_torrent(t):
            continue
        h = str(t.get("hash") or "").strip().lower()
        if h:
            tor_map[h] = t

    items = ledger.list_resources(status="all", include_ignored=True).get("items") or []
    all_tracks = ledger.get_all_file_tracks()

    # 从 organizer 入库记录里提取已知 (info_hash -> {basename/rel -> media_path}) 便于首轮建档
    org_media_by_hash: Dict[str, Dict[str, str]] = {}
    if organizer_mod is not None and hasattr(organizer_mod, "_org_items"):
        try:
            for _k, rec in (organizer_mod._org_items() or []):
                if not isinstance(rec, dict):
                    continue
                ih_r = str(rec.get("hash") or "").strip().lower()
                if not ih_r:
                    continue
                mp = org_media_by_hash.setdefault(ih_r, {})
                for f in (rec.get("files") or []):
                    if isinstance(f, dict) and f.get("to") and f.get("from"):
                        mp[os.path.basename(str(f["from"]))] = _norm(str(f["to"]))
        except Exception:       # noqa: BLE001
            pass

    stats = {
        "resources_checked": 0,
        "files_tracked": 0,
        "auto_moved": 0,
        "seed_healed": 0,
        "cross_disk": 0,
        "mode_a_deleted": 0,
        "skipped_offline": 0,
    }

    for item in items:
        rid = item["resource_id"]
        ih = str(item.get("info_hash") or "").strip().lower()
        if not ih or ih not in tor_map:
            continue
        tor = tor_map[ih]
        qb_state = str(tor.get("state") or "")
        # 正在下载 / 校验 / 移动路径 / 暂停未下完的种子尚未就绪，跳过 Mode A 删片判定
        if (qb_state in rl.QB_DOWNLOADING_STATES
                or qb_state in rl.QB_TRANSITIONAL_STATES
                or (qb_state in rl.QB_PAUSED_DL_STATES and float(tor.get("progress") or 0.0) < 0.9999)):
            continue

        qb_save = _norm(str(tor.get("save_path") or item.get("save_path") or ""))
        dr = _disk_root_of(qb_save, idx.disk_roots)
        if dr and dr not in idx.healthy_disks:
            stats["skipped_offline"] += 1
            continue
        # 挂载熔断：该盘 media 目录为空但之前有大量已追踪媒体文件时，绝不触发删除！
        prev_list = all_tracks.get(rid) or []
        prev_map = {t["orig_rel"]: t for t in prev_list}
        if dr and idx.media_counts.get(dr, 0) == 0 and any(t.get("media_path") for t in prev_list):
            stats["skipped_offline"] += 1
            continue

        qfiles = _qb_json(qb_client, "/api/v2/torrents/files?hash=" + ih, [])
        if not qfiles:
            continue

        stats["resources_checked"] += 1
        updated_tracks: List[Dict[str, Any]] = []
        moved_cnt = 0
        deleted_cnt = 0
        ignored_cnt = 0
        need_recheck = False
        prio_zero_indices: List[int] = []
        pending_trash: List[Tuple[int, str, str, str, str]] = []
        org_map = org_media_by_hash.get(ih) or {}

        for f in qfiles:
            rel = _norm(str(f.get("name") or "")).lstrip("/")
            if not rel:
                continue
            fidx = int(f.get("index") if f.get("index") is not None else -1)
            fsize = int(f.get("size") or 0)
            fprio = int(f.get("priority") if f.get("priority") is not None else 1)
            prev = prev_map.get(rel) or {}
            was_ignored = bool(prev.get("ignored"))
            prev_media = _norm(str(prev.get("media_path") or ""))
            prev_ino = int(prev.get("st_ino") or 0)
            prev_media_ino = int(prev.get("media_ino") or 0)
            prev_dev = int(prev.get("st_dev") or 0)
            prev_fh = str(prev.get("fast_hash") or "")
            prev_trash = _norm(str(prev.get("trash_path") or ""))

            seed_p = _resolve_seed_file_path(qb_save, rel)
            seed_exists = bool(seed_p and os.path.isfile(seed_p))

            # 若上次已标记为「已忽略」且做种侧已被跳过，直接保持忽略态（除非用户在片库里又放回来了！）
            if was_ignored:
                # 如果用户手动把文件放回媒体库了，自动恢复正常
                revived = ""
                if prev_ino:
                    mh = idx.media_paths_for_ino(prev_dev, prev_ino)
                    if mh:
                        revived = mh[0]
                if not revived and prev_media and os.path.isfile(prev_media):
                    revived = prev_media
                if not revived:
                    ignored_cnt += 1
                    updated_tracks.append({
                        **prev,
                        "file_index": fidx,
                        "orig_rel": rel,
                        "size": fsize,
                        "vault_path": seed_p or prev.get("vault_path") or "",
                        "state": "ignored",
                        "ignored": 1,
                        "updated_at": now,
                    })
                    stats["files_tracked"] += 1
                    continue
                # 放回来了则清除忽略标记，走正常流程
                was_ignored = False

            # --- 阶段 1：刷新/确认文件的 (st_dev, st_ino, fast_hash) ---
            cur_dev, cur_ino, cur_size = prev_dev, prev_ino, fsize
            cur_fh = prev_fh
            if seed_exists:
                st_seed = idx.by_path.get(seed_p)
                if st_seed:
                    cur_dev, cur_ino, cur_size, _nl = st_seed
                else:
                    try:
                        st0 = os.stat(seed_p)
                        cur_dev, cur_ino, cur_size = int(st0.st_dev), int(st0.st_ino), int(st0.st_size)
                    except OSError:
                        pass
                if not cur_fh and cur_size > 0:
                    cur_fh = fast_hash(seed_p, size=cur_size)

            # --- 阶段 2：做种侧文件缺失 → 按 st_ino / FastHash 从媒体库或其他目录 0 空间硬链接自愈！ ---
            healed_note = ""
            if not seed_exists and fprio > 0 and prev.get("state") != "deleted_media":
                donor = ""
                if cur_ino:
                    hits = [p for p in idx.all_paths_for_ino(cur_dev, cur_ino)
                            if (not dr or _same_prefix(p, dr)) and p != seed_p]
                    if hits:
                        donor = hits[0]
                if not donor and cur_size > 0 and cur_fh:
                    for cand in idx.by_size.get(cur_size, ()):
                        if (not dr or _same_prefix(cand, dr)) and fast_hash(cand, size=cur_size) == cur_fh:
                            donor = cand
                            break
                if donor and seed_p and _hardlink_or_same(donor, seed_p):
                    seed_exists = True
                    need_recheck = True
                    stats["seed_healed"] += 1
                    healed_note = f"已从 {os.path.basename(donor)} 自动零空间硬链接修复做种"
                    try:
                        st0 = os.stat(seed_p)
                        cur_dev, cur_ino, cur_size = int(st0.st_dev), int(st0.st_ino), int(st0.st_size)
                    except OSError:
                        pass

            # --- 阶段 3：追踪媒体库侧路径（三层精准匹配，绝不把改名/独立副本移动误判成删除！） ---
            # 1) 同盘同 inode（硬链接）→ O(1)
            media_hits = idx.media_paths_for_ino(cur_dev, cur_ino) if cur_ino else []
            # 2) 同盘原媒体副本的独立 inode（曾被复制过导致与锚点不同 inode）→ O(1)
            if not media_hits and prev_media_ino and prev_media_ino != cur_ino:
                media_hits = idx.media_paths_for_ino(cur_dev, prev_media_ino)
            if not media_hits and not prev_media:
                # 首轮建档：若 organizer 记录里登记过且仍在盘上，认领它
                cand_org = org_map.get(os.path.basename(rel)) or ""
                if cand_org and os.path.isfile(cand_org):
                    media_hits = [cand_org]

            state = "ok"
            new_media = prev_media
            new_media_ino = prev_media_ino
            new_trash = prev_trash
            note = healed_note

            if media_hits:
                # 同盘媒体库里活着！（哪怕被移动到了全新目录、改了全新文件名）
                chosen = prev_media if prev_media in media_hits else media_hits[0]
                if prev_media and chosen != prev_media:
                    state = "moved"
                    moved_cnt += 1
                    stats["auto_moved"] += 1
                    note = f"已自动追踪移动/改名：{os.path.basename(prev_media)} → {chosen}"
                else:
                    state = "ok"
                new_media = chosen
                new_trash = ""
            elif prev.get("state") == "restoring" and fprio > 0:
                # 用户刚点了「补」，qB 正在重新下载/等待入库：
                # 若 qB 已下载完该文件（progress >= 0.9999 且 seed_exists），自动 0 空间硬链接回原媒体路径！
                fprog = float(f.get("progress") or 0.0)
                if seed_exists and fprog >= 0.9999 and prev_media:
                    if _hardlink_or_same(seed_p, prev_media):
                        state = "ok"
                        new_media = prev_media
                        note = "qB 补齐下载完成，已自动硬链接回片库"
                    else:
                        state = "restoring"
                        note = "下载已完成，等待硬链接回片库"
                else:
                    state = "restoring"
                    note = "正在通过 qB 重新下载补齐…"
            elif prev_media and not os.path.isfile(prev_media):
                # 曾入过媒体库，现在原路径没了，且 st_ino / media_ino 均未直接命中：
                # 3) 全盘（含同盘 + 跨盘！）按 size + FastHash 兜底比对，彻底杜绝把「同盘独立副本改名/移动」误判成删除！
                if not cur_fh and seed_exists and (cur_size or fsize) > 0:
                    cur_fh = fast_hash(seed_p, size=cur_size or fsize)
                fh_match, is_same_disk = idx.find_media_by_fasthash(
                    cur_size or fsize, cur_fh, prefer_disk=dr
                )
                if fh_match:
                    new_media = fh_match
                    new_trash = ""
                    if is_same_disk:
                        state = "moved"
                        moved_cnt += 1
                        stats["auto_moved"] += 1
                        note = f"已按内容指纹追踪移动/改名至 {fh_match}（与做种仓为独立副本）"
                    else:
                        state = "cross_disk"
                        stats["cross_disk"] += 1
                        note = f"已跨盘移动至 {fh_match}（当前双盘各占一份空间）"
                else:
                    # 100% 实锤：全盘 st_ino + media_ino + FastHash 均无匹配 → 用户在媒体库主动删除了该文件！
                    state = "deleted_media"
                    deleted_cnt += 1
                    if apply_mode_a and prev.get("state") != "deleted_media":
                        # Mode A：先记下待降优先级和待移入 .trash 的文件，循环结束后先通知 qB filePrio=0 再移文件，防做种占用/missingFiles
                        if fidx >= 0 and fprio > 0:
                            prio_zero_indices.append(fidx)
                        if seed_exists and dr:
                            pending_trash.append((len(updated_tracks), seed_p, dr, ih, rel))
                        stats["mode_a_deleted"] += 1
                        note = "片库已主动删除：已设为跳过（其余文件继续做种），做种副本已暂存回收站"
                    else:
                        note = prev.get("note") or "片库已主动删除（其余文件继续做种，可点「补」或「忽略」）"
            elif not seed_exists and fprio > 0:
                # 未曾入库、但做种侧文件也不见了
                if prev.get("state") == "deleted_media":
                    state = "deleted_media"
                    deleted_cnt += 1
                    note = prev.get("note") or "片库已主动删除（可点「补」或「忽略」）"
                else:
                    state = "missing"
                    deleted_cnt += 1
                    note = "做种文件缺失且全盘未找到同指纹文件"
            elif prev.get("state") == "restoring":
                state = "restoring" if fprio > 0 and not seed_exists else "ok"
                note = "正在通过 qB 重新下载补齐…" if state == "restoring" else ""

            # 记录当前媒体文件自身的真实 st_ino（哪怕是独立副本，下次改名也能 O(1) 秒追踪！）
            if new_media:
                st_m = idx.by_path.get(new_media)
                if st_m and st_m[1]:
                    new_media_ino = int(st_m[1])
                elif os.path.isfile(new_media):
                    try:
                        new_media_ino = int(os.stat(new_media).st_ino)
                    except OSError:
                        pass

            updated_tracks.append({
                "file_index": fidx,
                "orig_rel": rel,
                "size": cur_size or fsize,
                "st_dev": cur_dev,
                "st_ino": cur_ino,
                "media_ino": new_media_ino,
                "fast_hash": cur_fh,
                "vault_path": seed_p,
                "media_path": new_media,
                "state": state,
                "trash_path": new_trash,
                "ignored": 0,
                "note": note,
                "updated_at": now,
            })
            stats["files_tracked"] += 1

        if prio_zero_indices:
            _qb_set_file_prio(qb_client, ih, prio_zero_indices, 0)
        for _t_idx, _seed_p, _dr, _ih, _rel in pending_trash:
            _tp = _move_to_vault_trash(_seed_p, _dr, _ih, _rel)
            if _tp and 0 <= _t_idx < len(updated_tracks):
                updated_tracks[_t_idx]["trash_path"] = _tp
        if need_recheck:
            if seedguard_mod is not None and hasattr(seedguard_mod, "request_recheck"):
                seedguard_mod.request_recheck(qb_client, ih, item.get("name") or ih[:8])
            else:
                _qb_resume(qb_client, ih)

        # 若并发期间该资源已被用户删除，绝不复活孤儿 track 行
        if not ledger.get_resource(rid):
            continue
        ledger.upsert_file_tracks(rid, updated_tracks)

        # 如果所有缺失文件都已被忽略或仅剩正常文件，同步修正资源行计数与状态
        disp_name = derive_display_name(updated_tracks)
        patch: Dict[str, Any] = {
            "moved_count": moved_cnt,
            "deleted_count": deleted_cnt,
            "ignored_file_count": ignored_cnt,
        }
        if disp_name:
            patch["display_name"] = disp_name
        in_vault_now = bool(dr and _same_prefix(qb_save, vault_dir_for(dr, ih)))
        prev_vault_path = str(item.get("vault_path") or "").strip()
        if in_vault_now:
            patch["vault_path"] = vault_dir_for(dr, ih)
        # 若原本被判 missing_files 但所有缺失文件均已「忽略」且其余文件完好，把 disk_status 归位为 ok
        if deleted_cnt == 0 and ignored_cnt > 0:
            patch["disk_status"] = "ok"
            patch["missing_files"] = []
        ledger.patch_resource(rid, patch)

        # 新下载完成且已入库的健康种子，首次自动无校验秒迁入 .seed_vault/<hash>/；
        # 若该种子曾经迁入过（prev_vault_path 非空）但用户随后在 qB 手动移出了做种仓，则永久尊重用户路径不再拉回。
        if (apply_mode_a and auto_vault and not in_vault_now and not prev_vault_path and dr
                and qb_state in ("stalledUP", "uploading", "forcedUP")
                and float(tor.get("progress") or 0.0) >= 0.9999
                and any(t.get("media_path") for t in updated_tracks)):
            try:
                mig = migrate_torrent_to_vault(
                    ledger, rid, qb_client=qb_client, disk_roots=idx.disk_roots,
                    disk_index=idx, seedguard_mod=seedguard_mod,
                )
                if mig.get("ok") and not mig.get("already"):
                    stats["auto_vaulted"] = stats.get("auto_vaulted", 0) + 1
            except Exception:       # noqa: BLE001
                pass

    dur_ms = int((time.time() - t0) * 1000)
    return {"ok": True, "duration_ms": dur_ms, "summary": stats}


def restore_files(
    ledger: rl.ResourceLedger,
    resource_id: str,
    orig_rels: Optional[List[str]] = None,
    qb_client: Any = None,
    seedguard_mod: Any = None,
    disk_roots: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """「补」动作：恢复已主动删除或缺失的文件。
      - 回收站（.trash/vault_deleted）里还在 → 0 空间硬链接 1 秒恢复回做种仓 + 片库原路径，并恢复 qB priority=1；
      - 回收站已过期/彻底没了 → 将 qB 对应文件 priority 改回 1 + 启动下载，由 qB 重新拉回该文件！
    """
    item = ledger.get_resource(resource_id)
    if not item:
        return {"ok": False, "error": f"未找到资源：{resource_id}"}
    ih = str(item.get("info_hash") or "").strip().lower()
    tracks = ledger.get_file_tracks(resource_id)
    if not tracks:
        return {"ok": False, "error": "该资源暂无文件级追踪明细，请先执行一次核对磁盘"}

    want_set = {_norm(r) for r in (orig_rels or []) if r}
    targets = [
        t for t in tracks
        if ((t["orig_rel"] in want_set) if want_set
            else (t.get("state") in ("deleted_media", "missing") or bool(t.get("ignored"))))
    ]
    if not targets:
        return {"ok": True, "restored": 0, "redownload": 0, "msg": "没有需要补齐的文件"}

    restored_local = 0
    redownload = 0
    prio_one_indices: List[int] = []
    now = int(time.time())
    updated: List[Dict[str, Any]] = []

    for t in targets:
        fidx = int(t.get("file_index") if t.get("file_index") is not None else -1)
        tp = _norm(str(t.get("trash_path") or ""))
        vp = _norm(str(t.get("vault_path") or ""))
        mp = _norm(str(t.get("media_path") or ""))

        # 1) 优先从回收站 0 空间秒级还原（或直接从做种仓还原到片库）
        donor = ""
        if tp and os.path.isfile(tp):
            donor = tp
        elif vp and os.path.isfile(vp):
            donor = vp

        if donor:
            ok_seed = True
            if vp and donor != vp:
                ok_seed = _hardlink_or_same(donor, vp)
            if ok_seed and mp:
                _hardlink_or_same(vp or donor, mp)
            if ok_seed:
                # 回收站副本已完成归位，可安全删掉回收站那条临时硬链接（数据块由 vp/mp 持有）
                if tp and donor == tp and vp and os.path.isfile(vp):
                    try:
                        os.remove(tp)
                    except OSError:
                        pass
                if fidx >= 0:
                    prio_one_indices.append(fidx)
                restored_local += 1
                updated.append({
                    **t,
                    "state": "ok",
                    "trash_path": "",
                    "ignored": 0,
                    "note": "已从回收站零空间秒级恢复",
                    "updated_at": now,
                })
                continue

        # 2) 本地/回收站已无文件：通知 qB 仅重新下载这一（几）个文件
        if ih and fidx >= 0 and qb_client is not None:
            prio_one_indices.append(fidx)
            redownload += 1
            updated.append({
                **t,
                "state": "restoring",
                "trash_path": "",
                "ignored": 0,
                "note": "已通知 qB 重新下载补齐",
                "updated_at": now,
            })

    if prio_one_indices and ih and qb_client is not None:
        _qb_set_file_prio(qb_client, ih, prio_one_indices, 1)
        if restored_local > 0 and seedguard_mod is not None and hasattr(seedguard_mod, "request_recheck"):
            seedguard_mod.request_recheck(qb_client, ih, item.get("name") or ih[:8])
        _qb_resume(qb_client, ih)

    if updated:
        ledger.upsert_file_tracks(resource_id, updated)
    # 重算资源的 deleted_count / ignored_file_count
    _recompute_resource_track_counts(ledger, resource_id)

    parts = []
    if restored_local:
        parts.append(f"零空间秒恢复 {restored_local} 个")
    if redownload:
        parts.append(f"已通知 qB 重新下载 {redownload} 个")
    return {
        "ok": True,
        "restored": restored_local,
        "redownload": redownload,
        "msg": "、".join(parts) if parts else "未找到可补齐的条目",
    }


def ignore_files(
    ledger: rl.ResourceLedger,
    resource_id: str,
    orig_rels: Optional[List[str]] = None,
    ignored: bool = True,
    qb_client: Any = None,
) -> Dict[str, Any]:
    """「忽略 / 取消忽略」指定缺失文件：忽略后确保 qB priority=0，其余文件回归正常做种态。"""
    item = ledger.get_resource(resource_id)
    if not item:
        return {"ok": False, "error": f"未找到资源：{resource_id}"}
    ih = str(item.get("info_hash") or "").strip().lower()
    tracks = ledger.get_file_tracks(resource_id)
    if not tracks:
        return {"ok": False, "error": "该资源暂无文件级追踪明细"}

    want_set = {_norm(r) for r in (orig_rels or []) if r}
    targets = [
        t for t in tracks
        if ((t["orig_rel"] in want_set) if want_set
            else (t.get("state") in ("deleted_media", "missing") if ignored else bool(t.get("ignored"))))
    ]
    if not targets:
        return {"ok": True, "count": 0, "msg": "没有可操作的文件"}

    now = int(time.time())
    updated: List[Dict[str, Any]] = []
    prio_zero: List[int] = []
    for t in targets:
        fidx = int(t.get("file_index") if t.get("file_index") is not None else -1)
        if ignored:
            if fidx >= 0:
                prio_zero.append(fidx)
            updated.append({
                **t,
                "state": "ignored",
                "ignored": 1,
                "note": "用户已确认忽略，其余文件正常做种",
                "updated_at": now,
            })
        else:
            updated.append({
                **t,
                "state": "deleted_media",
                "ignored": 0,
                "note": "已取消忽略，可选择补齐",
                "updated_at": now,
            })

    if ignored and prio_zero and ih and qb_client is not None:
        _qb_set_file_prio(qb_client, ih, prio_zero, 0)

    ledger.upsert_file_tracks(resource_id, updated)
    _recompute_resource_track_counts(ledger, resource_id)
    return {
        "ok": True,
        "count": len(updated),
        "msg": f"已{'忽略' if ignored else '取消忽略'} {len(updated)} 个文件",
    }


def _recompute_resource_track_counts(ledger: rl.ResourceLedger, resource_id: str) -> None:
    tracks = ledger.get_file_tracks(resource_id)
    moved_n = sum(1 for t in tracks if t.get("state") == "moved")
    deleted_n = sum(1 for t in tracks if t.get("state") in ("deleted_media", "missing") and not t.get("ignored"))
    ignored_n = sum(1 for t in tracks if t.get("ignored"))
    patch: Dict[str, Any] = {
        "moved_count": moved_n,
        "deleted_count": deleted_n,
        "ignored_file_count": ignored_n,
    }
    if deleted_n == 0 and ignored_n > 0:
        patch["disk_status"] = "ok"
        patch["missing_files"] = []
    ledger.patch_resource(resource_id, patch)
