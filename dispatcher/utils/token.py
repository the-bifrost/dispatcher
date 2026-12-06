"""Utilitário padrão para lidar com tokens da bifrost."""

import hashlib
import hmac
import logging
import secrets

_LOGGER = logging.getLogger(__name__)

TOKEN_HASH_PREFIX = "sha256:"
_LEGACY_BCRYPT_PREFIXES = ("$2a$", "$2b$", "$2y$")


def generate_token(nbytes: int = 16) -> str:
    """Gera um token para autenticação dos dispositivos e retorna em string hexadecimal."""
    return secrets.token_bytes(nbytes).hex()


def hash_token(raw_token: str) -> str:
    """Gera o hash SHA-256 prefixado para salvar no banco."""
    digest = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    return f"{TOKEN_HASH_PREFIX}{digest}"


def verify_token(raw_token: str, hashed_token: str | bytes) -> bool:
    """Compara um token em texto claro com um hash SHA-256 em tempo constante."""
    if isinstance(hashed_token, bytes):
        try:
            stored = hashed_token.decode("utf-8")
        except UnicodeDecodeError:
            _LOGGER.warning("Hash de token inválido (bytes não UTF-8).")
            return False
    else:
        stored = hashed_token

    if stored.startswith(_LEGACY_BCRYPT_PREFIXES):
        _LOGGER.warning(
            "Hash de token legado (bcrypt) detectado; re-provisione o dispositivo para "
            "atualizar para SHA-256."
        )
        return False

    if not stored.startswith(TOKEN_HASH_PREFIX):
        _LOGGER.warning("Formato de hash de token não suportado.")
        return False

    return hmac.compare_digest(hash_token(raw_token), stored)
