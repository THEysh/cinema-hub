#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
多盘配置管理（state/disks.json）—— UI 自由增删磁盘的唯一真相源。

核心原则：
  1. 槽位 ID 永不重排：d1 恒为 /data（Jellyfin /media），后续新增磁盘依次分配
     d2 (/data2, /media2)、d3 (/data3, /media3)... 删除 d2 后 d3 保持 /data3，
     下一块新盘分配 d4，避免存量 qB save_path / organized.json / Jellyfin 路径错位。
  2. 两段式生效：
     - 逻辑属性（label 改名、mode=rw/ro 停写排空）立刻生效，无需重启容器；
     - 物理挂载变更（新增/移除磁盘、更换 host_path）写入 state/disks.json 后，
       通过比对当前运行容器的挂载返回 pending_restart=True，由宿主机运行
       apply-disks.bat（tools/apply-disks.ps1）生成 docker-compose.disks.yml 并重启。
  3. 删盘留痕（removed 列表）：仅记录用户显式通过本模块移除的盘位，供 Jellyfin
     库路径同步安全摘除旧的 /mediaN/<kind>，绝不误删用户自建库或临时掉线盘。
"""

import json
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

_LOCK = threading.RLock()
_MODE_CACHE = {"ts": 0.0, "path": "", "modes": {}}


def _state_dir(state_dir: Optional[str] = None) -> str:
    if state_dir:
        return state_dir
    return os.environ.get("STATE_DIR") or "/state"


def config_path(state_dir: Optional[str] = None) -> str:
    return os.path.join(_state_dir(state_dir), "disks.json")


def parse_disk_id_from_root(root: str, fallback_idx: int = 1) -> str:
    """从容器挂载路径稳定推导出盘 ID，避免删掉 d2 后把 /data3 错认成 d2。"""
    r = str(root or "").replace("\\", "/").rstrip("/")
    if r == "/data":
        return "d1"
    m = re.match(r"^/data(\d+)$", r)
    if m:
        return f"d{int(m.group(1))}"
    m2 = re.match(r"^/data/d(\d+)$", r)
    if m2:
        return f"d{int(m2.group(1))}"
    return f"d{max(1, int(fallback_idx))}"


def jf_mount_for_id(disk_id: str, mount: str = "") -> str:
    did = str(disk_id or "").strip().lower()
    m = str(mount or "").replace("\\", "/").rstrip("/")
    if did == "d1" or m == "/data":
        return "/media"
    if m.startswith("/data/"):
        return f"/media/{did}"
    if did.startswith("d") and did[1:].isdigit():
        return f"/media{int(did[1:])}"
    return f"/media/{did}"


def slot_number(disk_id: str) -> int:
    did = str(disk_id or "").strip().lower()
    if did.startswith("d") and did[1:].isdigit():
        return int(did[1:])
    return 0


def normalize_host_path(raw: str) -> str:
    """规范化宿主机目录路径，统一正斜杠并去掉末尾多余斜杠。"""
    s = str(raw or "").strip().replace("\\", "/")
    if not s:
        raise ValueError("宿主机路径不能为空")
    # Windows 路径：允许 "J:/lib" 或 "J:\lib" 或 "J:"（不推荐裸根，强制要求子目录或盘根规范化）
    m_win = re.match(r"^([A-Za-z]):(?:/(.*))?$", s)
    if m_win:
        drv = m_win.group(1).upper()
        rest = (m_win.group(2) or "").strip("/")
        if not rest:
            raise ValueError(f"请填写盘下子目录（例如 {drv}:/lib），不要直接挂载整盘根目录 {drv}:/")
        if ".." in rest.split("/"):
            raise ValueError("路径不能包含 ..")
        if any(ch in rest for ch in '<>"|?*:'):
            raise ValueError("路径包含非法字符")
        return f"{drv}:/{rest}"
    # Linux / POSIX 绝对路径
    if s.startswith("/"):
        norm = re.sub(r"/+", "/", s).rstrip("/")
        if not norm or norm == "/":
            raise ValueError("不能直接挂载根目录 /")
        if ".." in norm.split("/"):
            raise ValueError("路径不能包含 ..")
        return norm
    raise ValueError("路径格式不正确，Windows 请填写如 J:/lib，Linux 请填写绝对路径如 /mnt/disk2/lib")


def drive_letter_of(host_path: str) -> str:
    s = str(host_path or "").strip()
    if len(s) >= 2 and s[1] == ":" and s[0].isalpha():
        return s[0].upper()
    return ""


def _default_label(disk_id: str, host_path: str) -> str:
    drv = drive_letter_of(host_path)
    if drv:
        return f"{drv}盘"
    return disk_id


def _running_entries(running_disks: List[Dict[str, Any]], host_roots: List[str]) -> List[Dict[str, Any]]:
    out = []
    for i, d in enumerate(running_disks or []):
        root = str(d.get("root") or "").replace("\\", "/").rstrip("/")
        if not root:
            continue
        did = str(d.get("id") or parse_disk_id_from_root(root, i + 1)).strip().lower()
        hr = ""
        if i < len(host_roots or []):
            hr = str(host_roots[i] or "").strip().replace("\\", "/").rstrip("/")
        lbl = str(d.get("label") or "").strip() or _default_label(did, hr)
        out.append({
            "id": did,
            "mount": root,
            "jf_mount": jf_mount_for_id(did, root),
            "host_path": hr,
            "label": lbl,
            "mode": "rw",
            "primary": did == "d1" or root == "/data",
        })
    return out


def _save_locked(cfg: Dict[str, Any], state_dir: Optional[str] = None) -> Dict[str, Any]:
    path = config_path(state_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cfg["version"] = 1
    cfg["updated_at"] = int(time.time())
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    _MODE_CACHE["ts"] = 0.0
    return cfg


def load_config(
    running_disks: Optional[List[Dict[str, Any]]] = None,
    host_roots: Optional[List[str]] = None,
    state_dir: Optional[str] = None,
    auto_init: bool = True,
) -> Dict[str, Any]:
    """读取 state/disks.json；首次不存在时从当前运行挂载自动初始化。"""
    with _LOCK:
        path = config_path(state_dir)
        data = None
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8-sig") as fh:
                    raw = json.load(fh)
                if isinstance(raw, dict) and isinstance(raw.get("disks"), list):
                    data = raw
            except (OSError, ValueError):
                data = None

        if data is None:
            entries = _running_entries(running_disks or [], host_roots or [])
            max_slot = max([slot_number(x["id"]) for x in entries] or [1])
            data = {
                "version": 1,
                "next_slot": max_slot + 1,
                "updated_at": int(time.time()),
                "disks": entries,
                "removed": [],
            }
            if auto_init and entries:
                try:
                    _save_locked(data, state_dir)
                except OSError:
                    pass
            return data

        # 规范化字段，保证兼容
        disks = []
        max_slot = 1
        for item in data.get("disks") or []:
            if not isinstance(item, dict):
                continue
            mount = str(item.get("mount") or "").replace("\\", "/").rstrip("/")
            did = str(item.get("id") or parse_disk_id_from_root(mount)).strip().lower()
            if not did or not mount:
                continue
            max_slot = max(max_slot, slot_number(did))
            hp = str(item.get("host_path") or "").strip().replace("\\", "/").rstrip("/")
            mode = "ro" if str(item.get("mode") or "rw").strip().lower() == "ro" else "rw"
            disks.append({
                "id": did,
                "mount": mount,
                "jf_mount": str(item.get("jf_mount") or jf_mount_for_id(did, mount)).rstrip("/"),
                "host_path": hp,
                "label": str(item.get("label") or _default_label(did, hp)).strip(),
                "mode": mode,
                "primary": bool(item.get("primary")) or did == "d1" or mount == "/data",
            })
        removed = [r for r in (data.get("removed") or []) if isinstance(r, dict) and r.get("id")]
        for r in removed:
            max_slot = max(max_slot, slot_number(str(r.get("id") or "")))
        next_slot = max(int(data.get("next_slot") or 2), max_slot + 1)
        data["disks"] = disks
        data["removed"] = removed[-30:]
        data["next_slot"] = next_slot
        return data


def _disk_modes(state_dir: Optional[str] = None) -> Dict[str, str]:
    now = time.time()
    p = config_path(state_dir)
    if _MODE_CACHE["path"] == p and (now - _MODE_CACHE["ts"]) < 2.0:
        return _MODE_CACHE["modes"]
    modes: Dict[str, str] = {}
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8-sig") as fh:
                raw = json.load(fh)
            for item in (raw.get("disks") or []):
                if isinstance(item, dict) and item.get("id"):
                    did = str(item["id"]).strip().lower()
                    modes[did] = "ro" if str(item.get("mode") or "rw").strip().lower() == "ro" else "rw"
        except (OSError, ValueError):
            pass
    _MODE_CACHE.update(ts=now, path=p, modes=modes)
    return modes


def is_disk_writable(disk_id: str, state_dir: Optional[str] = None) -> bool:
    """盘位是否允许新写入（非 ro 只读排空模式）。"""
    did = str(disk_id or "").strip().lower()
    if not did:
        return True
    return _disk_modes(state_dir).get(did, "rw") != "ro"


def disk_mode(disk_id: str, state_dir: Optional[str] = None) -> str:
    did = str(disk_id or "").strip().lower()
    return _disk_modes(state_dir).get(did, "rw")


def removed_jf_roots(active_disks: Optional[List[Dict[str, Any]]] = None,
                     state_dir: Optional[str] = None) -> List[str]:
    """返回用户显式移除且当前未挂载的盘对应的 Jellyfin 媒体根（如 ['/media2']）。"""
    p = config_path(state_dir)
    if not os.path.isfile(p):
        return []
    try:
        with open(p, "r", encoding="utf-8-sig") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return []
    active_ids = {str(d.get("id") or "").strip().lower() for d in (active_disks or [])}
    active_mounts = {str(d.get("root") or d.get("mount") or "").replace("\\", "/").rstrip("/")
                     for d in (active_disks or [])}
    cfg_ids = {str(d.get("id") or "").strip().lower() for d in (raw.get("disks") or []) if isinstance(d, dict)}
    out = []
    for r in (raw.get("removed") or []):
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or "").strip().lower()
        rmount = str(r.get("mount") or "").replace("\\", "/").rstrip("/")
        if not rid or rid == "d1" or rmount == "/data":
            continue
        # 只有「配置里已删 且 容器里也确实已卸载」才允许从 Jellyfin 摘除路径
        if rid in active_ids or rmount in active_mounts or rid in cfg_ids:
            continue
        jm = str(r.get("jf_mount") or jf_mount_for_id(rid, rmount)).replace("\\", "/").rstrip("/")
        if jm and jm != "/media" and jm not in out:
            out.append(jm)
    return out


def compute_diff(
    cfg: Dict[str, Any],
    running_disks: List[Dict[str, Any]],
    host_roots: List[str],
) -> Dict[str, Any]:
    """比对 state/disks.json 与当前运行容器挂载，得出待重启变更摘要。"""
    live = _running_entries(running_disks, host_roots)
    live_by_id = {x["id"]: x for x in live}
    cfg_disks = cfg.get("disks") or []
    cfg_by_id = {x["id"]: x for x in cfg_disks}

    changes: List[str] = []
    pending_by_id: Dict[str, str] = {}
    pending_adds: List[Dict[str, Any]] = []

    for c in cfg_disks:
        did = c["id"]
        lv = live_by_id.get(did)
        if lv is None:
            pending_by_id[did] = "add"
            pending_adds.append(dict(c))
            changes.append(f"新增 {did.upper()}（{c.get('host_path') or '?'} → {c['mount']}）")
        else:
            c_hp = (c.get("host_path") or "").replace("\\", "/").rstrip("/").lower()
            l_hp = (lv.get("host_path") or "").replace("\\", "/").rstrip("/").lower()
            if c_hp and l_hp and c_hp != l_hp:
                pending_by_id[did] = "path_change"
                changes.append(f"更换 {did.upper()} 路径（{lv.get('host_path')} → {c.get('host_path')}）")
            elif c["mount"] != lv["mount"]:
                pending_by_id[did] = "mount_change"
                changes.append(f"变更 {did.upper()} 挂载点（{lv['mount']} → {c['mount']}）")

    for lv in live:
        did = lv["id"]
        if did not in cfg_by_id:
            pending_by_id[did] = "remove"
            changes.append(f"移除 {did.upper()}（{lv.get('host_path') or lv['mount']}）")

    return {
        "pending_restart": bool(changes),
        "pending_changes": changes,
        "pending_by_id": pending_by_id,
        "pending_adds": pending_adds,
        "config_by_id": cfg_by_id,
    }


def _assert_no_disk_conflict(
    cfg_disks: List[Dict[str, Any]],
    norm_hp: str,
    ignore_id: str = "",
) -> None:
    """防止把同一块物理硬盘（同盘符）或嵌套路径重复添加成多块盘。"""
    new_low = norm_hp.replace("\\", "/").rstrip("/").lower()
    new_drv = drive_letter_of(norm_hp)
    for existing in cfg_disks:
        eid = str(existing.get("id") or "")
        if ignore_id and eid == ignore_id:
            continue
        raw_ehp = str(existing.get("host_path") or "").strip()
        ehp = raw_ehp.replace("\\", "/").rstrip("/").lower()
        if not ehp:
            continue
        if ehp == new_low:
            raise ValueError(f"宿主机路径 {norm_hp} 已被 {eid.upper()} 使用")
        if new_drv and drive_letter_of(raw_ehp) == new_drv:
            raise ValueError(
                f"{new_drv}盘 已被 {eid.upper()}（{raw_ehp}）占用，同一块物理硬盘不能重复添加；"
                f"如需更换目录请直接修改 {eid.upper()}"
            )
        if not new_drv and (new_low.startswith(ehp + "/") or ehp.startswith(new_low + "/")):
            raise ValueError(f"宿主机路径 {norm_hp} 与 {eid.upper()}（{raw_ehp}）存在父子目录重叠")


def add_disk(
    host_path: str,
    label: str = "",
    mode: str = "rw",
    running_disks: Optional[List[Dict[str, Any]]] = None,
    host_roots: Optional[List[str]] = None,
    state_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """在配置中新增一块磁盘，返回新建的 disk 条目。"""
    norm_hp = normalize_host_path(host_path)
    m = "ro" if str(mode or "rw").strip().lower() == "ro" else "rw"
    with _LOCK:
        cfg = load_config(running_disks, host_roots, state_dir=state_dir, auto_init=True)
        _assert_no_disk_conflict(cfg["disks"], norm_hp)
        slot = max(int(cfg.get("next_slot") or 2), 2)
        existing_ids = {x["id"] for x in cfg["disks"]}
        while f"d{slot}" in existing_ids:
            slot += 1
        did = f"d{slot}"
        mount = f"/data{slot}"
        jf_m = f"/media{slot}"
        lbl = str(label or "").strip() or _default_label(did, norm_hp)
        entry = {
            "id": did,
            "mount": mount,
            "jf_mount": jf_m,
            "host_path": norm_hp,
            "label": lbl,
            "mode": m,
            "primary": False,
        }
        cfg["disks"].append(entry)
        cfg["next_slot"] = slot + 1
        # 如果历史 removed 里恰好有同路径/同 id（正常不会同 id），清理掉
        cfg["removed"] = [r for r in cfg.get("removed") or [] if r.get("id") != did]
        _save_locked(cfg, state_dir)
        return entry


def update_disk(
    disk_id: str,
    label: Optional[str] = None,
    mode: Optional[str] = None,
    host_path: Optional[str] = None,
    running_disks: Optional[List[Dict[str, Any]]] = None,
    host_roots: Optional[List[str]] = None,
    state_dir: Optional[str] = None,
    allow_live_rebind: bool = False,
) -> Tuple[Dict[str, Any], bool]:
    """修改磁盘标签、读写模式（立即生效）或宿主机路径（需重启生效）。返回 (entry, needs_restart)。"""
    did = str(disk_id or "").strip().lower()
    with _LOCK:
        cfg = load_config(running_disks, host_roots, state_dir=state_dir, auto_init=True)
        target = None
        for x in cfg["disks"]:
            if x["id"] == did:
                target = x
                break
        if target is None:
            raise ValueError(f"未找到磁盘 {disk_id}")

        needs_restart = False
        if label is not None:
            lbl = str(label).strip()
            if lbl:
                target["label"] = lbl

        if mode is not None:
            new_mode = str(mode).strip().lower()
            if new_mode not in ("rw", "ro"):
                raise ValueError("模式只能是 rw（读写）或 ro（只读停写）")
            if new_mode == "ro":
                other_rw = [x for x in cfg["disks"] if x["id"] != did and x.get("mode", "rw") != "ro"]
                if not other_rw:
                    raise ValueError("至少需要保留一块可写磁盘，不能把所有磁盘都设为只读")
            target["mode"] = new_mode

        if host_path is not None and str(host_path).strip():
            norm_hp = normalize_host_path(host_path)
            _assert_no_disk_conflict(cfg["disks"], norm_hp, ignore_id=did)
            old_hp = str(target.get("host_path") or "").replace("\\", "/").rstrip("/").lower()
            if old_hp != norm_hp.lower():
                # 后端防呆护栏：已正式挂载在线且非默认占位 ./data 的盘，禁止直接改宿主机路径，
                # 防止误改导致 qB 做种 missingFiles 与 Jellyfin 片库清空。
                if not allow_live_rebind and running_disks:
                    live = {e["id"]: e for e in _running_entries(running_disks, host_roots or [])}
                    lv = live.get(did)
                    if lv is not None:
                        lv_hp = str(lv.get("host_path") or "").strip().replace("\\", "/").rstrip("/")
                        is_placeholder = lv_hp in ("", "./data", "data")
                        if not is_placeholder and os.path.isdir(lv["mount"]):
                            raise ValueError(
                                f"磁盘 {did.upper()}（{lv_hp}）已正式挂载在线，禁止直接修改宿主机路径（防止做种和片库失效）；"
                                f"如需改名请先停容器、在宿主机重命名文件夹后再改配置。"
                            )
                target["host_path"] = norm_hp
                needs_restart = True

        _save_locked(cfg, state_dir)
        return dict(target), needs_restart


def remove_disk(
    disk_id: str,
    running_disks: Optional[List[Dict[str, Any]]] = None,
    host_roots: Optional[List[str]] = None,
    state_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """从配置中移除一块非主盘，并记录到 removed 列表供重启后同步 Jellyfin。"""
    did = str(disk_id or "").strip().lower()
    with _LOCK:
        cfg = load_config(running_disks, host_roots, state_dir=state_dir, auto_init=True)
        target = None
        for x in cfg["disks"]:
            if x["id"] == did:
                target = x
                break
        if target is None:
            raise ValueError(f"未找到磁盘 {disk_id}")
        if target.get("primary") or did == "d1" or target.get("mount") == "/data":
            raise ValueError("主盘 d1（/data）不可直接删除；如需更换主盘硬盘，请使用「编辑 / 更换路径」")
        if len(cfg["disks"]) <= 1:
            raise ValueError("至少需要保留一块磁盘")

        # 若剩余磁盘全部是只读，自动把主盘恢复为可写，避免无盘可写
        remaining = [x for x in cfg["disks"] if x["id"] != did]
        if not any(x.get("mode", "rw") != "ro" for x in remaining):
            remaining[0]["mode"] = "rw"

        cfg["disks"] = remaining
        # 如果该盘已经存在于当前运行容器里，记录到 removed；如果它压根还没挂载过（刚加就删），不必放进 removed
        live_ids = {str(d.get("id") or "").strip().lower() for d in (running_disks or [])}
        if did in live_ids:
            removed = [r for r in (cfg.get("removed") or []) if r.get("id") != did]
            removed.append({
                "id": did,
                "mount": target["mount"],
                "jf_mount": target.get("jf_mount") or jf_mount_for_id(did, target["mount"]),
                "host_path": target.get("host_path") or "",
                "removed_at": int(time.time()),
            })
            cfg["removed"] = removed[-30:]
        _save_locked(cfg, state_dir)
        return dict(target)


def revert_pending(
    running_disks: List[Dict[str, Any]],
    host_roots: List[str],
    state_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """撤销尚未重启生效的磁盘增删/路径更改，回到当前容器实际挂载状态（保留 label/mode）。"""
    with _LOCK:
        old_cfg = load_config(running_disks, host_roots, state_dir=state_dir, auto_init=False)
        old_meta = {x["id"]: x for x in (old_cfg.get("disks") or [])}
        entries = _running_entries(running_disks, host_roots)
        for e in entries:
            om = old_meta.get(e["id"])
            if om:
                if om.get("label"):
                    e["label"] = om["label"]
                if om.get("mode") in ("rw", "ro"):
                    e["mode"] = om["mode"]
        live_ids = {e["id"] for e in entries}
        # 移除刚才标为待删除但现在撤销了的盘
        removed = [r for r in (old_cfg.get("removed") or []) if r.get("id") not in live_ids]
        max_slot = max([slot_number(e["id"]) for e in entries]
                       + [slot_number(str(r.get("id") or "")) for r in removed]
                       + [1])
        new_cfg = {
            "version": 1,
            "next_slot": max(int(old_cfg.get("next_slot") or 2), max_slot + 1),
            "updated_at": int(time.time()),
            "disks": entries,
            "removed": removed,
        }
        return _save_locked(new_cfg, state_dir)


def _path_belongs_to_mount(path: str, mount: str, other_mounts: Optional[List[str]] = None) -> bool:
    p = str(path or "").replace("\\", "/").rstrip("/")
    m = str(mount or "").replace("\\", "/").rstrip("/")
    if not p or not m:
        return False
    if not (p == m or p.startswith(m + "/")):
        return False
    # 若存在更深层的子挂载点（如 /data 与 /data/d2），归属更深层挂载点
    for om in (other_mounts or []):
        om_n = str(om or "").replace("\\", "/").rstrip("/")
        if om_n and len(om_n) > len(m) and (om_n.startswith(m + "/")) and (p == om_n or p.startswith(om_n + "/")):
            return False
    return True


def _all_other_mounts(disk_id: str, organizer_mod: Any, state_dir: Optional[str] = None) -> List[str]:
    did = str(disk_id or "").strip().lower()
    mounts: List[str] = []
    if organizer_mod:
        for d in (getattr(organizer_mod, "DISKS", None) or []):
            if str(d.get("id") or "").strip().lower() != did and d.get("root"):
                mounts.append(str(d["root"]))
    try:
        cfg = load_config(state_dir=state_dir, auto_init=False)
        for x in cfg.get("disks") or []:
            if str(x.get("id") or "").strip().lower() != did and x.get("mount"):
                mounts.append(str(x["mount"]))
    except Exception:  # noqa: BLE001
        pass
    return mounts


def _ledger_all_items(ledger: Any) -> List[Dict[str, Any]]:
    if hasattr(ledger, "list_resources"):
        try:
            res = ledger.list_resources(status="all", include_ignored=True)
        except TypeError:
            res = ledger.list_resources(status="all")
        return list(res.get("items") if isinstance(res, dict) else (res or []))
    if hasattr(ledger, "all_rows"):
        return list(ledger.all_rows() or [])
    return []


def _ledger_row_on_mount(row: Dict[str, Any], mount: str, other_mounts: List[str]) -> bool:
    for col in ("save_path", "vault_path", "dl_path", "media_path"):
        if _path_belongs_to_mount(row.get(col) or "", mount, other_mounts):
            return True
    return False


def inspect_disk_impact(
    disk_id: str,
    organizer_mod: Any,
    ledger: Any = None,
    qb_client: Any = None,
    state_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """统计移除某块盘前的影响范围（媒体记录 / qB 种子 / 账本条目 / 默认盘状态）。"""
    did = str(disk_id or "").strip().lower()
    d = organizer_mod.disk_by_id(did) if organizer_mod else None
    mount = (d.get("root") if d else "") or ""
    if not mount:
        cfg = load_config(state_dir=state_dir, auto_init=False)
        for x in cfg.get("disks") or []:
            if x["id"] == did:
                mount = x["mount"]
                break
    other_mounts = _all_other_mounts(did, organizer_mod, state_dir=state_dir)

    media_records = 0
    if organizer_mod and mount:
        try:
            org_map = (getattr(organizer_mod, "_state", None) or {}).get("organized") or {}
            for key, rec in list(org_map.items()):
                if not isinstance(rec, dict):
                    continue
                hit = (_path_belongs_to_mount(key, mount, other_mounts)
                       or _path_belongs_to_mount(rec.get("dest") or "", mount, other_mounts))
                if not hit:
                    for f in (rec.get("files") or []):
                        if isinstance(f, dict) and (
                            _path_belongs_to_mount(f.get("to") or "", mount, other_mounts)
                            or _path_belongs_to_mount(f.get("from") or "", mount, other_mounts)
                            or _path_belongs_to_mount(f.get("src") or "", mount, other_mounts)
                        ):
                            hit = True
                            break
                if hit:
                    media_records += 1
        except Exception:  # noqa: BLE001
            pass

    qb_hashes: List[str] = []
    if qb_client and mount:
        try:
            raw_t = qb_client.call("/api/v2/torrents/info")
            torrents = json.loads(raw_t or "[]") if isinstance(raw_t, str) else (raw_t or [])
            for t in torrents:
                if not isinstance(t, dict):
                    continue
                sp = str(t.get("save_path") or t.get("content_path") or "")
                if _path_belongs_to_mount(sp, mount, other_mounts):
                    h = str(t.get("hash") or "").strip().lower()
                    if h:
                        qb_hashes.append(h)
        except Exception:  # noqa: BLE001
            pass

    ledger_rows = 0
    if ledger and mount:
        try:
            for row in _ledger_all_items(ledger):
                if isinstance(row, dict) and _ledger_row_on_mount(row, mount, other_mounts):
                    ledger_rows += 1
        except Exception:  # noqa: BLE001
            pass

    is_def = False
    if organizer_mod and hasattr(organizer_mod, "get_media_disk_pref"):
        try:
            is_def = organizer_mod.get_media_disk_pref() == did
        except Exception:  # noqa: BLE001
            pass

    return {
        "id": did,
        "mount": mount,
        "media_records": media_records,
        "qb_torrents": len(qb_hashes),
        "ledger_rows": ledger_rows,
        "is_media_default": is_def,
    }


def purge_disk_records(
    disk_id: str,
    organizer_mod: Any,
    ledger: Any = None,
    qb_client: Any = None,
    delete_qb: bool = True,
    state_dir: Optional[str] = None,
) -> Dict[str, int]:
    """退役某块盘时清理该盘在 qB / organized.json / resources.db 中的记录（绝不碰盘上物理文件）。"""
    did = str(disk_id or "").strip().lower()
    d = organizer_mod.disk_by_id(did) if organizer_mod else None
    mount = (d.get("root") if d else "") or ""
    if not mount:
        cfg = load_config(state_dir=state_dir, auto_init=False)
        for x in cfg.get("disks") or []:
            if x["id"] == did:
                mount = x["mount"]
                break

    stats = {"qb_deleted": 0, "media_removed": 0, "ledger_removed": 0}
    if not mount:
        return stats
    other_mounts = _all_other_mounts(did, organizer_mod, state_dir=state_dir)

    if delete_qb and qb_client:
        try:
            raw_t = qb_client.call("/api/v2/torrents/info")
            torrents = json.loads(raw_t or "[]") if isinstance(raw_t, str) else (raw_t or [])
            hashes = []
            for t in torrents:
                if not isinstance(t, dict):
                    continue
                sp = str(t.get("save_path") or t.get("content_path") or "")
                if _path_belongs_to_mount(sp, mount, other_mounts):
                    h = str(t.get("hash") or "").strip().lower()
                    if h:
                        hashes.append(h)
            if hashes:
                # deleteFiles=false：只删 qB 任务记录，不碰可能已经坏道/卡死的磁盘文件
                qb_client.call("/api/v2/torrents/delete",
                               {"hashes": "|".join(hashes), "deleteFiles": "false"},
                               retry=False)
                stats["qb_deleted"] = len(hashes)
        except Exception:  # noqa: BLE001
            pass

    if organizer_mod:
        try:
            st = getattr(organizer_mod, "_state", None)
            org_map = (st or {}).get("organized") if isinstance(st, dict) else None
            if isinstance(org_map, dict):
                lock = getattr(organizer_mod, "_lock", None) or getattr(organizer_mod, "_state_lock", None)
                to_del = []
                for key, rec in list(org_map.items()):
                    if not isinstance(rec, dict):
                        continue
                    hit = (_path_belongs_to_mount(key, mount, other_mounts)
                           or _path_belongs_to_mount(rec.get("dest") or "", mount, other_mounts))
                    if not hit:
                        for f in (rec.get("files") or []):
                            if isinstance(f, dict) and (
                                _path_belongs_to_mount(f.get("to") or "", mount, other_mounts)
                                or _path_belongs_to_mount(f.get("from") or "", mount, other_mounts)
                                or _path_belongs_to_mount(f.get("src") or "", mount, other_mounts)
                            ):
                                hit = True
                                break
                    if hit:
                        to_del.append(key)
                if to_del:
                    if lock is not None:
                        with lock:
                            for k in to_del:
                                org_map.pop(k, None)
                    else:
                        for k in to_del:
                            org_map.pop(k, None)
                    save_fn = getattr(organizer_mod, "_save_state", None) or getattr(organizer_mod, "save_state", None)
                    if callable(save_fn):
                        save_fn()
                    stats["media_removed"] = len(to_del)
        except Exception:  # noqa: BLE001
            pass

    if ledger:
        try:
            for row in _ledger_all_items(ledger):
                if isinstance(row, dict) and _ledger_row_on_mount(row, mount, other_mounts):
                    rid = row.get("resource_id") or row.get("id")
                    if rid and hasattr(ledger, "delete_resource"):
                        ledger.delete_resource(rid)
                        stats["ledger_removed"] += 1
        except Exception:  # noqa: BLE001
            pass

    return stats
