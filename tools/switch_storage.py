#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把存储切到另一块盘（D1_ROOT）——「先检查、再切换、能回滚」。

背景（2026-11-26）：H: 盘目录索引损坏（NTFS 1392），数据暂时读不出来；用户要求
「存储做到 I 盘」。但**切换 /data 指向一块空的 I: 是危险动作**：
qB 里几百个种子的 `save_path` 都写着 `/data/downloads/...`，一旦 /data 变成一块
空盘，qB 会认为全部数据丢失（做种中断，PT 站上还可能吃 H&R）；媒体库同理。
所以这个脚本的默认行为是**只检查、不切换**，切换必须满足一整套硬条件。

用法（在仓库根目录跑）：
    python tools/switch_storage.py check                 # 预检：打印每条硬条件的结果
    python tools/switch_storage.py apply --yes           # 全部满足才真的改 .env
    python tools/switch_storage.py rollback              # 从 .env.bak-switch-* 还原

硬条件（任何一条不过就不许切换）：
  1. 源盘**读得出来**（用 migrate_disk.file_plan 探，不是 os.path.exists）
  2. 目标盘存在、可写，剩余空间 ≥ 源数据大小 × 1.05
  3. 搬运清单 verify 通过（目标盘上每个文件都在、大小一致）
  4. 目标盘已经有 `.finder`（否则切过去服务会拿空状态重建，等于丢掉全部入库记录）
  5. .env 里能定位到 `D1_ROOT=`（找不到就别乱写）
"""

import io
import json
import os
import re
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import migrate_disk as MD          # noqa: E402

ENV_NAME = ".env"
ROOT_KEY = "D1_ROOT"


# ------------------------------------------------------------------ .env 读写
def set_env_line(text, key, value):
    """把 `key=value` 写进 .env 文本（保留其余行、保留注释与空行）。

    返回 `(新文本, 是否找到该键)`；键不存在时追加到末尾（并补一行注释说明）。
    """
    lines = (text or "").replace("\r\n", "\n").split("\n")
    out = []
    found = False
    pat = re.compile(r"^\s*(?:export\s+)?%s\s*=" % re.escape(key))
    for ln in lines:
        if pat.match(ln):
            out.append("%s=%s" % (key, value))
            found = True
        else:
            out.append(ln)
    if not found:
        if out and out[-1].strip():
            out.append("")
        out.append("# 存储根（容器内 /data 映射到宿主机这个目录）")
        out.append("%s=%s" % (key, value))
    return "\n".join(out), found


def get_env_value(text, key):
    pat = re.compile(r"^\s*(?:export\s+)?%s\s*=\s*(.*)$" % re.escape(key))
    for ln in (text or "").replace("\r\n", "\n").split("\n"):
        m = pat.match(ln)
        if m:
            v = m.group(1).strip().strip('"').strip("'")
            return v
    return ""


def backup_env(path):
    """把 .env 复制成 `.env.bak-switch-<时间戳>`，返回备份路径。"""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = "%s.bak-switch-%s" % (path, stamp)
    shutil.copy2(path, dst)
    return dst


# ------------------------------------------------------------------ 预检
def _human(n):
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%.1f %s" % (n, unit)) if unit != "B" else ("%d B" % n)
        n /= 1024.0
    return "%.1f TB" % n


def preflight(src_root, dst_root, parts=None, env_path=None):
    """逐条检查硬条件，返回 `{"ok": bool, "checks": [ {name, ok, detail} ]}`。

    只读：不搬文件、不改 .env。
    """
    parts = parts or MD.DEFAULT_PARTS
    checks = []

    def add(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        return ok

    src_root = os.path.abspath(src_root)
    dst_root = os.path.abspath(dst_root)

    # 1) 源盘读得出来
    plan = MD.file_plan(src_root, dst_root, parts=parts)
    if plan.get("unreadable_parts"):
        add("源盘读得出来", False,
            "读不出来：%s（先修盘，别切）" % "；".join(plan["unreadable_parts"][:3]))
    elif not os.path.isdir(src_root):
        add("源盘读得出来", False, "源根不存在：%s" % src_root)
    else:
        add("源盘读得出来", True,
            "%d 个文件，%s" % (len(plan.get("entries") or []),
                               _human(plan.get("bytes") or 0)))

    # 2) 目标盘、空间
    try:
        usage = shutil.disk_usage(dst_root if os.path.isdir(dst_root)
                                  else os.path.dirname(dst_root) or "/")
        free = usage.free
    except OSError as exc:
        free = None
        add("目标盘可用", False, "探不到目标盘：%s" % exc)
    if free is not None:
        need = int((plan.get("bytes") or 0) * 1.05) + (64 << 20)
        add("目标盘空间够", free >= need,
            "需要 %s，可用 %s" % (_human(need), _human(free)))

    # 3) 清单核对
    if plan.get("unreadable_parts"):
        ver = {"complete": False, "missing": [], "mismatch": [], "checked": 0}
        vdetail = "源盘读不出来，无法核对"
    elif not (plan.get("entries") or []):
        ver = {"complete": False, "missing": [], "mismatch": [], "checked": 0}
        vdetail = "源盘上没有可搬的文件（清单为空）"
    else:
        ver = MD.verify(plan, dst_root)
        vdetail = ("核对了 %d 个文件：齐 %d、缺 %d、大小不对 %d"
                   % (ver.get("checked", 0), ver.get("ok", 0),
                      len(ver.get("missing") or []),
                      len(ver.get("mismatch") or [])))
    add("目标盘上的文件齐了", ver.get("complete"), vdetail)

    # 4) 目标盘已经有**真实的状态**（不然切过去等于丢状态）
    #    只判目录存在不够：空目录也会「通过」，而这个检查的意义正是「目标盘上有
    #    那份 5330 条记录的 organized.json」。要求它存在且能解析。
    st_file = os.path.join(dst_root, ".finder", "organized.json")
    st_ok, st_detail = False, "没有 %s" % st_file
    if os.path.isfile(st_file):
        try:
            with io.open(st_file, encoding="utf-8") as fh:
                d = json.load(fh)
            n = len((d.get("organized") or {})) if isinstance(d, dict) else 0
            st_ok = isinstance(d, dict) and n > 0
            st_detail = "organized.json 里 %d 条记录" % n
        except (OSError, ValueError) as exc:
            st_detail = "organized.json 读不出来/不是 JSON：%s" % exc
    add("目标盘已就位（有真状态）", st_ok, st_detail)

    # 5) .env 能定位 D1_ROOT
    env_path = env_path or os.path.join(os.path.dirname(HERE), ENV_NAME)
    env_ok = os.path.isfile(env_path)
    cur = ""
    if env_ok:
        try:
            cur = get_env_value(io.open(env_path, encoding="utf-8").read(), ROOT_KEY)
        except OSError:
            cur = ""
    add(".env 里有 D1_ROOT", bool(env_ok and cur), "当前值：%s" % (cur or "（没有）"))

    ok = all(c["ok"] for c in checks)
    return {"ok": ok, "checks": checks, "src_root": src_root,
            "dst_root": dst_root, "plan": plan, "verify": ver,
            "env_path": env_path, "env_root": cur}


def summary(res):
    lines = []
    for c in res["checks"]:
        # 注意：这里刻意不用 ✓/✗ 记号 —— 测试总闸（run_all.py）按行首的
        # ✓/✗ 统计通过/失败，工具自带的体检报告会把「预期内的不合格项」
        # 误算成测试失败（第一版就踩了）。
        lines.append("  %s %s%s" % ("[OK]" if c["ok"] else "[--]", c["name"],
                                    ("  → " + c["detail"]) if c["detail"] else ""))
    if res["ok"]:
        lines.append("结论：可以切换 → python tools/switch_storage.py apply --yes")
    else:
        bad = [c["name"] for c in res["checks"] if not c["ok"]]
        lines.append("结论：**不能切换**（%s）" % "、".join(bad))
        lines.append("      切到一块缺数据的盘上，qB 会认为几百个种子数据丢失、"
                     "做种中断（PT 站上可能吃 H&R）。先把上面的问题解决。")
    return "\n".join(lines)


# ------------------------------------------------------------------ 切换 / 回滚
def apply_env(env_path, dst_root, dry_run=True):
    """把 .env 的 D1_ROOT 改成 dst_root。返回 `(ok, 备份路径或错误)`。"""
    if not os.path.isfile(env_path):
        return False, "找不到 %s" % env_path
    text = io.open(env_path, encoding="utf-8").read()
    new, found = set_env_line(text, ROOT_KEY, dst_root)
    if dry_run:
        return True, ""
    bak = backup_env(env_path)
    with io.open(env_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(new)
    return True, ("%s（原值 %s → %s）"
                  % (bak, get_env_value(text, ROOT_KEY) or "（无）", dst_root))


def latest_backup(env_path):
    d = os.path.dirname(env_path) or "."
    stem = os.path.basename(env_path) + ".bak-switch-"
    try:
        cands = [f for f in os.listdir(d) if f.startswith(stem)]
    except OSError:
        return ""
    if not cands:
        return ""
    cands.sort(reverse=True)
    return os.path.join(d, cands[0])


def rollback(env_path, dry_run=False):
    bak = latest_backup(env_path)
    if not bak:
        return False, "没有可用的 .env.bak-switch-* 备份"
    if dry_run:
        return True, bak
    shutil.copy2(bak, env_path)
    return True, bak


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "check"
    rest = [a for a in argv[1:] if not a.startswith("--")]
    src = rest[0] if len(rest) > 0 else (os.environ.get("D1_ROOT") or "H:/lib")
    dst = rest[1] if len(rest) > 1 else "I:/lib"
    env_path = os.path.join(os.path.dirname(HERE), ENV_NAME)

    if cmd == "check":
        res = preflight(src, dst)
        print("预检：%s → %s" % (res["src_root"], res["dst_root"]))
        print(summary(res))
        return 0 if res["ok"] else 3

    if cmd == "apply":
        res = preflight(src, dst)
        print(summary(res))
        if not res["ok"]:
            print("\n拒绝切换：预检没过。")
            return 3
        if "--yes" not in argv:
            print("\n预检通过。真要改 .env 请加 --yes"
                  "（会先备份成 .env.bak-switch-<时间戳>）。")
            return 0
        ok, info = apply_env(env_path, dst, dry_run=False)
        print(("已切换：" if ok else "切换失败：") + str(info))
        print("\n接着：docker compose up -d → 等预热 → 资源账本里点「核对磁盘」"
              "→ 不一致就用 /api/library/rebuild-links 重建库内链接。")
        return 0 if ok else 2

    if cmd == "rollback":
        ok, info = rollback(env_path, dry_run="--dry-run" in argv)
        print(("回滚：" if ok else "回滚失败：") + str(info))
        return 0 if ok else 2

    print("用法：switch_storage.py [check|apply --yes|rollback] [源根] [目标根]")
    return 1


if __name__ == "__main__":
    sys.exit(main())
