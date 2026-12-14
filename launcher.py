"""Windows desktop launcher for the Flask household budget app."""
from __future__ import annotations

import os
import socket
import sys
import threading
import webbrowser
from datetime import date

from kakeibo import app, init_db

HOST = "127.0.0.1"


def find_available_port() -> int:
    """Choose an available local port so multiple app copies do not collide."""
    requested = os.environ.get("KAKEIBO_PORT", "").strip()
    if requested:
        port = int(requested)
        if not 1 <= port <= 65535:
            raise ValueError("KAKEIBO_PORT must be between 1 and 65535")
        return port

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((HOST, 0))
        return int(sock.getsockname()[1])


def smoke_test() -> None:
    """Exercise the frozen Flask templates and SQLite database without a server."""
    init_db()
    client = app.test_client()
    for path in ("/", "/transactions", "/manage", "/reports", "/healthz"):
        response = client.get(path)
        assert response.status_code == 200, (path, response.status_code)

    response = client.post(
        "/save",
        data={
            "kind": "expense",
            "amount": "2468",
            "category": "食費",
            "transaction_date": date.today().isoformat(),
            "payment_method": "現金",
            "description": "EXE smoke test",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    with __import__("kakeibo").get_db() as conn:
        row = conn.execute("SELECT amount FROM transactions").fetchone()
        assert row is not None and row["amount"] == 2468
    print("Windows EXE smoke test passed: bundled templates and SQLite.")


def main() -> None:
    if "--smoke-test" in sys.argv[1:]:
        smoke_test()
        return

    init_db()
    port = find_available_port()
    url = f"http://{HOST}:{port}"

    print("家計簿を起動しています。")
    print(f"ブラウザーで開きます: {url}")
    print("終了するときは、このウィンドウで Ctrl+C を押してください。")

    threading.Timer(1.0, lambda: webbrowser.open(url, new=2)).start()
    app.run(host=HOST, port=port, debug=False, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()
