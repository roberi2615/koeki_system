"""アカウント管理(A6/A7)のテスト。一時ファイルのDBを使い、画面(Flask)経由で確認する"""

import os
import tempfile
import unittest
from datetime import datetime, timedelta

_db_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # WindowsではDBファイルが使用中で消せないことがある
# 他のテストが先に app を読み込んでいる場合は、そちらのDB設定がそのまま使われる
os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(_db_dir.name, "test.db"))

from flask import g  # noqa: E402

from app import app  # noqa: E402
from models import FULLTIME, PARTTIME, ROLE_ADMIN, ROLE_EMPLOYEE, User, db  # noqa: E402


class UserAdminTest(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True)
        self.ctx = app.app_context()
        self.ctx.push()
        db.drop_all()
        db.create_all()
        self.admin = User(login_id="admin", name="管理者", role=ROLE_ADMIN)
        self.admin.set_password("admin")
        self.yamada = User(login_id="yamada", name="山田", employee_code="0001", employment_type=FULLTIME,
                           display_order=1)
        self.yamada.set_password("yamada")
        self.yamada.set_pin("1111")
        db.session.add_all([self.admin, self.yamada])
        db.session.commit()
        self.client = app.test_client()
        self.login("admin", "admin")

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()

    def login(self, login_id, password):
        return self.client.post("/login", data={"login_id": login_id, "password": password})

    def form(self, **overrides):
        data = {"name": "鈴木", "login_id": "suzuki", "employee_code": "0002", "role": ROLE_EMPLOYEE,
                "employment_type": PARTTIME, "display_order": "2", "is_active": "on",
                "password": "suzuki", "pin": "2222"}
        data.update(overrides)
        return {k: v for k, v in data.items() if v is not None}

    def create(self, **overrides):
        return self.client.post("/admin/users/new", data=self.form(**overrides))

    def edit(self, user, **overrides):
        base = {"name": user.name, "login_id": user.login_id, "employee_code": user.employee_code or "",
                "role": user.role, "employment_type": user.employment_type or "",
                "display_order": str(user.display_order), "is_active": "on" if user.is_active else None,
                "password": "", "pin": ""}
        base.update(overrides)
        data = {k: v for k, v in base.items() if v is not None}
        return self.client.post(f"/admin/users/{user.id}/edit", data=data)

    def on_kiosk(self, user) -> bool:
        return f'href="/kiosk/{user.id}"' in self.client.get("/kiosk").get_data(True)

    def reload(self, user):
        db.session.expire_all()
        return db.session.get(User, user.id)

    # ---------- 追加 ----------

    def test_create_employee_and_punch_and_login(self):
        res = self.create()
        self.assertEqual(res.status_code, 302)
        suzuki = User.query.filter_by(login_id="suzuki").one()
        self.assertEqual((suzuki.employee_code, suzuki.employment_type, suzuki.role), ("0002", PARTTIME, ROLE_EMPLOYEE))
        self.assertTrue(suzuki.check_password("suzuki"))
        self.assertTrue(self.on_kiosk(suzuki))  # 打刻画面に出る
        self.client.post("/logout")
        self.assertEqual(self.login("suzuki", "suzuki").status_code, 302)
        self.assertEqual(self.client.get("/me/records").status_code, 200)

    def test_create_validation_errors(self):
        cases = [
            (dict(name=""), "名前を入力してください"),
            (dict(login_id="yamada"), "このログインIDはすでに使われています"),
            (dict(employee_code="0001"), "この社員番号はすでに 山田 さんに使われています"),
            (dict(employee_code=""), "社員番号を入力してください"),
            (dict(employment_type=""), "従業員は雇用区分を選んでください"),
            (dict(password=""), "パスワードを入力してください"),
            (dict(password="abc"), "パスワードは4文字以上にしてください"),
            (dict(pin="12a4"), "暗証番号は4桁の数字にしてください"),
            (dict(display_order="x"), "表示順は数字で入力してください"),
            (dict(role=ROLE_ADMIN, employment_type="", employee_code="", pin="1234"),
             "暗証番号は打刻する人(雇用区分がある人)だけ設定できます"),
        ]
        for overrides, message in cases:
            with self.subTest(overrides=overrides):
                res = self.create(**overrides)
                self.assertEqual(res.status_code, 200)
                self.assertIn(message, res.get_data(True))
        self.assertIsNone(User.query.filter_by(login_id="suzuki").first())

    def test_create_admin_without_employment(self):
        res = self.create(name="母", login_id="mother", role=ROLE_ADMIN, employment_type="", employee_code="",
                          pin="")
        self.assertEqual(res.status_code, 302)
        mother = User.query.filter_by(login_id="mother").one()
        self.assertTrue(mother.is_admin)
        self.assertIsNone(mother.pin_hash)

    # ---------- 編集 ----------

    def test_edit_keeps_password_and_pin_when_blank(self):
        self.assertEqual(self.edit(self.yamada, name="山田太郎", employee_code="1001").status_code, 302)
        y = self.reload(self.yamada)
        self.assertEqual((y.name, y.employee_code), ("山田太郎", "1001"))
        self.assertTrue(y.check_password("yamada"))
        self.assertTrue(y.check_pin("1111"))

    def test_change_password_and_pin(self):
        self.edit(self.yamada, password="newpass", pin="9999")
        y = self.reload(self.yamada)
        self.assertTrue(y.check_password("newpass"))
        self.assertTrue(y.check_pin("9999"))

    def test_keep_own_employee_code(self):
        self.assertEqual(self.edit(self.yamada).status_code, 302)  # 自分の社員番号は重複扱いしない

    def test_unlock_and_clear_pin(self):
        self.yamada.pin_locked_until = datetime.now() + timedelta(minutes=5)
        db.session.commit()
        self.assertIn("ロック中", self.client.get("/admin/users").get_data(True))
        self.edit(self.yamada, unlock_pin="on")
        self.assertFalse(self.reload(self.yamada).is_pin_locked())
        self.edit(self.reload(self.yamada), clear_pin="on")
        self.assertIsNone(self.reload(self.yamada).pin_hash)
        self.assertFalse(self.on_kiosk(self.yamada))

    def test_retire_hides_from_kiosk_and_blocks_login(self):
        self.edit(self.yamada, is_active=None)
        self.assertFalse(self.reload(self.yamada).is_active)
        self.assertFalse(self.on_kiosk(self.yamada))
        self.assertNotIn("yamada", self.client.get("/admin/users").get_data(True))
        self.assertIn("yamada", self.client.get("/admin/users?show=retired").get_data(True))
        self.client.post("/logout")
        self.login("yamada", "yamada")
        self.assertEqual(self.client.get("/me/records").status_code, 302)  # ログインできずログイン画面へ

    def test_retired_user_is_logged_out(self):
        other = app.test_client()
        other.post("/login", data={"login_id": "yamada", "password": "yamada"})
        self.assertEqual(other.get("/me/records").status_code, 200)
        # テストではアプリのコンテキストを開いたままなので、別の利用者に切り替える前に
        # Flask-Login が g に覚えた利用者を消す(実際の運用ではリクエストごとに g が新しくなる)
        g.pop("_login_user", None)
        self.assertEqual(self.edit(self.yamada, is_active=None).status_code, 302)
        g.pop("_login_user", None)
        self.assertEqual(other.get("/me/records").status_code, 302)

    def test_cannot_lock_out_self(self):
        res = self.edit(self.admin, is_active=None)
        self.assertIn("自分を退職(無効)にはできません", res.get_data(True))
        res = self.edit(self.admin, role=ROLE_EMPLOYEE, employment_type=FULLTIME, employee_code="9")
        self.assertIn("自分の権限は管理者から変えられません", res.get_data(True))
        a = self.reload(self.admin)
        self.assertTrue(a.is_active and a.is_admin)

    def test_clearing_employment_removes_pin(self):
        self.edit(self.yamada, role=ROLE_ADMIN, employment_type="", employee_code="")
        self.assertIsNone(self.reload(self.yamada).pin_hash)

    def test_employee_cannot_open(self):
        self.client.post("/logout")
        self.login("yamada", "yamada")
        self.assertEqual(self.client.get("/admin/users").status_code, 403)
        self.assertEqual(self.client.get("/admin/users/new").status_code, 403)
        self.assertEqual(self.client.post(f"/admin/users/{self.yamada.id}/edit", data={}).status_code, 403)

    def test_pages_render(self):
        self.assertEqual(self.client.get("/admin/users/new").status_code, 200)
        html = self.client.get(f"/admin/users/{self.yamada.id}/edit").get_data(True)
        self.assertIn("山田さんのアカウント", html)
        self.assertNotIn("1111", html)  # 暗証番号は画面に出さない
        self.assertEqual(self.client.get("/admin/users/999/edit").status_code, 404)

    def test_kiosk_links_to_login(self):
        self.client.post("/logout")
        html = self.client.get("/kiosk").get_data(True)
        self.assertIn('href="/login"', html)
        self.assertIn("山田", html)


if __name__ == "__main__":
    unittest.main()
