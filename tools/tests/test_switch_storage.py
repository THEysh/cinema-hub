#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""换盘切换（D1_ROOT）预检与回滚。

背景：H: 盘目录索引坏了（NTFS 1392），用户要求「存储做到 I 盘」。但把 /data
指向一块**缺数据的空盘**是危险动作 —— qB 里几百个种子的 save_path 都写在
/data/downloads 下，一切过去 qB 就认为数据全丢、做种中断（PT 站可能吃 H&R）。
所以切换必须过一整套硬条件，而且默认可回滚。

本测试钉住：
  [1] .env 行改写：替换/追加/保留注释与其它行/支持 export 前缀
  [2] 读 .env 的值（含引号）
  [3] 预检正常时 ok=True；源盘读不出来 → ok=False 且提示「先修盘，别切」
  [4] 目标盘缺 .finder → 不给切（否则切过去服务拿空状态重建 = 丢掉全部入库记录）
  [5] 目标盘文件不全 → 不给切
  [6] apply 默认 dry-run 不动文件；apply --yes 会先备份再改；rollback 能还原
  [7] 预检不过时 main("apply --yes") 直接拒绝（返回 3，且 .env 一个字节没变）

跑法：python tools/tests/test_switch_storage.py
"""

import builtins
import io
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import switch_storage as S       # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def mkfile(path, data=b"x" * 1024):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def mk_tree(root, parts=(".finder", "downloads"), n=2, state=True):
    """造一棵「已经搬好」的树。state=True 时还写一份能解析的 organized.json

    （预检要求目标盘上有**真状态**，只判 .finder 目录存在不算 —— 空目录也会通过，
      那就丢掉了「目标盘上确实有那份 5330 条记录」这个检查的意义。）
    """
    os.makedirs(root, exist_ok=True)
    for p in parts:
        for i in range(n):
            mkfile(os.path.join(root, p, "sub", "f%d.bin" % i))
    if state and ".finder" in parts:
        with io.open(os.path.join(root, ".finder", "organized.json"),
                     "w", encoding="utf-8") as fh:
            fh.write('{"organized": {"条目录入": {"files": []}}}')
    return root


def mk_env(dirpath, text):
    p = os.path.join(dirpath, ".env")
    with io.open(p, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return p


class Broken:
    """让 os.scandir 对某棵子树抛 1392（模拟坏盘：stat 能过、列目录不行）。"""

    def __init__(self, prefix):
        self.prefix = os.path.abspath(prefix)
        self.real = os.scandir

    def __enter__(self):
        real = self.real
        prefix = self.prefix

        def fake(path=".", *a, **kw):
            try:
                ap = os.path.abspath(str(path))
            except Exception:        # noqa: BLE001
                ap = ""
            if ap == prefix or ap.startswith(prefix + os.sep):
                raise OSError(22, "[WinError 1392] 文件或目录损坏且无法读取。")
            return real(path, *a, **kw)

        os.scandir = fake
        return self

    def __exit__(self, *exc):
        os.scandir = self.real
        return False


def main():
    print("[1] .env 行改写")
    t = "# 注释\nD1_ROOT=H:/lib\nOTHER=1\n"
    new, found = S.set_env_line(t, "D1_ROOT", "I:/lib")
    check(found is True, "找到已有的键")
    check("D1_ROOT=I:/lib" in new, "值被替换", new)
    check("OTHER=1" in new and "# 注释" in new, "其它行与注释保留")
    check("D1_ROOT=H:/lib" not in new, "旧值不残留")
    new2, found2 = S.set_env_line("A=1\n", "D1_ROOT", "I:/lib")
    check(found2 is False, "键不存在时返回 found=False")
    check("D1_ROOT=I:/lib" in new2, "键不存在时追加到末尾", new2)
    new3, _ = S.set_env_line("export D1_ROOT=/data\n", "D1_ROOT", "I:/lib")
    check(new3.strip() == "D1_ROOT=I:/lib", "`export` 前缀也能改写", new3)

    print("[2] 读 .env 的值")
    check(S.get_env_value('D1_ROOT="I:/lib"\n', "D1_ROOT") == "I:/lib", "去掉引号")
    check(S.get_env_value("X=1\n", "D1_ROOT") == "", "没有这个键 → 空串")

    print("[3] 预检：正常的一对盘 → ok")
    tmp = tempfile.mkdtemp(prefix="sw_")
    src = mk_tree(os.path.join(tmp, "src"))
    dst = mk_tree(os.path.join(tmp, "dst"))
    envp = mk_env(tmp, "D1_ROOT=%s\n" % src)
    res = S.preflight(src, dst, env_path=envp)
    check(res["ok"] is True, "源可读 + 目标有 .finder + 文件齐 + .env 有键 → 可切换",
          S.summary(res))
    names = [c["name"] for c in res["checks"]]
    check(len(names) == 5, "五条硬条件都在", names)

    print("[4] 源盘读不出来 → 坚决不给切")
    tmp = tempfile.mkdtemp(prefix="sw2_")
    src = mk_tree(os.path.join(tmp, "src"))
    dst = mk_tree(os.path.join(tmp, "dst"))
    envp = mk_env(tmp, "D1_ROOT=%s\n" % src)
    with Broken(src):
        res = S.preflight(src, dst, env_path=envp)
    check(res["ok"] is False, "读不出来 → 不能切换")
    line = S.summary(res)
    check("先修盘" in line or "修盘" in line, "结论里让人先修盘", line)
    check("H&R" in line, "并解释后果（qB 认为数据丢失 / PT 站 H&R）", line)

    print("[5] 目标盘缺 .finder → 不给切（否则等于丢状态）")
    tmp = tempfile.mkdtemp(prefix="sw3_")
    src = mk_tree(os.path.join(tmp, "src"))
    dst = os.path.join(tmp, "dst")
    os.makedirs(os.path.join(dst, "downloads"), exist_ok=True)
    for i in range(2):
        mkfile(os.path.join(dst, "downloads", "sub", "f%d.bin" % i))
    envp = mk_env(tmp, "D1_ROOT=%s\n" % src)
    res = S.preflight(src, dst, env_path=envp)
    check(res["ok"] is False, "缺 .finder → 不能切换")
    check(any(c["name"].startswith("目标盘已就位") and not c["ok"]
              for c in res["checks"]), "就是那一条没过", [c["name"] for c in res["checks"]])

    print("[6] 目标盘文件不全 → 不给切")
    tmp = tempfile.mkdtemp(prefix="sw4_")
    src = mk_tree(os.path.join(tmp, "src"))
    dst = mk_tree(os.path.join(tmp, "dst"))
    os.remove(os.path.join(dst, "downloads", "sub", "f1.bin"))
    envp = mk_env(tmp, "D1_ROOT=%s\n" % src)
    res = S.preflight(src, dst, env_path=envp)
    check(res["ok"] is False, "缺文件 → 不能切换")
    check(any(c["name"].startswith("目标盘上的文件齐了") and not c["ok"]
              for c in res["checks"]), "就是「文件齐了」那条没过")

    print("[7] apply 默认不动文件；--yes 先备份再改；rollback 能还原")
    tmp = tempfile.mkdtemp(prefix="sw5_")
    envp = mk_env(tmp, "# 头部\nD1_ROOT=H:/lib\nSECRET=keepme\n")
    before = io.open(envp, encoding="utf-8").read()
    ok, info = S.apply_env(envp, "I:/lib", dry_run=True)
    check(ok is True and io.open(envp, encoding="utf-8").read() == before,
          "dry-run 不动 .env", info)
    ok, info = S.apply_env(envp, "I:/lib", dry_run=False)
    check(ok is True and os.path.isfile(info.split("（")[0]), "改前先备份", info)
    after = io.open(envp, encoding="utf-8").read()
    check("D1_ROOT=I:/lib" in after, "真的改成了 I:/lib", after)
    check("SECRET=keepme" in after, "★ .env 其它内容（密钥）不动", after)
    ok, info = S.rollback(envp)
    check(ok is True, "能回滚", info)
    check(io.open(envp, encoding="utf-8").read() == before, "回滚后与原来一字不差")

    print("[8] 预检不过时 apply --yes 直接拒绝，且 .env 一个字节没变")
    tmp = tempfile.mkdtemp(prefix="sw6_")
    src = mk_tree(os.path.join(tmp, "src"))
    dst = mk_tree(os.path.join(tmp, "dst"))
    envp = mk_env(tmp, "D1_ROOT=%s\n" % src)
    before = io.open(envp, encoding="utf-8").read()
    real_here = S.HERE
    S.HERE = tmp                     # 让 main() 用这个临时目录里的 .env
    try:
        with Broken(src):
            rc = S.main(["apply", "--yes", src, dst])
        check(rc == 3, "预检不过 → 返回 3", rc)
        check(io.open(envp, encoding="utf-8").read() == before,
              "★ .env 没被改（拒绝切换是硬拒绝）")
        rc2 = S.main(["check", src, dst])
        check(rc2 == 3, "check 子命令在坏盘上也返回 3", rc2)
    finally:
        S.HERE = real_here

    print()
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for m in FAILED:
            print("  - " + m)
        return 1
    print("OK %d 项全部通过" % len(PASSED))
    return 0


if __name__ == "__main__":
    sys.exit(main())
