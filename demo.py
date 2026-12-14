"""実証実験(他チームに触ってもらう授業)用のデモデータ

DBを作り直し、架空の従業員・勤怠記録・修正履歴と、チームごとの体験用アカウントを作る。
本番用のDB(instance/koeki.db)とは別のDB(instance/demo.db)で使う。起動は run_demo.py から。
"""

import json
import random
import secrets
from datetime import date, datetime, time, timedelta

from models import FULLTIME, PARTTIME, ROLE_ADMIN, ROLE_EMPLOYEE, RecordEdit, TimeRecord, User, db

# 架空の従業員(勤務履歴あり)。(ログインID, 名前, 社員番号, 雇用区分, 暗証番号)
STAFF = [
    ("yamada", "山田", "0001", FULLTIME, "1111"),
    ("tanaka", "田中", "0002", FULLTIME, "2222"),
    ("suzuki", "鈴木", "0003", PARTTIME, "3333"),
    ("takahashi", "高橋", "0004", PARTTIME, "4444"),
    ("ito", "伊藤", "0005", PARTTIME, "5555"),
]
MAX_TEAMS = 20


def team_accounts(n: int) -> dict:
    """チーム n の体験用アカウント。パスワードはログインIDと同じ"""
    return {
        "admin_login": f"team{n}",              # 管理者として試す
        "staff_login": f"staff{n}",             # 従業員として試す(自分の記録)
        "staff_name": f"チーム{n}",              # 打刻画面に出る名前
        "employee_code": f"{9000 + n}",
        "pin": f"{9000 + n}",
    }


def demo_pin(user: User) -> str | None:
    """打刻画面に表示する体験用の暗証番号。デモで作った人以外は None"""
    for login_id, _, _, _, pin in STAFF:
        if user.login_id == login_id:
            return pin
    if user.login_id.startswith("staff") and user.login_id[5:].isdigit():
        return team_accounts(int(user.login_id[5:]))["pin"]
    return None


def _user(login_id, name, password, role=ROLE_EMPLOYEE, **kw) -> User:
    u = User(login_id=login_id, name=name, role=role, **kw)
    u.set_password(password)
    return u


def _work_pattern(rng: random.Random, employment: str, index: int, d: date):
    """その日の (出勤, 退勤, 半日) か、休みなら None"""
    if employment == FULLTIME:
        if d.weekday() == 5 and rng.random() < 0.6:  # 土曜はときどき休み
            return None
        if rng.random() < 0.05:
            return None  # 有給などで休み
        start = time(8, rng.randint(45, 59))
        if rng.random() < 0.06:  # 半日出勤(午前のみ)
            return start, time(12, rng.randint(0, 5)), True
        return start, time(rng.choice([17, 18]), rng.randint(0, 25)), False
    # パートは人によって曜日と時間帯が違う
    days = [(0, 2, 4), (1, 3, 5), (0, 1, 3, 4)][index % 3]
    if d.weekday() not in days or rng.random() < 0.08:
        return None
    shift = [(9, 15), (13, 17), (9, 12)][index % 3]
    return (time(shift[0] - 1, rng.randint(50, 59)) if rng.random() < 0.7 else time(shift[0], rng.randint(0, 3)),
            time(shift[1], rng.randint(0, 10)), False)


def reset_demo(teams: int, today: date | None = None, seed: int = 2026) -> dict:
    """DBを作り直してデモデータを入れる。主催者用の管理者パスワードなどを返す"""
    if not 1 <= teams <= MAX_TEAMS:
        raise ValueError(f"チーム数は1〜{MAX_TEAMS}にしてください")
    today = today or date.today()
    now = datetime.now().replace(second=0, microsecond=0)
    rng = random.Random(seed)

    db.drop_all()
    db.create_all()

    owner_password = secrets.token_urlsafe(6)
    owner = _user("admin", "主催者", owner_password, role=ROLE_ADMIN)
    db.session.add(owner)

    staff = []
    for order, (login_id, name, code, employment, pin) in enumerate(STAFF, start=1):
        u = _user(login_id, name, login_id, employee_code=code, employment_type=employment, display_order=order)
        u.set_pin(pin)
        staff.append(u)
    for n in range(1, teams + 1):
        t = team_accounts(n)
        db.session.add(_user(t["admin_login"], f"チーム{n}(管理者)", t["admin_login"], role=ROLE_ADMIN))
        u = _user(t["staff_login"], t["staff_name"], t["staff_login"], employee_code=t["employee_code"],
                  employment_type=PARTTIME, display_order=100 + n)
        u.set_pin(t["pin"])
        db.session.add(u)
    # 退職者(出力の対象外になることを確かめる用。先月まで勤務)
    retired = _user("kobayashi", "小林", "kobayashi", employee_code="0006", employment_type=PARTTIME,
                    display_order=90, is_active=False)
    db.session.add_all(staff + [retired])
    db.session.flush()

    # 先月1日〜昨日の勤務記録
    first = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    records = []
    d = first
    while d < today:
        for i, u in enumerate(staff):
            if d.weekday() == 6:
                continue  # 日曜は定休日
            p = _work_pattern(rng, u.employment_type, i, d)
            if p:
                start, end, half = p
                records.append(TimeRecord(user_id=u.id, work_date=d, clock_in=datetime.combine(d, start),
                                          clock_out=datetime.combine(d, end), is_half_day=half))
        if d < today.replace(day=1) and d.weekday() in (1, 3):
            records.append(TimeRecord(user_id=retired.id, work_date=d, clock_in=datetime.combine(d, time(9, 0)),
                                      clock_out=datetime.combine(d, time(15, 0))))
        d += timedelta(days=1)

    # 休日出勤: 先月の第2日曜に山田さん
    sunday = first + timedelta(days=(6 - first.weekday()) % 7 + 7)
    records.append(TimeRecord(user_id=staff[0].id, work_date=sunday, clock_in=datetime.combine(sunday, time(8, 0)),
                              clock_out=datetime.combine(sunday, time(12, 30)), is_holiday_work=True,
                              note="棚卸し"))
    db.session.add_all(records)
    db.session.flush()

    # 退勤の打刻忘れ: 鈴木さんの直近の勤務日
    suzuki = [r for r in records if r.user_id == staff[2].id]
    if suzuki:
        suzuki[-1].clock_out = None

    # 修正履歴: 田中さんの先月の記録を主催者が修正したことにする
    tanaka = [r for r in records if r.user_id == staff[1].id and r.work_date < today.replace(day=1)]
    if len(tanaka) > 3:
        r = tanaka[3]
        before = r.to_dict()
        before["clock_in"] = datetime.combine(r.work_date, time(10, 12)).isoformat(timespec="minutes")
        db.session.add(RecordEdit(record_id=r.id, target_user_id=r.user_id, work_date=r.work_date,
                                  edited_by=owner.id, action="update", reason="遅れて打刻したため本人に確認して修正",
                                  before_json=json.dumps(before, ensure_ascii=False),
                                  after_json=json.dumps(r.to_dict(), ensure_ascii=False),
                                  edited_at=datetime.combine(r.work_date, time(18, 30))))

    # 今日: 正社員の2人は出勤済み(9時より前にリセットしたときは作らない)
    if today == now.date() and today.weekday() != 6:
        for u in staff[:2]:
            clock_in = datetime.combine(today, time(8, rng.randint(50, 58)))
            if clock_in < now:
                db.session.add(TimeRecord(user_id=u.id, work_date=today, clock_in=clock_in))

    db.session.commit()
    return {"owner_login": "admin", "owner_password": owner_password, "teams": teams}
