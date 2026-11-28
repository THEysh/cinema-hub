#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""护栏测试：几条「改一处忘另一处」就会静默出错的约束。

这些不是功能测试，是防止未来（包括我自己）踩已经踩过的坑：

1. `_EP_PATTERNS` 在 organizer.py 和 server.py 各有一份，**顺序也必须一致**，
   否则面板显示的集号和真正入库的集号对不上。
2. 宿主机脚本不许再写死端口/密钥 —— 端口已随机化，密钥已挪进 .env。
3. 仓库里不能出现那些「已经进过 git 历史」的旧凭据字面量。
4. `.env` 与 `docker-compose.yml` 的变量必须对得上；数字型配置必须真能转数字
   （少一个键 compose 只 warn 一声，然后传空字符串进去；数字写错则在 import
   阶段抛 ValueError，服务直接起不来）。

跑法：``python tools/tests/test_consistency.py``（不需要容器）
"""

import ast
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
ROOT = os.path.dirname(TOOLS)

# 历史曾出现过的私有凭据指纹（用 SHA-256 存，不在仓库留明文）。
LEAKED_SHA256 = {
    "28dfba447f5d24c94b4bb16f51b7f4570d75e56f5b9e8655fc7b5a14969738ea": "Jellyfin API Key",
    "7007c86694127e7f483b053632e0b67d1b647d1765f1b2416f1863db074d7c1b": "Prowlarr API Key",
}

ok = fail = 0


def check(cond, msg, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print("  ✓ %s" % msg)
    else:
        fail += 1
        print("  ✗ %s%s" % (msg, ("\n      " + detail) if detail else ""))


def ep_patterns(path):
    """用 AST 取模块级 _EP_PATTERNS 里的 [(正则字符串, kind), ...]。"""
    tree = ast.parse(open(path, encoding="utf-8").read())
    node = [n.value for n in tree.body
            if isinstance(n, ast.Assign)
            and any(getattr(t, "id", "") == "_EP_PATTERNS" for t in n.targets)]
    if not node:
        return None
    out = []
    for elt in node[0].elts:
        pat = elt.elts[0]
        pat = pat.args[0].value if isinstance(pat, ast.Call) else pat.value
        out.append((pat, ast.literal_eval(elt.elts[1])))
    return out


def env_pairs():
    """(文件路径) → {键: 值}。忽略注释和空行，不展开 ${}。"""
    out = {}
    for name in (".env", ".env.example"):
        p = os.path.join(ROOT, name)
        if not os.path.isfile(p):
            continue
        got = {}
        for ln in open(p, encoding="utf-8", errors="ignore"):
            ln = ln.strip()
            if not ln or ln.startswith("#") or "=" not in ln:
                continue
            k, v = ln.split("=", 1)
            got[k.strip()] = v.strip().strip('"').strip("'")
        out[name] = got
    return out


def main():
    print("[1] 两份 _EP_PATTERNS 必须逐条一致（顺序也算）")
    a = ep_patterns(os.path.join(TOOLS, "organizer.py"))
    b = ep_patterns(os.path.join(TOOLS, "server.py"))
    check(a and b, "两份表都找到了")
    if a and b:
        check(a == b, "正则与 kind 序列完全一致",
              "organizer=%s\n      server=%s" % ([k for _, k in a], [k for _, k in b]))
        # 红线：server 那份曾经按索引引用，现在禁止再用索引（注释里提旧写法不算）
        srv = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
        code = [ln for ln in srv.split("\n")
                if "_EP_PATTERNS[" in ln and not ln.strip().startswith("#")]
        check(not code, "server.py 不再按索引引用 _EP_PATTERNS（增删条目才安全）",
              "\n      ".join(code[:3]))

    print("[2] 宿主机端口不许写死（只能走 envport）")
    host_scripts = ["preheat.py", "hls_bench.py", "subtitle_fetch.py"]
    for n in host_scripts:
        p = os.path.join(TOOLS, n)
        if not os.path.isfile(p):
            continue
        s = open(p, encoding="utf-8").read()
        static = [ln for ln in s.split("\n")
                  if re.search(r"127\.0\.0\.1:(9696|8096|8080|8191|8900|8899)\b", ln)
                  and not ln.strip().startswith("#")
                  and "noqa: port-default" not in ln]
        check(not static, "%s 没有写死的宿主机端口" % n, "\n      ".join(static[:3]))

    print("[3] 旧凭据字面量不能再出现（docs / 代码都算）")
    hits = []
    me = os.path.abspath(__file__)
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames
                       if d not in (".git", "__pycache__", "node_modules",
                                    ".workbuddy", "data", "qbittorrent",
                                    "jellyfin", "prowlarr")]
        for fn in filenames:
            if not fn.endswith((".py", ".md", ".yml", ".yaml", ".ps1", ".sh",
                                ".json", ".example")):
                continue
            p = os.path.join(dirpath, fn)
            if os.path.abspath(p) == me:      # 本文件自己就是黑名单
                continue
            try:
                s = open(p, encoding="utf-8", errors="ignore").read()
            except OSError:
                continue
            import hashlib as _hl
            for tok in re.findall(r"\b[0-9a-f]{32}\b", s):
                dig = _hl.sha256(tok.encode("utf-8")).hexdigest()
                if dig in LEAKED_SHA256:
                    hits.append("%s: %s" % (os.path.relpath(p, ROOT), LEAKED_SHA256[dig]))
    check(not hits, "仓库里没有历史凭据字面量", "\n      ".join(hits[:6]))

    print("[4] .env 必须被 gitignore，compose 不许直接把凭据写进去")
    gi = open(os.path.join(ROOT, ".gitignore"), encoding="utf-8").read()
    check(re.search(r"(?m)^\.env$", gi) is not None, ".gitignore 里排除了 .env")
    comp = open(os.path.join(ROOT, "docker-compose.yml"), encoding="utf-8").read()
    inline = [ln.strip() for ln in comp.split("\n")
              if re.search(r"-\s*(QB_PASS|JELLYFIN_API_KEY|TMDB_API_KEY|"
                           r"PROWLARR_API_KEY)=[^$]", ln)]
    check(not inline, "compose 里没有明文凭据（必须是 ${VAR}）",
          "\n      ".join(inline[:4]))

    print("[5] 每个容器都要有内存上限与日志轮转")
    # 只数 services: 段里的服务名（volumes:/networks: 段里的键长得一样）
    body = comp.split("\nservices:\n", 1)[1].split("\nvolumes:", 1)[0]
    svc = re.findall(r"(?m)^  ([A-Za-z0-9_-]+):\s*$", body)
    check(len(svc) >= 6, "识别到 %d 个服务：%s" % (len(svc), " ".join(svc)))
    check(body.count("mem_limit:") >= len(svc),
          "mem_limit 数量 (%d) >= 服务数 (%d)"
          % (body.count("mem_limit:"), len(svc)))
    check(body.count("max-size:") >= len(svc),
          "日志轮转数量 (%d) >= 服务数 (%d)"
          % (body.count("max-size:"), len(svc)))

    print("[6] .env 里的数字型配置必须真的能转成数字")
    # 代码里 int(os.environ.get("X", ...)) / float(...) 的每一项，.env 里若填了
    # 就必须是合法数字 —— 否则 ValueError 在模块 import 阶段抛出，整个 finder
    # 起不来，而报错只有一行 traceback（写成 "2m" 这种「看着像时间」的格式最容易中）。
    pairs = env_pairs()
    used = {}
    for fn in sorted(os.listdir(TOOLS)):
        if not fn.endswith(".py"):
            continue
        s = open(os.path.join(TOOLS, fn), encoding="utf-8", errors="ignore").read()
        for cast, key in re.findall(
                r"\b(int|float)\(\s*os\.environ\.get\(\s*[\"']([A-Z0-9_]+)[\"']", s):
            used.setdefault(key, set()).add(cast)
    env = pairs.get(".env") or {}
    bad = []
    for key, casts in sorted(used.items()):
        if key not in env or env[key] == "":
            continue
        for cast in casts:
            try:
                (int if cast == "int" else float)(env[key])
            except ValueError:
                bad.append("%s=%r 被 %s() 解析" % (key, env[key], cast))
    check(bool(used), "从代码里识别到 %d 个数字型配置项" % len(used))
    check(not bad, ".env 的数值配置都能解析", "\n      ".join(bad[:6]))

    print("[7] compose 引用的变量必须在 .env / .env.example 里都有定义")
    # 少一个键 compose 只会 warn 然后传空字符串进去 —— qB 拿空密码登录失败、
    # Jellyfin 拿空 Key 全部 401，表现是「页面能开但什么都查不到」，很难查。
    want = set(re.findall(r"\$\{([A-Z0-9_]+)", comp))
    miss = []
    for name, got in sorted(pairs.items()):
        lack = sorted(want - set(got))
        if lack:
            miss.append("%s 缺 %s" % (name, " ".join(lack)))
    check(bool(want), "compose 引用了 %d 个变量" % len(want))
    check(not miss, ".env 与 .env.example 都定义了全部变量", "\n      ".join(miss))

    print("[8] compose 里不许出现写死的宿主路径（宿主侧一律来自 .env）")
    # ★ 2026-11-09 改造后 D1_ROOT / D2_ROOT 是唯一真相，compose 只引用 ${...}。
    #   任何人再把 "- H:/lib:/data" 写回来，「换机器只改 .env」立刻失效，而且
    #   症状是**挂载到空目录**：容器正常起、页面正常开、库是空的 —— 最难查。
    #   ${VAR:?提示} 里的 "D1_ROOT=H:/lib" 属于变量内部，扫描前先剥掉。
    comp_files = sorted(f for f in os.listdir(ROOT)
                        if re.match(r"docker-compose(\.[A-Za-z0-9_-]+)?\.ya?ml$", f)
                        and f != "docker-compose.disks.yml")
    check(len(comp_files) >= 2, "找到 %d 个 compose 层：%s"
          % (len(comp_files), " ".join(comp_files)))
    var_expr = re.compile(r"\$\{[^}]*\}")
    hits = []
    for fn in comp_files:
        with open(os.path.join(ROOT, fn), encoding="utf-8") as fh:
            for i, ln in enumerate(fh.read().splitlines(), 1):
                s = ln.strip()
                if not s or s.startswith("#"):
                    continue
                # 盘符路径必须出现在 token 边界上：前面不能是字母/数字/斜杠，
                # 否则 "config:/config"、"http://x" 这类会被误判成 C:\ 路径。
                if re.search(r"(?<![\w/\\])[A-Za-z]:[\\/]", var_expr.sub("", s)):
                    hits.append("%s:%d %s" % (fn, i, s))
    check(not hits, "所有 compose 层都没有写死的盘符路径", "\n      ".join(hits[:6]))

    env = pairs.get(".env") or {}
    ex = pairs.get(".env.example") or {}
    check(bool(env.get("D1_ROOT")), ".env 里配了 D1_ROOT（%s）" % env.get("D1_ROOT"))
    check(bool(ex.get("D1_ROOT")), ".env.example 里配了 D1_ROOT")
    cf = env.get("COMPOSE_FILE") or ""
    layers = [p.strip() for p in re.split(r"[;:]", cf) if p.strip()]
    check("docker-compose.yml" in layers, "COMPOSE_FILE 至少含基础层")
    # Windows 用 ; 分隔、Linux 用 : —— 两种都认，但列出来的必须真的存在
    missing = [p for p in layers if not os.path.isfile(os.path.join(ROOT, p))]
    check(not missing, "COMPOSE_FILE 里列的层都存在", " ".join(missing))
    if "docker-compose.d2.yml" in layers:
        check(bool(env.get("D2_ROOT")),
              "启用了 d2 层，.env 的 D2_ROOT 不能为空（否则 compose 直接报错）")
        _fd = (env.get("FINDER_DISKS") or "").replace(" ", "")
        check("/data,/data2" in _fd or "/data,/data/d2" in _fd,
              "启用了 d2 层，FINDER_DISKS 必须含 /data2（或旧版 /data/d2）")
    if "docker-compose.mteam.yml" in layers:
        check(bool(env.get("MTEAM_TRACKER_IP1")) and bool(env.get("TRACKER_EDGE_IPS")),
              "启用了 mteam 层，MTEAM_TRACKER_IP1 与 TRACKER_EDGE_IPS 都要配")

    print("\n[9] 宿主机 ps1 脚本：只改 .env、且保持纯 ASCII")
    # 这类脚本以前按行改写 compose（$expect=13 行硬断言）。一旦有人再把"改 compose"
    # 的写法加回来，「一处写死」就会悄悄复活。ASCII 那条是 PS 5.1 的老坑：
    # 无 BOM 的 UTF-8 会被当 ANSI 解析，中文注释产生悬空字节 → "unexpected token }"。
    for name in ("relocate-storage.ps1", "preflight.ps1"):
        p = os.path.join(TOOLS, name)
        check(os.path.isfile(p), "%s 存在" % name)
        if not os.path.isfile(p):
            continue
        s = open(p, encoding="utf-8", errors="replace").read()
        check(not [c for c in s if ord(c) > 127], "%s 是纯 ASCII" % name)
        check("$composePath" not in s, "%s 不再改写 compose 文本" % name)
    p = os.path.join(TOOLS, "relocate-storage.ps1")
    if os.path.isfile(p):
        s = open(p, encoding="utf-8", errors="replace").read()
        check("D1_ROOT" in s and "D2_ROOT" in s, "relocate 改的是 .env 的 D1_ROOT/D2_ROOT")
        check("COMPOSE_FILE" in s, "relocate 会同步 COMPOSE_FILE 的 d2 层")

    print("\n%s（通过 %d，失败 %d）" % ("全部通过" if not fail else "有失败项", ok, fail))
    return 1 if fail else 0


if __name__ == "__main__":
    # 导入侧有后台 daemon 线程（TMDB hosts 刷新等），直接 sys.exit 会在解释器
    # finalize 阶段和它抢 stdout 锁而 abort（见 test_state_backup.py 的说明）。
    _rc = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(_rc)
