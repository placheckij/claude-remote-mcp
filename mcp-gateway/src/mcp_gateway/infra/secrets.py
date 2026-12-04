"""How secrets are kept in state files: as their SHA-256, so a copy of a file can't be used."""

import hashlib


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()
