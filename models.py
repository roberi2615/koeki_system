from datetime import datetime, timedelta

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import CheckConstraint, UniqueConstraint, event
from sqlalchemy.engine import Engine
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()

ROLE_ADMIN = "admin"
ROLE_EMPLOYEE = "employee"
FULLTIME = "fulltime"  # 正社員(日給)
PARTTIME = "parttime"  # パート(時給)

PIN_MAX_FAILS = 5      # この回数続けて間違えたらロック
PIN_LOCK_MINUTES = 5

DEFAULT_SETTINGS = {
    "holiday_allowance_type": "fixed",  # fixed: 1日あたり定額 / rate: 割増率
    "holiday_allowance_value": "0",
    "closed_weekdays": "6",             # 月曜=0 ... 日曜=6、カンマ区切り
    "pay_unit_minutes": "15",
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
        CheckConstraint("wage IS NULL OR wage >= 0", name="ck_users_wage"),
    )

    id = db.Column(db.Integer, primary_key=True)
    login_id = db.Column(db.String(50), unique=True, nullable=False)
    name = db.Column(db.String(50), nullable=False)
    role = db.Column(db.String(20), nullable=False, default=ROLE_EMPLOYEE)
    employment_type = db.Column(db.String(20))  # 打刻しない管理者はNULL
    wage = db.Column(db.Integer)                # 正社員は日給、パートは時給(円)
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
    # 管理者が指定する。正社員はTRUEなら日給の半分(FALSEなら短時間でも1日分 = 有給扱い)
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


class MonthlyPayroll(db.Model):
    """管理者が確定した月の給与。確定時点の単価と金額を保存する"""

    __tablename__ = "monthly_payrolls"
    __table_args__ = (
        UniqueConstraint("user_id", "year_month", name="uq_monthly_payrolls_user_month"),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    year_month = db.Column(db.String(7), nullable=False, index=True)  # "YYYY-MM"
    employment_type = db.Column(db.String(20), nullable=False)
    wage = db.Column(db.Integer, nullable=False)
    work_days = db.Column(db.Integer, nullable=False)
    holiday_work_days = db.Column(db.Integer, nullable=False)
    half_days = db.Column(db.Integer, nullable=False, default=0, server_default="0")  # 半日扱いの日数
    total_minutes = db.Column(db.Integer, nullable=False)  # 休憩控除後の月合計
    paid_minutes = db.Column(db.Integer, nullable=False)   # パートは15分単位で切り捨て後
    holiday_allowance_type = db.Column(db.String(10), nullable=False)
    holiday_allowance_value = db.Column(db.String(20), nullable=False)
    base_pay = db.Column(db.Integer, nullable=False)
    holiday_allowance = db.Column(db.Integer, nullable=False)
    total_pay = db.Column(db.Integer, nullable=False)
    closed_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    closed_at = db.Column(db.DateTime, nullable=False, default=datetime.now)

    user = db.relationship("User", foreign_keys=[user_id])
    closer = db.relationship("User", foreign_keys=[closed_by])

    @staticmethod
    def is_month_closed(year_month: str) -> bool:
        return db.session.query(MonthlyPayroll.id).filter_by(year_month=year_month).first() is not None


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
