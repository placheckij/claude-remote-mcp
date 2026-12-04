"""How secrets are kept in state files: as their SHA-256, so a copy of a file can't be used.
And what a secret sent in an HTTP header may be made of."""

import hashlib


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def check_token(value: str) -> str:
    if not (value.isascii() and value.isprintable()):
        raise ValueError("must be printable ASCII, as it goes in an HTTP header")
    return value
