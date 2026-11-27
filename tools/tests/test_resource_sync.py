import json
import os
import sys
import tempfile
import unittest

TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import resource_ledger as rl
import resource_sync as rs


class FakeQB:
    def __init__(self, torrents=None, trackers=None, files=None):
        self._torrents = torrents or []
        self._trackers = trackers or {}
        self._files = files or {}
        self.calls = []

    def call(self, path, data=None):
        self.calls.append((path, data))
        if path == "/api/v2/torrents/info":
            return json.dumps(self._torrents)
        if path.startswith("/api/v2/torrents/trackers?hash="):
            h = path.split("=", 1)[1]
            return json.dumps(self._trackers.get(h, []))
        if path.startswith("/api/v2/torrents/files?hash="):
            h = path.split("=", 1)[1]
            return json.dumps(self._files.get(h, []))
        return "Ok."

    def resume(self, h):
        self.calls.append(("resume", h))

    def pause(self, h):
        self.calls.append(("pause", h))

    def delete_hashes(self, hashes, delete_files=False):
        self.calls.append(("delete_hashes", list(hashes), delete_files))


class FakeSeedguard:
    def __init__(self, bank_dir):
        self._bank_dir = bank_dir
        self.recheck_calls = []
        self.readd_calls = []
        self.drop_calls = []

    def bank_dir(self):
        return self._bank_dir

    def request_recheck(self, qb, h, reason=""):
        self.recheck_calls.append((h, reason))
        return True

    def readd(self, h):
        self.readd_calls.append(h)
        return {"ok": True, "msg": "readded"}

    def bank_drop(self, h):
        self.drop_calls.append(h)
        return True


class TestResourceSync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "resources.db")
        self.bank_dir = os.path.join(self.tmp.name, "bank")
        os.makedirs(self.bank_dir, exist_ok=True)
        self.ledger = rl.ResourceLedger(self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sync_qb_and_check_pt(self):
        h1 = "a" * 40
        h2 = "b" * 40
        with open(os.path.join(self.bank_dir, h2 + ".torrent"), "wb") as f:
            f.write(b"d4:infod4:name4:testee")
        with open(os.path.join(self.bank_dir, h2 + ".json"), "w", encoding="utf-8") as f:
            json.dump({"name": "Gone.Torrent", "save_path": "/data/downloads/movie", "size": 1024}, f)

        qb = FakeQB(
            torrents=[{
                "hash": h1,
                "name": "MTeam.Movie.2026",
                "content_path": os.path.join(self.tmp.name, "MTeam.Movie.2026"),
                "size": 2048,
                "state": "uploading",
                "progress": 1.0,
            }],
            trackers={
                h1: [{"url": "https://tracker.m-team.cc/announce.php", "status": 2, "msg": ""}],
            },
            files={
                h1: [{"index": 0, "name": "movie.mkv", "priority": 1, "progress": 1.0}],
            },
        )
        sg = FakeSeedguard(self.bank_dir)

        res = rs.sync_qb(self.ledger, qb, seedguard_mod=sg)
        self.assertTrue(res["ok"])
        self.assertEqual(res["summary"]["synced"], 1)
        self.assertEqual(res["summary"]["bank_gone"], 1)

        r1 = self.ledger.get_resource(h1)
        self.assertEqual(r1["site"], "mteam")
        self.assertEqual(r1["status"], rl.STATUS_COMPLETE)

        r2 = self.ledger.get_resource(h2)
        self.assertEqual(r2["qb_exists"], 0)
        self.assertEqual(r2["status"], rl.STATUS_SEEDING_ERROR)

        # 第一轮：有 qB 但无历史基线 → unknown（不下结论）；不在 qB → not_seeding
        pt_res = rs.check_pt(self.ledger, qb_client=qb)
        self.assertTrue(pt_res["ok"])
        self.assertEqual(pt_res["summary"]["states"]["unknown"], 1)
        self.assertEqual(pt_res["summary"]["states"]["not_seeding"], 1)
        self.assertEqual(pt_res["summary"]["ok"], 0)      # 第一轮谁也不许报「做种正常」
        self.assertEqual(self.ledger.get_resource(h1)["pt_seeding_ok"], -1)  # 证据不足
        self.assertEqual(self.ledger.get_resource(h1)["status"], rl.STATUS_COMPLETE)
        self.assertEqual(pt_res["summary"]["error"], 2)

        # 第二轮：上传量涨了 → healthy，才算做种正常
        qb._torrents = [dict(qb._torrents[0], uploaded=1024, num_incomplete=1)]
        pt_res2 = rs.check_pt(self.ledger, qb_client=qb)
        self.assertEqual(pt_res2["summary"]["states"].get("healthy"), 1)
        self.assertEqual(pt_res2["summary"]["ok"], 1)
        self.assertEqual(pt_res2["summary"]["error"], 1)

    def test_scan_disk_detects_missing_and_complete(self):
        media_dir = os.path.join(self.tmp.name, "MovieA")
        os.makedirs(media_dir, exist_ok=True)
        with open(os.path.join(media_dir, "video.mkv"), "wb") as f:
            f.write(b"12345")

        h1 = "c" * 40
        self.ledger.upsert_resource({
            "resource_id": h1,
            "name": "MovieA",
            "info_hash": h1,
            "site": "public",
            "save_path": media_dir,
            "expected_files": ["video.mkv", "sub.srt"],
            "qb_exists": 1,
            "qb_state": "uploading",
            "qb_progress": 1.0,
        })

        res = rs.scan_disk(self.ledger)
        self.assertTrue(res["ok"])
        self.assertEqual(res["summary"]["checked"], 1)
        self.assertEqual(res["summary"]["missing"], 1)

        r1 = self.ledger.get_resource(h1)
        self.assertEqual(r1["disk_status"], "partial")
        self.assertEqual(r1["status"], rl.STATUS_MISSING_FILES)
        self.assertEqual(r1["missing_files"], ["sub.srt"])

    def test_resource_act_recheck_uses_seedguard_queue(self):
        h1 = "d" * 40
        self.ledger.upsert_resource({
            "resource_id": h1,
            "name": "Queued.Movie",
            "info_hash": h1,
            "site": "mteam",
            "qb_exists": 1,
            "qb_state": "pausedUP",
            "qb_progress": 0.5,
        })
        qb = FakeQB()
        sg = FakeSeedguard(self.bank_dir)

        code, body = rs.resource_act(self.ledger, {"op": "recheck", "resource_id": h1}, qb_client=qb, seedguard_mod=sg)
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(len(sg.recheck_calls), 1)
        self.assertEqual(sg.recheck_calls[0][0], h1)
        self.assertFalse(any(c[0] == "/api/v2/torrents/recheck" for c in qb.calls))

    def test_resource_act_mark_local_and_ignore(self):
        rid = rl.make_resource_id("", "/data/media/LocalMovie")
        self.ledger.upsert_resource({
            "resource_id": rid,
            "name": "LocalMovie",
            "save_path": "/data/media/LocalMovie",
            "disk_exists": 1,
            "disk_status": "ok",
        })
        self.assertEqual(self.ledger.get_resource(rid)["status"], rl.STATUS_NO_TORRENT_USABLE)

        code, body = rs.resource_act(self.ledger, {"op": "mark_local", "resource_id": rid})
        self.assertEqual(code, 200)
        self.assertEqual(body["item"]["status"], rl.STATUS_COMPLETE)

        code, body = rs.resource_act(self.ledger, {"op": "ignore", "resource_id": rid, "days": 7})
        self.assertEqual(code, 200)
        self.assertEqual(self.ledger.list_resources(status="all")["counts"]["all"], 0)

        code, body = rs.resource_act(self.ledger, {"op": "unignore", "resource_id": rid})
        self.assertEqual(code, 200)
        self.assertEqual(self.ledger.list_resources(status="all")["counts"]["all"], 1)

    def test_recheck_rejected_when_not_in_qb(self):
        h1 = "e" * 40
        self.ledger.upsert_resource({
            "resource_id": h1,
            "name": "Gone.From.QB",
            "info_hash": h1,
            "site": "mteam",
            "qb_exists": 0,
            "disk_exists": 1,
            "disk_status": "partial",
        })
        qb = FakeQB()
        sg = FakeSeedguard(self.bank_dir)
        code, body = rs.resource_act(self.ledger, {"op": "recheck", "resource_id": h1}, qb_client=qb, seedguard_mod=sg)
        self.assertEqual(code, 400)
        self.assertFalse(body["ok"])
        self.assertEqual(len(sg.recheck_calls), 0)

    def test_anthology_same_basename_not_false_copy(self):
        # 两个子目录含同名不同大小的视频，已正确硬链接到媒体库镜像目录：不能误判为库内副本
        dl_root = os.path.join(self.tmp.name, "dl_pack")
        lib_root = os.path.join(self.tmp.name, "lib_pack")
        os.makedirs(os.path.join(dl_root, "SubA"), exist_ok=True)
        os.makedirs(os.path.join(dl_root, "SubB"), exist_ok=True)
        os.makedirs(os.path.join(lib_root, "SubA"), exist_ok=True)
        os.makedirs(os.path.join(lib_root, "SubB"), exist_ok=True)
        p_a = os.path.join(dl_root, "SubA", "clip (1).mp4")
        p_b = os.path.join(dl_root, "SubB", "clip (1).mp4")
        with open(p_a, "wb") as f:
            f.write(b"A" * 1000)
        with open(p_b, "wb") as f:
            f.write(b"B" * 5000)
        to_a = os.path.join(lib_root, "SubA", "clip (1).mp4")
        to_b = os.path.join(lib_root, "SubB", "clip (1).mp4")
        os.link(p_a, to_a)
        os.link(p_b, to_b)
        rec = {
            "dest": lib_root,
            "files": [
                {"from": "clip (1).mp4", "to": to_a, "state": "linked"},
                {"from": "clip (1).mp4", "to": to_b, "state": "linked"},
            ],
        }
        pairs = rs._rec_library_pairs(rec, dl_root)
        n_copy, b_copy = rs._count_copies(pairs)
        self.assertEqual(n_copy, 0)
        self.assertEqual(b_copy, 0)

    def test_delete_cleans_organizer_and_seedbank_no_resurrection(self):
        # 模拟 organized.json 里留有一条磁盘已删除的死路径，以及 seedbank 里留有一条已不在 qB 的僵尸备份
        dead_path = os.path.join(self.tmp.name, "gone_folder")
        org_map = {
            dead_path: {"src": "gone_folder", "target": os.path.join(self.tmp.name, "gone_media")},
        }

        class FakeOrg:
            def _org_items(self):
                return list(org_map.items())

            def forget_record(self, k):
                return org_map.pop(k, None) is not None

        org = FakeOrg()
        # 1) scan_disk 绝不能把 organized.json 里已不存在的死路径凭空复活成 record_only
        res = rs.scan_disk(self.ledger, organizer_mod=org)
        self.assertTrue(res["ok"])
        self.assertEqual(res["summary"]["added_local"], 0)
        self.assertEqual(self.ledger.list_resources(status="all")["counts"]["all"], 0)

        # 2) 如果账本里已有一条 record_only 旧记录，点「移除」必须同时摘除 organized.json，巡检后不再复活
        rid = rl.make_resource_id("", dead_path)
        self.ledger.upsert_resource({
            "resource_id": rid,
            "name": "gone_folder",
            "save_path": dead_path,
            "disk_exists": 0,
            "disk_status": "missing",
            "is_local_only": 1,
        })
        code, body = rs.resource_act(self.ledger, {"op": "delete", "resource_id": rid}, organizer_mod=org)
        self.assertEqual(code, 200)
        self.assertNotIn(dead_path, org_map)
        rs.scan_disk(self.ledger, organizer_mod=org)
        self.assertIsNone(self.ledger.get_resource(rid))

        # 3) 已不在 qB 中的资源（qb_exists=0）点「移除」必须顺手清理 seedbank 备份，sync_qb 后不再复活
        h_dead = "f" * 40
        with open(os.path.join(self.bank_dir, h_dead + ".torrent"), "wb") as f:
            f.write(b"dummy")
        self.ledger.upsert_resource({
            "resource_id": h_dead,
            "name": "Detached.Zombie",
            "info_hash": h_dead,
            "qb_exists": 0,
            "disk_exists": 0,
            "disk_status": "missing",
        })
        sg = FakeSeedguard(self.bank_dir)
        dropped = []
        sg.bank_drop = lambda h: (dropped.append(h), os.remove(os.path.join(self.bank_dir, h + ".torrent")), True)[-1]
        code, body = rs.resource_act(self.ledger, {"op": "delete", "resource_id": h_dead}, seedguard_mod=sg)
        self.assertEqual(code, 200)
        self.assertEqual(dropped, [h_dead])
        rs.sync_qb(self.ledger, FakeQB(), seedguard_mod=sg)
        self.assertIsNone(self.ledger.get_resource(h_dead))


if __name__ == "__main__":
    unittest.main()
