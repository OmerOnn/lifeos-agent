"""Encryption for OAuth refresh/access tokens stored at rest.

Generate a key once and keep it OUT of the repository:

    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

Put the result in .env as TOKEN_ENCRYPTION_KEY. Losing the key means every
stored Google credential becomes undecryptable and users must reconnect; it
does not corrupt anything else.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from backend.app.core.config import get_settings
from backend.app.core.errors import ConfigurationError


class TokenCipher:
    """Symmetric authenticated encryption (Fernet / AES-128-CBC + HMAC)."""

    def __init__(self, key: str):
        if not key:
            raise ConfigurationError(
                "TOKEN_ENCRYPTION_KEY is not set. Generate one with: "
                'python -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"'
            )
        try:
            self._fernet = Fernet(key.encode("utf-8") if isinstance(key, str) else key)
        except Exception as exc:  # invalid length / not base64
            raise ConfigurationError(
                "TOKEN_ENCRYPTION_KEY is not a valid Fernet key (44-char urlsafe base64)."
            ) from exc

    def encrypt(self, plaintext: Optional[str]) -> Optional[str]:
        if plaintext is None:
            return None
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def decrypt(self, ciphertext: Optional[str]) -> Optional[str]:
        if ciphertext is None:
            return None
        try:
            return self._fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
        except InvalidToken as exc:
            raise ConfigurationError(
                "Stored Google credentials could not be decrypted. "
                "TOKEN_ENCRYPTION_KEY probably changed; disconnect and reconnect Google."
            ) from exc


@lru_cache
def get_token_cipher() -> TokenCipher:
    return TokenCipher(get_settings().token_encryption_key or "")


def token_encryption_available() -> bool:
    try:
        get_token_cipher()
        return True
    except ConfigurationError:
        return False


def reset_cipher_cache() -> None:
    get_token_cipher.cache_clear()
