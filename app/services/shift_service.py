from datetime import datetime

from app.i18n import tr
from app.database.database import SessionLocal
from app.models.debt_payment import DebtPayment
from app.models.refund import Refund
from app.models.sale import Sale
from app.models.shift import Shift
from app.services.audit_service import SHIFT_CLOSE, SHIFT_OPEN, AuditService
from app.services.sale_service import summarize_money
from app.utils.money import money_float, to_money


class ShiftService:

    @staticmethod
    def _summarize_shift(session, shift_id):
        """Smena hisobi — vaqt oralig'i bo'yicha emas, shift_id bo'yicha:
        shu smenada urilgan cheklar, shu smenada qilingan qaytarishlar
        (qaysi smenaning cheki bo'lishidan qat'i nazar) va shu smenada
        kassaga tushgan qarz to'lovlari."""

        sales = session.query(Sale).filter(Sale.shift_id == shift_id).all()
        refunds = (
            session.query(Refund)
            .filter(Refund.shift_id == shift_id)
            .filter(Refund.legacy_netted == 0)
            .all()
        )
        debt_payments = (
            session.query(DebtPayment)
            .filter(DebtPayment.shift_id == shift_id)
            .filter(DebtPayment.type == "payment")
            .all()
        )

        return summarize_money(sales, refunds, debt_payments)

    @staticmethod
    def expected_cash(shift, summary):
        """Kassada bo'lishi kerak bo'lgan naqd: boshlang'ich + naqd
        savdo - naqd qaytarish + naqd qarz to'lovlari."""

        return money_float(
            to_money(shift.opening_cash_amount)
            + to_money(summary["cash_total"])
            + to_money(summary["debt_payment_total"])
        )

    @staticmethod
    def get_open_shift():
        session = SessionLocal()

        shift = (
            session.query(Shift)
            .filter(Shift.status == "open")
            .first()
        )

        session.close()

        return shift

    @staticmethod
    def get_all_shifts():
        session = SessionLocal()

        shifts = (
            session.query(Shift)
            .order_by(Shift.opened_at.desc())
            .all()
        )

        session.close()

        return shifts

    @staticmethod
    def get_shift_preview(shift):
        """Ochiq smenaning joriy (hali yakunlanmagan) hisobi."""

        session = SessionLocal()

        try:
            summary = ShiftService._summarize_shift(session, shift.id)
        finally:
            session.close()

        summary["expected_cash_amount"] = ShiftService.expected_cash(
            shift, summary
        )

        return summary

    @staticmethod
    def open_shift(
        cashier_name, opening_cash_amount, cashier_user_id=None
    ):
        cashier_name = (cashier_name or "").strip()

        if not cashier_name:
            raise ValueError(tr("Kassir ismini kiriting."))

        if opening_cash_amount < 0:
            raise ValueError(
                tr("Boshlang'ich summa manfiy bo'lishi mumkin emas.")
            )

        session = SessionLocal()

        try:
            existing_open_shift = (
                session.query(Shift)
                .filter(Shift.status == "open")
                .first()
            )

            if existing_open_shift is not None:
                raise ValueError(tr("Allaqachon ochiq smena mavjud."))

            shift = Shift(
                cashier_name=cashier_name,
                cashier_user_id=cashier_user_id,
                opening_cash_amount=opening_cash_amount,
                status="open",
            )
            session.add(shift)
            session.flush()

            AuditService.record(
                SHIFT_OPEN,
                "shift",
                shift.id,
                {
                    "cashier": cashier_name,
                    "opening_cash": opening_cash_amount,
                },
                session=session,
            )

            session.commit()
            session.refresh(shift)

            return shift

        except Exception:
            session.rollback()
            raise

        finally:
            session.close()

    @staticmethod
    def close_shift(shift_id, closing_cash_amount):
        if closing_cash_amount < 0:
            raise ValueError(
                tr("Kassadagi summa manfiy bo'lishi mumkin emas.")
            )

        session = SessionLocal()

        try:
            shift = session.get(Shift, shift_id)

            if shift is None:
                raise ValueError(tr("Smena topilmadi."))

            if shift.status != "open":
                raise ValueError(tr("Bu smena allaqachon yopilgan."))

            summary = ShiftService._summarize_shift(session, shift.id)

            expected_cash_amount = ShiftService.expected_cash(
                shift, summary
            )
            closing = to_money(closing_cash_amount)

            shift.closed_at = datetime.now()
            shift.sales_count = summary["sales_count"]
            shift.total_amount = summary["total_amount"]
            shift.cash_total = summary["cash_total"]
            shift.card_total = summary["card_total"]
            shift.refund_count = summary["refund_count"]
            shift.refund_total = summary["refund_total"]
            shift.refund_cash_total = summary["refund_cash_total"]
            shift.refund_card_total = summary["refund_card_total"]
            shift.debt_payment_total = summary["debt_payment_total"]
            shift.closing_cash_amount = closing
            shift.expected_cash_amount = expected_cash_amount
            shift.cash_difference = closing - to_money(
                expected_cash_amount
            )
            shift.status = "closed"

            AuditService.record(
                SHIFT_CLOSE,
                "shift",
                shift.id,
                {
                    "expected_cash": expected_cash_amount,
                    "counted_cash": closing,
                    "difference": shift.cash_difference,
                    "sales_total": summary["sales_total"],
                    "refund_total": summary["refund_total"],
                    "debt_payment_total": summary["debt_payment_total"],
                },
                session=session,
            )

            session.commit()
            session.refresh(shift)

            return shift

        except Exception:
            session.rollback()
            raise

        finally:
            session.close()
