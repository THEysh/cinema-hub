# -*- coding: utf-8 -*-
"""file_vault（Mode A）核心单元测试：
覆盖同盘移动/改名、13部合集打散到多目录并改名、0空间硬链接重拼锚点、
Mode A 删除1/13（其余12部继续做种）、7天内秒恢复/超期重下、忽略、跨盘移动与离线盘熔断。
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import file_vault as fv
import resource_ledger as rl


class FakeQB:
    def __init__(self):
        self.torrents = {}     # hash -> dict
        self.files = {}        # hash -> list[dict]
        self.calls = []        # (path, data)

    def add_torrent(self, ih, name, save_path, files, state="stalledUP", progress=1.0):
        self.torrents[ih] = {
            "hash": ih,
            "name": name,
            "save_path": save_path,
            "content_path": save_path,
            "state": state,
            "progress": progress,
            "tags": "",
        }
        self.files[ih] = files

    def call(self, path, data=None):
        self.calls.append((path, dict(data or {})))
        if path == "/api/v2/torrents/info":
            return json.dumps(list(self.torrents.values()))
        if path.startswith("/api/v2/torrents/info?hashes="):
            h = path.split("hashes=", 1)[1].strip().lower()
            return json.dumps([self.torrents[h]] if h in self.torrents else [])
        if path.startswith("/api/v2/torrents/files?hash="):
            h = path.split("hash=", 1)[1].strip().lower()
            return json.dumps(self.files.get(h, []))
        if path == "/api/v2/torrents/filePrio":
            h = data["hash"]
            idx = int(data["id"])
            prio = int(data["priority"])
            for f in self.files.get(h, []):
                if int(f["index"]) == idx:
                    f["priority"] = prio
            return ""
        if path == "/api/v2/torrents/setLocation":
            h = data["hashes"]
            if h in self.torrents:
                old_sp = self.torrents[h]["save_path"]
                new_sp = data["location"]
                # 模拟真实 qB setLocation：若目标文件尚不存在，将源文件同卷 rename 到新位置（保留 st_ino）
                for f in self.files.get(h, []):
                    rel = f["name"].replace("\\", "/").lstrip("/")
                    src = os.path.join(old_sp, *rel.split("/"))
                    dst = os.path.join(new_sp, *rel.split("/"))
                    if os.path.isfile(src) and not os.path.exists(dst):
                        os.makedirs(os.path.dirname(dst), exist_ok=True)
                        os.replace(src, dst)
                self.torrents[h]["save_path"] = new_sp
                self.torrents[h]["content_path"] = new_sp
            return ""
        if path.startswith("/api/v2/torrents/trackers?hash="):
            return json.dumps([{"url": "https://tracker.m-team.cc/announce", "status": 2, "msg": "ok"}])
        if path in ("/api/v2/torrents/start", "/api/v2/torrents/resume"):
            return ""
        return ""


class FakeSeedguard:
    def __init__(self):
        self.rechecked = []

    def request_recheck(self, qb, h, name):
        self.rechecked.append((h, name))
        return True


def _write_blob(path, seed_byte, size=200_000):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(bytes([seed_byte]) * size)


class TestFileVaultModeA(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.d1 = os.path.join(self.root, "d1")
        self.d2 = os.path.join(self.root, "d2")
        for d in (self.d1, self.d2):
            os.makedirs(os.path.join(d, "media", "adult", "movies"), exist_ok=True)
            os.makedirs(os.path.join(d, "downloads", "adult"), exist_ok=True)
        self.ledger = rl.ResourceLedger(os.path.join(self.root, "resources.db"))
        self.qb = FakeQB()
        self.sg = FakeSeedguard()
        self.ih = "a" * 40

    def tearDown(self):
        self.tmp.cleanup()

    def _setup_13_pack(self, auto_vault=False):
        """建立 13 部合集种子：downloads 做种 + 硬链接到 media/adult/movies/SamplePack13/。"""
        dl_root = os.path.join(self.d1, "downloads", "adult")
        med_dir = os.path.join(self.d1, "media", "adult", "movies", "SamplePack13")
        qfiles = []
        for i in range(13):
            rel = f"SamplePack13/EP-{i+1:02d}.wmv"
            dl_p = os.path.join(dl_root, "SamplePack13", f"EP-{i+1:02d}.wmv")
            med_p = os.path.join(med_dir, f"EP-{i+1:02d}.wmv")
            _write_blob(dl_p, 10 + i, size=210_000 + i * 100)
            os.makedirs(os.path.dirname(med_p), exist_ok=True)
            os.link(dl_p, med_p)
            qfiles.append({
                "index": i,
                "name": rel,
                "size": os.path.getsize(dl_p),
                "priority": 1,
            })
        self.qb.add_torrent(self.ih, "SamplePack13", dl_root, qfiles)
        self.ledger.upsert_resource({
            "resource_id": self.ih,
            "name": "SamplePack13",
            "info_hash": self.ih,
            "save_path": dl_root,
            "site": "mteam",
            "qb_exists": 1,
            "qb_state": "stalledUP",
            "qb_progress": 1.0,
            "disk_exists": 1,
            "disk_status": "ok",
            "pt_seeding_ok": 1,
        })
        # 首轮建档（把 13 个文件的 st_ino、fast_hash、media_path 落盘）
        res = fv.reconcile_all(
            self.ledger, self.qb, [self.d1], seedguard_mod=self.sg, auto_vault=auto_vault
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["summary"]["files_tracked"], 13)
        return dl_root, med_dir

    def test_scatter_and_rename_pack_keeps_seeding_and_tracks_all_files(self):
        """把 13 部合集打散到 5 个不同目录并全部改名：先迁入做种锚点，再彻底打散！"""
        self._setup_13_pack()
        # 1) 迁入隐藏做种锚点 .seed_vault/<hash>/
        mig = fv.migrate_torrent_to_vault(self.ledger, self.ih, self.qb, [self.d1], seedguard_mod=self.sg)
        self.assertTrue(mig["ok"], mig)
        self.assertEqual(mig["linked"], 13)
        vdir = mig["vault_path"]
        self.assertIn(".seed_vault", vdir)
        self.assertEqual(self.qb.torrents[self.ih]["save_path"], vdir)

        # 2) 把媒体库里的 13 个文件彻底打散到 5 个全新目录并全部改名！
        med_dir = os.path.join(self.d1, "media", "adult", "movies", "SamplePack13")
        for i in range(13):
            old_p = os.path.join(med_dir, f"EP-{i+1:02d}.wmv")
            bucket = os.path.join(self.d1, "media", "adult", f"散落分类_{i % 5}")
            os.makedirs(bucket, exist_ok=True)
            new_p = os.path.join(bucket, f"改名收藏_{i+1:02d}.wmv")
            os.replace(old_p, new_p)

        # 3) 执行核对：应全部识别为「移动/改名」，0 删除，qB 锚点 13/13 全部完好！
        res = fv.reconcile_all(self.ledger, self.qb, [self.d1], seedguard_mod=self.sg)
        self.assertTrue(res["ok"])
        self.assertEqual(res["summary"]["auto_moved"], 13)
        self.assertEqual(res["summary"]["mode_a_deleted"], 0)
        row = self.ledger.get_resource(self.ih)
        self.assertEqual(row["deleted_count"], 0)
        self.assertEqual(row["moved_count"], 13)
        self.assertEqual(row["status"], rl.STATUS_COMPLETE)
        # 确认锚点里 13 个原始文件名依然 100% 存在且与散落新文件同 inode（0 额外空间！）
        tracks = self.ledger.get_file_tracks(self.ih)
        for t in tracks:
            self.assertIn("改名收藏_", t["media_path"])
            st_v = os.stat(t["vault_path"])
            st_m = os.stat(t["media_path"])
            self.assertEqual((st_v.st_dev, st_v.st_ino), (st_m.st_dev, st_m.st_ino))

    def test_scattered_download_dir_auto_reassembles_seed_vault(self):
        """即使老种子没有先建锚点、downloads 原文件夹直接被删/打散到 media，也能 0 空间拼回续种！"""
        dl_root, med_dir = self._setup_13_pack()
        # 把 media 里改名打散，同时把 downloads 原文件全部删掉模拟「直接拖走打散」
        for i in range(13):
            old_m = os.path.join(med_dir, f"EP-{i+1:02d}.wmv")
            new_m = os.path.join(self.d1, "media", "adult", f"杂项_{i % 3}", f"重命名_{i}.wmv")
            os.makedirs(os.path.dirname(new_m), exist_ok=True)
            os.replace(old_m, new_m)
            os.remove(os.path.join(dl_root, "SamplePack13", f"EP-{i+1:02d}.wmv"))

        mig = fv.migrate_torrent_to_vault(self.ledger, self.ih, self.qb, [self.d1], seedguard_mod=self.sg)
        self.assertTrue(mig["ok"], mig)
        self.assertEqual(mig["linked"], 13)
        self.assertEqual(mig["reassembled"], 13)
        self.assertTrue(len(self.sg.rechecked) >= 1)

    def test_mode_a_delete_one_of_13_keeps_12_seeding_then_restore_and_ignore(self):
        """Mode A：13 部删了 1 部 → qB 仅对这 1 部设 priority=0，其余 12 部继续做种；支持秒补与忽略！"""
        self._setup_13_pack()
        fv.migrate_torrent_to_vault(self.ledger, self.ih, self.qb, [self.d1], seedguard_mod=self.sg)

        # 主动删除片库里的第 13 部（EP-13.wmv）
        ep13_media = os.path.join(self.d1, "media", "adult", "movies", "SamplePack13", "EP-13.wmv")
        os.remove(ep13_media)

        # 核对：应触发 Mode A
        res = fv.reconcile_all(self.ledger, self.qb, [self.d1], seedguard_mod=self.sg)
        self.assertTrue(res["ok"])
        self.assertEqual(res["summary"]["mode_a_deleted"], 1)

        # 校验 qB：仅 index=12 被设为 priority=0，其余 0..11 保持 priority=1 继续做种！
        prios = {f["index"]: f["priority"] for f in self.qb.files[self.ih]}
        self.assertEqual(prios[12], 0)
        for idx in range(12):
            self.assertEqual(prios[idx], 1)

        # 校验资源账本：状态变为 partial_deleted，deleted_count == 1
        row = self.ledger.get_resource(self.ih)
        self.assertEqual(row["deleted_count"], 1)
        self.assertEqual(row["status"], rl.STATUS_PARTIAL_DELETED)

        # 校验 7 天内点「补」：0 空间硬链接秒恢复回片库和做种仓，priority 改回 1
        r_fix = fv.restore_files(
            self.ledger, self.ih, ["SamplePack13/EP-13.wmv"], qb_client=self.qb, seedguard_mod=self.sg
        )
        self.assertTrue(r_fix["ok"], r_fix)
        self.assertEqual(r_fix["restored"], 1)
        self.assertEqual(r_fix["redownload"], 0)
        self.assertTrue(os.path.isfile(ep13_media))
        self.assertEqual(self.qb.files[self.ih][12]["priority"], 1)
        self.assertEqual(self.ledger.get_resource(self.ih)["status"], rl.STATUS_COMPLETE)

        # 再删一次 EP-13，并把回收站清空模拟 7 天超期 → 点「补」应触发 qB 重新下载仅该文件
        os.remove(ep13_media)
        fv.reconcile_all(self.ledger, self.qb, [self.d1], seedguard_mod=self.sg)
        tracks = {t["orig_rel"]: t for t in self.ledger.get_file_tracks(self.ih)}
        tp = tracks["SamplePack13/EP-13.wmv"]["trash_path"]
        self.assertTrue(tp and os.path.isfile(tp))
        os.remove(tp)  # 模拟回收站已过期清理

        r_redl = fv.restore_files(
            self.ledger, self.ih, ["SamplePack13/EP-13.wmv"], qb_client=self.qb, seedguard_mod=self.sg
        )
        self.assertTrue(r_redl["ok"])
        self.assertEqual(r_redl["restored"], 0)
        self.assertEqual(r_redl["redownload"], 1)
        self.assertEqual(self.qb.files[self.ih][12]["priority"], 1)

        # 测试「忽略」：把 EP-12 删掉并点忽略 → 仅剩 12/13 部做种，资源回归绿色 complete！
        ep12_media = os.path.join(self.d1, "media", "adult", "movies", "SamplePack13", "EP-12.wmv")
        os.remove(ep12_media)
        fv.reconcile_all(self.ledger, self.qb, [self.d1], seedguard_mod=self.sg)
        ig = fv.ignore_files(self.ledger, self.ih, ["SamplePack13/EP-12.wmv"], ignored=True, qb_client=self.qb)
        self.assertTrue(ig["ok"])
        self.assertEqual(self.qb.files[self.ih][11]["priority"], 0)
        row2 = self.ledger.get_resource(self.ih)
        self.assertEqual(row2["deleted_count"], 0)
        self.assertEqual(row2["ignored_file_count"], 1)
        self.assertEqual(row2["status"], rl.STATUS_COMPLETE)

    def test_cross_disk_move_recognized_via_fasthash_not_deleted(self):
        """跨物理盘移动（st_ino 变化）：通过 size + FastHash 精准识别为 cross_disk，绝不误判删除！"""
        self._setup_13_pack()
        fv.migrate_torrent_to_vault(self.ledger, self.ih, self.qb, [self.d1, self.d2], seedguard_mod=self.sg)

        # 模拟把 EP-01 跨盘复制到 d2（新文件、新 inode、相同字节内容），并删除 d1 媒体库那份
        src = os.path.join(self.d1, "media", "adult", "movies", "SamplePack13", "EP-01.wmv")
        dst_d2 = os.path.join(self.d2, "media", "adult", "movies", "跨盘搬家_EP01.wmv")
        with open(src, "rb") as fr, open(dst_d2, "wb") as fw:
            fw.write(fr.read())
        os.remove(src)

        res = fv.reconcile_all(self.ledger, self.qb, [self.d1, self.d2], seedguard_mod=self.sg)
        self.assertTrue(res["ok"])
        self.assertEqual(res["summary"]["cross_disk"], 1)
        self.assertEqual(res["summary"]["mode_a_deleted"], 0)
        tracks = {t["orig_rel"]: t for t in self.ledger.get_file_tracks(self.ih)}
        self.assertEqual(tracks["SamplePack13/EP-01.wmv"]["state"], "cross_disk")
        self.assertEqual(self.qb.files[self.ih][0]["priority"], 1)

    def test_offline_disk_fuse_prevents_false_deletes(self):
        """挂载熔断：当盘的 media 目录意外变空或掉盘时，0 误删、0 修改 priority！"""
        self._setup_13_pack()
        fv.migrate_torrent_to_vault(self.ledger, self.ih, self.qb, [self.d1], seedguard_mod=self.sg)
        # 模拟掉盘：把整个 media 目录改名模拟未挂载
        os.rename(os.path.join(self.d1, "media"), os.path.join(self.d1, "media_unmounted"))
        res = fv.reconcile_all(self.ledger, self.qb, [self.d1], seedguard_mod=self.sg)
        self.assertFalse(res["ok"])
        for f in self.qb.files[self.ih]:
            self.assertEqual(f["priority"], 1)

    def test_checking_up_and_stopped_dl_not_false_missing_and_sync_preserves_vault(self):
        """回归测试：
        1. checkingUP / moving（进度 0%）绝不判成 missing_files 或 PT 做种异常；
        2. stoppedDL（暂停未下完 71.6%）绝不判成 missing_files，reconcile_all 也不标 missing；
        3. sync_qb 绝不把 .seed_vault/<hash> 的 save_path 覆盖回老 /downloads 路径！
        """
        import resource_sync as rs

        self._setup_13_pack()
        mig = fv.migrate_torrent_to_vault(self.ledger, self.ih, self.qb, [self.d1], seedguard_mod=self.sg)
        self.assertTrue(mig["ok"])
        self.assertTrue(mig.get("fast_move"))
        vdir = mig["vault_path"]

        # 1) 模拟 qB 正在 checkingUP（progress=0.0）
        self.qb.torrents[self.ih]["state"] = "checkingUP"
        self.qb.torrents[self.ih]["progress"] = 0.0
        # 模拟 organized.json 仍记录老 /downloads 路径
        class FakeOrg:
            def _org_items(self_inner):
                return [(os.path.join(self.d1, "downloads", "adult", "SamplePack13"), {"hash": self.ih})]

        rs.sync_qb(self.ledger, self.qb, force=True, organizer_mod=FakeOrg())
        row = self.ledger.get_resource(self.ih)
        # checkingUP 必须归入独立的 STATUS_CHECKING（既不进「需处理」也不混进「下载中」）
        self.assertEqual(row["status"], rl.STATUS_CHECKING, row)
        self.assertEqual(row["save_path"], vdir)
        self.assertEqual(row["vault_path"], vdir)
        counts = self.ledger.list_resources(status="all")["counts"]
        self.assertEqual(counts["issues"], 0)
        self.assertEqual(counts["checking"], 1)
        self.assertEqual(counts["downloading"], 0)
        # 检查 PT 证据：checkingUP 时必须判 unknown，不能判 not_seeding
        st_ev, _why, _fields = rs._seed_evidence(self.qb.torrents[self.ih], row, True, "ok", 1700000000)
        self.assertEqual(st_ev, "unknown")

        # 2) 模拟暂停未下完的种子（如 斗破苍穹 stoppedDL 71.6%）
        ih2 = "b" * 40
        self.qb.add_torrent(
            ih2, "斗破苍穹", os.path.join(self.d1, "downloads", "tv"),
            [{"index": 0, "name": "斗破苍穹/E01.mp4", "size": 1000, "priority": 1}],
            state="stoppedDL", progress=0.716,
        )
        self.ledger.upsert_resource({
            "resource_id": ih2, "name": "斗破苍穹", "info_hash": ih2,
            "save_path": os.path.join(self.d1, "downloads", "tv"),
            "site": "mteam", "qb_exists": 1, "qb_state": "stoppedDL", "qb_progress": 0.716,
        })
        row2 = self.ledger.get_resource(ih2)
        self.assertEqual(row2["status"], rl.STATUS_DOWNLOADING)
        counts2 = self.ledger.list_resources(status="all")["counts"]
        self.assertEqual(counts2["downloading"], 1)
        self.assertEqual(counts2["checking"], 1)
        fv.reconcile_all(self.ledger, self.qb, [self.d1], seedguard_mod=self.sg)
        self.assertEqual(len(self.ledger.get_file_tracks(ih2)), 0)

    def test_rename_folder_with_mixed_hardlinks_and_independent_copies_zero_false_deletes(self):
        """复现真实「SampleCreatorA」改名场景：同一文件夹内混合了硬链接文件 + 同盘独立副本（不同 st_ino），
        把父文件夹直接重命名后，必须 100% 识别为移动，0 误判删除、0 移入回收站、0 修改 filePrio！
        """
        dl_root = os.path.join(self.d1, "downloads", "adult")
        old_med = os.path.join(self.d1, "media", "adult", "ShortVideo", "旧长名_SampleCreatorA")
        os.makedirs(old_med, exist_ok=True)
        qfiles = []
        org_files = []
        for i in range(6):
            rel = f"SampleCreatorA包/vid_{i}.mp4"
            dl_p = os.path.join(dl_root, "SampleCreatorA包", f"vid_{i}.mp4")
            med_p = os.path.join(old_med, f"vid_{i}.mp4")
            _write_blob(dl_p, 50 + i, size=220_000 + i * 33)
            if i < 3:
                # 前 3 个是硬链接（同 st_ino）
                os.link(dl_p, med_p)
            else:
                # 后 3 个是同盘独立副本（不同 st_ino，但字节内容完全相同！）
                with open(dl_p, "rb") as fr, open(med_p, "wb") as fw:
                    fw.write(fr.read())
            qfiles.append({"index": i, "name": rel, "size": os.path.getsize(dl_p), "priority": 1})
            org_files.append({"from": f"vid_{i}.mp4", "to": med_p})

        self.qb.add_torrent(self.ih, "SampleCreatorA包", dl_root, qfiles)
        self.ledger.upsert_resource({
            "resource_id": self.ih, "name": "SampleCreatorA包", "info_hash": self.ih,
            "save_path": dl_root, "site": "mteam", "qb_exists": 1,
            "qb_state": "stalledUP", "qb_progress": 1.0,
            "disk_exists": 1, "disk_status": "ok", "pt_seeding_ok": 1,
        })

        class FakeOrg:
            def _org_items(self_inner):
                return [(dl_root, {"hash": self.ih, "files": org_files})]

        # 首轮建档（自动入锚点！）
        r0 = fv.reconcile_all(self.ledger, self.qb, [self.d1], organizer_mod=FakeOrg(), seedguard_mod=self.sg)
        self.assertEqual(r0["summary"].get("auto_vaulted"), 1)
        self.assertIn(".seed_vault", self.qb.torrents[self.ih]["save_path"])

        # 刻意把老库里 media_ino 清成 0，模拟从上一版升级来的老库！
        tracks_before = self.ledger.get_file_tracks(self.ih)
        for t in tracks_before:
            t["media_ino"] = 0
        self.ledger.upsert_file_tracks(self.ih, tracks_before)

        # 重命名父目录：旧长名_SampleCreatorA -> SampleCreatorA
        new_med = os.path.join(self.d1, "media", "adult", "ShortVideo", "SampleCreatorA")
        os.rename(old_med, new_med)

        # 核对：必须 6 个全部自动识别为移动，0 删除！
        res = fv.reconcile_all(self.ledger, self.qb, [self.d1], organizer_mod=FakeOrg(), seedguard_mod=self.sg)
        self.assertTrue(res["ok"])
        self.assertEqual(res["summary"]["mode_a_deleted"], 0)
        self.assertEqual(res["summary"]["auto_moved"], 6)
        row = self.ledger.get_resource(self.ih)
        self.assertEqual(row["deleted_count"], 0)
        self.assertEqual(row["status"], rl.STATUS_COMPLETE)
        # 展示名应自动同步为重命名后的新文件夹名「SampleCreatorA」，且可按新名搜到！
        self.assertEqual(row["display_name"], "SampleCreatorA")
        found_by_disp = self.ledger.list_resources(status="all", q="SampleCreatorA")["items"]
        self.assertEqual(len(found_by_disp), 1)
        self.assertEqual(found_by_disp[0]["resource_id"], self.ih)
        # TV Season 目录与多子目录合集（如 SampleCreatorA/日常视频、SampleCreatorB/P）都应提炼出顶层合集/片名
        self.assertEqual(
            fv._meaningful_folder_name("/data/media/tv/海贼王/Season 21/海贼王 S21E892.mp4"),
            "海贼王",
        )
        self.assertEqual(
            fv._meaningful_folder_name("/data/media/adult/ShortVideo/SampleCreatorB/P/001.jpg"),
            "SampleCreatorB",
        )
        self.assertEqual(
            fv._meaningful_folder_name("/data/media/adult/ShortVideo/SampleCreatorA/日常视频/1.mp4"),
            "SampleCreatorA",
        )
        for f in self.qb.files[self.ih]:
            self.assertEqual(f["priority"], 1)
        for t in self.ledger.get_file_tracks(self.ih):
            self.assertIn("/SampleCreatorA/", t["media_path"])
            self.assertGreater(t["media_ino"], 0)

    def test_user_manual_qb_move_out_of_vault_not_pulled_back(self):
        """用户在 qB 手动更改保存位置移出 .seed_vault 后，后台巡检绝不再强行拉回 .seed_vault！"""
        self._setup_13_pack()
        mig = fv.migrate_torrent_to_vault(self.ledger, self.ih, self.qb, [self.d1], seedguard_mod=self.sg)
        self.assertTrue(mig["ok"])
        vdir = fv.vault_dir_for(self.d1, self.ih)
        self.assertEqual(self.qb.torrents[self.ih]["save_path"], vdir)

        # 模拟用户在 qB 中手动「更改保存位置」移到自定义目录
        custom_dir = os.path.join(self.d1, "downloads", "my_custom_folder")
        os.makedirs(custom_dir, exist_ok=True)
        os.rename(os.path.join(vdir, "SamplePack13"), os.path.join(custom_dir, "SamplePack13"))
        self.qb.torrents[self.ih]["save_path"] = custom_dir
        self.qb.torrents[self.ih]["content_path"] = os.path.join(custom_dir, "SamplePack13")

        # 连续多次后台巡检（auto_vault=True），绝不再把种子强行拉回 .seed_vault
        for _ in range(2):
            res = fv.reconcile_all(self.ledger, self.qb, [self.d1], seedguard_mod=self.sg, auto_vault=True)
            self.assertTrue(res["ok"])
            self.assertEqual(res["summary"].get("auto_vaulted", 0), 0)
            self.assertEqual(self.qb.torrents[self.ih]["save_path"], custom_dir)


if __name__ == "__main__":
    unittest.main()
