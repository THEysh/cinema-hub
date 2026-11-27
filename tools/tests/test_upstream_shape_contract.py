# -*- coding: utf-8 -*-
"""上游（馒头 API / Prowlarr）回「不是我们以为的形状」时的契约。

第十九轮实测两处真缺陷，都在 server.py：
1. `mteam_account()` 假定 `/api/member/profile` 的 data 一定是对象 ——
   列表/字符串/数字全都 AttributeError → `/api/mteam/account` 500，
   刷流页那张「账号总账」卡整块空白。
2. `mteam_account()` 的数字转换写成 `int(float(...))` 且只捕
   `TypeError/ValueError` —— 站方给 `1e400` 时抛的是 **OverflowError**；
   给 `NaN`/`inf` 时能过，但 `json.dumps` 会写出 `NaN` 字面量，
   浏览器的 `JSON.parse` 直接失败（整页脚本断在半路）。
3. `_rows_from()`（Prowlarr 搜索结果）`for r in data or []` + `r.get(...)` ——
   错误对象/字符串/非字符串 title/非字典 categories 全都直穿 `/api/search`。
"""
import json
import os
import sys
import tempfile

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="up19-")
os.environ.update({
    "STATE_DIR": TMP,
    "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "PROWLARR_API_KEY": "k" * 32, "JELLYFIN_URL": "http://127.0.0.1:1",
    "JELLYFIN_API_KEY": "k" * 32, "MTEAM_API_KEY": "k" * 32, "TMDB_API_KEY": "",
})
sys.path.insert(0, TOOLS)

import server as S  # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


JUNK = [None, [], [{"a": 1}], "x", 5, {}, {"data": []}, {"data": None},
        {"memberCount": []}, {"memberCount": "not-json", "memberStatus": 3},
        {"memberCount": {"uploaded": "abc"}}]


def with_mteam(data):
    """把 _mteam_call 换成固定返回值，并清缓存。"""
    S._MT_ACC.update({"ts": 0.0, "data": None})
    orig = S._mteam_call
    S._mteam_call = lambda *a, **k: data
    return orig


def main():
    print("\n[1] mteam_account：馒头回怪形状时不许抛")
    bad = []
    for data in JUNK:
        orig = with_mteam(data)
        try:
            out = S.mteam_account(max_age=0)
            if not isinstance(out, dict):
                bad.append((repr(data)[:24], "返回不是 dict"))
        except Exception as exc:                              # noqa: BLE001
            bad.append((repr(data)[:24], repr(exc)[:60]))
        finally:
            S._mteam_call = orig
    check(not bad, "[1] %d 种形状都不抛" % len(JUNK), bad[:3])

    print("\n[2] 非对象时要说「返回的不是对象」，不许当成正常账号")
    orig = with_mteam([{"uploaded": 1}])
    try:
        out = S.mteam_account(max_age=0)
    finally:
        S._mteam_call = orig
    check("不是对象" in str(out.get("error") or ""), "[2] error 说明形状（%r）" % (out.get("error"),))

    print("\n[3] 数字字段：inf / NaN / 科学计数法溢出都要变有限值")
    orig = with_mteam({"memberCount": {"uploaded": "1e400", "downloaded": -1,
                                       "shareRate": "nan", "bonus": "inf"}})
    try:
        out = S.mteam_account(max_age=0)
    finally:
        S._mteam_call = orig
    vals = [out.get("uploaded"), out.get("downloaded"), out.get("ratio"), out.get("bonus")]
    ok = all(isinstance(v, (int, float)) and v == v and abs(v) != float("inf") for v in vals)
    check(ok, "[3] 四个数字都有限（%r）" % (vals,))

    print("\n[4] 整个响应必须能 json.dumps(allow_nan=False)")
    try:
        json.dumps(out, allow_nan=False)
        ok, err = True, ""
    except Exception as exc:                                  # noqa: BLE001
        ok, err = False, repr(exc)
    check(ok, "[4] 浏览器 JSON.parse 不会挂", err)

    print("\n[5] _rows_from：Prowlarr 搜索结果回怪形状时不许抛")
    rows_junk = [None, {}, [], "x", 5, [1, 2], [{"title": 5}],
                 [{"title": "ok", "categories": [1, 2]}],
                 [{"title": "ok", "categories": "tv"}], {"a": 1},
                 {"results": [{"title": "t", "infoHash": "a" * 40}]},
                 [{"title": "ok", "infoHash": 123, "guid": None}]]
    bad = []
    for data in rows_junk:
        try:
            r = S._rows_from(data)
            if not isinstance(r, list):
                bad.append((repr(data)[:24], "返回不是 list"))
        except Exception as exc:                              # noqa: BLE001
            bad.append((repr(data)[:24], repr(exc)[:60]))
    check(not bad, "[5] %d 种形状都不抛" % len(rows_junk), bad[:3])

    print("\n[6] 正常结果照旧解析（title / 磁力 / 分类）")
    rows = S._rows_from([{"title": "正常种子 1080p", "infoHash": "a" * 40,
                          "categories": [{"name": "TV/HD"}], "size": 1024}])
    check(len(rows) == 1 and rows[0]["title"] == "正常种子 1080p",
          "[6] 正常条目还在（%r）" % ([r.get("title") for r in rows],))
    check(rows and rows[0].get("url", "").startswith("magnet:"),
          "[6] 有 infoHash 就自造磁力（%r）" % ((rows[0].get("url") or "")[:24],))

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
