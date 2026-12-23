"""Unit tests for small backend helpers (errors, tokens formatting, settings, hashing)."""

import hashlib
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.chain.collator import fmt_tokens, ts
from app.config import Settings
from app.errors import (
    AppError,
    ChainError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    Notice,
)
from app.services.accounts import hash_password

ZERO = '0x' + '0' * 40


# ---------------------------------------------------------------------------
# fmt_tokens / ts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(('raw', 'expected'), [
    (0, '0'),
    (1, '0.000000000000000001'),
    (10**18, '1'),
    (12_500_000_000_000_000_000, '12.5'),
    (1_000_000_000_000_000_001, '1.000000000000000001'),
    (123_450_000_000_000_000_000, '123.45'),
])
def test_fmt_tokens(raw, expected):
    assert fmt_tokens(raw, 18) == expected


def test_fmt_tokens_smaller_decimals():
    assert fmt_tokens(12345, 2) == '123.45'
    assert fmt_tokens(12300, 2) == '123'
    assert fmt_tokens(5, 0) == '5'


def test_ts():
    assert ts(0) is None
    moment = ts(1_700_000_000)
    assert moment == datetime.fromtimestamp(1_700_000_000, tz=timezone.utc)
    assert moment.tzinfo is not None


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

def test_error_status_codes():
    assert AppError('x').status_code == 400
    assert NotFoundError('x').status_code == 404
    assert ForbiddenError('x').status_code == 403
    assert ConflictError('x').status_code == 409
    assert ChainError('x').status_code == 502


def test_error_message_is_stored():
    error = ConflictError('already exists')
    assert error.message == 'already exists'
    assert str(error) == 'already exists'


def test_notice_dataclass():
    notice = Notice(user_id=3, message='hello')
    assert notice.user_id == 3
    assert notice.message == 'hello'


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def test_settings_lowercase_addresses_and_defaults():
    settings = Settings(
        _env_file=None,
        token_address='0x' + 'A' * 40,
        escrow_address='0x' + 'B' * 40,
    )
    assert settings.token_address == '0x' + 'a' * 40
    assert settings.escrow_address == '0x' + 'b' * 40
    assert settings.contracts_configured is True
    assert settings.token_decimals == 18
    assert settings.chain_id == 31337
    assert settings.app_name == 'Collab Freelance API'


def test_settings_contracts_configured_requires_both_nonzero():
    assert Settings(_env_file=None, token_address=ZERO, escrow_address='0x' + '1' * 40).contracts_configured is False
    assert Settings(_env_file=None, token_address='0x' + '1' * 40, escrow_address=ZERO).contracts_configured is False
    assert Settings(_env_file=None, token_address=ZERO, escrow_address=ZERO).contracts_configured is False


# ---------------------------------------------------------------------------
# Account password hashing (demo-grade, deterministic)
# ---------------------------------------------------------------------------

def test_hash_password_is_deterministic_salted_sha256():
    expected = hashlib.sha256(b'collab-testnet:secret123').hexdigest()
    assert hash_password('secret123') == expected
    assert hash_password('secret123') == hash_password('secret123')
    assert hash_password('secret123') != hash_password('secret124')
    assert len(hash_password('x')) == 64
