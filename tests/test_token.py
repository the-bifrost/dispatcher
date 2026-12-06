"""Testes unitários para geração, hash e verificação de tokens (SHA-256)."""

import logging

import pytest

from dispatcher.utils.token import TOKEN_HASH_PREFIX, generate_token, hash_token, verify_token


def test_generate_token_format_and_uniqueness() -> None:
    token_a = generate_token()
    token_b = generate_token()
    token_custom = generate_token(nbytes=32)

    assert len(token_a) == 32
    assert len(token_custom) == 64
    assert token_a != token_b
    int(token_a, 16)
    int(token_custom, 16)


def test_hash_token_uses_sha256_prefix_and_is_deterministic() -> None:
    hashed_1 = hash_token("meu-token-secreto")
    hashed_2 = hash_token("meu-token-secreto")

    assert hashed_1.startswith(TOKEN_HASH_PREFIX)
    digest = hashed_1.removeprefix(TOKEN_HASH_PREFIX)
    assert len(digest) == 64
    int(digest, 16)
    assert hashed_1 == hashed_2
    assert "meu-token-secreto" not in hashed_1


def test_verify_token_valid_invalid_and_bytes() -> None:
    raw = generate_token()
    hashed = hash_token(raw)

    assert verify_token(raw, hashed) is True
    assert verify_token(raw, hashed.encode("utf-8")) is True
    assert verify_token("token-errado", hashed) is False
    assert verify_token("token-errado", hashed.encode("utf-8")) is False


@pytest.mark.parametrize(
    "legacy_hash",
    [
        "$2a$12$abcdefghijklmnopqrstuuABCDEFGHIJKLMNOPQRSTUVWXYZ01234",
        "$2b$12$abcdefghijklmnopqrstuuABCDEFGHIJKLMNOPQRSTUVWXYZ01234",
        "$2y$12$abcdefghijklmnopqrstuuABCDEFGHIJKLMNOPQRSTUVWXYZ01234",
    ],
)
def test_verify_token_rejects_legacy_bcrypt_hashes_with_warning(
    legacy_hash: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="dispatcher.utils.token"):
        result_str = verify_token("qualquer-token", legacy_hash)
        result_bytes = verify_token("qualquer-token", legacy_hash.encode("utf-8"))

    assert result_str is False
    assert result_bytes is False
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2
    assert all("bcrypt" in r.getMessage().lower() for r in warnings)


def test_verify_token_rejects_invalid_bytes_and_unsupported_format(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="dispatcher.utils.token"):
        assert verify_token("tok", b"\xff\xfe\xfd") is False
        assert verify_token("tok", "md5:123456") is False

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2
