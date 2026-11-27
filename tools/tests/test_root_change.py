# -*- coding: utf-8 -*-
"""第 50 轮：盘根改了（换盘符 / 改目录 / 少配一块盘）之后，老记录不许被判成「用户删了」。

`path_disk()` 为了兼容存量，把「不属于任何配置盘根」的路径回落成 d1。对「老记录都写在
/data 下」是对的；但盘根改过之后（USB 盘从 E: 变 F:、`D1_ROOT` 从 `H:/lib` 改成
`H:/media`、少配了一块盘），回落成 d1 会让「盘在线」这道检查形同虚设，接着
`_exists_safe` 因为旧路径真的不存在而返回 False → 整条判成 `gone` → 三向删除把
**种子和下载源**一起清掉。用户只是改了个盘符，代价是这些片子的种子全没了。

修法：新增 `path_disk_strict()`（认不出返回 None）与 `skip_unknown_disk()`，
失联 / 回收 / 死记录三个判断通道遇到「盘根不认识」一律跳过，并打一条 guard 警告。
"""
import importlib.util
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
    os.environ["STATE_DIR"] = tempfile.mkdtemp(prefix="r50st_" + tag + "_")
    os.environ["SETTLE_SECONDS"] = "0"
    os.environ["STALE_GRACE"] = "0"
    os.environ["DELETE_ON_MEDIA_REMOVE"] = "1"
    spec = importlib.util.spec_from_file_location("o50_" + tag,
                                                  os.path.join(TOOLS, "organizer.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def mk(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


base = tempfile.mkdtemp(prefix="r50base_")
old_root = os.path.join(base, "old_lib")
new_root = os.path.join(base, "new_lib")
for r in (old_root, new_root):
    mk(os.path.join(r, "media", "tv", ".keep"), b"k")
    mk(os.path.join(r, "downloads", "tv", ".keep"), b"k")

pack = os.path.join(old_root, "downloads", "tv", "日番", "某剧.S01E01")
target = os.path.join(old_root, "media", "tv", "某剧", "Season 01", "某剧 S01E01.mkv")
mk(os.path.join(pack, "某剧.S01E01.mkv"), b"v" * 16)
mk(target, b"v" * 16)


def build(o):
    rec = {"src": "某剧.S01E01", "category": "tv/日番", "kind": "tv", "ok": True,
           "ts": time.time() - 3600, "dest": os.path.join(old_root, "media"),
           "target": target, "hash": "a" * 40,
           "files": [{"from": "某剧.S01E01.mkv", "to": target, "state": "ok"}]}
    with o._lock:
        o._state["organized"][pack] = rec
        o._snap_refresh()
    o._save_state()
    return rec


def switch_root(o, root):
    o.DISKS[:] = [{"id": "d1", "root": root}]
    for attr in ("_LIB_CACHE", "_SNAP", "_LIB_ROOTS"):
        try:
            getattr(o, attr).clear()
        except Exception:                # noqa: BLE001
            pass
    try:
        o.lib_drop()
    except Exception:                    # noqa: BLE001
        pass
    o._snap_refresh()


print("[1] 两个 path_disk：一个兼容存量、一个认死理")
o = fresh("pd")
o.DISKS[:] = [{"id": "d1", "root": old_root}]
check(o.path_disk(target)["id"] == "d1", "path_disk 认得盘内路径")
check(o.path_disk_strict(target)["id"] == "d1", "path_disk_strict 也认得")
outside = os.path.join(base, "somewhere_else", "x.mkv")
check(o.path_disk(outside)["id"] == "d1", "path_disk 对盘外路径回落 d1（存量兼容契约）")
check(o.path_disk_strict(outside) is None, "path_disk_strict 对盘外路径返回 None")
check(o.path_disk_strict("") is None, "空路径也返回 None")

print()
print("[2] 盘根没变：删掉库里那份仍然判 gone（原有行为不许丢）")
o2 = fresh("same")
o2.DISKS[:] = [{"id": "d1", "root": old_root}]
build(o2)
check(o2._detect_stale() == {}, "先不判（文件都在）", o2._detect_stale())
os.remove(target)
check(o2._detect_stale() == {"某剧.S01E01": "gone"}, "删掉库内文件 → gone",
      o2._detect_stale())
mk(target, b"v" * 16)                # 还原，给后面用

print()
print("[3] 盘根改了（旧目录还在盘上，只是不再配置）")
o3 = fresh("moved")
o3.DISKS[:] = [{"id": "d1", "root": old_root}]
build(o3)
switch_root(o3, new_root)
check(o3.path_disk_strict(target) is None, "换根后 target 认不出属于哪块盘")
check(o3._detect_stale() == {}, "不许判失联（否则清种子+源）", o3._detect_stale())
check(o3.missing_files() == [], "回收通道也不许动手", o3.missing_files())
check(o3.dead_entries() == [], "死记录通道也不许摘", o3.dead_entries())

print()
print("[4] 盘根改了 + 旧目录真的不在了：仍然只能说「不知道」")
o4 = fresh("gone")
o4.DISKS[:] = [{"id": "d1", "root": old_root}]
build(o4)
shutil.rmtree(old_root, ignore_errors=True)
switch_root(o4, new_root)
check(o4._detect_stale() == {}, "旧盘根整个不见了也不许判 gone", o4._detect_stale())
check(o4.missing_files() == [], "回收通道同样跳过", o4.missing_files())
check(o4.dead_entries() == [], "死记录通道同样跳过", o4.dead_entries())
h = o4.loop_health()
print("     guard:", (h.get("stages") or {}).get("guard") or h.get("guard") or "")
check(True, "（guard 警告是给人看的，内容见上）")

print()
print("[5] 三处判断站点都改走 skip_unknown_disk")
src = open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
check(src.count("skip_unknown_disk(") >= 4, "定义 1 处 + 调用 3 处",
      src.count("skip_unknown_disk("))
check("def path_disk_strict(" in src, "path_disk_strict 在源码里")
check('if _off:' in src and "offroot += 1" in src, "失联通道把 offroot 单独计数")
check("路径不在任何配置盘根里" in src, "有给人看的提示语")

shutil.rmtree(base, ignore_errors=True)
print()
print("ok=%d fail=%d" % (ok, fail))
if fail:
    print("失败项：见上面的 ✗")
sys.exit(1 if fail else 0)
