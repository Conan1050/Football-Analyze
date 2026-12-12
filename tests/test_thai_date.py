"""ทดสอบการแปลงวันที่เป็นไทย (analysis.thai_date)"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from analysis import thai_date  # noqa: E402


class ThaiDateTests(unittest.TestCase):
    def test_iso_date_becomes_thai_buddhist_year(self):
        self.assertEqual(thai_date("2026-12-06"), "6 ธ.ค. 2569")

    def test_http_date_converted_to_bangkok_time(self):
        # 23:29 GMT ของวันที่ 7 = 06:29 น. ของวันที่ 8 เวลาไทย
        self.assertEqual(thai_date("Mon, 07 Dec 2026 23:29:00 GMT", with_time=True), "8 ธ.ค. 2569 06:29 น.")

    def test_unreadable_value_is_returned_unchanged(self):
        self.assertEqual(thai_date("ไม่ใช่วันที่"), "ไม่ใช่วันที่")

    def test_empty_value_returns_none(self):
        self.assertIsNone(thai_date(None))
        self.assertIsNone(thai_date(""))

    def test_no_english_month_names_remain(self):
        out = thai_date("Mon, 07 Dec 2026 23:29:00 GMT", with_time=True)
        for word in ("Dec", "GMT", "Mon"):
            self.assertNotIn(word, out)


if __name__ == "__main__":
    unittest.main()
