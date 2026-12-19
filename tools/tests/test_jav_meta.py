import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS_DIR = str(Path(__file__).resolve().parents[1])
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import jav_meta


class TestJavMeta(unittest.TestCase):
    def test_extract_code_variants(self):
        self.assertEqual(jav_meta.extract_code("[1080p] SSIS-001-C.mp4"), "SSIS-001")
        self.assertEqual(jav_meta.extract_code("ipx123_uc.mkv"), "IPX-123")
        self.assertEqual(jav_meta.extract_code("FC2-PPV-1234567"), "FC2-PPV-1234567")
        self.assertEqual(jav_meta.extract_code("1PONDO-010120_001.mp4"), "1PONDO-010120-001")
        # 噪声前缀与普通片名不应误判
        self.assertIsNone(jav_meta.extract_code("HD-1080.mp4"))
        self.assertIsNone(jav_meta.extract_code("2026年6月精品国产视频合集1"))

    def test_build_and_parse_nfo_roundtrip(self):
        sample = {
            "code": "SSIS-001",
            "title": "一ヶ月間の禁欲",
            "title_full": "SSIS-001 一ヶ月間の禁欲",
            "date": "2021-01-19",
            "director": "紋℃",
            "maker": "S1 NO.1 STYLE",
            "series": "禁欲",
            "actresses": ["葵つかさ", "乙白さやか"],
            "genres": ["多P", "美少女"],
        }
        nfo_text = jav_meta.build_nfo(sample)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "movie.nfo"
            p.write_text(nfo_text, encoding="utf-8")
            parsed = jav_meta.parse_nfo(p)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["code"], "SSIS-001")
        self.assertEqual(parsed["title"], "一ヶ月間の禁欲")
        self.assertEqual(parsed["date"], "2021-01-19")
        self.assertEqual(parsed["studio"], "S1 NO.1 STYLE")
        self.assertEqual(parsed["actresses"], ["葵つかさ", "乙白さやか"])
        self.assertEqual(parsed["genres"], ["多P", "美少女"])

    def test_parse_nfo_javsp_num_format(self):
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<movie>\n'
            '  <title>JUR-568 测试标题</title>\n'
            '  <uniqueid type="num" default="true">JUR-568</uniqueid>\n'
            '  <premiered>2026-01-08</premiered>\n'
            '  <studio>マドンナ</studio>\n'
            '  <genre>巨乳</genre>\n'
            '  <genre>巨乳,单人作品,高画质</genre>\n'
            '  <actor><name>一乃あおい</name></actor>\n'
            '</movie>\n'
        )
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "movie.nfo"
            p.write_text(xml, encoding="utf-8")
            parsed = jav_meta.parse_nfo(p)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["code"], "JUR-568")
        self.assertEqual(parsed["title"], "测试标题")
        self.assertEqual(parsed["actresses"], ["一乃あおい"])
        self.assertEqual(parsed["genres"], ["巨乳"])

    def test_parse_nfo_ignores_non_jav(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "movie.nfo"
            p.write_text("<movie><title>普通电影</title></movie>", encoding="utf-8")
            self.assertIsNone(jav_meta.parse_nfo(p))

    def test_html_unescape_and_image_magic(self):
        fake_html = (
            '<h3>SSIS-001 A &amp; B &quot;Test&quot;</h3>'
            '<p><span class="header">製作商:</span> <a href="#">S1 &amp; Co</a></p>'
            '<a class="avatar-box" title="Actor &amp; 1"><span>Actor &amp; 1</span></a>'
        )
        with mock.patch.object(jav_meta, "_http_get_smart", return_value=fake_html):
            res = jav_meta.scrape_javbus("SSIS-001")
        self.assertEqual(res["title"], 'A & B "Test"')
        self.assertEqual(res["maker"], "S1 & Co")
        self.assertEqual(res["actresses"], ["Actor & 1"])

        # 图片魔数校验：拒绝 HTML 错误页，放行 JPEG/PNG
        self.assertFalse(jav_meta._is_image_bytes(b"<!DOCTYPE html><html>404</html>"))
        self.assertTrue(jav_meta._is_image_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF"))
        self.assertTrue(jav_meta._is_image_bytes(b"\x89PNG\r\n\x1a\n\x00\x00"))

    def test_negative_cache_and_refresh(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(jav_meta, "CACHE_DIR", td):
                jav_meta._NEG_CACHE.clear()
                with mock.patch.object(jav_meta, "_scrape_routed", return_value=(None, False)) as sc:
                    self.assertIsNone(jav_meta.get_meta("FAKE-999"))
                    self.assertIsNone(jav_meta.get_meta("FAKE-999"))
                    # 第二次命中负缓存，不再重复打外网
                    self.assertEqual(sc.call_count, 1)
                    # refresh=True 绕过负缓存重新抓取
                    self.assertIsNone(jav_meta.get_meta("FAKE-999", refresh=True))
                    self.assertEqual(sc.call_count, 2)

    def test_organizer_jav_actor_dir_layout(self):
        import organizer

        with tempfile.TemporaryDirectory() as td:
            dl_dir = Path(td) / "dl"
            media_dir = Path(td) / "media"
            dl_dir.mkdir()
            media_dir.mkdir()
            sample_vid = dl_dir / "SSIS-001.mp4"
            sample_vid.write_bytes(b"\x00" * (2 * 1024 * 1024))

            # 1) 有多位主角 → 落盘在 <第一主角>/<番号>/
            meta_multi = {"code": "SSIS-001", "title": "测试双女主", "actresses": ["葵つかさ", "乙白さやか"]}
            with mock.patch.object(organizer, "JAV_SCRAPE", "1"), \
                 mock.patch.object(organizer.jav_meta, "get_meta", return_value=meta_multi), \
                 mock.patch.object(organizer, "_write_jav_nfo") as wnfo, \
                 mock.patch.object(organizer, "gate_files", side_effect=lambda fs: (fs, [])), \
                 mock.patch.object(organizer, "_entry_ready", return_value=True), \
                 mock.patch.object(organizer, "cat_kind", return_value="adult"), \
                 mock.patch.object(organizer, "user_cat_media_root", return_value=str(media_dir)), \
                 mock.patch.object(organizer, "disk_media_root", return_value=str(media_dir)), \
                 mock.patch.object(organizer, "_state", {"organized": {}, "ignored": []}), \
                 mock.patch.object(organizer, "STATE_FILE", str(Path(td) / "organized.json")):
                rec = organizer.organize_entry(str(sample_vid), "adult/movies")
                self.assertIsNotNone(rec)
                self.assertTrue(rec["ok"])
                self.assertTrue(
                    os.path.normpath(rec["dest"]).endswith(os.path.join("葵つかさ", "SSIS-001")),
                    rec["dest"],
                )
                wnfo.assert_called_once()

            # 2) 无演员信息 → 落盘在 未知/<番号>/
            sample_vid2 = dl_dir / "FC2-PPV-1234567.mp4"
            sample_vid2.write_bytes(b"\x00" * (2 * 1024 * 1024))
            meta_empty = {"code": "FC2-PPV-1234567", "title": "素人无演员", "actresses": []}
            with mock.patch.object(organizer, "JAV_SCRAPE", "1"), \
                 mock.patch.object(organizer.jav_meta, "get_meta", return_value=meta_empty), \
                 mock.patch.object(organizer, "_write_jav_nfo"), \
                 mock.patch.object(organizer, "gate_files", side_effect=lambda fs: (fs, [])), \
                 mock.patch.object(organizer, "_entry_ready", return_value=True), \
                 mock.patch.object(organizer, "cat_kind", return_value="adult"), \
                 mock.patch.object(organizer, "user_cat_media_root", return_value=str(media_dir)), \
                 mock.patch.object(organizer, "disk_media_root", return_value=str(media_dir)), \
                 mock.patch.object(organizer, "_state", {"organized": {}, "ignored": []}), \
                 mock.patch.object(organizer, "STATE_FILE", str(Path(td) / "organized.json")):
                rec2 = organizer.organize_entry(str(sample_vid2), "adult/movies")
                self.assertIsNotNone(rec2)
                self.assertTrue(rec2["ok"])
                self.assertTrue(
                    os.path.normpath(rec2["dest"]).endswith(os.path.join("未知", "FC2-PPV-1234567")),
                    rec2["dest"],
                )

    def test_server_jav_match_and_context_gate(self):
        import server

        fake_meta = {
            "code": "SSIS-001",
            "title": "测试片名",
            "date": "2021-01-19",
            "actresses": ["演员A"],
            "genres": ["剧情"],
        }
        with mock.patch.object(server.jav_meta, "get_meta", return_value=fake_meta) as gm:
            with mock.patch.object(server, "JAV_SCRAPE", "1"):
                # jav=True 时命中番号走 JavBus
                res_jav = server.meta_lookup("SSIS-001.mp4", jav=True)
                self.assertEqual(res_jav["match"]["jav_code"], "SSIS-001")
                self.assertEqual(res_jav["match"]["actresses"], ["演员A"])
                self.assertEqual(gm.call_count, 1)

                # jav=False 时跳过 _jav_match（不请求 JavBus）
                with mock.patch.object(server, "_meta_cached", return_value={"match": None, "alts": [], "ts": 9e18}):
                    res_norm = server.meta_lookup("SSIS-001.mp4", jav=False)
                    self.assertIsNone(res_norm["match"])
                    self.assertEqual(gm.call_count, 1)


if __name__ == "__main__":
    unittest.main()
