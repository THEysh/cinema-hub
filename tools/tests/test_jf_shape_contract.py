# -*- coding: utf-8 -*-
"""Jellyfin 回「不是我们以为的形状」时，organizer 的入口不许抛。

第十八轮实测：`jf_ghost_scan()` 里 `data.get("Items")` 与
`(it.get("Path") or "").strip()` 都没做类型检查 —— 反代给 JSON 数组、
登录页给裸字符串、Path 给数字，全部变成 AttributeError 直穿
`/api/jf/purge`。这条链还挂在主循环上，所以「一次抛」= 清理按钮 500。
"""
import os
import sys
import tempfile
import urllib.error

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="jfsh-")
os.environ.update({
    "STATE_DIR": TMP,
    "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "JELLYFIN_API_KEY": "k" * 32,
    "TMDB_API_KEY": "", "MTEAM_API_KEY": "",
})
sys.path.insert(0, TOOLS)

import organizer as O  # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


class Resp(object):
    def __init__(self, body):
        self._b = body

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Opener(object):
    def __init__(self, body):
        self.body = body

    def open(self, req, timeout=None, **kw):
        if isinstance(self.body, Exception):
            raise self.body
        return Resp(self.body)


def use(body):
    O.OPENER = Opener(body)


BODIES = [
    (b"", "空"), (b"{}", "空对象"), (b"[]", "数组"), (b"null", "null"),
    (b'"x"', "裸字符串"), (b"1.5", "数字"),
    (b'{"Items": null}', "Items=null"), (b'{"Items": [1,2]}', "Items 里是数字"),
    (b'{"Items": [{"Path": 5}]}', "Path 是数字"),
    (b'{"Items": [{"Path": null}]}', "Path 是 null"),
    (b'{"Items": [{"Type": "Photo"}]}', "只有 Type"),
    (b"<html>login</html>", "HTML"),
    (b'{"Items": [{"Path": "/media/tv/x/S01E01.mkv"}]}', "正常"),
]


def main():
    print("\n[1] jf_ghost_scan：14 种形状都不抛，且返回 dict")
    bad = []
    for body, name in BODIES:
        use(body)
        try:
            r = O.jf_ghost_scan()
            if not isinstance(r, dict):
                bad.append((name, "返回不是 dict"))
        except Exception as exc:                              # noqa: BLE001
            bad.append((name, repr(exc)))
    check(not bad, "[1] %d 种都不抛" % len(BODIES), bad[:3])

    print("\n[2] 形状不对时要说「读不到」，不许当成「没有幽灵条目」")
    for body, name in ((b"[]", "数组"), (b"null", "null"), (b'"x"', "裸字符串")):
        use(body)
        r = O.jf_ghost_scan()
        check(r.get("ok") is False and r.get("error"),
              "[2] %s → ok=False + error（%r）" % (name, r.get("error")), r.get("ok"))

    print("\n[3] 正常形状照旧能挑出幽灵条目")
    use(b'{"Items": [{"Path": "/media/tv/x/S01E01.mkv", "Id": "a"}]}')
    r = O.jf_ghost_scan()
    check(r.get("ok") is True, "[3] ok=True（%r）" % (r.get("error"),))

    print("\n[4] 网络异常也走「读不到」这条路")
    for exc in (urllib.error.URLError("dial"), TimeoutError("t"), OSError("io")):
        use(exc)
        r = O.jf_ghost_scan()
        check(r.get("ok") is False and r.get("error"),
              "[4] %s → ok=False + error" % type(exc).__name__)

    print("\n[5] 其它 JF 出口在 10 种怪 body 下都不抛")
    errs = []
    for body, name in BODIES[:10]:
        use(body)
        for fn in (O.jf_items, O.jf_ghost_preview, O.notify_jellyfin):
            try:
                fn()
            except Exception as exc:                          # noqa: BLE001
                errs.append((fn.__name__, name, repr(exc)[:60]))
    check(not errs, "[5] 三个出口 × 10 种 body 不抛", errs[:2])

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
