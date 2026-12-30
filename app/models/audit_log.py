from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text

from app.database.base import Base


class AuditLog(Base):
    """Kim, qachon, nima qildi — faqat qo'shiladi, o'zgartirilmaydi.

    user_name — Shift.cashier_name'dagi kabi "surat": xodim keyin
    o'chirilsa ham yozuv saqlanadi. details — JSON (eski/yangi
    qiymatlar, summalar).
    """

    __tablename__ = "audit_log"

    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False)

    user_id = Column(Integer)
    user_name = Column(String(255))

    action = Column(String(50), nullable=False, index=True)
    entity_type = Column(String(50))
    entity_id = Column(Integer)

    details = Column(Text)
