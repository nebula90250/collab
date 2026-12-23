"""ABI fragments + decoding for the two project contracts.

The event/function signatures below must match contracts/src/*.sol. Only two value
shapes are needed (fixed-size ints/addresses and `string`), so decoding is done by
hand: it keeps the dependency list small and tolerates JSON-RPC nodes that return
truncated or realigned struct data.
"""

from dataclasses import dataclass
from typing import Any

from app.chain.eth import decode_address
from app.chain.keccak import event_signature

TOKEN_NAME = 'CollabToken'
ESCROW_NAME = 'FreelanceEscrow'

TASK_STATUS_NAMES = {0: 'none', 1: 'open', 2: 'in_progress', 3: 'completed', 4: 'cancelled',
                     5: 'submitted', 6: 'revision', 7: 'disputed'}

# ---------------------------------------------------------------------------
# Function signatures (for eth_call / tx building)
# ---------------------------------------------------------------------------

TOKEN_VIEW_FUNCTIONS: dict[str, list[str]] = {
    'balanceOf': ['address'],
    'pricePerToken': [],
    'tokensForEth': ['uint256'],
}

ESCROW_VIEW_FUNCTIONS: dict[str, list[str]] = {
    'getTask': ['uint256'],
    'taskCount': [],
}

# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------

EVENTS: dict[str, list[str]] = {
    # FreelanceEscrow
    'TaskCreated': ['uint256', 'address', 'uint128', 'string'],
    'Workflow': ['uint256', 'address', 'uint8', 'uint64', 'string'],
    'TaskAccepted': ['uint256', 'address'],
    'TaskPaid': ['uint256', 'address', 'uint128', 'uint128'],
    'TaskCancelled': ['uint256', 'address', 'uint128'],
    'TimeoutClaimed': ['uint256', 'address', 'uint128'],
    # CollabToken
    'Transfer': ['address', 'address', 'uint256'],
}

EVENT_TOPICS: dict[str, str] = {name: event_signature(name, types) for name, types in EVENTS.items()}
TOPIC_TO_EVENT: dict[str, str] = {topic: name for name, topic in EVENT_TOPICS.items()}


@dataclass(slots=True)
class DecodedLog:
    name: str
    block_number: int
    tx_hash: str
    log_index: int
    task_id: int | None
    data: dict[str, Any]


def _word(data: str, index: int) -> str:
    body = data[2:] if data.startswith('0x') else data
    return body[index * 64:(index + 1) * 64]


def _uint(word: str) -> int:
    return int(word or '0', 16)


def _address(word: str) -> str:
    return decode_address(word)


def _to_bytes(data: str) -> bytes:
    body = data[2:] if data.startswith('0x') else data
    return bytes.fromhex(body) if body else b''


def _string_at(raw: bytes, index: int, n_words: int) -> str | None:
    """Read one `string` whose length word is at `index`; None if not printable."""
    if index < 0 or index >= n_words:
        return None
    length = int.from_bytes(raw[index * 32:(index + 1) * 32], 'big')
    if length > 20000:
        return None
    data = raw[(index + 1) * 32:(index + 1) * 32 + length]
    if len(data) < length:
        return None
    text = data.decode('utf-8', 'replace')
    return text.replace('\x00', '')


def _decode_task_tuple(raw: bytes) -> tuple[str, str, int, int, int, int, int, int, str, str]:
    """Decode the ABI-encoded tuple returned by `getTask`.

    The returned value is a struct with dynamic members, i.e. the call returns
    `(address,address,uint128,uint128,uint64,uint64,uint64,uint8,string,string)`:
    10 head words followed by the `title` and `description` tails. The string
    offsets are relative to the start of the head.
    """
    n = len(raw) // 32

    def word(i: int) -> int | None:
        return int.from_bytes(raw[i * 32:(i + 1) * 32], 'big') if 0 <= i < n else None

    # The head starts at word 0, or at word 1 when the data is wrapped in an
    # outer dynamic offset word (word 0 = 0x20 -> tuple offset).
    wrapped = n > 1 and raw[:32] == b'\x00' * 31 + b'\x20'
    base = 1 if wrapped else 0
    title_off = word(base + 8)
    desc_off = word(base + 9)

    def string_at_off(off: int | None) -> str:
        if off is None or off % 32:
            return ''
        # Offsets are relative to the head start; a few nodes emit them relative
        # to a head that omits the outer offset word.
        return (
            _string_at(raw, (base * 32 + off) // 32, n)
            or _string_at(raw, base + off // 32, n)
            or ''
        )

    title = string_at_off(title_off)
    if not title:
        # Last resort for a truncated/realigned tail: the first printable
        # length-prefixed string after the fixed head is the title.
        for i in range(base + 10, n):
            text = _string_at(raw, i, n)
            if text:
                title = text
                break
    desc = string_at_off(desc_off) if title else ''
    return (
        _address(f'{word(base + 0):064x}'),
        _address(f'{word(base + 1):064x}'),
        word(base + 2) or 0,
        word(base + 3) or 0,
        word(base + 4) or 0,
        word(base + 5) or 0,
        word(base + 6) or 0,
        word(base + 7) or 0,
        title,
        desc,
    )


def decode_eth_call(returns_json: str) -> dict[str, Any]:
    """Decode FreelanceEscrow.getTask(uint256) return data (a struct)."""
    try:
        raw = _to_bytes(returns_json)
    except ValueError as exc:
        raise ValueError(f'unexpected getTask return data: {exc}') from exc
    if len(raw) < 10 * 32:
        raise ValueError('unexpected getTask return data: too short')
    customer, freelancer, amount, balance, created, accepted, period, status, title, description = _decode_task_tuple(raw)
    return {
        'customer': customer,
        'freelancer': freelancer,
        'amount': amount,
        'balance': balance,
        'createdAt': created,
        'acceptedAt': accepted,
        'deliveryPeriod': period,
        'status': TASK_STATUS_NAMES.get(status, 'none'),
        'title': title,
        'description': description,
    }


def _decode_event_strings(data: str) -> list[str]:
    """Non-indexed `string` values of an event (`TaskCreated`: amount, then title).

    The static head words come first, followed by the string tails as
    `[length][data padded]...`, so walk the words: a word that is followed by
    enough bytes for a printable UTF-8 string is a string length.
    """
    raw = _to_bytes(data)
    if len(raw) % 32:
        return []
    n = len(raw) // 32
    values: list[str] = []
    i = 0
    while i < n:
        text = _string_at(raw, i, n) if i > 0 else None
        if text is not None:
            values.append(text)
            i += 1 + (len(text.encode('utf-8')) + 31) // 32
        else:
            i += 1
    return values


def decode_log(log: dict[str, Any]) -> DecodedLog | None:
    topics = log.get('topics') or []
    if not topics:
        return None
    name = TOPIC_TO_EVENT.get(topics[0].lower())
    if name is None:
        return None

    data = log.get('data') or '0x'
    block = int(log.get('blockNumber') or '0x0', 16)
    log_index = int(log.get('logIndex') or '0x0', 16)
    tx_hash = log.get('transactionHash', '')
    task_id: int | None = None
    decoded: dict[str, Any] = {}

    try:
        if name == 'TaskCreated':
            task_id = int(topics[1], 16)
            decoded = {'customer': _address(topics[2][2:]), 'amount': _uint(_word(data, 0))}
            # The event carries (amount, title); some nodes truncate the string, so a
            # missing title is not an error (the collator falls back to `getTask`).
            strings = _decode_event_strings(data)
            if strings:
                decoded['title'] = strings[0]
        elif name == 'Workflow':
            task_id = int(topics[1], 16)
            raw = _to_bytes(data)
            decoded = {
                'actor': _address(topics[2][2:]),
                'stage': TASK_STATUS_NAMES[_uint(_word(data, 0))],
                'deadline': _uint(_word(data, 1)),
                'note': _string_at(raw, _uint(_word(data, 2)) // 32, len(raw) // 32) or '',
            }
        elif name == 'TaskAccepted':
            task_id = int(topics[1], 16)
            decoded = {'freelancer': _address(topics[2][2:])}
        elif name in ('TaskPaid', 'TaskCancelled', 'TimeoutClaimed'):
            task_id = int(topics[1], 16)
            decoded = {'actor': _address(topics[2][2:])}
            if name == 'TaskPaid':
                decoded.update({'paid': _uint(_word(data, 0)), 'refund': _uint(_word(data, 1))})
            else:
                decoded['amount'] = _uint(_word(data, 0))
        elif name == 'Transfer':
            decoded = {
                'from': _address(topics[1][2:]),
                'to': _address(topics[2][2:]),
                'value': _uint(_word(data, 0)),
            }
    except (ValueError, IndexError):
        decoded = {}

    decoded['log_address'] = (log.get('address') or '').lower()
    return DecodedLog(name, block, tx_hash, log_index, task_id, decoded)
