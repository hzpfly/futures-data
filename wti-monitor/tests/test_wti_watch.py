"""Unit tests for wti_watch (stdlib unittest, no third-party deps).

Run:  python -m unittest discover -s tests -v
"""
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import wti_watch as w  # noqa: E402

CST = w.CST
# 2027-01-01 (Fri) New Year holiday -> 2026-12-31 evening has no night session
HOLIDAYS = {date(2027, 1, 1)}


def dt(day, hh, mm):
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=CST)


def make_bars(days):
    """Synthetic 15m bars (bar time = end time, close = 75 + i*0.01) for whole days."""
    bars = {}
    for day in days:
        start = datetime(day.year, day.month, day.day, tzinfo=CST)
        for i in range(1, 97):
            t_end = start + timedelta(minutes=15 * i)
            key = t_end.strftime("%Y-%m-%d %H:%M")
            c = round(75.0 + i * 0.01, 2)
            bars[key] = {"t": key, "o": c, "h": c, "l": c, "c": c, "v": 10}
    return bars


class TestCalendar(unittest.TestCase):
    def test_is_trading_day(self):
        self.assertTrue(w.is_trading_day(date(2026, 12, 31), HOLIDAYS))   # Thursday
        self.assertFalse(w.is_trading_day(date(2027, 1, 1), HOLIDAYS))    # holiday
        self.assertFalse(w.is_trading_day(date(2027, 1, 2), HOLIDAYS))    # Saturday
        self.assertFalse(w.is_trading_day(date(2027, 1, 3), HOLIDAYS))    # Sunday

    def test_night_exists(self):
        # Thursday before New Year holiday -> night session cancelled
        self.assertFalse(w.night_exists(date(2026, 12, 31), HOLIDAYS))
        # normal Thursday -> night session exists
        self.assertTrue(w.night_exists(date(2026, 12, 30), HOLIDAYS))
        # Friday night session exists (ends Saturday 02:30)
        self.assertTrue(w.night_exists(date(2026, 12, 25), HOLIDAYS))
        # holiday itself -> none
        self.assertFalse(w.night_exists(date(2027, 1, 1), HOLIDAYS))
        # Monday Jan 4 -> night exists (Tue Jan 5 is a trading day)
        self.assertTrue(w.night_exists(date(2027, 1, 4), HOLIDAYS))


class TestLookupPrice(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 12, 30)
        self.bars = {}

        def add(hh, mm, c):
            key = "%s %02d:%02d" % (self.day.isoformat(), hh, mm)
            self.bars[key] = {"t": key, "o": c, "h": c, "l": c, "c": c, "v": 1}

        add(8, 45, 78.45)
        add(9, 0, 79.00)
        add(9, 15, 79.10)
        self.times = sorted(self.bars)

    def test_exact_bar(self):
        p, approx = w.lookup_price(dt(self.day, 9, 0), self.times, self.bars)
        self.assertEqual((p, approx), (79.00, False))

    def test_approx_previous_bar(self):
        # 08:55 has no 15m bar -> use 08:45 close, flagged approx
        p, approx = w.lookup_price(dt(self.day, 8, 55), self.times, self.bars)
        self.assertEqual((p, approx), (78.45, True))

    def test_within_60min_window(self):
        p, approx = w.lookup_price(dt(self.day, 10, 15), self.times, self.bars)
        self.assertEqual((p, approx), (79.10, True))

    def test_too_far_is_missing(self):
        p, approx = w.lookup_price(dt(self.day, 11, 30), self.times, self.bars)
        self.assertEqual((p, approx), (None, False))


class TestKeyPoints(unittest.TestCase):
    def setUp(self):
        self.bars = make_bars([date(2026, 12, 30), date(2026, 12, 31)])
        self.times = sorted(self.bars)

    def test_full_day_has_15_points_in_order(self):
        kps = w.build_keypoints([date(2026, 12, 30)], self.bars, self.times, HOLIDAYS,
                                dt(date(2026, 12, 30), 16, 0))
        self.assertEqual([k["time"] for k in kps], [
            "01:00", "02:30", "08:55", "09:00", "09:30", "10:15", "10:30", "11:30",
            "13:00", "13:30", "15:00", "15:15", "20:55", "21:00", "23:00",
        ])
        self.assertTrue(all(k["price"] is not None for k in kps))
        self.assertEqual(len(kps), 15)

    def test_auction_point_is_approx_and_delta_chains(self):
        kps = w.build_keypoints([date(2026, 12, 30)], self.bars, self.times, HOLIDAYS,
                                dt(date(2026, 12, 30), 16, 0))
        k0855, k0900, k0930 = kps[2], kps[3], kps[4]
        self.assertTrue(k0855["approx"])
        self.assertAlmostEqual(k0855["price"], 75.35)   # 08:45 close (i=35)
        self.assertFalse(k0900["approx"])
        self.assertAlmostEqual(k0900["price"], 75.36)   # 09:00 close (i=36)
        self.assertAlmostEqual(k0900["delta"], 0.01)
        self.assertAlmostEqual(k0930["delta"], 0.02)
        self.assertEqual(k0900["status"], "past")

    def test_pending_status_and_holiday_eve_night_session(self):
        # 2026-12-31 is a trading day but its evening has NO night session (Jan 1 holiday)
        kps = w.build_keypoints([date(2026, 12, 31)], self.bars, self.times, HOLIDAYS,
                                dt(date(2026, 12, 31), 9, 30))
        times = [k["time"] for k in kps]
        self.assertIn("09:00", times)
        self.assertNotIn("21:00", times)
        self.assertNotIn("23:00", times)
        # early-morning rows belong to the 12-30 night session, which exists
        self.assertIn("01:00", times)
        self.assertIn("02:30", times)
        by_time = {k["time"]: k for k in kps}
        self.assertEqual(by_time["09:00"]["status"], "past")
        self.assertEqual(by_time["15:00"]["status"], "pending")

    def test_saturday_keeps_early_morning_rows_only(self):
        bars = make_bars([date(2026, 12, 25), date(2026, 12, 26)])
        kps = w.build_keypoints([date(2026, 12, 26)], bars, sorted(bars), HOLIDAYS,
                                dt(date(2026, 12, 26), 12, 0))
        self.assertEqual([k["time"] for k in kps], ["01:00", "02:30"])
        self.assertTrue(all(k["group"] == "night" for k in kps))


class TestSessionsAndPayload(unittest.TestCase):
    def test_sessions(self):
        sessions = w.build_sessions([date(2026, 12, 30), date(2026, 12, 31)], HOLIDAYS)
        kinds = [(s["kind"], s["start"]) for s in sessions]
        self.assertEqual([k for k, _ in kinds], ["day", "night", "day"])
        night = sessions[1]
        end = datetime.fromtimestamp(night["end"] / 1000, CST)
        self.assertEqual(end.strftime("%m-%d %H:%M"), "12-31 02:30")

    def test_next_fetch_time(self):
        f = lambda hh, mm: w.next_fetch_time(dt(date(2026, 12, 31), hh, mm)).strftime("%H:%M")
        self.assertEqual(f(16, 0), "16:01")
        self.assertEqual(f(16, 1), "16:16")
        self.assertEqual(f(16, 2), "16:16")
        self.assertEqual(f(16, 50), "17:01")
        self.assertEqual(f(23, 50), "00:01")

    def test_payload_notice_and_next_keypoint(self):
        bars = make_bars([date(2026, 12, 30), date(2026, 12, 31)])
        quote = {
            "source": "test", "price": 80.0, "high": 80.5, "low": 77.0, "open": 77.4,
            "prev_settle": 76.36, "change": 3.64, "pct": 4.77, "volume": 1,
            "quote_ts": dt(date(2026, 12, 31), 15, 59),
        }
        payload = w.build_payload(dt(date(2026, 12, 31), 16, 0), quote, bars, holidays=HOLIDAYS)
        meta = payload["meta"]
        self.assertEqual(meta["today"], "2026-12-31")
        self.assertTrue(meta["today_trading"])
        self.assertFalse(meta["night_exists_today"])
        self.assertIn("无夜盘", meta["notice"])
        self.assertEqual(meta["next_kp"]["dt"], "2027-01-04 08:55")
        self.assertEqual(meta["next_fetch"], "16:01")
        self.assertEqual(meta["code"], "CL00Y")
        # bar payload carries epoch ms for the chart
        self.assertTrue(all("ts" in b for b in payload["bars"]))
        # future keypoints (pending) are included for "next key point" lookup
        self.assertTrue(any(k["status"] == "pending" for k in payload["keypoints"]))

    def test_payload_holiday_notice(self):
        bars = make_bars([date(2026, 12, 30)])
        quote = {"source": "test", "price": 80.0, "high": 80.0, "low": 79.0, "open": 79.5,
                 "prev_settle": 79.0, "change": 1.0, "pct": 1.27, "volume": 1,
                 "quote_ts": dt(date(2027, 1, 1), 10, 0)}
        payload = w.build_payload(dt(date(2027, 1, 1), 10, 0), quote, bars, holidays=HOLIDAYS)
        meta = payload["meta"]
        self.assertFalse(meta["today_trading"])
        self.assertIn("非中国期货交易日", meta["notice"])
        self.assertEqual(meta["next_kp"]["dt"], "2027-01-04 08:55")


class TestSessionOpen(unittest.TestCase):
    def test_day_session_and_lunch_break(self):
        day = date(2026, 12, 31)  # Thursday, trading day
        self.assertTrue(w.session_open(dt(day, 9, 0), HOLIDAYS))
        self.assertTrue(w.session_open(dt(day, 11, 30), HOLIDAYS))
        self.assertFalse(w.session_open(dt(day, 11, 45), HOLIDAYS))  # lunch
        self.assertFalse(w.session_open(dt(day, 12, 30), HOLIDAYS))
        self.assertTrue(w.session_open(dt(day, 13, 1), HOLIDAYS))
        self.assertTrue(w.session_open(dt(day, 15, 15), HOLIDAYS))
        self.assertFalse(w.session_open(dt(day, 15, 30), HOLIDAYS))
        self.assertFalse(w.session_open(dt(day, 8, 30), HOLIDAYS))

    def test_night_session_evening_and_tail(self):
        # 2026-12-30 (Wed) evening night session exists -> 00:00-02:30 on 12-31 belongs to it
        self.assertTrue(w.session_open(dt(date(2026, 12, 30), 21, 0), HOLIDAYS))
        self.assertTrue(w.session_open(dt(date(2026, 12, 31), 1, 0), HOLIDAYS))
        self.assertTrue(w.session_open(dt(date(2026, 12, 31), 2, 30), HOLIDAYS))
        self.assertFalse(w.session_open(dt(date(2026, 12, 31), 2, 45), HOLIDAYS))
        self.assertFalse(w.session_open(dt(date(2026, 12, 30), 18, 0), HOLIDAYS))

    def test_holiday_eve_has_no_night_session(self):
        # 2026-12-31 evening: next day Jan 1 holiday -> no night session
        self.assertFalse(w.session_open(dt(date(2026, 12, 31), 21, 0), HOLIDAYS))
        self.assertFalse(w.session_open(dt(date(2027, 1, 1), 1, 0), HOLIDAYS))
        # Jan 1 itself is a holiday -> no day session
        self.assertFalse(w.session_open(dt(date(2027, 1, 1), 10, 0), HOLIDAYS))

    def test_friday_night_spills_into_saturday_and_monday_has_no_tail(self):
        self.assertTrue(w.session_open(dt(date(2026, 12, 25), 21, 0), HOLIDAYS))   # Friday evening
        self.assertTrue(w.session_open(dt(date(2026, 12, 26), 1, 30), HOLIDAYS))   # Saturday early morning
        self.assertFalse(w.session_open(dt(date(2026, 12, 26), 10, 0), HOLIDAYS))  # Saturday day
        self.assertFalse(w.session_open(dt(date(2026, 12, 27), 21, 0), HOLIDAYS))  # Sunday evening
        self.assertFalse(w.session_open(dt(date(2027, 1, 4), 1, 0), HOLIDAYS))     # Monday early morning
        self.assertTrue(w.session_open(dt(date(2027, 1, 4), 9, 30), HOLIDAYS))


if __name__ == "__main__":
    unittest.main()
