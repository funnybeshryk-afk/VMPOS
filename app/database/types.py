from sqlalchemy.types import Integer, TypeDecorator

from app.utils.money import from_tiyin, to_tiyin


class Money(TypeDecorator):
    """Pul ustuni: bazada butun tiyin (int), Python'da so'm (float).

    Eski bazalarda bu ustunlar FLOAT deb e'lon qilingan — SQLite uchun
    farqi yo'q: v2 migratsiyasi ulardagi so'mni tiyinga (x100)
    o'tkazadi, qiymatlar butun son bo'lib qoladi va 2^53 gacha aniq.
    Shu tufayli SUM() va taqqoslashlar ham aniq.
    """

    impl = Integer
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None

        return to_tiyin(value)

    def process_result_value(self, value, dialect):
        return from_tiyin(value)
