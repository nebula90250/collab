"""Unit tests for transaction / ABI argument encoding in app.chain.tx."""

import asyncio

import pytest
from eth_abi import decode

from app.chain.eth import (
    EthClient,
    decode_address,
    encode_address,
    encode_bytes32,
    encode_uint256,
)
from app.chain.tx import (
    FunctionCall,
    UnsignedTx,
    _split_signature,
    build_tx,
    dumps,
    encode_create_task,
    encode_note,
    encode_string_args,
)
from app.errors import ChainError


def _decode(types, encoded_hex):
    return decode(types, bytes.fromhex(encoded_hex))


# ---------------------------------------------------------------------------
# EthClient pure helpers
# ---------------------------------------------------------------------------

def test_encode_address():
    addr = '0xAbCdEf0000000000000000000000000000000001'
    word = encode_address(addr)
    assert len(word) == 64
    assert word == '0' * 24 + addr[2:].lower()
    assert decode_address('0x' + word) == addr.lower()
    # short input is right-padded (left-padded with zeros)
    assert encode_address('0x1') == '0' * 63 + '1'


def test_encode_uint256_bounds():
    assert encode_uint256(0) == '0' * 64
    assert encode_uint256(1) == '0' * 63 + '1'
    assert encode_uint256((1 << 256) - 1) == 'f' * 64
    with pytest.raises(ValueError):
        encode_uint256(-1)
    with pytest.raises(ValueError):
        encode_uint256(1 << 256)


def test_encode_bytes32():
    assert encode_bytes32('abc') == '616263'.ljust(64, '0')
    long_value = 'x' * 40
    assert len(encode_bytes32(long_value)) == 64
    assert encode_bytes32(long_value) == ('78' * 32)


# ---------------------------------------------------------------------------
# FunctionCall / calldata encoding
# ---------------------------------------------------------------------------

def test_split_signature():
    assert _split_signature('createTask(uint128,uint64,string,string)') == (
        'createTask',
        ['uint128', 'uint64', 'string', 'string'],
    )
    assert _split_signature('buy()') == ('buy', [])


def test_function_call_data_and_method():
    call = FunctionCall(address='0x' + '1' * 40, signature='acceptTask(uint256)', args_hex='ab' * 32)
    assert call.method == 'acceptTask'
    assert call.data == '0x1bf6912d' + 'ab' * 32


def test_encode_string_args_empty():
    assert encode_string_args() == ''


def test_encode_string_args_roundtrip():
    values = ['short', 'a' * 40, 'Привет 🚀', '']
    encoded = encode_string_args(*values)
    assert isinstance(encoded, str)
    assert len(encoded) % 64 == 0
    assert _decode(['string'] * len(values), encoded) == tuple(values)


def test_encode_create_task_decodes_with_eth_abi():
    amount = 125_500_000_000_000_000_000  # 125.5 COLLAB
    period = 3 * 86_400
    title = 'Дизайн карточки товара'
    description = 'Нужно нарисовать ' + 'очень длинное описание ' * 5
    encoded = encode_create_task(amount, period, title, description)
    decoded = _decode(['uint128', 'uint64', 'string', 'string'], encoded)
    assert decoded == (amount, period, title, description)


def test_encode_note_without_and_with_payment():
    encoded = encode_note(7, 'Готово: ссылка на результат')
    decoded = _decode(['uint256', 'string'], encoded)
    assert decoded == (7, 'Готово: ссылка на результат')

    encoded = encode_note(9, 'Решение арбитра', 600_000_000_000_000_000_000)
    decoded = _decode(['uint256', 'uint128', 'string'], encoded)
    assert decoded == (9, 600_000_000_000_000_000_000, 'Решение арбитра')


def test_dumps_is_compact_json():
    assert dumps({'a': 1, 'b': [2]}) == '{"a":1,"b":[2]}'


# ---------------------------------------------------------------------------
# UnsignedTx & build_tx
# ---------------------------------------------------------------------------

def test_unsigned_tx_to_dict():
    tx = UnsignedTx(
        from_='0xfrom',
        to='0xto',
        data='0xdata',
        value=10,
        nonce=3,
        chain_id=31337,
        gas=21000,
        gas_price=5,
        max_fee_per_gas=6,
        max_priority_fee_per_gas=1,
        message='msg',
        method='buy',
    )
    assert tx.to_dict() == {
        'from': '0xfrom',
        'to': '0xto',
        'data': '0xdata',
        'value': '10',
        'nonce': 3,
        'chainId': 31337,
        'gas': '21000',
        'gasPrice': '5',
        'maxFeePerGas': '6',
        'maxPriorityFeePerGas': '1',
        'signatureMessage': 'msg',
    }


class FakeEth:
    def __init__(self, *, revert: bool = False):
        self.revert = revert
        self.calls = []

    async def eth_call_raw(self, tx):
        self.calls.append(tx)
        if self.revert:
            raise ChainError('execution reverted: boom')
        return '0x'

    async def chain_id(self):
        return 31337

    async def nonce(self, address):
        return 4

    async def estimate_gas(self, tx):
        return 100_000

    async def gas_price(self):
        return 2_000_000_000


def test_build_tx_builds_unsigned_transaction():
    eth = FakeEth()
    call = FunctionCall(address='0x' + '2' * 40, signature='buy()', args_hex='', value=10**16)
    tx = asyncio.run(build_tx(eth, '0x' + '1' * 40, call))
    assert tx.from_ == '0x' + '1' * 40
    assert tx.to == call.address
    assert tx.data == call.data
    assert tx.value == 10**16
    assert tx.nonce == 4
    assert tx.chain_id == 31337
    assert tx.gas == 120_000  # estimate * 1.2
    assert tx.gas_price == 2_000_000_000 == tx.max_fee_per_gas
    assert tx.max_priority_fee_per_gas == 0
    assert tx.method == 'buy'
    assert eth.calls[0] == {
        'from': '0x' + '1' * 40,
        'to': call.address,
        'data': '0xa6f2ae3a',
        'value': hex(10**16),
    }
    assert 'chainId: 31337' in tx.message
    assert 'nonce: 4' in tx.message
    assert f'to: {call.address}' in tx.message
    assert f'value: {10**16}' in tx.message
    assert f'calldata: {call.data}' in tx.message


def test_build_tx_wraps_simulation_revert():
    eth = FakeEth(revert=True)
    call = FunctionCall(address='0x' + '2' * 40, signature='acceptTask(uint256)', args_hex='00' * 32)
    with pytest.raises(ChainError) as exc_info:
        asyncio.run(build_tx(eth, '0x' + '1' * 40, call))
    assert 'simulation reverted' in exc_info.value.message
    assert 'execution reverted: boom' in exc_info.value.message
    assert exc_info.value.status_code == 502


def test_build_tx_gas_rounding():
    class GasEth(FakeEth):
        async def estimate_gas(self, tx):
            return 100_001

    tx = asyncio.run(build_tx(GasEth(), '0x' + '1' * 40, FunctionCall('0x' + '2' * 40, 'buy()', '')))
    assert tx.gas == int(100_001 * 1.2)


def test_eth_client_constructs_rpc_payloads():
    """EthClient.call selects the function and appends pre-encoded args."""
    client = EthClient('http://unused')
    captured = {}

    class FakeHttp:
        async def post(self, url, json):  # noqa: A002 - mirror httpx signature
            captured['url'] = url
            captured['payload'] = json

            class Response:
                status_code = 200

                def json(self):
                    return {'jsonrpc': '2.0', 'id': 1, 'result': '0x' + '00' * 31 + '2a'}

            return Response()

    client._http = FakeHttp()
    result = asyncio.run(client.call_uint256('0x' + '3' * 40, 'balanceOf', ['address'], ['00' * 32]))
    assert result == 42
    assert captured['url'] == 'http://unused'
    payload = captured['payload']
    assert payload['method'] == 'eth_call'
    tx = payload['params'][0]
    assert tx['to'] == '0x' + '3' * 40
    assert tx['data'] == '0x70a08231' + '00' * 32
