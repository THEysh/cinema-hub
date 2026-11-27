# -*- coding: utf-8 -*-
"""成人子库名字：配置里写的干净名字要对上盘上那个带不可见字符的目录（2026-11-25）。

现场：用户把 media/adult/里番 整个删了，机器上实际只剩
  movies / OnlyFans / ShortVideo<U+200B>
而 ADULT_DEFAULT_SUB 与 ADULT_POSTER_SUBLIB 的默认值都还是「里番」。于是
  ① 封面线程一直空转（子库目录不在）；
  ② 下一次成人入库会 os.path.join 出 media/adult/里番，把它**重新建出来**；
  ③ 如果照抄盘上的名字去配置（ShortVideo 后面那个零宽空格），则没人能维护它 ——
     改一个字符就得重配，改错了就是「看着一样、其实不是同一个目录」的第二份。

所以：配置只写人打得出来的名字，代码按归一化名字（去不可见字符 + 忽略大小写）
去盘上找唯一匹配，找到就用真实名字；找不到或有歧义就照配置拼（行为与以前一致）。
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_sub_")
os.environ.setdefault("STATE_DIR", os.path.join(TMP, "state"))
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import adult_poster      # noqa: E402
import organizer         # noqa: E402

PASSED, FAILED = [], []
ZW = "\u200b"            # 零宽空格：盘上目录名里真的存在


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ok " if cond else "  XX ") + msg
          + (("  -> " + str(extra)) if extra and not cond else ""))


def mkroot(name="adult", dirs=()):
    root = os.path.join(TMP, name)
    os.makedirs(root, exist_ok=True)
    for d in dirs:
        os.makedirs(os.path.join(root, d), exist_ok=True)
    return root


def main():
    print("[1] bare_name：不可见字符、首尾空白、大小写都不算数")
    check(organizer.bare_name("ShortVideo" + ZW) == "shortvideo", "去零宽空格 + 忽略大小写",
          organizer.bare_name("ShortVideo" + ZW))
    check(organizer.bare_name("  Movies ") == "movies", "去首尾空白")
    check(organizer.bare_name("里番") == "里番", "中文照旧")
    check(organizer.bare_name("") == "" and organizer.bare_name(None) == "",
          "空值不抛")
    check(organizer.bare_name("Only\u00a0Fans") == "onlyfans", "不换行空格也去掉")
    check(adult_poster.bare_name("ShortVideo" + ZW) == "shortvideo",
          "两个模块口径一致（adult_poster）", adult_poster.bare_name("ShortVideo" + ZW))

    print("[2] adult_sub_dir：盘上有带零宽空格的目录，配置写干净名字")
    root = mkroot("adult1", ["movies", "OnlyFans", "ShortVideo" + ZW])
    got = organizer.adult_sub_dir(root, "ShortVideo")
    check(got == "ShortVideo" + ZW, "返回的是盘上真实名字（否则会造第二份目录）", got)
    check(os.path.isdir(os.path.join(root, got)), "拼出来的路径真的存在", got)
    check(organizer.adult_sub_dir(root, "OnlyFans") == "OnlyFans", "精确匹配照旧")
    check(organizer.adult_sub_dir(root, "新子库") == "新子库", "盘上没有就照配置拼（不改旧行为）")
    check(organizer.adult_sub_dir(root, "") == "", "空配置 = 不加层级")
    check(organizer.adult_sub_dir(root, "里番") == "里番", "里番不在盘上就不硬造匹配")

    print("[3] 歧义：两个只差不可见字符的目录 → 不猜，照配置拼")
    root2 = mkroot("adult2", ["ShortVideo", "ShortVideo" + ZW])
    check(organizer.adult_sub_dir(root2, "ShortVideo") == "ShortVideo",
          "匹配到两个时保持原样（宁可照配置，也不随机挑一个）",
          organizer.adult_sub_dir(root2, "ShortVideo"))

    print("[4] 根不在 / 读不到：不许抛异常，也不许改返回值语义")
    missing = os.path.join(TMP, "no-such-root")
    check(organizer.adult_sub_dir(missing, "ShortVideo") == "ShortVideo",
          "根不存在 → 照配置拼（由入库流程自己报错）")
    check(organizer.adult_sub_dir(root, None) == organizer.adult_sub_dir(
        root, organizer.ADULT_DEFAULT_SUB), "want 省略时用 ADULT_DEFAULT_SUB")

    print("[5] adult_poster.sublib_dir：同一条口径，且 collections() 真的扫到合集")
    adult_poster.ADULT_ROOT = Path(root)
    adult_poster.SUBLIB = "ShortVideo"
    sub = adult_poster.sublib_dir()
    check(sub.name == "ShortVideo" + ZW, "解析到真实目录名", str(sub))
    os.makedirs(os.path.join(sub, "2026年07月合集"), exist_ok=True)
    os.makedirs(os.path.join(sub, ".hidden"), exist_ok=True)
    cols = adult_poster.collections()
    check([c.name for c in cols] == ["2026年07月合集"],
          "collections() 用解析后的目录，且跳过隐藏目录", [c.name for c in cols])
    adult_poster.SUBLIB = "里番"
    check(adult_poster.collections() == [], "配置里番但盘上没有 → 空列表（不抛）")
    adult_poster.SUBLIB = ""
    check(adult_poster.sublib_dir() == adult_poster.ADULT_ROOT,
          "空配置 = 直接把成人库根当子库", str(adult_poster.sublib_dir()))

    print("[6] 静态：入库那处必须走 adult_sub_dir，不能再直接 join 配置值")
    src = open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
    line = [x for x in src.splitlines()
            if "ADULT_DEFAULT_SUB" in x and "os.path.join" in x]
    check(not line, "没有 os.path.join(dest_root, ADULT_DEFAULT_SUB) 这种直拼", line)
    check("dest_root = os.path.join(dest_root, adult_sub_dir(dest_root))" in src,
          "入库落点用 adult_sub_dir(dest_root)")
    psrc = open(os.path.join(TOOLS, "adult_poster.py"), encoding="utf-8").read()
    check("root = sublib_dir()" in psrc and "sublib = sublib_dir()" in psrc,
          "adult_poster 两处都用解析后的目录")
    check("ADULT_ROOT / SUBLIB" not in psrc, "没有残留的直拼写法")

    print("\n" + ("全部通过（通过 %d，失败 0）" % len(PASSED) if not FAILED
                  else "失败 %d 项（通过 %d）" % (len(FAILED), len(PASSED))))
    for m in FAILED:
        print("   XX " + m)
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if not FAILED else 1


sys.exit(main())
