# DB設計

DBはSQLite、ORMはSQLAlchemy(Flask-SQLAlchemy)を使う。実装は `models.py`。

## ER図

```mermaid
erDiagram
    users ||--o{ time_records : "打刻する"
    users ||--o{ record_edits : "修正する(管理者)"
    time_records |o--o{ record_edits : "修正される"
```

`settings` は他のテーブルと関連を持たない。

## users(利用者)

| 列 | 型 | NULL | 説明 |
|---|---|---|---|
| id | INTEGER | × | 主キー |
| login_id | TEXT | × | ログインID。重複不可 |
| employee_code | TEXT | ○ | 社員番号。給与ソフト側の従業員コードと一致させ、出力データに含める。打刻しない管理者はNULL |
| name | TEXT | × | 打刻画面に表示する名前 |
| role | TEXT | × | `admin`(管理者)/ `employee`(従業員) |
| employment_type | TEXT | ○ | `fulltime`(正社員)/ `parttime`(パート)。打刻しない管理者はNULL |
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
| is_half_day | BOOLEAN | × | 半日出勤(既定FALSE)。管理者が記録ごとに指定し、出力データの「半日」列に入れる |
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

## settings(設定)

| 列 | 型 | NULL | 説明 |
|---|---|---|---|
| key | TEXT | × | 主キー |
| value | TEXT | × | 値 |

| key | 初期値 | 説明 |
|---|---|---|
| closed_weekdays | `6` | 定休日の曜日。カンマ区切り(月曜=0、日曜=6)。この曜日の打刻は休日出勤フラグを自動で付ける |
| export_format | 空 | データ出力の形式(JSON)。空なら `export.py` の DEFAULT_FORMAT を使う。中身は文字コード、見出し行の有無、日付・時刻・印の表記、明細と集計の列(項目、見出し、時間の単位)の並び |


## 方針変更で削除したもの(2026-12-08)

給与計算をシステムで行わないことにしたため、`users.wage`(単価)、`monthly_payrolls`(確定給与)、設定の `holiday_allowance_type` / `holiday_allowance_value` / `pay_unit_minutes` を使わなくした。以前のDBには列とテーブルが残るが、読み書きしない。
