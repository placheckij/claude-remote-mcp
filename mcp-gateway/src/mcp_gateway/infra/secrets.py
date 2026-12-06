"""How secrets are kept in state files: as their SHA-256, so a copy of a file can't be used.
What a secret sent in an HTTP header may be made of, and how it is read from one."""

import hashlib
import hmac
import secrets


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def new_secret(nbytes: int) -> tuple[str, str]:
    """A new secret of `nbytes` random bytes, in hex, and its hash: the only thing to keep."""
    secret = secrets.token_hex(nbytes)
    return secret, hash_secret(secret)


def secret_matches(secret: str, secret_sha256: str) -> bool:
    """Whether `secret` is the one kept as `secret_sha256`, in constant time."""
    return hmac.compare_digest(hash_secret(secret), secret_sha256)


def check_token(value: str) -> str:
    if not (value.isascii() and value.isprintable()):
        raise ValueError("must be printable ASCII, as it goes in an HTTP header")
    return value


def bearer_token(authorization: str) -> str | None:
    """The token in an Authorization header's value, "Bearer <token>"; None for another
    scheme. The scheme is case-insensitive (RFC 9110), and claude.ai may lowercase it."""
    scheme, _, token = authorization.partition(" ")
    return token if scheme.lower() == "bearer" else None
