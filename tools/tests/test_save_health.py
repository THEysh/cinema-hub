# -*- coding: utf-8 -*-
"""第 62 轮：状态落盘失败时，界面必须知道（F-66）。

`_atomic_json` 失败只打一行日志，`_save_state()` 完全忽略返回值 ——
于是「分类建好了 / 忽略名单记下了 / 这条记录改好了」全都会说成功，
而磁盘上什么都没写。重启之后用户发现改动消失，且没有任何线索。

这里把「写失败」造出来（把 `_atomic_json` 换成返回 False），验四件事：
  1) `save_health()` 如实报 `ok=False` + 文件 + 原因；
  2) `_save_state()` / `_save_user_cats()` 返回 False（调用方能看见）；
  3) `register_user_cat()` 不再说「建好了」，而是说「没存下来」；
  4) `loop_health()` 的 `ok` 变 False 且带 `save` 字段（`/api/ping` 直接带出去，
     前端据此弹「台账写不进去」）。
再验恢复：把 `_atomic_json` 换回去之后一切回到正常，别留后遗症。
"""
import io
import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

_OK = [0, 0]


def check(cond, msg):
    if cond:
        _OK[0] += 1
        print("✓ %s" % msg)
    else:
        _OK[1] += 1
        print("✗ %s" % msg)


def fresh():
    """干净的 organizer：临时 STATE_DIR，重新加载模块。"""
    tmp = tempfile.mkdtemp(prefix="mpj_save_")
    os.environ["STATE_DIR"] = tmp
    for m in [k for k in list(sys.modules) if k == "organizer"]:
        del sys.modules[m]
    import organizer
    organizer.STATE_DIR = tmp
    organizer.STATE_FILE = os.path.join(tmp, "organized.json")
    organizer.USER_CATS_FILE = os.path.join(tmp, "user_cats.json")
    organizer._state = {"organized": {}, "ignored": set()}
    organizer._USER_CATS = {}
    organizer._SAVE_FAIL.update({"at": 0.0, "file": "", "error": ""})
    return organizer, tmp


def fail_writes(org, switch=True):
    """把落盘换成「必定失败」。返回还原函数。"""
    real = org._atomic_json
    if not switch:
        return lambda: None

    def bad(path, obj):
        org._SAVE_FAIL["at"] = time.time()
        org._SAVE_FAIL["file"] = os.path.basename(path)
        org._SAVE_FAIL["error"] = "OSError: [Errno 28] No space left on device"
        return False

    org._atomic_json = bad
    return lambda: setattr(org, "_atomic_json", real)


def main():
    org, tmp = fresh()
    try:
        # [1] 正常时健康
        h = org.save_health()
        check(h["ok"] is True and h["at"] == 0, "一开始健康（ok=%r）" % h["ok"])
        check(org._save_state() is True, "正常时 _save_state() 返回 True")

        # [2] 写失败 → 健康变红
        undo = fail_writes(org)
        ok = org._save_state()
        h = org.save_health()
        check(ok is False, "写失败时 _save_state() 返回 False")
        check(h["ok"] is False, "save_health() 报 ok=False")
        check(h["file"] == "organized.json", "报出是哪个文件（%s）" % h["file"])
        check("No space left" in h["error"], "报出原因（%s）" % h["error"][:40])
        check(org._save_user_cats() is False, "_save_user_cats() 也返回 False")

        # [3] loop_health 带上 save，且 ok=False
        lh = org.loop_health()
        check("save" in lh, "loop_health() 带 save 字段")
        check(lh["ok"] is False, "loop_health().ok 变 False（/api/ping 会带出去）")

        # [4] 建分类：不再谎报成功
        ok, msg = org.register_user_cat("tv/自建测试")
        check(ok is False, "落盘失败时 register_user_cat 返回 False")
        check("没存下来" in msg, "话术说清没存下来（%s）" % msg.splitlines()[0][:40])
        check("tv/自建测试" in org._USER_CATS, "内存里仍然可用（本次运行内不耽误用）")

        # [5] 恢复之后一切正常，别留后遗症
        undo()
        check(org._save_state() is True, "恢复后 _save_state() 又返回 True")
        ok, msg = org.register_user_cat("tv/自建测试2")
        check(ok is True and not msg, "恢复后建分类成功")
        written = json.load(io.open(org.USER_CATS_FILE, encoding="utf-8"))
        check("tv/自建测试2" in written, "分类真的落到盘上了")

        # [6] 窗口过期之后自动转回「健康」（120 秒）
        org._SAVE_FAIL["at"] = time.time() - (org.SAVE_FAIL_WINDOW + 5)
        h = org.save_health()
        check(h["ok"] is True and h["age"] > org.SAVE_FAIL_WINDOW,
              "超过 %d 秒没再失败 → 自动恢复健康（age=%.0fs）"
              % (org.SAVE_FAIL_WINDOW, h["age"]))

        # [7] 接线：/api/ping 带 organizer（里面有 save），前端会说这句话
        src = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
        check("organizer.loop_health()" in src, "/api/ping 走 organizer.loop_health()")
        html = io.open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
        check("h.save || {}" in html, "前端读 h.save")
        check("台账写不进去" in html, "前端有这条话术")
        check("saveBad" in html, "前端把「写不进去」和「某段在失败」分开处理")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("ok=%d fail=%d" % (_OK[0], _OK[1]))
    return 1 if _OK[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
