"""馒头限流：指数退避、落盘、以及「别把限流当致命错误」这条呈现规则。

背景（2026-11-08 现场）：
    finder 日志里「馒头触发频率限制」从 00:34 到 02:01 共 29 条，间隔**精确 180.0 秒**，
    90 分钟不恢复。原因是固定 120 秒冷却 + 页面 90 秒轮询：冷却一过那一轮必然真发请求，
    必然再被限，于是站方窗口被我们自己无限续期。
    同时前端 `if (d.error) throw` 把这条「临时状态」当致命错误，整个刷流面板变成一行红字。

本测试盯住四件事：
    1. 退避确实是指数的，且有上限；
    2. 限速状态能落盘、重启后不会退回「可以打了」；
    3. **档位只在冷静期（MTEAM_THROTTLE_RESET）之后才清零** —— 2026-11-10 修正：
       以前「任意一次成功」就清零，于是两个分区里只要有一个查成功，退避永远停在
       120 秒，升不到 240/480，「撞限流 → 静默 120s → 再撞」可以无限循环；
    4. brush 的错误文案不泄露内部类名，并且能区分 throttle / 真错误。

另有一条：两次逻辑请求之间必须隔 MTEAM_MIN_GAP（站方按请求数限速）。

跑法：python tools/tests/test_throttle.py
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="mpj_throttle_")
os.environ["STATE_DIR"] = TMP

import server          # noqa: E402
import brush           # noqa: E402

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print("  ✓   %s" % name)
    else:
        fail += 1
        print("  FAIL %s  %s" % (name, detail))


def reset():
    server._mteam_throttle_until = 0.0
    server._mteam_throttle_level = 0
    server._mteam_last_throttle_at = 0.0
    try:
        os.remove(server._THROTTLE_FILE)
    except OSError:
        pass


def fake_throttle_post(*a, **k):
    return json.dumps({"code": 1, "message": "請求過於頻繁"}).encode()


def fake_ok_post(*a, **k):
    return json.dumps({"code": 0, "data": {"ok": 1}}).encode()


def main():
    reset()
    server.MTEAM_API_KEY = "test-key"
    # 这些用例不测间隔，关掉免得每条都多等 1.2 秒（间隔单独在 [9] 测）
    server.MTEAM_MIN_GAP = 0.0
    server._mteam_post = fake_throttle_post

    print("[1] 连续命中时退避必须是指数的，且封顶")
    seen = []
    for _ in range(6):
        server._mteam_throttle_until = 0.0        # 模拟「冷却到点了，再试一次」
        try:
            server._mteam_call_once("/x")
        except server.MteamThrottled:
            pass
        seen.append(round(server.mteam_throttle_left()))
    # 允许 ±2 秒的调度误差
    # ★ 上限 2026-11-10 从 1800 提到 7200：实测静默 10 分钟后发 1 个请求仍被限，
    #   说明站方惩罚窗口比 30 分钟长；每 30 分钟戳一次很可能把窗口续期。
    expect = [120, 240, 480, 960, 1920, 3840]
    check("退避梯度 120/240/480/960/1920/3840", all(abs(a - b) <= 2 for a, b in zip(seen, expect)),
          "实际 %s" % seen)
    check("档位到了 6", server.mteam_throttle_state()[1] == 6,
          "level=%s" % (server.mteam_throttle_state()[1],))
    check("上限不超过 %d 秒" % server.MTEAM_THROTTLE_MAX,
          server.mteam_throttle_left() <= server.MTEAM_THROTTLE_MAX + 1)
    check("上限足以跨过站方惩罚窗口（>= 1 小时）",
          server.MTEAM_THROTTLE_MAX >= 3600, str(server.MTEAM_THROTTLE_MAX))

    print("\n[2] 限速状态要落盘，重启不能退回「可以打了」")
    path = server._THROTTLE_FILE
    check("文件已写入", os.path.exists(path), path)
    saved_left = server.mteam_throttle_left()
    saved_level = server._mteam_throttle_level
    server._mteam_throttle_until = 0.0            # 模拟进程重启后内存清零
    server._mteam_throttle_level = 0
    server._throttle_load()
    check("重启后档位恢复", server._mteam_throttle_level == saved_level,
          "%s != %s" % (server._mteam_throttle_level, saved_level))
    check("重启后剩余时间恢复", abs(server.mteam_throttle_left() - saved_left) <= 2,
          "%.1f != %.1f" % (server.mteam_throttle_left(), saved_left))

    print("\n[3] 冷却期内不再发请求，直接抛 MteamThrottled")
    called = {"n": 0}

    def counting_post(*a, **k):
        called["n"] += 1
        return fake_ok_post()

    server._mteam_post = counting_post
    try:
        server._mteam_call("/x", tries=3)
        raised = False
    except server.MteamThrottled:
        raised = True
    check("冷却期内抛 MteamThrottled", raised)
    check("冷却期内一个请求都没发", called["n"] == 0, "发了 %d 次" % called["n"])
    check("文案说人话（无内部类名）", "MteamThrottled" not in str(server.MteamThrottled("x")))

    print("\n[4] 成功只解冷却；档位必须等冷静期过了才清零")
    server._mteam_throttle_until = 0.0
    server._mteam_post = fake_ok_post
    # 刚被限流没多久（冷静期内）→ 成功也不该把档位清零，否则退避永远升不上去
    lv = server._mteam_throttle_level
    server._mteam_last_throttle_at = __import__("time").time() - 5
    server._mteam_call_once("/x")
    check("冷却归零", server.mteam_throttle_left() == 0)
    check("档位保持（冷静期内）", server._mteam_throttle_level == lv,
          "level=%s（期望 %s）" % (server._mteam_throttle_level, lv))
    # 距上次限流超过冷静期 → 才算真的恢复
    server._mteam_last_throttle_at = __import__("time").time() - server.MTEAM_THROTTLE_RESET - 1
    server._mteam_call_once("/x")
    check("冷静期过后档位归零", server._mteam_throttle_level == 0,
          "level=%s" % server._mteam_throttle_level)
    check("落盘也清了", json.load(open(path, encoding="utf-8"))["level"] == 0)

    print("\n[5] brush 的错误文案：不泄露内部类名，限流说成「暂时取不到」")
    class MteamThrottled(RuntimeError):
        pass

    t = brush._err_text("normal", MteamThrottled("請求過於頻繁"))
    check("限流文案不带类名", "MteamThrottled" not in t and "?" not in t, t)
    check("限流文案说明是限流", "限流" in t, t)
    check("限流文案不带会跳变的秒数", "秒" not in t, t)
    e = brush._err_text("adult", RuntimeError("HTTP 502"))
    check("真错误保留原因", "502" in e and "成人" in e, e)

    print("\n[6] brush.status 必须把限流和真错误分开")
    brush._qb = None
    brush._search = lambda mode, page, size: (_ for _ in ()).throw(MteamThrottled("請求過於頻繁"))
    brush._throttle = lambda: (600.0, 3)
    brush._MODE_CACHE.clear()
    brush._MODE_ERR.clear()
    brush._state["error"] = ""
    brush._cfg["modes"] = ["normal"]
    brush.candidates(force=True)
    st = brush.status()
    check("error 里带限流说明", "限流" in str(st.get("error")), str(st.get("error")))
    check("error_kind=throttle", st.get("error_kind") == "throttle", str(st.get("error_kind")))
    check("throttle 字段带剩余秒数", st["throttle"]["left"] > 0, str(st.get("throttle")))
    check("throttle 字段带档位", st["throttle"]["level"] == 3, str(st.get("throttle")))

    print("\n[7] 真错误不能被当成限流")
    brush._throttle = lambda: (0.0, 0)
    brush._MODE_CACHE.clear()
    brush._MODE_ERR.clear()
    brush._state["error"] = ""
    brush._search = lambda mode, page, size: (_ for _ in ()).throw(RuntimeError("HTTP 502"))
    brush.candidates(force=True)
    st = brush.status()
    check("error_kind=error", st.get("error_kind") == "error", str(st.get("error_kind")))
    check("throttle.left=0", st["throttle"]["left"] == 0, str(st.get("throttle")))

    print("\n[8] 删种失败这类真错误，即使同时在限流也不能被吞成 throttle")
    brush._throttle = lambda: (600.0, 2)
    brush._state["error"] = "删种失败：RuntimeError: boom"
    st = brush.status()
    check("仍判为 error", st.get("error_kind") == "error", str(st.get("error_kind")))

    print("\n[9] 两次逻辑请求之间必须有最小间隔（站方按请求数限速）")
    import time
    server.MTEAM_MIN_GAP = 0.35
    server._mteam_gap_at = 0.0                 # 复位
    server._mteam_post = fake_ok_post
    t0 = time.time()
    server._mteam_call_once("/x")
    server._mteam_call_once("/x")
    gap = time.time() - t0
    check("两次请求间隔 >= MTEAM_MIN_GAP", gap >= 0.30, "%.2fs" % gap)
    server.MTEAM_MIN_GAP = 0.0
    t0 = time.time()
    server._mteam_call_once("/x")
    server._mteam_call_once("/x")
    gap0 = time.time() - t0
    # ★ 2026-11-26：原来写死 0.25s，机器一忙（跑全量套件时几十个进程抢 CPU）
    #   两次空调用也能超 0.25s —— 这是测量噪声，不是产品缺陷（test_throttle 在
    #   全量里偶发红就是因为这个）。改成「绝对阈值 + 相对阈值」二者取其一：
    #   只要比加了 0.35s 间隔那次明显小，就说明「设 0 确实没等待」。
    check("设 0 时不额外等待", gap0 < 0.25 or gap0 < gap * 0.6,
          "%.2fs（有间隔时 %.2fs）" % (gap0, gap))

    print("\n%s（通过 %d，失败 %d）" % ("全部通过" if not fail else "有失败项", ok, fail))
    return 1 if fail else 0


if __name__ == "__main__":
    # 导入侧有后台 daemon 线程（TMDB hosts 刷新等），直接 sys.exit 会在解释器
    # finalize 阶段和它抢 stdout 锁而 abort（见 test_state_backup.py 的说明）。
    _rc = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(_rc)
