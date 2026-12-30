"""Pul bilan ishlash — yagona joy.

Bazada pul endi BUTUN TIYIN (1 so'm = 100 tiyin) sifatida saqlanadi
(app/database/types.py, Money turi), hisob-kitob esa Decimal'da
bajariladi. Avval pul float'da saqlanib, float'da qo'shilardi —
og'irlik tovarlari, aralash to'lov va qisman qaytarishda 0,0000001
kabi "chang" yig'ilib, Z-hisobotda tiyinlik farqlar chiqardi.

UI eski ko'rinishda ishlayveradi: ORM pulni oddiy float (so'm,
2 xonagacha) qilib qaytaradi.
"""

from decimal import ROUND_HALF_UP, Decimal

TIYIN = Decimal("0.01")
ZERO = Decimal("0")
# Ikki pul summasi "teng" deb hisoblanadigan chegara — yarim tiyin.
HALF_TIYIN = Decimal("0.005")


def to_money(value):
    """Har qanday son (float/int/str/Decimal/None) -> tiyingacha
    yaxlitlangan Decimal (so'mda)."""

    if value is None:
        return ZERO

    if isinstance(value, Decimal):
        amount = value
    else:
        # str() orqali — float'ning ikkilik "dumi" Decimal'ga o'tmasin.
        amount = Decimal(str(value))

    return amount.quantize(TIYIN, rounding=ROUND_HALF_UP)


def to_tiyin(value):
    """So'm -> butun tiyin (int)."""

    return int(to_money(value) * 100)


def from_tiyin(value):
    """Butun tiyin -> so'm (float, UI uchun)."""

    if value is None:
        return None

    return float(Decimal(int(round(value))) / 100)


def money_float(value):
    return float(to_money(value))


def money_equal(first, second):
    return abs(to_money(first) - to_money(second)) <= HALF_TIYIN
