#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""账本事件驱动写入（迭代 B1）。

以前账本只能靠「同步 qB」全量重扫才对得上：入库/移动/删除/还原只改
`organized.json`，账本要等用户下次点同步才知道。于是刚删掉的东西还挂在
账本里、刚入库的要等一轮才出现。

本测试钉住四个事件函数（`tools/ledger_events.py`）：
  [1] on_organize：建行、写 save_path/expected_files/disk_exists，不碰 qB 字段
  [2] on_organize 对已有 hash 行是**合并**（不把 qB 字段抹成默认值）
  [3] on_relocate：路径键的行跟着搬到新落点；旧键消失
  [4] on_delete：按 hash + 按落点一起清（含落点下面的子路径）
  [5] on_restore：还原回来的落点重新登记
  [6] fail-soft：账本抛异常时事件函数不抛、返回 0（账本坏了不能把删除/移动弄挂）
  [7] server 四个写入口真的接了事件（静态契约）

跑法：python tools/tests/test_ledger_events.py
"""

import io
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_ledger_events_")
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
import ledger_events as lev       # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def new_ledger(name):
    return rl.ResourceLedger(os.path.join(TMP, name + ".db"))


REC = {
    "src": "/data/downloads/movie/测试包",
    "hash": "a" * 40,
    "name": "测试包",
    "target": "/data/media/movies/测试包",
    "category": "movie",
    "files": [
        {"from": "/data/downloads/movie/测试包/e01.mkv", "to": "/data/media/movies/测试包/e01.mkv", "size": 100},
        {"from": "/data/downloads/movie/测试包/e02.mkv", "to": "/data/media/movies/测试包/e02.mkv", "size": 200},
    ],
}


def main():
    print("[1] on_organize 建行")
    led = new_ledger("org")
    n = lev.on_organize({REC["src"]: REC}, ledger=led)
    check(n == 1, "写了一条", n)
    row = led.get_resource("a" * 40)
    check(bool(row), "按 hash 建行（与 qB 同步的行同一个键）", row and row.keys())
    check(row and row["save_path"] == "/data/downloads/movie/测试包", "save_path 是下载落点",
          row and row["save_path"])
    check(row and row["disk_exists"] == 1 and row["disk_status"] == "ok", "标成磁盘上有")
    check(row and row["expected_files"] == ["e01.mkv", "e02.mkv"], "expected_files 是相对路径",
          row and row["expected_files"])
    check(row and row["total_size"] == 300, "total_size 累加文件大小", row and row["total_size"])
    check(row and row["qb_exists"] == 0, "不假装知道 qB 状态（qb_exists 仍为 0）",
          row and row["qb_exists"])
    check(row and row["pt_seeding_ok"] == -1, "PT 状态仍为「未核对」")

    print("[1b] 记录表的键是条目名时，save_path 仍然要是绝对路径")
    led_b = new_ledger("org_namekey")
    rec_b = dict(REC)
    rec_b["hash"] = "f" * 40
    lev.on_organize({"_hs_b1": rec_b}, ledger=led_b)   # 键是名字，不是路径
    row_b = led_b.get_resource("f" * 40)
    check(row_b and row_b["save_path"] == REC["src"], "save_path 取 rec['src'] 的绝对路径",
          row_b and row_b["save_path"])

    print("[1c] 拿不到绝对路径时不写 save_path（别写相对值）")
    led_c = new_ledger("org_rel")
    rec_c = {"hash": "9" * 40, "name": "只有名字", "files": []}   # 没有 src、键也不是路径
    lev.on_organize({"_hs_x": rec_c}, ledger=led_c)
    row_c = led_c.get_resource("9" * 40)
    check(row_c and not row_c["save_path"], "save_path 保持空，不写成相对名字",
          row_c and row_c["save_path"])

    print("[2] on_organize 对已有行是合并")
    led2 = new_ledger("merge")
    led2.upsert_resource({"resource_id": "b" * 40, "info_hash": "b" * 40, "name": "老名字",
                          "qb_exists": 1, "qb_state": "uploading", "qb_progress": 1.0,
                          "seed_state": "idle"})
    rec2 = dict(REC)
    rec2["hash"] = "b" * 40
    lev.on_organize({REC["src"]: rec2}, ledger=led2)
    row2 = led2.get_resource("b" * 40)
    check(row2["qb_exists"] == 1 and row2["qb_state"] == "uploading", "qB 字段没被抹掉",
          (row2["qb_exists"], row2["qb_state"]))
    check(row2["seed_state"] == "idle", "做种取证结论也没被抹掉", row2["seed_state"])
    check(row2["name"] == "测试包", "名字按入库记录更新", row2["name"])

    print("[3] on_relocate 搬路径键的行")
    led3 = new_ledger("mv")
    old_t, new_t = "/data/media/tv/老名字", "/data/media/adult/movies/新名字"
    rid = rl.make_resource_id("", old_t)
    led3.upsert_resource({"resource_id": rid, "name": "老名字", "save_path": old_t})
    mv = lev.on_relocate(old_t, new_t, ledger=led3)
    check(mv == 1, "改了一行", mv)
    check(led3.get_resource(rid) is None, "旧键没了")
    check(bool(led3.get_resource(rl.make_resource_id("", new_t))), "新键在")
    check(led3.list_resources(status="all")["items"][0]["save_path"] == new_t, "落点已更新")

    print("[4] on_delete 按 hash + 按落点清")
    led4 = new_ledger("del")
    led4.upsert_resource({"resource_id": "c" * 40, "info_hash": "c" * 40, "name": "有种子"})
    led4.upsert_resource({"resource_id": rl.make_resource_id("", REC["target"]),
                          "name": "纯本地", "save_path": REC["target"]})
    led4.upsert_resource({"resource_id": rl.make_resource_id("", REC["target"] + "/子目录/文件.mkv"),
                          "name": "子路径", "save_path": REC["target"] + "/子目录/文件.mkv"})
    dn = lev.on_delete(hashes=["c" * 40], targets=[REC["target"]], ledger=led4)
    check(dn == 3, "三条都清掉（hash 一行 + 落点 + 子路径）", dn)
    check(led4.list_resources(status="all")["counts"]["all"] == 0, "账本空了",
          led4.list_resources(status="all")["counts"])

    print("[5] on_restore 重新登记")
    led5 = new_ledger("rs")
    rn = lev.on_restore([REC["target"]], {"d" * 40: dict(REC, hash="d" * 40, target=REC["target"])},
                        ledger=led5)
    check(rn == 1, "登记了一条", rn)
    row5 = led5.get_resource("d" * 40)
    check(bool(row5) and row5["disk_status"] == "ok", "还原回来的标成磁盘上有", row5)

    print("[5b] on_restore 也吃 {to: 路径} 行")
    led_5b = new_ledger("rs_dict")
    rn2 = lev.on_restore([{"to": REC["target"]}], {}, ledger=led_5b)
    check(rn2 == 1, "dict 行也登记成功", rn2)

    print("[6] fail-soft：账本坏了也不能把主流程带崩")
    class Boom:
        def upsert_resource(self, *a, **k):
            raise RuntimeError("db is on fire")

        def delete_resource(self, *a, **k):
            raise RuntimeError("db is on fire")

        def delete_by_path(self, *a, **k):
            raise RuntimeError("db is on fire")

        def get_resource(self, *a, **k):
            raise RuntimeError("db is on fire")

        def patch_resource(self, *a, **k):
            raise RuntimeError("db is on fire")

    for fn, args in (
        (lev.on_organize, ({REC["src"]: REC},)),
        (lev.on_relocate, ("/a", "/b")),
        (lev.on_delete, ((), ("e" * 40,), ())),
        (lev.on_restore, ([REC["target"]], {})),
    ):
        try:
            out = fn(*args, ledger=Boom())
            check(out == 0, "%s 返回 0 而不抛" % fn.__name__, out)
        except Exception as exc:                     # noqa: BLE001
            check(False, "%s 不许抛异常" % fn.__name__, exc)

    print("[7] server 四个写入口都接了事件")
    with io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8") as fh:
        srv = fh.read()
    check("import ledger_events" in srv, "server 导入了 ledger_events")
    check("ledger_events.on_organize(" in srv, "入库接了事件")
    # added 里的 src 是条目名，organized 的键才是绝对路径 → 必须按对象 id 反查键
    check("_by_id = {id(v): k for k, v in _recs.items()}" in srv,
          "入库事件用对象 id 反查绝对路径键")
    check("os.path.basename(str(_k)) == _nm" in srv, "有兜底：按条目名匹配键")
    check("ledger_events.on_relocate(" in srv, "移动接了事件")
    check("ledger_events.on_delete(" in srv, "删除接了事件")
    check("_fk = str(organizer.find_key(s) or \"\").strip()" in srv,
          "删除事件带上 find_key 解析出的绝对下载路径")
    check("ledger_events.on_restore(" in srv, "还原接了事件")
    # 每个事件都在 try 里（fail-soft）
    for name in ("on_organize", "on_relocate", "on_delete", "on_restore"):
        i = srv.index("ledger_events." + name + "(")
        seg = srv[max(0, i - 1500):i]
        check("try:" in seg, "%s 外面有 try（fail-soft）" % name)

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
