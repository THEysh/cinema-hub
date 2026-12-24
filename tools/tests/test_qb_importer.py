# -*- coding: utf-8 -*-
"""qBittorrent 存量种子导入引擎（tools/qb_importer.py）单元测试。"""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import organizer  # noqa: E402
import qb_importer  # noqa: E402


class TestQbImporter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="qb_imp_test_")
        self.d1_root = os.path.join(self.tmp, "data")
        self.d1_dl = os.path.join(self.d1_root, "downloads")
        os.makedirs(self.d1_dl, exist_ok=True)

        # Ready movie dir on mounted D1
        self.ready_dir = os.path.join(self.d1_root, "old_movies", "Dune.Part.Two.2024.2160p")
        os.makedirs(self.ready_dir, exist_ok=True)
        with open(os.path.join(self.ready_dir, "Dune.Part.Two.2024.mkv"), "wb") as fh:
            fh.write(b"\x1a\x45\xdf\xa3" + b"0" * 128)

        # Non-video dir on mounted D1 (should be skipped)
        self.music_dir = os.path.join(self.d1_root, "old_music", "OST.FLAC")
        os.makedirs(self.music_dir, exist_ok=True)
        with open(os.path.join(self.music_dir, "track01.flac"), "wb") as fh:
            fh.write(b"fLaC" + b"0" * 64)

        self.old_disks = list(organizer.DISKS)
        organizer.DISKS[:] = [{"id": "d1", "root": self.d1_root, "label": "D1"}]

    def tearDown(self):
        organizer.DISKS[:] = self.old_disks
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_torrents(self):
        return [
            # 1. Incomplete -> filtered
            {
                "hash": "1111" * 10,
                "name": "Downloading.Movie.2025",
                "progress": 0.45,
                "size": 10 * 1024 ** 3,
                "save_path": self.d1_dl,
                "content_path": os.path.join(self.d1_dl, "Downloading.Movie.2025"),
                "tags": "",
                "category": "",
            },
            # 2. Brush tag -> filtered
            {
                "hash": "2222" * 10,
                "name": "Brush.Free.Seed.2025",
                "progress": 1.0,
                "size": 20 * 1024 ** 3,
                "save_path": os.path.join(self.d1_root, "brush"),
                "content_path": os.path.join(self.d1_root, "brush", "Brush.Free.Seed.2025"),
                "tags": "brush,mteam",
                "category": "",
            },
            # 3. Already imported (hash matched) -> filtered
            {
                "hash": "3333" * 10,
                "name": "Already.In.Library.2023",
                "progress": 1.0,
                "size": 8 * 1024 ** 3,
                "save_path": self.d1_dl,
                "content_path": os.path.join(self.d1_dl, "Already.In.Library.2023"),
                "tags": "",
                "category": "",
            },
            # 3b. Internal .seed_vault anchor -> skipped as already_imported
            {
                "hash": "3334" * 10,
                "name": "Seed.Vault.Anchor.2024",
                "progress": 1.0,
                "size": 12 * 1024 ** 3,
                "save_path": os.path.join(self.d1_root, ".seed_vault", "3334" * 10),
                "content_path": os.path.join(self.d1_root, ".seed_vault", "3334" * 10, "Seed.Vault.Anchor.2024"),
                "tags": "",
                "category": "",
            },
            # 4. Non-video music folder -> filtered
            {
                "hash": "4444" * 10,
                "name": "OST.FLAC",
                "progress": 1.0,
                "size": 500 * 1024 ** 2,
                "save_path": os.path.join(self.d1_root, "old_music"),
                "content_path": self.music_dir,
                "tags": "",
                "category": "",
            },
            # 5. Ready movie on D1 -> ready, movies
            {
                "hash": "5555" * 10,
                "name": "Dune.Part.Two.2024.2160p",
                "progress": 1.0,
                "size": 30 * 1024 ** 3,
                "save_path": os.path.join(self.d1_root, "old_movies"),
                "content_path": self.ready_dir,
                "tags": "",
                "category": "",
            },
            # 6. Same Windows drive outside D1_ROOT -> same_drive_relocate, tv
            {
                "hash": "6666" * 10,
                "name": "Breaking.Bad.S01.1080p.WEB-DL",
                "progress": 1.0,
                "size": 25 * 1024 ** 3,
                "save_path": "I:/PT_Old",
                "content_path": "I:/PT_Old/Breaking.Bad.S01.1080p.WEB-DL",
                "tags": "",
                "category": "",
            },
            # 7. Cross drive (E:) -> cross_disk, adult
            {
                "hash": "7777" * 10,
                "name": "SSIS-888.1080p.mp4",
                "progress": 1.0,
                "size": 4 * 1024 ** 3,
                "save_path": "E:/JAV",
                "content_path": "E:/JAV/SSIS-888.1080p.mp4",
                "tags": "",
                "category": "",
            },
        ]

    def test_preview_classifies_paths_filters_and_infers_categories(self):
        rows = self._make_torrents()

        class FakeQB:
            def call(self, path, data=None):
                return json.dumps(rows)

        with mock.patch.object(qb_importer, "_existing_imported_sets", return_value=({"3333" * 10}, set(), set())):
            res = qb_importer.preview(
                FakeQB(),
                qb_url="http://host.docker.internal:8080",
                host_disk_roots=["I:/lib"],
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["total_completed"], 7)
        self.assertEqual(res["skipped_brush"], 1)
        self.assertEqual(res["already_imported"], 2)
        self.assertEqual(res["skipped_non_video"], 1)
        self.assertEqual(res["summary"], {"ready": 1, "same_drive_relocate": 1, "cross_disk": 1})

        by_h = {it["hash"]: it for it in res["items"]}
        self.assertEqual(by_h["5555" * 10]["status"], "ready")
        self.assertEqual(by_h["5555" * 10]["suggested_cat"], "movies")
        self.assertEqual(by_h["6666" * 10]["status"], "same_drive_relocate")
        self.assertEqual(by_h["6666" * 10]["suggested_cat"], "tv")
        self.assertEqual(by_h["6666" * 10]["relocate_target_host"], "I:\\lib\\downloads")
        self.assertEqual(by_h["7777" * 10]["status"], "cross_disk")
        self.assertEqual(by_h["7777" * 10]["suggested_cat"], "adult")

    def test_start_import_ready_relocate_and_cross_disk(self):
        rows = self._make_torrents()
        moved_dir = os.path.join(self.d1_dl, "Breaking.Bad.S01.1080p.WEB-DL")
        set_loc_calls = []
        organized_calls = []
        done_flag = []

        class FakeQB:
            def __init__(self):
                self.relocated = False

            def call(self, path, data=None):
                if path == "/api/v2/torrents/setLocation":
                    set_loc_calls.append(dict(data or {}))
                    os.makedirs(moved_dir, exist_ok=True)
                    with open(os.path.join(moved_dir, "S01E01.mkv"), "wb") as fh:
                        fh.write(b"\x1a\x45\xdf\xa3" + b"0" * 64)
                    self.relocated = True
                    return ""
                if path.startswith("/api/v2/torrents/info?hashes="):
                    h = path.split("hashes=", 1)[1]
                    if h == "6666" * 10 and self.relocated:
                        return json.dumps([{"hash": h, "content_path": moved_dir}])
                    return "[]"
                return json.dumps(rows)

        def fake_organize(p, cat, infer_kind=False):
            organized_calls.append((p, cat, infer_kind))
            return {"ok": True, "src": os.path.basename(p), "category": cat}

        qb = FakeQB()
        with mock.patch.object(qb_importer, "_existing_imported_sets", return_value=({"3333" * 10}, set(), set())), \
             mock.patch.object(organizer, "organize_entry", side_effect=fake_organize), \
             mock.patch.object(qb_importer, "_bind_hash_for_rec"):
            r = qb_importer.start_import(
                qb,
                [
                    {"hash": "5555" * 10, "cat": "movies"},
                    {"hash": "6666" * 10, "cat": "tv"},
                    {"hash": "7777" * 10, "cat": "adult"},
                ],
                allow_relocate=True,
                qb_url="http://host.docker.internal:8080",
                host_disk_roots=["I:/lib"],
                on_done_fn=lambda: done_flag.append(True),
            )
            self.assertTrue(r["ok"])
            self.assertEqual(r["total"], 3)
            for _ in range(50):
                st = qb_importer.status()
                if not st["running"]:
                    break
                time.sleep(0.05)

        st = qb_importer.status()
        self.assertFalse(st["running"])
        self.assertEqual(st["done"], 3)
        self.assertEqual(st["ok_count"], 2)
        self.assertEqual(st["skip_count"], 1)
        self.assertEqual(st["fail_count"], 0)
        self.assertEqual(len(set_loc_calls), 1)
        self.assertEqual(set_loc_calls[0]["location"], "I:\\lib\\downloads")
        self.assertEqual(len(organized_calls), 2)
        self.assertTrue(done_flag)

    def test_start_import_respects_allow_relocate_false(self):
        rows = self._make_torrents()
        set_loc_calls = []

        class FakeQB:
            def call(self, path, data=None):
                if path == "/api/v2/torrents/setLocation":
                    set_loc_calls.append(data)
                return json.dumps(rows)

        with mock.patch.object(qb_importer, "_existing_imported_sets", return_value=({"3333" * 10}, set(), set())):
            r = qb_importer.start_import(
                FakeQB(),
                [{"hash": "6666" * 10, "cat": "tv"}],
                allow_relocate=False,
                qb_url="http://host.docker.internal:8080",
                host_disk_roots=["I:/lib"],
            )
            self.assertTrue(r["ok"])
            for _ in range(50):
                st = qb_importer.status()
                if not st["running"]:
                    break
                time.sleep(0.05)

        st = qb_importer.status()
        self.assertEqual(st["ok_count"], 0)
        self.assertEqual(st["skip_count"], 1)
        self.assertEqual(len(set_loc_calls), 0)


if __name__ == "__main__":
    unittest.main()
