"""Windows desktop launcher for the Flask household budget app."""
from __future__ import annotations

import os
import socket
import threading
import webbrowser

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


def main() -> None:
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
