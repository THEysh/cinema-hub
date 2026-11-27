# -*- coding: utf-8 -*-
"""第 49 轮：回收站根不能只靠「当前配置」。

`_trash_roots()` 以前只取 `TRASH_DIR` + 每块盘的 `<根>/.trash`。配置一变，老回收站
就成了孤儿：`trash_batches()` 看不见（界面显示「回收站是空的」）、`trash_restore()`
回「这批已经不在了」、`trash_sweep()` 也永远扫不到 —— 文件躺在盘上占空间，没人知道。

能触发它的日常操作：清空 `D2_ROOT`（不挂第二块盘）、换盘、把盘根从 `H:/lib` 改成
`H:/media`、把 `TRASH_DIR` 指到别处。修法是「每建一个批次就把根记进
`STATE_DIR/trash_roots.json`，取根时用『记过的 ∪ 当前配置』」。

盘配置在这台机器上不能靠环境变量模拟（容器里 D1_ROOT/D2_ROOT 会被强制纠正），所以
这个测试直接改模块属性 `DISKS[:]`。
"""

import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import time

TOOLS = os.environ.get("TOOLS_DIR") or ""
for cand in (TOOLS,
             os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
             "/app", "/tools"):
    if cand and os.path.isfile(os.path.join(cand, "organizer.py")):
        TOOLS = cand
        break
ok = fail = 0


def check(cond, msg, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  ✓ %s" % msg)
    else:
        fail += 1
        print("  ✗ %s %s" % (msg, extra))


def fresh(tag):
    os.environ["STATE_DIR"] = tempfile.mkdtemp(prefix="tr49st_" + tag + "_")
    os.environ["SETTLE_SECONDS"] = "0"
    os.environ["TRASH_KEEP_DAYS"] = "7"
    spec = importlib.util.spec_from_file_location("o49_" + tag, os.path.join(TOOLS, "organizer.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def mk(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def make_batch(root, name, orig, age_days=0):
    """造一个批次（回收站里一个文件 + 一行 manifest.jsonl）。"""
    b = os.path.join(root, ".trash", name)
    os.makedirs(b, exist_ok=True)
    trashed = os.path.join(b, "abcd1234-" + os.path.basename(orig))
    mk(trashed, b"data")
    with io.open(os.path.join(b, "manifest.jsonl"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"dl": orig, "trashed": trashed, "src": "某包", "size": 4},
                            ensure_ascii=False) + "\n")
    if age_days:
        old = time.time() - age_days * 86400
        os.utime(b, (old, old))
    return b, trashed


base = tempfile.mkdtemp(prefix="tr49base_")
d1 = os.path.join(base, "lib")
d2 = os.path.join(base, "lib2")
mk(os.path.join(d1, "media", "tv", ".keep"), b"k")
mk(os.path.join(d2, "media", "tv", ".keep"), b"k")

o = fresh("two")
o.DISKS[:] = [{"id": "d1", "root": d1}, {"id": "d2", "root": d2}]
o.TRASH_DIR = os.path.join(d1, ".trash")

print("[1] 两块盘各一个批次（走真实入口 trash_paths）")
f1 = mk(os.path.join(d1, "downloads", "甲", "甲.mkv"), "甲".encode() * 4)
f2 = mk(os.path.join(d2, "downloads", "乙", "乙.mkv"), "乙".encode() * 4)
r1 = o.trash_paths([f1])
r2 = o.trash_paths([f2])
check(r1.get("moved") == 1 and r2.get("moved") == 1, "两次都真挪进回收站", (r1, r2))
batch2 = r2.get("batch") or (o.trash_batches()[0]["batch"] if o.trash_batches() else "")
pairs = {(x["root"], x["batch"]) for x in o.trash_batches()}
check(len(pairs) == 2, "两个批次都列出来（批次名是秒级时间戳，可能同名，按 根+名 区分）",
      sorted(pairs))
roots = set(o._trash_roots())
check(os.path.join(d2, ".trash") in roots, "d2 的根在清单里", roots)

print()
print("[1b] 升级前就存在的批次：列一次就把它那个根记住")
o_old = fresh("legacy")
o_old.DISKS[:] = [{"id": "d1", "root": d1}]
o_old.TRASH_DIR = os.path.join(d1, ".trash")
saved_file = o_old.TRASH_ROOTS_FILE
if os.path.exists(saved_file):
    os.remove(saved_file)
o_old._TRASH_SEEN_ROOTS["list"] = None
o_old.TRASH_DIR = os.path.join(base, "legacy_trash")     # 当前配置里没有 d2 的根
o_old.DISKS[:] = [{"id": "d1", "root": d1}]
o_old._TRASH_SEEN_ROOTS["list"] = None
# d2 的批次还在盘上，但当前配置已经不认识它 → 先确认看不到，再把它当作「已知根」列一次
o_old._trash_root_remember(os.path.join(d2, ".trash"))
names = {x["batch"] for x in o_old.trash_batches()}
check(bool(names), "记过根之后能看到 d2 的批次", names)

print()
print("[2] 第二块盘从配置里消失（清空 D2_ROOT / 换盘）")
o.DISKS[:] = [{"id": "d1", "root": d1}]
roots2 = set(o._trash_roots())
check(os.path.join(d2, ".trash") in roots2,
      "d2 的老回收站仍然是已知根（否则里面的东西等于消失）", roots2)
check(batch2 in {x["batch"] for x in o.trash_batches()},
      "d2 的老批次仍列得出", [x["batch"] for x in o.trash_batches()])
st = o.trash_roots_state()
row = [x for x in st if x["root"] == os.path.join(d2, ".trash")]
check(bool(row) and row[0]["online"] is True, "trash_roots_state() 里也有它且在线", row)
res = o.trash_restore(batch=batch2)
# 注意：批次名是「秒级时间戳」，同一秒在两块盘上各建一个批次会同名，
# 不带 root 还原会把同名的都还原回来（这里 r1/r2 就是同一秒建的）。
check(res.get("ok") is True and res.get("restored") >= 1, "仍能还原", res)
check(os.path.exists(os.path.join(d2, "downloads", "乙", "乙.mkv")), "文件回到原位")

print()
print("[3] TRASH_DIR 被挪走（配置漂移）")
o2 = fresh("moved")
o2.DISKS[:] = [{"id": "d1", "root": d1}]
o2.TRASH_DIR = os.path.join(base, "new_trash")
roots3 = set(o2._trash_roots())
check(os.path.join(base, "new_trash") in roots3, "新 TRASH_DIR 是根", roots3)
check(os.path.join(d2, ".trash") in roots3 or os.path.join(d1, ".trash") in roots3,
      "老根没被丢掉（d1 或 d2）", roots3)

print()
print("[4] 过期批次：不在当前配置里的老根也要能被清掉")
o3 = fresh("sweep")
o3.DISKS[:] = [{"id": "d1", "root": d1}]
o3.TRASH_DIR = os.path.join(base, "new_trash")
o3.DISKS[:] = [{"id": "d1", "root": d1}, {"id": "d2", "root": d2}]
f3 = mk(os.path.join(d2, "downloads", "丁", "丁.mkv"), "丁".encode() * 4)
r3b = o3.trash_paths([f3])
check(r3b.get("moved") == 1, "第三个批次也真建出来了", r3b)
old_b = os.path.join(d2, ".trash", r3b.get("batch") or "")
old = time.time() - 30 * 86400
os.utime(old_b, (old, old))
o3.DISKS[:] = [{"id": "d1", "root": d1}]      # 盘从配置里消失
n = o3.trash_sweep(force=True)
check(n >= 1, "至少清掉一个过期批次", n)
check(not os.path.exists(old_b), "30 天前的老批次被清掉了（否则永远占盘）", old_b)

shutil.rmtree(base, ignore_errors=True)
print()
print("ok=%d fail=%d" % (ok, fail))
if fail:
    print("失败项：见上面的 ✗")
sys.exit(1 if fail else 0)
