from decimal import Decimal

from app.i18n import tr
from app.database.database import SessionLocal
from app.models.customer import Customer
from app.models.debt_payment import DebtPayment
from app.models.product import Product
from app.models.refund import Refund, RefundItem
from app.models.sale import Sale, SaleItem
from app.models.shift import Shift
from app.services.audit_service import REFUND_CREATE, AuditService
from app.utils.money import ZERO, to_money

_TOLERANCE = 0.001


def _split_refund(refund_total, sale, previous_refunds, fully_returned):
    """Qaytarilayotgan summani naqd/karta/qarz ulushlariga bo'ladi.

    Ulush — chekning o'z to'lov tarkibiga mutanosib (masalan 30%
    karta + 70% naqd chekda qaytarish ham shunday). Chek oxirigacha
    qaytarilayotgan bo'lsa — qoldiq aniq olinadi, shunda tiyinlik
    yaxlitlash qoldig'i yig'ilib qolmaydi.

    sale.* summalari faqat v2 dan oldingi eski qaytarishlar
    ayirilgan holda (legacy) bo'lishi mumkin — ulush nisbati bundan
    o'zgarmaydi, qoldiq esa baribir shu summalardan hisoblanadi.
    """

    sale_total = to_money(sale.total_amount)
    sale_cash = to_money(sale.cash_amount)
    sale_card = to_money(sale.card_amount)
    sale_debt = max(ZERO, sale_total - sale_cash - sale_card)

    if fully_returned:
        prev_cash = sum((to_money(r.cash_amount) for r in previous_refunds), ZERO)
        prev_card = sum((to_money(r.card_amount) for r in previous_refunds), ZERO)
        prev_debt = sum((to_money(r.debt_amount) for r in previous_refunds), ZERO)

        card = max(ZERO, sale_card - prev_card)
        debt = max(ZERO, sale_debt - prev_debt)
        cash = max(ZERO, sale_cash - prev_cash)

        # Narx/miqdor yaxlitlashi tufayli qator summalari chek
        # jamisidan bir-ikki tiyinga farq qilishi mumkin — farq naqdga.
        cash += refund_total - (cash + card + debt)

        if cash < 0:
            debt = max(ZERO, debt + cash)
            cash = ZERO

        return cash, card, debt

    if sale_total <= 0:
        return refund_total, ZERO, ZERO

    card = to_money(refund_total * sale_card / sale_total)
    debt = to_money(refund_total * sale_debt / sale_total)
    cash = refund_total - card - debt

    if cash < 0:
        debt = max(ZERO, debt + cash)
        cash = ZERO

    return cash, card, debt


class RefundService:

    @staticmethod
    def create_refund(
        sale_id,
        items,
        cashier_name=None,
        cashier_user_id=None,
    ):
        """Chekning bir yoki bir nechta qatorini (to'liq/qisman) qaytarish.

        items: [{"sale_item_id": int, "quantity": float}, ...]

        v2 dan boshlab qaytarish — ALOHIDA yozuv joriy ochiq smenada:
        eski chek summalari o'zgartirilmaydi (o'tgan kun/smena hisoboti
        orqaga qarab buzilmaydi), pul esa qaysi smenada qaytarilgan
        bo'lsa, o'sha smena kassasidan chiqadi. Chekda faqat
        SaleItem.returned_quantity (yana qancha qaytarish mumkin) va
        status yangilanadi.

        Nasiya chekning qarz ulushi mijoz qarzidan ayiriladi; mijoz
        qarzini allaqachon to'lab bo'lgan bo'lsa — ortgan qismi naqd
        qaytariladi.
        """

        session = SessionLocal()

        try:
            open_shift = (
                session.query(Shift)
                .filter(Shift.status == "open")
                .first()
            )

            if open_shift is None:
                raise ValueError(
                    tr("Smena ochilmagan. Qaytarish pul kassasidan "
                    "chiqadi — avval Moliya bo'limida smenani oching."
 )               )

            sale = session.get(Sale, sale_id)

            if sale is None:
                raise ValueError(tr("Chek topilmadi."))

            if sale.status == "refunded":
                raise ValueError(
                    tr("Bu chek allaqachon to'liq qaytarilgan.")
                )

            if not items:
                raise ValueError(
                    tr("Qaytariladigan mahsulot tanlanmagan.")
                )

            previous_refunds = (
                session.query(Refund)
                .filter(Refund.sale_id == sale.id)
                .filter(Refund.legacy_netted == 0)
                .all()
            )

            refund = Refund(
                sale_id=sale.id,
                cashier_name=cashier_name,
                cashier_user_id=cashier_user_id,
                shift_id=open_shift.id,
                total_amount=0,
            )
            session.add(refund)
            session.flush()

            total_refund = ZERO
            returned_lines = []

            for entry in items:
                quantity = entry["quantity"]

                if quantity <= 0:
                    continue

                sale_item = session.get(
                    SaleItem, entry["sale_item_id"]
                )

                if sale_item is None or sale_item.sale_id != sale.id:
                    raise ValueError(tr("Chek qatori topilmadi."))

                remaining = (
                    sale_item.quantity - sale_item.returned_quantity
                )

                if quantity > remaining + _TOLERANCE:
                    raise ValueError(
                        tr("{0}: qaytarish miqdori qoldiqdan katta bo'lishi mumkin emas.").format(sale_item.product_name)
                    )

                quantity = min(quantity, remaining)

                # Qator oxirigacha qaytarilsa — aynan chekdagi qator
                # summasi (yaxlitlash farqisiz) qaytariladi.
                if quantity >= remaining - _TOLERANCE:
                    already = to_money(
                        to_money(sale_item.price)
                        * Decimal(str(sale_item.returned_quantity))
                    )
                    line_total = max(
                        ZERO, to_money(sale_item.line_total) - already
                    )
                else:
                    line_total = to_money(
                        to_money(sale_item.price)
                        * Decimal(str(quantity))
                    )

                total_refund += line_total

                sale_item.returned_quantity += quantity

                product = session.get(Product, sale_item.product_id)

                if product is not None:
                    product.quantity = (product.quantity or 0) + quantity

                session.add(
                    RefundItem(
                        refund_id=refund.id,
                        sale_item_id=sale_item.id,
                        product_id=sale_item.product_id,
                        product_name=sale_item.product_name,
                        unit_price=sale_item.price,
                        quantity=quantity,
                        line_total=line_total,
                    )
                )
                returned_lines.append(
                    {
                        "product": sale_item.product_name,
                        "qty": quantity,
                        "sum": line_total,
                    }
                )

            if total_refund <= 0:
                raise ValueError(
                    tr("Qaytariladigan mahsulot tanlanmagan.")
                )

            all_sale_items = (
                session.query(SaleItem)
                .filter(SaleItem.sale_id == sale.id)
                .all()
            )

            fully_returned = all(
                item.returned_quantity
                >= item.quantity - _TOLERANCE
                for item in all_sale_items
            )

            cash, card, debt = _split_refund(
                total_refund, sale, previous_refunds, fully_returned
            )

            debt_reduced = ZERO

            if debt > 0:
                debt_link = (
                    session.query(DebtPayment)
                    .filter(DebtPayment.sale_id == sale.id)
                    .filter(DebtPayment.type == "sale")
                    .first()
                )
                customer = (
                    session.get(Customer, debt_link.customer_id)
                    if debt_link is not None
                    else None
                )

                if customer is not None:
                    current_debt = to_money(customer.debt_amount)
                    debt_reduced = min(debt, max(ZERO, current_debt))
                    customer.debt_amount = current_debt - debt_reduced

                    if to_money(customer.debt_amount) <= 0:
                        customer.debt_date = None

                    if debt_reduced > 0:
                        session.add(
                            DebtPayment(
                                customer_id=customer.id,
                                customer_name=customer.name,
                                amount=debt_reduced,
                                type="refund",
                                cashier_name=cashier_name,
                                cashier_user_id=cashier_user_id,
                                sale_id=sale.id,
                                shift_id=open_shift.id,
                            )
                        )

                # Qarzdan ayirib bo'lmagan qism (mijoz allaqachon
                # to'lagan) — naqd qaytariladi.
                cash += debt - debt_reduced
                debt = debt_reduced

            refund.total_amount = total_refund
            refund.cash_amount = cash
            refund.card_amount = card
            refund.debt_amount = debt

            sale.status = (
                "refunded" if fully_returned else "partially_refunded"
            )

            AuditService.record(
                REFUND_CREATE,
                "refund",
                refund.id,
                {
                    "sale_id": sale.id,
                    "total": total_refund,
                    "cash": cash,
                    "card": card,
                    "debt": debt,
                    "shift_id": open_shift.id,
                    "items": returned_lines,
                },
                session=session,
                user_id=cashier_user_id,
                user_name=cashier_name,
            )

            session.commit()
            session.refresh(refund)

            return refund

        except Exception:
            session.rollback()
            raise

        finally:
            session.close()

    @staticmethod
    def get_refund_history():
        session = SessionLocal()

        refunds = (
            session.query(Refund)
            .order_by(Refund.created_at.desc())
            .all()
        )

        session.close()

        return refunds
