# -*- coding: utf-8 -*-
"""第 57 轮回归：「还要多久」只有一种说法。

`fmtEta`（搜索结果里的 ETA）与 `brWait`（刷流等待）原来各写一份：
  · 3599 秒 → 一个「60 分钟」一个「1 小时 0 分」；
  · 0 秒 → 一个空串一个「0 秒」。
现在都走 `fmtDur()`，`opt.zero` 决定零值显示什么。

做法：把 index.html 里的这三个函数抠出来，用 node 跑一张数值矩阵，比对结果。
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
SRC = os.path.join(TOOLS, "index.html")

JS = r"""
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8');
function grab(name) {
  const i = html.indexOf('function ' + name + '(');
  if (i < 0) throw new Error('missing ' + name);
  let j = html.indexOf('{', i), depth = 0, k = j;
  for (; k < html.length; k++) {
    if (html[k] === '{') depth++;
    else if (html[k] === '}') { depth--; if (!depth) break; }
  }
  if (depth) throw new Error('unbalanced ' + name);
  return html.slice(i, k + 1);
}
const src = ['fmtDur', 'fmtEta', 'brWait'].map(grab).join('\n');
eval(src);
const vals = [null, 0, -5, NaN, 'abc', 1, 59, 60, 90, 3599, 3600, 3660, 7200, 86399, 8640000];
const out = vals.map(v => ({
  v: (typeof v === 'number' && !isFinite(v)) ? String(v) : v,
  eta: fmtEta(v),
  wait: brWait(v),
  dur: fmtDur(v),
}));
console.log(JSON.stringify(out));
"""

_OK = [0, 0]


def check(cond, msg):
    if cond:
        _OK[0] += 1
        print("✓ %s" % msg)
    else:
        _OK[1] += 1
        print("✗ %s" % msg)


def main():
    node = shutil.which("node")
    if not node:
        print("skip（没有 node）")
        return 0
    tmp = tempfile.mkdtemp(prefix="mpj_fmt_")
    js = os.path.join(tmp, "probe.js")
    io.open(js, "w", encoding="utf-8").write(JS)
    r = subprocess.run([node, js, SRC], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        check(False, "node 跑不动：%s" % (r.stderr or "")[-300:])
        return 1
    rows = json.loads(r.stdout.strip().splitlines()[-1])
    by = {}
    for row in rows:
        by[str(row["v"])] = row

    check(by["3599"]["eta"] == by["3599"]["wait"] == "1 小时",
          "3599 秒两边一致且是「1 小时」（%r / %r）" % (by["3599"]["eta"], by["3599"]["wait"]))
    check(by["0"]["eta"] == "", "0 秒：行内空串（不占位）")
    check(by["0"]["wait"] == "0 秒", "0 秒：刷流那处写「0 秒」")
    nul = by.get("None") or {}
    check(nul.get("eta") == "" and nul.get("wait") == "0 秒", "null 与 0 同策略（%r）" % (nul,))
    check(by["NaN"]["eta"] == "", "NaN 不显示 eta")
    check(by["abc"]["wait"] == "0 秒", "非数字按 0 处理")
    check(by["90"]["eta"] == "2 分钟", "90 秒 → 2 分钟（%r）" % by["90"]["eta"])
    check(by["3600"]["eta"] == "1 小时", "3600 秒 → 1 小时（%r）" % by["3600"]["eta"])
    check(by["3660"]["eta"] == "1 小时 1 分", "3660 秒 → 1 小时 1 分（%r）" % by["3660"]["eta"])
    check(by["59"]["eta"] == "59 秒", "59 秒 → 59 秒")
    check(by["8640000"]["eta"] == "", "超过 100 天不显示 eta")
    check(by["8640000"]["wait"] != "", "但刷流那边照样说（%r）" % by["8640000"]["wait"])

    # 静态：不许再出现第二份「小时/分钟」拼装
    html = io.open(SRC, encoding="utf-8").read()
    check(html.count("function fmtDur(") == 1, "只剩一个 fmtDur")
    check("function brWait(sec) {\n  return fmtDur(" in html, "brWait 委托给 fmtDur")
    check(html.count("' 小时 '") <= 1, "「小时」只在 fmtDur 里拼（%d）" % html.count("' 小时 '"))

    print("ok=%d fail=%d" % (_OK[0], _OK[1]))
    return 1 if _OK[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
