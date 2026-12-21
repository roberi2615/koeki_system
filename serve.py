"""工場(店)のPCで本番として動かす。同じWi-Fiのタブレット・スマホからアクセスできる

使い方(koeki_sys_github フォルダで):
    .venv\\Scripts\\python.exe serve.py              # ポート 8000 で起動
    .venv\\Scripts\\python.exe serve.py --port 8080

初めて使うときは、先に管理者を作る:
    .venv\\Scripts\\flask.exe --app app init-db      # 表示された管理者のパスワードをメモする

開発用サーバー(python app.py)ではなく waitress で動かす。起動のたびにDBのバックアップを
instance/backups に作る(30個まで)。止めるときは Ctrl+C。
"""

import argparse
import sys

from run_demo import lan_addresses


def main() -> None:
    parser = argparse.ArgumentParser(description="タイムカードを本番として起動する")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="0.0.0.0", help="127.0.0.1 にするとこのPCからしか使えない")
    args = parser.parse_args()

    from waitress import serve

    from app import app, backup_database
    from models import User, add_missing_columns, db

    with app.app_context():
        db.create_all()
        add_missing_columns()
        if User.query.filter_by(role="admin", is_active=True).count() == 0:
            sys.exit("管理者がいません。先に「flask --app app init-db」で管理者を作ってください")
        path = backup_database()
        if path:
            print(f"DBをバックアップしました: {path}")

    print("\nタブレットやスマホからは、次のアドレスを開いてください:")
    for addr in lan_addresses() or ["(IPアドレスが分かりません。Wi-Fiに接続しているか確認してください)"]:
        print(f"  打刻画面  http://{addr}:{args.port}/kiosk")
        print(f"  管理画面  http://{addr}:{args.port}/login")
    print(f"このPCからは http://127.0.0.1:{args.port}/kiosk")
    print("止めるときは Ctrl+C\n")
    serve(app, host=args.host, port=args.port, threads=8)


if __name__ == "__main__":
    main()
