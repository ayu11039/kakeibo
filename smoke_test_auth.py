"""Verify the authenticated, CSRF-protected hosted configuration."""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

os.environ["KAKEIBO_REQUIRE_AUTH"] = "true"
os.environ["KAKEIBO_USERNAME"] = "kakeibo-smoke-user"
os.environ["KAKEIBO_PASSWORD"] = "kakeibo-smoke-password"
os.environ["KAKEIBO_SECRET_KEY"] = "smoke-test-only-secret-key"

import kakeibo  # noqa: E402


def main() -> None:
    original_db = kakeibo.DB_PATH
    auth = ("kakeibo-smoke-user", "kakeibo-smoke-password")
    with tempfile.TemporaryDirectory(prefix="kakeibo_auth_smoke_") as temp:
        kakeibo.DB_PATH = Path(temp) / "auth-smoke.db"
        kakeibo.app.config.update(TESTING=True)
        kakeibo.init_db()
        client = kakeibo.app.test_client()

        assert client.get("/").status_code == 401
        assert client.get("/", auth=auth).status_code == 200
        assert client.get("/healthz").status_code == 200

        page = client.get("/", auth=auth).get_data(as_text=True)
        match = re.search(r'<meta name="csrf-token" content="([^"]+)"', page)
        assert match, "CSRF token meta tag was not rendered"
        token = match.group(1)

        form_data = {
            "kind": "expense",
            "amount": "5678",
            "category": "食費",
            "transaction_date": "2026-12-14",
            "payment_method": "現金",
            "description": "auth smoke test",
            "csrf_token": token,
        }
        rejected = client.post(
            "/save",
            auth=auth,
            data={k: v for k, v in form_data.items() if k != "csrf_token"},
        )
        assert rejected.status_code == 400, rejected.status_code
        accepted = client.post("/save", auth=auth, data=form_data)
        assert accepted.status_code == 302, accepted.status_code

        with kakeibo.get_db() as conn:
            row = conn.execute("SELECT amount FROM transactions").fetchone()
            assert row is not None and row["amount"] == 5678

    kakeibo.DB_PATH = original_db
    print("Hosted security smoke test passed: Basic Auth, health check, CSRF rejection and acceptance.")


if __name__ == "__main__":
    main()
