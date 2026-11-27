#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B39：清掉 `files[]` 里「不属于库内文件」的补登行。

背景（B4b 交叉核对第一次跑真数据就暴露的）：`Blades.of.the.Guardians…` 那条记录有
5 条 `files[]`，其中 2 条 `state=exists` 的 `to` 指向**下载目录里的源文件**
（`from` 与 `to` 同名）。这类行：
  · 删除时会被当「库内文件」再删一次（`lib_paths_of` 已挡住，但记录本身还是脏的）；
  · 账本明细按同口径过滤后少两条 → `ledger_diff` 的 `ledger_behind` 永远差一点；
  · 深层比对（文件条数）也会一直报不一致。

判据：`to` 不在 `all_media_roots()` 之下 = 不是库内文件。**只删记录行，不动盘上文件。**

跑法：python tools/tests/test_scrub_file_rows.py
"""
import json
import os
import shutil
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


def main():
    tmp = tempfile.mkdtemp(prefix="scrub-")
    root = os.path.join(tmp, "lib")
    for kind in ("movies", "tv", "adult", "music"):
        os.makedirs(os.path.join(root, "media", kind), exist_ok=True)
    os.makedirs(os.path.join(root, "downloads", "movies"), exist_ok=True)
    state = os.path.join(root, ".finder")
    os.makedirs(state, exist_ok=True)
    os.environ.update({
        "STATE_DIR": state, "FINDER_DISKS": root,
        "MEDIA_ROOT": os.path.join(root, "media"),
        "MOVIE_DIR": os.path.join(root, "media", "movies"),
        "TV_DIR": os.path.join(root, "media", "tv"),
        "ADULT_DIR": os.path.join(root, "media", "adult"),
        "MUSIC_DIR": os.path.join(root, "media", "music"),
    })
    for k in ("D2_ROOT", "D3_ROOT"):
        os.environ.pop(k, None)

    import organizer as O
    media = os.path.join(root, "media", "movies")
    dl = os.path.join(root, "downloads", "movies", "片子甲")
    os.makedirs(dl, exist_ok=True)
    lib = os.path.join(media, "片子甲")
    os.makedirs(lib, exist_ok=True)
    for name in ("a.mkv", "a.md5", "a.nfo"):
        with open(os.path.join(dl, name), "wb") as fh:
            fh.write(b"1" * 100)
        O.hardlink(os.path.join(dl, name), os.path.join(lib, "正经 " + name))
    key = dl
    O._state["organized"][key] = {
        "src": "片子甲", "kind": "movies", "hash": "h" * 40,
        "target": lib,
        "files": [
            {"from": "a.mkv", "to": os.path.join(lib, "正经 a.mkv"), "state": "linked"},
            {"from": "a.md5", "to": os.path.join(lib, "正经 a.md5"), "state": "linked"},
            {"from": "a.nfo", "to": os.path.join(lib, "正经 a.nfo"), "state": "linked"},
            # 两条脏行：to 指向下载区源文件
            {"from": "a.md5", "to": os.path.join(dl, "a.md5"), "state": "exists"},
            {"from": "a.nfo", "to": os.path.join(dl, "a.nfo"), "state": "exists"},
        ],
    }
    O._save_state()

    print("[1] 演练：只报数，不改记录")
    r = O.scrub_file_rows(dry_run=True)
    check(r["rows"] == 2, "报出 2 条脏行", r)
    check(r["records"] == 1, "涉及 1 个记录", r)
    check(r["dry_run"] is True, "标记为演练", r)
    check(len(O._state["organized"][key]["files"]) == 5, "内存里还是 5 条（没动）", "")
    on_disk = json.load(open(os.path.join(state, "organized.json"), encoding="utf-8"))
    check(len(on_disk["organized"][key]["files"]) == 5, "磁盘上还是 5 条（没写）", "")

    print("[2] 真跑：只删脏行，盘上文件一个都不少")
    r = O.scrub_file_rows(dry_run=False)
    check(r["rows"] == 2, "清掉 2 条", r)
    rows = O._state["organized"][key]["files"]
    check(len(rows) == 3, "记录剩 3 条", rows)
    check(all(str(f.get("to", "")).startswith(os.path.normpath(media)) for f in rows),
          "剩下的都在媒体库里", [f.get("to") for f in rows])
    check(os.path.exists(os.path.join(dl, "a.md5")), "下载区源文件还在", "")
    check(os.path.exists(os.path.join(lib, "正经 a.md5")), "库内链接还在", "")
    on_disk = json.load(open(os.path.join(state, "organized.json"), encoding="utf-8"))
    check(len(on_disk["organized"][key]["files"]) == 3, "已落盘（3 条）", "")

    print("[3] 再跑一次：幂等，什么都不动")
    r = O.scrub_file_rows(dry_run=False)
    check(r["rows"] == 0 and r["records"] == 0, "没有可清的了", r)

    print("[4] 空 to 的行要留着（老记录里 from 有值、to 还空着）")
    O._state["organized"][key]["files"].append({"from": "b.mkv", "to": "", "state": ""})
    r = O.scrub_file_rows(dry_run=True)
    check(r["rows"] == 0, "空 to 不算脏行", r)
    O._state["organized"][key]["files"].pop()

    print("[5] 服务端与前端契约")
    srv = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('"/api/library/scrub-files"' in srv, "有 scrub-files 路由", "")
    check("organizer.scrub_file_rows(dry_run=not _apply)" in srv, "默认演练", "")
    check("_scrub_files_route" in srv, "实现体独立（同步/后台共用）", "")
    check("_job_start(\"scrub-files\"" in srv, "支持 async 后台任务", "")

    shutil.rmtree(tmp, ignore_errors=True)
    if fails:
        print("\nFAILED %d 项：%r" % (len(fails), fails))
        return 1
    print("\nOK 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
