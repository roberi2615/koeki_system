"""実証実験(デモモード)のテスト。一時ファイルのDBを使う"""

import os
import tempfile
import unittest
from datetime import date, datetime, timedelta

_db_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # WindowsではDBファイルが使用中で消せないことがある
os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(_db_dir.name, "test.db"))

from app import app  # noqa: E402
from demo import demo_pin, reset_demo, team_accounts  # noqa: E402
from models import Feedback, RecordEdit, TimeRecord, User, db  # noqa: E402

FEEDBACK = {"team": "チーム1", "tried": "両方", "score_ease": "4",
            "emp_punch": "5", "emp_records": "4", "emp_good": "打刻が簡単", "emp_improve": "",
            "adm_edit": "3", "adm_export": "2", "adm_good": "", "adm_improve": "出力形式の画面が難しい",
            "other": ""}


class DemoTest(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True, DEMO_MODE=True)
        self.ctx = app.app_context()
        self.ctx.push()
        self.info = reset_demo(3)
        self.client = app.test_client()

    def tearDown(self):
        app.config["DEMO_MODE"] = False
        db.session.remove()
        self.ctx.pop()

    def login(self, login_id, password=None):
        return self.client.post("/login", data={"login_id": login_id, "password": password or login_id})

    # ---------- デモデータ ----------

    def test_reset_creates_accounts(self):
        for n in (1, 2, 3):
            t = team_accounts(n)
            admin = User.query.filter_by(login_id=t["admin_login"]).one()
            staff = User.query.filter_by(login_id=t["staff_login"]).one()
            self.assertTrue(admin.is_admin and admin.check_password(t["admin_login"]))
            self.assertTrue(staff.check_pin(t["pin"]))
            self.assertEqual(demo_pin(staff), t["pin"])
        self.assertIsNone(User.query.filter_by(login_id="team4").first())
        owner = User.query.filter_by(login_id="admin").one()
        self.assertTrue(owner.check_password(self.info["owner_password"]))
        self.assertFalse(owner.check_password("admin"))

    def test_reset_creates_records(self):
        today = date.today()
        first = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
        records = TimeRecord.query.all()
        self.assertGreater(len(records), 50)
        self.assertTrue(all(first <= r.work_date <= today for r in records))
        self.assertTrue(any(r.is_holiday_work for r in records))
        forgotten = [r for r in records if r.clock_out is None and r.work_date < today]
        self.assertEqual([r.user.name for r in forgotten], ["鈴木"])
        self.assertEqual(RecordEdit.query.count(), 1)
        # 体験用の従業員(チーム)には記録がなく、今日打刻できる
        self.assertEqual(TimeRecord.query.join(User).filter(User.login_id.like("staff%")).count(), 0)

    def test_reset_twice_starts_over(self):
        db.session.add(Feedback(team="x", tried="両方", score_ease=1))
        db.session.commit()
        reset_demo(2)
        self.assertEqual(Feedback.query.count(), 0)
        self.assertIsNone(User.query.filter_by(login_id="team3").first())

    def test_reset_rejects_bad_team_count(self):
        with self.assertRaises(ValueError):
            reset_demo(0)

    # ---------- 画面 ----------

    def test_guide_lists_teams(self):
        html = self.client.get("/demo").get_data(as_text=True)
        self.assertIn("staff3", html)
        self.assertIn("9003", html)
        self.assertNotIn("team4", html)

    def test_banner_and_pin_hint(self):
        staff = User.query.filter_by(login_id="staff1").one()
        html = self.client.get(f"/kiosk/{staff.id}").get_data(as_text=True)
        self.assertIn("実証実験用のデモ環境です", html)
        self.assertIn("体験用の暗証番号", html)
        self.assertIn("9001", html)

    def test_team_can_punch(self):
        staff = User.query.filter_by(login_id="staff2").one()
        res = self.client.post(f"/kiosk/{staff.id}", data={"pin": "9002", "action": "in"})
        self.assertIn("出勤しました", res.get_data(as_text=True))
        self.assertEqual(TimeRecord.query.filter_by(user_id=staff.id).count(), 1)

    def test_admin_accounts_are_protected(self):
        self.login("team1")
        team2 = User.query.filter_by(login_id="team2").one()
        res = self.client.post(f"/admin/users/{team2.id}/edit", data={
            "name": "x", "login_id": "team2", "role": "admin", "password": "hacked", "is_active": "on"},
            follow_redirects=True)
        self.assertIn("管理者アカウントは変更できません", res.get_data(as_text=True))
        db.session.expire_all()
        self.assertTrue(db.session.get(User, team2.id).check_password("team2"))

    def test_employee_accounts_can_be_edited(self):
        self.login("team1")
        staff = User.query.filter_by(login_id="staff1").one()
        self.client.post(f"/admin/users/{staff.id}/edit", data={
            "name": "チーム1改", "login_id": "staff1", "employee_code": staff.employee_code, "role": "employee",
            "employment_type": "parttime", "display_order": "101", "is_active": "on", "password": "", "pin": ""})
        db.session.expire_all()
        self.assertEqual(db.session.get(User, staff.id).name, "チーム1改")

    # ---------- アンケート ----------

    def test_feedback_saved_both_roles(self):
        res = self.client.post("/feedback", data=FEEDBACK, follow_redirects=True)
        self.assertIn("回答を送信しました", res.get_data(as_text=True))
        f = Feedback.query.one()
        self.assertEqual((f.team, f.tried, f.score_ease), ("チーム1", "両方", 4))
        self.assertEqual((f.emp_punch, f.emp_records, f.emp_good, f.emp_improve), (5, 4, "打刻が簡単", None))
        self.assertEqual((f.adm_edit, f.adm_export, f.adm_good, f.adm_improve), (3, 2, None, "出力形式の画面が難しい"))

    def test_feedback_employee_only_ignores_admin_section(self):
        # 管理者の欄が空でも送れる。入力があっても、試していない立場の欄は保存しない
        data = {**FEEDBACK, "tried": "従業員", "adm_edit": "", "adm_export": "1"}
        self.client.post("/feedback", data=data)
        f = Feedback.query.one()
        self.assertEqual((f.emp_punch, f.emp_records), (5, 4))
        self.assertEqual((f.adm_edit, f.adm_export, f.adm_improve), (None, None, None))

    def test_feedback_admin_only(self):
        data = {**FEEDBACK, "tried": "管理者", "emp_punch": "", "emp_records": ""}
        self.client.post("/feedback", data=data)
        f = Feedback.query.one()
        self.assertEqual((f.emp_punch, f.emp_good, f.adm_export), (None, None, 2))

    def test_feedback_validation(self):
        for bad in ({"team": ""}, {"tried": "見学"}, {"score_ease": ""}, {"emp_punch": "6"},
                    {"adm_export": ""}, {"tried": "従業員", "emp_records": ""}, {"tried": "管理者", "adm_edit": "0"}):
            res = self.client.post("/feedback", data={**FEEDBACK, **bad})
            self.assertEqual(res.status_code, 200, bad)  # 送信できず、入力画面に戻る
        self.assertEqual(Feedback.query.count(), 0)

    def test_feedback_missing_score_message_names_item(self):
        res = self.client.post("/feedback", data={**FEEDBACK, "adm_export": ""})
        self.assertIn("データ出力のわかりやすさ", res.get_data(as_text=True))
        self.assertIn("打刻が簡単", res.get_data(as_text=True))  # 入力した値は画面に残る

    def test_feedback_results_admin_only(self):
        self.client.post("/feedback", data=FEEDBACK)
        self.assertEqual(self.client.get("/admin/feedback").status_code, 302)  # 未ログインはログイン画面へ
        self.login("staff1")
        self.assertEqual(self.client.get("/admin/feedback").status_code, 403)
        self.client.post("/logout")
        self.login("team1")
        self.client.post("/feedback", data={**FEEDBACK, "team": "チーム2", "tried": "従業員", "emp_punch": "3"})
        html = self.client.get("/admin/feedback").get_data(as_text=True)
        self.assertIn("打刻が簡単", html)
        self.assertIn("出力形式の画面が難しい", html)
        self.assertIn("(この立場では試していない)", html)  # チーム2の管理者の欄
        self.assertIn("4.0", html)  # 従業員: 打刻 の平均 (5+3)/2
        lines = self.client.get("/admin/feedback.csv").data.decode("utf-8-sig").splitlines()
        self.assertEqual(lines[0], "回答日時,チーム,試した立場,全体,従業員: 打刻,従業員: 自分の記録,管理者: 修正,"
                                   "管理者: データ出力,従業員: 良かった点,従業員: 改善点,管理者: 良かった点,管理者: 改善点,その他")
        self.assertTrue(lines[1].endswith(",チーム1,両方,4,5,4,3,2,打刻が簡単,,,出力形式の画面が難しい,"))
        self.assertTrue(lines[2].endswith(",チーム2,従業員,4,3,4,,,打刻が簡単,,,,"))


class DemoOffTest(unittest.TestCase):
    """デモモードでないとき(本番)は、実証実験用の画面は存在しない"""

    def setUp(self):
        app.config.update(TESTING=True, DEMO_MODE=False)
        self.ctx = app.app_context()
        self.ctx.push()
        reset_demo(1)
        self.client = app.test_client()

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()

    def test_demo_pages_hidden(self):
        self.assertEqual(self.client.get("/demo").status_code, 404)
        self.assertEqual(self.client.get("/feedback").status_code, 404)
        self.client.post("/login", data={"login_id": "team1", "password": "team1"})
        self.assertEqual(self.client.get("/admin/feedback").status_code, 404)
        staff = User.query.filter_by(login_id="staff1").one()
        html = self.client.get(f"/kiosk/{staff.id}").get_data(as_text=True)
        self.assertNotIn("体験用の暗証番号", html)
        self.assertNotIn("実証実験用", html)

    def test_admin_accounts_editable_without_demo(self):
        team1 = User.query.filter_by(login_id="team1").one()
        self.client.post("/login", data={"login_id": "admin", "password": "x"})
        owner = User.query.filter_by(login_id="admin").one()
        owner.set_password("owner")
        db.session.commit()
        self.client.post("/login", data={"login_id": "admin", "password": "owner"})
        self.client.post(f"/admin/users/{team1.id}/edit", data={
            "name": "改名", "login_id": "team1", "role": "admin", "display_order": "0", "is_active": "on",
            "password": "", "pin": ""})
        db.session.expire_all()
        self.assertEqual(db.session.get(User, team1.id).name, "改名")


if __name__ == "__main__":
    unittest.main()
