"""Password hashes, salts and system ids as openmrs-core writes them."""
import hashlib
import secrets
import string

_UPPER = string.ascii_uppercase
_LOWER = string.ascii_lowercase
_DIGITS = string.digits
_ALL = _UPPER + _LOWER + _DIGITS


def random_password() -> str:
    """Return a 16-character password with at least one upper, lower and digit."""
    while True:
        p = ''.join(secrets.choice(_ALL) for _ in range(16))
        if (any(c in _UPPER for c in p) and any(c in _LOWER for c in p)
                and any(c in _DIGITS for c in p)):
            return p


def new_salt() -> str:
    """Return a salt like Security.getRandomToken: SHA-512 hex of 64 random bytes."""
    return hashlib.sha512(secrets.token_bytes(64)).hexdigest()


def openmrs_hash(password: str, salt: str) -> str:
    """Return the legacy OpenMRS hash: SHA-512 hex of password + salt (UTF-8)."""
    return hashlib.sha512((password + salt).encode('utf-8')).hexdigest()


def luhn_system_id(n: int) -> str:
    """Return 'n-check' with the Luhn mod-10 check digit, as LuhnIdentifierValidator."""
    total = 0
    for i, ch in enumerate(reversed(str(n))):
        digit = int(ch)
        total += digit * 2 - (digit // 5) * 9 if i % 2 == 0 else digit
    check = (10 - (total % 10)) % 10
    return f"{n}-{check}"
