from datetime import date, datetime, timedelta
from decimal import Decimal

from app.i18n import tr
from app.database.database import SessionLocal
from app.models.customer import Customer
from app.models.debt_payment import DebtPayment
from app.models.product import Product
from app.models.sale import Sale, SaleItem
from app.models.refund import Refund
from app.models.shift import Shift
from app.services.audit_service import SALE_CREATE, AuditService
from app.services.product_service import ProductService
from app.utils.money import ZERO, money_float, to_money

_PAYMENT_METHODS = {"cash", "card", "mixed", "debt"}


class SaleService:

    @staticmethod
    def create_sale(
        cart,
        payment_method,
        paid_amount,
        cash_amount=None,
        card_amount=None,
        customer_id=None,
        cashier_name=None,
        cashier_user_id=None,
        debt_amount=None,
        shift_id=None,
    ):
        """Chekni saqlaydi. Barcha pul hisobi Decimal'da, tiyingacha.

        Ochiq smenasiz chek yozilmaydi: chek har doim joriy ochiq
        smenaga bog'lanadi (shift_id UI'dan kelsa ham, faqat ochiq
        smenaga mos bo'lsa qabul qilinadi).
        """

        if payment_method not in _PAYMENT_METHODS:
            raise ValueError(tr("To'lov turi noto'g'ri."))

        session = SessionLocal()

        try:
            open_shift = (
                session.query(Shift)
                .filter(Shift.status == "open")
                .first()
            )

            if open_shift is None:
                raise ValueError(
                    tr("Smena ochilmagan. Avval Moliya bo'limida "
                    "smenani oching.")
                )

            if shift_id is not None and shift_id != open_shift.id:
                raise ValueError(
                    tr("Smena o'zgargan. Sahifani yangilab, qayta "
                    "urinib ko'ring.")
                )

            if not cart:
                raise ValueError(tr("Savat bo'sh."))

            total_amount = ZERO
            lines = []

            for item in cart.values():
                cart_product = item["product"]
                quantity = item["quantity"]

                if quantity is None or quantity <= 0:
                    raise ValueError(
                        tr("Miqdor noto'g'ri: {0}").format(cart_product.name)
                    )

                product = session.get(Product, cart_product.id)

                if product is None:
                    raise ValueError(
                        tr("Mahsulot topilmadi: {0}").format(cart_product.name)
                    )

                if (product.quantity or 0) < quantity:
                    raise ValueError(
                        tr("Qoldiq yetarli emas: {0}").format(product.name)
                    )

                # Narx bu yerda, checkout paytida, serverda qayta
                # hisoblanadi — optom narx daraja jadvali savat
                # yig'ilayotgan paytdan keyin o'zgargan bo'lishi
                # mumkin, shuning uchun UI ko'rsatgan narxga
                # ishonilmaydi.
                unit_price = to_money(
                    ProductService.resolve_price(product, quantity)
                )
                line_total = to_money(
                    unit_price * Decimal(str(quantity))
                )

                lines.append((product, quantity, unit_price, line_total))
                total_amount += line_total

            paid = to_money(paid_amount)
            debt = ZERO

            if payment_method == "debt":
                if not customer_id:
                    raise ValueError(
                        tr("Nasiya savdo uchun mijozni tanlash shart.")
                    )

                # UI ko'rsatgan summaga ishonilmaydi — narx kabi bu
                # yerda ham serverda tekshiriladi. debt_amount
                # berilmasa (masalan eski chaqiruvlar), butun chek
                # qarzga yoziladi — avvalgi xatti-harakat saqlanadi.
                debt = (
                    total_amount
                    if debt_amount is None
                    else to_money(debt_amount)
                )

                if debt <= 0:
                    raise ValueError(
                        tr("Qarzga yoziladigan summa noldan katta "
                        "bo'lishi kerak.")
                    )

                if debt > total_amount:
                    raise ValueError(
                        tr("Qarzga yoziladigan summa chek jamisidan "
                        "katta bo'lishi mumkin emas.")
                    )

                # Qolgani (total - debt) hoziroq naqd qabul qilinadi —
                # qisman to'lov + qisman nasiya holati uchun.
                cash = total_amount - debt
                card = ZERO
                paid = cash
                change = ZERO

            elif payment_method == "cash":
                if paid < total_amount:
                    raise ValueError(tr("Berilgan summa yetarli emas."))

                cash = total_amount
                card = ZERO
                change = paid - total_amount

            elif payment_method == "card":
                cash = ZERO
                card = total_amount
                paid = total_amount
                change = ZERO

            else:  # mixed
                if cash_amount is None or card_amount is None:
                    raise ValueError(
                        tr("Aralash to'lov summalari ko'rsatilmagan.")
                    )

                cash = to_money(cash_amount)
                card = to_money(card_amount)

                if cash < 0 or card < 0:
                    raise ValueError(
                        tr("Summalar manfiy bo'lishi mumkin emas.")
                    )

                if cash + card != total_amount:
                    raise ValueError(
                        tr("Naqd va karta summalari jami chek "
                        "summasiga teng emas.")
                    )

                paid = cash + card
                change = ZERO

            sale = Sale(
                total_amount=total_amount,
                payment_method=payment_method,
                paid_amount=paid,
                change_amount=change,
                cash_amount=cash,
                card_amount=card,
                status="completed",
                shift_id=open_shift.id,
                cashier_name=cashier_name,
                cashier_user_id=cashier_user_id,
            )
            session.add(sale)
            session.flush()

            for product, quantity, unit_price, line_total in lines:
                session.add(
                    SaleItem(
                        sale_id=sale.id,
                        product_id=product.id,
                        product_name=product.name,
                        price=unit_price,
                        quantity=quantity,
                        line_total=line_total,
                    )
                )
                product.quantity -= quantity

            if payment_method == "debt":
                customer = session.get(Customer, customer_id)

                if customer is None:
                    raise ValueError(tr("Mijoz topilmadi."))

                # Qarz hozir 0 bo'lsa — yangi qarz davri boshlanadi,
                # sana bugungiga o'rnatiladi. Qarz allaqachon bor
                # bo'lsa, boshlang'ich sanasi o'zgarmaydi (qachondan
                # beri qarzdorligi haqiqatga mos qolishi uchun).
                current_debt = to_money(customer.debt_amount)

                if current_debt <= 0:
                    customer.debt_date = date.today()

                customer.debt_amount = current_debt + debt

                session.add(
                    DebtPayment(
                        customer_id=customer.id,
                        customer_name=customer.name,
                        amount=debt,
                        type="sale",
                        cashier_name=cashier_name,
                        cashier_user_id=cashier_user_id,
                        sale_id=sale.id,
                        shift_id=open_shift.id,
                    )
                )

            AuditService.record(
                SALE_CREATE,
                "sale",
                sale.id,
                {
                    "total": total_amount,
                    "method": payment_method,
                    "cash": cash,
                    "card": card,
                    "debt": debt,
                    "shift_id": open_shift.id,
                    "customer_id": customer_id,
                },
                session=session,
                user_id=cashier_user_id,
                user_name=cashier_name,
            )

            session.commit()
            session.refresh(sale)

            return sale

        except Exception:
            session.rollback()
            raise

        finally:
            session.close()

    @staticmethod
    def get_sale(sale_id):
        session = SessionLocal()

        sale = session.get(Sale, sale_id)

        session.close()

        return sale

    @staticmethod
    def get_all_sales():
        session = SessionLocal()

        sales = (
            session.query(Sale)
            .order_by(Sale.created_at.desc())
            .all()
        )

        session.close()

        return sales

    @staticmethod
    def get_sales_by_date(selected_date):
        session = SessionLocal()

        day_start = datetime.combine(
            selected_date,
            datetime.min.time(),
        )
        next_day_start = day_start + timedelta(days=1)

        sales = (
            session.query(Sale)
            .filter(Sale.created_at >= day_start)
            .filter(Sale.created_at < next_day_start)
            .order_by(Sale.created_at.desc())
            .all()
        )

        session.close()

        return sales

    @staticmethod
    def get_sale_items(sale_id):
        session = SessionLocal()

        sale_items = (
            session.query(SaleItem)
            .filter(SaleItem.sale_id == sale_id)
            .order_by(SaleItem.id)
            .all()
        )

        session.close()

        return sale_items

    @staticmethod
    def get_refunded_amount(sale_id):
        """Shu chek bo'yicha v2 dan keyingi qaytarishlar jami (eski
        qaytarishlar chek summasidan allaqachon ayirilgan)."""

        session = SessionLocal()

        try:
            refunds = (
                session.query(Refund)
                .filter(Refund.sale_id == sale_id)
                .filter(Refund.legacy_netted == 0)
                .all()
            )

            return money_float(
                sum((to_money(r.total_amount) for r in refunds), ZERO)
            )
        finally:
            session.close()

    @staticmethod
    def get_summary_by_date(selected_date):
        """Kun hisobi: shu kuni urilgan cheklar MINUS shu kuni
        qilingan qaytarishlar (qaysi kunning cheki bo'lishidan
        qat'i nazar). Eski kunlar hisoboti keyingi qaytarishdan
        o'zgarmaydi."""

        day_start = datetime.combine(selected_date, datetime.min.time())
        next_day_start = day_start + timedelta(days=1)

        session = SessionLocal()

        try:
            sales = (
                session.query(Sale)
                .filter(Sale.created_at >= day_start)
                .filter(Sale.created_at < next_day_start)
                .all()
            )
            refunds = (
                session.query(Refund)
                .filter(Refund.created_at >= day_start)
                .filter(Refund.created_at < next_day_start)
                .filter(Refund.legacy_netted == 0)
                .all()
            )
        finally:
            session.close()

        return summarize_money(sales, refunds)

    @staticmethod
    def get_today_summary():
        return SaleService.get_summary_by_date(
            datetime.now().date()
        )


def summarize_money(sales, refunds, debt_payments=()):
    """Cheklar, qaytarishlar va qarz to'lovlaridan yig'ma hisob.

    total_amount/cash_total/card_total — qaytarishlar ayirilgan sof
    summa (avvalgi ma'no saqlangan). sales_* — urilgan cheklar
    (brutto), refund_* — qaytarishlar alohida. Hammasi float (so'm),
    lekin Decimal'da hisoblangan.
    """

    sales_total = sum((to_money(s.total_amount) for s in sales), ZERO)
    sales_cash = sum((to_money(s.cash_amount) for s in sales), ZERO)
    sales_card = sum((to_money(s.card_amount) for s in sales), ZERO)

    refund_total = sum((to_money(r.total_amount) for r in refunds), ZERO)
    refund_cash = sum((to_money(r.cash_amount) for r in refunds), ZERO)
    refund_card = sum((to_money(r.card_amount) for r in refunds), ZERO)

    debt_payment_total = sum(
        (to_money(p.amount) for p in debt_payments), ZERO
    )

    return {
        "sales_count": len(sales),
        "sales_total": money_float(sales_total),
        "refund_count": len(refunds),
        "refund_total": money_float(refund_total),
        "refund_cash_total": money_float(refund_cash),
        "refund_card_total": money_float(refund_card),
        "debt_payment_total": money_float(debt_payment_total),
        "total_amount": money_float(sales_total - refund_total),
        "cash_total": money_float(sales_cash - refund_cash),
        "card_total": money_float(sales_card - refund_card),
    }
