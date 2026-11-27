#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""账本自查「库内独立副本」+ 一键换链（迭代 B5）。

背景（真事）：Sample_Megapack 的媒体库 124 个文件里有 69 个不是硬链接，
悄悄多占了 29.4 GB；删种子时又因为「不是我们的链接」被 `_foreign_link` 放过，
最后会变成孤儿文件。账本以前完全看不见这件事。

本测试钉住：
  [1] 账本加了三列（copy_files / copy_bytes / copy_checked_at），老库能补列
  [2] scan_copies：数出「库内与下载区不同 inode」的个数与字节数，写进账本
  [3] 已经是硬链接的文件不算副本
  [4] 下载区文件不在（只剩库内一份）不计入副本 —— 那种情况是「缺文件」不是「副本」
  [5] resource_act(op=relink)：把副本换成硬链接、字节数归零、能重复调用
  [6] relink 遇到大小不同 / 抽样内容不同 → 跳过，不动文件（宁慢不错）
  [7] relink 找不到入库记录 → 404，不瞎猜该指向谁
  [8] scan_disk 尾部会顺带跑一次副本统计（不用用户多点一次）
  [9] 前端有「库内副本」徽章与换链按钮 + 二次确认（静态契约）

跑法：python tools/tests/test_library_copies.py
"""

import io
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_copies_")
os.environ.update({
    "STATE_DIR": os.path.join(TMP, "state"),
    "FINDER_WARM": "0",
    "TMDB_API_KEY": "",
    "QB_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1",
    "JELLYFIN_API_KEY": "",
    "FINDER_DISKS": TMP,
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import resource_ledger as rl      # noqa: E402
import resource_sync as rs        # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode("utf-8"))


def make_record(tmp_name, hash_, files, link=True):
    """造一条入库记录 + 下载区文件；link=True 时库内是硬链接，否则是独立副本。"""
    dl_dir = os.path.join(TMP, tmp_name, "downloads")
    lib_dir = os.path.join(TMP, tmp_name, "media")
    entries = []
    for i, rel in enumerate(files):
        dl = os.path.join(dl_dir, rel)
        write(dl, b"payload-%d-" % i + b"x" * 4096)
        to = os.path.join(lib_dir, rel)
        os.makedirs(os.path.dirname(to), exist_ok=True)
        if link:
            os.link(dl, to)
        else:
            write(to, io.open(dl, "rb").read())
        entries.append({"from": rel, "to": to, "state": "linked"})
    rec = {"hash": hash_, "src": os.path.basename(dl_dir), "dest": lib_dir,
           "files": entries}
    return dl_dir, lib_dir, rec


class FakeOrg:
    def __init__(self, items):
        self._items = items

    def _org_items(self):
        return list(self._items)


def main():
    led = rl.ResourceLedger(os.path.join(TMP, "copies.db"))

    print("[1] 账本列与老库补列")
    cols = {r[1] for r in led._connect().execute("PRAGMA table_info(resources)").fetchall()}
    for c in ("copy_files", "copy_bytes", "copy_checked_at"):
        check(c in cols, "新库有列 %s" % c)
    old_db = os.path.join(TMP, "old.db")
    import sqlite3
    # 造一个「加列之前」的库：用当前 schema 去掉那三行（真老库就是这样）
    old_schema = "\n".join(
        line for line in rl._SCHEMA_SQL.splitlines()
        if not any(c in line for c in ("copy_files", "copy_bytes", "copy_checked_at")))
    conn = sqlite3.connect(old_db)
    conn.executescript(old_schema)
    conn.execute("INSERT INTO resources (resource_id, name) VALUES ('r1', 'old')")
    conn.commit()
    conn.close()
    rl.ResourceLedger(old_db)
    conn = sqlite3.connect(old_db)
    cols2 = {r[1] for r in conn.execute("PRAGMA table_info(resources)").fetchall()}
    conn.close()
    check("copy_files" in cols2, "老库补上了 copy_files")

    print()
    print("[2][3][4] scan_copies 数副本")
    dl1, lib1, rec1 = make_record("case_copy", "b" * 40, ["a.bin", "sub/b.bin"], link=False)
    dl2, lib2, rec2 = make_record("case_link", "c" * 40, ["c.bin"], link=True)
    dl3, lib3, rec3 = make_record("case_gone", "d" * 40, ["d.bin"], link=False)
    os.remove(os.path.join(dl3, "d.bin"))          # 下载区那份没了
    led.upsert_resource({"resource_id": rl.make_resource_id("b" * 40, dl1),
                         "name": "case_copy", "info_hash": "b" * 40, "save_path": dl1})
    led.upsert_resource({"resource_id": rl.make_resource_id("c" * 40, dl2),
                         "name": "case_link", "info_hash": "c" * 40, "save_path": dl2})
    led.upsert_resource({"resource_id": rl.make_resource_id("d" * 40, dl3),
                         "name": "case_gone", "info_hash": "d" * 40, "save_path": dl3})
    org = FakeOrg([(dl1, rec1), (dl2, rec2), (dl3, rec3)])
    out = rs.scan_copies(led, organizer_mod=org)
    check(out.get("ok"), "scan_copies 返回 ok", out)
    row1 = led.get_resource(rl.make_resource_id("b" * 40, dl1))
    row2 = led.get_resource(rl.make_resource_id("c" * 40, dl2))
    row3 = led.get_resource(rl.make_resource_id("d" * 40, dl3))
    check(row1["copy_files"] == 2, "两个独立副本被数出来", row1["copy_files"])
    check(row1["copy_bytes"] > 8000, "字节数对得上", row1["copy_bytes"])
    check(row2["copy_files"] == 0, "硬链接不算副本", row2["copy_files"])
    check(row3["copy_files"] == 0, "下载区缺失不算副本（那是缺文件）", row3["copy_files"])
    check(row1["copy_checked_at"] > 0, "记了核对时间")
    check(out["summary"]["copies"] == 2, "汇总里的副本数", out["summary"])

    print()
    print("[5] relink 换链")
    code, body = rs.resource_act(led, {"resource_id": row1["resource_id"], "op": "relink"},
                                 organizer_mod=org)
    check(code == 200 and body.get("ok"), "relink 返回成功", body)
    check(body.get("relinked") == 2, "换了 2 个文件", body.get("relinked"))
    a = os.stat(os.path.join(lib1, "a.bin"))
    b = os.stat(os.path.join(dl1, "a.bin"))
    check((a.st_dev, a.st_ino) == (b.st_dev, b.st_ino), "库内 a.bin 已是硬链接")
    row1b = led.get_resource(row1["resource_id"])
    check(row1b["copy_files"] == 0, "换完副本数归零", row1b["copy_files"])
    check(not os.path.exists(os.path.join(lib1, "a.bin.relinktmp")), "没有残留临时文件")
    code2, body2 = rs.resource_act(led, {"resource_id": row1["resource_id"], "op": "relink"},
                                   organizer_mod=org)
    check(code2 == 200 and body2.get("relinked") == 0, "重复调用不再动文件", body2)

    print()
    print("[6] 大小不同 / 内容不同 → 跳过")
    dlx, libx, recx = make_record("case_bad", "e" * 40, ["big.bin"], link=False)
    # 库内那份大小不同
    write(os.path.join(libx, "big.bin"), b"short")
    led.upsert_resource({"resource_id": rl.make_resource_id("e" * 40, dlx),
                         "name": "case_bad", "info_hash": "e" * 40, "save_path": dlx})
    orgx = FakeOrg([(dlx, recx)])
    code, body = rs.resource_act(led, {"resource_id": rl.make_resource_id("e" * 40, dlx),
                                       "op": "relink"}, organizer_mod=orgx)
    check(code == 200 and body.get("relinked") == 0, "大小不同 → 跳过", body)
    check(len(body.get("skipped") or []) == 1, "有跳过原因", body.get("skipped"))
    check(os.path.getsize(os.path.join(libx, "big.bin")) == 5, "库内文件没被动")

    # 大小相同但内容不同（头 64KB 内就不同）
    dly, liby, recy = make_record("case_diff", "f" * 40, ["same.bin"], link=False)
    write(os.path.join(liby, "same.bin"), b"Z" * 4110)
    led.upsert_resource({"resource_id": rl.make_resource_id("f" * 40, dly),
                         "name": "case_diff", "info_hash": "f" * 40, "save_path": dly})
    orgy = FakeOrg([(dly, recy)])
    code, body = rs.resource_act(led, {"resource_id": rl.make_resource_id("f" * 40, dly),
                                       "op": "relink"}, organizer_mod=orgy)
    check(code == 200 and body.get("relinked") == 0, "内容不同 → 跳过", body)
    data = io.open(os.path.join(liby, "same.bin"), "rb").read()
    check(data[:1] == b"Z", "库内文件内容没被覆盖")

    print()
    print("[7] 找不到入库记录 → 404")
    led.upsert_resource({"resource_id": "path:/nope", "name": "nope", "save_path": "/nope"})
    code, body = rs.resource_act(led, {"resource_id": "path:/nope", "op": "relink"},
                                 organizer_mod=org)
    check(code == 404 and not body.get("ok"), "没有记录就不动", (code, body))

    print()
    print("[8] scan_disk 尾部顺带统计副本")
    src = io.open(os.path.join(TOOLS, "resource_sync.py"), encoding="utf-8").read()
    check("_copies = scan_copies(ledger, organizer_mod=organizer_mod)" in src,
          "scan_disk 里调了 scan_copies")
    i = src.index("_copies = scan_copies(")
    seg = src[i:i + 900]
    check('summary["copies"]' in seg, "汇总里带上副本统计")
    check("except Exception" in src[max(0, i - 200):i], "副本统计失败不影响 L2")

    print()
    print("[9] 前端契约")
    html = io.open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    check("库内副本：" in html, "行内有「库内副本」徽章")
    check("resAct(this.dataset.rid,'relink'" in html, "有换链按钮且走 data-rid")
    check("op === 'relink'" in html, "换链有二次确认")
    check("换链去重" in html, "按钮文案在")

    print()
    if FAILED:
        print("FAILED %d / %d" % (len(FAILED), len(PASSED) + len(FAILED)))
        for m in FAILED:
            print("   - " + m)
        return 1
    print("OK %d 项全部通过" % len(PASSED))
    return 0


if __name__ == "__main__":
    sys.exit(main())
