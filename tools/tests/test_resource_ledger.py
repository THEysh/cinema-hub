"""资源账本（tools/resource_ledger.py）单元测试。"""

import os
import sys
import tempfile
import time
import unittest

TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import resource_ledger as rl


class TestComputeStatus(unittest.TestCase):
    def test_record_only(self):
        st, _ = rl.compute_status({"save_path": "/data/downloads/movie/a", "disk_exists": 0})
        self.assertEqual(st, rl.STATUS_RECORD_ONLY)

    def test_no_torrent_broken(self):
        st, _ = rl.compute_status({
            "save_path": "/data/downloads/movie/b",
            "disk_exists": 1,
            "disk_status": "corrupt",
        })
        self.assertEqual(st, rl.STATUS_NO_TORRENT_BROKEN)

    def test_no_torrent_usable_and_local_only(self):
        st, _ = rl.compute_status({
            "save_path": "/data/downloads/movie/c",
            "disk_exists": 1,
            "disk_status": "ok",
        })
        self.assertEqual(st, rl.STATUS_NO_TORRENT_USABLE)

        st2, _ = rl.compute_status({
            "save_path": "/data/downloads/movie/c",
            "disk_exists": 1,
            "disk_status": "ok",
            "is_local_only": 1,
        })
        self.assertEqual(st2, rl.STATUS_COMPLETE)

    def test_missing_files_from_disk_and_qb(self):
        st, reason = rl.compute_status({
            "info_hash": "a" * 40,
            "disk_status": "partial",
            "missing_files": ["ep01.mkv", "ep02.mkv"],
        })
        self.assertEqual(st, rl.STATUS_MISSING_FILES)
        self.assertIn("2", reason)

        # 防稀疏文件误判：qB 非下载中且 progress < 1.0 应判为缺文件
        st2, _ = rl.compute_status({
            "info_hash": "b" * 40,
            "disk_status": "ok",
            "qb_exists": 1,
            "qb_state": "pausedUP",
            "qb_progress": 0.85,
        })
        self.assertEqual(st2, rl.STATUS_MISSING_FILES)

        # 正在下载中不应判为缺文件（即使磁盘扫描报 partial/missing，也应归为 downloading 且不计入异常）
        st3, _ = rl.compute_status({
            "info_hash": "c" * 40,
            "site": "public",
            "disk_status": "partial",
            "missing_files": ["ep01.mkv"],
            "qb_exists": 1,
            "qb_state": "downloading",
            "qb_progress": 0.4,
        })
        self.assertEqual(st3, rl.STATUS_DOWNLOADING)

    def test_seeding_error_for_pt(self):
        # PT 站不在 qB 中
        st, _ = rl.compute_status({
            "info_hash": "d" * 40,
            "site": "mteam",
            "qb_exists": 0,
        })
        self.assertEqual(st, rl.STATUS_SEEDING_ERROR)

        # Tracker 报错
        st2, reason2 = rl.compute_status({
            "info_hash": "e" * 40,
            "site": "mteam",
            "qb_exists": 1,
            "qb_state": "stalledUP",
            "qb_progress": 1.0,
            "tracker_status": "error",
            "tracker_msg": "unregistered torrent",
        })
        self.assertEqual(st2, rl.STATUS_SEEDING_ERROR)
        self.assertIn("unregistered", reason2)

        # PT 核对异常
        st3, _ = rl.compute_status({
            "info_hash": "f" * 40,
            "site": "mteam",
            "qb_exists": 1,
            "qb_state": "uploading",
            "qb_progress": 1.0,
            "pt_seeding_ok": 0,
        })
        self.assertEqual(st3, rl.STATUS_SEEDING_ERROR)

    def test_unknown_seeding_is_not_an_error(self):
        # -1 = 证据不足（首轮 / 排队但本轮无增长）：既不判异常，也不谎称「均正常」
        st, why = rl.compute_status({
            "info_hash": "2" * 40,
            "site": "mteam",
            "disk_exists": 1,
            "disk_status": "ok",
            "qb_exists": 1,
            "qb_state": "stalledUP",
            "qb_progress": 1.0,
            "tracker_status": "ok",
            "pt_seeding_ok": -1,
        })
        self.assertEqual(st, rl.STATUS_COMPLETE)
        self.assertIn("尚未证实", why)

    def test_complete(self):
        st, _ = rl.compute_status({
            "info_hash": "1" * 40,
            "site": "mteam",
            "disk_exists": 1,
            "disk_status": "ok",
            "qb_exists": 1,
            "qb_state": "uploading",
            "qb_progress": 1.0,
            "tracker_status": "ok",
            "pt_seeding_ok": 1,
        })
        self.assertEqual(st, rl.STATUS_COMPLETE)


class TestResourceLedger(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "resources.db")
        self.ledger = rl.ResourceLedger(self.db_path)

    def tearDown(self):
        self._tmp.cleanup()

    def test_crud_and_list(self):
        r1 = self.ledger.upsert_resource({
            "info_hash": "A" * 40,
            "name": "Movie One",
            "site": "mteam",
            "save_path": "/data/downloads/movie/one/",
            "qb_exists": 1,
            "qb_state": "uploading",
            "qb_progress": 1.0,
            "tracker_status": "ok",
            "pt_seeding_ok": 1,
        })
        self.assertEqual(r1["resource_id"], "a" * 40)
        self.assertEqual(r1["save_path"], "/data/downloads/movie/one")
        self.assertEqual(r1["status"], rl.STATUS_COMPLETE)

        r2 = self.ledger.upsert_resource({
            "save_path": "/data/downloads/movie/orphan",
            "name": "Orphan Video",
            "disk_exists": 1,
            "disk_status": "ok",
        })
        self.assertEqual(r2["resource_id"], "path:/data/downloads/movie/orphan")
        self.assertEqual(r2["status"], rl.STATUS_NO_TORRENT_USABLE)

        # patch 改为纯本地后自动变为 complete
        r2_patched = self.ledger.patch_resource(r2["resource_id"], {"is_local_only": 1})
        self.assertEqual(r2_patched["status"], rl.STATUS_COMPLETE)

        # 忽略功能与 counts
        r3 = self.ledger.upsert_resource({
            "info_hash": "2" * 40,
            "name": "Broken PT",
            "site": "mteam",
            "qb_exists": 0,
        })
        self.assertEqual(r3["status"], rl.STATUS_SEEDING_ERROR)

        res = self.ledger.list_resources(status="issues")
        self.assertEqual(res["counts"]["complete"], 2)
        self.assertEqual(res["counts"]["seeding_error"], 1)
        self.assertEqual(res["counts"]["issues"], 1)
        self.assertEqual(len(res["items"]), 1)

        # 设置忽略期后默认不出现
        self.ledger.patch_resource(r3["resource_id"], {"ignored_until": int(time.time()) + 3600})
        res_after = self.ledger.list_resources(status="issues")
        self.assertEqual(res_after["counts"]["issues"], 0)
        self.assertEqual(len(res_after["items"]), 0)

        # 删除
        self.assertTrue(self.ledger.delete_resource(r3["resource_id"]))
        self.assertIsNone(self.ledger.get_resource(r3["resource_id"]))

    def test_check_runs_reentrancy(self):
        self.assertTrue(self.ledger.try_start_run("disk"))
        self.assertFalse(self.ledger.try_start_run("disk"))
        self.ledger.finish_run("disk", duration_ms=123, summary={"scanned": 5})
        runs = self.ledger.get_check_runs()
        self.assertEqual(runs["disk"]["running"], 0)
        self.assertEqual(runs["disk"]["duration_ms"], 123)
        self.assertEqual(runs["disk"]["summary"]["scanned"], 5)
        self.assertTrue(self.ledger.try_start_run("disk"))


class TestSeedFilter(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ledger = rl.ResourceLedger(os.path.join(self._tmp.name, "resources.db"))
        for i, (ss, ok) in enumerate([
            ("not_seeding", 0), ("not_seeding", 0), ("idle", 1), ("unknown", -1),
        ]):
            rid = rl.make_resource_id("%040d" % i, "")
            self.ledger.upsert_resource({
                "resource_id": rid, "info_hash": "%040d" % i, "name": "r%d" % i,
                "site": "mteam", "qb_exists": 1, "qb_progress": 1.0,
                "qb_state": "stalledUP", "seed_state": ss, "pt_seeding_ok": ok,
            })

    def tearDown(self):
        self._tmp.cleanup()

    def test_seed_filter_and_counts(self):
        d = self.ledger.list_resources(status="all")
        self.assertEqual(d["seed_counts"].get("not_seeding"), 2)
        self.assertEqual(d["seed_counts"].get("idle"), 1)
        d2 = self.ledger.list_resources(status="all", seed_state="not_seeding")
        self.assertEqual(len(d2["items"]), 2)
        self.assertTrue(all(i["seed_state"] == "not_seeding" for i in d2["items"]))
        # 筛选不影响状态计数
        self.assertEqual(d2["counts"]["seeding_error"], 2)


class TestIgnoreSemantics(unittest.TestCase):
    """忽略（ignore）语义：藏起来的条目不能变成「看不见的黑洞」。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ledger = rl.ResourceLedger(os.path.join(self._tmp.name, "resources.db"))

    def tearDown(self):
        self._tmp.cleanup()

    def _bad(self, h, name):
        # 缺文件 = issue 状态
        return self.ledger.upsert_resource({
            "info_hash": h,
            "name": name,
            "site": "mteam",
            "save_path": "/data/downloads/x/" + name,
            "disk_exists": 1,
            "disk_status": "partial",
            "missing_files": ["a.mkv"],
        })

    def _ok(self, h, name):
        return self.ledger.upsert_resource({
            "info_hash": h,
            "name": name,
            "site": "mteam",
            "save_path": "/data/downloads/x/" + name,
            "disk_exists": 1,
            "disk_status": "ok",
            "qb_exists": 1,
            "qb_state": "uploading",
            "qb_progress": 1.0,
            "pt_seeding_ok": 1,
        })

    def test_ignored_rows_hidden_but_counted(self):
        bad = self._bad("c" * 40, "坏片")
        self._ok("d" * 40, "好片")
        res = self.ledger.list_resources(status="issues")
        self.assertEqual(res["counts"]["issues"], 1)
        self.assertEqual(res["counts"]["ignored"], 0)

        future = int(time.time()) + 30 * 86400
        self.ledger.patch_resource(bad["resource_id"], {"ignored_until": future})

        # 列表里没了，但「已忽略」的条数要给出来（否则界面上再也找不到它）
        res2 = self.ledger.list_resources(status="issues")
        self.assertEqual(len(res2["items"]), 0)
        self.assertEqual(res2["counts"]["ignored"], 1)
        # ★ 计数按未忽略统计：标签数字不能因为忽略而变（否则用户以为数据错了）
        self.assertEqual(res2["counts"]["all"], 1)

        # status="ignored" 就是「只看忽略中的」，并且带 ignored 标记
        res3 = self.ledger.list_resources(status="ignored")
        self.assertEqual(len(res3["items"]), 1)
        self.assertEqual(res3["items"][0]["resource_id"], bad["resource_id"])
        self.assertTrue(res3["items"][0]["ignored"])

    def test_ignore_auto_clears_when_resource_becomes_complete(self):
        bad = self._bad("e" * 40, "待修")
        self.ledger.patch_resource(bad["resource_id"], {"ignored_until": int(time.time()) + 86400})
        # 修好之后重算成 complete → 忽略自动清掉，不会再藏 30 天
        fixed = self.ledger.upsert_resource({
            "info_hash": "e" * 40,
            "name": "待修",
            "site": "mteam",
            "save_path": "/data/downloads/x/待修",
            "disk_exists": 1,
            "disk_status": "ok",
            "qb_exists": 1,
            "qb_state": "uploading",
            "qb_progress": 1.0,
            "pt_seeding_ok": 1,
            "missing_files": [],
        })
        self.assertEqual(fixed["status"], rl.STATUS_COMPLETE)
        self.assertEqual(int(fixed.get("ignored_until") or 0), 0)
        self.assertEqual(self.ledger.list_resources()["counts"]["ignored"], 0)

    def test_include_ignored_still_lists_them(self):
        bad = self._bad("f" * 40, "藏起来")
        self.ledger.patch_resource(bad["resource_id"], {"ignored_until": int(time.time()) + 86400})
        res = self.ledger.list_resources(status="all", include_ignored=True)
        self.assertEqual(len(res["items"]), 1)
        self.assertTrue(res["items"][0]["ignored"])


if __name__ == "__main__":
    unittest.main()
