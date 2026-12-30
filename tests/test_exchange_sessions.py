"""Offline exchange session regression tests; no quote requests."""
import sys
import unittest
from pathlib import Path
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import quotes
import market_quotes


def dt(value, zone="Asia/Seoul"):
    return datetime.fromisoformat(value).replace(tzinfo=ZoneInfo(zone))


class ExchangeSessionsTest(unittest.TestCase):
    def test_krx_year_end(self):
        self.assertTrue(quotes._is_open("KRX", dt("2026-12-30T10:10")))
        self.assertFalse(quotes._is_open("KRX", dt("2026-12-31T10:10")))
        self.assertFalse(quotes._is_open("KRX", dt("2027-01-01T10:10")))

    def test_late_open(self):
        self.assertFalse(quotes._is_open("KRX", dt("2027-01-04T09:59")))
        self.assertTrue(quotes._is_open("KRX", dt("2027-01-04T10:00")))
        self.assertTrue(quotes._is_open("KRX", dt("2027-01-04T15:30")))
        self.assertFalse(quotes._is_open("KRX", dt("2027-01-04T15:31")))
        self.assertTrue(quotes._is_open("KRX", dt("2027-01-05T09:00")))

    def test_us_local_time(self):
        self.assertTrue(quotes._is_open("US", dt("2026-12-31T09:30", "America/New_York")))
        self.assertFalse(quotes._is_open("US", dt("2027-01-01T23:31")))
        self.assertTrue(quotes._is_open("US", dt("2027-01-04T23:30")))

    def test_tick_uses_same_session_rule(self):
        now = dt("2027-01-04T10:05")
        self.assertFalse(market_quotes.valid_tick("005930.KS", dt("2027-01-04T09:59"), now, True))
        self.assertTrue(market_quotes.valid_tick("005930.KS", dt("2027-01-04T10:00"), now, True))
        self.assertFalse(market_quotes.valid_tick("005930.KS", dt("2026-12-31T10:00"), now, False))
        self.assertTrue(market_quotes.valid_tick("005930.KS", dt("2026-12-30T15:30"), now, False))
        self.assertFalse(market_quotes.valid_tick("SPY", dt("2027-01-01T23:31"), dt("2027-01-04T23:35"), False))

    def test_fx_unchanged(self):
        for value in ["2026-12-31T10:10", "2027-01-01T10:10", "2027-01-04T09:59"]:
            self.assertTrue(quotes._is_open("FX", dt(value)))
        self.assertFalse(quotes._is_open("FX", dt("2027-01-03T12:00")))

    @patch.object(market_quotes, "yahoo_points", return_value={})
    @patch.object(market_quotes, "naver_points", return_value={})
    def test_prior_close_state(self, _naver, _yahoo):
        daily = {"005930.KS": 100.0}
        for value, expected in [("2026-12-31T10:10", "ok"),
                                ("2027-01-04T09:59", "ok"),
                                ("2027-01-04T10:00", "awaiting")]:
            result = market_quotes.fetch_points(list(daily), daily=daily, now=dt(value))
            self.assertEqual(result["005930.KS"]["quote_state"], expected)


if __name__ == "__main__":
    unittest.main()
