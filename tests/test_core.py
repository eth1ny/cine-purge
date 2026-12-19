import unittest
from unittest.mock import AsyncMock, patch
from fastapi.testclient import TestClient

from cine_purge.alist_client import _is_episode_folder, _is_video_file
from cine_purge.db import get_conn
from cine_purge.ratings.matcher import _pick_best_or_candidates, compute_combined_score
from cine_purge.server import app
from cine_purge.title_parser import parse_media_name


class TestCinePurgeCore(unittest.TestCase):
    def test_title_parser_multilingual(self):
        p = parse_media_name("Undo 爱的捆绑 1994.mkv", [], is_dir=False)
        self.assertEqual(p.year, 1994)
        self.assertIn("爱的捆绑", p.zh_queries)
        self.assertIn("Undo", p.foreign_queries)

    def test_title_parser_episode_fallback_to_parent(self):
        p = parse_media_name("08.mp4", ["黄金神威", "ゴールデンカムイ 黄金神威 2024"], is_dir=False)
        self.assertEqual(p.year, 2024)
        self.assertTrue(any("黄金神威" in q for q in p.all_queries))

    def test_title_parser_no_short_english_false_positive(self):
        p = parse_media_name("宝宝刺客everyday01中字.mp4", ["ベイビーわるきゅーれ エブリデイ! 辣妹刺客everyday 2024"], is_dir=False)
        self.assertNotIn("everyday", [q.lower() for q in p.foreign_queries])

    def test_combined_score_two_platforms(self):
        self.assertEqual(compute_combined_score(6.0, 8.0), 7.2)  # 0.6*8 + 0.4*6 = 7.2
        self.assertEqual(compute_combined_score(6.2, None), 6.2)
        self.assertEqual(compute_combined_score(None, 7.5), 7.5)
        self.assertIsNone(compute_combined_score(None, None))

    def test_episode_folder_grouping(self):
        self.assertTrue(_is_episode_folder(["宝宝刺客everyday01中字.mp4", "宝宝刺客everyday02中字.mp4", "宝宝刺客everyday03中字.mp4"]))
        self.assertTrue(_is_episode_folder(["xxxxxxxxxxx01.mkv", "xxxxxxxxxxx02.mkv"]))
        self.assertTrue(_is_episode_folder(["第1集.mp4", "第2集.mp4"]))
        self.assertFalse(_is_episode_folder(["辣妹刺客 2021.mp4", "辣妹刺客2 2023.mp4"]))

    def test_obfuscated_video_and_archives(self):
        self.assertTrue(_is_video_file("secret.mp41"))
        self.assertTrue(_is_video_file("hidden.mkv1"))
        self.assertTrue(_is_video_file("RareFilm.2019.rar"))
        self.assertTrue(_is_video_file("RareFilm.2019.part1.rar"))
        self.assertFalse(_is_video_file("RareFilm.2019.part2.rar"))
        self.assertFalse(_is_video_file("random_archive.rar"))

    def test_conservative_matching_and_non_cinema_guard(self):
        p = parse_media_name("Rep-address.mp4", ["Memory. Taylor Swift Concerts 2018. Arlington, TX 现场留念"], is_dir=False)
        self.assertTrue(p.is_non_cinema)
        best, _ = _pick_best_or_candidates(
            [{"platform": "imdb", "id": "tt777", "title": "Killer in Red", "year": 2018, "type": "movie"}],
            ["Rep address"],
            2018,
        )
        self.assertIsNone(best)

    def test_tv_type_preference(self):
        cands = [
            {"platform": "imdb", "id": "tt1", "title": "Crybaby", "year": 2018, "type": "movie"},
            {"platform": "imdb", "id": "tt2", "title": "Devilman: Crybaby", "year": 2018, "type": "tvMiniSeries"},
        ]
        best, _ = _pick_best_or_candidates(cands, ["Crybaby"], 2018, media_type_hint="tv")
        self.assertIsNotNone(best)
        self.assertEqual(best["id"], "tt2")  # Picks tvMiniSeries "Devilman: Crybaby" over movie "Crybaby"

    def test_strict_year_reject_and_bilingual_cross_check(self):
        # 2020 file MUST reject 2019 candidate even with identical title
        wrong_yr = [{"platform": "imdb", "id": "tt_old", "title": "Las Niñas", "year": 2019, "type": "movie"}]
        best_wrong, _ = _pick_best_or_candidates(wrong_yr, ["Las niñas", "女生们"], 2020)
        self.assertIsNone(best_wrong)

        # Bilingual cross-verification accepts exact 2020 match
        right_yr = [{"platform": "douban", "id": "db_2020", "title": "女生们", "sub_title": "Las niñas", "year": 2020, "type": "movie"}]
        best_right, _ = _pick_best_or_candidates(
            right_yr, ["Las niñas", "女生们"], 2020, zh_queries=["女生们"], foreign_queries=["Las niñas"]
        )
        self.assertIsNotNone(best_right)
        self.assertEqual(best_right["id"], "db_2020")

    def test_numbered_prefix_no_pure_number_query(self):
        p = parse_media_name("25.蜡笔小新：宇宙人来袭 2017 国日粤.mkv", [], is_dir=False)
        self.assertEqual(p.year, 2017)
        self.assertNotIn("25", p.all_queries)
        self.assertEqual(p.foreign_queries, [])
        self.assertTrue(any("蜡笔小新" in q for q in p.zh_queries))

    def test_mixed_pinyin_and_pure_pinyin_matching(self):
        # Mixed CJK + pinyin ("黑客di国", "黑客D国") and pure pinyin ("heikediguo")
        p1 = parse_media_name("黑客di国 1999.mp4", [], is_dir=False)
        self.assertTrue(p1.has_mixed_pinyin)
        self.assertIn("heikediguo", p1.pinyin_queries)
        self.assertIn("黑客", p1.zh_queries)

        cands = [
            {"platform": "douban", "id": "db_matrix", "title": "黑客帝国", "sub_title": "The Matrix", "year": 1999, "type": "movie"},
            {"platform": "douban", "id": "db_other", "title": "无关电影", "year": 1999, "type": "movie"},
        ]
        best1, _ = _pick_best_or_candidates(cands, p1.all_queries, 1999, pinyin_queries=p1.pinyin_queries)
        self.assertIsNotNone(best1)
        self.assertEqual(best1["id"], "db_matrix")

        p2 = parse_media_name("黑客D国 1999.mp4", [], is_dir=False)
        best2, _ = _pick_best_or_candidates(cands, p2.all_queries, 1999, pinyin_queries=p2.pinyin_queries)
        self.assertIsNotNone(best2)
        self.assertEqual(best2["id"], "db_matrix")

        p3 = parse_media_name("heikediguo 1999.mkv", [], is_dir=False)
        best3, _ = _pick_best_or_candidates(cands, p3.all_queries, 1999, pinyin_queries=p3.pinyin_queries)
        self.assertIsNotNone(best3)
        self.assertEqual(best3["id"], "db_matrix")

    def test_api_status_and_items(self):
        with TestClient(app) as client:
            st = client.get("/api/status")
            self.assertEqual(st.status_code, 200)
            data = st.json()
            self.assertIn("tmdb_configured", data)
            self.assertIn("omdb_configured", data)

            items = client.get("/api/items?sort=rating_asc&limit=5")
            self.assertEqual(items.status_code, 200)
            self.assertIn("items", items.json())

    def test_purge_trash_mocked(self):
        test_id = "test_mock_purge_001"
        with get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO media_items(id, source, root_path, full_path, display_name, match_status) VALUES (?, 'alist', '/Aliyun', '/Aliyun/Movies/BadMovie.mkv', 'BadMovie.mkv', 'matched')",
                (test_id,),
            )
        try:
            with patch("cine_purge.alist_client.AListReadOnlyClient.mkdir", new_callable=AsyncMock) as mock_mkdir, \
                 patch("cine_purge.alist_client.AListReadOnlyClient.move_items", new_callable=AsyncMock) as mock_move:
                with TestClient(app) as client:
                    res = client.post("/api/alist/purge", json={"ids": [test_id], "mode": "trash"})
                    self.assertEqual(res.status_code, 200)
                    data = res.json()
                    self.assertEqual(data["succeeded_count"], 1)
                    mock_mkdir.assert_awaited_once_with("/Aliyun/_cine_purge_trash")
                    mock_move.assert_awaited_once_with("/Aliyun/Movies", "/Aliyun/_cine_purge_trash", ["BadMovie.mkv"])
        finally:
            with get_conn() as conn:
                conn.execute("DELETE FROM media_items WHERE id = ?", (test_id,))


if __name__ == "__main__":
    unittest.main()
