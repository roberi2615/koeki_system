"""打刻端末(K1〜K4)のテスト。出勤か退勤かは今日の記録から自動で決める"""

import os
import tempfile
import unittest
from datetime import date, datetime, timedelta

_db_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(_db_dir.name, "test.db"))

from app import MIN_MINUTES_BEFORE_CLOCK_OUT, app, auto_punch, next_action  # noqa: E402
from models import FULLTIME, TimeRecord, User, db  # noqa: E402


class KioskTest(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True)
        self.ctx = app.app_context()
        self.ctx.push()
        db.drop_all()
        db.create_all()
        self.user = User(login_id="yamada", name="山田", employee_code="0001", employment_type=FULLTIME)
        self.user.set_password("yamada")
        self.user.set_pin("1111")
        db.session.add(self.user)
        db.session.commit()
        self.client = app.test_client()
        self.url = f"/kiosk/{self.user.id}"

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()

    def punch(self, pin="1111"):
        return self.client.post(self.url, data={"pin": pin}, follow_redirects=True).get_data(True)

    def today(self):
        return TimeRecord.query.filter_by(user_id=self.user.id, work_date=date.today()).first()

    # ---------- 画面経由 ----------

    def test_screen_tells_what_will_happen(self):
        html = self.client.get(self.url).get_data(True)
        self.assertIn("出勤</strong> します", html)
        self.assertNotIn("<button", html)  # 出勤・退勤のボタンはない(4桁で自動送信)
        self.punch()
        self.assertIn("退勤</strong> します", self.client.get(self.url).get_data(True))

    def test_pin_only_clocks_in_then_out(self):
        html = self.punch()
        self.assertIn("出勤しました", html)
        record = self.today()
        self.assertIsNone(record.clock_out)

        record.clock_in = datetime.now().replace(microsecond=0) - timedelta(minutes=30)
        db.session.commit()
        html = self.punch()
        self.assertIn("退勤しました", html)
        self.assertIn("今日の勤務時間", html)
        db.session.refresh(record)
        self.assertIsNotNone(record.clock_out)

        html = self.punch()  # 3回目は何も変えない
        self.assertIn("今日は退勤済みです", html)
        self.assertEqual(TimeRecord.query.count(), 1)

    def test_double_punch_does_not_clock_out_immediately(self):
        self.punch()
        html = self.punch()  # 続けてもう一度
        self.assertIn(f"{MIN_MINUTES_BEFORE_CLOCK_OUT}分たつまでは", html)
        self.assertIsNone(self.today().clock_out)

    def test_wrong_pin_does_not_punch(self):
        self.assertIn("暗証番号が違います", self.punch("0000"))
        self.assertIsNone(self.today())

    def test_old_form_with_action_still_works(self):
        # 以前の画面(action=in / out を送る)から送られても、今日の記録で決める
        self.client.post(self.url, data={"pin": "1111", "action": "out"})
        self.assertIsNotNone(self.today())

    # ---------- auto_punch(指紋認証からも呼ぶ予定の関数) ----------

    def test_auto_punch_decides_by_todays_record(self):
        sunday = datetime(2026, 10, 4, 9, 0)  # 定休日(既定は日曜)
        record, label, error = auto_punch(self.user, sunday)
        self.assertEqual((label, error), ("出勤", None))
        self.assertTrue(record.is_holiday_work)

    def test_next_action(self):
        self.assertEqual(next_action(None), "in")
        r = TimeRecord(clock_in=datetime(2026, 10, 1, 9), clock_out=None)
        self.assertEqual(next_action(r), "out")
        r.clock_out = datetime(2026, 10, 1, 18)
        self.assertIsNone(next_action(r))


if __name__ == "__main__":
    unittest.main()
