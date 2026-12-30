"""Pilot oldidan tuzatilgan muhim xatolar uchun testlar:

* kirish: Esc administrator bermaydi, PIN (xesh), bloklash;
* pul: bazada butun tiyin, Decimal hisob;
* qaytarish: eski chek o'zgarmaydi, pul joriy smenadan chiqadi;
* qarz to'lovi: smenaning kutilgan naqdiga kiradi;
* chek smenaga bog'langan; audit jurnali;
* v1 -> v2 migratsiyasi eski ma'lumotni buzmaydi.
"""

import json
import sqlite3
from datetime import datetime, timedelta

import pytest

from app.database.database import DATABASE_PATH, engine
from app.database.migrations import prepare_database
from app.models.user import ROLE_ADMIN, ROLE_CASHIER
from app.services.audit_service import AuditService
from app.services.customer_service import CustomerService
from app.services.product_service import ProductService
from app.services.refund_service import RefundService
from app.services.sale_service import SaleService
from app.services.shift_service import ShiftService
from app.services import user_service as user_service_module
from app.services.user_service import (
    AUTH_LOCKED,
    AUTH_NEEDS_SETUP,
    AUTH_NO_PIN,
    AUTH_OK,
    AUTH_WRONG_PIN,
    UserService,
)
from app.state.session import get_current_user, set_current_user
from app.version import SCHEMA_VERSION


@pytest.fixture(autouse=True)
def fresh_db():
    prepare_database()
    set_current_user(None)
    user_service_module._failed_attempts.clear()
    yield
    set_current_user(None)


def make_product(name, price=1000, qty=10, unit="dona"):
    return ProductService.create_product({
        "barcode": "", "name": name, "category": "X", "buy_price": 1,
        "sell_price": price, "unit": unit, "quantity": qty,
        "min_quantity": 1, "description": "", "price_tiers": [],
    })


def cart_of(*lines):
    return {
        product.id: {"product": product, "quantity": quantity}
        for product, quantity in lines
    }


def make_customer(name="Ali", debt=0):
    return CustomerService.create_customer({
        "name": name, "phone": "", "address": "", "description": "",
        "debt_amount": debt, "debt_date": None,
    })


def raw(sql, *params):
    engine.dispose()
    connection = sqlite3.connect(str(DATABASE_PATH))
    try:
        return connection.execute(sql, params).fetchall()
    finally:
        connection.close()


def audit_actions():
    return [entry.action for entry in AuditService.get_entries()]


# ---------------------------------------------------------------- kirish


def test_pin_is_stored_hashed_never_plain():
    user = UserService.create_user(
        {"full_name": "Admin", "role": ROLE_ADMIN, "pin": "4821"}
    )

    stored = raw("SELECT pin_hash FROM users WHERE id = ?", user.id)[0][0]
    assert "4821" not in stored
    assert stored.startswith("pbkdf2_sha256$")


def test_new_user_requires_valid_pin():
    for bad_pin in (None, "", "12", "abcd", "123456789"):
        with pytest.raises(ValueError):
            UserService.create_user(
                {"full_name": "Kassir", "role": ROLE_CASHIER, "pin": bad_pin}
            )


def test_authenticate_ok_wrong_and_lockout():
    user = UserService.create_user(
        {"full_name": "Kassir", "role": ROLE_CASHIER, "pin": "1111"}
    )

    assert UserService.authenticate(user.id, "1111")[0] == AUTH_OK

    for _ in range(UserService_max() - 1):
        assert UserService.authenticate(user.id, "0000")[0] == AUTH_WRONG_PIN

    result, _, seconds = UserService.authenticate(user.id, "0000")
    assert result == AUTH_LOCKED and seconds > 0
    # Bloklangan paytda to'g'ri PIN ham o'tmaydi.
    assert UserService.authenticate(user.id, "1111")[0] == AUTH_LOCKED

    actions = audit_actions()
    assert "login.success" in actions
    assert "login.failed" in actions
    assert "login.locked" in actions


def UserService_max():
    return user_service_module.MAX_PIN_ATTEMPTS


def _insert_user_without_pin(name, role):
    raw_connection = sqlite3.connect(str(DATABASE_PATH))
    try:
        cursor = raw_connection.execute(
            "INSERT INTO users (full_name, role, created_at) VALUES (?, ?, ?)",
            (name, role, datetime.now().isoformat(sep=" ")),
        )
        raw_connection.commit()
        return cursor.lastrowid
    finally:
        raw_connection.close()


def test_migrated_users_without_pin_first_admin_sets_it_others_wait():
    engine.dispose()
    admin_id = _insert_user_without_pin("Eski Admin", ROLE_ADMIN)
    cashier_id = _insert_user_without_pin("Eski Kassir", ROLE_CASHIER)

    admin = UserService.get_user(admin_id)
    cashier = UserService.get_user(cashier_id)

    # Hech bir adminda PIN yo'q — admin birinchi kirishda o'zi o'rnatadi,
    # kassir esa (birovning nomidan PIN o'rnatib kirmasligi uchun) kutadi.
    assert UserService.login_state(admin) == AUTH_NEEDS_SETUP
    assert UserService.login_state(cashier) == AUTH_NO_PIN

    with pytest.raises(ValueError):
        UserService.setup_first_pin(cashier_id, "2222")

    UserService.setup_first_pin(admin_id, "9876")

    # Endi adminda PIN bor — boshqa PIN'siz admin ham o'zi o'rnata olmaydi.
    second_admin_id = _insert_user_without_pin("Ikkinchi Admin", ROLE_ADMIN)
    assert (
        UserService.login_state(UserService.get_user(second_admin_id))
        == AUTH_NO_PIN
    )
    assert UserService.authenticate(admin_id, "9876")[0] == AUTH_OK


def test_cancelled_login_never_grants_admin(qapp, monkeypatch):
    UserService.create_user(
        {"full_name": "Admin", "role": ROLE_ADMIN, "pin": "1234"}
    )
    UserService.create_user(
        {"full_name": "Kassir", "role": ROLE_CASHIER, "pin": "5678"}
    )

    from app.ui import main_window
    from app.ui.login_dialog import LoginDialog

    monkeypatch.setattr(LoginDialog, "exec", lambda self: 0)  # Esc

    window = main_window.MainWindow()
    try:
        assert window.login_cancelled is True
        assert get_current_user() is None
    finally:
        window.close()

    assert "login.cancelled" in audit_actions()


def test_cashier_login_hides_admin_pages_and_switch_cancel_keeps_cashier(
    qapp, monkeypatch
):
    UserService.create_user(
        {"full_name": "Admin", "role": ROLE_ADMIN, "pin": "1234"}
    )
    cashier = UserService.create_user(
        {"full_name": "Kassir", "role": ROLE_CASHIER, "pin": "5678"}
    )

    from app.ui import main_window
    from app.ui.login_dialog import LoginDialog

    def login_as_cashier(self):
        for row in range(self.users_list.count()):
            if self.users_list.item(row).data(0x0100).id == cashier.id:
                self.users_list.setCurrentRow(row)
        self.pin_edit.setText("5678")
        self.try_login()
        return 1 if self.get_selected_user() is not None else 0

    monkeypatch.setattr(LoginDialog, "exec", login_as_cashier)
    window = main_window.MainWindow()

    try:
        assert get_current_user().id == cashier.id
        assert "users" not in window._visible_keys
        assert "settings" not in window._visible_keys

        # Yopiq betga to'g'ridan-to'g'ri o'tib bo'lmaydi.
        before = window.workspace.currentWidget()
        window.change_page("users")
        assert window.workspace.currentWidget() is before

        # Xodim almashtirishda Esc — kassir o'zgarmaydi, admin bo'lmaydi.
        monkeypatch.setattr(LoginDialog, "exec", lambda self: 0)
        window.switch_active_user()
        assert get_current_user().id == cashier.id
        assert "users" not in window._visible_keys
    finally:
        window.close()


def test_login_dialog_wrong_pin_is_rejected(qapp):
    user = UserService.create_user(
        {"full_name": "Admin", "role": ROLE_ADMIN, "pin": "1234"}
    )

    from app.ui.login_dialog import LoginDialog

    dialog = LoginDialog([user])
    dialog.pin_edit.setText("9999")
    dialog.try_login()

    assert dialog.get_selected_user() is None
    assert "noto'g'ri" in dialog.error_label.text()

    dialog.pin_edit.setText("1234")
    dialog.try_login()
    assert dialog.get_selected_user().id == user.id


# ------------------------------------------------------------------ pul


def test_money_is_stored_as_integer_tiyin():
    ShiftService.open_shift("Kassir", 0)
    rice = make_product("Guruch", 21000.5, qty=10, unit="kg")

    sale = SaleService.create_sale(
        cart_of((rice, 0.333)), "cash", 10000
    )

    # 21000,50 * 0,333 = 6993,1665 -> 6993,17
    assert sale.total_amount == 6993.17
    assert sale.change_amount == 3006.83

    stored = raw("SELECT total_amount, change_amount FROM sales")[0]
    assert stored == (699317, 300683)
    assert raw("SELECT sell_price FROM products")[0][0] == 2100050


def test_mixed_payment_must_match_exactly():
    ShiftService.open_shift("Kassir", 0)
    tea = make_product("Choy", 0.1, qty=100)

    # 0.1 * 3 float'da 0.30000000000000004 — endi bu muammo emas.
    sale = SaleService.create_sale(
        cart_of((tea, 3)), "mixed", 0.3, cash_amount=0.1, card_amount=0.2
    )
    assert sale.cash_amount == 0.1 and sale.card_amount == 0.2

    with pytest.raises(ValueError):
        SaleService.create_sale(
            cart_of((tea, 3)), "mixed", 0.3, cash_amount=0.1, card_amount=0.21
        )


# --------------------------------------------------------- smena va chek


def test_sale_requires_open_shift_and_is_bound_to_it():
    bread = make_product("Non", 4000)

    with pytest.raises(ValueError):
        SaleService.create_sale(cart_of((bread, 1)), "cash", 4000)

    shift = ShiftService.open_shift("Kassir", 0)
    sale = SaleService.create_sale(
        cart_of((bread, 1)), "cash", 4000, cashier_name="Kassir"
    )

    assert sale.shift_id == shift.id
    assert sale.cashier_name == "Kassir"

    # UI eskirgan smena raqamini yuborsa — rad.
    with pytest.raises(ValueError):
        SaleService.create_sale(
            cart_of((bread, 1)), "cash", 4000, shift_id=shift.id + 99
        )


def test_negative_or_zero_quantity_is_rejected():
    ShiftService.open_shift("Kassir", 0)
    bread = make_product("Non", 4000, qty=5)

    for quantity in (0, -2):
        with pytest.raises(ValueError):
            SaleService.create_sale(cart_of((bread, quantity)), "cash", 0)

    assert ProductService.get_product(bread.id).quantity == 5


def test_refund_is_separate_record_in_current_shift():
    bread = make_product("Non", 4000, qty=10)

    first_shift = ShiftService.open_shift("Kassir", 100000)
    sale = SaleService.create_sale(cart_of((bread, 3)), "cash", 12000)
    closed_first = ShiftService.close_shift(first_shift.id, 112000)
    assert closed_first.expected_cash_amount == 112000
    assert closed_first.cash_difference == 0

    second_shift = ShiftService.open_shift("Kassir", 50000)
    refund = RefundService.create_refund(
        sale.id,
        [{"sale_item_id": SaleService.get_sale_items(sale.id)[0].id,
          "quantity": 1}],
    )

    assert refund.shift_id == second_shift.id
    assert refund.cash_amount == 4000 and refund.card_amount == 0

    # Eski chek summasi o'zgarmagan, faqat holati.
    old_sale = SaleService.get_sale(sale.id)
    assert old_sale.total_amount == 12000
    assert old_sale.cash_amount == 12000
    assert old_sale.status == "partially_refunded"
    assert SaleService.get_refunded_amount(sale.id) == 4000

    # O'tgan smenaning Z-hisoboti o'zgarmaydi...
    first_after = next(
        s for s in ShiftService.get_all_shifts() if s.id == first_shift.id
    )
    assert first_after.total_amount == 12000

    # ...pul esa joriy smena kassasidan chiqdi.
    preview = ShiftService.get_shift_preview(second_shift)
    assert preview["refund_cash_total"] == 4000
    assert preview["expected_cash_amount"] == 46000

    closed_second = ShiftService.close_shift(second_shift.id, 46000)
    assert closed_second.cash_difference == 0
    assert closed_second.refund_total == 4000
    assert ProductService.get_product(bread.id).quantity == 8

    assert "refund.create" in audit_actions()


def test_refund_requires_open_shift():
    bread = make_product("Non", 4000)
    shift = ShiftService.open_shift("Kassir", 0)
    sale = SaleService.create_sale(cart_of((bread, 1)), "cash", 4000)
    ShiftService.close_shift(shift.id, 4000)

    item_id = SaleService.get_sale_items(sale.id)[0].id

    with pytest.raises(ValueError):
        RefundService.create_refund(
            sale.id, [{"sale_item_id": item_id, "quantity": 1}]
        )


def test_mixed_sale_refund_splits_proportionally_and_settles_exactly():
    tea = make_product("Choy", 1000, qty=10)
    shift = ShiftService.open_shift("Kassir", 0)
    sale = SaleService.create_sale(
        cart_of((tea, 3)), "mixed", 3000, cash_amount=1000, card_amount=2000
    )
    item_id = SaleService.get_sale_items(sale.id)[0].id

    parts = []
    for _ in range(3):
        refund = RefundService.create_refund(
            sale.id, [{"sale_item_id": item_id, "quantity": 1}]
        )
        parts.append((refund.cash_amount, refund.card_amount))

    assert sum(p[0] for p in parts) == pytest.approx(1000, abs=0.001)
    assert sum(p[1] for p in parts) == pytest.approx(2000, abs=0.001)
    assert SaleService.get_sale(sale.id).status == "refunded"

    closed = ShiftService.close_shift(shift.id, 0)
    assert closed.cash_total == 0 and closed.card_total == 0
    assert closed.cash_difference == 0


def test_debt_sale_refund_reduces_debt_and_pays_cash_if_already_paid():
    phone_case = make_product("G'ilof", 50000, qty=5)
    customer = make_customer()
    shift = ShiftService.open_shift("Kassir", 0)

    # 100 000 chek: 20 000 hozir naqd, 80 000 nasiya.
    sale = SaleService.create_sale(
        cart_of((phone_case, 2)), "debt", 0,
        customer_id=customer.id, debt_amount=80000,
    )
    assert CustomerService.get_customer(customer.id).debt_amount == 80000

    item_id = SaleService.get_sale_items(sale.id)[0].id
    refund = RefundService.create_refund(
        sale.id, [{"sale_item_id": item_id, "quantity": 1}]
    )
    # 50 000 qaytarish: 20% naqd (10 000), 80% qarzdan (40 000).
    assert refund.cash_amount == 10000
    assert refund.debt_amount == 40000
    assert CustomerService.get_customer(customer.id).debt_amount == 40000

    # Mijoz qolgan qarzni to'laydi, keyin ikkinchi tovarni qaytaradi —
    # qarz yo'q, demak qarz ulushi naqd qaytariladi.
    CustomerService.pay_debt(customer.id, 40000)
    second = RefundService.create_refund(
        sale.id, [{"sale_item_id": item_id, "quantity": 1}]
    )
    assert second.debt_amount == 0
    assert second.cash_amount == 50000
    assert CustomerService.get_customer(customer.id).debt_amount == 0

    # Kassa: +20 000 (chek) +40 000 (qarz to'lovi) -10 000 -50 000 = 0.
    closed = ShiftService.close_shift(shift.id, 0)
    assert closed.expected_cash_amount == 0
    assert closed.debt_payment_total == 40000


def test_debt_payment_counts_in_expected_cash_and_needs_shift():
    customer = make_customer(debt=30000)

    with pytest.raises(ValueError):
        CustomerService.pay_debt(customer.id, 10000)

    shift = ShiftService.open_shift("Kassir", 5000)
    CustomerService.pay_debt(customer.id, 10000, cashier_name="Kassir")

    preview = ShiftService.get_shift_preview(shift)
    assert preview["debt_payment_total"] == 10000
    assert preview["expected_cash_amount"] == 15000

    closed = ShiftService.close_shift(shift.id, 15000)
    assert closed.cash_difference == 0
    assert "debt.payment" in audit_actions()


def test_manual_debt_edit_is_audited():
    customer = make_customer(debt=30000)

    CustomerService.update_customer(customer.id, {
        "name": "Ali", "phone": "", "address": "", "description": "",
        "debt_amount": 0, "debt_date": None,
    })

    entry = AuditService.get_entries(action="debt.manual_change")[0]
    assert json.loads(entry.details)["debt_before"] == "30000.00"


def test_daily_report_subtracts_refunds_on_refund_day_only():
    bread = make_product("Non", 4000, qty=10)
    ShiftService.open_shift("Kassir", 0)
    sale = SaleService.create_sale(cart_of((bread, 2)), "cash", 8000)
    item_id = SaleService.get_sale_items(sale.id)[0].id
    RefundService.create_refund(
        sale.id, [{"sale_item_id": item_id, "quantity": 1}]
    )

    summary = SaleService.get_summary_by_date(datetime.now().date())
    assert summary["sales_total"] == 8000
    assert summary["refund_total"] == 4000
    assert summary["total_amount"] == 4000
    assert summary["cash_total"] == 4000


# ------------------------------------------------------------- migratsiya


def _ts(dt):
    return dt.isoformat(sep=" ")


def test_v1_database_migrates_money_shifts_and_legacy_refunds():
    """Eski (v1) baza: pul so'mda, chekda shift_id yo'q, eski qaytarish
    chek summasidan ayirilgan, ochiq smenada qarz to'lovi bor."""

    engine.dispose()
    now = datetime.now()
    connection = sqlite3.connect(str(DATABASE_PATH))
    # v2 da qo'shilgan narsalarni olib tashlab, v1 sxemasini yasaymiz.
    connection.executescript("""
        DROP INDEX ix_sales_shift_id;
        DROP INDEX ix_refunds_shift_id;
        DROP TABLE audit_log;
    """)
    for table, columns in {
        "sales": ["shift_id", "cashier_name", "cashier_user_id"],
        "refunds": ["shift_id", "cash_amount", "card_amount",
                    "debt_amount", "legacy_netted"],
        "shifts": ["refund_count", "refund_total", "refund_cash_total",
                   "refund_card_total", "debt_payment_total"],
        "users": ["pin_hash"],
    }.items():
        for column in columns:
            connection.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    connection.executescript(f"""
        INSERT INTO shifts (id, opened_at, closed_at, cashier_name,
            opening_cash_amount, closing_cash_amount, expected_cash_amount,
            cash_difference, sales_count, total_amount, cash_total,
            card_total, status)
        VALUES
          (1, '{_ts(now - timedelta(days=1, hours=8))}',
              '{_ts(now - timedelta(days=1))}', 'Kassir',
              1000, 9000, 9000, 0, 1, 8000, 8000, 0, 'closed'),
          (2, '{_ts(now - timedelta(hours=2))}', NULL, 'Kassir',
              500, NULL, NULL, NULL, 0, 0, 0, 0, 'open');

        INSERT INTO sales (id, created_at, total_amount, payment_method,
            paid_amount, change_amount, cash_amount, card_amount, status)
        VALUES
          (1, '{_ts(now - timedelta(days=1, hours=4))}', 4000.5, 'cash',
              4000.5, 0, 4000.5, 0, 'partially_refunded'),
          (2, '{_ts(now - timedelta(hours=1))}', 3000, 'card',
              3000, 0, 0, 3000, 'completed');

        INSERT INTO refunds (id, sale_id, cashier_name, total_amount,
            created_at)
        VALUES (1, 1, 'Kassir', 4000, '{_ts(now - timedelta(days=1, hours=2))}');

        INSERT INTO customers (id, name, debt_amount) VALUES (1, 'Ali', 7000);
        INSERT INTO debt_payments (customer_id, customer_name, amount, type,
            created_at)
        VALUES (1, 'Ali', 2000, 'payment', '{_ts(now - timedelta(minutes=30))}');

        PRAGMA user_version = 1;
    """)
    connection.commit()
    connection.close()

    prepare_database()

    assert raw("PRAGMA user_version")[0][0] == SCHEMA_VERSION
    assert raw("SELECT total_amount, shift_id FROM sales ORDER BY id") == [
        (400050.0, 1), (300000.0, 2)
    ]
    assert raw("SELECT legacy_netted FROM refunds") == [(1,)]
    assert raw("SELECT shift_id FROM debt_payments") == [(2,)]
    assert CustomerService.get_customer(1).debt_amount == 7000

    # Yopiq smena Z-hisoboti o'sha-o'sha.
    closed = next(s for s in ShiftService.get_all_shifts() if s.id == 1)
    assert closed.total_amount == 8000 and closed.cash_difference == 0

    # Ochiq smena: 500 boshlang'ich + 0 naqd savdo + 2000 qarz to'lovi.
    open_shift = ShiftService.get_open_shift()
    closed_now = ShiftService.close_shift(open_shift.id, 2500)
    assert closed_now.card_total == 3000
    assert closed_now.expected_cash_amount == 2500
    assert closed_now.cash_difference == 0

    # Eski qaytarish ikkinchi marta ayirilmaydi.
    assert SaleService.get_refunded_amount(1) == 0

    # Qayta ochilganda migratsiya ikkinchi marta bajarilmaydi.
    prepare_database()
    assert raw("SELECT total_amount FROM sales WHERE id = 2")[0][0] == 300000
