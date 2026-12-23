"""Unit tests for app.chain.abi: getTask tuple decoding and event log decoding."""

import pytest
from eth_abi import encode

from app.chain.abi import (
    EVENT_TOPICS,
    TASK_STATUS_NAMES,
    decode_eth_call,
    decode_log,
)

CUSTOMER = '0x' + '11' * 20
FREELANCER = '0x' + '22' * 20
ZERO = '0x' + '00' * 20


def _word(value: int) -> str:
    return f'{value:064x}'


def _topic_address(address: str) -> str:
    return '0x' + '0' * 24 + address[2:].lower()


def _pad_string(value: str) -> bytes:
    raw = value.encode('utf-8')
    return len(raw).to_bytes(32, 'big') + raw + b'\x00' * ((32 - len(raw) % 32) % 32)


def _raw_task_tuple(
    *,
    customer: str = CUSTOMER,
    freelancer: str = FREELANCER,
    amount: int = 100 * 10**18,
    balance: int = 100 * 10**18,
    created_at: int = 1_700_000_000,
    accepted_at: int = 1_700_000_100,
    period: int = 7 * 86400,
    status: int = 2,
    title: str = 'Дизайн логотипа',
    description: str = 'Нужен логотип и брендбук',
    wrapped: bool = False,
) -> bytes:
    head_words = [
        int(customer, 16),
        int(freelancer, 16),
        amount,
        balance,
        created_at,
        accepted_at,
        period,
        status,
    ]
    title_enc = _pad_string(title)
    desc_enc = _pad_string(description)
    title_offset = 10 * 32
    desc_offset = title_offset + len(title_enc)
    raw = b''.join(word.to_bytes(32, 'big') for word in head_words)
    raw += title_offset.to_bytes(32, 'big') + desc_offset.to_bytes(32, 'big')
    raw += title_enc + desc_enc
    if wrapped:
        raw = (32).to_bytes(32, 'big') + raw
    return raw


def test_decode_eth_call_unwrapped_tuple():
    decoded = decode_eth_call('0x' + _raw_task_tuple().hex())
    assert decoded == {
        'customer': CUSTOMER,
        'freelancer': FREELANCER,
        'amount': 100 * 10**18,
        'balance': 100 * 10**18,
        'createdAt': 1_700_000_000,
        'acceptedAt': 1_700_000_100,
        'deliveryPeriod': 7 * 86400,
        'status': 'in_progress',
        'title': 'Дизайн логотипа',
        'description': 'Нужен логотип и брендбук',
    }


def test_decode_eth_call_wrapped_tuple_and_eth_abi_reference():
    types = '(address,address,uint128,uint128,uint64,uint64,uint64,uint8,string,string)'
    values = (
        CUSTOMER,
        FREELANCER,
        5 * 10**18,
        3 * 10**18,
        100,
        200,
        86_400,
        5,
        'Title',
        'Description',
    )
    wrapped = encode([types], [values])
    decoded = decode_eth_call('0x' + wrapped.hex())
    assert decoded['customer'] == CUSTOMER
    assert decoded['freelancer'] == FREELANCER
    assert decoded['amount'] == 5 * 10**18
    assert decoded['balance'] == 3 * 10**18
    assert decoded['createdAt'] == 100
    assert decoded['acceptedAt'] == 200
    assert decoded['deliveryPeriod'] == 86_400
    assert decoded['status'] == 'submitted'
    assert decoded['title'] == 'Title'
    assert decoded['description'] == 'Description'


def test_decode_eth_call_decodes_without_0x_prefix():
    decoded = decode_eth_call(_raw_task_tuple(title='A').hex())
    assert decoded['title'] == 'A'


@pytest.mark.parametrize(('status', 'name'), sorted(TASK_STATUS_NAMES.items()))
def test_decode_eth_call_status_names(status, name):
    decoded = decode_eth_call('0x' + _raw_task_tuple(status=status).hex())
    assert decoded['status'] == name


def test_decode_eth_call_unknown_status_becomes_none():
    decoded = decode_eth_call('0x' + _raw_task_tuple(status=99).hex())
    assert decoded['status'] == 'none'


def test_decode_eth_call_empty_strings():
    decoded = decode_eth_call('0x' + _raw_task_tuple(title='', description='').hex())
    assert decoded['title'] == ''
    assert decoded['description'] == ''


def test_decode_eth_call_rejects_bad_payloads():
    with pytest.raises(ValueError):
        decode_eth_call('0x1234')
    with pytest.raises(ValueError):
        decode_eth_call('0x' + 'zz' * 40)
    with pytest.raises(ValueError):
        decode_eth_call('0x' + '00' * 100)


# ---------------------------------------------------------------------------
# Event decoding
# ---------------------------------------------------------------------------

def _make_log(name: str, *, topics: list[str], data: bytes = b'', address: str = '0x' + 'aa' * 20):
    return {
        'address': address,
        'topics': topics,
        'data': '0x' + data.hex(),
        'blockNumber': '0x2a',
        'logIndex': '0x3',
        'transactionHash': '0x' + 'bb' * 32,
    }


def test_decode_task_accepted():
    decoded = decode_log(_make_log(
        'TaskAccepted',
        topics=[EVENT_TOPICS['TaskAccepted'], '0x' + _word(7), _topic_address(FREELANCER)],
    ))
    assert decoded.name == 'TaskAccepted'
    assert decoded.task_id == 7
    assert decoded.block_number == 42
    assert decoded.log_index == 3
    assert decoded.tx_hash == '0x' + 'bb' * 32
    assert decoded.data['freelancer'] == FREELANCER
    assert decoded.data['log_address'] == '0x' + 'aa' * 20


def test_decode_workflow_with_unicode_note():
    note = 'Готово: результат по ссылке'
    raw_note = _pad_string(note)
    data = (
        (5).to_bytes(32, 'big')
        + (1_700_000_000).to_bytes(32, 'big')
        + (96).to_bytes(32, 'big')
        + raw_note
    )
    decoded = decode_log(_make_log(
        'Workflow',
        topics=[EVENT_TOPICS['Workflow'], '0x' + _word(12), _topic_address(CUSTOMER)],
        data=data,
    ))
    assert decoded.name == 'Workflow'
    assert decoded.task_id == 12
    assert decoded.data['actor'] == CUSTOMER
    assert decoded.data['stage'] == 'submitted'
    assert decoded.data['deadline'] == 1_700_000_000
    assert decoded.data['note'] == note


def test_decode_task_paid():
    data = (60 * 10**18).to_bytes(32, 'big') + (40 * 10**18).to_bytes(32, 'big')
    decoded = decode_log(_make_log(
        'TaskPaid',
        topics=[EVENT_TOPICS['TaskPaid'], '0x' + _word(5), _topic_address(FREELANCER)],
        data=data,
    ))
    assert decoded.task_id == 5
    assert decoded.data['actor'] == FREELANCER
    assert decoded.data['paid'] == 60 * 10**18
    assert decoded.data['refund'] == 40 * 10**18


def test_decode_task_cancelled_and_timeout_claimed():
    refund = (50 * 10**18).to_bytes(32, 'big')
    cancelled = decode_log(_make_log(
        'TaskCancelled',
        topics=[EVENT_TOPICS['TaskCancelled'], '0x' + _word(3), _topic_address(CUSTOMER)],
        data=refund,
    ))
    assert cancelled.task_id == 3
    assert cancelled.data['actor'] == CUSTOMER
    assert cancelled.data['amount'] == 50 * 10**18

    paid = (70 * 10**18).to_bytes(32, 'big')
    claimed = decode_log(_make_log(
        'TimeoutClaimed',
        topics=[EVENT_TOPICS['TimeoutClaimed'], '0x' + _word(4), _topic_address(FREELANCER)],
        data=paid,
    ))
    assert claimed.task_id == 4
    assert claimed.data['actor'] == FREELANCER
    assert claimed.data['amount'] == 70 * 10**18


def test_decode_transfer():
    value = (1000 * 10**18).to_bytes(32, 'big')
    zero_topic = '0x' + '0' * 64
    decoded = decode_log(_make_log(
        'Transfer',
        topics=[EVENT_TOPICS['Transfer'], zero_topic, _topic_address(CUSTOMER)],
        data=value,
        address='0x' + 'CC' * 20,
    ))
    assert decoded.name == 'Transfer'
    assert decoded.task_id is None
    assert decoded.data['from'] == ZERO
    assert decoded.data['to'] == CUSTOMER
    assert decoded.data['value'] == 1000 * 10**18
    assert decoded.data['log_address'] == '0x' + 'cc' * 20


def test_decode_task_created_static_fields():
    title = 'Hello world'
    raw = title.encode()
    data = (
        (123).to_bytes(32, 'big')
        + (64).to_bytes(32, 'big')
        + len(raw).to_bytes(32, 'big')
        + raw
        + b'\x00' * ((32 - len(raw) % 32) % 32)
    )
    decoded = decode_log(_make_log(
        'TaskCreated',
        topics=[EVENT_TOPICS['TaskCreated'], '0x' + _word(7), _topic_address(CUSTOMER)],
        data=data,
    ))
    assert decoded.name == 'TaskCreated'
    assert decoded.task_id == 7
    assert decoded.data['customer'] == CUSTOMER
    assert decoded.data['amount'] == 123
    assert 'title' in decoded.data


def test_unknown_or_empty_topic_is_ignored():
    assert decode_log({'topics': [], 'data': '0x'}) is None
    assert decode_log({'topics': ['0x' + '99' * 32], 'data': '0x', 'blockNumber': '0x1', 'logIndex': '0x0'}) is None
    assert decode_log({}) is None
