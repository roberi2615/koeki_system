from datetime import datetime, timedelta

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import CheckConstraint, UniqueConstraint, event
from sqlalchemy.engine import Engine
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()

ROLE_ADMIN = "admin"
ROLE_EMPLOYEE = "employee"
FULLTIME = "fulltime"  # 正社員
PARTTIME = "parttime"  # パート
EMPLOYMENT_LABELS = {FULLTIME: "正社員", PARTTIME: "パート"}

PIN_MAX_FAILS = 5      # この回数続けて間違えたらロック
PIN_LOCK_MINUTES = 5

DEFAULT_SETTINGS = {
    "closed_weekdays": "6",  # 定休日。月曜=0 ... 日曜=6、カンマ区切り
    "export_format": "",     # データ出力の形式(JSON)。空なら export.DEFAULT_FORMAT
}


@event.listens_for(Engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, connection_record):
    # SQLiteは既定で外部キー制約が無効なので、接続のたびに有効にする
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


class User(UserMixin, db.Model):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(f"role IN ('{ROLE_ADMIN}', '{ROLE_EMPLOYEE}')", name="ck_users_role"),
        CheckConstraint(
            f"employment_type IS NULL OR employment_type IN ('{FULLTIME}', '{PARTTIME}')",
            name="ck_users_employment_type",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    login_id = db.Column(db.String(50), unique=True, nullable=False)
    # 給与ソフト側の従業員コードと一致させる。打刻しない管理者はNULL
    # (既存DBへ ALTER TABLE で足すため UNIQUE 制約は付けず、アプリ側で重複を防ぐ)
    employee_code = db.Column(db.String(20))
    name = db.Column(db.String(50), nullable=False)
    role = db.Column(db.String(20), nullable=False, default=ROLE_EMPLOYEE)
    employment_type = db.Column(db.String(20))  # 打刻しない管理者はNULL
    password_hash = db.Column(db.String(255), nullable=False)
    pin_hash = db.Column(db.String(255))
    pin_failed_count = db.Column(db.Integer, nullable=False, default=0)
    pin_locked_until = db.Column(db.DateTime)
    display_order = db.Column(db.Integer, nullable=False, default=0)
    # UserMixin.is_active を上書きする。FALSE(退職者)はログインできない
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)

    time_records = db.relationship("TimeRecord", back_populates="user", order_by="TimeRecord.work_date")

    @property
    def employment_label(self) -> str:
        return EMPLOYMENT_LABELS.get(self.employment_type, "")

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    def set_pin(self, pin: str) -> None:
        if not (len(pin) == 4 and pin.isdigit()):
            raise ValueError("暗証番号は4桁の数字にしてください")
        self.pin_hash = generate_password_hash(pin)
        self.pin_failed_count = 0
        self.pin_locked_until = None

    def is_pin_locked(self, now: datetime | None = None) -> bool:
        now = now or datetime.now()
        return self.pin_locked_until is not None and now < self.pin_locked_until

    def check_pin(self, pin: str, now: datetime | None = None) -> bool:
        """暗証番号を照合し、失敗回数とロックを更新する(commitは呼び出し側で行う)"""
        now = now or datetime.now()
        if self.pin_hash is None or self.is_pin_locked(now):
            return False
        if check_password_hash(self.pin_hash, pin):
            self.pin_failed_count = 0
            self.pin_locked_until = None
            return True
        self.pin_failed_count += 1
        if self.pin_failed_count >= PIN_MAX_FAILS:
            self.pin_failed_count = 0
            self.pin_locked_until = now + timedelta(minutes=PIN_LOCK_MINUTES)
        return False


class TimeRecord(db.Model):
    __tablename__ = "time_records"
    __table_args__ = (
        UniqueConstraint("user_id", "work_date", name="uq_time_records_user_date"),
        CheckConstraint("clock_out IS NULL OR clock_out > clock_in", name="ck_time_records_order"),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    work_date = db.Column(db.Date, nullable=False, index=True)
    clock_in = db.Column(db.DateTime, nullable=False)
    clock_out = db.Column(db.DateTime)  # 勤務中はNULL
    is_holiday_work = db.Column(db.Boolean, nullable=False, default=False)
    # 半日出勤の区分。管理者が記録ごとに指定し、出力データに含める
    is_half_day = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    note = db.Column(db.Text)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.now, onupdate=datetime.now)

    user = db.relationship("User", back_populates="time_records")

    def to_dict(self) -> dict:
        """修正履歴(record_edits)に保存する形式"""
        return {
            "work_date": self.work_date.isoformat(),
            "clock_in": self.clock_in.isoformat(timespec="minutes"),
            "clock_out": self.clock_out.isoformat(timespec="minutes") if self.clock_out else None,
            "is_holiday_work": self.is_holiday_work,
            "is_half_day": self.is_half_day,
            "note": self.note,
        }


class RecordEdit(db.Model):
    __tablename__ = "record_edits"
    __table_args__ = (
        CheckConstraint("action IN ('create', 'update', 'delete')", name="ck_record_edits_action"),
    )

    id = db.Column(db.Integer, primary_key=True)
    # 記録が削除されても履歴は残すので、参照先が消えたらNULLにする
    record_id = db.Column(db.Integer, db.ForeignKey("time_records.id", ondelete="SET NULL"), index=True)
    target_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    work_date = db.Column(db.Date, nullable=False)
    edited_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    edited_at = db.Column(db.DateTime, nullable=False, default=datetime.now)
    action = db.Column(db.String(10), nullable=False)
    before_json = db.Column(db.Text)  # 追加のときはNULL
    after_json = db.Column(db.Text)   # 削除のときはNULL
    reason = db.Column(db.Text, nullable=False)

    target_user = db.relationship("User", foreign_keys=[target_user_id])
    editor = db.relationship("User", foreign_keys=[edited_by])


FEEDBACK_SCORE_COLUMNS = ("score_ease", "emp_punch", "emp_records", "adm_edit", "adm_export")


class Feedback(db.Model):
    """実証実験(デモモード)のアンケート回答。ログイン不要で送れる

    従業員の立場(emp_)と管理者の立場(adm_)の意見を分けて持つ。試していない立場の欄はNULL
    """
    __tablename__ = "feedback"
    __table_args__ = (
        CheckConstraint(" AND ".join(f"({c} IS NULL OR {c} BETWEEN 1 AND 5)" for c in FEEDBACK_SCORE_COLUMNS),
                        name="ck_feedback_scores"),
        CheckConstraint("tried IN ('従業員', '管理者', '両方')", name="ck_feedback_tried"),
    )

    id = db.Column(db.Integer, primary_key=True)
    team = db.Column(db.String(50), nullable=False)
    tried = db.Column(db.String(20), nullable=False)  # 試した立場: 従業員 / 管理者 / 両方
    score_ease = db.Column(db.Integer, nullable=False)  # 全体の使いやすさ
    # 従業員の立場
    emp_punch = db.Column(db.Integer)    # 打刻のしやすさ
    emp_records = db.Column(db.Integer)  # 自分の勤務記録の見やすさ
    emp_good = db.Column(db.Text)
    emp_improve = db.Column(db.Text)
    # 管理者の立場
    adm_edit = db.Column(db.Integer)     # 打刻の修正のしやすさ
    adm_export = db.Column(db.Integer)   # データ出力のわかりやすさ
    adm_good = db.Column(db.Text)
    adm_improve = db.Column(db.Text)
    other = db.Column(db.Text)  # その他の意見
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)


def add_missing_columns() -> list[str]:
    """既存のDBに、後から追加した列を足す(SQLiteの簡易マイグレーション)。追加した列名を返す"""
    inspector = db.inspect(db.engine)
    added = []
    for table in db.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue
        existing = {c["name"] for c in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing:
                continue
            col_type = column.type.compile(db.engine.dialect)
            default = f" DEFAULT {column.server_default.arg}" if column.server_default is not None else ""
            null = " NOT NULL" if not column.nullable else ""
            with db.engine.begin() as conn:
                conn.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN {column.name} {col_type}{null}{default}")
            added.append(f"{table.name}.{column.name}")
    return added


class Setting(db.Model):
    __tablename__ = "settings"

    key = db.Column(db.String(50), primary_key=True)
    value = db.Column(db.Text, nullable=False)

    @staticmethod
    def get(key: str) -> str:
        row = db.session.get(Setting, key)
        return row.value if row else DEFAULT_SETTINGS[key]

    @staticmethod
    def set(key: str, value: str) -> None:
        row = db.session.get(Setting, key)
        if row:
            row.value = value
        else:
            db.session.add(Setting(key=key, value=value))
