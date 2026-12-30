"""Xodim PIN kodini xeshlash va tekshirish (faqat standart kutubxona).

Saqlanadigan ko'rinish: "pbkdf2_sha256$<iteratsiya>$<salt hex>$<xesh hex>".
PIN ochiq holda hech qayerga yozilmaydi (baza, log, audit).
"""

import hashlib
import hmac
import secrets

from app.i18n import tr

_ALGORITHM = "pbkdf2_sha256"
_ITERATIONS = 120_000

PIN_MIN_LENGTH = 4
PIN_MAX_LENGTH = 8


def validate_pin(pin):
    pin = (pin or "").strip()

    if not pin.isdigit() or not (
        PIN_MIN_LENGTH <= len(pin) <= PIN_MAX_LENGTH
    ):
        raise ValueError(
            tr("PIN {0}–{1} ta raqamdan iborat bo'lishi kerak.").format(
                PIN_MIN_LENGTH, PIN_MAX_LENGTH
            )
        )

    return pin


def hash_pin(pin):
    pin = validate_pin(pin)
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", pin.encode("utf-8"), salt, _ITERATIONS
    )

    return f"{_ALGORITHM}${_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_pin(pin, stored_hash):
    if not stored_hash or pin is None:
        return False

    try:
        algorithm, iterations, salt_hex, digest_hex = (
            stored_hash.split("$")
        )
        iterations = int(iterations)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except ValueError:
        return False

    if algorithm != _ALGORITHM:
        return False

    digest = hashlib.pbkdf2_hmac(
        "sha256", str(pin).strip().encode("utf-8"), salt, iterations
    )

    return hmac.compare_digest(digest, expected)
