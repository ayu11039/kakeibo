"""Run a real Flask test-client smoke test against an isolated SQLite file."""
from __future__ import annotations

import tempfile
from pathlib import Path

import kakeibo


def main() -> None:
    original_db = kakeibo.DB_PATH
    with tempfile.TemporaryDirectory(prefix="kakeibo_smoke_") as temp:
        kakeibo.DB_PATH = Path(temp) / "smoke.db"
        kakeibo.app.config.update(TESTING=True)
        kakeibo.init_db()
        client = kakeibo.app.test_client()

        for path in ("/", "/transactions", "/manage", "/reports", "/healthz"):
            response = client.get(path)
            assert response.status_code == 200, (path, response.status_code, response.data[:300])

        response = client.post(
            "/save",
            data={
                "kind": "expense",
                "amount": "1234",
                "category": "食費",
                "transaction_date": "2026-12-14",
                "payment_method": "現金",
                "description": "smoke test",
                "return_to": "home",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200, response.status_code
        assert "1,234" in response.get_data(as_text=True)

        with kakeibo.get_db() as conn:
            row = conn.execute("SELECT amount, category FROM transactions").fetchone()
            assert row is not None and row["amount"] == 1234 and row["category"] == "食費"

    kakeibo.DB_PATH = original_db
    print("Flask smoke test passed: pages, health check, transaction POST, isolated SQLite.")


if __name__ == "__main__":
    main()
