
from __future__ import annotations

import calendar
import csv
import io
import json
import math
import os
import secrets
import hmac
import sys
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterator, Any

from flask import (
    Flask,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)

# =====================================
# 1. 基本設定
# =====================================

BASE_DIR = Path(__file__).resolve().parent

# Source mode stores SQLite beside the project. The Windows EXE stores it in
# the user's LocalAppData so application updates never overwrite user data.
if os.environ.get("KAKEIBO_DB_PATH"):
    DB_PATH = Path(os.environ["KAKEIBO_DB_PATH"]).expanduser()
elif getattr(sys, "frozen", False):
    local_app_data = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    DB_PATH = local_app_data / "Kakeibo" / "kakeibo.db"
else:
    DB_PATH = BASE_DIR / "kakeibo.db"

app = Flask(__name__)
app.secret_key = os.environ.get("KAKEIBO_SECRET_KEY") or secrets.token_hex(32)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024
app.config["REQUIRE_AUTH"] = os.environ.get("KAKEIBO_REQUIRE_AUTH", "false").lower() == "true"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = bool(os.environ.get("RENDER"))
if os.environ.get("RENDER"):
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# The hosted version requires a single-user HTTP Basic Auth gate and CSRF tokens.
if app.config["REQUIRE_AUTH"]:
    from flask_wtf.csrf import CSRFProtect
    CSRFProtect(app)

@app.context_processor
def inject_security_template_values():
    return {"csrf_enabled": app.config["REQUIRE_AUTH"]}

@app.before_request
def protect_hosted_app():
    if not app.config["REQUIRE_AUTH"] or request.endpoint in {"healthz", "static"}:
        return None
    expected_user = os.environ.get("KAKEIBO_USERNAME", "")
    expected_password = os.environ.get("KAKEIBO_PASSWORD", "")
    if not expected_user or not expected_password:
        return "アプリの認証設定が完了していません。管理者に環境変数を設定してください。", 503
    auth = request.authorization
    if (
        not auth
        or auth.type.lower() != "basic"
        or not hmac.compare_digest(auth.username or "", expected_user)
        or not hmac.compare_digest(auth.password or "", expected_password)
    ):
        return (
            "この家計簿を利用するには認証が必要です。",
            401,
            {"WWW-Authenticate": 'Basic realm="Kakeibo", charset="UTF-8"'},
        )
    return None

BACKUP_SCHEMA_VERSION = 1

EXPENSE_CATEGORIES = [
    "食費", "日用品", "交通費", "住居費",
    "水道光熱費", "通信費", "趣味・娯楽",
    "交際費", "医療費", "その他",
]

INCOME_CATEGORIES = [
    "給料", "副収入", "その他",
]

PAYMENT_METHODS = [
    "現金", "クレジットカード", "デビットカード",
    "電子マネー", "QRコード決済", "銀行振込", "その他",
]

BUDGET_CATEGORIES = ["月全体"] + EXPENSE_CATEGORIES


def get_expense_categories(conn) -> list[str]:
    custom = conn.execute(
        "SELECT name FROM custom_categories WHERE kind='expense' ORDER BY name"
    ).fetchall()
    return EXPENSE_CATEGORIES + [row["name"] for row in custom if row["name"] not in EXPENSE_CATEGORIES]


def get_income_categories(conn) -> list[str]:
    custom = conn.execute(
        "SELECT name FROM custom_categories WHERE kind='income' ORDER BY name"
    ).fetchall()
    return INCOME_CATEGORIES + [row["name"] for row in custom if row["name"] not in INCOME_CATEGORIES]


def get_payment_methods(conn) -> list[str]:
    custom = conn.execute(
        "SELECT name FROM custom_payment_methods ORDER BY name"
    ).fetchall()
    return PAYMENT_METHODS + [row["name"] for row in custom if row["name"] not in PAYMENT_METHODS]


def get_budget_categories(conn) -> list[str]:
    return ["月全体"] + get_expense_categories(conn)


# =====================================
# 2. データベース
# =====================================

@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    # 既存データを持つDBを初めて更新する前に、元ファイルを一度だけ保護する。
    if DB_PATH.exists():
        backup_path = DB_PATH.with_name("kakeibo_before_upgrade.bak")
        if not backup_path.exists():
            shutil.copy2(DB_PATH, backup_path)

    with get_db() as conn:

        conn.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                amount INTEGER NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                transaction_date TEXT NOT NULL,
                payment_method TEXT NOT NULL DEFAULT '現金',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)

        transaction_columns = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(transactions)"
            ).fetchall()
        }

        if "payment_method" not in transaction_columns:
            conn.execute("""
                ALTER TABLE transactions
                ADD COLUMN payment_method TEXT NOT NULL DEFAULT '現金'
            """)

        if "source_reminder_id" not in transaction_columns:
            conn.execute("""
                ALTER TABLE transactions
                ADD COLUMN source_reminder_id INTEGER
            """)

        if "source_due_date" not in transaction_columns:
            conn.execute("""
                ALTER TABLE transactions
                ADD COLUMN source_due_date TEXT
            """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_transactions_date
            ON transactions(transaction_date)
        """)
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_transactions_reminder_source
            ON transactions(source_reminder_id, source_due_date)
            WHERE source_reminder_id IS NOT NULL AND source_due_date IS NOT NULL
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS custom_categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('expense', 'income')),
                UNIQUE(name, kind)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS custom_payment_methods (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS budgets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                month TEXT NOT NULL,
                category TEXT NOT NULL,
                amount INTEGER NOT NULL,
                UNIQUE(month, category)
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS savings_goals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                target_amount INTEGER NOT NULL,
                current_amount INTEGER NOT NULL DEFAULT 0,
                target_date TEXT NOT NULL DEFAULT '',
                memo TEXT NOT NULL DEFAULT '',
                saved_amount INTEGER NOT NULL DEFAULT 0
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                amount INTEGER NOT NULL DEFAULT 0,
                due_date TEXT NOT NULL,
                payment_method TEXT NOT NULL DEFAULT '現金',
                category TEXT NOT NULL DEFAULT 'その他',
                note TEXT NOT NULL DEFAULT '',
                is_paid INTEGER NOT NULL DEFAULT 0,
                recurrence TEXT NOT NULL DEFAULT 'none'
            )
        """)

        reminder_columns = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(reminders)"
            ).fetchall()
        }

        if "recurrence" not in reminder_columns:
            conn.execute("""
                ALTER TABLE reminders
                ADD COLUMN recurrence TEXT NOT NULL DEFAULT 'none'
            """)

        if "category" not in reminder_columns:
            conn.execute("""
                ALTER TABLE reminders
                ADD COLUMN category TEXT NOT NULL DEFAULT 'その他'
            """)

        if "is_paid" not in reminder_columns:
            conn.execute("""
                ALTER TABLE reminders
                ADD COLUMN is_paid INTEGER NOT NULL DEFAULT 0
            """)

        savings_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(savings_goals)").fetchall()
        }
        if "saved_amount" not in savings_columns:
            conn.execute("""
                ALTER TABLE savings_goals
                ADD COLUMN saved_amount INTEGER NOT NULL DEFAULT 0
            """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS reminder_payments (
                reminder_id INTEGER NOT NULL,
                due_date TEXT NOT NULL,
                is_paid INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (reminder_id, due_date)
            )
        """)

        # 以前の支払予定の支払済み状態を引き継ぐ
        if "is_paid" in reminder_columns:
            conn.execute("""
                INSERT OR IGNORE INTO reminder_payments
                    (reminder_id, due_date, is_paid)
                SELECT id, due_date, is_paid
                FROM reminders
                WHERE is_paid = 1
            """)

        # 旧バージョンの固定費を毎月繰り返す予定に移行
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }

        if "fixed_costs" in tables:

            columns = {
                row["name"]
                for row in conn.execute(
                    "PRAGMA table_info(fixed_costs)"
                ).fetchall()
            }

            required = {
                "name", "amount", "category",
                "payment_method", "due_day",
            }

            if required.issubset(columns):

                today = date.today()
                last_day = calendar.monthrange(
                    today.year, today.month
                )[1]

                old_costs = conn.execute(
                    "SELECT * FROM fixed_costs"
                ).fetchall()

                for item in old_costs:

                    exists = conn.execute("""
                        SELECT id FROM reminders
                        WHERE title = ?
                          AND amount = ?
                          AND recurrence = 'monthly'
                    """, (
                        item["name"],
                        item["amount"],
                    )).fetchone()

                    if exists:
                        continue

                    due_day = min(int(item["due_day"]), last_day)
                    due_date = (
                        f"{today.year}-{today.month:02d}-{due_day:02d}"
                    )

                    conn.execute("""
                        INSERT INTO reminders (
                            title, amount, due_date,
                            payment_method, category,
                            note, recurrence
                        )
                        VALUES (?, ?, ?, ?, ?, ?, 'monthly')
                    """, (
                        item["name"],
                        item["amount"],
                        due_date,
                        item["payment_method"],
                        item["category"],
                        "以前の固定費設定から移行",
                    ))


# =====================================
# 3. 共通処理
# =====================================

def valid_month(value: str | None) -> str:
    if value:
        try:
            datetime.strptime(value, "%Y-%m")
            return value
        except ValueError:
            pass

    return date.today().strftime("%Y-%m")


def valid_date(value: str | None) -> str | None:
    if not value:
        return None

    try:
        datetime.strptime(value, "%Y-%m-%d")
        return value
    except ValueError:
        return None


def positive_number(value: str | None) -> int | None:
    try:
        number = int((value or "").replace(",", ""))
        return number if number > 0 else None
    except ValueError:
        return None


def previous_month(month: str) -> str:
    year, month_number = map(int, month.split("-"))
    first_day = date(year, month_number, 1)
    return (first_day - timedelta(days=1)).strftime("%Y-%m")


def next_month(month: str) -> str:
    year, month_number = map(int, month.split("-"))

    if month_number == 12:
        return f"{year + 1}-01"

    return f"{year}-{month_number + 1:02d}"


def normalize_transaction_filters(source) -> dict[str, Any]:
    """Normalize optional transaction search filters from a request mapping."""
    keyword = (source.get("q", "") or "").strip()[:100]
    kind = (source.get("kind", "") or "").strip()
    if kind not in ("", "income", "expense"):
        kind = ""

    date_from = valid_date(source.get("date_from")) or ""
    date_to = valid_date(source.get("date_to")) or ""
    if date_from and date_to and date_from > date_to:
        date_from = date_to = ""

    def safe_nonnegative_integer(value):
        try:
            text = str(value if value is not None else "").strip().replace(",", "")
            if not text:
                return ""
            number = int(text)
            return number if number >= 0 else ""
        except (TypeError, ValueError):
            return ""

    min_amount = safe_nonnegative_integer(source.get("min_amount"))
    max_amount = safe_nonnegative_integer(source.get("max_amount"))
    if min_amount != "" and max_amount != "" and min_amount > max_amount:
        min_amount = max_amount = ""

    return {
        "q": keyword,
        "kind": kind,
        "category": (source.get("category", "") or "").strip()[:40],
        "payment_method": (source.get("payment_method", "") or "").strip()[:40],
        "date_from": date_from,
        "date_to": date_to,
        "min_amount": min_amount,
        "max_amount": max_amount,
    }


def build_transaction_conditions(month: str, filters: dict[str, Any]):
    conditions = ["substr(transaction_date, 1, 7) = ?"]
    params: list[Any] = [month]
    if filters.get("q"):
        conditions.append("(category LIKE ? OR description LIKE ?)")
        params.extend([f"%{filters['q']}%", f"%{filters['q']}%"])
    if filters.get("kind"):
        conditions.append("kind = ?")
        params.append(filters["kind"])
    if filters.get("category"):
        conditions.append("category = ?")
        params.append(filters["category"])
    if filters.get("payment_method"):
        conditions.append("payment_method = ?")
        params.append(filters["payment_method"])
    if filters.get("date_from"):
        conditions.append("transaction_date >= ?")
        params.append(filters["date_from"])
    if filters.get("date_to"):
        conditions.append("transaction_date <= ?")
        params.append(filters["date_to"])
    if filters.get("min_amount") != "":
        conditions.append("amount >= ?")
        params.append(filters["min_amount"])
    if filters.get("max_amount") != "":
        conditions.append("amount <= ?")
        params.append(filters["max_amount"])
    return conditions, params


def summarize_transactions(rows) -> dict[str, int]:
    income = sum(int(row["amount"]) for row in rows if row["kind"] == "income")
    expense = sum(int(row["amount"]) for row in rows if row["kind"] == "expense")
    return {
        "income": income,
        "expense": expense,
        "balance": income - expense,
        "count": len(rows),
    }


def get_month_totals(conn, month):
    row = conn.execute("""
        SELECT
            COALESCE(SUM(
                CASE WHEN kind='income' THEN amount ELSE 0 END
            ), 0) AS income,
            COALESCE(SUM(
                CASE WHEN kind='expense' THEN amount ELSE 0 END
            ), 0) AS expense,
            COUNT(*) AS count
        FROM transactions
        WHERE substr(transaction_date, 1, 7) = ?
    """, (month,)).fetchone()

    income = int(row["income"])
    expense = int(row["expense"])

    return {
        "income": income,
        "expense": expense,
        "balance": income - expense,
        "count": int(row["count"]),
    }


def get_budget_summary(conn, month: str) -> dict:
    """Return budget, used amount and remaining amount using dashboard rules.

    A month-wide budget takes precedence. If it is absent, the sum of the
    category budgets is used and only transactions in those categories count.
    """
    budget_rows = conn.execute(
        "SELECT category, amount FROM budgets WHERE month=? ORDER BY category",
        (month,),
    ).fetchall()
    overall_budget = next(
        (row for row in budget_rows if row["category"] == "月全体"), None
    )

    if overall_budget:
        budget_total = int(overall_budget["amount"])
        budget_used = get_month_totals(conn, month)["expense"]
        basis = "月全体の予算"
    else:
        category_budget_rows = [
            row for row in budget_rows if row["category"] != "月全体"
        ]
        budget_total = sum(int(row["amount"]) for row in category_budget_rows)
        budgeted_categories = [row["category"] for row in category_budget_rows]
        basis = "カテゴリー別予算の合計" if budgeted_categories else "未設定"
        if budgeted_categories:
            placeholders = ",".join("?" for _ in budgeted_categories)
            spend_row = conn.execute(
                f"""
                SELECT COALESCE(SUM(amount), 0) AS total
                FROM transactions
                WHERE kind='expense' AND substr(transaction_date, 1, 7)=?
                  AND category IN ({placeholders})
                """,
                [month, *budgeted_categories],
            ).fetchone()
            budget_used = int(spend_row["total"])
        else:
            budget_used = 0

    remaining = budget_total - budget_used
    percent = round(budget_used / budget_total * 100, 1) if budget_total else 0
    return {
        "total": budget_total,
        "used": budget_used,
        "remaining": remaining,
        "percent": percent,
        "progress": min(max(percent, 0), 100),
        "has_budget": budget_total > 0,
        "basis": basis,
    }


def get_budget_remaining(conn, month: str) -> int:
    """Compatibility wrapper returning only the remaining budget amount."""
    return get_budget_summary(conn, month)["remaining"]


# =====================================
# 4. 支払予定の月別表示
# =====================================

def get_reminder_occurrences(conn, month):
    year, month_number = map(int, month.split("-"))

    last_day = calendar.monthrange(year, month_number)[1]

    month_start = date(year, month_number, 1)
    month_end = date(year, month_number, last_day)

    reminders = conn.execute("""
        SELECT * FROM reminders
        ORDER BY due_date, id
    """).fetchall()

    result = []

    for reminder in reminders:

        start_date = date.fromisoformat(reminder["due_date"])

        if reminder["recurrence"] == "monthly":

            if start_date > month_end:
                continue

            day_number = min(start_date.day, last_day)

            occurrence = date(
                year, month_number, day_number
            )

        else:

            if not month_start <= start_date <= month_end:
                continue

            occurrence = start_date

        occurrence_date = occurrence.isoformat()

        payment = conn.execute("""
            SELECT is_paid
            FROM reminder_payments
            WHERE reminder_id = ?
              AND due_date = ?
        """, (
            reminder["id"],
            occurrence_date,
        )).fetchone()

        item = dict(reminder)
        item["occurrence_date"] = occurrence_date
        item["is_paid"] = bool(payment["is_paid"]) if payment else False

        result.append(item)

    result.sort(key=lambda item: item["occurrence_date"])

    return result


# =====================================
# 5. ホーム画面
# =====================================

@app.route("/")
def index():

    month = valid_month(request.args.get("month"))

    with get_db() as conn:

        totals = get_month_totals(conn, month)

        last_month = previous_month(month)
        last_totals = get_month_totals(conn, last_month)

        # カテゴリー別集計
        chart_rows = conn.execute("""
            SELECT category, SUM(amount) AS total
            FROM transactions
            WHERE kind = 'expense'
              AND substr(transaction_date, 1, 7) = ?
            GROUP BY category
            ORDER BY total DESC
        """, (month,)).fetchall()

        category_chart = []
        # SVGドーナツグラフ用の円周・色・区間をサーバー側で計算する。
        # JavaScriptや外部グラフライブラリに依存せず、オフラインでも表示できる。
        donut_colors = [
            "#2563EB", "#16A34A", "#EA580C", "#DC2626",
            "#7C3AED", "#0891B2", "#DB2777", "#65A30D",
            "#4F46E5", "#C2410C", "#0F766E", "#A21CAF",
        ]
        donut_circumference = 2 * math.pi * 48
        donut_offset = 0.0

        for index, row in enumerate(chart_rows):
            amount = int(row["total"])
            ratio = (amount / totals["expense"]) if totals["expense"] else 0
            percent = round(ratio * 100, 1)
            segment_length = donut_circumference * ratio
            # 小さな隙間を作り、カテゴリー同士を見分けやすくする。
            visible_length = max(0.0, segment_length - (1.8 if len(chart_rows) > 1 else 0.0))

            category_chart.append({
                "name": row["category"],
                "total": amount,
                "percent": percent,
                "color": donut_colors[index % len(donut_colors)],
                "dasharray": f"{visible_length:.2f} {donut_circumference - visible_length:.2f}",
                "dashoffset": f"{-donut_offset:.2f}",
            })
            donut_offset += segment_length

        # 月のカレンダー
        year, month_number = map(int, month.split("-"))

        weeks = calendar.Calendar(
            firstweekday=0
        ).monthdayscalendar(year, month_number)

        daily_rows = conn.execute("""
            SELECT
                transaction_date,
                SUM(CASE WHEN kind='income' THEN amount ELSE 0 END) AS income,
                SUM(CASE WHEN kind='expense' THEN amount ELSE 0 END) AS expense
            FROM transactions
            WHERE substr(transaction_date, 1, 7) = ?
            GROUP BY transaction_date
        """, (month,)).fetchall()

        daily_data = {
            row["transaction_date"]: row
            for row in daily_rows
        }

        reminders = get_reminder_occurrences(conn, month)
        next_month_reminders = []
        if month == date.today().strftime("%Y-%m"):
            next_month_reminders = get_reminder_occurrences(conn, next_month(month))

        reminder_dates = {
            item["occurrence_date"]
            for item in reminders
            if not item["is_paid"]
        }

        calendar_weeks = []

        for week in weeks:

            week_items = []

            for weekday, day_number in enumerate(week):

                if day_number == 0:
                    week_items.append({"day": 0})
                    continue

                day_date = f"{month}-{day_number:02d}"
                row = daily_data.get(day_date)

                week_items.append({
                    "day": day_number,
                    "weekday": weekday,
                    "date": day_date,
                    "income": int(row["income"]) if row else 0,
                    "expense": int(row["expense"]) if row else 0,
                    "has_reminder": day_date in reminder_dates,
                    "is_today": day_date == date.today().isoformat(),
                })

            calendar_weeks.append(week_items)

        # 最近の取引
        recent_transactions = conn.execute("""
            SELECT *
            FROM transactions
            WHERE substr(transaction_date, 1, 7) = ?
            ORDER BY transaction_date DESC, id DESC
            LIMIT 6
        """, (month,)).fetchall()

        # 予算全体。月全体の予算があればそれを優先し、なければカテゴリー予算の合計。
        budget_rows = conn.execute(
            "SELECT category, amount FROM budgets WHERE month=? ORDER BY category",
            (month,),
        ).fetchall()
        overall_budget_row = next((row for row in budget_rows if row["category"] == "月全体"), None)
        if overall_budget_row:
            budget_total = int(overall_budget_row["amount"])
            budget_basis = "月全体の予算"
            budget_used = totals["expense"]
            budget_usage_label = "対象月の支出"
        else:
            category_budget_rows = [row for row in budget_rows if row["category"] != "月全体"]
            budget_total = sum(int(row["amount"]) for row in category_budget_rows)
            budget_basis = "カテゴリー予算の合計"
            budgeted_categories = [row["category"] for row in category_budget_rows]
            if budgeted_categories:
                placeholders = ",".join("?" for _ in budgeted_categories)
                budget_spend_row = conn.execute(f"""
                    SELECT COALESCE(SUM(amount), 0) AS total
                    FROM transactions
                    WHERE kind='expense' AND substr(transaction_date, 1, 7)=?
                      AND category IN ({placeholders})
                """, [month, *budgeted_categories]).fetchone()
                budget_used = int(budget_spend_row["total"])
            else:
                budget_used = 0
            budget_usage_label = "対象月の予算設定カテゴリーの支出"
        budget_remaining = budget_total - budget_used
        budget_percent = round(budget_used / budget_total * 100, 1) if budget_total else 0

        # 予定差引後の残額は、選択月に発生する未払い予定だけを対象にする。
        # 月全体予算がない場合は、予算設定済みカテゴリーの予定に限定する。
        if overall_budget_row:
            budgeted_reminder_categories = None
        else:
            budgeted_reminder_categories = {row["category"] for row in category_budget_rows}
        unpaid_month_reminders = [
            item for item in reminders
            if not item["is_paid"]
            and (budgeted_reminder_categories is None or item["category"] in budgeted_reminder_categories)
        ]
        unpaid_budget_total = sum(int(item["amount"]) for item in unpaid_month_reminders)
        expected_budget_remaining = budget_remaining - unpaid_budget_total

        today_for_forecast = date.today()
        selected_year, selected_month_number = map(int, month.split("-"))
        days_in_selected_month = calendar.monthrange(selected_year, selected_month_number)[1]
        is_current_month = month == today_for_forecast.strftime("%Y-%m")
        elapsed_days = min(today_for_forecast.day, days_in_selected_month) if is_current_month else days_in_selected_month
        remaining_days = max(0, days_in_selected_month - today_for_forecast.day + 1) if is_current_month else 0
        daily_spending_guide = (
            max(0, expected_budget_remaining) / remaining_days
            if budget_total and is_current_month and remaining_days else None
        )
        projected_spending = (
            round(budget_used / max(1, elapsed_days) * days_in_selected_month)
            if budget_total and is_current_month else None
        )
        projected_budget_use = (
            projected_spending + unpaid_budget_total
            if projected_spending is not None else None
        )
        projected_budget_over = (
            projected_budget_use > budget_total
            if projected_budget_use is not None and budget_total else False
        )
        budget_alert_level = (
            "over" if budget_remaining < 0 else
            "high" if budget_percent >= 80 else
            "normal"
        )
        current_month = date.today().strftime("%Y-%m")
        sidebar_budget_summary = get_budget_summary(conn, current_month)
        sidebar_budget_remaining = sidebar_budget_summary["remaining"]

        # 直近7日間の未払い予定（当月以外を表示している場合はその月の未払い予定）。
        today_value = date.today()
        if month == today_value.strftime("%Y-%m"):
            range_start = today_value
            range_end = today_value + timedelta(days=6)
            upcoming_payments = [
                item for item in reminders + next_month_reminders
                if not item["is_paid"]
                and date.fromisoformat(item["occurrence_date"]) <= range_end
            ]
            for item in upcoming_payments:
                item["is_overdue"] = date.fromisoformat(item["occurrence_date"]) < range_start
            upcoming_label = "期限超過・今後7日間の未払い予定"
        else:
            upcoming_payments = [item for item in reminders if not item["is_paid"]]
            upcoming_label = "選択月の未払い予定"
        upcoming_total = sum(int(item["amount"]) for item in upcoming_payments)

        # よく使うカテゴリーと前回の支払方法をクイック入力に利用。
        quick_category_rows = conn.execute("""
            SELECT category, COUNT(*) AS uses
            FROM transactions
            WHERE kind='expense'
            GROUP BY category
            ORDER BY uses DESC, category
            LIMIT 4
        """).fetchall()
        quick_categories = [row["category"] for row in quick_category_rows]
        if not quick_categories:
            quick_categories = EXPENSE_CATEGORIES[:4]

        last_method = conn.execute("""
            SELECT payment_method FROM transactions
            ORDER BY id DESC LIMIT 1
        """).fetchone()
        default_payment_method = last_method["payment_method"] if last_method else "現金"

        # 登録フォームに表示する選択肢。独自項目が未登録でも標準項目を必ず表示する。
        expense_categories = get_expense_categories(conn) or EXPENSE_CATEGORIES.copy()
        income_categories = get_income_categories(conn) or INCOME_CATEGORIES.copy()
        payment_methods = get_payment_methods(conn) or PAYMENT_METHODS.copy()

    # 比較
    comparison_text = "前月のデータがありません"
    comparison_class = "neutral"

    if last_totals["expense"] > 0:

        difference = totals["expense"] - last_totals["expense"]

        rate = round(
            abs(difference) / last_totals["expense"] * 100,
            1,
        )

        if difference > 0:
            comparison_text = f"前月より {rate}% 増加"
            comparison_class = "negative"

        elif difference < 0:
            comparison_text = f"前月より {rate}% 減少"
            comparison_class = "positive"

        else:
            comparison_text = "前月と同じ金額です"

    return render_template(
        "index.html",
        month=month,
        previous_month=last_month,
        next_month=next_month(month),
        today=date.today().isoformat(),
        today_label=date.today().strftime("%Y年%m月%d日"),
        totals=totals,
        last_totals=last_totals,
        last_month=last_month,
        comparison_text=comparison_text,
        comparison_class=comparison_class,
        calendar_weeks=calendar_weeks,
        category_chart=category_chart,
        reminders=reminders,
        recent_transactions=recent_transactions,
        budget_total=budget_total,
        budget_remaining=budget_remaining,
        sidebar_budget_remaining=sidebar_budget_remaining,
        sidebar_budget_summary=sidebar_budget_summary,
        now_month_label=f"{date.today().month}月",
        budget_percent=budget_percent,
        budget_used=budget_used,
        budget_usage_label=budget_usage_label,
        budget_basis=budget_basis,
        unpaid_budget_total=unpaid_budget_total,
        expected_budget_remaining=expected_budget_remaining,
        daily_spending_guide=daily_spending_guide,
        remaining_days=remaining_days,
        projected_spending=projected_spending,
        projected_budget_use=projected_budget_use,
        projected_budget_over=projected_budget_over,
        budget_alert_level=budget_alert_level,
        is_current_month=is_current_month,
        upcoming_payments=upcoming_payments,
        upcoming_total=upcoming_total,
        upcoming_label=upcoming_label,
        quick_categories=quick_categories,
        default_payment_method=default_payment_method,
        expense_categories=expense_categories,
        income_categories=income_categories,
        payment_methods=payment_methods,
        return_day=request.args.get("day", ""),
    )


# =====================================
# 6. カレンダーの日別データAPI
# =====================================

@app.route("/api/day/<day_value>")
def api_day(day_value):

    selected_day = valid_date(day_value)

    if selected_day is None:
        return jsonify({"error": "日付が正しくありません。"}), 400

    month = selected_day[:7]

    with get_db() as conn:

        transactions = conn.execute("""
            SELECT *
            FROM transactions
            WHERE transaction_date = ?
            ORDER BY id DESC
        """, (selected_day,)).fetchall()

        reminders = get_reminder_occurrences(conn, month)

        selected_reminders = [
            item for item in reminders
            if item["occurrence_date"] == selected_day
        ]

    return jsonify({
        "date": selected_day,
        "transactions": [
            {
                "id": item["id"],
                "kind": item["kind"],
                "amount": item["amount"],
                "category": item["category"],
                "description": item["description"],
                "payment_method": item["payment_method"],
            }
            for item in transactions
        ],
        "reminders": [
            {
                "id": item["id"],
                "title": item["title"],
                "amount": item["amount"],
                "payment_method": item["payment_method"],
                "is_paid": item["is_paid"],
                "recurrence": item["recurrence"],
                "occurrence_date": item["occurrence_date"],
            }
            for item in selected_reminders
        ],
    })


# =====================================
# 7. 取引履歴
# =====================================

@app.route("/transactions")
def transactions_page():
    month = valid_month(request.args.get("month"))
    filters = normalize_transaction_filters(request.args)
    conditions, params = build_transaction_conditions(month, filters)

    with get_db() as conn:
        transactions = conn.execute(
            f"""
            SELECT * FROM transactions
            WHERE {" AND ".join(conditions)}
            ORDER BY transaction_date DESC, id DESC
            """,
            params,
        ).fetchall()
        result_totals = summarize_transactions(transactions)
        month_totals = get_month_totals(conn, month)
        edit_id = request.args.get("edit", type=int)
        edit_item = conn.execute(
            "SELECT * FROM transactions WHERE id=?", (edit_id,)
        ).fetchone() if edit_id else None
        expense_categories = get_expense_categories(conn)
        income_categories = get_income_categories(conn)
        payment_methods = get_payment_methods(conn)
        sidebar_budget_summary = get_budget_summary(
            conn, date.today().strftime("%Y-%m")
        )
        sidebar_budget_remaining = sidebar_budget_summary["remaining"]

    filters_active = any(value not in ("", None) for value in filters.values())
    return render_template(
        "transactions.html",
        month=month,
        transactions=transactions,
        totals=result_totals,
        month_totals=month_totals,
        keyword=filters["q"],
        kind_filter=filters["kind"],
        filters=filters,
        filters_active=filters_active,
        edit_item=edit_item,
        expense_categories=expense_categories,
        income_categories=income_categories,
        payment_methods=payment_methods,
        sidebar_budget_remaining=sidebar_budget_remaining,
        sidebar_budget_summary=sidebar_budget_summary,
        now_month_label=f"{date.today().month}月",
    )


# =====================================
# 8. 収支登録・編集
# =====================================

@app.route("/save", methods=["POST"])
def save_transaction():

    kind = request.form.get("kind", "")
    amount = positive_number(request.form.get("amount"))
    category = request.form.get("category", "")
    transaction_date = valid_date(
        request.form.get("transaction_date")
    )

    description = request.form.get(
        "description", ""
    ).strip()[:100]

    payment_method = request.form.get(
        "payment_method", "現金"
    )

    transaction_id = request.form.get(
        "transaction_id", ""
    ).strip()
    return_to = request.form.get("return_to", "home")
    return_day = valid_date(request.form.get("return_day"))

    if kind not in ("income", "expense"):
        flash("収入または支出を選択してください。", "error")
        return redirect(url_for("index"))

    if amount is None or transaction_date is None:
        flash("金額または日付を確認してください。", "error")
        return redirect(url_for("index"))

    with get_db() as conn:
        allowed = get_income_categories(conn) if kind == "income" else get_expense_categories(conn)
        allowed_payment_methods = get_payment_methods(conn)

    if category not in allowed:
        flash("カテゴリーを確認してください。", "error")
        return redirect(url_for(
            "index",
            month=transaction_date[:7],
            day=transaction_date,
        ))

    if payment_method not in allowed_payment_methods:
        payment_method = "その他"

    with get_db() as conn:

        if transaction_id:

            try:
                item_id = int(transaction_id)

                cursor = conn.execute("""
                    UPDATE transactions
                    SET kind=?, amount=?, category=?,
                        description=?, transaction_date=?,
                        payment_method=?
                    WHERE id=?
                """, (
                    kind,
                    amount,
                    category,
                    description,
                    transaction_date,
                    payment_method,
                    item_id,
                ))

                if cursor.rowcount:
                    flash("取引を更新しました。", "success")
                else:
                    flash("編集する取引が見つかりません。", "error")

            except ValueError:
                flash("編集情報が正しくありません。", "error")

        else:

            conn.execute("""
                INSERT INTO transactions (
                    kind, amount, category,
                    description, transaction_date, payment_method
                )
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                kind,
                amount,
                category,
                description,
                transaction_date,
                payment_method,
            ))

            flash("取引を登録しました。", "success")

    if return_to == "home" and return_day and return_day[:7] == transaction_date[:7]:
        return redirect(url_for("index", month=transaction_date[:7], day=return_day))
    if return_to == "transactions":
        return redirect(url_for("transactions_page", month=transaction_date[:7]))
    return redirect(url_for("index", month=transaction_date[:7]))


@app.route("/delete/<int:item_id>", methods=["POST"])
def delete_transaction(item_id):

    month = valid_month(request.form.get("month"))
    return_to = request.form.get("return_to", "transactions")
    return_day = valid_date(request.form.get("return_day"))

    with get_db() as conn:
        conn.execute(
            "DELETE FROM transactions WHERE id=?",
            (item_id,),
        )

    flash("取引を削除しました。", "success")
    if return_to == "home" and return_day and return_day[:7] == month:
        return redirect(url_for("index", month=month, day=return_day))
    return redirect(url_for("transactions_page", month=month))


# =====================================
# 9. 管理ページ
# =====================================

@app.route("/manage")
def manage_page():

    month = valid_month(request.args.get("month"))

    with get_db() as conn:

        totals = get_month_totals(conn, month)

        budgets = conn.execute("""
            SELECT *
            FROM budgets
            WHERE month=?
            ORDER BY category
        """, (month,)).fetchall()

        budget_items = []

        for item in budgets:

            if item["category"] == "月全体":
                used = totals["expense"]
            else:
                row = conn.execute("""
                    SELECT COALESCE(SUM(amount), 0) AS total
                    FROM transactions
                    WHERE kind='expense'
                      AND category=?
                      AND substr(transaction_date, 1, 7)=?
                """, (item["category"], month)).fetchone()

                used = int(row["total"])

            amount = int(item["amount"])
            percent = round(used / amount * 100, 1) if amount else 0

            budget_items.append({
                **dict(item),
                "used": used,
                "remaining": amount - used,
                "percent": percent,
                "bar_percent": min(percent, 100),
            })

        reminders = get_reminder_occurrences(conn, month)

        goals = conn.execute("""
            SELECT * FROM savings_goals
            ORDER BY id DESC
        """).fetchall()

        savings_items = []

        for goal in goals:
            target = int(goal["target_amount"])
            current = int(goal["current_amount"])
            percent = current / target * 100 if target else 0

            savings_items.append({
                **dict(goal),
                "percent": round(percent, 1),
                "bar_percent": min(percent, 100),
            })

        expense_categories = get_expense_categories(conn)
        income_categories = get_income_categories(conn)
        payment_methods = get_payment_methods(conn)
        custom_categories = conn.execute(
            "SELECT * FROM custom_categories ORDER BY kind, name"
        ).fetchall()
        custom_payment_methods = conn.execute(
            "SELECT * FROM custom_payment_methods ORDER BY name"
        ).fetchall()
        previous_budget_month = previous_month(month)
        previous_budget_count = conn.execute(
            "SELECT COUNT(*) FROM budgets WHERE month=?", (previous_budget_month,)
        ).fetchone()[0]
        edit_budget_id = request.args.get("edit_budget", type=int)
        edit_budget = conn.execute(
            "SELECT * FROM budgets WHERE id=? AND month=?", (edit_budget_id, month)
        ).fetchone() if edit_budget_id else None
        edit_reminder_id = request.args.get("edit_reminder", type=int)
        edit_reminder = conn.execute(
            "SELECT * FROM reminders WHERE id=?", (edit_reminder_id,)
        ).fetchone() if edit_reminder_id else None
        edit_savings_id = request.args.get("edit_savings", type=int)
        edit_savings = conn.execute(
            "SELECT * FROM savings_goals WHERE id=?", (edit_savings_id,)
        ).fetchone() if edit_savings_id else None
        sidebar_budget_summary = get_budget_summary(
            conn, date.today().strftime("%Y-%m")
        )
        sidebar_budget_remaining = sidebar_budget_summary["remaining"]

    return render_template(
        "manage.html",
        month=month,
        budget_items=budget_items,
        reminders=reminders,
        savings_items=savings_items,
        budget_categories=["月全体"] + expense_categories,
        expense_categories=expense_categories,
        income_categories=income_categories,
        payment_methods=payment_methods,
        custom_categories=custom_categories,
        custom_payment_methods=custom_payment_methods,
        previous_budget_month=previous_budget_month,
        previous_budget_count=previous_budget_count,
        edit_budget=edit_budget,
        edit_reminder=edit_reminder,
        edit_savings=edit_savings,
        sidebar_budget_remaining=sidebar_budget_remaining,
        sidebar_budget_summary=sidebar_budget_summary,
        now_month_label=f"{date.today().month}月",
    )


# =====================================
# 10. 予算
# =====================================

@app.route("/budget/save", methods=["POST"])
def save_budget():

    month = valid_month(request.form.get("month"))
    category = request.form.get("category", "")
    amount = positive_number(request.form.get("amount"))

    with get_db() as conn:
        allowed_budget_categories = get_budget_categories(conn)

    if category not in allowed_budget_categories or amount is None:
        flash("予算の入力内容を確認してください。", "error")
        return redirect(url_for("manage_page", month=month))

    with get_db() as conn:
        conn.execute("""
            INSERT INTO budgets (month, category, amount)
            VALUES (?, ?, ?)
            ON CONFLICT(month, category)
            DO UPDATE SET amount=excluded.amount
        """, (month, category, amount))

    flash("予算を保存しました。", "success")
    return redirect(url_for("manage_page", month=month))


@app.route("/budget/delete/<int:item_id>", methods=["POST"])
def delete_budget(item_id):

    month = valid_month(request.form.get("month"))

    with get_db() as conn:
        conn.execute("DELETE FROM budgets WHERE id=?", (item_id,))

    flash("予算を削除しました。", "success")
    return redirect(url_for("manage_page", month=month))


# =====================================
# 11. 支払予定・繰り返し設定
# =====================================

@app.route("/reminder/save", methods=["POST"])
def save_reminder():
    title = request.form.get("title", "").strip()[:80]
    amount_text = request.form.get("amount", "0").strip()
    due_date = valid_date(request.form.get("due_date"))
    payment_method = request.form.get("payment_method", "現金")
    category = request.form.get("category", "その他")
    note = request.form.get("note", "").strip()[:200]
    recurrence = request.form.get("recurrence", "none")
    reminder_id_text = request.form.get("reminder_id", "").strip()

    try:
        amount = max(0, int(amount_text or "0"))
    except ValueError:
        amount = -1

    if not title or due_date is None or amount < 0:
        flash("支払予定の内容を確認してください。", "error")
        return redirect(url_for("manage_page"))

    with get_db() as conn:
        allowed_expense_categories = get_expense_categories(conn)
        allowed_payment_methods = get_payment_methods(conn)
    if category not in allowed_expense_categories:
        category = "その他"
    if payment_method not in allowed_payment_methods:
        payment_method = "その他"
    if recurrence not in ("none", "monthly"):
        recurrence = "none"

    if reminder_id_text:
        try:
            reminder_id = int(reminder_id_text)
        except ValueError:
            flash("編集対象の支払予定を確認できません。", "error")
            return redirect(url_for("manage_page"))
        with get_db() as conn:
            existing = conn.execute("SELECT * FROM reminders WHERE id=?", (reminder_id,)).fetchone()
            if existing is None:
                flash("編集する支払予定が見つかりません。", "error")
                return redirect(url_for("manage_page"))
            history_count = conn.execute(
                "SELECT COUNT(*) FROM reminder_payments WHERE reminder_id=?", (reminder_id,)
            ).fetchone()[0]
            if history_count and (due_date != existing["due_date"] or recurrence != existing["recurrence"]):
                flash("支払状態の履歴があるため、支払予定日と繰り返し設定は変更できません。ほかの項目を編集してください。", "error")
                return redirect(url_for("manage_page", month=valid_month(request.form.get("return_month") or existing["due_date"][:7]), edit_reminder=reminder_id))
            conn.execute("""
                UPDATE reminders
                SET title=?, amount=?, due_date=?, payment_method=?,
                    category=?, note=?, recurrence=?
                WHERE id=?
            """, (title, amount, due_date, payment_method, category, note, recurrence, reminder_id))
        flash("支払予定を更新しました。", "success")
    else:
        with get_db() as conn:
            conn.execute("""
                INSERT INTO reminders (
                    title, amount, due_date, payment_method,
                    category, note, recurrence
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (title, amount, due_date, payment_method, category, note, recurrence))
        flash("支払予定を登録しました。", "success")
    return redirect(url_for("manage_page", month=valid_month(request.form.get("return_month") or due_date[:7])))


@app.route("/reminder/toggle/<int:item_id>", methods=["POST"])
def toggle_reminder(item_id):

    due_date = valid_date(request.form.get("due_date"))
    month = valid_month(request.form.get("month"))

    if due_date is None:
        flash("支払日を確認してください。", "error")
        return redirect(url_for("manage_page", month=month))

    message = ""
    with get_db() as conn:
        reminder = conn.execute(
            "SELECT * FROM reminders WHERE id=?", (item_id,)
        ).fetchone()
        if reminder is None:
            flash("支払予定が見つかりません。", "error")
            return redirect(url_for("manage_page", month=month))

        current = conn.execute("""
            SELECT is_paid FROM reminder_payments
            WHERE reminder_id=? AND due_date=?
        """, (item_id, due_date)).fetchone()
        new_status = 0 if current and current["is_paid"] else 1

        conn.execute("""
            INSERT INTO reminder_payments (reminder_id, due_date, is_paid)
            VALUES (?, ?, ?)
            ON CONFLICT(reminder_id, due_date)
            DO UPDATE SET is_paid=excluded.is_paid
        """, (item_id, due_date, new_status))

        if new_status:
            created = False
            if int(reminder["amount"]) > 0:
                before = conn.total_changes
                conn.execute("""
                    INSERT OR IGNORE INTO transactions (
                        kind, amount, category, description,
                        transaction_date, payment_method,
                        source_reminder_id, source_due_date
                    ) VALUES ('expense', ?, ?, ?, ?, ?, ?, ?)
                """, (
                    int(reminder["amount"]),
                    reminder["category"],
                    f"支払予定: {reminder['title']}",
                    due_date,
                    reminder["payment_method"],
                    item_id,
                    due_date,
                ))
                created = conn.total_changes > before
            if created:
                message = "支払済みにし、支出記録にも自動登録しました。"
            elif int(reminder["amount"]) > 0:
                message = "支払済みにしました。対応する支出記録は登録済みです。"
            else:
                message = "支払済みにしました。金額が0円のため支出記録は作成していません。"
        else:
            conn.execute("""
                DELETE FROM transactions
                WHERE source_reminder_id=? AND source_due_date=?
            """, (item_id, due_date))
            message = "未払いに戻し、連動して作成した支出記録も取り消しました。"

    flash(message, "success")
    if request.form.get("return_to") == "home":
        return_day = valid_date(request.form.get("return_day"))
        if return_day and return_day[:7] == month:
            return redirect(url_for("index", month=month, day=return_day))
        return redirect(url_for("index", month=month))
    return redirect(url_for("manage_page", month=month))


@app.route("/reminder/delete/<int:item_id>", methods=["POST"])
def delete_reminder(item_id):

    month = valid_month(request.form.get("month"))

    with get_db() as conn:
        conn.execute(
            "DELETE FROM reminder_payments WHERE reminder_id=?",
            (item_id,),
        )
        conn.execute(
            "DELETE FROM reminders WHERE id=?",
            (item_id,),
        )

    flash("支払予定を削除しました。", "success")
    return redirect(url_for("manage_page", month=month))


# =====================================
# 12. 貯金目標
# =====================================

@app.route("/savings/save", methods=["POST"])
def save_savings():
    title = request.form.get("title", "").strip()[:80]
    target = positive_number(request.form.get("target_amount"))
    try:
        current = max(0, int(request.form.get("current_amount", "0")))
    except ValueError:
        current = 0
    target_date = request.form.get("target_date", "")
    memo = request.form.get("memo", "").strip()[:200]
    goal_id_text = request.form.get("goal_id", "").strip()

    if not title or target is None:
        flash("目標名と金額を確認してください。", "error")
        return redirect(url_for("manage_page"))
    if target_date and valid_date(target_date) is None:
        flash("目標日を確認してください。", "error")
        return redirect(url_for("manage_page"))

    with get_db() as conn:
        if goal_id_text:
            try:
                goal_id = int(goal_id_text)
            except ValueError:
                flash("編集対象の貯金目標を確認できません。", "error")
                return redirect(url_for("manage_page"))
            cursor = conn.execute("""
                UPDATE savings_goals
                SET title=?, target_amount=?, current_amount=?, target_date=?, memo=?
                WHERE id=?
            """, (title, target, current, target_date, memo, goal_id))
            if not cursor.rowcount:
                flash("編集する貯金目標が見つかりません。", "error")
                return redirect(url_for("manage_page"))
            message = "貯金目標を更新しました。"
        else:
            conn.execute("""
                INSERT INTO savings_goals (
                    title, target_amount, current_amount, target_date, memo
                ) VALUES (?, ?, ?, ?, ?)
            """, (title, target, current, target_date, memo))
            message = "貯金目標を登録しました。"
    flash(message, "success")
    return redirect(url_for("manage_page", month=valid_month(request.form.get("month"))))


@app.route("/savings/add/<int:item_id>", methods=["POST"])
def add_savings(item_id):

    amount = positive_number(request.form.get("amount"))

    if amount is None:
        flash("積立金額を確認してください。", "error")
        return redirect(url_for("manage_page"))

    with get_db() as conn:
        conn.execute("""
            UPDATE savings_goals
            SET current_amount=current_amount+?
            WHERE id=?
        """, (amount, item_id))

    flash("貯金額を追加しました。", "success")
    return redirect(url_for("manage_page"))


@app.route("/savings/delete/<int:item_id>", methods=["POST"])
def delete_savings(item_id):
    month = valid_month(request.form.get("month"))
    with get_db() as conn:
        conn.execute("DELETE FROM savings_goals WHERE id=?", (item_id,))
    flash("貯金目標を削除しました。", "success")
    return redirect(url_for("manage_page", month=month))




# =====================================
# 10.5 予算のコピー・取引の再登録
# =====================================

@app.route("/budget/copy", methods=["POST"])
def copy_previous_budget():
    month = valid_month(request.form.get("month"))
    source_month = previous_month(month)
    with get_db() as conn:
        source_count = conn.execute(
            "SELECT COUNT(*) FROM budgets WHERE month=?", (source_month,)
        ).fetchone()[0]
        if not source_count:
            flash(f"{source_month}の予算が見つかりません。", "error")
            return redirect(url_for("manage_page", month=month))
        conn.execute("""
            INSERT INTO budgets (month, category, amount)
            SELECT ?, category, amount FROM budgets WHERE month=?
            ON CONFLICT(month, category) DO UPDATE SET amount=excluded.amount
        """, (month, source_month))
    flash(f"{source_month}の予算を{month}にコピーしました。既存の同じカテゴリーの予算は上書きされています。", "success")
    return redirect(url_for("manage_page", month=month))


@app.route("/transactions/duplicate/<int:item_id>", methods=["POST"])
def duplicate_transaction(item_id):
    return_to = request.form.get("return_to", "transactions")
    month = valid_month(request.form.get("month"))
    with get_db() as conn:
        item = conn.execute(
            "SELECT * FROM transactions WHERE id=?", (item_id,)
        ).fetchone()
        if item is None:
            flash("複製する取引が見つかりません。", "error")
            return redirect(url_for("transactions_page"))
        today = date.today().isoformat()
        conn.execute("""
            INSERT INTO transactions (
                kind, amount, category, description, transaction_date,
                payment_method, source_reminder_id, source_due_date
            ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL)
        """, (
            item["kind"], item["amount"], item["category"],
            item["description"], today, item["payment_method"],
        ))
    flash("取引内容を今日の日付で複製しました。内容を確認して必要に応じて編集してください。", "success")
    if return_to == "home":
        return redirect(url_for("index", month=today[:7]))
    return redirect(url_for("transactions_page", month=today[:7]))


# =====================================
# 10.6 カテゴリー・支払方法のカスタマイズ
# =====================================

@app.route("/settings/category/add", methods=["POST"])
def add_custom_category():
    name = request.form.get("name", "").strip()[:24]
    kind = request.form.get("kind", "expense")
    month = valid_month(request.form.get("month"))
    if not name or kind not in ("expense", "income"):
        flash("カテゴリー名と種類を確認してください。", "error")
        return redirect(url_for("manage_page", month=month))
    builtins = EXPENSE_CATEGORIES if kind == "expense" else INCOME_CATEGORIES
    if name in builtins:
        flash("標準カテゴリーと同じ名前は登録できません。", "error")
        return redirect(url_for("manage_page", month=month))
    with get_db() as conn:
        try:
            conn.execute(
                "INSERT INTO custom_categories (name, kind) VALUES (?, ?)",
                (name, kind),
            )
        except sqlite3.IntegrityError:
            flash("同じカテゴリーはすでに登録されています。", "error")
            return redirect(url_for("manage_page", month=month))
    flash("カテゴリーを追加しました。", "success")
    return redirect(url_for("manage_page", month=month))


@app.route("/settings/category/delete/<int:item_id>", methods=["POST"])
def delete_custom_category(item_id):
    month = valid_month(request.form.get("month"))
    with get_db() as conn:
        item = conn.execute(
            "SELECT * FROM custom_categories WHERE id=?", (item_id,)
        ).fetchone()
        if item is None:
            flash("カテゴリーが見つかりません。", "error")
            return redirect(url_for("manage_page", month=month))
        used = conn.execute("""
            SELECT
                (SELECT COUNT(*) FROM transactions WHERE category=?) +
                (SELECT COUNT(*) FROM reminders WHERE category=?) +
                (SELECT COUNT(*) FROM budgets WHERE category=?) AS total
        """, (item["name"], item["name"], item["name"])).fetchone()["total"]
        if used:
            flash("取引・支払予定・予算で使用中のため削除できません。先に使用箇所を変更してください。", "error")
        else:
            conn.execute("DELETE FROM custom_categories WHERE id=?", (item_id,))
            flash("カテゴリーを削除しました。", "success")
    return redirect(url_for("manage_page", month=month))


@app.route("/settings/payment-method/add", methods=["POST"])
def add_custom_payment_method():
    name = request.form.get("name", "").strip()[:24]
    month = valid_month(request.form.get("month"))
    if not name:
        flash("支払方法名を入力してください。", "error")
        return redirect(url_for("manage_page", month=month))
    if name in PAYMENT_METHODS:
        flash("標準の支払方法と同じ名前は登録できません。", "error")
        return redirect(url_for("manage_page", month=month))
    with get_db() as conn:
        try:
            conn.execute(
                "INSERT INTO custom_payment_methods (name) VALUES (?)", (name,)
            )
        except sqlite3.IntegrityError:
            flash("同じ支払方法はすでに登録されています。", "error")
            return redirect(url_for("manage_page", month=month))
    flash("支払方法を追加しました。", "success")
    return redirect(url_for("manage_page", month=month))


@app.route("/settings/payment-method/delete/<int:item_id>", methods=["POST"])
def delete_custom_payment_method(item_id):
    month = valid_month(request.form.get("month"))
    with get_db() as conn:
        item = conn.execute(
            "SELECT * FROM custom_payment_methods WHERE id=?", (item_id,)
        ).fetchone()
        if item is None:
            flash("支払方法が見つかりません。", "error")
            return redirect(url_for("manage_page", month=month))
        used = conn.execute("""
            SELECT
                (SELECT COUNT(*) FROM transactions WHERE payment_method=?) +
                (SELECT COUNT(*) FROM reminders WHERE payment_method=?) AS total
        """, (item["name"], item["name"])).fetchone()["total"]
        if used:
            flash("取引または支払予定で使用中のため削除できません。先に使用箇所を変更してください。", "error")
        else:
            conn.execute("DELETE FROM custom_payment_methods WHERE id=?", (item_id,))
            flash("支払方法を削除しました。", "success")
    return redirect(url_for("manage_page", month=month))


# =====================================
# 10.7 データのバックアップ・復元
# =====================================

BACKUP_TABLES = (
    "transactions", "budgets", "savings_goals", "reminders",
    "reminder_payments", "custom_categories", "custom_payment_methods",
)


@app.route("/backup/export")
def export_backup():
    with get_db() as conn:
        payload = {
            "app": "local-household-finance",
            "schema_version": BACKUP_SCHEMA_VERSION,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "tables": {},
        }
        for table in BACKUP_TABLES:
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            payload["tables"][table] = [dict(row) for row in rows]
    data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    return send_file(
        io.BytesIO(data),
        mimetype="application/json; charset=utf-8",
        as_attachment=True,
        download_name=f"kakeibo_backup_{date.today().isoformat()}.json",
    )


@app.route("/backup/restore", methods=["POST"])
def restore_backup():
    backup_file = request.files.get("backup_file")
    month = valid_month(request.form.get("month"))
    if not backup_file or not backup_file.filename:
        flash("復元するバックアップファイルを選択してください。", "error")
        return redirect(url_for("manage_page", month=month))
    try:
        raw = backup_file.read(16 * 1024 * 1024 + 1)
        if len(raw) > 16 * 1024 * 1024:
            raise ValueError("ファイルサイズが16MBを超えています。")
        payload = json.loads(raw.decode("utf-8-sig"))
        if payload.get("app") != "local-household-finance" or payload.get("schema_version") != BACKUP_SCHEMA_VERSION:
            raise ValueError("このアプリで作成した対応形式のバックアップではありません。")
        tables = payload.get("tables")
        if not isinstance(tables, dict) or set(tables.keys()) != set(BACKUP_TABLES):
            raise ValueError("バックアップのデータ構成が正しくありません。")
        for table in BACKUP_TABLES:
            if not isinstance(tables[table], list):
                raise ValueError(f"{table}のデータ形式が正しくありません。")
            if len(tables[table]) > 200000:
                raise ValueError("データ件数が上限を超えています。")
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, AttributeError) as exc:
        flash(f"バックアップを読み込めませんでした：{exc}", "error")
        return redirect(url_for("manage_page", month=month))

    # 復元直前のDBも自動保存して、万一に備える。
    if DB_PATH.exists():
        safety_path = DB_PATH.parent / f"kakeibo_before_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
        shutil.copy2(DB_PATH, safety_path)

    try:
        with get_db() as conn:
            table_columns = {}
            for table in BACKUP_TABLES:
                table_columns[table] = {
                    row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
                }
            # すべてのレコードを先に検証してから置き換える。
            # 古いDBだけに存在する reminders.is_paid は移行済みのため読み飛ばす。
            normalized_tables = {}
            for table in BACKUP_TABLES:
                normalized_rows = []
                expected_keys = None
                for row in tables[table]:
                    if not isinstance(row, dict):
                        raise ValueError(f"{table}のデータ形式が正しくありません。")
                    unknown = set(row) - table_columns[table]
                    if unknown - ({"is_paid"} if table == "reminders" else set()):
                        raise ValueError(f"{table}に未対応の項目があります。")
                    normalized = {key: value for key, value in row.items() if key in table_columns[table]}
                    if expected_keys is None:
                        expected_keys = set(normalized)
                    elif set(normalized) != expected_keys:
                        raise ValueError(f"{table}のレコード間で項目が一致しません。")
                    normalized_rows.append(normalized)
                normalized_tables[table] = normalized_rows

            for table in reversed(BACKUP_TABLES):
                conn.execute(f"DELETE FROM {table}")
            for table in BACKUP_TABLES:
                rows = normalized_tables[table]
                if not rows:
                    continue
                columns = sorted(rows[0].keys())
                if not columns:
                    continue
                column_sql = ", ".join(columns)
                placeholders = ", ".join("?" for _ in columns)
                for row in rows:
                    conn.execute(
                        f"INSERT INTO {table} ({column_sql}) VALUES ({placeholders})",
                        [row[column] for column in columns],
                    )
    except (sqlite3.Error, ValueError, TypeError) as exc:
        flash(f"復元できませんでした。現在のデータは変更されていません：{exc}", "error")
        return redirect(url_for("manage_page", month=month))

    flash("バックアップからデータを復元しました。画面を再読み込みして確認してください。", "success")
    return redirect(url_for("index", month=month))


# =====================================
# 13. 年間レポート
# =====================================

@app.route("/reports")
def reports_page():

    try:
        year = int(request.args.get("year", date.today().year))
        if not 2000 <= year <= 2100:
            raise ValueError
    except ValueError:
        year = date.today().year

    with get_db() as conn:

        rows = conn.execute("""
            SELECT
                substr(transaction_date, 1, 7) AS month,
                SUM(CASE WHEN kind='income' THEN amount ELSE 0 END) AS income,
                SUM(CASE WHEN kind='expense' THEN amount ELSE 0 END) AS expense
            FROM transactions
            WHERE substr(transaction_date, 1, 4)=?
            GROUP BY substr(transaction_date, 1, 7)
        """, (str(year),)).fetchall()
        category_rows = conn.execute("""
            SELECT category, SUM(amount) AS total, COUNT(*) AS count
            FROM transactions
            WHERE kind='expense' AND substr(transaction_date, 1, 4)=?
            GROUP BY category
            ORDER BY total DESC
        """, (str(year),)).fetchall()
        previous_totals = conn.execute("""
            SELECT
                COALESCE(SUM(CASE WHEN kind='income' THEN amount ELSE 0 END), 0) AS income,
                COALESCE(SUM(CASE WHEN kind='expense' THEN amount ELSE 0 END), 0) AS expense
            FROM transactions
            WHERE substr(transaction_date, 1, 4)=?
        """, (str(year - 1),)).fetchone()
        sidebar_budget_summary = get_budget_summary(
            conn, date.today().strftime("%Y-%m")
        )
        sidebar_budget_remaining = sidebar_budget_summary["remaining"]

    lookup = {row["month"]: row for row in rows}
    annual_data = []

    for number in range(1, 13):
        key = f"{year}-{number:02d}"
        row = lookup.get(key)

        income = int(row["income"]) if row else 0
        expense = int(row["expense"]) if row else 0

        annual_data.append({
            "month": number,
            "income": income,
            "expense": expense,
            "balance": income - expense,
        })

    annual_max = max(
        [1]
        + [item["income"] for item in annual_data]
        + [item["expense"] for item in annual_data]
    )

    annual_income = sum(item["income"] for item in annual_data)
    annual_expense = sum(item["expense"] for item in annual_data)
    months_with_data = sum(1 for item in annual_data if item["income"] or item["expense"])
    average_monthly_expense = round(annual_expense / months_with_data) if months_with_data else 0
    top_spending_month = max(annual_data, key=lambda item: item["expense"])
    category_summary = [
        {"category": row["category"], "total": int(row["total"]), "count": int(row["count"]),
         "percent": round(int(row["total"]) / annual_expense * 100, 1) if annual_expense else 0}
        for row in category_rows[:8]
    ]
    previous_income = int(previous_totals["income"])
    previous_expense = int(previous_totals["expense"])
    income_change = annual_income - previous_income
    expense_change = annual_expense - previous_expense

    return render_template(
        "reports.html",
        year=year,
        annual_data=annual_data,
        annual_max=annual_max,
        annual_income=annual_income,
        annual_expense=annual_expense,
        annual_balance=annual_income - annual_expense,
        months_with_data=months_with_data,
        average_monthly_expense=average_monthly_expense,
        top_spending_month=top_spending_month,
        category_summary=category_summary,
        previous_income=previous_income,
        previous_expense=previous_expense,
        income_change=income_change,
        sidebar_budget_remaining=sidebar_budget_remaining,
        sidebar_budget_summary=sidebar_budget_summary,
        now_month_label=f"{date.today().month}月",
        expense_change=expense_change,
    )


# =====================================
# 14. CSV出力
# =====================================

@app.route("/export")
def export_csv():
    month = valid_month(request.args.get("month"))
    filters = normalize_transaction_filters(request.args)
    scope = request.args.get("scope", "filtered")
    if scope == "month":
        filters = {key: "" for key in filters}
    conditions, params = build_transaction_conditions(month, filters)

    with get_db() as conn:
        rows = conn.execute(f"""
            SELECT transaction_date, kind, category, amount, payment_method, description
            FROM transactions
            WHERE {" AND ".join(conditions)}
            ORDER BY transaction_date, id
        """, params).fetchall()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["日付", "種類", "カテゴリー", "金額", "支払い方法", "メモ"])
    for row in rows:
        writer.writerow([
            row["transaction_date"],
            "収入" if row["kind"] == "income" else "支出",
            row["category"], row["amount"], row["payment_method"], row["description"],
        ])
    data = io.BytesIO(output.getvalue().encode("utf-8-sig"))
    suffix = "検索結果" if scope != "month" and any(v not in ("", None) for v in filters.values()) else "全件"
    return send_file(
        data,
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"kakeibo_{month}_{suffix}.csv",
    )


# =====================================
# 15. エラー
# =====================================

@app.errorhandler(413)
def request_too_large(error):
    return render_template(
        "error.html",
        message="アップロードできるファイルは16MBまでです。",
    ), 413


@app.errorhandler(404)
def not_found(error):
    return render_template(
        "error.html",
        message="ページが見つかりませんでした。",
    ), 404


@app.errorhandler(500)
def server_error(error):
    return render_template(
        "error.html",
        message="処理中にエラーが発生しました。",
    ), 500


@app.route("/healthz")
def healthz():
    try:
        with get_db() as conn:
            conn.execute("SELECT 1").fetchone()
        return jsonify({"status": "ok"}), 200
    except sqlite3.Error:
        return jsonify({"status": "error"}), 503


# =====================================
# 16. 起動
# =====================================

if __name__ == "__main__":

    init_db()

    print("家計簿アプリを起動します。")
    print("http://127.0.0.1:5000")

    app.run(
        host="127.0.0.1",
        port=5000,
        debug=False,
        use_reloader=False,
    )
