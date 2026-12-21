"""設定(A8: 定休日)、DBのバックアップ、init-db のテスト"""

import os
import tempfile
import unittest
from datetime import date

_db_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(_db_dir.name, "test.db"))

from app import app, backup_database, init_db, is_closed_day, set_password  # noqa: E402
from models import FULLTIME, ROLE_ADMIN, Setting, User, db  # noqa: E402


class SettingsTest(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True)
        self.ctx = app.app_context()
        self.ctx.push()
        db.drop_all()
        db.create_all()
        admin = User(login_id="admin", name="管理者", role=ROLE_ADMIN)
        admin.set_password("admin")
        emp = User(login_id="yamada", name="山田", employee_code="0001", employment_type=FULLTIME)
        emp.set_password("yamada")
        db.session.add_all([admin, emp])
        db.session.commit()
        self.client = app.test_client()

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()

    def login(self, login_id):
        self.client.post("/login", data={"login_id": login_id, "password": login_id})

    def test_default_closed_day_is_sunday(self):
        self.assertTrue(is_closed_day(date(2026, 10, 4)))   # 日曜日
        self.assertFalse(is_closed_day(date(2026, 10, 3)))  # 土曜日

    def test_save_closed_weekdays(self):
        self.login("admin")
        html = self.client.get("/admin/settings").get_data(True)
        self.assertIn('value="6"', html)
        res = self.client.post("/admin/settings", data={"closed_weekdays": ["5", "6", "9", "x"]},
                               follow_redirects=True)
        self.assertIn("定休日: 土、日", res.get_data(True))
        self.assertEqual(Setting.get("closed_weekdays"), "5,6")  # 範囲外の値は無視する
        self.assertTrue(is_closed_day(date(2026, 10, 3)))

    def test_no_closed_day(self):
        self.login("admin")
        self.client.post("/admin/settings", data={})
        self.assertEqual(Setting.get("closed_weekdays"), "")
        self.assertFalse(is_closed_day(date(2026, 10, 4)))

    def test_all_days_closed_is_rejected(self):
        self.login("admin")
        res = self.client.post("/admin/settings", data={"closed_weekdays": [str(i) for i in range(7)]})
        self.assertIn("すべての曜日", res.get_data(True))
        self.assertEqual(Setting.get("closed_weekdays"), "6")

    def test_closed_day_presets_holiday_flag_on_new_record(self):
        self.login("admin")
        self.client.post("/admin/settings", data={"closed_weekdays": ["2"]})  # 水曜日
        uid = User.query.filter_by(login_id="yamada").one().id
        html = self.client.get(f"/admin/records/new?user_id={uid}&date=2026-10-07").get_data(True)
        self.assertRegex(html, r'name="is_holiday_work"[^>]*checked')

    def test_employee_cannot_open_settings(self):
        self.login("yamada")
        self.assertEqual(self.client.get("/admin/settings").status_code, 403)


class BackupTest(unittest.TestCase):
    def test_backup_keeps_latest(self):
        with app.app_context(), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            db.create_all()
            for name in ("koeki_20250101_000000.db", "koeki_20250102_000000.db"):
                open(os.path.join(d, name), "wb").close()
            path = backup_database(d, keep=2)
            self.assertTrue(os.path.getsize(path) > 0)
            self.assertEqual(sorted(os.listdir(d)), ["koeki_20250102_000000.db", os.path.basename(path)])


class InitDbTest(unittest.TestCase):
    def setUp(self):
        with app.app_context():
            db.drop_all()

    def test_admin_password_is_random_without_demo(self):
        result = app.test_cli_runner().invoke(init_db, [])
        self.assertEqual(result.exit_code, 0, result.output)
        with app.app_context():
            admin = User.query.filter_by(login_id="admin").one()
            self.assertFalse(admin.check_password("admin"))
            password = result.output.split("パスワード: ")[1].split(")")[0]
            self.assertTrue(admin.check_password(password))

    def test_admin_password_option(self):
        result = app.test_cli_runner().invoke(init_db, ["--admin-password", "himitsu123"])
        self.assertEqual(result.exit_code, 0, result.output)
        with app.app_context():
            self.assertTrue(User.query.filter_by(login_id="admin").one().check_password("himitsu123"))

    def test_set_password_command(self):
        runner = app.test_cli_runner()
        runner.invoke(init_db, ["--admin-password", "first-pass"])
        result = runner.invoke(set_password, ["admin"], input="new-pass\nnew-pass\n")
        self.assertEqual(result.exit_code, 0, result.output)
        with app.app_context():
            self.assertTrue(User.query.filter_by(login_id="admin").one().check_password("new-pass"))
        self.assertNotEqual(runner.invoke(set_password, ["nobody"], input="new-pass\nnew-pass\n").exit_code, 0)

    def test_short_admin_password_is_rejected(self):
        result = app.test_cli_runner().invoke(init_db, ["--admin-password", "abc"])
        self.assertNotEqual(result.exit_code, 0)


if __name__ == "__main__":
    unittest.main()
