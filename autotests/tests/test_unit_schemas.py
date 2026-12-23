"""Unit tests for Pydantic request schemas (validation and normalisation)."""

import pytest
from pydantic import ValidationError

from app.schemas import (
    ApproveRequest,
    BuyTokensRequest,
    ConfirmRequest,
    LoginRequest,
    RegisterRequest,
    TaskCreateRequest,
    WorkflowRequest,
)

VALID_WALLET = '0x' + 'a' * 40
VALID_HASH = '0x' + 'ab' * 32


# ---------------------------------------------------------------------------
# RegisterRequest
# ---------------------------------------------------------------------------

def test_register_request_normalizes_wallet():
    body = RegisterRequest(username='alice', password='secret1', wallet_address='  0X' + 'A' * 40 + ' ')
    assert body.wallet_address == VALID_WALLET
    assert body.username == 'alice'


@pytest.mark.parametrize('wallet', [
    '0x1234',
    'a' * 42,
    '0x' + 'a' * 41,
    '0x' + 'g' * 40,
    '',
])
def test_register_request_rejects_bad_wallet(wallet):
    with pytest.raises(ValidationError):
        RegisterRequest(username='alice', password='secret1', wallet_address=wallet)


@pytest.mark.parametrize(('username', 'password', 'valid'), [
    ('abc', '123456', True),
    ('a' * 50, 'p' * 128, True),
    ('ab', '123456', False),
    ('a' * 51, '123456', False),
    ('abc', '12345', False),
    ('abc', 'p' * 129, False),
])
def test_register_request_length_limits(username, password, valid):
    if valid:
        body = RegisterRequest(username=username, password=password, wallet_address=VALID_WALLET)
        assert body.username == username
    else:
        with pytest.raises(ValidationError):
            RegisterRequest(username=username, password=password, wallet_address=VALID_WALLET)


# ---------------------------------------------------------------------------
# LoginRequest
# ---------------------------------------------------------------------------

def test_login_request_accepts_any_credentials():
    body = LoginRequest(username='alice', password='whatever')
    assert body.username == 'alice'
    with pytest.raises(ValidationError):
        LoginRequest(username='alice')


# ---------------------------------------------------------------------------
# ConfirmRequest
# ---------------------------------------------------------------------------

def test_confirm_request_normalizes_hash():
    body = ConfirmRequest(tx_hash=' 0X' + 'AB' * 32 + ' ')
    assert body.tx_hash == VALID_HASH


@pytest.mark.parametrize('hash_', [
    '0x1234',
    'ab' * 32,
    '0x' + 'a' * 63,
    '0x' + 'a' * 65,
    '',
])
def test_confirm_request_rejects_bad_hash(hash_):
    with pytest.raises(ValidationError):
        ConfirmRequest(tx_hash=hash_)


# ---------------------------------------------------------------------------
# TaskCreateRequest
# ---------------------------------------------------------------------------

def test_task_create_request_defaults_and_numeric_amount():
    body = TaskCreateRequest(title='Catalog', amount='125.5')
    assert body.description == ''
    assert body.delivery_period_days == 7
    assert str(body.amount) == '125.5'
    full = TaskCreateRequest(title='A' * 200, amount='0.000000000000000001', delivery_period_days=365)
    assert full.delivery_period_days == 365


@pytest.mark.parametrize('title', ['ab', 'a' * 201])
def test_task_create_request_title_limits(title):
    with pytest.raises(ValidationError):
        TaskCreateRequest(title=title, amount='1')


def test_task_create_request_description_limit():
    body = TaskCreateRequest(title='Catalog', amount='1', description='d' * 5000)
    assert len(body.description) == 5000
    with pytest.raises(ValidationError):
        TaskCreateRequest(title='Catalog', amount='1', description='d' * 5001)


@pytest.mark.parametrize('amount', [
    '0',
    '-1',
    '0.0000000000000000001',  # 19 decimal places
    '1' + '0' * 30,  # > 30 digits
])
def test_task_create_request_rejects_bad_amount(amount):
    with pytest.raises(ValidationError):
        TaskCreateRequest(title='Catalog', amount=amount)


@pytest.mark.parametrize('days', [0, 366, -5])
def test_task_create_request_rejects_bad_delivery_period(days):
    with pytest.raises(ValidationError):
        TaskCreateRequest(title='Catalog', amount='1', delivery_period_days=days)


# ---------------------------------------------------------------------------
# ApproveRequest / BuyTokensRequest
# ---------------------------------------------------------------------------

def test_approve_request_optional_and_positive():
    assert ApproveRequest().pay_amount is None
    assert str(ApproveRequest(pay_amount='10.5').pay_amount) == '10.5'
    for value in ('0', '-1'):
        with pytest.raises(ValidationError):
            ApproveRequest(pay_amount=value)


def test_buy_tokens_request_positive_amount():
    assert str(BuyTokensRequest(eth_amount='0.01').eth_amount) == '0.01'
    for value in ('0', '-0.1'):
        with pytest.raises(ValidationError):
            BuyTokensRequest(eth_amount=value)


# ---------------------------------------------------------------------------
# WorkflowRequest
# ---------------------------------------------------------------------------

def test_workflow_request_trims_note_and_allows_zero_payout():
    body = WorkflowRequest(note='  Результат готов  ', pay_amount='0')
    assert body.note == 'Результат готов'
    assert str(body.pay_amount) == '0'
    assert WorkflowRequest(note='x').pay_amount is None


@pytest.mark.parametrize('note', [
    '',
    '   ',
    'x' * 1001,
    'bad\x00note',
])
def test_workflow_request_rejects_bad_notes(note):
    with pytest.raises(ValidationError):
        WorkflowRequest(note=note)


def test_workflow_request_note_boundaries():
    assert WorkflowRequest(note='x' * 1000).note == 'x' * 1000
    assert WorkflowRequest(note='ok').note == 'ok'


def test_workflow_request_rejects_bad_payment():
    for value in ('-1', '0.0000000000000000001', '1' + '0' * 30):
        with pytest.raises(ValidationError):
            WorkflowRequest(note='ok', pay_amount=value)
