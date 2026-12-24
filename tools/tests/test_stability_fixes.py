import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import brush
import disk_manager
import file_vault
import resource_ledger
import settings_store
import subscribe
import updater
from pt_sites.http_client import _is_chunked_complete
from streamerlib import hls


class TestStabilityFixes(unittest.TestCase):
    def test_brush_parse_dt_and_fail_closed_free_info(self):
        # Fractional seconds & negative offset should parse cleanly
        dt1 = brush._parse_dt("2026-12-22 12:30:00.500")
        self.assertIsNotNone(dt1)
        dt2 = brush._parse_dt("2026-12-22T12:30:00-05:00")
        self.assertIsNotNone(dt2)
        # Non-empty unparseable end time must NOT be treated as permanent free (Fail-Closed)
        fi = brush._extract_free_info(
            {"status": {"discount": "FREE", "discountEndTime": "invalid-date-format"}},
            now_ts=1700000000.0,
        )
        self.assertFalse(fi["is_free"])

    def test_brush_add_fails_closed_when_detail_fails(self):
        old_deps = (brush._qb, brush._search, brush._torrent, brush._throttle, brush._detail)
        try:
            brush._LAST_CAND["rows"] = []
            brush._LAST_CAND_ALL["rows"] = []
            brush.configure(
                qb=object(),
                search=lambda *a, **kw: [],
                torrent=lambda tid: b"d8:announce0:e",
                throttle=lambda: {},
                detail=lambda tid: (_ for _ in ()).throw(RuntimeError("network down")),
            )
            ok, msg = brush.add("999999", by="manual")
            self.assertFalse(ok)
            self.assertIn("拦截", msg)
        finally:
            brush.configure(*old_deps)

    def test_subscribe_episode_regex_and_short_title_and_zero_free(self):
        # DTS5.1 must not match as S05
        ep = subscribe._episode_info("Movie.Name.2026.1080p.BluRay.DTS5.1.x264")
        self.assertIsNone(ep["season"])
        self.assertFalse(ep["is_pack"])

        # Short ASCII title "It" must not match "Edition"
        sub = {"target": {"type": "movie", "title": "It", "year": ""}}
        matched, _ = subscribe.match_candidate_to_sub(
            {"title": "Some.Other.Movie.Special.Edition.2026.1080p"}, sub
        )
        self.assertFalse(matched)
        matched_ok, _ = subscribe.match_candidate_to_sub(
            {"title": "It.2017.1080p.BluRay.x264"}, sub
        )
        self.assertTrue(matched_ok)

        # free == 0 must fail disk space check
        old_dc = subscribe._DEPS.get("disk_choices")
        try:
            subscribe._DEPS["disk_choices"] = lambda: {
                "disks": [{"id": "d1", "label": "D1", "online": True, "writable": True, "free": 0}]
            }
            ok, msg = subscribe._check_disk_space("d1", 1024)
            self.assertFalse(ok)
            self.assertIn("剩余空间不足", msg)
        finally:
            subscribe._DEPS["disk_choices"] = old_dc

    def test_file_vault_hardlink_preserves_dst_on_failure(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "src.bin")
            dst = os.path.join(td, "dst.bin")
            with open(src, "wb") as f:
                f.write(b"new-data")
            with open(dst, "wb") as f:
                f.write(b"original-data")
            with patch("os.link", side_effect=OSError("EXDEV simulated")):
                ok = file_vault._hardlink_or_same(src, dst)
            self.assertFalse(ok)
            self.assertTrue(os.path.isfile(dst))
            with open(dst, "rb") as f:
                self.assertEqual(f.read(), b"original-data")

    def test_disk_manager_ledger_impact_and_purge(self):
        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "resources.db")
            ledger = resource_ledger.ResourceLedger(db)
            ledger.upsert_resource({
                "resource_id": "r1",
                "info_hash": "a" * 40,
                "name": "Movie1",
                "save_path": "/data/d2/downloads/Movie1",
                "vault_path": "/data/d2/.seed_vault/" + "a" * 40,
            })
            ledger.upsert_resource({
                "resource_id": "r2",
                "info_hash": "b" * 40,
                "name": "Movie2",
                "save_path": "/data/downloads/Movie2",
            })

            class FakeOrg:
                DISKS = [{"id": "d1", "root": "/data"}, {"id": "d2", "root": "/data/d2"}]
                _state = {"organized": {}}

                @staticmethod
                def disk_by_id(did):
                    for d in FakeOrg.DISKS:
                        if d["id"] == did:
                            return d
                    return None

            imp_d1 = disk_manager.inspect_disk_impact("d1", FakeOrg, ledger=ledger, state_dir=td)
            imp_d2 = disk_manager.inspect_disk_impact("d2", FakeOrg, ledger=ledger, state_dir=td)
            self.assertEqual(imp_d1["ledger_rows"], 1)
            self.assertEqual(imp_d2["ledger_rows"], 1)

            stats = disk_manager.purge_disk_records("d2", FakeOrg, ledger=ledger, delete_qb=False, state_dir=td)
            self.assertEqual(stats["ledger_removed"], 1)
            self.assertIsNone(ledger.get_resource("r1"))
            self.assertIsNotNone(ledger.get_resource("r2"))

    def test_settings_test_connection_blocks_secret_exfil_on_changed_url(self):
        with tempfile.TemporaryDirectory() as td:
            settings_store.update_settings(
                {"values": {"jellyfin_url": "http://127.0.0.1:8096", "jellyfin_api_key": "SUPER_SECRET_KEY"}},
                override_state_dir=td,
            )
            res = settings_store.test_connection(
                "jellyfin",
                {"jellyfin_url": "http://evil.example.com:8096"},
                override_state_dir=td,
            )
            self.assertFalse(res["ok"])
            self.assertIn("重新输入密钥", res["error"])

    def test_updater_rejects_invalid_target_version(self):
        updater._run_self_update_worker("2.6.0; rm -rf /")
        st = updater.get_update_status()
        self.assertEqual(st["state"], "error")
        self.assertIn("无效的目标版本号", st["message"])

    def test_hls_latest_session_and_sid_reset_quality(self):
        with hls.HLS_LOCK:
            hls.HLS_SESS.clear()
            hls.HLS_SESS["abcdef123456_0_0_0"] = {"dir": "/tmp/old", "at": 100.0}
            hls.HLS_SESS["abcdef123456_0_600_0"] = {"dir": "/tmp/new", "at": 200.0}
        got = hls._hls_sess("abcdef1234567890", 0)
        self.assertEqual(got["dir"], "/tmp/new")
        with hls.HLS_LOCK:
            hls.HLS_SESS.clear()

        with hls.SID_LOCK:
            hls.SIDS.clear()
        s1 = hls.sid_create("abcdef1234567890", 0, quality=720)
        self.assertEqual(s1["q"], 720)
        s2 = hls.sid_create("abcdef1234567890", 0, quality=0)
        self.assertEqual(s2["sid"], s1["sid"])
        self.assertEqual(s2["q"], 0)

    def test_http_client_negative_chunk_size_no_hang(self):
        self.assertFalse(_is_chunked_complete(b"-5\r\nhello\r\n0\r\n\r\n"))

    def test_mteam_account_parses_real_hourly_bonus_and_fallback(self):
        from unittest import mock
        import server

        profile_resp = {
            "username": "tester",
            "memberCount": {"uploaded": "1024", "downloaded": "512", "shareRate": "2.0", "bonus": "12345.6"},
            "memberStatus": {"warned": False},
        }
        mybonus_resp = {
            "bonus": "12345.6",
            "formulaParams": {"a": "42.5", "finalBs": "108.75"},
        }

        def fake_call(path, payload=None, **kw):
            if path == "/api/member/profile":
                return profile_resp
            if path == "/api/tracker/mybonus":
                return mybonus_resp
            return {}

        with mock.patch.object(server, "MTEAM_API_KEY", "test-key"), \
             mock.patch.object(server, "_MT_ACC", {"ts": 0.0, "data": {}}), \
             mock.patch.object(server, "_mteam_call", side_effect=fake_call):
            out = server.mteam_account(max_age=0)
            self.assertEqual(out["username"], "tester")
            self.assertEqual(out["bonus_per_hour"], 108.75)
            self.assertEqual(out["bonus_a"], 42.5)

        # Fallback when /api/tracker/mybonus fails: profile data still succeeds cleanly
        def fake_call_fail(path, payload=None, **kw):
            if path == "/api/member/profile":
                return profile_resp
            raise RuntimeError("mybonus unavailable")

        with mock.patch.object(server, "MTEAM_API_KEY", "test-key"), \
             mock.patch.object(server, "_MT_ACC", {"ts": 0.0, "data": {}}), \
             mock.patch.object(server, "_mteam_call", side_effect=fake_call_fail):
            out2 = server.mteam_account(max_age=0)
            self.assertEqual(out2["username"], "tester")
            self.assertIsNone(out2["bonus_per_hour"])
            self.assertIsNone(out2["bonus_a"])

    def test_all_tools_python_files_parse_cleanly(self):
        import ast
        import glob

        tools_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        py_files = glob.glob(os.path.join(tools_dir, "**", "*.py"), recursive=True)
        self.assertGreater(len(py_files), 20)
        for p in py_files:
            with open(p, "r", encoding="utf-8") as fh:
                ast.parse(fh.read(), filename=p)

    def test_core_modules_import_cleanly_after_cleanup(self):
        import brush
        import file_vault
        import organizer
        import pt_sites
        import server
        import streamer
        import subscribe

        self.assertTrue(callable(organizer.organized_hash_map))
        self.assertTrue(callable(server.mteam_account))
        self.assertTrue(callable(brush.status))
        self.assertTrue(callable(subscribe.list_subs))
        self.assertTrue(hasattr(file_vault, "VAULT_DIRNAME"))
        self.assertTrue(hasattr(pt_sites, "PT_REGISTRY"))
        self.assertTrue(hasattr(streamer, "H"))

    def test_streamer_resolve_sparse_downloading_and_single_file_no_enotdir(self):
        import tempfile
        from streamerlib.sources import Session

        s = object.__new__(Session)
        with tempfile.TemporaryDirectory() as td:
            # 1. Single-file downloading torrent with sparse (smaller-than-final) size on disk
            mkv = os.path.join(td, "Match.2160p.mkv")
            with open(mkv, "wb") as fh:
                fh.write(b"\x00" * 4096)
            t = {"content_path": mkv, "save_path": td, "name": "Match.2160p.mkv"}
            f_dl = {"name": "Match.2160p.mkv", "size": 10000, "progress": 0.4, "priority": 1}
            cands = s._candidates(t, f_dl)
            # Must NOT generate mkv/Match.2160p.mkv which causes ENOTDIR
            self.assertNotIn(os.path.join(mkv, "Match.2160p.mkv"), cands)
            self.assertIn(mkv + ".!qB", cands)
            self.assertEqual(s.resolve(t, [f_dl], f_dl), mkv)
            fd = s._open_verified(mkv, 10000, allow_partial=True)
            self.assertGreaterEqual(fd, 0)
            os.close(fd)
            # Completed file still requires exact size match
            f_done = {"name": "Match.2160p.mkv", "size": 10000, "progress": 1.0, "priority": 1}
            self.assertIsNone(s.resolve(t, [f_done], f_done))
            self.assertEqual(s._open_verified(mkv, 10000, allow_partial=False), -1)

            # 2. .!qB incomplete suffix resolves while downloading
            qb_file = os.path.join(td, "Anime.S01E01.mkv.!qB")
            with open(qb_file, "wb") as fh:
                fh.write(b"\x00" * 2048)
            t2 = {"content_path": os.path.join(td, "Anime.S01E01.mkv"), "save_path": td, "name": "Anime.S01E01.mkv"}
            f2 = {"name": "Anime.S01E01.mkv", "size": 8192, "progress": 0.25, "priority": 1}
            self.assertEqual(s.resolve(t2, [f2], f2), qb_file)

    def test_brush_daily_upload_limit_cap_and_midnight_reset(self):
        from unittest import mock

        class FakeQB:
            def __init__(self):
                self.up_limit = 5 * 1048576  # 5 MB/s initial user limit
                self.calls = []

            def call(self, path, data=None):
                self.calls.append((path, data))
                if path == "/api/v2/transfer/uploadLimit":
                    return str(self.up_limit)
                if path == "/api/v2/transfer/setUploadLimit":
                    self.up_limit = int((data or {}).get("limit") or 0)
                    return ""
                return ""

        fqb = FakeQB()
        gib = 1024 ** 3
        old_qb = brush._qb
        old_cfg = dict(brush._cfg)
        old_du = dict(brush._state["daily_ul"])
        try:
            brush._qb = fqb
            brush._cfg["daily_upload_limit_gb"] = 100
            brush._state["daily_ul"] = {
                "day": "",
                "today_bytes": 0,
                "last_alltime_ul": -1,
                "capped": False,
                "prev_up_limit": 0,
                "capped_at": 0,
            }
            with mock.patch.object(brush, "_save"):
                # Day 1 morning: baseline alltime_ul = 1000 GiB
                t1 = 1766365200.0  # 2025-12-22 09:00 local
                v1 = brush._daily_ul_tick(now=t1, qb_ov={"ok": True, "alltime_ul": 1000 * gib, "up_limit": fqb.up_limit})
                self.assertEqual(v1["today_gb"], 0.0)
                self.assertFalse(v1["capped"])

                # Day 1 noon: +60 GiB -> still under 100 GiB
                v2 = brush._daily_ul_tick(now=t1 + 3600, qb_ov={"ok": True, "alltime_ul": 1060 * gib, "up_limit": fqb.up_limit})
                self.assertEqual(v2["today_gb"], 60.0)
                self.assertFalse(v2["capped"])
                self.assertEqual(fqb.up_limit, 5 * 1048576)

                # Day 1 afternoon: +45 GiB (total 105 GiB >= 100 GiB) -> cap to 1 KB/s
                v3 = brush._daily_ul_tick(now=t1 + 7200, qb_ov={"ok": True, "alltime_ul": 1105 * gib, "up_limit": fqb.up_limit})
                self.assertEqual(v3["today_gb"], 105.0)
                self.assertTrue(v3["capped"])
                self.assertEqual(fqb.up_limit, 1024)
                self.assertEqual(v3["prev_up_limit"], 5 * 1048576)

                # Day 2 (next calendar day 00:01): auto-reset & restore 5 MB/s
                v4 = brush._daily_ul_tick(now=t1 + 86400, qb_ov={"ok": True, "alltime_ul": 1105 * gib, "up_limit": fqb.up_limit})
                self.assertEqual(v4["today_gb"], 0.0)
                self.assertFalse(v4["capped"])
                self.assertEqual(fqb.up_limit, 5 * 1048576)

                # Re-cap on Day 2 then clear limit to 0 -> immediately restore
                v5 = brush._daily_ul_tick(now=t1 + 86460, qb_ov={"ok": True, "alltime_ul": 1210 * gib, "up_limit": fqb.up_limit})
                self.assertTrue(v5["capped"])
                self.assertEqual(fqb.up_limit, 1024)
                brush._cfg["daily_upload_limit_gb"] = 0
                v6 = brush._daily_ul_tick(now=t1 + 86520, qb_ov={"ok": True, "alltime_ul": 1210 * gib, "up_limit": fqb.up_limit})
                self.assertFalse(v6["capped"])
                self.assertEqual(fqb.up_limit, 5 * 1048576)
        finally:
            brush._qb = old_qb
            brush._cfg.clear()
            brush._cfg.update(old_cfg)
            brush._state["daily_ul"] = old_du

    def test_brush_bonus_dl_stall_eviction_and_7d_banlist(self):
        now = 1766400000.0
        # 1. Cold-start stall: >= 15 min, <1% progress, <10 KB/s -> evict
        it1 = {"added": now - 16 * 60, "tid": "777001"}
        hit, reason = brush._is_bonus_dl_stall(it1, {"progress": 0.002, "dlspeed": 0, "state": "downloading"}, now)
        self.assertTrue(hit)
        self.assertIn("冷启动无源", reason)

        # 2. Mid-download stall: <95% progress, <20 KB/s for 30 min -> evict on 2nd check
        it2 = {"added": now - 60 * 60, "tid": "777002"}
        hit2a, _ = brush._is_bonus_dl_stall(it2, {"progress": 0.35, "dlspeed": 5 * 1024, "state": "downloading"}, now)
        self.assertFalse(hit2a)
        hit2b, reason2 = brush._is_bonus_dl_stall(it2, {"progress": 0.35, "dlspeed": 5 * 1024, "state": "downloading"}, now + 31 * 60)
        self.assertTrue(hit2b)
        self.assertIn("下载断源", reason2)

        # 3. Completed torrent (>=99.9%) with 0 speed -> NEVER evicted
        it3 = {"added": now - 5 * 3600, "tid": "777003"}
        hit3, _ = brush._is_bonus_dl_stall(it3, {"progress": 1.0, "dlspeed": 0, "state": "stalledUP"}, now)
        self.assertFalse(hit3)

        # 4. 7-day cooldown banlist
        old_ban = dict(brush._bonus_ban_slot())
        try:
            brush._bonus_ban_slot().clear()
            brush._ban_bonus_item(tid="777001", h="a" * 40, now=now)
            self.assertTrue(brush._is_bonus_banned(tid="777001", now=now + 3600))
            self.assertTrue(brush._is_bonus_banned(h="a" * 40, now=now + 3600))
            self.assertFalse(brush._is_bonus_banned(tid="777001", now=now + 8 * 86400))
        finally:
            brush._bonus_ban_slot().clear()
            brush._bonus_ban_slot().update(old_ban)

    def test_brush_err_text_translates_502_503_504(self):
        t502 = brush._err_text("normal", RuntimeError("HTTP 502"))
        t503 = brush._err_text("adult", RuntimeError("HTTP 503"))
        t504 = brush._err_text("normal", RuntimeError("HTTP 504"))
        t522 = brush._err_text("adult", RuntimeError("HTTP 522"))
        self.assertIn("HTTP 502", t502)
        self.assertIn("网关异常", t502)
        self.assertIn("HTTP 503", t503)
        self.assertIn("服务不可用", t503)
        self.assertIn("HTTP 504", t504)
        self.assertIn("网关超时", t504)
        self.assertIn("HTTP 522", t522)
        self.assertIn("Cloudflare", t522)

    def test_qb_login_accepts_v5_auth_bypass_without_cookie(self):
        from unittest import mock
        import server

        class FakeHeaders:
            def __init__(self, cookies):
                self._c = cookies

            def get_all(self, name):
                return list(self._c) if name.lower() == "set-cookie" else []

        class FakeResp:
            def __init__(self, status, body, cookies=()):
                self.status = status
                self._body = body
                self.headers = FakeHeaders(cookies)

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        qb = server.QB()
        # 1. qB 5.x Docker subnet auth bypass: 200 "Ok." without Set-Cookie
        with mock.patch.object(server.OPENER, "open", return_value=FakeResp(200, b"Ok.", [])):
            self.assertTrue(qb.login())
            self.assertTrue(qb._authed)
            self.assertEqual(qb.cookies, "")
            # _session_headers must reuse _authed without re-logging in
            hdrs = qb._session_headers()
            self.assertNotIn("Cookie", hdrs)

        # 2. qB 5.x auth bypass: 204 empty body without Set-Cookie
        qb._drop_session()
        self.assertFalse(qb._authed)
        with mock.patch.object(server.OPENER, "open", return_value=FakeResp(204, b"", [])):
            self.assertTrue(qb.login())
            self.assertTrue(qb._authed)

        # 3. Wrong password ("Fails." without Set-Cookie) must still fail
        qb._drop_session()
        with mock.patch.object(server.OPENER, "open", return_value=FakeResp(200, b"Fails.", [])):
            self.assertFalse(qb.login())
            self.assertFalse(qb._authed)

    def test_docker_qb_host_skips_windows_drive_path_mapping(self):
        from unittest import mock
        import server
        import settings_store

        with mock.patch.dict(os.environ, {"D1_ROOT": "I:/lib", "QB_PATH_MAP": "", "QB_PATH_MAP_AUTO": "1"}), \
             mock.patch.object(server, "QB_URL", "http://qbittorrent:8080"):
            self.assertEqual(server._auto_qb_path_pairs(), [])
            self.assertEqual(settings_store._expected_qb_save_path("http://qbittorrent:8080"), "/data/downloads")

    def test_brush_drop_waits_for_qb_removal_before_rm_path(self):
        from unittest import mock
        import json
        import tempfile
        import shutil
        import brush
        import organizer

        tmp_root = tempfile.mkdtemp(prefix="brush_drop_wait_")
        try:
            brush_root = os.path.join(tmp_root, "brush")
            tdir = os.path.join(brush_root, "Liao.Zhai.S01")
            os.makedirs(tdir, exist_ok=True)
            tfile = os.path.join(tdir, "ep18.mkv")
            with open(tfile, "wb") as fh:
                fh.write(b"123456")

            h = "deadbeef" * 5
            calls = []

            class FakeQB:
                def __init__(self, gone_after):
                    self.gone_after = gone_after
                    self.polls = 0

                def pause(self, hashes):
                    calls.append(("pause", list(hashes)))

                def delete_hashes(self, hashes, delete_files=True):
                    calls.append(("delete", list(hashes), delete_files))

                def call(self, path, data=None):
                    if path.startswith("/api/v2/torrents/info"):
                        self.polls += 1
                        if self.polls <= self.gone_after:
                            return json.dumps([{
                                "hash": h,
                                "name": "Liao.Zhai.S01",
                                "save_path": brush_root,
                                "content_path": tdir,
                            }])
                        return "[]"
                    return "[]"

            old_disks = list(organizer.DISKS)
            old_qb = brush._qb
            old_items = dict(brush._state["items"])
            try:
                organizer.DISKS[:] = [{"id": "d1", "root": tmp_root, "label": "D1"}]
                # Case 1: qB 异步删种 2 次轮询后才消失 → 确认消失后才兜底清理目录
                brush._qb = FakeQB(gone_after=2)  # poll 1 = _qb_info, poll 2 = still present, poll 3 = gone
                brush._state["items"][h] = {"name": "Liao.Zhai.S01", "dir": brush_root, "save_path": tdir}
                with mock.patch.object(brush, "_DROP_WAIT_TIMEOUT", 1.0), \
                     mock.patch.object(brush, "_DROP_WAIT_STEP", 0.01), \
                     mock.patch.object(brush, "_DROP_GRACE_SEC", 0.0), \
                     mock.patch.object(brush, "_save"):
                    ok = brush._drop(h, "测试竞态修复", delete_files=True)
                self.assertTrue(ok)
                self.assertEqual(calls[0][0], "pause")
                self.assertEqual(calls[1][0], "delete")
                self.assertFalse(os.path.exists(tdir))

                # Case 2: qB 超时后仍未移除任务 → 绝不抢跑删目录，防止 qB file_open I/O 报错
                os.makedirs(tdir, exist_ok=True)
                with open(tfile, "wb") as fh:
                    fh.write(b"123456")
                brush._qb = FakeQB(gone_after=999)
                brush._state["items"][h] = {"name": "Liao.Zhai.S01", "dir": brush_root, "save_path": tdir}
                with mock.patch.object(brush, "_DROP_WAIT_TIMEOUT", 0.03), \
                     mock.patch.object(brush, "_DROP_WAIT_STEP", 0.01), \
                     mock.patch.object(brush, "_DROP_GRACE_SEC", 0.0), \
                     mock.patch.object(brush, "_save"):
                    ok2 = brush._drop(h, "测试超时保护", delete_files=True)
                self.assertTrue(ok2)
                self.assertTrue(os.path.exists(tdir))
            finally:
                organizer.DISKS[:] = old_disks
                brush._qb = old_qb
                brush._state["items"].clear()
                brush._state["items"].update(old_items)
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)

    def test_brush_bonus_50_500_uses_seeders_desc_and_scores_fast_old_torrents(self):
        from datetime import datetime, timezone, timedelta
        from unittest import mock
        import brush

        self.assertEqual(brush.DEFAULTS["bonus_min_seeders"], 50)
        self.assertEqual(brush.DEFAULTS["bonus_max_seeders"], 500)

        seen_calls = []

        def fake_search(mode, page, size, sort_field="CREATED_DATE", sort_dir="DESC"):
            seen_calls.append((mode, page, size, sort_field, sort_dir))
            return []

        old_cfg = dict(brush._cfg)
        old_search = brush._search
        try:
            brush._cfg["brush_mode"] = "recycle"
            brush._cfg["recycle_goal"] = "bonus"
            brush._cfg["bonus_min_seeders"] = 50
            brush._cfg["bonus_max_seeders"] = 500
            brush._cfg["bonus_min_age_days"] = 7
            brush._cfg["size_min_gb"] = 5
            brush._cfg["size_max_gb"] = 100
            brush._MODE_CACHE.pop("normal:bonus", None)
            brush._search = fake_search
            brush._fetch_mode("normal", ttl=0)
            self.assertEqual(seen_calls[0][3:], ("SEEDERS", "DESC"))

            ts_now = datetime(2026, 12, 23, 0, 0, tzinfo=timezone(timedelta(hours=8)))
            slow_row = {
                "id": "990001",
                "name": "Slow.Old.Seed.2025",
                "size": 20 * 1024 ** 3,
                "createdDate": "2026-10-01 00:00:00",
                "_mode": "normal",
                "status": {"seeders": 25, "leechers": 0, "discount": "FREE", "discountEndTime": None},
            }
            fast_row = {
                "id": "990002",
                "name": "Fast.Old.Bonus.Seed.2025",
                "size": 20 * 1024 ** 3,
                "createdDate": "2026-10-01 00:00:00",
                "_mode": "normal",
                "status": {"seeders": 120, "leechers": 0, "discount": "FREE", "discountEndTime": None},
            }
            self.assertIsNone(brush._score(slow_row, ts_now))
            scored = brush._score(fast_row, ts_now)
            self.assertIsNotNone(scored)
            self.assertGreater(scored["bonus_per_gb"], 0.9)
        finally:
            brush._cfg.clear()
            brush._cfg.update(old_cfg)
            brush._search = old_search
            brush._MODE_CACHE.pop("normal:bonus", None)

    def test_brush_defaults_and_bonus_never_evicts_on_full_disk(self):
        from unittest import mock
        import brush

        self.assertEqual(brush.DEFAULTS["size_min_gb"], 5)
        self.assertEqual(brush.DEFAULTS["size_max_gb"], 100)
        self.assertEqual(brush.DEFAULTS["quota_ratio"], 0.75)
        self.assertEqual(brush.DEFAULTS["max_active"], 2)
        self.assertNotIn("bonus_full_action", brush.DEFAULTS)

        old_cfg = dict(brush._cfg)
        try:
            brush._cfg["brush_mode"] = "recycle"
            brush._cfg["recycle_goal"] = "bonus"
            # 刷时魔模式满盘后直接停手养老，_preempt_for_candidate 绝不淘汰老种
            self.assertFalse(brush._preempt_for_candidate(50 * 1024 ** 3))
        finally:
            brush._cfg.clear()
            brush._cfg.update(old_cfg)

    def test_pterweb_hardsub_detection(self):
        import subtitle_fetch
        lbl = subtitle_fetch.is_native_zh_or_hardsub(
            path="I:/lib/media/tv/航海王/Season 23/航海王 S23E1170.mp4",
            cat="日番",
            src="海贼王.One.Piece.1999.S01.1080p.WEB-DL.H264.AAC-PTerWEB",
        )
        self.assertEqual(lbl, "内嵌硬字")

    def test_lan_url_detection_from_qb_ifaces_and_host_header(self):
        from unittest import mock
        import json
        import server

        class FakeQB:
            def call(self, path, data=None):
                if path == "/api/v2/app/networkInterfaceList":
                    return json.dumps([
                        {"name": "singbox_tun", "value": "tun0"},
                        {"name": "vEthernet (WSL)", "value": "wsl0"},
                        {"name": "WLAN 2", "value": "wlan2"},
                        {"name": "以太网 4", "value": "eth4"},
                    ])
                if "eth4" in path:
                    return json.dumps(["fe80::1%5", "192.168.1.178"])
                if "wlan2" in path:
                    return json.dumps(["169.254.247.170"])
                return json.dumps([])

        old_cache = dict(server._LAN_IP_CACHE)
        try:
            server._LAN_IP_CACHE.update({"ip": "", "ts": 0.0})
            with mock.patch.dict(os.environ, {"HOST_LAN_IP": "", "LAN_IP": ""}), \
                 mock.patch.object(server, "QB_CLIENT", FakeQB()), \
                 mock.patch.object(server, "QB_URL", "http://host.docker.internal:39990"):
                ip, url = server._build_lan_url("127.0.0.1:44881")
                self.assertEqual(ip, "192.168.1.178")
                self.assertEqual(url, "http://192.168.1.178:44881")
                # Already accessed via LAN IP -> preserve request Host directly
                ip2, url2 = server._build_lan_url("192.168.1.99:44881")
                self.assertEqual(ip2, "192.168.1.99")
                self.assertEqual(url2, "http://192.168.1.99:44881")
        finally:
            server._LAN_IP_CACHE.clear()
            server._LAN_IP_CACHE.update(old_cache)

    def test_mteam_ratio_guard_blocks_paid_allows_free_and_respects_threshold(self):
        from unittest import mock
        import brush
        import server

        self.assertEqual(brush.DEFAULTS["min_share_ratio"], 0.3)

        old_cfg = dict(brush._cfg)
        try:
            brush._cfg["min_share_ratio"] = 0.3
            low_acc = {"ratio": 0.24, "downloaded": 50 * 1024 ** 3, "uploaded": 12 * 1024 ** 3}
            ok_acc = {"ratio": 0.85, "downloaded": 50 * 1024 ** 3, "uploaded": 42 * 1024 ** 3}
            new_acc = {"ratio": 0.0, "downloaded": 0, "uploaded": 0}

            # 1. ratio 0.24 < 0.30 + 收费种 → 必须拦截并返回 ratio_guard_blocked
            with mock.patch.object(server, "mteam_account", return_value=low_acc), \
                 mock.patch.object(server, "mteam_torrent_detail", return_value={"status": {"discount": "NORMAL"}}):
                blk = server._check_mteam_ratio_guard("12345", is_free_hint=False)
                self.assertIsNotNone(blk)
                self.assertFalse(blk["ok"])
                self.assertEqual(blk["code"], "ratio_guard_blocked")
                self.assertAlmostEqual(blk["ratio"], 0.24, places=2)
                self.assertAlmostEqual(blk["min_ratio"], 0.30, places=2)

            # 2. ratio 0.24 < 0.30 + 免费种（hint=True 或站方 detail 为 FREE）→ 永远放行
            with mock.patch.object(server, "mteam_account", return_value=low_acc):
                self.assertIsNone(server._check_mteam_ratio_guard("12345", is_free_hint=True))
            with mock.patch.object(server, "mteam_account", return_value=low_acc), \
                 mock.patch.object(server, "mteam_torrent_detail", return_value={"status": {"discount": "FREE"}}):
                self.assertIsNone(server._check_mteam_ratio_guard("12345", is_free_hint=False))

            # 3. 健康账号（ratio >= 0.30）或新号（downloaded == 0）→ 放行
            with mock.patch.object(server, "mteam_account", return_value=ok_acc):
                self.assertIsNone(server._check_mteam_ratio_guard("12345", is_free_hint=False))
            with mock.patch.object(server, "mteam_account", return_value=new_acc):
                self.assertIsNone(server._check_mteam_ratio_guard("12345", is_free_hint=False))

            # 4. 保护线设为 0（关闭）→ 放行
            brush._cfg["min_share_ratio"] = 0.0
            with mock.patch.object(server, "mteam_account", return_value=low_acc):
                self.assertIsNone(server._check_mteam_ratio_guard("12345", is_free_hint=False))
        finally:
            brush._cfg.clear()
            brush._cfg.update(old_cfg)


if __name__ == "__main__":
    unittest.main()
