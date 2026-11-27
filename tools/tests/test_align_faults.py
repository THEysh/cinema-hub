# -*- coding: utf-8 -*-
"""入库即对齐（seedguard.align_after_organize）的失败隔离（长期测试第 7 轮）。

背景：入库成功后 organizer 会在后台线程里把 qB 的落点按发布原名对齐一次。
线程里的异常传不回调用方 —— Python 只会往 stderr 甩一段 traceback，日志里
看不出是哪条入库触发的，而且看起来像崩了。这个文件钉住：

  [1] 对齐抛异常：入库不受影响、线程干净结束、日志只有一行「入库即对齐失败」；
  [2] ok=False 的记录不触发对齐（失败的入库不该去动 qB 的文件优先级）；
  [3] 没注入对齐器时什么都不做（单测/离线模式）；
  [4] 正常注入时线程真的跑完；
  [5] 静态断言：线程 target 必须是包了 try/except 的包装函数。

跑法：python tools/tests/test_align_faults.py
"""

import contextlib
import io
import os
import shutil
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_alignf_")
os.environ.update({
    "STATE_DIR": os.path.join(BASE, "state"),
    "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as o  # noqa: E402

OK, BAD = [], []


def check(cond, msg, extra=""):
    (OK if cond else BAD).append(msg)
    print(("  \u2713 " if cond else "  \u2717 ") + msg +
          (("  \u2192 " + str(extra)) if extra and not cond else ""))


def wait_thread(timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if not any(t.name == "seed-align" for t in threading.enumerate()):
            return True
        time.sleep(0.02)
    return False


def run_align(rec):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        o._align_seed_after_organize(rec)
        wait_thread()
    return buf.getvalue()


def case_boom():
    print("\n[1] 对齐器抛异常")
    seen = []

    def boom(rec):
        seen.append(rec)
        raise RuntimeError("aligner exploded")

    o.set_seed_aligner(boom)
    try:
        out = run_align({"ok": True, "src": "Boom.2026", "target": "x.mkv"})
    except Exception as exc:                     # 调用方绝不该收到异常
        check(False, "对齐失败不许冒到调用方", "%s: %s" % (type(exc).__name__, exc))
        out = ""
    check(seen, "对齐器确实被调用了（不然这条用例什么都没测）", seen)
    check(not any(t.name == "seed-align" for t in threading.enumerate()),
          "线程干净结束，不留死线程")
    check("入库即对齐失败" in out, "日志里有一行能读懂的失败说明", out[-300:])
    check("Traceback" not in out, "不许把裸 traceback 甩进日志", out[-300:])
    check("aligner exploded" in out, "失败原因带上异常信息", out[-300:])


def case_not_ok():
    print("\n[2] ok=False 的记录不触发对齐")
    seen = []
    o.set_seed_aligner(lambda rec: seen.append(rec))
    run_align({"ok": False, "src": "Failed.2026", "error": "主视频没进库"})
    check(not seen, "失败记录不去动 qB 的优先级", seen)


def case_no_aligner():
    print("\n[3] 没注入对齐器")
    o.set_seed_aligner(None)
    try:
        out = run_align({"ok": True, "src": "Offline.2026"})
    except Exception as exc:
        check(False, "没注入时不许抛异常", exc)
        return
    check(not any(t.name == "seed-align" for t in threading.enumerate()), "不起线程")
    check(out.strip() == "", "也不打日志（离线/单测模式应该安静）", out)


def case_ok_path():
    print("\n[4] 正常注入时线程真的跑完")
    done = threading.Event()

    def ok(rec):
        done.set()

    o.set_seed_aligner(ok)
    run_align({"ok": True, "src": "Fine.2026"})
    check(done.is_set(), "对齐线程跑到了对齐器里")


def case_static():
    print("\n[5] 静态断言")
    src = open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
    check("threading.Thread(target=_run, name=\"seed-align\"" in src,
          "线程 target 是包过 try/except 的 _run")
    check("threading.Thread(target=_seed_aligner" not in src,
          "不许再把裸对齐器直接丢进线程")


def main():
    for fn in (case_boom, case_not_ok, case_no_aligner, case_ok_path, case_static):
        try:
            fn()
        except Exception as exc:
            check(False, fn.__name__ + " 抛异常", "%s: %s" % (type(exc).__name__, exc))
    o.set_seed_aligner(None)
    print("\n通过 %d 项，失败 %d 项" % (len(OK), len(BAD)))
    for m in BAD:
        print("  \u2717 " + m)
    return 0 if not BAD else 1


if __name__ == "__main__":
    code = main()
    shutil.rmtree(BASE, ignore_errors=True)
    sys.exit(code)
