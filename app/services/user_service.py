import time

from app.i18n import tr
from app.database.database import SessionLocal
from app.models.shift import Shift
from app.models.user import ROLE_ADMIN, ROLE_CASHIER, User
from app.services.audit_service import (
    LOGIN_FAILED,
    LOGIN_LOCKED,
    LOGIN_SUCCESS,
    PIN_SET,
    USER_CREATE,
    USER_DELETE,
    USER_UPDATE,
    AuditService,
)
from app.utils.pin import hash_pin, validate_pin, verify_pin

_VALID_ROLES = {ROLE_ADMIN, ROLE_CASHIER}

# Ketma-ket noto'g'ri PIN — shu sondan keyin xodim vaqtincha bloklanadi.
MAX_PIN_ATTEMPTS = 5
LOCKOUT_SECONDS = 60

# {user_id: (ketma-ket xatolar soni, qachongacha bloklangan [monotonic])}
_failed_attempts = {}

# Kirish natijalari (UI shu bo'yicha xabar ko'rsatadi).
AUTH_OK = "ok"
AUTH_WRONG_PIN = "wrong_pin"
AUTH_LOCKED = "locked"
AUTH_NEEDS_SETUP = "needs_setup"  # PIN yo'q, birinchi marta o'rnatiladi
AUTH_NO_PIN = "no_pin"  # PIN yo'q, Administrator o'rnatishi kerak


class UserService:

    @staticmethod
    def get_all_users():
        session = SessionLocal()

        users = (
            session.query(User)
            .order_by(User.full_name)
            .all()
        )

        session.close()

        return users

    @staticmethod
    def get_user(user_id):
        session = SessionLocal()

        user = session.get(User, user_id)

        session.close()

        return user

    @staticmethod
    def create_user(data):
        full_name = (data.get("full_name") or "").strip()
        role = data.get("role")

        if not full_name:
            raise ValueError(tr("Foydalanuvchi ismini kiriting."))

        if role not in _VALID_ROLES:
            raise ValueError(tr("Rol noto'g'ri tanlandi."))

        # Yangi xodim PIN'siz yaratilmaydi.
        pin_hash = hash_pin(data.get("pin"))

        session = SessionLocal()

        try:
            user = User(full_name=full_name, role=role, pin_hash=pin_hash)

            session.add(user)
            session.flush()

            AuditService.record(
                USER_CREATE,
                "user",
                user.id,
                {"full_name": full_name, "role": role},
                session=session,
            )

            session.commit()
            session.refresh(user)

            return user

        except Exception:
            session.rollback()
            raise

        finally:
            session.close()

    @staticmethod
    def update_user(user_id, data):
        full_name = (data.get("full_name") or "").strip()
        role = data.get("role")

        if not full_name:
            raise ValueError(tr("Foydalanuvchi ismini kiriting."))

        if role not in _VALID_ROLES:
            raise ValueError(tr("Rol noto'g'ri tanlandi."))

        session = SessionLocal()

        try:
            user = session.get(User, user_id)

            if user is None:
                return None

            if user.role == ROLE_ADMIN and role != ROLE_ADMIN:
                UserService._ensure_not_last_admin(session, user_id)

            details = {}

            if user.full_name != full_name:
                details["full_name"] = [user.full_name, full_name]

            if user.role != role:
                details["role"] = [user.role, role]

            user.full_name = full_name
            user.role = role

            new_pin = (data.get("pin") or "").strip()

            if new_pin:
                user.pin_hash = hash_pin(new_pin)
                details["pin"] = "changed"

            if details:
                AuditService.record(
                    USER_UPDATE, "user", user.id, details, session=session
                )

            session.commit()
            session.refresh(user)

            return user

        except Exception:
            session.rollback()
            raise

        finally:
            session.close()

    @staticmethod
    def delete_user(user_id):
        session = SessionLocal()

        try:
            user = session.get(User, user_id)

            if user is None:
                return

            if user.role == ROLE_ADMIN:
                UserService._ensure_not_last_admin(session, user_id)

            open_shift = (
                session.query(Shift)
                .filter(Shift.status == "open")
                .filter(Shift.cashier_user_id == user_id)
                .first()
            )

            if open_shift is not None:
                raise ValueError(
                    tr("Bu foydalanuvchi hozir ochiq smenaga "
                    "biriktirilgan.")
                )

            AuditService.record(
                USER_DELETE,
                "user",
                user.id,
                {"full_name": user.full_name, "role": user.role},
                session=session,
            )

            session.delete(user)
            session.commit()

        except Exception:
            session.rollback()
            raise

        finally:
            session.close()

    @staticmethod
    def _ensure_not_last_admin(session, user_id):
        other_admins = (
            session.query(User)
            .filter(User.role == ROLE_ADMIN)
            .filter(User.id != user_id)
            .count()
        )

        if other_admins == 0:
            raise ValueError(
                tr("Kamida bitta Administrator qolishi kerak.")
            )


    # --- PIN va kirish ---------------------------------------------

    @staticmethod
    def any_admin_has_pin():
        session = SessionLocal()

        try:
            return (
                session.query(User)
                .filter(User.role == ROLE_ADMIN)
                .filter(User.pin_hash.isnot(None))
                .count()
                > 0
            )
        finally:
            session.close()

    @staticmethod
    def has_admin():
        session = SessionLocal()

        try:
            return (
                session.query(User).filter(User.role == ROLE_ADMIN).count()
                > 0
            )
        finally:
            session.close()

    @staticmethod
    def login_state(user):
        """PIN kiritishdan OLDIN: bu xodim qanday kiradi?

        * PIN bor — AUTH_OK (PIN so'raladi).
        * PIN yo'q, u Administrator va hali hech bir Administratorda
          PIN yo'q (yangilanishdan keyingi birinchi ishga tushish) —
          AUTH_NEEDS_SETUP: shu yerning o'zida PIN o'rnatadi.
        * Boshqa holatda — AUTH_NO_PIN: Administrator Xodimlar
          bo'limida PIN o'rnatmaguncha kira olmaydi (aks holda istalgan
          kishi birovning nomidan PIN o'rnatib kirib olardi).
        """

        if user.pin_hash:
            return AUTH_OK

        if user.role == ROLE_ADMIN and not UserService.any_admin_has_pin():
            return AUTH_NEEDS_SETUP

        return AUTH_NO_PIN

    @staticmethod
    def _locked_seconds_left(user_id):
        fails, locked_until = _failed_attempts.get(user_id, (0, 0))
        left = locked_until - time.monotonic()

        return int(left) + 1 if left > 0 else 0

    @staticmethod
    def authenticate(user_id, pin):
        """PIN'ni tekshiradi. (natija, foydalanuvchi yoki None,
        bloklanish qolgan soniyalari) qaytaradi. Har bir urinish
        audit jurnaliga yoziladi (PIN'ning o'zi yozilmaydi)."""

        session = SessionLocal()

        try:
            user = session.get(User, user_id)
        finally:
            session.close()

        if user is None:
            return AUTH_WRONG_PIN, None, 0

        locked_left = UserService._locked_seconds_left(user.id)

        if locked_left:
            return AUTH_LOCKED, None, locked_left

        if verify_pin(pin, user.pin_hash):
            _failed_attempts.pop(user.id, None)
            AuditService.record(LOGIN_SUCCESS, "user", user.id, user=user)
            return AUTH_OK, user, 0

        fails, _ = _failed_attempts.get(user.id, (0, 0))
        fails += 1

        if fails >= MAX_PIN_ATTEMPTS:
            _failed_attempts[user.id] = (
                0,
                time.monotonic() + LOCKOUT_SECONDS,
            )
            AuditService.record(
                LOGIN_LOCKED,
                "user",
                user.id,
                {"attempts": fails},
                user=user,
            )
            return AUTH_LOCKED, None, LOCKOUT_SECONDS

        _failed_attempts[user.id] = (fails, 0)
        AuditService.record(
            LOGIN_FAILED, "user", user.id, {"attempt": fails}, user=user
        )

        return AUTH_WRONG_PIN, None, 0

    @staticmethod
    def setup_first_pin(user_id, pin):
        """Yangilanishdan keyin birinchi Administrator PIN'ini o'zi
        o'rnatadi (login_state == AUTH_NEEDS_SETUP bo'lgandagina)."""

        pin = validate_pin(pin)
        session = SessionLocal()

        try:
            user = session.get(User, user_id)

            if user is None:
                raise ValueError(tr("Foydalanuvchi topilmadi."))

            if UserService.login_state(user) != AUTH_NEEDS_SETUP:
                raise ValueError(
                    tr("PIN'ni faqat Administrator Xodimlar bo'limida "
                    "o'rnatishi mumkin.")
                )

            user.pin_hash = hash_pin(pin)

            AuditService.record(
                PIN_SET,
                "user",
                user.id,
                {"first_setup": True},
                session=session,
                user=user,
            )

            session.commit()
            session.refresh(user)

            return user

        except Exception:
            session.rollback()
            raise

        finally:
            session.close()
