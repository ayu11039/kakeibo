"""Regression suite for the Household Budget app UI and core interactions.

The tests use a temporary SQLite database copied from the project fixture and
lightweight Flask shims so they can run without an installed Flask package.
No user's live database is opened or modified.
"""
from __future__ import annotations

import sys
import tempfile
import types
import unittest
from pathlib import Path
from urllib.parse import urlencode

from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).resolve().parents[1]


class MultiDict(dict):
    def get(self, key, default=None, type=None):
        value = super().get(key, default)
        if type is not None and value is not None:
            try:
                return type(value)
            except (TypeError, ValueError):
                return default
        return value


class RequestStub:
    args = MultiDict()
    form = MultiDict()
    files = {}
    method = 'GET'


class FlaskStub:
    def __init__(self, *args, **kwargs):
        self.config = {}
        self.routes = {}
        self.error_handlers = {}

    def route(self, path, methods=None):
        def decorator(fn):
            self.routes[(path, tuple(methods or ('GET',)))] = fn
            return fn
        return decorator

    def errorhandler(self, code):
        def decorator(fn):
            self.error_handlers[code] = fn
            return fn
        return decorator

    def before_request(self, fn):
        self.before_request_func = fn
        return fn

    def context_processor(self, fn):
        self.context_processor_func = fn
        return fn

    def run(self, **kwargs):
        return None


flask_stub = types.ModuleType('flask')
flask_stub.Flask = FlaskStub
flask_stub.request = RequestStub()
flask_stub.flash = lambda *args, **kwargs: None
flask_stub.jsonify = lambda value=None, **kwargs: value if value is not None else kwargs
flask_stub.redirect = lambda location: ('redirect', location)
flask_stub.send_file = lambda file, **kwargs: ('file', file, kwargs)
flask_stub.render_template = lambda name, **context: (name, context)
flask_stub.url_for = lambda endpoint, **kwargs: '/' + endpoint
sys.modules['flask'] = flask_stub
sys.path.insert(0, str(ROOT))

import kakeibo as app  # noqa: E402


class KakeiboRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = Environment(
            loader=FileSystemLoader(ROOT / 'templates'),
            autoescape=select_autoescape(['html', 'xml']),
        )
        cls.last_context = {}

        def build_url(endpoint, **kwargs):
            routes = {
                'index': '/',
                'transactions_page': '/transactions',
                'manage_page': '/manage',
                'reports_page': '/reports',
                'save_transaction': '/save',
                'save_reminder': '/reminder/save',
                'static': '/static/' + kwargs.pop('filename', ''),
            }
            path = routes.get(endpoint, '/' + endpoint)
            if kwargs:
                path += '?' + urlencode(kwargs)
            return path

        cls.env.globals['url_for'] = build_url
        cls.env.globals['get_flashed_messages'] = lambda **kwargs: []

        def render_template(name, **context):
            cls.last_context.clear()
            cls.last_context.update(context)
            return cls.env.get_template(name).render(**context)

        app.render_template = render_template
        app.url_for = build_url

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory(prefix='kakeibo_test_')
        self.work = Path(self.tempdir.name)
        app.BASE_DIR = self.work
        app.DB_PATH = self.work / 'kakeibo.db'
        app.init_db()
        app.request.args = MultiDict({'month': '2026-12'})
        app.request.form = MultiDict()
        app.request.files = {}
        app.request.method = 'GET'

    def tearDown(self):
        self.tempdir.cleanup()

    def db(self):
        return app.get_db()

    # -----------------------
    # Unit tests
    # -----------------------
    def test_month_navigation_helpers_across_year_boundary(self):
        self.assertEqual(app.previous_month('2027-01'), '2026-12')
        self.assertEqual(app.next_month('2026-12'), '2027-01')
        self.assertEqual(app.valid_month('2026-13'), app.date.today().strftime('%Y-%m'))

    def test_amount_and_date_validation(self):
        self.assertEqual(app.positive_number('12,345'), 12345)
        self.assertIsNone(app.positive_number('0'))
        self.assertIsNone(app.positive_number('abc'))
        self.assertEqual(app.valid_date('2026-12-11'), '2026-12-11')
        self.assertIsNone(app.valid_date('2026-02-30'))

    def test_month_totals_are_aggregated_by_kind(self):
        with self.db() as conn:
            conn.execute("DELETE FROM transactions WHERE substr(transaction_date,1,7)='2026-12'")
            conn.executemany(
                "INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES(?,?,?,?,?,?)",
                [
                    ('income', 200000, '給料', 'salary test', '2026-12-01', '銀行振込'),
                    ('expense', 12000, '食費', 'food test', '2026-12-02', '現金'),
                    ('expense', 8000, '趣味・娯楽', 'hobby test', '2026-12-03', '現金'),
                ],
            )
            totals = app.get_month_totals(conn, '2026-12')
        self.assertEqual(totals, {'income': 200000, 'expense': 20000, 'balance': 180000, 'count': 3})

    # -----------------------
    # Integration tests
    # -----------------------
    def test_save_transaction_persists_and_dashboard_reflects_it(self):
        app.request.form = MultiDict({
            'kind': 'expense', 'amount': '4321', 'category': '食費',
            'transaction_date': '2026-12-11', 'payment_method': '現金',
            'description': 'integration test lunch', 'transaction_id': '',
        })
        result = app.save_transaction()
        self.assertEqual(result[0], 'redirect')
        with self.db() as conn:
            row = conn.execute(
                "SELECT * FROM transactions WHERE description='integration test lunch'"
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row['amount'], 4321)

        app.request.args = MultiDict({'month': '2026-12'})
        html = app.index()
        self.assertIn('integration test lunch', html)
        self.assertIn('¥4,321', html)

    def test_day_api_returns_daily_records(self):
        with self.db() as conn:
            conn.execute(
                "INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES('expense',765,'食費','api test','2026-12-11','現金')"
            )
        result = app.api_day('2026-12-11')
        self.assertEqual(result['date'], '2026-12-11')
        self.assertTrue(any(item['description'] == 'api test' for item in result['transactions']))

    def test_donut_data_and_rendered_category_amount_list(self):
        with self.db() as conn:
            conn.execute("DELETE FROM transactions WHERE substr(transaction_date,1,7)='2026-12'")
            conn.executemany(
                "INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES('expense',?,?,?,?,?)",
                [
                    (4500, '食費', 'food', '2026-12-01', '現金'),
                    (3500, '趣味・娯楽', 'hobby', '2026-12-02', '現金'),
                    (2000, '交通費', 'transport', '2026-12-03', '現金'),
                ],
            )
        app.request.args = MultiDict({'month': '2026-12'})
        html = app.index()
        chart = self.last_context['category_chart']
        self.assertEqual(sum(item['total'] for item in chart), 10000)
        self.assertAlmostEqual(sum(item['percent'] for item in chart), 100.0, places=1)
        self.assertTrue(all(item['color'].startswith('#') for item in chart))
        self.assertTrue(all(' ' in item['dasharray'] for item in chart))
        self.assertIn('<svg class="category-donut"', html)
        self.assertIn('カテゴリー別支出金額', html)
        self.assertIn('食費', html)
        self.assertIn('趣味・娯楽', html)
        self.assertIn('交通費', html)
        self.assertIn('¥4,500', html)
        self.assertIn('¥3,500', html)
        self.assertIn('¥2,000', html)

    def test_calendar_previous_and_next_month_links_render(self):
        app.request.args = MultiDict({'month': '2026-12'})
        html = app.index()
        self.assertIn('href="/?month=2026-11"', html)
        self.assertIn('href="/?month=2027-01"', html)
        self.assertIn('aria-label="カレンダーの月移動"', html)
        self.assertIn('2026年12月', html)

    def test_transaction_dialog_has_all_fields_and_visible_footer_structure(self):
        html = app.index()
        self.assertIn('id="transaction-dialog"', html)
        self.assertIn('class="dialog-actions transaction-dialog-actions"', html)
        self.assertIn('キャンセル', html)
        self.assertIn('保存する', html)
        self.assertIn('transaction-kind-field', html)
        self.assertIn('transaction-description-field', html)
        self.assertIn('value="食費"', html)
        self.assertIn('value="現金"', html)
        self.assertIn('value="給料"', html)
        self.assertIn('value="その他"', html)
        with self.db() as conn:
            conn.execute("INSERT INTO custom_categories(name,kind) VALUES('推し活','expense')")
            conn.execute("INSERT INTO custom_payment_methods(name) VALUES('交通系IC')")
        html = app.index()
        self.assertIn('value="推し活"', html)
        self.assertIn('value="交通系IC"', html)

    def test_branding_has_yen_mark_and_plain_household_budget_name(self):
        for template in ['index.html', 'manage.html', 'reports.html', 'transactions.html']:
            source = (ROOT / 'templates' / template).read_text(encoding='utf-8')
            self.assertIn('<span class="brand-mark" aria-hidden="true">￥</span>', source)
            self.assertIn('<span class="brand-name">家計簿</span>', source)
            self.assertIn('<strong>家計簿</strong>', source)
            self.assertNotIn('マネーノート', source)
            self.assertNotIn('PERSONAL FINANCE', source)
            self.assertNotIn('mobile-brand-caption', source)

    def test_unwanted_theme_selector_and_duplicate_topbar_are_removed(self):
        app_js = (ROOT / 'static' / 'app.js').read_text(encoding='utf-8')
        self.assertNotIn('kakeibo.backgroundTheme.v1', app_js)
        self.assertNotIn('kakeibo.backgroundTheme.v1', app_js)
        self.assertIn('kakeibo.homeLayout.v1', app_js)
        for template in ['index.html', 'manage.html', 'reports.html', 'transactions.html']:
            source = (ROOT / 'templates' / template).read_text(encoding='utf-8')
            self.assertNotIn('id="theme-select"', source)
            self.assertNotIn('class="sidebar-theme"', source)
            self.assertNotIn('class="content-topbar"', source)
            self.assertIn("filename='app.js'", source)

    def test_amount_input_has_no_number_spinner_and_uses_numeric_keypad(self):
        # Render a fresh dashboard so this test is standalone.
        app.request.args = MultiDict({'month': '2026-12'})
        html = app.index()
        self.assertIn('id="entry-amount"', html)
        self.assertIn('type="text"', html[html.index('id="entry-amount"'):html.index('id="entry-amount"') + 260])
        self.assertIn('inputmode="numeric"', html)
        self.assertIn('pattern="[0-9]*"', html)

    def test_month_arrows_use_in_place_navigation(self):
        app.request.args = MultiDict({'month': '2026-12'})
        html = app.index()
        self.assertGreaterEqual(html.count('data-smooth-month'), 4)
        app_js = (ROOT / 'static' / 'app.js').read_text(encoding='utf-8')
        self.assertIn('fetch(requestedUrl.href', app_js)
        self.assertIn('history.pushState', app_js)
        self.assertIn('window.scrollTo(0, previousScrollY)', app_js)

    def test_all_jinja_templates_compile(self):
        for template in ['index.html', 'transactions.html', 'manage.html', 'reports.html', 'error.html']:
            self.env.get_template(template)

    def test_dashboard_templates_render_all_primary_pages(self):
        app.request.args = MultiDict({'month': '2026-12'})
        self.assertIn('ホーム', app.index())
        self.assertIn('取引履歴', app.transactions_page())
        self.assertIn('支払・予算管理', app.manage_page())
        app.request.args = MultiDict({'year': '2026'})
        self.assertIn('年間レポート', app.reports_page())

    def test_invalid_transaction_is_rejected_without_database_change(self):
        with self.db() as conn:
            before = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        app.request.form = MultiDict({
            'kind': 'expense', 'amount': '0', 'category': '食費',
            'transaction_date': '2026-12-11', 'payment_method': '現金',
            'description': 'invalid must not save', 'transaction_id': '',
        })
        result = app.save_transaction()
        self.assertEqual(result[0], 'redirect')
        with self.db() as conn:
            after = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        self.assertEqual(before, after)

    def test_transaction_history_supports_category_payment_date_and_amount_filters(self):
        with self.db() as conn:
            conn.execute("INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES('expense',1500,'食費','スーパー','2026-12-03','クレジットカード')")
            conn.execute("INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES('expense',2500,'趣味・娯楽','映画','2026-12-12','現金')")
            conn.execute("INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES('income',200000,'給料','給与','2026-12-01','銀行振込')")
        app.request.args = MultiDict({
            'month': '2026-12', 'category': '趣味・娯楽', 'payment_method': '現金',
            'date_from': '2026-12-10', 'date_to': '2026-12-20',
            'min_amount': '2000', 'max_amount': '3000'
        })
        html = app.transactions_page()
        self.assertIn('映画', html)
        self.assertNotIn('スーパー', html)
        self.assertEqual(self.last_context['totals']['count'], 1)
        self.assertEqual(self.last_context['totals']['expense'], 2500)
        self.assertTrue(self.last_context['filters_active'])

    def test_invalid_filter_ranges_are_ignored_safely(self):
        filters = app.normalize_transaction_filters(MultiDict({
            'date_from': '2026-12-20', 'date_to': '2026-12-01',
            'min_amount': '9000', 'max_amount': '1000', 'kind': 'unknown'
        }))
        self.assertEqual(filters['date_from'], '')
        self.assertEqual(filters['date_to'], '')
        self.assertEqual(filters['min_amount'], '')
        self.assertEqual(filters['max_amount'], '')
        self.assertEqual(filters['kind'], '')

    def test_home_budget_insights_include_unpaid_plans_and_daily_guide(self):
        today = app.date.today()
        month = today.strftime('%Y-%m')
        due_day = min(today.day + 2, app.calendar.monthrange(today.year, today.month)[1])
        due_date = f"{month}-{due_day:02d}"
        with self.db() as conn:
            conn.execute("INSERT INTO budgets(month,category,amount) VALUES(?,?,?)", (month, '月全体', 100000))
            conn.execute("INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES('expense',10000,'食費','test','%s','現金')" % today.isoformat())
            conn.execute("INSERT INTO reminders(title,amount,due_date,payment_method,category,note,recurrence) VALUES(?,?,?,?,?,?,?)", ('未払い確認', 5000, due_date, '現金', '食費', '', 'none'))
        app.request.args = MultiDict({'month': month})
        app.index()
        context = self.last_context
        self.assertEqual(context['unpaid_budget_total'], 5000)
        self.assertEqual(context['expected_budget_remaining'], 85000)
        self.assertEqual(context['budget_remaining'], 90000)
        self.assertIsNotNone(context['daily_spending_guide'])
        self.assertIsNotNone(context['projected_spending'])

    def test_reminder_can_be_edited_without_losing_payment_history(self):
        with self.db() as conn:
            conn.execute("INSERT INTO reminders(title,amount,due_date,payment_method,category,note,recurrence) VALUES(?,?,?,?,?,?,?)", ('旧予定', 1000, '2026-12-18', '現金', '食費', '', 'none'))
            item_id = conn.execute('SELECT last_insert_rowid()').fetchone()[0]
        app.request.form = MultiDict({
            'reminder_id': str(item_id), 'title': '更新予定', 'amount': '1600',
            'due_date': '2026-12-18', 'payment_method': '現金', 'category': '日用品',
            'note': '修正', 'recurrence': 'monthly'
        })
        app.save_reminder()
        with self.db() as conn:
            row = conn.execute('SELECT * FROM reminders WHERE id=?', (item_id,)).fetchone()
        self.assertEqual((row['title'], row['amount'], row['category'], row['recurrence']), ('更新予定', 1600, '日用品', 'monthly'))

    def test_reminder_schedule_fields_are_locked_after_payment_history_exists(self):
        with self.db() as conn:
            conn.execute("INSERT INTO reminders(title,amount,due_date,payment_method,category,note,recurrence) VALUES(?,?,?,?,?,?,?)", ('履歴あり', 1000, '2026-12-18', '現金', '食費', '', 'monthly'))
            item_id = conn.execute('SELECT last_insert_rowid()').fetchone()[0]
            conn.execute("INSERT INTO reminder_payments(reminder_id,due_date,is_paid) VALUES(?,?,1)", (item_id, '2026-12-18'))
        app.request.form = MultiDict({
            'reminder_id': str(item_id), 'title': '変更しない', 'amount': '1000',
            'due_date': '2026-12-20', 'payment_method': '現金', 'category': '食費',
            'note': '', 'recurrence': 'none', 'return_month': '2026-12'
        })
        app.save_reminder()
        with self.db() as conn:
            row = conn.execute('SELECT due_date,recurrence FROM reminders WHERE id=?', (item_id,)).fetchone()
        self.assertEqual((row['due_date'], row['recurrence']), ('2026-12-18', 'monthly'))

    def test_budget_save_updates_existing_month_category(self):
        with self.db() as conn:
            conn.execute("INSERT INTO budgets(month,category,amount) VALUES('2026-12','食費',20000)")
        app.request.form = MultiDict({'month': '2026-12', 'category': '食費', 'amount': '30000'})
        app.save_budget()
        with self.db() as conn:
            rows = conn.execute("SELECT amount FROM budgets WHERE month='2026-12' AND category='食費'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['amount'], 30000)

    def test_filtered_csv_exports_only_matching_records(self):
        with self.db() as conn:
            conn.execute("INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES('expense',1500,'食費','スーパー','2026-12-03','現金')")
            conn.execute("INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES('expense',4500,'趣味・娯楽','ライブ','2026-12-12','クレジットカード')")
        app.request.args = MultiDict({'month': '2026-12', 'category': '趣味・娯楽', 'payment_method': 'クレジットカード'})
        result = app.export_csv()
        csv_content = result[1].getvalue().decode('utf-8-sig')
        self.assertIn('ライブ', csv_content)
        self.assertNotIn('スーパー', csv_content)
        self.assertIn('検索結果', result[2]['download_name'])

    def test_savings_goal_can_be_edited(self):
        with self.db() as conn:
            conn.execute("INSERT INTO savings_goals(title,target_amount,current_amount,target_date,memo) VALUES(?,?,?,?,?)", ('旧目標', 50000, 10000, '', ''))
            item_id = conn.execute('SELECT last_insert_rowid()').fetchone()[0]
        app.request.form = MultiDict({
            'goal_id': str(item_id), 'title': '新しい目標', 'target_amount': '80000',
            'current_amount': '15000', 'target_date': '2027-06-30', 'memo': '更新'
        })
        app.save_savings()
        with self.db() as conn:
            row = conn.execute('SELECT * FROM savings_goals WHERE id=?', (item_id,)).fetchone()
        self.assertEqual((row['title'], row['target_amount'], row['current_amount']), ('新しい目標', 80000, 15000))

    def test_transaction_save_can_return_to_selected_calendar_day(self):
        app.request.form = MultiDict({
            'kind': 'expense', 'amount': '1200', 'category': '食費',
            'transaction_date': '2026-12-12', 'payment_method': '現金',
            'description': 'カレンダーから登録', 'transaction_id': '',
            'return_to': 'home', 'return_day': '2026-12-12'
        })
        result = app.save_transaction()
        self.assertEqual(result[0], 'redirect')
        self.assertIn('day=2026-12-12', result[1])

    def test_transaction_form_remembers_defaults_and_favorites(self):
        html = app.index()
        self.assertIn('kakeibo.transactionDefaults.v1', html)
        self.assertIn('kakeibo.favoriteCategories.v1', html)
        self.assertIn('toggle-favorite-category', html)
        self.assertIn('id="entry-amount"', html)
        self.assertIn('requestAnimationFrame', html)

    def test_reminder_payment_creates_and_reverses_linked_expense_once(self):
        with self.db() as conn:
            conn.execute(
                "INSERT INTO reminders(title,amount,due_date,payment_method,category,note,recurrence) VALUES(?,?,?,?,?,?,?)",
                ('TEST電気料金', 2460, '2026-12-15', '現金', '水道光熱費', 'integration', 'none'),
            )
            reminder_id = conn.execute('SELECT last_insert_rowid()').fetchone()[0]
        app.request.form = MultiDict({'due_date': '2026-12-15', 'month': '2026-12'})
        app.toggle_reminder(reminder_id)
        with self.db() as conn:
            linked = conn.execute(
                "SELECT COUNT(*) FROM transactions WHERE source_reminder_id=? AND source_due_date=?",
                (reminder_id, '2026-12-15'),
            ).fetchone()[0]
            paid = conn.execute(
                "SELECT is_paid FROM reminder_payments WHERE reminder_id=? AND due_date=?",
                (reminder_id, '2026-12-15'),
            ).fetchone()[0]
        self.assertEqual((linked, paid), (1, 1))
        # 重複で支払済み操作しても同じ取引が増えないことを確認。
        app.toggle_reminder(reminder_id)
        app.toggle_reminder(reminder_id)
        with self.db() as conn:
            linked = conn.execute(
                "SELECT COUNT(*) FROM transactions WHERE source_reminder_id=? AND source_due_date=?",
                (reminder_id, '2026-12-15'),
            ).fetchone()[0]
            paid = conn.execute(
                "SELECT is_paid FROM reminder_payments WHERE reminder_id=? AND due_date=?",
                (reminder_id, '2026-12-15'),
            ).fetchone()[0]
        self.assertEqual((linked, paid), (1, 1))
        app.toggle_reminder(reminder_id)
        with self.db() as conn:
            linked = conn.execute(
                "SELECT COUNT(*) FROM transactions WHERE source_reminder_id=? AND source_due_date=?",
                (reminder_id, '2026-12-15'),
            ).fetchone()[0]
            paid = conn.execute(
                "SELECT is_paid FROM reminder_payments WHERE reminder_id=? AND due_date=?",
                (reminder_id, '2026-12-15'),
            ).fetchone()[0]
        self.assertEqual((linked, paid), (0, 0))

    def test_custom_category_and_previous_month_budget_copy(self):
        app.request.form = MultiDict({'name': 'ライブ・イベント', 'kind': 'expense', 'month': '2026-12'})
        app.add_custom_category()
        with self.db() as conn:
            self.assertIn('ライブ・イベント', app.get_expense_categories(conn))
            conn.execute("INSERT INTO budgets(month,category,amount) VALUES('2026-11','食費',28000)")
            conn.execute("INSERT INTO budgets(month,category,amount) VALUES('2026-11','月全体',90000)")
        app.request.form = MultiDict({'month': '2026-12'})
        app.copy_previous_budget()
        with self.db() as conn:
            copied = conn.execute(
                "SELECT category,amount FROM budgets WHERE month='2026-12' ORDER BY category"
            ).fetchall()
        self.assertEqual({row['category']: row['amount'] for row in copied}, {'月全体': 90000, '食費': 28000})

    def test_backup_export_and_restore_round_trip(self):
        import io, json
        from datetime import date
        with self.db() as conn:
            conn.execute(
                "INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES('expense',987,'日用品','backup round trip','2026-12-11','現金')"
            )
        export_result = app.export_backup()
        payload = json.loads(export_result[1].getvalue().decode('utf-8'))
        self.assertEqual(payload['app'], 'local-household-finance')
        self.assertTrue(payload['tables']['transactions'])
        backup_bytes = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        upload = type('Upload', (), {
            'filename': 'kakeibo_backup.json',
            'read': lambda self, size=-1: backup_bytes if size < 0 else backup_bytes[:size],
        })()
        app.request.files = {'backup_file': upload}
        app.request.form = MultiDict({'month': '2026-12'})
        app.restore_backup()
        with self.db() as conn:
            row = conn.execute(
                "SELECT amount FROM transactions WHERE description='backup round trip'"
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row['amount'], 987)
        self.assertTrue(list(self.work.glob('kakeibo_before_restore_*.db')))

    # -----------------------
    # System / asset checks
    # -----------------------
    def test_css_contains_responsive_sidebar_donut_and_dialog_layout(self):
        css = (ROOT / 'static' / 'style.css').read_text(encoding='utf-8')
        self.assertIn('.category-donut', css)
        self.assertIn('.category-item', css)
        self.assertIn('.calendar-month-nav', css)
        self.assertIn('#transaction-form', css)
        self.assertIn('grid-template-columns: repeat(2, minmax(0, 1fr))', css)
        self.assertIn('@media (max-width: 760px)', css)
        self.assertIn('body.sidebar-open .sidebar', css)
        self.assertIn('font-size: 15px', css)
        self.assertIn('.brand-mark', css)
        self.assertIn('--navy: #244665', css)
        self.assertNotIn('body[data-theme=', css)

    def test_stylesheet_cache_version_updated_on_pages(self):
        for name in ['index.html', 'manage.html', 'reports.html', 'transactions.html']:
            source = (ROOT / 'templates' / name).read_text(encoding='utf-8')
            self.assertIn('20261214-v14-python-hosted', source)

    def test_aurora_background_has_reduced_motion_support(self):
        css = (ROOT / 'static' / 'style.css').read_text(encoding='utf-8')
        self.assertIn('Ver.12: Aurora motion background', css)
        self.assertIn('@keyframes aurora-drift', css)
        self.assertIn('body::before', css)
        self.assertIn('@media (prefers-reduced-motion: reduce)', css)

    def test_home_layout_places_budget_and_quick_entry_after_calendar_and_category(self):
        source = (ROOT / 'templates' / 'index.html').read_text(encoding='utf-8')
        calendar_start = source.index('<!-- カレンダーとカテゴリー別支出を横並び -->')
        budget_start = source.index('<!-- 予算の残額とクイック登録 -->')
        upcoming_start = source.index('<!-- 支払予定と最近の取引 -->')
        self.assertLess(calendar_start, budget_start)
        self.assertLess(budget_start, upcoming_start)
        self.assertIn('今月あといくら使える？', source)
        budget_start = source.index('data-home-widget=\"budget\"')
        quick_start = source.index('data-home-widget=\"quick\"', budget_start)
        budget_panel = source[budget_start:quick_start]
        self.assertNotIn('budget-insights-grid', budget_panel)
        self.assertNotIn('budget-alert', budget_panel)
        self.assertNotIn('予定差引後の残額', budget_panel)
        self.assertIn('予算消化率', budget_panel)
        self.assertIn('よく使う支出をすばやく登録', source)

    def test_financial_positive_amounts_use_clear_green(self):
        css = (ROOT / 'static' / 'style.css').read_text(encoding='utf-8')
        self.assertIn('--green: #168b5d', css)
        self.assertIn('.budget-overview-amount.positive', css)
        self.assertIn('.balance-card strong.positive', css)

    def test_balance_amount_changes_color_based_on_sign(self):
        source = (ROOT / 'templates' / 'index.html').read_text(encoding='utf-8')
        self.assertIn("'positive' if totals.balance >= 0 else 'expense-text'", source)


    def test_home_customization_controls_cover_all_dashboard_widgets(self):
        source = (ROOT / 'templates' / 'index.html').read_text(encoding='utf-8')
        expected = ['summary', 'calendar', 'category', 'budget', 'quick', 'upcoming', 'recent', 'comparison']
        for key in expected:
            self.assertIn(f'data-widget-toggle="{key}"', source)
            self.assertIn(f'data-home-widget="{key}"', source)
        self.assertIn('id="toggle-home-customizer"', source)
        self.assertIn('id="reset-home-layout"', source)
        self.assertIn('aria-controls="home-customizer"', source)

    def test_home_customization_persists_and_reapplies_after_month_navigation(self):
        source = (ROOT / 'static' / 'app.js').read_text(encoding='utf-8')
        self.assertIn('kakeibo.homeLayout.v1', source)
        self.assertIn('window.localStorage.setItem', source)
        self.assertIn('window.localStorage.getItem', source)
        self.assertIn('applyHomeLayout();', source)
        self.assertIn('reset-home-layout', source)

    def test_stronger_palette_and_customizer_responsive_styles_exist(self):
        css = (ROOT / 'static' / 'style.css').read_text(encoding='utf-8')
        self.assertIn('--blue: #245fdb', css)
        self.assertIn('--green: #12804f', css)
        self.assertIn('background: #173f70', css)
        self.assertIn('.home-customizer-options', css)
        self.assertIn('.dashboard-grid.has-one-widget', css)
        self.assertIn('[hidden] { display: none !important; }', css)


    def test_sidebar_budget_remaining_uses_month_wide_budget(self):
        current_month = app.date.today().strftime('%Y-%m')
        with self.db() as conn:
            conn.execute(
                "INSERT INTO budgets(month,category,amount) VALUES(?,?,?)",
                (current_month, '月全体', 100000),
            )
            conn.executemany(
                "INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES('expense',?,?,?,?,?)",
                [
                    (12500, '食費', 'sidebar food', f'{current_month}-02', '現金'),
                    (7500, '交通費', 'sidebar transport', f'{current_month}-03', '現金'),
                ],
            )
        with self.db() as conn:
            self.assertEqual(app.get_budget_remaining(conn, current_month), 80000)

    def test_sidebar_budget_remaining_falls_back_to_category_budgets(self):
        current_month = app.date.today().strftime('%Y-%m')
        with self.db() as conn:
            conn.executemany(
                "INSERT INTO budgets(month,category,amount) VALUES(?,?,?)",
                [
                    (current_month, '食費', 30000),
                    (current_month, '日用品', 10000),
                ],
            )
            conn.executemany(
                "INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES('expense',?,?,?,?,?)",
                [
                    (5000, '食費', 'food in budget', f'{current_month}-02', '現金'),
                    (2000, '日用品', 'daily in budget', f'{current_month}-03', '現金'),
                    (9000, '趣味・娯楽', 'not budgeted', f'{current_month}-04', '現金'),
                ],
            )
            self.assertEqual(app.get_budget_remaining(conn, current_month), 33000)

    def test_sidebar_amount_is_visible_on_all_main_pages_and_refers_to_current_month(self):
        current_month = app.date.today().strftime('%Y-%m')
        current_year = app.date.today().year
        past_month = app.previous_month(current_month)
        with self.db() as conn:
            conn.execute(
                "INSERT INTO budgets(month,category,amount) VALUES(?,?,?)",
                (current_month, '月全体', 90000),
            )
            conn.execute(
                "INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES('expense',15000,'食費','sidebar amount test',?,'現金')",
                (f'{current_month}-04',),
            )
            conn.execute(
                "INSERT INTO budgets(month,category,amount) VALUES(?,?,?)",
                (past_month, '月全体', 200000),
            )
        app.request.args = MultiDict({'month': past_month})
        home_html = app.index()
        self.assertEqual(self.last_context['sidebar_budget_remaining'], 75000)
        self.assertIn('¥75,000', home_html)

        app.request.args = MultiDict({'month': current_month})
        transactions_html = app.transactions_page()
        self.assertEqual(self.last_context['sidebar_budget_remaining'], 75000)
        self.assertIn('¥75,000', transactions_html)

        manage_html = app.manage_page()
        self.assertEqual(self.last_context['sidebar_budget_remaining'], 75000)
        self.assertIn('¥75,000', manage_html)

        app.request.args = MultiDict({'year': str(current_year)})
        reports_html = app.reports_page()
        self.assertEqual(self.last_context['sidebar_budget_remaining'], 75000)
        self.assertIn('¥75,000', reports_html)

    def test_sidebar_budget_card_explains_over_budget_and_usage(self):
        current_month = app.date.today().strftime('%Y-%m')
        with self.db() as conn:
            conn.execute(
                "INSERT INTO budgets(month,category,amount) VALUES(?,?,?)",
                (current_month, '月全体', 10000),
            )
            conn.execute(
                "INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES('expense',12500,'食費','over budget','2026-12-05','現金')"
            )
            summary = app.get_budget_summary(conn, current_month)
        self.assertEqual(summary['total'], 10000)
        self.assertEqual(summary['used'], 12500)
        self.assertEqual(summary['remaining'], -2500)
        self.assertEqual(summary['percent'], 125.0)
        self.assertEqual(summary['progress'], 100)
        app.request.args = MultiDict({'month': current_month})
        html = app.index()
        self.assertIn('今月の予算', html)
        self.assertIn('予算を超過しています', html)
        self.assertIn('¥2,500 超過', html)
        self.assertIn('使用 12,500円', html)
        self.assertIn('予算 10,000円', html)
        self.assertIn('sidebar-budget-card is-over', html)

    def test_sidebar_budget_card_explains_remaining_amount_and_progress(self):
        current_month = app.date.today().strftime('%Y-%m')
        with self.db() as conn:
            conn.execute(
                "INSERT INTO budgets(month,category,amount) VALUES(?,?,?)",
                (current_month, '月全体', 100000),
            )
            conn.execute(
                "INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES('expense',25000,'食費','budget use','2026-12-05','現金')"
            )
            summary = app.get_budget_summary(conn, current_month)
        self.assertEqual(summary['remaining'], 75000)
        self.assertEqual(summary['progress'], 25.0)
        app.request.args = MultiDict({'month': current_month})
        html = app.index()
        self.assertIn('あと使える金額', html)
        self.assertIn('¥75,000', html)
        self.assertIn('使用 25,000円', html)
        self.assertIn('予算 100,000円', html)
        self.assertIn('width: 25.0%', html)

    def test_sidebar_budget_card_shows_setup_link_when_no_budget(self):
        html = app.index()
        self.assertIn('予算が未設定です', html)
        self.assertIn('予算を設定する', html)

    def test_sidebar_budget_card_styles_have_clear_hierarchy(self):
        css = (ROOT / 'static' / 'style.css').read_text(encoding='utf-8')
        self.assertIn('.sidebar-budget-card', css)
        self.assertIn('.sidebar-budget-label', css)
        self.assertIn('.sidebar-budget-value', css)
        self.assertIn('.sidebar-budget-meta', css)
        self.assertIn('.sidebar-budget-track', css)
        self.assertIn('.sidebar-budget-card.is-over', css)
        for template in ['index.html', 'manage.html', 'reports.html', 'transactions.html']:
            source = (ROOT / 'templates' / template).read_text(encoding='utf-8')
            self.assertIn('class="sidebar-budget-card', source)
            self.assertIn('今月の予算', source)
            self.assertIn('sidebar_budget_summary.used', source)
            self.assertIn('sidebar_budget_summary.total', source)

    def test_donut_palette_uses_clear_distinguishable_colors(self):
        source = (ROOT / 'kakeibo.py').read_text(encoding='utf-8')
        self.assertIn('"#2563EB", "#16A34A", "#EA580C", "#DC2626"', source)



    def test_dynamic_lists_use_bounded_inner_scroll_regions(self):
        css = (ROOT / 'static' / 'style.css').read_text(encoding='utf-8')
        required_regions = [
            '.category-list', '.recent-list-scroll', '.table-wrap',
            '.management-list', '.custom-item-list', '.annual-category-list',
            '.day-transaction-scroll', '.quick-category-list',
        ]
        for selector in required_regions:
            self.assertIn(selector, css)
        self.assertIn('max-height: min(40vh, 280px)', css)
        self.assertIn('max-height: min(62vh, 520px)', css)
        self.assertIn('overflow-y: auto', css)
        self.assertIn('overscroll-behavior: contain', css)
        self.assertIn('scrollbar-gutter: stable', css)

    def test_home_recent_transactions_are_inside_scroll_container(self):
        source = (ROOT / 'templates' / 'index.html').read_text(encoding='utf-8')
        self.assertIn('class="recent-list-scroll"', source)
        self.assertIn('aria-label="最近の取引一覧"', source)
        self.assertIn('class="day-transaction-scroll"', source)

    def test_large_category_and_transaction_counts_render_without_dropping_data(self):
        with self.db() as conn:
            conn.execute("DELETE FROM transactions WHERE substr(transaction_date,1,7)='2026-12'")
            rows = []
            for i in range(1, 21):
                rows.append((
                    'expense', i * 100, f'テストカテゴリー{i:02d}',
                    f'テスト取引{i:02d}', f'2026-12-{(i % 28) + 1:02d}', '現金'
                ))
            conn.executemany(
                'INSERT INTO transactions(kind,amount,category,description,transaction_date,payment_method) VALUES(?,?,?,?,?,?)',
                rows,
            )
        app.request.args = MultiDict({'month': '2026-12'})
        html = app.index()
        self.assertIn('class="category-list"', html)
        self.assertIn('テストカテゴリー20', html)
        self.assertIn('テスト取引20', html)
        self.assertIn('class="recent-list-scroll"', html)
        self.assertEqual(len(self.last_context['category_chart']), 20)
        # The home recent-feed query intentionally remains bounded for quick scanning.
        self.assertLessEqual(len(self.last_context['recent_transactions']), 6)

    def test_transaction_history_table_remains_in_bounded_scroll_wrapper(self):
        app.request.args = MultiDict({'month': '2026-12'})
        html = app.transactions_page()
        self.assertIn('class="table-wrap"', html)
        css = (ROOT / 'static' / 'style.css').read_text(encoding='utf-8')
        self.assertIn('.table-wrap thead th', css)
        self.assertIn('position: sticky', css)
        self.assertIn('max-height: min(56vh, 420px)', css)

    def test_management_and_custom_lists_are_scroll_contained(self):
        app.request.args = MultiDict({'month': '2026-12'})
        html = app.manage_page()
        self.assertIn('class="management-list"', html)
        self.assertIn('class="custom-item-list"', html)
        css = (ROOT / 'static' / 'style.css').read_text(encoding='utf-8')
        self.assertIn('max-height: min(48vh, 360px)', css)
        self.assertIn('max-height: min(34vh, 230px)', css)


if __name__ == '__main__':
    unittest.main(verbosity=2)
