"""勤務時間の計算(DBやFlaskに依存しない純粋な関数)

給与計算はシステムでは行わない。勤務時間は分単位のまま扱い、端数の丸めもしない。
"""

from datetime import datetime

BREAK_START, BREAK_END = 12 * 60, 13 * 60  # 0時からの分数


def _minutes_of_day(t: datetime) -> int:
    return t.hour * 60 + t.minute  # 秒は切り捨てる


def break_minutes(clock_in: datetime, clock_out: datetime) -> int:
    """勤務時間と休憩(12:00〜13:00)が重なる分数。この分だけ控除する"""
    start, end = _minutes_of_day(clock_in), _minutes_of_day(clock_out)
    if end <= start:
        return 0
    return max(0, min(end, BREAK_END) - max(start, BREAK_START))


def work_minutes(clock_in: datetime, clock_out: datetime) -> int:
    """休憩と重なる分を除いた勤務分数"""
    start, end = _minutes_of_day(clock_in), _minutes_of_day(clock_out)
    if end <= start:
        return 0
    return (end - start) - break_minutes(clock_in, clock_out)


def format_hm(minutes: int | None) -> str:
    """480 → "8:00"。None は空文字"""
    if minutes is None:
        return ""
    return f"{minutes // 60}:{minutes % 60:02d}"


def summarize(records) -> dict:
    """勤怠記録の集計。退勤時刻が空の記録(勤務中・打刻忘れ)は日数・時間に数えず、件数だけ返す

    records: clock_in, clock_out, is_holiday_work, is_half_day を持つオブジェクトの並び
    """
    done = [r for r in records if r.clock_out is not None]
    return {
        "work_days": len(done),
        "half_days": sum(1 for r in done if r.is_half_day),
        "holiday_work_days": sum(1 for r in done if r.is_holiday_work),
        "total_minutes": sum(work_minutes(r.clock_in, r.clock_out) for r in done),
        "open_records": len(records) - len(done),
    }
