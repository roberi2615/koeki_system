import json
import os
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from functools import wraps

import click
from flask import Flask, Response, abort, flash, redirect, render_template, request, url_for
from flask_login import LoginManager, current_user, login_required, login_user, logout_user

import calc
import demo
import export
from models import (EMPLOYMENT_LABELS, FULLTIME, PARTTIME, ROLE_ADMIN, ROLE_EMPLOYEE, Feedback, RecordEdit,
                    Setting, TimeRecord, User, add_missing_columns, db)

app = Flask(__name__, instance_relative_config=True)
os.makedirs(app.instance_path, exist_ok=True)


def load_secret_key() -> str:
    """セッションの署名に使う鍵。環境変数 SECRET_KEY がなければ instance/secret_key に作って使い続ける"""
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    path = os.path.join(app.instance_path, "secret_key")
    if not os.path.exists(path):
        with open(path, "w", encoding="ascii") as f:
            f.write(secrets.token_hex(32))
    with open(path, encoding="ascii") as f:
        return f.read().strip()


app.config["SECRET_KEY"] = load_secret_key()
# テストでは環境変数 DATABASE_URL で別のDBを指定する
app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get(
    "DATABASE_URL", "sqlite:///" + os.path.join(app.instance_path, "koeki.db"))
db.init_app(app)
# 実証実験(他チームに触ってもらう)用のモード。run_demo.py が DEMO_MODE=1 にして起動する
app.config["DEMO_MODE"] = os.environ.get("DEMO_MODE") == "1"

login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message = "ログインしてください"


@login_manager.user_loader
def load_user(user_id):
    # 退職(無効)にした人は、ログイン中でも次の操作からログアウト扱いにする
    user = db.session.get(User, int(user_id))
    return user if user and user.is_active else None


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not current_user.is_admin:
            abort(403)
        return view(*args, **kwargs)
    return wrapped


# ---------- テンプレート用の表示形式 ----------

app.add_template_filter(calc.format_hm, "hm")


@app.context_processor
def inject_demo():
    return {"demo_mode": app.config["DEMO_MODE"], "demo_pin": demo.demo_pin}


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
        text += "(半日)"
    if d["note"]:
        text += f" 備考: {d['note']}"
    return text


# ---------- 共通の処理 ----------

def closed_weekdays() -> set[int]:
    """定休日の曜日(月曜=0 ... 日曜=6)"""
    return {int(v) for v in Setting.get("closed_weekdays").split(",") if v.strip().isdigit()}


def is_closed_day(d: date) -> bool:
    return d.weekday() in closed_weekdays()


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


def kiosk_users():
    return (User.query.filter(User.is_active.is_(True), User.pin_hash.isnot(None))
            .order_by(User.display_order, User.id).all())


def today_record(user: User, day: date | None = None):
    return TimeRecord.query.filter_by(user_id=user.id, work_date=day or date.today()).first()


def employee_users():
    """打刻する人(雇用区分がある人)。退職者も含む"""
    return (User.query.filter(User.employment_type.isnot(None))
            .order_by(User.is_active.desc(), User.display_order, User.id).all())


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


# 出勤してからこの分数のうちは退勤にしない(続けて2回打刻して、すぐ退勤になるのを防ぐ)
MIN_MINUTES_BEFORE_CLOCK_OUT = 5


def next_action(record: TimeRecord | None) -> str | None:
    """今日の記録から次の打刻を決める。"in"(未出勤)/ "out"(勤務中)/ None(退勤済み)"""
    if record is None:
        return "in"
    return "out" if record.clock_out is None else None


def auto_punch(user: User, now: datetime) -> tuple[TimeRecord | None, str | None, str | None]:
    """本人確認が済んだ人の打刻。出勤か退勤かは今日の記録から自動で決める
    (暗証番号でも、今後追加する指紋認証でも、本人を特定したらこれを呼ぶ)。

    (記録, "出勤" か "退勤", エラーメッセージ) を返す。commit は呼び出し側で行う
    """
    record = today_record(user, now.date())
    action = next_action(record)
    if action == "in":
        record = TimeRecord(user=user, work_date=now.date(), clock_in=now, is_holiday_work=is_closed_day(now.date()))
        db.session.add(record)
        return record, "出勤", None
    if action == "out":
        if now < record.clock_in + timedelta(minutes=MIN_MINUTES_BEFORE_CLOCK_OUT):
            return record, None, (f"{record.clock_in:%H:%M} に出勤済みです。出勤から{MIN_MINUTES_BEFORE_CLOCK_OUT}分たつまでは"
                                  "退勤できません(続けて2回打刻したときに退勤にならないようにしています)")
        record.clock_out = now
        return record, "退勤", None
    return record, None, f"今日は退勤済みです({record.clock_in:%H:%M}〜{record.clock_out:%H:%M})"


@app.route("/kiosk/<int:user_id>", methods=["GET", "POST"])
def kiosk_punch(user_id):
    user = db.session.get(User, user_id)
    if user is None or not user.is_active or user.pin_hash is None:
        abort(404)

    if request.method == "POST":
        now = datetime.now().replace(microsecond=0)
        if user.is_pin_locked(now):
            flash("暗証番号を続けて間違えたため、しばらく打刻できません", "danger")
        elif not user.check_pin(request.form.get("pin", ""), now):
            db.session.commit()  # 失敗回数を保存する
            flash("暗証番号が違います", "danger")
        else:
            record, label, error = auto_punch(user, now)
            db.session.commit()  # 打刻と、暗証番号の失敗回数のリセットを保存する
            if error:
                flash(error, "warning")
            else:
                worked = calc.work_minutes(record.clock_in, record.clock_out) if label == "退勤" else None
                return render_template("kiosk_done.html", user=user, time=now, label=label, worked=worked)
        return redirect(url_for("kiosk_punch", user_id=user.id))

    record = today_record(user)
    return render_template("kiosk_pin.html", user=user, record=record, action=next_action(record))


# ---------- 従業員(E1) ----------

@app.route("/me/records")
@login_required
def my_records():
    start, end = month_range(request.args.get("month", ""))
    records = month_records(current_user.id, start, end)
    rows = [(r, calc.work_minutes(r.clock_in, r.clock_out) if r.clock_out else None) for r in records]
    return render_template(
        "my_records.html", rows=rows, summary=calc.summarize(records), month=start,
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
        summary=calc.summarize(records) if user else None, month=start,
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
    duplicate = TimeRecord.query.filter(TimeRecord.user_id == record.user_id, TimeRecord.work_date == work_date,
                                        TimeRecord.id != record.id).first()
    if duplicate:
        return "この日の記録はすでにあります"

    record.work_date = work_date
    record.clock_in = datetime.combine(work_date, clock_in)
    record.clock_out = datetime.combine(work_date, clock_out) if clock_out else None
    record.is_holiday_work = form["is_holiday_work"]
    record.is_half_day = form["is_half_day"]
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
    if not reason:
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


# ---------- 管理者: データ出力(A5)・出力形式(A9) ----------

EXPORT_KINDS = {"detail": "明細(1日1人1行)", "summary": "集計(1人1行)"}
EXPORT_SHEET_NAMES = {"detail": "明細", "summary": "集計"}
MAX_EXPORT_DAYS = 366


def export_format() -> dict:
    return export.load_format(Setting.get("export_format"))


def read_export_args() -> dict:
    """出力条件を読む。不正な値は既定値に直し、直せないものは error に入れる"""
    a = request.args
    opts = {
        "kind": a.get("kind") if a.get("kind") in EXPORT_KINDS else "detail",
        "period": "range" if a.get("period") == "range" else "month",
        "target": a.get("target", "all"),
        "error": None,
    }
    month_start, month_end = month_range(a.get("month", ""))
    opts["month"] = month_start.strftime("%Y-%m")
    start, last = month_start, month_end - timedelta(days=1)
    if opts["period"] == "range":
        try:
            start, last = date.fromisoformat(a.get("start", "")), date.fromisoformat(a.get("end", ""))
        except ValueError:
            opts["error"] = "期間の開始日と終了日を入力してください"
        else:
            if last < start:
                opts["error"] = "終了日は開始日以降にしてください"
            elif (last - start).days >= MAX_EXPORT_DAYS:
                opts["error"] = f"期間は{MAX_EXPORT_DAYS}日以内にしてください"
    opts["start"], opts["last"] = start, last
    return opts


def export_targets(target: str, start: date, last: date) -> list[tuple[User, list]]:
    """(従業員, 期間内の記録) の並び。退職者はその期間に記録がある場合だけ含める"""
    users = employee_users()
    if target in EMPLOYMENT_LABELS:
        users = [u for u in users if u.employment_type == target]
    elif target.startswith("user:"):
        users = [u for u in users if str(u.id) == target[5:]]
    result = []
    for user in users:
        records = month_records(user.id, start, last + timedelta(days=1))
        if user.is_active or records:
            result.append((user, records))
    return result


def build_export(opts: dict, fmt: dict, typed: bool = False) -> tuple[list[str], list[list], dict]:
    """(見出し, 行, 注意点) を返す。typed=True なら数値の列を数値のまま返す(Excel用)"""
    targets = export_targets(opts["target"], opts["start"], opts["last"])
    records = [r for _, rs in targets for r in rs]
    notes = {
        "open_records": sum(1 for r in records if r.clock_out is None),
        "no_code": [u.name for u, _ in targets if not u.employee_code],
    }
    if opts["kind"] == "summary":
        values = [export.summary_values(u, rs, opts["start"], opts["last"]) for u, rs in targets]
    else:
        order = {u.id: i for i, (u, _) in enumerate(targets)}
        records.sort(key=lambda r: (r.work_date, order[r.user_id]))
        ids = [r.id for r in records]
        edited = {rid for (rid,) in db.session.query(RecordEdit.record_id)
                  .filter(RecordEdit.record_id.in_(ids)).distinct()} if ids else set()
        values = [export.detail_values(r, edited) for r in records]
    header, rows = export.build_table(opts["kind"], values, fmt, typed=typed)
    return header, rows, notes


@app.route("/admin/export")
@admin_required
def admin_export():
    opts, fmt = read_export_args(), export_format()
    header, rows, notes = build_export(opts, fmt) if not opts["error"] else ([], [], {})
    if opts["error"] and "kind" in request.args:
        flash(opts["error"], "danger")
    return render_template("admin_export.html", opts=opts, fmt=fmt, header=header, rows=rows, notes=notes,
                           employees=employee_users(), kinds=EXPORT_KINDS, encodings=export.ENCODINGS,
                           employment_labels=EMPLOYMENT_LABELS)


@app.route("/admin/export.csv")
@admin_required
def admin_export_csv():
    opts, fmt = read_export_args(), export_format()
    if opts["error"]:
        flash(opts["error"], "danger")
        return redirect(url_for("admin_export", **request.args))
    header, rows, _ = build_export(opts, fmt)
    filename = f"{opts['kind']}_{opts['start']:%Y%m%d}-{opts['last']:%Y%m%d}.csv"
    charset = "utf-8" if fmt["encoding"] == "utf-8-sig" else "shift_jis"
    data = export.to_csv(header if fmt["header_row"] else None, rows, fmt["encoding"])
    return Response(data, headers={"Content-Type": f"text/csv; charset={charset}",
                                   "Content-Disposition": f"attachment; filename={filename}"})


@app.route("/admin/export.xlsx")
@admin_required
def admin_export_xlsx():
    """Excel出力。選んだ期間・従業員の明細と集計を別シートにする(出力する内容の選択に関係なく両方)"""
    opts, fmt = read_export_args(), export_format()
    if opts["error"]:
        flash(opts["error"], "danger")
        return redirect(url_for("admin_export", **request.args))
    sheets = []
    for kind in EXPORT_KINDS:
        header, rows, _ = build_export({**opts, "kind": kind}, fmt, typed=True)
        sheets.append((EXPORT_SHEET_NAMES[kind], header, rows))
    filename = f"kintai_{opts['start']:%Y%m%d}-{opts['last']:%Y%m%d}.xlsx"
    return Response(export.to_xlsx(sheets), headers={
        "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "Content-Disposition": f"attachment; filename={filename}"})


def read_format_form() -> tuple[dict, str | None]:
    """出力形式の画面の入力を読む。列は「出力する」にチェックした列を、順番の数字の小さい順に並べる"""
    f = request.form
    fmt = {
        "encoding": f.get("encoding"), "date_format": f.get("date_format"),
        "clock_format": f.get("clock_format"), "flag_style": f.get("flag_style"),
        "header_row": f.get("header_row") == "on",
    }
    for kind, columns in export.COLUMNS.items():
        chosen = []
        for i, key in enumerate(columns):
            if f.get(f"{kind}-{key}-on") != "on":
                continue
            try:
                order = int(f.get(f"{kind}-{key}-order") or 9999)  # 空欄は最後に並べる
            except ValueError:
                return {}, "順番は数字で入力してください"
            chosen.append((order, i, {"key": key, "header": f.get(f"{kind}-{key}-header", "").strip(),
                                      "unit": f.get(f"{kind}-{key}-unit")}))
        if not chosen:
            return {}, f"{EXPORT_KINDS[kind]}の列を1つ以上選んでください"
        fmt[kind] = [c for _, _, c in sorted(chosen, key=lambda x: (x[0], x[1]))]
    return export.load_format(export.dump_format(fmt)), None


@app.route("/admin/export/format", methods=["GET", "POST"])
@admin_required
def admin_export_format():
    if request.method == "POST":
        if request.form.get("reset"):
            Setting.set("export_format", "")
            db.session.commit()
            flash("出力形式を初期設定に戻しました", "success")
            return redirect(url_for("admin_export_format"))
        fmt, error = read_format_form()
        if error:
            flash(error, "danger")
        else:
            Setting.set("export_format", export.dump_format(fmt))
            db.session.commit()
            flash("出力形式を保存しました。プレビューで確認してください", "success")
            return redirect(url_for("admin_export"))
    fmt = export_format()
    # 画面の表: 出力する列を設定の順に並べ、残りの列はその後ろに並べる
    tables = {}
    for kind, columns in export.COLUMNS.items():
        chosen = {c["key"]: (n, c) for n, c in enumerate(fmt[kind], start=1)}
        rows = []
        for key, (label, col_type) in columns.items():
            n, c = chosen.get(key, (None, None))
            rows.append({"key": key, "label": label, "type": col_type, "on": c is not None,
                         "order": n or "", "header": c["header"] if c else label,
                         "unit": c.get("unit", "hm") if c else "hm"})
        rows.sort(key=lambda r: (not r["on"], r["order"] or 0))
        tables[kind] = rows
    return render_template("admin_export_format.html", fmt=fmt, tables=tables, kinds=EXPORT_KINDS,
                           encodings=export.ENCODINGS, date_formats=export.DATE_FORMATS,
                           clock_formats=export.CLOCK_FORMATS, units=export.DURATION_UNITS,
                           flag_styles=export.FLAG_STYLES)


# ---------- 管理者: 設定(A8) ----------

WEEKDAY_LABELS = ("月", "火", "水", "木", "金", "土", "日")


@app.route("/admin/settings", methods=["GET", "POST"])
@admin_required
def admin_settings():
    if request.method == "POST":
        chosen = sorted({int(v) for v in request.form.getlist("closed_weekdays")
                         if v.isdigit() and 0 <= int(v) <= 6})
        if len(chosen) == 7:
            flash("すべての曜日を定休日にはできません", "danger")
        else:
            Setting.set("closed_weekdays", ",".join(map(str, chosen)))
            db.session.commit()
            labels = "、".join(WEEKDAY_LABELS[i] for i in chosen) or "なし"
            flash(f"定休日を保存しました(定休日: {labels})", "success")
            return redirect(url_for("admin_settings"))
    return render_template("admin_settings.html", weekdays=WEEKDAY_LABELS, closed=closed_weekdays())


# ---------- 管理者: アカウント管理(A6/A7) ----------

PASSWORD_MIN_LENGTH = 4
ROLE_LABELS = {ROLE_ADMIN: "管理者", ROLE_EMPLOYEE: "従業員"}


@app.route("/admin/users")
@admin_required
def admin_users():
    retired = request.args.get("show") == "retired"
    users = (User.query.filter(User.is_active.is_(not retired))
             .order_by(User.display_order, User.id).all())
    return render_template("admin_users.html", users=users, retired=retired, now=datetime.now(),
                           role_labels=ROLE_LABELS)


def read_user_form() -> dict:
    f = request.form
    return {
        "name": f.get("name", "").strip(),
        "login_id": f.get("login_id", "").strip(),
        "employee_code": f.get("employee_code", "").strip(),
        "role": f.get("role", ""),
        "employment_type": f.get("employment_type", ""),
        "display_order": f.get("display_order", "").strip(),
        "is_active": f.get("is_active") == "on",
        "password": f.get("password", ""),
        "pin": f.get("pin", "").strip(),
        "clear_pin": f.get("clear_pin") == "on",
        "unlock_pin": f.get("unlock_pin") == "on",
    }


def form_from_user(user: User) -> dict:
    return {
        "name": user.name, "login_id": user.login_id, "employee_code": user.employee_code or "",
        "role": user.role, "employment_type": user.employment_type or "",
        "display_order": str(user.display_order), "is_active": user.is_active,
        "password": "", "pin": "", "clear_pin": False, "unlock_pin": False,
    }


def apply_user_form(user: User, form: dict) -> str | None:
    """フォームの値を検証して user に反映する。問題があればエラーメッセージを返す。user.id が None なら新規"""
    is_new = user.id is None
    is_self = not is_new and user.id == current_user.id
    if app.config["DEMO_MODE"] and not is_new and user.role == ROLE_ADMIN:
        # 他のチームがログインできなくならないように、体験用の管理者アカウントは変えられなくする
        return "実証実験中のため、管理者アカウントは変更できません(従業員のアカウントは変更できます)"
    employment_type = form["employment_type"] or None
    if not form["name"]:
        return "名前を入力してください"
    if not form["login_id"]:
        return "ログインIDを入力してください"
    same_login = User.query.filter_by(login_id=form["login_id"]).first()
    if same_login and same_login.id != user.id:
        return "このログインIDはすでに使われています"
    if form["role"] not in ROLE_LABELS:
        return "権限を選んでください"
    if employment_type not in (None, *EMPLOYMENT_LABELS):
        return "雇用区分を選んでください"
    if form["role"] == ROLE_EMPLOYEE and employment_type is None:
        return "従業員は雇用区分を選んでください"
    if employment_type and not form["employee_code"]:
        return "打刻する人(雇用区分がある人)は社員番号を入力してください。給与ソフトの従業員コードと同じにします"
    if form["employee_code"]:
        same_code = User.query.filter_by(employee_code=form["employee_code"]).first()
        if same_code and same_code.id != user.id:
            return f"この社員番号はすでに {same_code.name} さんに使われています"
    try:
        display_order = int(form["display_order"] or 0)
    except ValueError:
        return "表示順は数字で入力してください"
    if is_new and not form["password"]:
        return "パスワードを入力してください"
    if form["password"] and len(form["password"]) < PASSWORD_MIN_LENGTH:
        return f"パスワードは{PASSWORD_MIN_LENGTH}文字以上にしてください"
    if form["pin"] and not (len(form["pin"]) == 4 and form["pin"].isdigit()):
        return "暗証番号は4桁の数字にしてください"
    if form["pin"] and employment_type is None:
        return "暗証番号は打刻する人(雇用区分がある人)だけ設定できます"
    if is_self and form["role"] != ROLE_ADMIN:
        return "自分の権限は管理者から変えられません"
    if is_self and not form["is_active"]:
        return "自分を退職(無効)にはできません"

    user.name = form["name"]
    user.login_id = form["login_id"]
    user.employee_code = form["employee_code"] or None
    user.role = form["role"]
    user.employment_type = employment_type
    user.display_order = display_order
    user.is_active = form["is_active"]
    if form["password"]:
        user.set_password(form["password"])
    if form["pin"]:
        user.set_pin(form["pin"])  # 失敗回数とロックも元に戻る
    elif form["clear_pin"] or employment_type is None:
        user.pin_hash = None  # 打刻画面に出なくなる
    if form["unlock_pin"]:
        user.pin_failed_count = 0
        user.pin_locked_until = None
    return None


@app.route("/admin/users/new", methods=["GET", "POST"])
@admin_required
def admin_user_new():
    if request.method == "POST":
        form = read_user_form()
        user = User()
        error = apply_user_form(user, form)
        if error:
            flash(error, "danger")
        else:
            db.session.add(user)
            db.session.commit()
            flash(f"{user.name}さんのアカウントを作成しました", "success")
            return redirect(url_for("admin_users"))
    else:
        next_order = (db.session.query(db.func.max(User.display_order)).scalar() or 0) + 1
        form = {"name": "", "login_id": "", "employee_code": "", "role": ROLE_EMPLOYEE,
                "employment_type": PARTTIME, "display_order": str(next_order), "is_active": True,
                "password": "", "pin": "", "clear_pin": False, "unlock_pin": False}
    form["password"] = form["pin"] = ""  # 入力し直してもらう(画面に残さない)
    return render_template("admin_user_form.html", form=form, user=None, role_labels=ROLE_LABELS,
                           employment_labels=EMPLOYMENT_LABELS, min_length=PASSWORD_MIN_LENGTH)


@app.route("/admin/users/<int:user_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_user_edit(user_id):
    user = db.get_or_404(User, user_id)
    if request.method == "POST":
        form = read_user_form()
        error = apply_user_form(user, form)
        if error:
            db.session.rollback()  # 途中まで反映した値を捨てる
            flash(error, "danger")
        else:
            db.session.commit()
            flash(f"{user.name}さんのアカウントを保存しました", "success")
            return redirect(url_for("admin_users", show=None if user.is_active else "retired"))
    else:
        form = form_from_user(user)
    form["password"] = form["pin"] = ""
    return render_template("admin_user_form.html", form=form, user=user, role_labels=ROLE_LABELS,
                           employment_labels=EMPLOYMENT_LABELS, min_length=PASSWORD_MIN_LENGTH,
                           now=datetime.now())


# ---------- 実証実験(デモモードのときだけ使える) ----------

FEEDBACK_TRIED = ("従業員", "管理者", "両方")
# 立場ごとの質問。tried: この立場の欄に答える人(試した立場)
FEEDBACK_SECTIONS = {
    "employee": {
        "title": "従業員の立場で(打刻・自分の記録)",
        "tried": ("従業員", "両方"),
        "scores": {"emp_punch": "打刻のしやすさ", "emp_records": "自分の勤務記録の見やすさ"},
        "texts": {"emp_good": "良かった点", "emp_improve": "わかりにくかった点・改善してほしい点"},
    },
    "admin": {
        "title": "管理者の立場で(打刻の修正・データ出力)",
        "tried": ("管理者", "両方"),
        "scores": {"adm_edit": "打刻の修正のしやすさ", "adm_export": "データ出力のわかりやすさ"},
        "texts": {"adm_good": "良かった点", "adm_improve": "わかりにくかった点・改善してほしい点"},
    },
}
FEEDBACK_OVERALL = {"score_ease": "全体の使いやすさ"}
# 結果画面・CSVの列の順(見出し, 列名)
FEEDBACK_SCORE_LABELS = {"score_ease": "全体", "emp_punch": "従業員: 打刻", "emp_records": "従業員: 自分の記録",
                         "adm_edit": "管理者: 修正", "adm_export": "管理者: データ出力"}
FEEDBACK_TEXT_LABELS = {"emp_good": "従業員: 良かった点", "emp_improve": "従業員: 改善点",
                        "adm_good": "管理者: 良かった点", "adm_improve": "管理者: 改善点", "other": "その他"}


def demo_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not app.config["DEMO_MODE"]:
            abort(404)
        return view(*args, **kwargs)
    return wrapped


@app.route("/demo")
@demo_required
def demo_guide():
    """体験の手順とアカウント(ログイン不要)"""
    teams = []
    n = 1
    while User.query.filter_by(login_id=demo.team_accounts(n)["admin_login"]).first():
        teams.append(demo.team_accounts(n))
        n += 1
    return render_template("demo_guide.html", teams=teams)


@app.route("/feedback", methods=["GET", "POST"])
@demo_required
def feedback():
    form = {k: "" for k in ("team", "tried", *FEEDBACK_SCORE_LABELS, *FEEDBACK_TEXT_LABELS)}
    if request.method == "POST":
        form = {k: request.form.get(k, "").strip() for k in form}
        values = {"team": form["team"][:50], "tried": form["tried"], "other": form["other"] or None}
        # 答える欄: 全体 + 試した立場の欄。試していない立場の欄は入力があっても保存しない
        required = dict(FEEDBACK_OVERALL)
        for section in FEEDBACK_SECTIONS.values():
            if form["tried"] in section["tried"]:
                required.update(section["scores"])
                values.update({k: form[k] or None for k in section["texts"]})
        values.update({k: int(form[k]) if form[k] in ("1", "2", "3", "4", "5") else None for k in required})
        missing = [label for k, label in required.items() if values[k] is None]
        if not form["team"]:
            flash("チーム名を入力してください", "danger")
        elif form["tried"] not in FEEDBACK_TRIED:
            flash("試した立場を選んでください", "danger")
        elif missing:
            flash("評価(1〜5)を選んでください: " + "、".join(missing), "danger")
        else:
            db.session.add(Feedback(**values))
            db.session.commit()
            flash("回答を送信しました。ご協力ありがとうございました", "success")
            return redirect(url_for("feedback"))
    return render_template("feedback.html", form=form, tried=FEEDBACK_TRIED, sections=FEEDBACK_SECTIONS,
                           overall=FEEDBACK_OVERALL)


@app.route("/admin/feedback")
@admin_required
@demo_required
def admin_feedback():
    items = Feedback.query.order_by(Feedback.created_at.desc()).all()
    averages = {}
    for k in FEEDBACK_SCORE_LABELS:
        answered = [getattr(f, k) for f in items if getattr(f, k) is not None]  # 答えた人だけで平均する
        averages[k] = (sum(answered) / len(answered), len(answered)) if answered else (None, 0)
    return render_template("admin_feedback.html", items=items, averages=averages, sections=FEEDBACK_SECTIONS,
                           score_labels=FEEDBACK_SCORE_LABELS)


@app.route("/admin/feedback.csv")
@admin_required
@demo_required
def admin_feedback_csv():
    items = Feedback.query.order_by(Feedback.created_at).all()
    header = ["回答日時", "チーム", "試した立場", *FEEDBACK_SCORE_LABELS.values(), *FEEDBACK_TEXT_LABELS.values()]
    rows = [[f.created_at.strftime("%Y/%m/%d %H:%M"), f.team, f.tried,
             *("" if getattr(f, k) is None else getattr(f, k) for k in FEEDBACK_SCORE_LABELS),
             *(getattr(f, k) or "" for k in FEEDBACK_TEXT_LABELS)] for f in items]
    return Response(export.to_csv(header, rows, "utf-8-sig"),
                    headers={"Content-Type": "text/csv; charset=utf-8",
                             "Content-Disposition": "attachment; filename=feedback.csv"})


# ---------- 初期データ ----------

@app.cli.command("init-db")
@click.option("--demo", is_flag=True, help="動作確認用の従業員も作る(管理者のパスワードは admin。手動テスト用)")
@click.option("--admin-password", help="作る管理者のパスワード。省略するとランダムに決めて表示する")
def init_db(demo, admin_password):
    """テーブルを作り、管理者アカウント(ID: admin)を作る。既存のDBには不足している列を追加する"""
    db.create_all()
    for name in add_missing_columns():
        click.echo(f"列を追加: {name}")
    if admin_password is None:
        admin_password = "admin" if demo else secrets.token_urlsafe(6)
    if len(admin_password) < PASSWORD_MIN_LENGTH:
        raise click.UsageError(f"パスワードは{PASSWORD_MIN_LENGTH}文字以上にしてください")
    accounts = [dict(login_id="admin", name="管理者", role=ROLE_ADMIN, password=admin_password)]
    if demo:
        accounts += [
            dict(login_id="yamada", name="山田", employee_code="0001", employment_type=FULLTIME,
                 password="yamada", pin="1111", display_order=1),
            dict(login_id="suzuki", name="鈴木", employee_code="0002", employment_type=PARTTIME,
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
    click.echo("初期化しました。管理者のパスワードはログイン後にアカウント画面で変更できます")


def backup_database(dest_dir: str | None = None, keep: int = 30) -> str | None:
    """SQLiteのDBを instance/backups/koeki_YYYYmmdd_HHMMSS.db にコピーし、古いものは keep 個を残して消す。
    使用中でも安全にコピーできる sqlite3 のバックアップ機能を使う。SQLite以外なら何もせず None"""
    src = db.engine.url.database
    if db.engine.url.get_backend_name() != "sqlite" or not src:
        return None
    dest_dir = dest_dir or os.path.join(app.instance_path, "backups")
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, f"koeki_{datetime.now():%Y%m%d_%H%M%S}.db")
    s, d = sqlite3.connect(src), sqlite3.connect(dest)
    try:
        s.backup(d)
    finally:
        s.close()
        d.close()
    old = sorted(f for f in os.listdir(dest_dir) if f.startswith("koeki_") and f.endswith(".db"))
    for name in old[:-keep] if keep > 0 else []:
        os.remove(os.path.join(dest_dir, name))
    return dest


@app.cli.command("set-password")
@click.argument("login_id")
@click.password_option(prompt="新しいパスワード", confirmation_prompt="もう一度")
def set_password(login_id, password):
    """アカウントのパスワードを再設定する(管理者のパスワードを忘れたとき用)。ロック中・退職中でも使える"""
    user = User.query.filter_by(login_id=login_id).first()
    if user is None:
        raise click.UsageError(f"ログインID {login_id} のアカウントはありません")
    if len(password) < PASSWORD_MIN_LENGTH:
        raise click.UsageError(f"パスワードは{PASSWORD_MIN_LENGTH}文字以上にしてください")
    user.set_password(password)
    db.session.commit()
    click.echo(f"{user.name}さん(ID: {login_id})のパスワードを変更しました")


@app.cli.command("backup-db")
@click.option("--keep", default=30, show_default=True, help="残すバックアップの数")
def backup_db(keep):
    """DBのバックアップを instance/backups に作る"""
    path = backup_database(keep=keep)
    click.echo(f"バックアップしました: {path}" if path else "SQLite以外のDBはバックアップできません")


if __name__ == "__main__":
    # 開発用。デバッグ表示(エラー時にソースコードが見える)は FLASK_DEBUG=1 のときだけ。工場での運用は serve.py
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
