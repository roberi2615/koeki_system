"""勤務時間と給与の計算(DBやFlaskに依存しない純粋な関数)"""

from datetime import datetime
from decimal import Decimal

from models import FULLTIME, PARTTIME

BREAK_START, BREAK_END = 12 * 60, 13 * 60  # 0時からの分数


def work_minutes(clock_in: datetime, clock_out: datetime) -> int:
    """休憩(12:00〜13:00)と重なる分を除いた勤務分数。秒は切り捨てる"""
    start = clock_in.hour * 60 + clock_in.minute
    end = clock_out.hour * 60 + clock_out.minute
    if end <= start:
        return 0
    overlap = max(0, min(end, BREAK_END) - max(start, BREAK_START))
    return (end - start) - overlap


def truncate_minutes(total_minutes: int, unit: int = 15) -> int:
    """unit分単位で切り捨てる(例: 50分 → 45分)"""
    return total_minutes // unit * unit


def part_pay(total_minutes: int, hourly_wage: int, unit: int = 15) -> int:
    """パートの月給。月の合計分数を15分単位で切り捨ててから時給で計算する"""
    return truncate_minutes(total_minutes, unit) * hourly_wage // 60


def holiday_allowance(employment_type: str, wage: int, holiday_days: int, holiday_minutes: int,
                      allowance_type: str, allowance_value: str, holiday_half_days: int = 0) -> int:
    """休日出勤手当。fixed: 1日あたり定額、rate: 割増率(0.25なら25%増しの増し分)

    正社員の割増率は日給が基準なので、半日扱いの日は0.5日として数える。定額は半日でも1日分
    """
    value = Decimal(allowance_value)
    if allowance_type == "fixed":
        return int(value * holiday_days)
    if employment_type == FULLTIME:
        return int(Decimal(wage) * value * (Decimal(holiday_days) - Decimal(holiday_half_days) / 2))
    return int(Decimal(wage) * value * holiday_minutes / 60)


def monthly_summary(employment_type: str, wage: int, records, allowance_type: str,
                    allowance_value: str, unit: int = 15) -> dict:
    """1か月分の勤怠記録から給与を計算する。退勤時刻が空の記録(勤務中・打刻忘れ)は数えない

    records: clock_in, clock_out, is_holiday_work, is_half_day を持つオブジェクトの並び
    """
    done = [r for r in records if r.clock_out is not None]
    minutes = [work_minutes(r.clock_in, r.clock_out) for r in done]
    total_minutes = sum(minutes)
    holiday_days = sum(1 for r in done if r.is_holiday_work)
    holiday_minutes = sum(m for r, m in zip(done, minutes) if r.is_holiday_work)

    if employment_type == PARTTIME:
        half_days = holiday_half_days = 0  # パートは時間で計算するので半日扱いは使わない
        paid_minutes = truncate_minutes(total_minutes, unit)
        base_pay = part_pay(total_minutes, wage, unit)
    else:
        half_days = sum(1 for r in done if r.is_half_day)
        holiday_half_days = sum(1 for r in done if r.is_half_day and r.is_holiday_work)
        paid_minutes = total_minutes
        # 半日扱いの日は日給の半分(1円未満切り捨て)。それ以外は短時間でも1日分(有給扱い)
        base_pay = wage * (len(done) - half_days) + wage * half_days // 2

    allowance = holiday_allowance(employment_type, wage, holiday_days, holiday_minutes,
                                  allowance_type, allowance_value, holiday_half_days)
    return {
        "work_days": len(done),
        "half_days": half_days,
        "holiday_work_days": holiday_days,
        "total_minutes": total_minutes,
        "paid_minutes": paid_minutes,
        "base_pay": base_pay,
        "holiday_allowance": allowance,
        "total_pay": base_pay + allowance,
    }
