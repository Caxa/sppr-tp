"""Хэширование паролей (PBKDF2) и подписанные сессионные cookie."""

from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
from typing import Any

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

_PBKDF2_ALGORITHM: str = "sha256"
_PBKDF2_ITERATIONS: int = 260_000
_SALT_BYTES: int = 16

SESSION_COOKIE_NAME: str = "session"
SESSION_MAX_AGE_SECONDS: int = 60 * 60 * 24 * 30  # 30 дней

_SECRET_KEY_PATH: Path = Path("data/.session_secret")
_SESSION_SALT: str = "tp-priority-session"
_serializer: URLSafeTimedSerializer | None = None


def hash_password(password: str) -> str:
    """Возвращает строку pbkdf2_sha256$iterations$salt$hash."""
    salt: bytes = os.urandom(_SALT_BYTES)
    digest: bytes = hashlib.pbkdf2_hmac(
        _PBKDF2_ALGORITHM, password.encode("utf-8"), salt, _PBKDF2_ITERATIONS
    )
    return f"pbkdf2_{_PBKDF2_ALGORITHM}${_PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, password_hash: str) -> bool:
    """Проверяет пароль; при битом хэше возвращает False."""
    try:
        algorithm_part, iterations_str, salt_hex, expected_hex = password_hash.split("$")
        algorithm: str = algorithm_part.removeprefix("pbkdf2_")
        iterations: int = int(iterations_str)
        salt: bytes = bytes.fromhex(salt_hex)
    except (ValueError, AttributeError):
        return False

    digest: bytes = hashlib.pbkdf2_hmac(algorithm, password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(digest.hex(), expected_hex)


def _get_or_create_secret_key() -> str:
    """Ключ подписи хранится в data/, чтобы сессии переживали перезапуск контейнера."""
    if _SECRET_KEY_PATH.exists():
        return _SECRET_KEY_PATH.read_text(encoding="utf-8").strip()

    _SECRET_KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    secret: str = os.urandom(32).hex()
    _SECRET_KEY_PATH.write_text(secret, encoding="utf-8")
    return secret


def _get_serializer() -> URLSafeTimedSerializer:
    global _serializer
    if _serializer is None:
        _serializer = URLSafeTimedSerializer(_get_or_create_secret_key(), salt=_SESSION_SALT)
    return _serializer


def create_session_token(user_id: int, username: str) -> str:
    return _get_serializer().dumps({"user_id": user_id, "username": username})


def verify_session_token(token: str) -> dict[str, Any] | None:
    """Возвращает payload или None, если подпись/срок недействительны."""
    try:
        payload: Any = _get_serializer().loads(token, max_age=SESSION_MAX_AGE_SECONDS)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(payload, dict) or "user_id" not in payload:
        return None
    return payload
