# DB設計

DBはSQLite、ORMはSQLAlchemy(Flask-SQLAlchemy)を使う。実装は `models.py`。

## ER図

```mermaid
erDiagram
    users ||--o{ time_records : "打刻する"
    users ||--o{ record_edits : "修正する(管理者)"
    time_records |o--o{ record_edits : "修正される"
    users ||--o{ monthly_payrolls : "給与が確定される"
    users ||--o{ monthly_payrolls : "確定する(管理者)"
```

`settings` は他のテーブルと関連を持たない。

## users(利用者)

| 列 | 型 | NULL | 説明 |
|---|---|---|---|
| id | INTEGER | × | 主キー |
| login_id | TEXT | × | ログインID。重複不可 |
| name | TEXT | × | 打刻画面に表示する名前 |
| role | TEXT | × | `admin`(管理者)/ `employee`(従業員) |
| employment_type | TEXT | ○ | `fulltime`(正社員)/ `parttime`(パート)。打刻しない管理者はNULL |
| wage | INTEGER | ○ | 正社員は日給、パートは時給(円) |
| password_hash | TEXT | × | パスワードのハッシュ |
| pin_hash | TEXT | ○ | 打刻用の4桁暗証番号のハッシュ。打刻しない人はNULL |
| pin_failed_count | INTEGER | × | 暗証番号を続けて間違えた回数 |
| pin_locked_until | DATETIME | ○ | 暗証番号入力のロック解除時刻 |
| display_order | INTEGER | × | 打刻画面での並び順 |
| is_active | BOOLEAN | × | 在籍中ならTRUE。退職者はFALSEにし、削除はしない(過去の記録を残すため) |
| created_at | DATETIME | × | 作成日時 |

- `role` と `employment_type` を分けたのは、管理者(家族)が自分でも働いて打刻する場合に対応するため。
- 4桁の暗証番号は1万通りしかなく総当たりされやすいため、5回続けて間違えると5分間ロックする。

## time_records(勤怠記録)

| 列 | 型 | NULL | 説明 |
|---|---|---|---|
| id | INTEGER | × | 主キー |
| user_id | INTEGER | × | users.id |
| work_date | DATE | × | 勤務日 |
| clock_in | DATETIME | × | 出勤時刻 |
| clock_out | DATETIME | ○ | 退勤時刻。勤務中はNULL |
| is_holiday_work | BOOLEAN | × | 休日出勤。定休日なら自動でTRUEにし、管理者が変更できる |
| is_half_day | BOOLEAN | × | 半日扱い(既定FALSE)。管理者が記録ごとに指定する。正社員はTRUEの日は日給の半分、FALSEなら短時間でも1日分(有給扱い)。パートでは使わない |
| note | TEXT | ○ | 備考 |
| created_at | DATETIME | × | 作成日時 |
| updated_at | DATETIME | × | 更新日時 |

- 制約: `UNIQUE(user_id, work_date)`(1人1日1件)、`clock_out > clock_in`
- 夜勤はなく、休憩は12:00〜13:00の固定なので、1日1件で足りる。
- 時刻は日本時間のまま保存する(サーバーのタイムゾーンを日本時間にする)。秒も保存するが、計算は分単位で行う。

## record_edits(修正履歴)

| 列 | 型 | NULL | 説明 |
|---|---|---|---|
| id | INTEGER | × | 主キー |
| record_id | INTEGER | ○ | time_records.id。記録が削除されたらNULLになる |
| target_user_id | INTEGER | × | 修正された記録の従業員(記録が削除されても誰の記録か分かるように持つ) |
| work_date | DATE | × | 修正された記録の勤務日 |
| edited_by | INTEGER | × | 修正した管理者(users.id) |
| edited_at | DATETIME | × | 修正日時 |
| action | TEXT | × | `create`(追加)/ `update`(修正)/ `delete`(削除) |
| before_json | TEXT | ○ | 修正前の値(JSON)。追加のときはNULL |
| after_json | TEXT | ○ | 修正後の値(JSON)。削除のときはNULL |
| reason | TEXT | × | 修正理由 |

- 修正のたびに1行追加する。上書きしないので、すべての修正が履歴に残る。

## monthly_payrolls(確定給与)

管理者が給与計算画面で「この月を確定」したときに、その時点の計算結果と単価を保存する。確定後に `users.wage` や設定を変えても、確定済みの月の金額は変わらない。

| 列 | 型 | NULL | 説明 |
|---|---|---|---|
| id | INTEGER | × | 主キー |
| user_id | INTEGER | × | users.id |
| year_month | TEXT | × | 対象月(`YYYY-MM`) |
| employment_type | TEXT | × | 確定時点の雇用区分 |
| wage | INTEGER | × | 確定時点の単価(日給または時給) |
| work_days | INTEGER | × | 出勤日数 |
| holiday_work_days | INTEGER | × | 休日出勤の日数 |
| half_days | INTEGER | × | 出勤日数のうち半日扱いの日数(既定0) |
| total_minutes | INTEGER | × | 月の合計勤務分数(休憩控除後) |
| paid_minutes | INTEGER | × | 給与計算に使う分数(パートは15分単位で切り捨て。正社員は total_minutes と同じ) |
| holiday_allowance_type | TEXT | × | 確定時点の休日出勤手当の方式(`fixed` / `rate`) |
| holiday_allowance_value | TEXT | × | 確定時点の休日出勤手当の値 |
| base_pay | INTEGER | × | 基本の給与(正社員: 日給×出勤日数、パート: 時給×paid_minutes÷60) |
| holiday_allowance | INTEGER | × | 休日出勤手当 |
| total_pay | INTEGER | × | 合計(base_pay + holiday_allowance) |
| closed_by | INTEGER | × | 確定した管理者(users.id) |
| closed_at | DATETIME | × | 確定日時 |

- 制約: `UNIQUE(user_id, year_month)`
- 確定した月の勤怠記録は修正できない。修正が必要なら、先に確定を解除する(その月の行を削除する)。

## settings(設定)

| 列 | 型 | NULL | 説明 |
|---|---|---|---|
| key | TEXT | × | 主キー |
| value | TEXT | × | 値 |

| key | 初期値 | 説明 |
|---|---|---|
| holiday_allowance_type | `fixed` | 休日出勤手当の方式。`fixed`(1日あたり定額)/ `rate`(割増率) |
| holiday_allowance_value | `0` | 定額なら円、割増率なら倍率(例: `0.25` で25%増し) |
| closed_weekdays | `6` | 定休日の曜日。カンマ区切り(月曜=0、日曜=6) |
| pay_unit_minutes | `15` | パートの端数処理の単位(分) |

- 休日出勤手当の金額と方式は家族に確認中のため、設定値として持たせる。
