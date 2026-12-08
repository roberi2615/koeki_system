import unittest
from datetime import datetime
from types import SimpleNamespace

from calc import break_minutes, format_hm, summarize, work_minutes


def t(hour, minute=0, day=1):
    return datetime(2026, 10, day, hour, minute)


def rec(day, start, end, holiday=False, half=False):
    """(時, 分) の組で記録を作る。end=None は退勤前"""
    return SimpleNamespace(
        clock_in=t(*start, day=day),
        clock_out=t(*end, day=day) if end else None,
        is_holiday_work=holiday,
        is_half_day=half,
    )


class WorkMinutesTest(unittest.TestCase):
    def test_full_day_deducts_break(self):
        self.assertEqual(work_minutes(t(9), t(18)), 480)  # 9時間 - 休憩60分

    def test_morning_only_no_deduction(self):
        self.assertEqual(work_minutes(t(9), t(12)), 180)

    def test_start_during_break(self):
        self.assertEqual(work_minutes(t(12, 30), t(17)), 240)  # 270分 - 重なり30分

    def test_afternoon_only_no_deduction(self):
        self.assertEqual(work_minutes(t(13), t(17)), 240)

    def test_end_during_break(self):
        self.assertEqual(work_minutes(t(11), t(12, 30)), 60)  # 90分 - 重なり30分

    def test_inside_break_is_zero(self):
        self.assertEqual(work_minutes(t(12, 10), t(12, 50)), 0)

    def test_seconds_are_ignored(self):
        self.assertEqual(work_minutes(datetime(2026, 10, 1, 9, 0, 59), datetime(2026, 10, 1, 9, 30, 1)), 30)

    def test_out_before_in_is_zero(self):
        self.assertEqual(work_minutes(t(10), t(9)), 0)


class BreakMinutesTest(unittest.TestCase):
    def test_full_day(self):
        self.assertEqual(break_minutes(t(9), t(18)), 60)

    def test_morning_only(self):
        self.assertEqual(break_minutes(t(9), t(12)), 0)

    def test_partial_overlap(self):
        self.assertEqual(break_minutes(t(12, 30), t(17)), 30)


class FormatHmTest(unittest.TestCase):
    def test_values(self):
        self.assertEqual(format_hm(480), "8:00")
        self.assertEqual(format_hm(65), "1:05")
        self.assertEqual(format_hm(0), "0:00")
        self.assertEqual(format_hm(None), "")


class SummarizeTest(unittest.TestCase):
    def test_totals_and_flags(self):
        records = [rec(1, (9, 0), (18, 0)), rec(2, (9, 0), (12, 0), half=True),
                   rec(4, (9, 0), (18, 0), holiday=True)]
        s = summarize(records)
        self.assertEqual(s["work_days"], 3)
        self.assertEqual(s["half_days"], 1)
        self.assertEqual(s["holiday_work_days"], 1)
        self.assertEqual(s["total_minutes"], 480 + 180 + 480)
        self.assertEqual(s["open_records"], 0)

    def test_minutes_are_not_rounded(self):
        records = [rec(1, (9, 0), (9, 50)), rec(2, (9, 0), (9, 50)), rec(3, (9, 0), (10, 10))]
        self.assertEqual(summarize(records)["total_minutes"], 170)

    def test_record_without_clock_out_is_counted_separately(self):
        s = summarize([rec(1, (9, 0), (18, 0)), rec(2, (9, 0), None)])
        self.assertEqual(s["work_days"], 1)
        self.assertEqual(s["total_minutes"], 480)
        self.assertEqual(s["open_records"], 1)

    def test_no_records(self):
        s = summarize([])
        self.assertEqual((s["work_days"], s["total_minutes"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
