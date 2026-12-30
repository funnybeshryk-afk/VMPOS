import json
import logging

from app.database.database import SessionLocal
from app.models.audit_log import AuditLog
from app.state.session import get_current_user

logger = logging.getLogger(__name__)

# Amallar nomlari — bir joyda, hisobot/qidiruv uchun.
LOGIN_SUCCESS = "login.success"
LOGIN_FAILED = "login.failed"
LOGIN_LOCKED = "login.locked"
LOGIN_CANCELLED = "login.cancelled"
PIN_SET = "user.pin_set"
USER_CREATE = "user.create"
USER_UPDATE = "user.update"
USER_DELETE = "user.delete"
SALE_CREATE = "sale.create"
REFUND_CREATE = "refund.create"
DEBT_PAYMENT = "debt.payment"
DEBT_MANUAL_CHANGE = "debt.manual_change"
SHIFT_OPEN = "shift.open"
SHIFT_CLOSE = "shift.close"
PRODUCT_PRICE_CHANGE = "product.price_change"
BACKUP_RESTORE = "backup.restore"


def _json_default(value):
    return str(value)


class AuditService:

    @staticmethod
    def record(
        action,
        entity_type=None,
        entity_id=None,
        details=None,
        session=None,
        user=None,
        user_id=None,
        user_name=None,
    ):
        """Audit yozuvini qo'shadi.

        session berilsa — yozuv o'sha tranzaksiyaga qo'shiladi (savdo
        bilan birga commit/rollback bo'ladi). Aks holda o'z sessiyasida
        darhol saqlanadi; xato bo'lsa asosiy amalni yiqitmaydi, faqat
        logga yoziladi.
        """

        if user is None and user_id is None and user_name is None:
            user = get_current_user()

        if user is not None:
            user_id = getattr(user, "id", None)
            user_name = getattr(user, "full_name", None)

        entry = AuditLog(
            user_id=user_id,
            user_name=user_name,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details=(
                json.dumps(
                    details, ensure_ascii=False, default=_json_default
                )
                if details is not None
                else None
            ),
        )

        if session is not None:
            session.add(entry)
            return entry

        own_session = SessionLocal()

        try:
            own_session.add(entry)
            own_session.commit()
        except Exception:
            own_session.rollback()
            logger.exception("Audit yozuvi saqlanmadi: %s", action)
        finally:
            own_session.close()

        return entry

    @staticmethod
    def get_entries(limit=500, action=None):
        session = SessionLocal()

        try:
            query = session.query(AuditLog)

            if action is not None:
                query = query.filter(AuditLog.action == action)

            return (
                query.order_by(AuditLog.id.desc()).limit(limit).all()
            )
        finally:
            session.close()
