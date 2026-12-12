"""ทดสอบว่านัดที่จบแล้วในไฟล์ fixtures มีสกอร์ และนัดที่ยังไม่แข่งไม่มีสกอร์"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from cache import Cache  # noqa: E402
from providers import FootballDataCsvProvider  # noqa: E402

CSV_TEXT = (
    "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG\n"
    "D1,12/12/2026,15:30,Bayern Munich,Dortmund,2,1\n"
    "D1,12/12/2026,10:00,Hamburg,Schalke 04,,\n"
)


class FixtureScoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cache = Cache(os.path.join(self.tmp, "test.sqlite3"))
        self.provider = FootballDataCsvProvider(self.cache)
        # ไม่ดึงจากอินเทอร์เน็ต: ใช้ข้อความ CSV ที่กำหนดไว้ข้างบน
        self.provider._download = lambda url, revalidate: CSV_TEXT

    def tearDown(self):
        self.cache._db.close()

    def test_finished_match_has_score_and_ft_status(self):
        rows = self.provider.fixtures("2026-12-12")
        done = next(m for m in rows if m["home"]["name"] == "Bayern Munich")
        self.assertEqual((done["hg"], done["ag"]), (2, 1))
        self.assertEqual(done["status"], "FT")

    def test_finished_match_only_in_results_file_is_added_with_score(self):
        row = {"Date": "12/12/2026", "Time": "12:00", "HomeTeam": "Leverkusen", "AwayTeam": "Mainz", "FTHG": "3", "FTAG": "0"}
        finished = self.provider._match(row, finished=True, div="D1")
        self.provider._results_div = lambda div: [finished] if div == "D1" else []
        rows = self.provider.fixtures("2026-12-12")
        lev = [m for m in rows if m["home"]["name"] == "Leverkusen"]
        self.assertEqual(len(lev), 1)
        self.assertEqual((lev[0]["hg"], lev[0]["ag"]), (3, 0))

    def test_match_in_both_files_is_listed_once(self):
        row = {"Date": "12/12/2026", "Time": "15:30", "HomeTeam": "Bayern Munich", "AwayTeam": "Dortmund", "FTHG": "2", "FTAG": "1"}
        finished = self.provider._match(row, finished=True, div="D1")
        self.provider._results_div = lambda div: [finished] if div == "D1" else []
        rows = self.provider.fixtures("2026-12-12")
        bayern = [m for m in rows if m["home"]["name"] == "Bayern Munich"]
        self.assertEqual(len(bayern), 1)
        self.assertEqual((bayern[0]["hg"], bayern[0]["ag"]), (2, 1))

    def test_upcoming_match_has_no_score(self):
        rows = self.provider.fixtures("2026-12-12")
        upcoming = next(m for m in rows if m["home"]["name"] == "Hamburg")
        self.assertIsNone(upcoming["hg"])
        self.assertIsNone(upcoming["ag"])
        self.assertEqual(upcoming["status"], "NS")

    def test_fixture_carries_has_odds_flag(self):
        for m in self.provider.fixtures("2026-12-12"):
            self.assertIn("has_odds", m)
            self.assertIsInstance(m["has_odds"], bool)


if __name__ == "__main__":
    unittest.main()
