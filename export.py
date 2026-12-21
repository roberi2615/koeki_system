"""データ出力(明細・集計)。給与ソフト(JDL IBEX給与II)への取込用

取込フォーマットが未確認のため、出力する列・並び順・見出し・表記を「出力形式」として設定で変えられるようにする。
出力形式は settings テーブルの export_format に JSON で保存する(未設定なら DEFAULT_FORMAT)。
"""

import csv
import io
import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import calc

# ---------- 選べる表記 ----------

ENCODINGS = {"cp932": "Shift_JIS", "utf-8-sig": "UTF-8(BOM付き)"}
DATE_FORMATS = {"%Y/%m/%d": "2026/10/01", "%Y-%m-%d": "2026-10-01", "%Y%m%d": "20261001"}
CLOCK_FORMATS = {"HH:MM": "09:05", "H:MM": "9:05", "HHMM": "0905"}
DURATION_UNITS = {"hm": "時:分(8:30)", "minutes": "分(510)", "decimal": "時間の小数(8.50)"}
FLAG_STYLES = {"1/0": ("1", "0"), "○/": ("○", ""), "あり/": ("あり", "")}

# ---------- 出力できる列 ----------
# key: (既定の見出し, 種類)。種類で表記の決め方が変わる
#   date: 日付形式 / clock: 時刻形式 / duration: 列ごとの単位 / flag: フラグの表記 / text, number: そのまま

DETAIL_COLUMNS = {
    "employee_code": ("社員番号", "text"),
    "name": ("氏名", "text"),
    "employment": ("雇用区分", "text"),
    "date": ("日付", "date"),
    "weekday": ("曜日", "text"),
    "clock_in": ("出勤時刻", "clock"),
    "clock_out": ("退勤時刻", "clock"),
    "break": ("休憩時間", "duration"),
    "work": ("勤務時間", "duration"),
    "half_day": ("半日", "flag"),
    "holiday": ("休日出勤", "flag"),
    "note": ("備考", "text"),
    "edited": ("修正有無", "flag"),
}
SUMMARY_COLUMNS = {
    "employee_code": ("社員番号", "text"),
    "name": ("氏名", "text"),
    "employment": ("雇用区分", "text"),
    "period_start": ("期間開始", "date"),
    "period_end": ("期間終了", "date"),
    "work_days": ("出勤日数", "number"),
    "half_days": ("半日日数", "number"),
    "holiday_days": ("休日出勤日数", "number"),
    "total": ("合計勤務時間", "duration"),
}
COLUMNS = {"detail": DETAIL_COLUMNS, "summary": SUMMARY_COLUMNS}


def _col(kind: str, key: str, unit: str | None = None) -> dict:
    c = {"key": key, "header": COLUMNS[kind][key][0]}
    if COLUMNS[kind][key][1] == "duration":
        c["unit"] = unit or "hm"
    return c


# 最低限の初期値。給与ソフトへの取込に要りそうな列だけにする(氏名は確認用)
DEFAULT_FORMAT = {
    "encoding": "cp932",
    "header_row": True,
    "date_format": "%Y/%m/%d",
    "clock_format": "HH:MM",
    "flag_style": "1/0",
    "detail": [_col("detail", k) for k in
               ("employee_code", "name", "date", "clock_in", "clock_out", "break", "work", "half_day", "holiday")],
    "summary": [_col("summary", k) for k in
                ("employee_code", "name", "work_days", "half_days", "holiday_days", "total")],
}


def load_format(text: str | None) -> dict:
    """保存されたJSONを読み、足りない値や不正な値は初期値で補う"""
    try:
        saved = json.loads(text) if text else {}
    except ValueError:
        saved = {}
    if not isinstance(saved, dict):
        saved = {}
    fmt = {}
    for name, choices in (("encoding", ENCODINGS), ("date_format", DATE_FORMATS),
                          ("clock_format", CLOCK_FORMATS), ("flag_style", FLAG_STYLES)):
        fmt[name] = saved.get(name) if saved.get(name) in choices else DEFAULT_FORMAT[name]
    fmt["header_row"] = bool(saved.get("header_row", DEFAULT_FORMAT["header_row"]))
    for kind in COLUMNS:
        cols = []
        for c in saved.get(kind) or []:
            if not isinstance(c, dict) or c.get("key") not in COLUMNS[kind]:
                continue
            col = _col(kind, c["key"], c.get("unit") if c.get("unit") in DURATION_UNITS else None)
            col["header"] = str(c.get("header") or col["header"])
            cols.append(col)
        fmt[kind] = cols or [dict(c) for c in DEFAULT_FORMAT[kind]]
    return fmt


def dump_format(fmt: dict) -> str:
    return json.dumps(fmt, ensure_ascii=False)


# ---------- 値の表記 ----------

def format_duration(minutes: int | None, unit: str) -> str:
    if minutes is None:
        return ""
    if unit == "minutes":
        return str(minutes)
    if unit == "decimal":  # 表記のための換算(8:20 → 8.33)。勤務分数そのものは丸めない
        return str((Decimal(minutes) / 60).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    return calc.format_hm(minutes)


def format_clock(t, style: str) -> str:
    if t is None:
        return ""
    if style == "H:MM":
        return f"{t.hour}:{t.minute:02d}"
    if style == "HHMM":
        return t.strftime("%H%M")
    return t.strftime("%H:%M")


def format_value(value, col: dict, kind: str, fmt: dict) -> str:
    col_type = COLUMNS[kind][col["key"]][1]
    if col_type == "date":
        return value.strftime(fmt["date_format"])
    if col_type == "clock":
        return format_clock(value, fmt["clock_format"])
    if col_type == "duration":
        return format_duration(value, col["unit"])
    if col_type == "flag":
        yes, no = FLAG_STYLES[fmt["flag_style"]]
        return yes if value else no
    return "" if value is None else str(value)


# ---------- 行の組み立て ----------

def detail_values(r, edited_ids: set[int]) -> dict:
    """1日1人分の値(表記する前)。退勤が空の日は時間の値を None にする"""
    done = r.clock_out is not None
    return {
        "employee_code": r.user.employee_code or "",
        "name": r.user.name,
        "employment": r.user.employment_label,
        "date": r.work_date,
        "weekday": "月火水木金土日"[r.work_date.weekday()],
        "clock_in": r.clock_in,
        "clock_out": r.clock_out,
        "break": calc.break_minutes(r.clock_in, r.clock_out) if done else None,
        "work": calc.work_minutes(r.clock_in, r.clock_out) if done else None,
        "half_day": r.is_half_day,
        "holiday": r.is_holiday_work,
        "note": r.note or "",
        "edited": r.id in edited_ids,
    }


def summary_values(user, records, start: date, last: date) -> dict:
    s = calc.summarize(records)
    return {
        "employee_code": user.employee_code or "",
        "name": user.name,
        "employment": user.employment_label,
        "period_start": start,
        "period_end": last,
        "work_days": s["work_days"],
        "half_days": s["half_days"],
        "holiday_days": s["holiday_work_days"],
        "total": s["total_minutes"],
    }


def typed_value(value, col: dict, kind: str, fmt: dict):
    """Excel用。日数と、単位が「分」「時間の小数」の時間は数値のまま(足し算できるように)、それ以外は文字列"""
    col_type = COLUMNS[kind][col["key"]][1]
    if col_type == "number":
        return value
    if col_type == "duration" and value is not None and col["unit"] in ("minutes", "decimal"):
        return int(value) if col["unit"] == "minutes" else float(format_duration(value, "decimal"))
    return format_value(value, col, kind, fmt)


def build_table(kind: str, values: list[dict], fmt: dict, typed: bool = False) -> tuple[list[str], list[list]]:
    """(見出し, 行) を出力形式に合わせて作る。typed=True なら数値の列を数値で返す(Excel用)"""
    cols = fmt[kind]
    conv = typed_value if typed else format_value
    header = [c["header"] for c in cols]
    rows = [[conv(v[c["key"]], c, kind, fmt) for c in cols] for v in values]
    return header, rows


def to_csv(header: list[str] | None, rows: list[list], encoding: str) -> bytes:
    """CSVのバイト列。header=None なら見出し行なし。Shift_JISにない文字(絵文字など)は「?」に置き換える"""
    if encoding not in ENCODINGS:
        encoding = "utf-8-sig"
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\r\n")
    if header is not None:
        writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue().encode(encoding, errors="replace")


def to_xlsx(sheets: list[tuple[str, list[str], list[list]]]) -> bytes:
    """Excel(.xlsx)のバイト列。sheets: (シート名, 見出し, 行) の並び。見出し行は常に出し、1行目を固定する

    文字列のセルは文字列として書く(社員番号 0001 や 09:00 が数値・時刻に変わらないように)
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    for title, header, rows in sheets:
        ws = wb.create_sheet(title)
        ws.append(header)
        for cell in ws[1]:
            cell.data_type = "s"
            cell.font = Font(bold=True)
            cell.fill = PatternFill("solid", fgColor="DDEBF7")
        for row in rows:
            ws.append(row)
        for cell in (c for r in ws.iter_rows(min_row=2) for c in r):
            if isinstance(cell.value, str):
                cell.number_format = "@"
                cell.data_type = "s"  # 備考が「=」で始まっても数式として扱わない
        for i, h in enumerate(header, start=1):
            width = max([len(str(h))] + [len(str(r[i - 1])) for r in rows if r[i - 1] is not None])
            ws.column_dimensions[get_column_letter(i)].width = min(40, width * 2 + 2)  # 全角を見込んで2倍
        ws.freeze_panes = "A2"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
