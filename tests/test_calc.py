import unittest
from datetime import datetime
from types import SimpleNamespace

from calc import holiday_allowance, monthly_summary, part_pay, work_minutes
from models import FULLTIME, PARTTIME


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


class PartPayTest(unittest.TestCase):
    def test_truncate_to_15_minutes(self):
        self.assertEqual(part_pay(50, 1200), 900)  # 45分 × 1200円/60

    def test_less_than_15_minutes_is_zero(self):
        self.assertEqual(part_pay(14, 1200), 0)

    def test_exact_unit(self):
        self.assertEqual(part_pay(480, 1000), 8000)


class HolidayAllowanceTest(unittest.TestCase):
    def test_fixed_per_day(self):
        self.assertEqual(holiday_allowance(FULLTIME, 10000, 2, 960, "fixed", "1000"), 2000)

    def test_rate_fulltime_uses_daily_wage(self):
        self.assertEqual(holiday_allowance(FULLTIME, 10000, 2, 960, "rate", "0.25"), 5000)

    def test_rate_parttime_uses_minutes(self):
        self.assertEqual(holiday_allowance(PARTTIME, 1200, 1, 240, "rate", "0.25"), 1200)  # 4時間×1200×0.25


class MonthlySummaryTest(unittest.TestCase):
    def test_parttime_month_total_is_truncated(self):
        # 日ごとに切り捨てると 45+45+60=150分になるが、月合計170分を切り捨てて165分にする
        records = [rec(1, (9, 0), (9, 50)), rec(2, (9, 0), (9, 50)), rec(3, (9, 0), (10, 10))]
        s = monthly_summary(PARTTIME, 1200, records, "fixed", "0")
        self.assertEqual(s["total_minutes"], 170)
        self.assertEqual(s["paid_minutes"], 165)
        self.assertEqual(s["base_pay"], 3300)

    def test_fulltime_counts_days_including_half_day(self):
        records = [rec(1, (9, 0), (18, 0)), rec(2, (9, 0), (12, 0)), rec(3, (9, 0), (18, 0))]
        s = monthly_summary(FULLTIME, 10000, records, "fixed", "0")
        self.assertEqual(s["work_days"], 3)
        self.assertEqual(s["base_pay"], 30000)

    def test_fulltime_half_day_pays_half(self):
        records = [rec(1, (9, 0), (18, 0)), rec(2, (9, 0), (12, 0), half=True)]
        s = monthly_summary(FULLTIME, 10000, records, "fixed", "0")
        self.assertEqual(s["work_days"], 2)
        self.assertEqual(s["half_days"], 1)
        self.assertEqual(s["base_pay"], 15000)

    def test_half_day_odd_wage_is_truncated(self):
        s = monthly_summary(FULLTIME, 9999, [rec(1, (9, 0), (12, 0), half=True)], "fixed", "0")
        self.assertEqual(s["base_pay"], 4999)

    def test_parttime_ignores_half_day(self):
        s = monthly_summary(PARTTIME, 1200, [rec(1, (9, 0), (12, 0), half=True)], "fixed", "0")
        self.assertEqual(s["half_days"], 0)
        self.assertEqual(s["base_pay"], 3600)

    def test_half_day_holiday_rate_allowance_is_half(self):
        records = [rec(4, (9, 0), (12, 0), holiday=True, half=True)]
        s = monthly_summary(FULLTIME, 10000, records, "rate", "0.25")
        self.assertEqual(s["base_pay"], 5000)
        self.assertEqual(s["holiday_allowance"], 1250)

    def test_half_day_holiday_fixed_allowance_is_full(self):
        records = [rec(4, (9, 0), (12, 0), holiday=True, half=True)]
        s = monthly_summary(FULLTIME, 10000, records, "fixed", "1000")
        self.assertEqual(s["holiday_allowance"], 1000)

    def test_record_without_clock_out_is_ignored(self):
        records = [rec(1, (9, 0), (18, 0)), rec(2, (9, 0), None)]
        s = monthly_summary(FULLTIME, 10000, records, "fixed", "0")
        self.assertEqual(s["work_days"], 1)

    def test_holiday_allowance_added_to_total(self):
        records = [rec(1, (9, 0), (18, 0)), rec(4, (9, 0), (18, 0), holiday=True)]
        s = monthly_summary(FULLTIME, 10000, records, "fixed", "1000")
        self.assertEqual(s["holiday_work_days"], 1)
        self.assertEqual(s["total_pay"], 21000)


if __name__ == "__main__":
    unittest.main()
