"""実証実験用にサーバーを起動する(同じWi-Fiにつないだスマホ・PCからアクセスできる)

使い方(koeki_system フォルダで):
    python run_demo.py --reset --teams 6   # デモデータを作り直して起動(授業の当日、始まる前に1回)
    python run_demo.py                     # データはそのままで起動(途中で止めたときの再開)

本番用のDB(instance/koeki.db)は使わず、instance/demo.db を使う。止めるときは Ctrl+C。
"""

import argparse
import os
import secrets
import socket
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEMO_DB = os.path.join(HERE, "instance", "demo.db")


def lan_addresses() -> list[str]:
    """このPCのIPアドレス(他の端末から入るときのアドレス)。一番それらしいものを先頭にする"""
    found = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))  # 実際には送信しない。経路の選択だけで自分のアドレスが分かる
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for addr in socket.gethostbyname_ex(socket.gethostname())[2]:
            if addr not in found and not addr.startswith("127."):
                found.append(addr)
    except OSError:
        pass
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description="実証実験用にサーバーを起動する")
    parser.add_argument("--reset", action="store_true", help="デモデータを作り直す(それまでのデモの記録は消える)")
    parser.add_argument("--teams", type=int, default=6, help="体験するチームの数(1〜20、--reset のとき使う)")
    parser.add_argument("--port", type=int, default=5000)
    args = parser.parse_args()

    os.environ["DEMO_MODE"] = "1"
    os.environ["DATABASE_URL"] = "sqlite:///" + DEMO_DB
    os.environ.setdefault("SECRET_KEY", secrets.token_hex(32))

    from app import app  # 環境変数を設定してから読み込む
    from demo import reset_demo

    if not args.reset and not os.path.exists(DEMO_DB):
        print("デモ用のDBがないため作成します")
        args.reset = True
    if args.reset:
        try:
            with app.app_context():
                info = reset_demo(args.teams)
        except ValueError as e:
            sys.exit(str(e))
        print("=" * 60)
        print(f"デモデータを作りました(チーム数: {info['teams']})")
        print(f"主催者用の管理者: ID admin / パスワード {info['owner_password']}")
        print("  ※ このパスワードは今だけ表示します。メモしてください")
        print("=" * 60)

    print("\n他の端末からは、次のどれかのアドレスを開いてもらってください:")
    for addr in lan_addresses() or ["(IPアドレスが分かりません。Wi-Fiに接続しているか確認してください)"]:
        print(f"  http://{addr}:{args.port}/demo")
    print(f"このPCからは http://127.0.0.1:{args.port}/demo")
    print("止めるときは Ctrl+C\n")

    # debug=False: エラーの詳細(ソースコード)を他の人に見せない。threaded: 同時アクセスに対応する
    app.run(host="0.0.0.0", port=args.port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
