import csv
import io
import json
import os
from datetime import date, datetime, timedelta
from functools import wraps

import click
from flask import Flask, Response, abort, flash, redirect, render_template, request, url_for
from flask_login import LoginManager, current_user, login_required, login_user, logout_user

import calc
from models import (FULLTIME, PARTTIME, ROLE_ADMIN, MonthlyPayroll, RecordEdit, Setting, TimeRecord,
                    User, add_missing_columns, db)

app = Flask(__name__, instance_relative_config=True)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-change-me")
os.makedirs(app.instance_path, exist_ok=True)
# テストでは環境変数 DATABASE_URL で別のDBを指定する
app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get(
    "DATABASE_URL", "sqlite:///" + os.path.join(app.instance_path, "koeki.db"))
db.init_app(app)

login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message = "ログインしてください"


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not current_user.is_admin:
            abort(403)
        return view(*args, **kwargs)
    return wrapped


# ---------- テンプレート用の表示形式 ----------

@app.template_filter("hm")
def format_minutes(minutes):
    """480 → "8:00" """
    if minutes is None:
        return ""
    return f"{minutes // 60}:{minutes % 60:02d}"


@app.template_filter("wd")
def format_weekday(d):
    return "月火水木金土日"[d.weekday()]


@app.template_filter("record_text")
def format_record_json(value):
    """修正履歴のJSON → "09:00〜18:00(休日出勤)備考: …" """
    if not value:
        return "—"
    d = json.loads(value)
    text = d["clock_in"][11:16] + "〜" + (d["clock_out"][11:16] if d["clock_out"] else "")
    if d["is_holiday_work"]:
        text += "(休日出勤)"
    if d.get("is_half_day"):  # この項目を追加する前の履歴にはキーがない
        text += "(半日扱い)"
    if d["note"]:
        text += f" 備考: {d['note']}"
    return text


# ---------- 共通の処理 ----------

def is_closed_day(d: date) -> bool:
    closed = Setting.get("closed_weekdays").split(",")
    return str(d.weekday()) in closed


def month_range(month: str):
    """"YYYY-MM" から (月初, 翌月初) を返す。不正な値なら今月"""
    try:
        y, m = map(int, month.split("-"))
        start = date(y, m, 1)
    except ValueError:
        start = date.today().replace(day=1)
    end = (start + timedelta(days=32)).replace(day=1)
    return start, end


def month_records(user_id: int, start: date, end: date):
    return (TimeRecord.query
            .filter(TimeRecord.user_id == user_id, TimeRecord.work_date >= start, TimeRecord.work_date < end)
            .order_by(TimeRecord.work_date).all())


def summarize(user: User, records) -> dict | None:
    if user.employment_type is None:
        return None
    return calc.monthly_summary(
        user.employment_type, user.wage or 0, records,
        Setting.get("holiday_allowance_type"), Setting.get("holiday_allowance_value"),
        int(Setting.get("pay_unit_minutes")),
    )


def closed_payroll(user: User, start: date) -> dict | None:
    """確定済みの月なら、確定時点の金額を monthly_summary と同じ形で返す"""
    row = MonthlyPayroll.query.filter_by(user_id=user.id, year_month=start.strftime("%Y-%m")).first()
    if row is None:
        return None
    return {k: getattr(row, k) for k in PAYROLL_KEYS} | {"closed": True}


PAYROLL_KEYS = ("work_days", "half_days", "holiday_work_days", "total_minutes", "paid_minutes",
                "base_pay", "holiday_allowance", "total_pay")


def month_payroll(user: User, start: date, records) -> dict | None:
    """確定済みなら確定額、未確定なら今の単価と設定で計算した見込み額"""
    closed = closed_payroll(user, start)
    if closed:
        return closed
    summary = summarize(user, records)
    return summary | {"closed": False} if summary else None


def kiosk_users():
    return (User.query.filter(User.is_active.is_(True), User.pin_hash.isnot(None))
            .order_by(User.display_order, User.id).all())


def today_record(user: User):
    return TimeRecord.query.filter_by(user_id=user.id, work_date=date.today()).first()


def employee_users():
    """打刻する人(雇用区分がある人)。退職者も含む"""
    return (User.query.filter(User.employment_type.isnot(None))
            .order_by(User.is_active.desc(), User.display_order, User.id).all())


def is_closed_month(d: date) -> bool:
    return MonthlyPayroll.is_month_closed(d.strftime("%Y-%m"))


# ---------- ログイン(L1) ----------

@app.route("/")
def index():
    if not current_user.is_authenticated:
        return redirect(url_for("login"))
    return redirect(url_for("admin_index" if current_user.is_admin else "my_records"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = User.query.filter_by(login_id=request.form.get("login_id", "").strip()).first()
        if user and user.check_password(request.form.get("password", "")) and login_user(user):
            return redirect(url_for("index"))
        flash("ログインIDまたはパスワードが違います", "danger")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))


# ---------- 打刻端末(K1〜K4) ----------

@app.route("/kiosk")
def kiosk():
    return render_template("kiosk.html", users=kiosk_users())


@app.route("/kiosk/<int:user_id>", methods=["GET", "POST"])
def kiosk_punch(user_id):
    user = db.session.get(User, user_id)
    if user is None or not user.is_active or user.pin_hash is None:
        abort(404)
    record = today_record(user)

    if request.method == "POST":
        now = datetime.now().replace(microsecond=0)
        action = request.form.get("action")
        if user.is_pin_locked(now):
            flash("暗証番号を続けて間違えたため、しばらく打刻できません", "danger")
        elif not user.check_pin(request.form.get("pin", ""), now):
            db.session.commit()  # 失敗回数を保存する
            flash("暗証番号が違います", "danger")
        elif action == "in" and record is None:
            db.session.add(TimeRecord(user=user, work_date=now.date(), clock_in=now,
                                      is_holiday_work=is_closed_day(now.date())))
            db.session.commit()
            return render_template("kiosk_done.html", user=user, time=now, label="出勤")
        elif action == "out" and record and record.clock_out is None and now > record.clock_in:
            record.clock_out = now
            db.session.commit()
            return render_template("kiosk_done.html", user=user, time=now, label="退勤")
        else:
            db.session.commit()
            flash("この操作はできません(すでに打刻済みです)", "warning")
        return redirect(url_for("kiosk_punch", user_id=user.id))

    return render_template("kiosk_pin.html", user=user, record=record)


# ---------- 従業員(E1) ----------

@app.route("/me/records")
@login_required
def my_records():
    start, end = month_range(request.args.get("month", ""))
    records = month_records(current_user.id, start, end)
    rows = [(r, calc.work_minutes(r.clock_in, r.clock_out) if r.clock_out else None) for r in records]
    return render_template(
        "my_records.html", rows=rows, summary=month_payroll(current_user, start, records), month=start,
        prev_month=(start - timedelta(days=1)).strftime("%Y-%m"), next_month=end.strftime("%Y-%m"),
    )


# ---------- 管理者(A1) ----------

@app.route("/admin")
@admin_required
def admin_index():
    today = [(u, today_record(u)) for u in kiosk_users()]
    forgotten = (TimeRecord.query
                 .filter(TimeRecord.clock_out.is_(None), TimeRecord.work_date < date.today())
                 .order_by(TimeRecord.work_date).all())
    return render_template("admin_index.html", today=today, forgotten=forgotten)


# ---------- 管理者: 勤務一覧(A2) ----------

@app.route("/admin/records")
@admin_required
def admin_records():
    employees = employee_users()
    user_id = request.args.get("user_id", type=int)
    user = next((u for u in employees if u.id == user_id), employees[0] if employees else None)
    start, end = month_range(request.args.get("month", ""))
    records = month_records(user.id, start, end) if user else []
    rows = [(r, calc.work_minutes(r.clock_in, r.clock_out) if r.clock_out else None) for r in records]
    return render_template(
        "admin_records.html", employees=employees, user=user, rows=rows,
        summary=month_payroll(user, start, records) if user else None, month=start,
        closed=is_closed_month(start),
        prev_month=(start - timedelta(days=1)).strftime("%Y-%m"), next_month=end.strftime("%Y-%m"),
    )


# ---------- 管理者: 打刻の修正・追加(A3) ----------

def parse_time(value: str):
    return datetime.strptime(value, "%H:%M").time() if value else None


def read_record_form() -> dict:
    f = request.form
    return {
        "work_date": f.get("work_date", ""),
        "clock_in": f.get("clock_in", ""),
        "clock_out": f.get("clock_out", ""),
        "is_holiday_work": f.get("is_holiday_work") == "on",
        "is_half_day": f.get("is_half_day") == "on",
        "note": f.get("note", "").strip(),
        "reason": f.get("reason", "").strip(),
    }


def form_from_record(record: TimeRecord) -> dict:
    return {
        "work_date": record.work_date.isoformat(),
        "clock_in": record.clock_in.strftime("%H:%M"),
        "clock_out": record.clock_out.strftime("%H:%M") if record.clock_out else "",
        "is_holiday_work": record.is_holiday_work,
        "is_half_day": record.is_half_day,
        "note": record.note or "",
        "reason": "",
    }


def apply_record_form(record: TimeRecord, user: User, form: dict) -> str | None:
    """フォームの値を検証して record に反映する。問題があればエラーメッセージを返す"""
    try:
        work_date = date.fromisoformat(form["work_date"])
        clock_in = parse_time(form["clock_in"])
        clock_out = parse_time(form["clock_out"])
    except ValueError:
        return "日付または時刻の形式が正しくありません"
    if clock_in is None:
        return "出勤時刻を入力してください"
    if clock_out is not None and clock_out <= clock_in:
        return "退勤時刻は出勤時刻より後にしてください"
    if not form["reason"]:
        return "修正理由を入力してください"
    if is_closed_month(work_date):
        return f"{work_date.year}年{work_date.month}月は給与を確定済みのため修正できません"
    duplicate = TimeRecord.query.filter(TimeRecord.user_id == record.user_id, TimeRecord.work_date == work_date,
                                        TimeRecord.id != record.id).first()
    if duplicate:
        return "この日の記録はすでにあります"

    record.work_date = work_date
    record.clock_in = datetime.combine(work_date, clock_in)
    record.clock_out = datetime.combine(work_date, clock_out) if clock_out else None
    record.is_holiday_work = form["is_holiday_work"]
    # 半日扱いは日給で計算する正社員だけ(パートは時間で計算するので使わない)
    record.is_half_day = form["is_half_day"] and user.employment_type == FULLTIME
    record.note = form["note"] or None
    return None


def log_edit(action: str, record: TimeRecord, record_id, before: dict | None, after: dict | None, reason: str):
    db.session.add(RecordEdit(
        record_id=record_id, target_user_id=record.user_id, work_date=record.work_date,
        edited_by=current_user.id, action=action, reason=reason,
        before_json=json.dumps(before, ensure_ascii=False) if before else None,
        after_json=json.dumps(after, ensure_ascii=False) if after else None,
    ))


def records_url(record: TimeRecord):
    return url_for("admin_records", user_id=record.user_id, month=record.work_date.strftime("%Y-%m"))


@app.route("/admin/records/new", methods=["GET", "POST"])
@admin_required
def admin_record_new():
    user = db.get_or_404(User, request.args.get("user_id", type=int))
    if request.method == "POST":
        form = read_record_form()
        # user=user で作るとセッションに入り、検証中の問い合わせで未完成のまま保存されるため user_id で作る
        record = TimeRecord(user_id=user.id)
        error = apply_record_form(record, user, form)
        if error:
            flash(error, "danger")
        else:
            db.session.add(record)
            db.session.flush()  # record.id を確定させる
            log_edit("create", record, record.id, None, record.to_dict(), form["reason"])
            db.session.commit()
            flash("記録を追加しました", "success")
            return redirect(records_url(record))
    else:
        d = request.args.get("date") or date.today().isoformat()
        try:
            holiday = is_closed_day(date.fromisoformat(d))
        except ValueError:
            d, holiday = date.today().isoformat(), False
        form = {"work_date": d, "clock_in": "", "clock_out": "", "is_holiday_work": holiday, "is_half_day": False,
                "note": "", "reason": ""}
    return render_template("admin_record_form.html", form=form, user=user, record=None)


@app.route("/admin/records/<int:record_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_record_edit(record_id):
    record = db.get_or_404(TimeRecord, record_id)
    if request.method == "POST":
        form = read_record_form()
        form["work_date"] = record.work_date.isoformat()  # 修正では日付は変えない
        before = record.to_dict()
        error = apply_record_form(record, record.user, form)
        if error:
            flash(error, "danger")
        elif record.to_dict() == before:
            flash("変更がなかったため、保存しませんでした", "info")
            return redirect(records_url(record))
        else:
            log_edit("update", record, record.id, before, record.to_dict(), form["reason"])
            db.session.commit()
            flash("記録を修正しました", "success")
            return redirect(records_url(record))
    else:
        form = form_from_record(record)
    return render_template("admin_record_form.html", form=form, user=record.user, record=record)


@app.route("/admin/records/<int:record_id>/delete", methods=["POST"])
@admin_required
def admin_record_delete(record_id):
    record = db.get_or_404(TimeRecord, record_id)
    reason = request.form.get("reason", "").strip()
    if is_closed_month(record.work_date):
        flash("給与を確定済みの月のため削除できません", "danger")
    elif not reason:
        flash("削除の理由を入力してください", "danger")
    else:
        url = records_url(record)
        # 履歴は残す。削除後は record_id を持たず、従業員と日付で記録を特定する
        log_edit("delete", record, None, record.to_dict(), None, reason)
        db.session.delete(record)
        db.session.commit()
        flash("記録を削除しました", "success")
        return redirect(url)
    return redirect(url_for("admin_record_edit", record_id=record.id))


# ---------- 管理者: 修正履歴(A4) ----------

@app.route("/admin/edits")
@admin_required
def admin_edits():
    edits = RecordEdit.query.order_by(RecordEdit.edited_at.desc(), RecordEdit.id.desc()).limit(200).all()
    return render_template("admin_edits.html", edits=edits)


# ---------- 管理者: 給与計算(A5) ----------

def payroll_rows(start: date, end: date) -> list[dict]:
    """月次給与の一覧。確定済みの月は確定時の値、未確定の月は今の単価と設定で計算する

    対象: 確定済みの月はその月に確定した人。未確定の月は在籍中の従業員と、その月に記録がある退職者
    """
    ym = start.strftime("%Y-%m")
    closed = MonthlyPayroll.query.filter_by(year_month=ym).all()
    if closed:
        rows = [{"user": p.user, "employment_type": p.employment_type, "wage": p.wage, "open_records": 0}
                | {k: getattr(p, k) for k in PAYROLL_KEYS} for p in closed]
        return sorted(rows, key=lambda r: (r["user"].display_order, r["user"].id))

    rows = []
    for user in employee_users():
        records = month_records(user.id, start, end)
        if not user.is_active and not records:
            continue
        rows.append({"user": user, "employment_type": user.employment_type, "wage": user.wage or 0,
                     "open_records": sum(1 for r in records if r.clock_out is None)}
                    | summarize(user, records))
    return rows


@app.route("/admin/payroll")
@admin_required
def admin_payroll():
    start, end = month_range(request.args.get("month", ""))
    rows = payroll_rows(start, end)
    closed = MonthlyPayroll.query.filter_by(year_month=start.strftime("%Y-%m")).first()
    return render_template(
        "admin_payroll.html", rows=rows, month=start, closed=closed,
        total=sum(r["total_pay"] for r in rows), open_records=sum(r["open_records"] for r in rows),
        allowance_type=Setting.get("holiday_allowance_type"), allowance_value=Setting.get("holiday_allowance_value"),
        prev_month=(start - timedelta(days=1)).strftime("%Y-%m"), next_month=end.strftime("%Y-%m"),
    )


@app.route("/admin/payroll/close", methods=["POST"])
@admin_required
def admin_payroll_close():
    start, end = month_range(request.form.get("month", ""))
    ym = start.strftime("%Y-%m")
    url = url_for("admin_payroll", month=ym)
    if MonthlyPayroll.is_month_closed(ym):
        flash("この月はすでに確定済みです", "warning")
        return redirect(url)
    if start > date.today():
        flash("まだ始まっていない月は確定できません", "danger")
        return redirect(url)
    rows = payroll_rows(start, end)
    if any(r["open_records"] for r in rows):
        flash("退勤時刻が空の記録があるため確定できません。先に勤務一覧で修正してください", "danger")
        return redirect(url)
    if not rows:
        flash("対象の従業員がいません", "warning")
        return redirect(url)

    allowance_type = Setting.get("holiday_allowance_type")
    allowance_value = Setting.get("holiday_allowance_value")
    for r in rows:
        db.session.add(MonthlyPayroll(
            user_id=r["user"].id, year_month=ym, employment_type=r["employment_type"], wage=r["wage"],
            holiday_allowance_type=allowance_type, holiday_allowance_value=allowance_value,
            closed_by=current_user.id, **{k: r[k] for k in PAYROLL_KEYS},
        ))
    db.session.commit()
    flash(f"{start.year}年{start.month}月の給与を確定しました", "success")
    return redirect(url)


@app.route("/admin/payroll/reopen", methods=["POST"])
@admin_required
def admin_payroll_reopen():
    start, _ = month_range(request.form.get("month", ""))
    ym = start.strftime("%Y-%m")
    deleted = MonthlyPayroll.query.filter_by(year_month=ym).delete()
    db.session.commit()
    if deleted:
        flash(f"{start.year}年{start.month}月の確定を解除しました。記録を修正できます", "success")
    return redirect(url_for("admin_payroll", month=ym))


@app.route("/admin/payroll.csv")
@admin_required
def admin_payroll_csv():
    start, end = month_range(request.args.get("month", ""))
    status = "確定" if is_closed_month(start) else "未確定"
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["年月", "状態", "名前", "雇用区分", "単価(円)", "出勤日数", "うち半日扱い", "休日出勤日数",
                     "勤務時間", "支給対象時間", "基本給(円)", "休日出勤手当(円)", "合計(円)"])
    for r in payroll_rows(start, end):
        writer.writerow([
            start.strftime("%Y-%m"), status, r["user"].name,
            "正社員" if r["employment_type"] == FULLTIME else "パート", r["wage"],
            r["work_days"], r["half_days"], r["holiday_work_days"], format_minutes(r["total_minutes"]),
            format_minutes(r["paid_minutes"]), r["base_pay"], r["holiday_allowance"], r["total_pay"],
        ])
    # Excelで文字化けしないように BOM付きUTF-8 にする
    filename = f"payroll_{start.strftime('%Y-%m')}.csv"
    return Response("﻿" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={filename}"})


# ---------- 初期データ ----------

@app.cli.command("init-db")
@click.option("--demo", is_flag=True, help="動作確認用の従業員も作る")
def init_db(demo):
    """テーブルを作り、管理者アカウント(admin / admin)を作る。既存のDBには不足している列を追加する"""
    db.create_all()
    for name in add_missing_columns():
        click.echo(f"列を追加: {name}")
    accounts = [dict(login_id="admin", name="管理者", role=ROLE_ADMIN, password="admin")]
    if demo:
        accounts += [
            dict(login_id="yamada", name="山田", employment_type=FULLTIME, wage=10000,
                 password="yamada", pin="1111", display_order=1),
            dict(login_id="suzuki", name="鈴木", employment_type=PARTTIME, wage=1100,
                 password="suzuki", pin="2222", display_order=2),
        ]
    for a in accounts:
        if User.query.filter_by(login_id=a["login_id"]).first():
            continue
        password, pin = a.pop("password"), a.pop("pin", None)
        user = User(**a)
        user.set_password(password)
        if pin:
            user.set_pin(pin)
        db.session.add(user)
        click.echo(f"作成: {user.name}(ID: {user.login_id} / パスワード: {password}"
                   + (f" / 暗証番号: {pin}" if pin else "") + ")")
    db.session.commit()
    click.echo("初期化しました")


if __name__ == "__main__":
    app.run(debug=True)
