"""Build unsigned EVM transactions for the user's wallet to sign.

The backend never holds private keys: it only simulates the call, estimates gas and
returns an unsigned transaction (chainId, nonce, gas, fees, to, data, value) plus an
EIP-191 `message` the user signs to prove ownership of the wallet.
"""

import json
from dataclasses import dataclass

from app.chain.eth import EthClient
from app.chain.keccak import selector

_ZERO = '0x' + '0' * 40


@dataclass(slots=True)
class FunctionCall:
    address: str
    signature: str  # e.g. "createTask(uint128,uint64,string,string)"
    args_hex: str  # pre-encoded static args, appended after the selector
    value: int = 0

    @property
    def method(self) -> str:
        return self.signature.split('(', 1)[0]

    @property
    def data(self) -> str:
        name, arg_types = _split_signature(self.signature)
        return selector(name, arg_types) + self.args_hex


@dataclass(slots=True)
class UnsignedTx:
    from_: str
    to: str
    data: str
    value: int
    nonce: int
    chain_id: int
    gas: int
    gas_price: int
    max_fee_per_gas: int
    max_priority_fee_per_gas: int
    message: str
    method: str

    def to_dict(self) -> dict:
        return {
            'from': self.from_,
            'to': self.to,
            'data': self.data,
            'value': str(self.value),
            'nonce': self.nonce,
            'chainId': self.chain_id,
            'gas': str(self.gas),
            'gasPrice': str(self.gas_price),
            'maxFeePerGas': str(self.max_fee_per_gas),
            'maxPriorityFeePerGas': str(self.max_priority_fee_per_gas),
            'signatureMessage': self.message,
        }


def _split_signature(signature: str) -> tuple[str, list[str]]:
    name, _, rest = signature.partition('(')
    types = [t for t in rest.rstrip(')').split(',') if t]
    return name, types


def encode_string_args(*values: str) -> str:
    """ABI-encode a tail of dynamic `string` arguments."""
    if not values:
        return ''
    # offsets are relative to the start of the dynamic-arguments block
    head_size = 32 * len(values)
    body = ''
    offsets = ''
    offset = head_size
    for value in values:
        raw = value.encode('utf-8')
        padded_len = (len(raw) + 31) // 32 * 32
        offsets += f'{offset:064x}'
        body += f'{len(raw):064x}' + raw.hex().ljust(padded_len * 2, '0')
        offset += 32 + padded_len
    out = offsets + body
    return out


def encode_create_task(amount_raw: int, delivery_period: int, title: str, description: str) -> str:
    head = f'{amount_raw:064x}{delivery_period:064x}'
    # offsets for the two strings are relative to the start of the argument block
    strings = encode_string_args(title, description)[128:]
    first_offset = 32 * 4
    second_offset = first_offset + 32 + ((len(title.encode()) + 31) // 32 * 32)
    tail = f'{first_offset:064x}{second_offset:064x}{strings}'
    return head + tail


async def build_tx(eth: EthClient, from_address: str, call: FunctionCall) -> UnsignedTx:
    """Simulate the call (eth_call), then estimate gas and produce the unsigned tx.

    Raising ChainError with a readable message happens in the simulation step so the
    client gets a clear rejection (e.g. "WrongStatus") before signing anything.
    """
    from app.errors import ChainError

    tx = {'from': from_address, 'to': call.address, 'data': call.data, 'value': hex(call.value)}

    try:
        await eth.eth_call_raw(tx)
    except ChainError as exc:
        # Views revert on bad input; state-changing calls revert on business rules.
        raise ChainError(f'simulation reverted: {exc.message}') from exc

    chain_id = await eth.chain_id()
    nonce = await eth.nonce(from_address)
    gas = await eth.estimate_gas(tx)
    gas_price = await eth.gas_price()

    message = '\n'.join([
        'Collab Freelance Platform - transaction authorization',
        f'chainId: {chain_id}',
        f'nonce: {nonce}',
        f'to: {call.address}',
        f'value: {call.value}',
        f'calldata: {call.data}',
    ])

    return UnsignedTx(
        from_=from_address,
        to=call.address,
        data=call.data,
        value=call.value,
        nonce=nonce,
        chain_id=chain_id,
        gas=int(gas * 1.2),
        gas_price=gas_price,
        max_fee_per_gas=gas_price,
        max_priority_fee_per_gas=0,
        message=message,
        method=call.method,
    )


def dumps(value: object) -> str:
    return json.dumps(value, separators=(',', ':'), default=str)


def encode_note(task_id: int, note: str, paid: int | None = None) -> str:
    head = f'{task_id:064x}'
    if paid is not None:
        head += f'{paid:064x}'
    offset = len(head) // 2 + 32
    return head + f'{offset:064x}' + encode_string_args(note)[64:]
