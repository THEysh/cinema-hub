# -*- coding: utf-8 -*-
"""刷流 × qB 断连：状态要说得清、且不许被同轮别的逻辑抹掉。

2026-11-20 现场：qB 断连时页面上只有「活跃 0」，和「候选池空」长得一模一样；
而 status() 里 `_state["error"]` 是**直接下标**，状态文件里没有这个键时直接
KeyError → `/api/brush/status` 500 → 整张刷流卡空白。
"""
import json
import os
import sys
import tempfile
import urllib.error

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="bq-")
os.environ.update({"STATE_DIR": TMP, "QB_URL": "http://127.0.0.1:1",
                   "MTEAM_API_KEY": "", "TMDB_API_KEY": ""})
sys.path.insert(0, TOOLS)

import brush as B  # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


class DeadQB(object):
    def call(self, path, form=None, retry=True):
        raise urllib.error.URLError("connection refused")

    def torrents(self, tag=None):
        raise urllib.error.URLError("connection refused")

    def info(self, hashes=None):
        raise urllib.error.URLError("connection refused")

    def delete_hashes(self, hashes, delete_files=False):
        raise AssertionError("qB 断连时不许删种")


class OkQB(object):
    def call(self, path, form=None, retry=True):
        return "[]"

    def torrents(self, tag=None):
        return []

    def info(self, hashes=None):
        return []

    def delete_hashes(self, hashes, delete_files=False):
        return True


def use(qb):
    B.configure(qb, lambda *a, **k: [], lambda *a, **k: None, lambda *a, **k: (0, 0))


def fresh(enabled=True, frozen=False):
    B._load()
    B._cfg["enabled"] = enabled
    B._cfg["frozen"] = frozen
    B._state["items"] = {}
    B._state["error"] = ""
    B._state["idle_why"] = ""
    B._state["last_api"] = 0.0
    B._save()


def main():
    print("\n[1] status() 在状态文件缺 error 键时不许 500")
    fresh()
    B._state.pop("error", None)
    B._save()
    err = None
    try:
        st = B.status()
    except Exception as exc:                                  # noqa: BLE001
        err, st = exc, {}
    check(err is None, "[1] 不抛异常（%r）" % (err,))
    check("error" in st, "[1] 回包里仍有 error 字段（%r）" % (st.get("error"),))

    print("\n[2] qB 断连：error 说清「这一轮什么都没做」")
    fresh()
    use(DeadQB())
    B.clean()
    B._auto_fill()               # ★ 关键：候选刷新不许把上面那句抹掉
    st = B.status()
    check(st.get("qb_ok") is False, "[2] qb_ok=False（%r）" % (st.get("qb_ok"),))
    check("qB 没响应" in str(st.get("error") or ""),
          "[2] error 指向 qB（%r）" % (st.get("error"),))

    print("\n[3] qB 恢复：旧错误自动清掉")
    use(OkQB())
    B.clean()
    B._auto_fill()
    st = B.status()
    check(st.get("qb_ok") is True, "[3] qb_ok=True（%r）" % (st.get("qb_ok"),))
    check(not st.get("error"), "[3] error 已清空（%r）" % (st.get("error"),))

    print("\n[4] 断连 + 冻结：一个字节都不许删")
    fresh(enabled=True, frozen=True)
    use(DeadQB())
    B._state["items"] = {"a" * 40: {"hash": "a" * 40, "name": "x", "tag": "brush",
                                    "added": 0, "size": 1 << 30}}
    B._save()
    B.clean()                    # 不许抛、不许删
    check(B._state["items"], "[4] 记录还在（断连 → 整轮跳过）")

    print("\n[6] qB 回来的不是对象（代理页 / 版本差异）时，status 不许 500")

    class ListQB(OkQB):
        """qB 回一段 JSON 数组：老代码在这里 md.get() 直接 AttributeError。"""

        def call(self, path, form=None, retry=True):
            return "[]"

    fresh()
    B._OV_CACHE.update({"ts": 0.0, "data": None})
    use(ListQB())
    err = None
    try:
        st = B.status()
    except Exception as exc:                                  # noqa: BLE001
        err, st = exc, {}
    check(err is None, "[6] status() 不抛（%r）" % (err,))
    qb = st.get("qb") or {}
    check(qb.get("ok") is False, "[6] qb.ok=False（%r）" % (qb.get("ok"),))

    print("\n[7] 垃圾配置灌进去，状态文件仍合法、配置项类型不变")
    B._OV_CACHE.update({"ts": 0.0, "data": None})
    use(OkQB())
    bad = []
    for cfg in ({"config": None}, {"config": []}, {"keep_hours": "abc"},
                {"keep_hours": 10 ** 9}, {"max_active": True}, {"modes": ["zzz"]},
                {"quota_cap_gb": -5}, {"enabled": "maybe"}, {"unknown": 1}):
        try:
            B.set_config(cfg)
        except Exception as exc:                              # noqa: BLE001
            bad.append((cfg, repr(exc)))
    check(not bad, "[7] 9 组垃圾都不抛（%r）" % (bad[:2],))
    check(isinstance(B._cfg.get("keep_hours"), int) and 1 <= B._cfg["keep_hours"] <= 720,
          "[7] keep_hours 是夹好的整数（%r）" % (B._cfg.get("keep_hours"),))
    check(isinstance(B._cfg.get("enabled"), bool), "[7] enabled 还是 bool")
    on_disk = json.load(open(os.path.join(TMP, "brush.json"), encoding="utf-8"))
    check(set(on_disk) == {"config", "items", "stats"}, "[7] 落盘三个键（%r）" % (sorted(on_disk),))

    print("\n[5] 前端：刷流卡的告警框要能显示 st.error")
    html = open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    check("String(st.error || '')" in html, "[5] brRenderWarn 读了 st.error")
    check("刷流开着，但这一轮没加种" in html, "[5] 「开着没加种」有单独一行")

    print()
    if FAILED:
        print("✗ %d 项失败" % len(FAILED))
        for m in FAILED:
            print("   -", m)
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
