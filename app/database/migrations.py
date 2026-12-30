import logging

from sqlalchemy import inspect, text

from app.database.base import Base
from app.database.database import DATABASE_PATH, engine
from app.version import SCHEMA_VERSION

logger = logging.getLogger(__name__)

class DatabaseTooNewError(RuntimeError):
    """Baza dasturdan yangiroq versiyada — eski dastur uni ochmaydi."""

    def __init__(self, db_version, app_version):
        super().__init__(
            f"Baza sxemasi v{db_version}, dastur esa faqat "
            f"v{app_version} gacha biladi."
        )
        self.db_version = db_version
        self.app_version = app_version


def _register_models():
    """Barcha modellar import qilinishi shart — Base.metadata.create_all()
    ularni faqat shunda biladi. Importlar ATAYLAB statik (importlib
    emas): PyInstaller satr bilan berilgan importlarni ko'rmaydi va
    .exe'ga modelni qo'shmay qoldirardi. Yangi model qo'shsangiz — shu
    yerga ham qo'shing."""

    import app.models.app_setting  # noqa: F401
    import app.models.audit_log  # noqa: F401
    import app.models.customer  # noqa: F401
    import app.models.debt_payment  # noqa: F401
    import app.models.price_tier  # noqa: F401
    import app.models.product  # noqa: F401
    import app.models.refund  # noqa: F401
    import app.models.sale  # noqa: F401
    import app.models.shift  # noqa: F401
    import app.models.stock_receipt  # noqa: F401
    import app.models.supplier  # noqa: F401
    import app.models.user  # noqa: F401


def _read_schema_version():
    with engine.connect() as connection:
        return connection.exec_driver_sql("PRAGMA user_version").scalar()


def _write_schema_version(version):
    # PRAGMA parametr qabul qilmaydi; version — bizning o'zimizning int.
    with engine.begin() as connection:
        connection.exec_driver_sql(f"PRAGMA user_version = {int(version)}")


def prepare_database():
    """Dastur ochilganda bazani xavfsiz tayyorlaydi:

    1. Baza dasturdan yangiroq bo'lsa — DatabaseTooNewError (hech narsaga
       tegmaydi).
    2. Mavjud baza eski sxemada bo'lsa — migratsiyadan OLDIN avtomatik
       zaxira oladi.
    3. Jadvallarni yaratadi, ustunlarni qo'shadi (apply_migrations).
    4. Migratsiya yarim yo'lda yiqilsa — bazani zaxiradan avtomatik
       tiklaydi va xatoni yuqoriga uzatadi (yarim-migratsiyalangan baza
       qolmaydi).
    5. Sxema versiyasini belgilaydi.

    Yangi (bo'sh) baza uchun zaxira olinmaydi — saqlanadigan narsa yo'q.
    """

    # Kechiktirilgan import — backup_service ham shu paketga bog'liq.
    from app.services.backup_service import BackupService, KIND_PREMIGRATE

    _register_models()

    existed = (
        DATABASE_PATH.exists() and DATABASE_PATH.stat().st_size > 0
    )
    backup_path = None

    if existed:
        db_version = _read_schema_version()

        if db_version > SCHEMA_VERSION:
            raise DatabaseTooNewError(db_version, SCHEMA_VERSION)

        if db_version < SCHEMA_VERSION:
            backup_path = BackupService.create_backup(KIND_PREMIGRATE)
            logger.info(
                "Migratsiyadan oldingi zaxira: %s (baza v%s -> v%s)",
                backup_path,
                db_version,
                SCHEMA_VERSION,
            )

    try:
        Base.metadata.create_all(bind=engine)
        apply_migrations()

        if existed:
            apply_data_migrations(db_version)

        _write_schema_version(SCHEMA_VERSION)
    except Exception:
        logger.exception("Migratsiya yiqildi")

        if backup_path is not None:
            try:
                BackupService.restore_backup(backup_path)
                logger.warning(
                    "Baza migratsiyadan oldingi holatga qaytarildi: %s",
                    backup_path,
                )
            except Exception:
                logger.exception(
                    "Bazani zaxiradan tiklab bo'lmadi: %s", backup_path
                )

        raise


def apply_migrations():
    inspector = inspect(engine)
    table_names = inspector.get_table_names()

    migrations = {
        "sales": {
            "payment_method": (
                "VARCHAR(20) NOT NULL DEFAULT 'cash'"
            ),
            "paid_amount": (
                "FLOAT NOT NULL DEFAULT 0"
            ),
            "change_amount": (
                "FLOAT NOT NULL DEFAULT 0"
            ),
            "status": (
                "VARCHAR(20) NOT NULL DEFAULT 'completed'"
            ),
            "shift_id": "INTEGER",
            "cashier_name": "VARCHAR(255)",
            "cashier_user_id": "INTEGER",
            "cash_amount": (
                "FLOAT NOT NULL DEFAULT 0"
            ),
            "card_amount": (
                "FLOAT NOT NULL DEFAULT 0"
            ),
        },
        "stock_receipts": {
            "supplier_id": "INTEGER",
            "supplier_name": "VARCHAR(255)",
        },
        "customers": {
            "debt_amount": (
                "FLOAT NOT NULL DEFAULT 0"
            ),
            "debt_date": "DATE",
        },
        "shifts": {
            "cashier_user_id": "INTEGER",
            "refund_count": "INTEGER NOT NULL DEFAULT 0",
            "refund_total": "FLOAT NOT NULL DEFAULT 0",
            "refund_cash_total": "FLOAT NOT NULL DEFAULT 0",
            "refund_card_total": "FLOAT NOT NULL DEFAULT 0",
            "debt_payment_total": "FLOAT NOT NULL DEFAULT 0",
        },
        "refunds": {
            "shift_id": "INTEGER",
            "cash_amount": "FLOAT NOT NULL DEFAULT 0",
            "card_amount": "FLOAT NOT NULL DEFAULT 0",
            "debt_amount": "FLOAT NOT NULL DEFAULT 0",
            "legacy_netted": "INTEGER NOT NULL DEFAULT 0",
        },
        "users": {
            "pin_hash": "VARCHAR(255)",
        },
        "products": {
            "image_path": "VARCHAR(255)",
        },
        "debt_payments": {
            "type": "VARCHAR(20) NOT NULL DEFAULT 'payment'",
            "cashier_name": "VARCHAR(255)",
            "cashier_user_id": "INTEGER",
            "sale_id": "INTEGER",
            "shift_id": "INTEGER",
        },
        "sale_items": {
            "returned_quantity": "FLOAT NOT NULL DEFAULT 0",
        },
    }

    with engine.begin() as connection:
        for table_name, new_columns in migrations.items():
            if table_name not in table_names:
                continue

            existing_columns = {
                column["name"]
                for column in inspector.get_columns(table_name)
            }

            newly_added_columns = set()

            for column_name, column_definition in new_columns.items():
                if column_name not in existing_columns:
                    connection.execute(
                        text(
                            f"ALTER TABLE {table_name} "
                            f"ADD COLUMN {column_name} "
                            f"{column_definition}"
                        )
                    )
                    newly_added_columns.add(column_name)

            # cash_amount/card_amount birinchi marta qo'shilganda eski
            # savdolarda ikkalasi ham 0 bo'lib qoladi — hisobotlarda
            # eski kunlar naqd/karta jamidan yo'qolib qoladi. Eski
            # yozuvlarni payment_method asosida qayta tiklaymiz: bu
            # ustunlar paydo bo'lishidan oldin "mixed" umuman
            # saqlanmagan (eski xato tufayli har doim "cash" yoki
            # "card" bo'lib yozilgan), shuning uchun bu tiklash aniq.
            if (
                table_name == "sales"
                and "cash_amount" in newly_added_columns
            ):
                connection.execute(
                    text(
                        "UPDATE sales SET "
                        "cash_amount = CASE "
                        "WHEN payment_method = 'card' THEN 0 "
                        "ELSE total_amount END, "
                        "card_amount = CASE "
                        "WHEN payment_method = 'card' THEN total_amount "
                        "ELSE 0 END"
                    )
                )

        # Yangi ustunlarga indeks (create_all faqat yangi jadvallarga
        # indeks qo'yadi).
        for index_name, table_name, column_name in _INDEXES:
            if table_name in table_names:
                connection.execute(
                    text(
                        f"CREATE INDEX IF NOT EXISTS {index_name} "
                        f"ON {table_name} ({column_name})"
                    )
                )


_INDEXES = [
    ("ix_sales_shift_id", "sales", "shift_id"),
    ("ix_refunds_shift_id", "refunds", "shift_id"),
]

# v2 gacha pul so'mda (float) saqlangan; v2 dan boshlab — butun tiyin
# (app/database/types.py, Money). Faqat v2 dan OLDIN mavjud bo'lgan pul
# ustunlari — ular bir marta x100 qilinadi.
_LEGACY_MONEY_COLUMNS = {
    "products": ["buy_price", "sell_price"],
    "price_tiers": ["price"],
    "sales": [
        "total_amount",
        "paid_amount",
        "change_amount",
        "cash_amount",
        "card_amount",
    ],
    "sale_items": ["price", "line_total"],
    "refunds": ["total_amount"],
    "refund_items": ["unit_price", "line_total"],
    "customers": ["debt_amount"],
    "debt_payments": ["amount"],
    "shifts": [
        "opening_cash_amount",
        "closing_cash_amount",
        "expected_cash_amount",
        "cash_difference",
        "total_amount",
        "cash_total",
        "card_total",
    ],
}


def _migrate_to_v2(connection, table_names):
    """Pul -> butun tiyin; eski cheklarni smenaga bog'lash; eski
    qaytarishlarni "chekdan allaqachon ayirilgan" deb belgilash.

    Bitta tranzaksiyada bajariladi — yiqilsa, prepare_database()
    bazani migratsiyadan oldingi zaxiradan tiklaydi.
    """

    for table_name, column_names in _LEGACY_MONEY_COLUMNS.items():
        if table_name not in table_names:
            continue

        assignments = ", ".join(
            f"{column} = ROUND({column} * 100)"
            for column in column_names
        )
        connection.execute(text(f"UPDATE {table_name} SET {assignments}"))

    if "refunds" in table_names:
        # v2 dan oldingi qaytarishlar chek summasidan ayirilgan —
        # hisobotda ikkinchi marta ayirmaslik uchun belgilaymiz.
        connection.execute(text("UPDATE refunds SET legacy_netted = 1"))

    if "shifts" in table_names:
        # Eski cheklar va qarz to'lovlari smenaga vaqt oralig'i bo'yicha
        # bog'lanadi (avval Z-hisobot aynan shunday hisoblanardi).
        shift_lookup = (
            "(SELECT s.id FROM shifts s "
            "WHERE {table}.created_at >= s.opened_at "
            "AND (s.closed_at IS NULL OR {table}.created_at <= s.closed_at) "
            "ORDER BY s.opened_at DESC LIMIT 1)"
        )

        if "sales" in table_names:
            connection.execute(
                text(
                    "UPDATE sales SET shift_id = "
                    + shift_lookup.format(table="sales")
                    + " WHERE shift_id IS NULL"
                )
            )

        if "debt_payments" in table_names:
            connection.execute(
                text(
                    "UPDATE debt_payments SET shift_id = "
                    + shift_lookup.format(table="debt_payments")
                    + " WHERE shift_id IS NULL AND type = 'payment'"
                )
            )


_DATA_MIGRATIONS = [
    (2, _migrate_to_v2),
]


def apply_data_migrations(db_version):
    """Mavjud bazada faqat hali bajarilmagan (db_version dan katta)
    ma'lumot migratsiyalarini ishga tushiradi. Yangi bazada
    chaqirilmaydi — u darhol joriy formatda yaratiladi."""

    pending = [
        migration
        for version, migration in _DATA_MIGRATIONS
        if version > db_version
    ]

    if not pending:
        return

    table_names = inspect(engine).get_table_names()

    with engine.begin() as connection:
        for migration in pending:
            migration(connection, table_names)
