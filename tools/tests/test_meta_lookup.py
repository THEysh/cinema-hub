"""_lookup_meta 的前后缀兜底匹配回归测试（纯内存，不碰磁盘 / 网络）。

跑法：  python tools/tests/test_meta_lookup.py

背景：用户在详情卡确认过一次片名后，元数据按「归一化条目名」存进
pending_meta.json，入库时按名字去认领。但种子名后面常带发布组/画质/语言
尾巴，所以有一层前后缀兜底匹配。

旧实现的兜底是裸 `startswith`，于是 `onepiece1999` 会命中**所有**以它开头
的条目 —— 实测生产 13 条 key 里有 3 条这样的互撞，「海贼王」的元数据会被
塞给任意一集，海报片名全串。

新规则：多出来的那一段必须像「发布尾巴」（含 1080p/1080p/webrip/x265/简繁
之类标志词，或纯年份数字），否则宁可不命中 —— 退回原名，片子照样入库、
Jellyfin 照样能看，只是少一张海报。误判方向刻意偏向「不命中」。

本文件里的 13 条 key 是从生产 pending_meta.json 原样抄下来的。
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import organizer as o                                          # noqa: E402

FAILED = []

# 生产现场的真实 key（归一化后的形态），值只留 title 便于断言是谁
PROD = {
    "fspdnarecordofamortalsjourneytoimmortality1831080p凡人修仙传":
        {"title": "A Record of a Mortal’s Journey", "episode": 183},
    "fspdnarecordofamortalsjourneytoimmortality1841080p凡人修仙传":
        {"title": "A Record of a Mortal’s Journey", "episode": 184},
    "fspdnarecordofamortalsjourneytoimmortality1791080p凡人修仙传":
        {"title": "凡人修仙传", "episode": 179},
    "fspdnarecordofamortalsjourneytoimmortality1901080p凡人修仙传":
        {"title": "凡人修仙传", "episode": 190},
    "onepiece19992024s01s22e0001e11221080pwebripx264aac20opfansmaplesnow":
        {"title": "海贼王"},
    "onepiece1999": {"title": "One Piece 1999-2024 S01", "season": 22},
    "bladesoftheguardianswindrisesinthedesert20261080pblurayx26510bitatmostruehd71wiki":
        {"title": "镖人：风起大漠"},
    "demonslayerkimetsunoyaibainfinitycastle20251080pwebdlh264dualyg":
        {"title": "鬼灭之刃：无限城篇"},
    "changan2023imax2160pwebdlhevc10bithdr10dts515audiosqhstudio":
        {"title": "长安三万里"},
    "duneparttwo20242160puhdblurayx26510bitdovi2audiotruehdatmos71muhdfrds":
        {"title": "沙丘2"},
    "dune2021bluray1080px26510bitddp71mnhdfrds": {"title": "沙丘"},
    "onepiece1999s22e11561080pwebdlh264aacskymoonraws":
        {"title": "One Piece", "season": 22, "episode": 1156},
    "onepiece1999s23e11562160pwebdlh26510bithdrvividddp202audiosqhstudio":
        {"title": "One Piece", "season": 23, "episode": 1156},
}


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILED.append(msg)


def lookup(name, table=None):
    o._pending_meta = dict(table if table is not None else PROD)
    return o._lookup_meta(name)


def main():
    print("[1] 完全相等必须优先（不受兜底影响）")
    meta, key = lookup("onepiece1999s23e11562160pwebdlh26510bithdrvividddp202audiosqhstudio")
    check(key == "onepiece1999s23e11562160pwebdlh26510bithdrvividddp202audiosqhstudio",
          "S23E1156 的完整名命中它自己那条（不是 onepiece1999）")
    check(meta.get("season") == 23, "拿到的是 S23 那条的元数据")

    print("[2] 近似的长名之间不许互相认领（旧代码最容易错这里）")
    meta, key = lookup("fspdnarecordofamortalsjourneytoimmortality1851080p凡人修仙传")
    check(meta is None,
          "第 185 集（没确认过）不会认领 183/184/179/190 中任意一条")
    meta, key = lookup("fspdnarecordofamortalsjourneytoimmortality1841080p凡人修仙传")
    check(key.endswith("1841080p凡人修仙传"), "第 184 集仍然命中它自己")

    print("[3] 新一集（从未确认过）靠后缀兜底认领同剧的短 key —— 这是期望行为")
    meta, key = lookup("onepiece1999s24e11571080pwebdlh264aacgrp")
    check(key == "onepiece1999", "新集命中短 key onepiece1999")
    check(meta.get("title") == "One Piece 1999-2024 S01", "拿到的确实是海贼王那条")

    print("[4] 短名进、长 key 出：取「多出来最少」的那个，别跑到另一部片")
    meta, key = lookup("dune")
    check(key == "dune2021bluray1080px26510bitddp71mnhdfrds",
          "dune → 沙丘 2021（不是沙丘 2）")
    check(meta.get("title") == "沙丘", "标题是「沙丘」")

    print("[5] 多出来的那段不像发布尾巴 → 宁可不命中")
    table = {"沙丘": {"title": "沙丘"}}
    meta, _ = lookup("沙丘2", table)
    check(meta is None, "「沙丘2」不会认领「沙丘」（多出来的『2』不是发布尾巴）")
    table = {"xiaoshuo": {"title": "小说"}}
    meta, _ = lookup("xiaoshuofanwai", table)
    check(meta is None, "「小说番外」不会认领「小说」")
    meta, _ = lookup("xiaoshuo1080p", table)
    check(meta is not None, "「小说1080p」会认领「小说」（含画质标志词）")

    print("[6] 年份算合法尾巴，纯随机字母不算")
    table = {"onepiece": {"title": "海贼王"}}
    meta, _ = lookup("onepiece1999", table)
    check(meta is not None, "onepiece1999 认领 onepiece（4 位纯数字=年份）")
    meta, _ = lookup("onepieceabc", table)
    check(meta is None, "onepieceabc 不认领（随机尾巴）")

    print("[7] 太短的 key 不参与兜底（防止 3 个字符到处误撞）")
    table = {"abc": {"title": "x"}}
    meta, _ = lookup("abcdef1080p", table)
    check(meta is None, "3 字符的 key 不参与兜底匹配")

    print("\n%s" % ("全部通过" if not FAILED else "失败 %d 项：%s"
                    % (len(FAILED), FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    # 导入侧有后台 daemon 线程（TMDB hosts 刷新等），直接 sys.exit 会在解释器
    # finalize 阶段和它抢 stdout 锁而 abort（见 test_state_backup.py 的说明）。
    _rc = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(_rc)
