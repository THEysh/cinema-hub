#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载时可选保存盘（迭代 B8）。

用户 m04381：「I 盘也可以有 lib … 这里你可以设计一个，每次下载的时候用户可以选择
保存位置，当前的设计不能选择磁盘」。

本测试钉住：
  [1] disk_choices()：每块盘一行，带 label / free_gb / online / is_default
  [2] _choose_target：指定 d2 → 落到 d2 的刷流根；不指定 → 老行为（按配额自动挑）
  [3] 指定的盘不存在 → 报错并列出可用盘（不能偷偷换一块盘）
  [4] 配额不够 / 装完会挤爆 → 明确报错（说清缺多少，而不是「配额不足」四个字）
  [5] add(disk=...)：真把 save_path 落在指定盘，并在 state 里记下 disk
  [6] default_disk 配置：只能是 auto 或真实盘 id（写错了全部加种会失败）
  [7] 服务端与前端契约：/api/disks 路由、/api/brush/add 透传 disk、界面下拉框

跑法：python tools/tests/test_disk_choice.py
"""

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_bdc_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"),
                   "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
                   "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "",
                   "FINDER_WARM": "0", "SETTLE_SECONDS": "0", "RECLAIM_ON_DELETE": "0",
                   "MTEAM_API_KEY": "dummy"})
os.makedirs(os.environ["STATE_DIR"])

import brush as B          # noqa: E402
import organizer as O      # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


class FakeQB:
    def __init__(self):
        self.added = []

    def add_brush_file(self, raw, name, save_path, info_hash="", dl_limit=0):
        self.added.append({"name": name, "save_path": save_path, "hash": info_hash})
        return True

    def pause(self, hashes):
        # 开关关着时 add() 会立刻暂停刚加的种（否则「停止刷流」等于没停）。
        return True


def setup():
    r1 = os.path.join(BASE, "d1")
    r2 = os.path.join(BASE, "d2")
    for r in (r1, r2):
        os.makedirs(os.path.join(r, "brush"), exist_ok=True)
    O.DISKS[:] = [{"id": "d1", "root": r1, "label": "主盘H"},
                  {"id": "d2", "root": r2, "label": "备份I"}]
    O.DISK_DL.clear()
    O.DISK_DL.update({"d1": os.path.join(r1, "downloads"),
                      "d2": os.path.join(r2, "downloads")})
    O.lib_drop()
    B._state = {"config": dict(B.DEFAULTS), "items": {}, "log": [],
                "stats": {"added": 0, "deleted": 0, "uploaded": 0}}
    B._LAST_CAND["rows"] = [{"tid": "1001", "name": "某片", "size": 5 * 1024 ** 2,
                             "size_gb": 0.005, "free_left_h": None, "mode": "normal",
                             "score": 9}]
    B._torrent = lambda tid: {"name": "某片", "raw": b"dummy", "info_hash": "a" * 40}
    B._qb = FakeQB()
    return r1, r2


def main():
    r1, r2 = setup()

    print("[1] disk_choices：两块盘都列出来")
    ch = B.disk_choices()
    ids = [x["id"] for x in ch["disks"]]
    check(ids == ["d1", "d2"], "两块盘都在", ids)
    check(all("free_gb" in x and "online" in x for x in ch["disks"]), "带 free_gb / online")
    check(ch["default"] == "auto", "默认是 auto", ch["default"])
    check(ch["disks"][1]["label"] == "备份I", "label 用 FINDER_DISK_LABELS 那份", ch["disks"][1])

    print()
    print("[2] 指定盘 / 自动挑")
    ds, d, err = B._choose_target(1024 ** 2, "d2")
    check(not err and ds["id"] == "d2", "指定 d2 就落到 d2", err or (ds or {}).get("id"))
    check(d.startswith(r2), "目录在 d2 的刷流根下", d)
    ds2, d2, err2 = B._choose_target(1024 ** 2, None)
    check(not err2 and ds2["id"] in ("d1", "d2"), "不指定 → 自动挑一块", err2 or (ds2 or {}).get("id"))

    print()
    print("[3] 指定的盘不存在 → 说不清就报错，绝不偷偷换盘")
    ds3, d3, err3 = B._choose_target(1024 ** 2, "d9")
    check(ds3 is None and "d9" in err3, "报错里点名那块盘", err3)
    check("d1" in err3 and "d2" in err3, "并列出可用的盘", err3)

    print()
    print("[4] 配额/余量不够 → 说清差多少")
    B._cfg["quota_ratio"] = 0.0000001      # 配额压到几乎为 0
    ds4, d4, err4 = B._choose_target(4 * 1024 ** 2, "d2")
    check(ds4 is None and "配额" in err4, "配额不够时报配额", err4)
    B._cfg["quota_ratio"] = 0.9
    B._cfg["min_free_after_gb"] = 2000     # 保留量远超盘的实际空余
    ds5, d5, err5 = B._choose_target(1024 ** 2, "d2")
    check(ds5 is None and "保留量" in err5, "装完会挤爆时报保留量", err5)
    B._cfg["min_free_after_gb"] = 0
    B._cfg["quota_ratio"] = 0.9

    print()
    print("[5] add(disk='d2') 真的落在 d2")
    ok, msg = B.add("1001", by="manual", disk="d2")
    check(ok, "加种成功", msg)
    added = B._qb.added[-1] if B._qb.added else {}
    check((added.get("save_path") or "").startswith(r2), "qB 的 savepath 在 d2", added)
    it = list(B._state["items"].values())[-1]
    check(it.get("disk") == "d2", "state 里记了 disk=d2", it.get("disk"))
    check((it.get("dir") or "").startswith(r2), "记录目录也在 d2", it.get("dir"))

    print()
    print("[6] default_disk 白名单")
    B.set_config({"default_disk": "d2"})
    check(B._cfg.get("default_disk") == "d2", "能设成 d2", B._cfg.get("default_disk"))
    B.set_config({"default_disk": "d9"})
    check(B._cfg.get("default_disk") == "d2", "非法值被丢弃（还是 d2）", B._cfg.get("default_disk"))
    B.set_config({"default_disk": "auto"})
    check(B._cfg.get("default_disk") == "auto", "能设回 auto")

    print()
    print("[7] 服务端与前端契约")
    srv = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('"/api/disks"' in srv, "有 /api/disks 路由")
    check('disk=payload.get("disk")' in srv, "/api/brush/add 透传 disk")
    check('subdir=str(payload.get("subdir") or "")' in srv, "透传 subdir")
    idx = open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    check('id="brDisk"' in idx, "界面上有保存盘下拉")
    check("async function brDisksLoad" in idx, "有 brDisksLoad")
    check(idx.count("brDisksLoad()") >= 2, "进页面会调它")
    check("BR_DISK_KEY" in idx, "选择记进 localStorage")
    check("disk: ($('#brDisk') || {}).value || 'auto'" in idx, "加种时把选择带给后端")
    brush_src = open(os.path.join(TOOLS, "brush.py"), encoding="utf-8").read()
    check('"default_disk": "auto"' in brush_src, "brush 有 default_disk 默认值")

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
