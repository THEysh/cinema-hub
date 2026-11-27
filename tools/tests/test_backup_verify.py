#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B41：备份写完当场自检 —— 「备份没验证过 = 没有备份」。

事故那次就是备份目录里躺着一堆文件，真去恢复才发现其中一份 `organized.json`
是写了一半的（`'utf-8' codec can't decode byte 0xb5`）。所以这一轮让每次备份
写完后立刻验三件事（都是秒级），结论落在备份目录的 `.verify.json`，
`doctor` 直接读它：

1. `organized.json` 能不能解析、里面几条记录（0 条也算问题）；
2. `resources.db` 的 `PRAGMA quick_check` 是不是 ok、多少行；
3. 种子仓库 `seedbank/` 有没有文件（qB 数据丢了就靠它重加种子）。

跑法：python tools/tests/test_backup_verify.py
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOOLS)

fails = []


def check(cond, name, detail=""):
    if cond:
        print("  ✓ %s" % name)
    else:
        print("  ✗ %s %s" % (name, detail))
        fails.append(name)


def make_state(d):
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "organized.json"), "w", encoding="utf-8") as fh:
        json.dump({"organized": {"a": {"files": []}, "b": {"files": []}}}, fh)
    shutil.copy2(os.path.join(d, "organized.json"),
                 os.path.join(d, "user_cats.json"))
    conn = sqlite3.connect(os.path.join(d, "resources.db"))
    conn.execute("CREATE TABLE resources (resource_id TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO resources VALUES ('h1')")
    conn.execute("INSERT INTO resources VALUES ('h2')")
    conn.commit()
    conn.close()
    sb = os.path.join(d, "seedbank")
    os.makedirs(sb, exist_ok=True)
    with open(os.path.join(sb, "h1.torrent"), "wb") as fh:
        fh.write(b"d4:infod")
    return d


def main():
    tmp = tempfile.mkdtemp(prefix="bkverify-")
    state = make_state(os.path.join(tmp, "state"))
    dest = os.path.join(tmp, "backup")

    import state_backup as SB

    print("[1] 备份完自动自检，结论落 .verify.json")
    r = SB.backup_state(state, dest, keep=3, min_gap=0)
    check(r.get("ok") is True, "备份成功", r.get("error"))
    vf = r.get("verify") or {}
    check(vf.get("ok") is True, "自检通过", vf)
    items = {i["name"]: i for i in (vf.get("items") or [])}
    check(items.get("organized.json", {}).get("rows") == 2, "organized.json 2 条", items)
    check(items.get("resources.db", {}).get("rows") == 2, "resources.db 2 行", items)
    check(items.get("seedbank", {}).get("files") == 1, "seedbank 1 个种子", items)
    onfile = os.path.join(dest, r["dir"].split(os.sep)[-1], SB.VERIFY_NAME)
    check(os.path.exists(onfile), ".verify.json 落盘", onfile)
    data = json.load(open(onfile, encoding="utf-8"))
    check(data.get("ok") is True, "文件里也是 ok", data)

    print("[2] 备份坏了要能看出来（组织记录 0 条 / 解析失败 / 库结构坏）")
    bad = os.path.join(tmp, "badbk")
    os.makedirs(bad, exist_ok=True)
    with open(os.path.join(bad, "organized.json"), "w", encoding="utf-8") as fh:
        fh.write('{"organized": {}}')
    v = SB.verify_backup(bad, names=["organized.json"])
    check(v["ok"] is False and any("0 条" in p for p in v["problems"]),
          "0 条记录算问题", v)
    with open(os.path.join(bad, "organized.json"), "w", encoding="utf-8") as fh:
        fh.write("不是 json")
    v = SB.verify_backup(bad, names=["organized.json"])
    check(v["ok"] is False and any("解析失败" in p for p in v["problems"]),
          "解析失败算问题", v)
    with open(os.path.join(bad, "resources.db"), "wb") as fh:
        fh.write(b"not a sqlite file at all" * 100)
    v = SB.verify_backup(bad, names=["resources.db"])
    check(v["ok"] is False, "假 sqlite 算问题", v)
    empty_sb = os.path.join(bad, "seedbank")
    os.makedirs(empty_sb, exist_ok=True)
    v = SB.verify_backup(bad, names=[], dirs=["seedbank"])
    check(v["ok"] is False and any("seedbank 是空" in p for p in v["problems"]),
          "空种子仓库算问题", v)

    print("[3] 目录不存在 / 什么都不验时不炸")
    v = SB.verify_backup(os.path.join(tmp, "nope"))
    check(v["ok"] is False and v["problems"], "目录不存在返回问题", v)
    v = SB.verify_backup(tmp, names=[], dirs=[])
    check(v["ok"] is True, "没有可验的东西算通过", v)

    print("[4] doctor 会把自检结论显示出来")
    import doctor as D
    dest2 = os.path.join(tmp, "backup2")          # 没自检的旧备份
    os.makedirs(os.path.join(dest2, "20260101-000000"), exist_ok=True)
    shutil.copy2(os.path.join(state, "organized.json"),
                 os.path.join(dest2, "20260101-000000", "organized.json"))
    old = {k: os.environ.get(k) for k in ("STATE_BACKUP_DIR", "STATE_BACKUP_DIR2")}
    os.environ["STATE_BACKUP_DIR"] = dest           # 这份刚自检过 → OK
    os.environ["STATE_BACKUP_DIR2"] = dest2         # 这份旧、没自检 → SKIP
    try:
        items = D.check_backups(state)
        rows = [i for i in items if i.get("label") == "备份自检"]
        check(len(rows) >= 2, "每个目标都有一行「备份自检」", items)
        check(any(i.get("level") == D.OK for i in rows), "新备份 → OK", rows)
        skip = [i for i in rows if i.get("level") == D.SKIP]
        check(bool(skip), "旧备份没自检 → SKIP", rows)
        check(all("state_restore" in (i.get("detail") or "") for i in skip),
              "SKIP 文案给出下一步", skip)
        # 自检坏的备份 → FAIL（把 .verify.json 改成 ok=false 再问一次）
        vp = os.path.join(dest, r["dir"].split(os.sep)[-1], SB.VERIFY_NAME)
        with open(vp, "w", encoding="utf-8") as fh:
            json.dump({"ok": False, "problems": ["模拟坏备份"], "at": 1,
                       "items": []}, fh, ensure_ascii=False)
        items = D.check_backups(state)
        fail = [i for i in items
                if i.get("label") == "备份自检" and i.get("level") == D.FAIL]
        check(bool(fail), "自检坏 → FAIL", items)
        check(any("模拟坏备份" in (i.get("detail") or "") for i in fail),
              "FAIL 里带原因", fail)
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    shutil.rmtree(tmp, ignore_errors=True)
    if fails:
        print("\nFAILED %d 项：%r" % (len(fails), fails))
        return 1
    print("\nOK 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
