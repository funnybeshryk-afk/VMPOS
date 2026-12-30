from app.database.database import SessionLocal
from app.i18n import tr
from app.models.customer import Customer
from app.models.debt_payment import DebtPayment
from app.models.shift import Shift
from app.services.audit_service import (
    DEBT_MANUAL_CHANGE,
    DEBT_PAYMENT,
    AuditService,
)
from app.utils.money import to_money


class CustomerService:

    @staticmethod
    def create_customer(data):
        session = SessionLocal()

        try:
            debt_amount = data["debt_amount"]
            debt_date = data["debt_date"]

            if debt_amount <= 0:
                debt_amount = 0
                debt_date = None

            customer = Customer(
                name=data["name"],
                phone=data["phone"],
                address=data["address"],
                description=data["description"],
                debt_amount=debt_amount,
                debt_date=debt_date,
            )

            session.add(customer)
            session.commit()
            session.refresh(customer)

            return customer

        except Exception:
            session.rollback()
            raise

        finally:
            session.close()

    @staticmethod
    def get_all_customers():
        session = SessionLocal()

        customers = (
            session.query(Customer)
            .order_by(Customer.name)
            .all()
        )

        session.close()

        return customers

    @staticmethod
    def get_customer(customer_id):
        session = SessionLocal()

        customer = session.get(Customer, customer_id)

        session.close()

        return customer

    @staticmethod
    def update_customer(customer_id, data):
        session = SessionLocal()

        try:
            customer = session.get(Customer, customer_id)

            if customer is None:
                return

            debt_amount = data["debt_amount"]
            debt_date = data["debt_date"]

            if debt_amount <= 0:
                debt_amount = 0
                debt_date = None

            old_debt = to_money(customer.debt_amount)

            if to_money(debt_amount) != old_debt:
                # Qarzni qo'lda o'zgartirish — pul harakati emas, lekin
                # eng xavfli tahrir: har doim izi qoladi.
                AuditService.record(
                    DEBT_MANUAL_CHANGE,
                    "customer",
                    customer.id,
                    {
                        "debt_before": old_debt,
                        "debt_after": to_money(debt_amount),
                    },
                    session=session,
                )

            customer.name = data["name"]
            customer.phone = data["phone"]
            customer.address = data["address"]
            customer.description = data["description"]
            customer.debt_amount = debt_amount
            customer.debt_date = debt_date

            session.commit()

        except Exception:
            session.rollback()
            raise

        finally:
            session.close()

    @staticmethod
    def pay_debt(
        customer_id, amount, cashier_name=None, cashier_user_id=None
    ):
        """Mijoz qarzini (naqd) to'laydi. Pul kassaga tushadi —
        shuning uchun to'lov joriy ochiq smenaga yoziladi va Z-hisobotda
        kutilgan naqdga qo'shiladi. Smena ochilmagan bo'lsa — rad."""

        amount = to_money(amount)

        if amount <= 0:
            raise ValueError(tr("To'lov summasi noldan katta bo'lishi kerak."))

        session = SessionLocal()

        try:
            open_shift = (
                session.query(Shift)
                .filter(Shift.status == "open")
                .first()
            )

            if open_shift is None:
                raise ValueError(
                    tr("Smena ochilmagan. Qarz to'lovi kassaga tushadi — "
                    "avval Moliya bo'limida smenani oching.")
                )

            customer = session.get(Customer, customer_id)

            if customer is None:
                raise ValueError(tr("Mijoz topilmadi."))

            current_debt = to_money(customer.debt_amount)

            if current_debt <= 0:
                raise ValueError(tr("Mijozda qarz yo'q."))

            if amount > current_debt:
                raise ValueError(
                    tr("To'lov summasi qarzdan katta bo'lishi mumkin emas.")
                )

            customer.debt_amount = current_debt - amount

            if current_debt - amount <= 0:
                customer.debt_date = None

            payment = DebtPayment(
                customer_id=customer.id,
                customer_name=customer.name,
                amount=amount,
                type="payment",
                cashier_name=cashier_name,
                cashier_user_id=cashier_user_id,
                shift_id=open_shift.id,
            )

            session.add(payment)
            session.flush()

            AuditService.record(
                DEBT_PAYMENT,
                "customer",
                customer.id,
                {
                    "amount": amount,
                    "debt_before": current_debt,
                    "debt_after": current_debt - amount,
                    "shift_id": open_shift.id,
                },
                session=session,
                user_id=cashier_user_id,
                user_name=cashier_name,
            )

            session.commit()
            session.refresh(customer)

            return customer

        except Exception:
            session.rollback()
            raise

        finally:
            session.close()

    @staticmethod
    def get_debt_payments():
        # "Qarz to'lovlari tarixi" oynasi faqat to'lovlarni (qarz
        # kamayishini) ko'rsatadi — Sotuv'dagi "Nasiya" savdolari
        # (qarz ortishi) shu ro'yxatga chiqmaydi, aks holda nomi
        # va'da qilgan ma'noga zid bo'lardi.
        session = SessionLocal()

        payments = (
            session.query(DebtPayment)
            .filter(DebtPayment.type == "payment")
            .order_by(DebtPayment.created_at.desc())
            .all()
        )

        session.close()

        return payments

    @staticmethod
    def delete_customer(customer_id):
        session = SessionLocal()

        try:
            customer = session.get(Customer, customer_id)

            if customer:
                session.delete(customer)
                session.commit()

        except Exception:
            session.rollback()
            raise

        finally:
            session.close()