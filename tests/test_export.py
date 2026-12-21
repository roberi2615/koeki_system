"""データ出力のテスト。一時ファイルのDBを使い、画面(Flask)経由で確認する"""

import csv
import io
import os
import tempfile
import unittest
from datetime import date, datetime

_db_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # WindowsではDBファイルが使用中で消せないことがある
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_db_dir.name, "test.db")

import export  # noqa: E402
from app import app  # noqa: E402  環境変数を設定してから読み込む
from models import FULLTIME, PARTTIME, ROLE_ADMIN, RecordEdit, Setting, TimeRecord, User, db  # noqa: E402


def read_csv(data: bytes, encoding: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode(encoding))))


class ExportTest(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True)
        self.ctx = app.app_context()
        self.ctx.push()
        db.drop_all()
        db.create_all()

        admin = User(login_id="admin", name="管理者", role=ROLE_ADMIN)
        admin.set_password("admin")
        self.yamada = User(login_id="yamada", name="山田", employee_code="0001", employment_type=FULLTIME,
                           display_order=1)
        self.suzuki = User(login_id="suzuki", name="鈴木", employee_code="0002", employment_type=PARTTIME,
                           display_order=2)
        self.sato = User(login_id="sato", name="佐藤", employee_code="0003", employment_type=PARTTIME,
                         display_order=3)  # 記録0件
        self.retired = User(login_id="old", name="退職者", employee_code="0009", employment_type=PARTTIME,
                            is_active=False, display_order=4)
        for u in (self.yamada, self.suzuki, self.sato, self.retired):
            u.set_password("x")
        db.session.add_all([admin, self.yamada, self.suzuki, self.sato, self.retired])
        db.session.flush()

        def add(user, d, start, end, **kw):
            r = TimeRecord(user_id=user.id, work_date=d, clock_in=datetime.combine(d, start),
                           clock_out=datetime.combine(d, end) if end else None, **kw)
            db.session.add(r)
            return r

        from datetime import time as tm
        add(self.yamada, date(2026, 10, 1), tm(9), tm(18))
        add(self.yamada, date(2026, 10, 2), tm(9), tm(12), is_half_day=True)
        add(self.yamada, date(2026, 10, 4), tm(9), tm(18), is_holiday_work=True, note="棚卸し")
        edited = add(self.suzuki, date(2026, 10, 1), tm(12, 30), tm(17))
        add(self.suzuki, date(2026, 10, 31), tm(9), None)  # 退勤の打刻忘れ
        add(self.suzuki, date(2026, 11, 2), tm(9), tm(18))  # 月をまたぐ期間指定の確認用
        db.session.flush()
        db.session.add(RecordEdit(record_id=edited.id, target_user_id=self.suzuki.id, work_date=edited.work_date,
                                  edited_by=admin.id, action="update", reason="テスト"))
        db.session.commit()

        self.client = app.test_client()
        self.client.post("/login", data={"login_id": "admin", "password": "admin"})

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()

    def get_csv(self, **params):
        res = self.client.get("/admin/export.csv", query_string=params)
        self.assertEqual(res.status_code, 200)
        return res.data

    # ---------- 初期設定の出力形式(最低限の列、Shift_JIS、見出しあり) ----------

    def test_detail_month_default_format(self):
        data = self.get_csv(kind="detail", period="month", month="2026-10")
        self.assertFalse(data.startswith(b"\xef\xbb\xbf"))  # Shift_JISなのでBOMなし
        rows = read_csv(data, "cp932")
        self.assertEqual(rows[0], ["社員番号", "氏名", "日付", "出勤時刻", "退勤時刻", "休憩時間", "勤務時間",
                                   "半日", "休日出勤"])
        body = rows[1:]
        self.assertEqual(len(body), 5)  # 11月の記録は入らない
        # 日付順、同じ日は表示順
        self.assertEqual([(r[2], r[1]) for r in body[:2]], [("2026/10/01", "山田"), ("2026/10/01", "鈴木")])
        self.assertEqual(body[0], ["0001", "山田", "2026/10/01", "09:00", "18:00", "1:00", "8:00", "0", "0"])
        self.assertEqual(body[1][5:7], ["0:30", "4:00"])  # 休憩と重なった30分だけ控除
        yamada_1002 = next(r for r in body if r[2] == "2026/10/02")
        self.assertEqual(yamada_1002[5:9], ["0:00", "3:00", "1", "0"])  # 午前のみは控除なし、半日
        holiday = next(r for r in body if r[2] == "2026/10/04")
        self.assertEqual(holiday[8], "1")
        open_row = next(r for r in body if r[2] == "2026/10/31")
        self.assertEqual(open_row[4:7], ["", "", ""])  # 退勤なしは時間の列を空にする

    def test_summary_includes_zero_record_employee_but_not_idle_retiree(self):
        rows = read_csv(self.get_csv(kind="summary", period="month", month="2026-10"), "cp932")
        self.assertEqual(rows[0], ["社員番号", "氏名", "出勤日数", "半日日数", "休日出勤日数", "合計勤務時間"])
        by_name = {r[1]: r for r in rows[1:]}
        self.assertEqual(set(by_name), {"山田", "鈴木", "佐藤"})
        self.assertEqual(by_name["山田"][2:], ["3", "1", "1", "19:00"])
        self.assertEqual(by_name["鈴木"][2:], ["1", "0", "0", "4:00"])  # 退勤なしの日は数えない
        self.assertEqual(by_name["佐藤"][2:], ["0", "0", "0", "0:00"])

    # ---------- Excel出力 ----------

    def get_xlsx(self, **params):
        from openpyxl import load_workbook
        res = self.client.get("/admin/export.xlsx", query_string=params)
        self.assertEqual(res.status_code, 200)
        self.assertIn("spreadsheetml", res.headers["Content-Type"])
        return load_workbook(io.BytesIO(res.data))

    def test_xlsx_has_detail_and_summary_sheets(self):
        wb = self.get_xlsx(kind="summary", period="month", month="2026-10")  # 内容の選択に関係なく両方
        self.assertEqual(wb.sheetnames, ["明細", "集計"])
        detail = [[c.value for c in r] for r in wb["明細"].iter_rows()]
        self.assertEqual(detail[0][:3], ["社員番号", "氏名", "日付"])
        self.assertEqual(len(detail), 6)  # 見出し + 10月の5件
        # 社員番号・時刻は文字列のまま(0001 が 1 に、09:00 が時刻に変わらない)
        self.assertEqual(detail[1], ["0001", "山田", "2026/10/01", "09:00", "18:00", "1:00", "8:00", "0", "0"])
        summary = {r[1]: r for r in ([c.value for c in r] for r in wb["集計"].iter_rows(min_row=2))}
        self.assertEqual(summary["山田"][2:], [3, 1, 1, "19:00"])  # 日数は数値

    def test_xlsx_minutes_are_numbers_and_formula_text_is_not_a_formula(self):
        r = TimeRecord.query.filter_by(user_id=self.yamada.id, work_date=date(2026, 10, 4)).one()
        r.note = "=1+1"
        fmt = export.load_format("")
        fmt["detail"] = [{"key": "name"}, {"key": "work", "unit": "minutes"}, {"key": "note"}]
        fmt["summary"] = [{"key": "name"}, {"key": "total", "unit": "decimal"}]
        Setting.set("export_format", export.dump_format(fmt))
        db.session.commit()
        wb = self.get_xlsx(period="month", month="2026-10", target="user:%d" % self.yamada.id)
        rows = [[c.value for c in r] for r in wb["明細"].iter_rows(min_row=2)]
        self.assertEqual(rows[0][1], 480)
        cell = wb["明細"].cell(row=4, column=3)
        self.assertEqual((cell.value, cell.data_type), ("=1+1", "s"))
        self.assertEqual(wb["集計"].cell(row=2, column=2).value, 19.0)

    def test_xlsx_period_error_redirects(self):
        res = self.client.get("/admin/export.xlsx", query_string={"period": "range", "start": "2026-10-05",
                                                                  "end": "2026-10-01"})
        self.assertEqual(res.status_code, 302)

    def test_range_across_months(self):
        rows = read_csv(self.get_csv(kind="detail", period="range", start="2026-10-31", end="2026-11-30",
                                     target="user:%d" % self.suzuki.id), "cp932")
        self.assertEqual([r[2] for r in rows[1:]], ["2026/10/31", "2026/11/02"])

    def test_filter_by_employment_type(self):
        rows = read_csv(self.get_csv(kind="summary", period="month", month="2026-10", target=FULLTIME), "cp932")
        self.assertEqual([r[1] for r in rows[1:]], ["山田"])

    def test_invalid_range_redirects(self):
        res = self.client.get("/admin/export.csv", query_string={"period": "range", "start": "2026-11-01",
                                                                  "end": "2026-10-01"})
        self.assertEqual(res.status_code, 302)

    def test_preview_shows_warning(self):
        html = self.client.get("/admin/export", query_string={"kind": "detail", "month": "2026-10"}).get_data(True)
        self.assertIn("退勤時刻が空の記録が 1 件", html)
        self.assertIn("2026/10/04", html)

    def test_employee_cannot_export(self):
        self.client.post("/logout")
        self.client.post("/login", data={"login_id": "yamada", "password": "x"})
        self.assertEqual(self.client.get("/admin/export.csv").status_code, 403)
        self.assertEqual(self.client.get("/admin/export/format").status_code, 403)

    # ---------- 出力形式の変更 ----------

    def save_format(self, detail, summary=None, **options):
        """detail/summary: [(key, 順番, 見出し, 単位)] のリスト"""
        form = {"encoding": "utf-8-sig", "date_format": "%Y/%m/%d", "clock_format": "HH:MM",
                "flag_style": "1/0", "header_row": "on"} | options
        for kind, cols in (("detail", detail), ("summary", summary or [("name", 1, "", None)])):
            for key, order, header, unit in cols:
                form |= {f"{kind}-{key}-on": "on", f"{kind}-{key}-order": str(order),
                         f"{kind}-{key}-header": header}
                if unit:
                    form[f"{kind}-{key}-unit"] = unit
        return self.client.post("/admin/export/format", data=form)

    def test_change_columns_order_headers_and_notation(self):
        res = self.save_format(
            [("date", 2, "勤務日", None), ("employee_code", 1, "従業員コード", None),
             ("work", 3, "労働分", "minutes"), ("break", 4, "", "decimal"), ("clock_in", 5, "", None),
             ("holiday", 6, "", None), ("edited", 7, "", None), ("note", "", "", None)],
            date_format="%Y%m%d", clock_format="HHMM", flag_style="○/", header_row="")
        self.assertEqual(res.status_code, 302)
        rows = read_csv(self.get_csv(kind="detail", month="2026-10"), "utf-8-sig")
        self.assertEqual(rows[0], ["0001", "20261001", "480", "1.00", "0900", "", "", ""])  # 見出し行なし
        suzuki = rows[1]
        self.assertEqual(suzuki[2:4], ["240", "0.50"])
        self.assertEqual(suzuki[6], "○")  # 修正あり
        holiday = next(r for r in rows if r[1] == "20261004")
        self.assertEqual((holiday[5], holiday[7]), ("○", "棚卸し"))  # 順番が空欄の備考は最後

    def test_headers_used_when_header_row_on(self):
        self.save_format([("employee_code", 1, "従業員コード", None), ("date", 2, "", None)])
        rows = read_csv(self.get_csv(kind="detail", month="2026-10"), "utf-8-sig")
        self.assertEqual(rows[0], ["従業員コード", "日付"])  # 空の見出しは項目名

    def test_no_columns_is_rejected(self):
        self.save_format([("date", 1, "", None)])
        res = self.client.post("/admin/export/format", data={"encoding": "cp932", "summary-name-on": "on"})
        self.assertEqual(res.status_code, 200)
        self.assertIn("列を1つ以上選んでください", res.get_data(True))
        rows = read_csv(self.get_csv(kind="detail", month="2026-10"), "utf-8-sig")
        self.assertEqual(rows[0], ["日付"])  # 保存済みの形式は変わらない

    def test_reset_to_default(self):
        self.save_format([("date", 1, "", None)])
        self.client.post("/admin/export/format", data={"reset": "1"})
        rows = read_csv(self.get_csv(kind="detail", month="2026-10"), "cp932")
        self.assertEqual(rows[0][0], "社員番号")

    def test_format_page_renders(self):
        html = self.client.get("/admin/export/format").get_data(True)
        self.assertIn("出力形式の設定", html)
        self.assertIn("修正有無", html)


class LoadFormatTest(unittest.TestCase):
    def test_broken_or_unknown_values_fall_back_to_default(self):
        import export
        self.assertEqual(export.load_format("{壊れたJSON"), export.load_format(""))
        fmt = export.load_format('{"encoding": "euc-jp", "detail": [{"key": "nope"}, {"key": "work", "unit": "x"}]}')
        self.assertEqual(fmt["encoding"], "cp932")
        self.assertEqual(fmt["detail"], [{"key": "work", "header": "勤務時間", "unit": "hm"}])
        self.assertEqual(fmt["summary"], export.DEFAULT_FORMAT["summary"])

    def test_decimal_hours(self):
        import export
        self.assertEqual(export.format_duration(500, "decimal"), "8.33")
        self.assertEqual(export.format_duration(510, "decimal"), "8.50")


if __name__ == "__main__":
    unittest.main()
