"""Shared HTTP / JSON-RPC / wallet helpers for Collab autotests.

The tests talk to a real stack started by docker compose:
  * backend API  -> COLLAB_API_URL (default http://127.0.0.1:8000)
  * Anvil chain  -> COLLAB_RPC_URL (default http://127.0.0.1:8545)

Every test user gets its own randomly generated private key. The wallet is
funded from Anvil account #0 (unlocked) and transactions returned by the
backend are signed locally with eth-account, exactly like a browser wallet.
"""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx
from eth_abi import encode as abi_encode
from eth_account import Account
from eth_utils import to_checksum_address

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIR = os.path.join(PROJECT_ROOT, 'frontend')
API_URL = os.getenv('COLLAB_API_URL', 'http://127.0.0.1:8000').rstrip('/')
RPC_URL = os.getenv('COLLAB_RPC_URL', 'http://127.0.0.1:8545').rstrip('/')
CHAIN_ID = int(os.getenv('COLLAB_CHAIN_ID', '31337'))
TOKEN_DECIMALS = 18
# Anvil account #0 (public test key) is the escrow admin / deployer.
ADMIN_PRIVATE_KEY = os.getenv(
    'COLLAB_ADMIN_PRIVATE_KEY',
    '0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80',
)

_UNSET = object()
ZERO_ADDRESS = '0x' + '0' * 40


# ---------------------------------------------------------------------------
# Assertions
# ---------------------------------------------------------------------------

def assert_api_error(
    response: httpx.Response,
    status: int,
    *,
    message: str | None = None,
    error_type: str | None = None,
) -> dict[str, Any]:
    assert response.status_code == status, (
        f'expected HTTP {status}, got {response.status_code}: {response.text}'
    )
    data = response.json()
    assert 'error' in data, f'expected an error payload, got {data}'
    if message is not None:
        assert message in data['error'], f'{message!r} not in {data["error"]!r}'
    if error_type is not None:
        assert data.get('type') == error_type, f'expected type {error_type}, got {data}'
    return data


def assert_validation_error(response: httpx.Response) -> list[dict[str, Any]]:
    assert response.status_code == 422, (
        f'expected HTTP 422 validation error, got {response.status_code}: {response.text}'
    )
    data = response.json()
    assert isinstance(data.get('detail'), list) and data['detail']
    return data['detail']


def assert_tx(tx: dict[str, Any], *, sender: 'User', to: str, value: int | str = '0') -> None:
    assert tx['from'] == sender.wallet_address
    assert tx['to'] == to.lower()
    assert int(tx['chainId']) == CHAIN_ID
    assert tx['value'] == str(value)
    assert isinstance(tx['data'], str) and tx['data'].startswith('0x')
    assert int(tx['gas']) > 21000
    assert int(tx['nonce']) >= 0
    assert int(tx['gasPrice']) > 0
    assert 'Collab Freelance Platform' in tx['signatureMessage']
    assert f'chainId: {CHAIN_ID}' in tx['signatureMessage']
    assert f'nonce: {tx["nonce"]}' in tx['signatureMessage']
    assert f'to: {to.lower()}' in tx['signatureMessage']
    assert f'value: {tx["value"]}' in tx['signatureMessage']
    assert f'calldata: {tx["data"]}' in tx['signatureMessage']


# ---------------------------------------------------------------------------
# HTTP clients
# ---------------------------------------------------------------------------

class ApiClient:
    def __init__(self, base_url: str = API_URL, timeout: float = 60.0) -> None:
        self.base_url = base_url.rstrip('/')
        self._http = httpx.Client(base_url=self.base_url, timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        merged = dict(headers or {})
        if token is not None:
            merged['X-API-Token'] = token
        return self._http.request(method, path, headers=merged, **kwargs)

    def get(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request('GET', path, **kwargs)

    def post(self, path: str, body: Any = _UNSET, **kwargs: Any) -> httpx.Response:
        if body is not _UNSET:
            kwargs['json'] = body
        return self.request('POST', path, **kwargs)


class RpcError(RuntimeError):
    pass


class RpcClient:
    def __init__(self, url: str = RPC_URL, timeout: float = 60.0) -> None:
        self.url = url
        self._http = httpx.Client(timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def call(self, method: str, params: list[Any] | None = None) -> Any:
        payload = {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or []}
        try:
            response = self._http.post(self.url, json=payload)
        except httpx.HTTPError as exc:
            raise RpcError(f'RPC {method} failed: {exc}') from exc
        response.raise_for_status()
        data = response.json()
        if 'error' in data:
            raise RpcError(f'RPC {method} error: {data["error"]}')
        return data.get('result')

    def chain_id(self) -> int:
        return int(self.call('eth_chainId'), 16)

    def block_number(self) -> int:
        return int(self.call('eth_blockNumber'), 16)

    def accounts(self) -> list[str]:
        return [address.lower() for address in self.call('eth_accounts')]

    def get_balance(self, address: str) -> int:
        return int(self.call('eth_getBalance', [address, 'latest']), 16)

    def get_code(self, address: str) -> str:
        return self.call('eth_getCode', [address, 'latest'])

    def call_contract(self, to: str, data: str) -> str:
        return self.call('eth_call', [{'to': to, 'data': data}, 'latest'])

    def send_transaction(self, tx: dict[str, Any]) -> str:
        return self.call('eth_sendTransaction', [tx]).lower()

    def send_raw_transaction(self, raw_hex: str) -> str:
        return self.call('eth_sendRawTransaction', [raw_hex]).lower()

    def receipt(self, tx_hash: str) -> dict[str, Any] | None:
        return self.call('eth_getTransactionReceipt', [tx_hash])

    def wait_receipt(self, tx_hash: str, timeout: float = 45.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            receipt = self.receipt(tx_hash)
            if receipt is not None:
                return receipt
            time.sleep(0.1)
        raise AssertionError(f'transaction {tx_hash} was not mined within {timeout}s')

    def wait_success(self, tx_hash: str) -> dict[str, Any]:
        receipt = self.wait_receipt(tx_hash)
        assert int(receipt.get('status') or '0x0', 16) == 1, f'transaction reverted: {receipt}'
        return receipt

    def increase_time(self, seconds: int) -> None:
        self.call('evm_increaseTime', [int(seconds)])
        self.call('evm_mine', [])


# ---------------------------------------------------------------------------
# Users and transactions
# ---------------------------------------------------------------------------

@dataclass
class User:
    id: int
    username: str
    password: str
    wallet_address: str
    api_token: str
    private_key: str | None = None


@dataclass
class TxResult:
    tx_hash: str
    receipt: dict[str, Any]
    confirm: dict[str, Any] | None


def _wait_until_ready(rpc: RpcClient) -> None:
    if rpc.chain_id() != CHAIN_ID:
        raise AssertionError(f'Anvil chain id is {rpc.chain_id()}, expected {CHAIN_ID}')


def fund_wallet(rpc: RpcClient, to_address: str, eth_amount: str = '1') -> str:
    """Send ETH from unlocked Anvil account #0 to the target address."""
    _wait_until_ready(rpc)
    admin = rpc.accounts()[0]
    value = int(Decimal(eth_amount) * Decimal(10 ** 18))
    tx_hash = rpc.send_transaction({
        'from': admin,
        'to': to_address,
        'value': hex(value),
    })
    rpc.wait_success(tx_hash)
    return tx_hash


def register_user(
    api: ApiClient,
    rpc: RpcClient,
    *,
    prefix: str = 'at',
    fund_eth: str = '1',
) -> User:
    account = Account.create()
    address = account.address.lower()
    if Decimal(fund_eth) > 0:
        fund_wallet(rpc, address, fund_eth)
    username = f'{prefix}_{uuid.uuid4().hex[:10]}'
    password = f'Pass-{uuid.uuid4().hex[:12]}'
    response = api.post(
        '/api/auth/register',
        body={'username': username, 'password': password, 'wallet_address': address},
    )
    assert response.status_code == 201, response.text
    data = response.json()
    assert data['username'] == username
    assert data['wallet_address'] == address
    return User(
        id=data['id'],
        username=username,
        password=password,
        wallet_address=address,
        api_token=data['api_token'],
        private_key=account.key.hex(),
    )


ARBITER_USERNAME = 'autotest_arbiter'
ARBITER_PASSWORD = 'arbiter-autotest-123'


def register_arbiter(api: ApiClient, rpc: RpcClient) -> User:
    """The contract admin is deterministic Anvil account #0."""
    wallet = rpc.accounts()[0]
    body = {
        'username': ARBITER_USERNAME,
        'password': ARBITER_PASSWORD,
        'wallet_address': wallet,
    }
    response = api.post('/api/auth/register', body=body)
    if response.status_code == 409:
        response = api.post(
            '/api/auth/login',
            body={'username': ARBITER_USERNAME, 'password': ARBITER_PASSWORD},
        )
    assert response.status_code in (200, 201), (
        f'could not register/login arbiter {ARBITER_USERNAME}: {response.status_code} {response.text}'
    )
    data = response.json()
    assert data['wallet_address'] == wallet
    derived = Account.from_key(ADMIN_PRIVATE_KEY).address.lower()
    assert derived == wallet, (
        f'COLLAB_ADMIN_PRIVATE_KEY derives {derived}, but Anvil admin is {wallet}'
    )
    user = User(
        id=data['id'],
        username=data['username'],
        password=ARBITER_PASSWORD,
        wallet_address=wallet,
        api_token=data['api_token'],
        private_key=ADMIN_PRIVATE_KEY,
    )
    me = api.get('/api/users/me', token=user.api_token)
    assert me.status_code == 200, me.text
    assert me.json()['is_arbiter'] is True, 'Anvil account #0 must be the escrow admin'
    return user


def sign_transaction(private_key: str, tx: dict[str, Any]) -> str:
    """Sign an unsigned backend transaction as a legacy tx and return raw hex."""
    to_sign = {
        'nonce': int(tx['nonce']),
        'gasPrice': int(tx['gasPrice']),
        'gas': int(tx['gas']),
        'to': to_checksum_address(tx['to']),
        'value': int(tx['value']),
        'data': tx['data'],
        'chainId': int(tx['chainId']),
    }
    signed = Account.sign_transaction(to_sign, private_key)
    raw = getattr(signed, 'raw_transaction', None) or getattr(signed, 'rawTransaction')
    if isinstance(raw, (bytes, bytearray)):
        return '0x' + raw.hex()
    raw = str(raw)
    return raw if raw.startswith('0x') else '0x' + raw


def send_signed(
    api: ApiClient,
    rpc: RpcClient,
    user: User,
    tx: dict[str, Any],
    *,
    confirm: bool = True,
) -> TxResult:
    assert user.private_key, f'user {user.username} has no private key'
    assert tx['from'] == user.wallet_address
    assert int(tx['chainId']) == CHAIN_ID
    raw = sign_transaction(user.private_key, tx)
    tx_hash = rpc.send_raw_transaction(raw)
    receipt = rpc.wait_success(tx_hash)
    confirm_payload = None
    if confirm:
        response = api.post('/api/tasks/confirm', body={'tx_hash': tx_hash})
        assert response.status_code == 200, (
            f'confirm failed for {tx_hash}: {response.status_code} {response.text}'
        )
        confirm_payload = response.json()
        assert confirm_payload['tx_hash'] == tx_hash
    return TxResult(tx_hash=tx_hash, receipt=receipt, confirm=confirm_payload)


def post_and_send(
    api: ApiClient,
    rpc: RpcClient,
    user: User,
    path: str,
    body: Any = _UNSET,
) -> tuple[TxResult, dict[str, Any]]:
    """POST an endpoint that returns an unsigned transaction, then sign/send/confirm."""
    response = api.post(path, body=body, token=user.api_token)
    assert response.status_code == 200, f'POST {path} failed: {response.status_code} {response.text}'
    payload = response.json()
    assert payload.get('requires_signature') is True, payload
    assert 'transaction' in payload, payload
    result = send_signed(api, rpc, user, payload['transaction'])
    return result, payload


# ---------------------------------------------------------------------------
# Collab domain helpers
# ---------------------------------------------------------------------------

def buy_tokens(
    api: ApiClient,
    rpc: RpcClient,
    user: User,
    eth_amount: str = '0.1',
) -> tuple[TxResult, dict[str, Any]]:
    return post_and_send(api, rpc, user, '/api/tokens/buy', {'eth_amount': eth_amount})


def unique_title(prefix: str = 'AT') -> str:
    return f'{prefix} {uuid.uuid4().hex[:12]}'


def find_task_by_title(api: ApiClient, title: str) -> dict[str, Any] | None:
    offset = 0
    while True:
        response = api.get('/api/tasks', params={'limit': 200, 'offset': offset})
        assert response.status_code == 200, response.text
        page = response.json()
        for task in page:
            if task['title'] == title:
                return task
        if len(page) < 200:
            return None
        offset += 200


def list_all_tasks(api: ApiClient, **params: Any) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    offset = 0
    while True:
        query = {'limit': 200, 'offset': offset, **params}
        response = api.get('/api/tasks', params=query)
        assert response.status_code == 200, response.text
        page = response.json()
        tasks.extend(page)
        if len(page) < 200:
            return tasks
        offset += 200


def get_task(api: ApiClient, task_id: int) -> dict[str, Any]:
    response = api.get(f'/api/tasks/{task_id}')
    assert response.status_code == 200, response.text
    return response.json()


def create_task(
    api: ApiClient,
    rpc: RpcClient,
    user: User,
    *,
    title: str | None = None,
    description: str = 'Autotest task description',
    amount: str = '100',
    days: int = 7,
    approve: bool = True,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """Run the full create flow (approve if required, createTask) and return the indexed task."""
    title = title or unique_title()
    body = {
        'title': title,
        'description': description,
        'amount': str(amount),
        'delivery_period_days': days,
    }
    first = api.post('/api/tasks', body=body, token=user.api_token)
    assert first.status_code == 201, f'create task failed: {first.status_code} {first.text}'
    payload = first.json()
    assert payload.get('requires_signature') is True, payload

    if 'steps' in payload:
        steps = payload['steps']
        assert [step['step'] for step in steps] == ['approve', 'create'], steps
        approve_tx = steps[0]['transaction']
        assert approve_tx is not None, 'approval step must carry an unsigned transaction'
        assert steps[1]['transaction'] is None
        approve_result = send_signed(api, rpc, user, approve_tx)
        if not approve:
            return {}, approve_result.tx_hash, payload
        second = api.post('/api/tasks', body=body, token=user.api_token)
        assert second.status_code == 201, (
            f'create task after approval failed: {second.status_code} {second.text}'
        )
        payload = second.json()

    assert 'transaction' in payload, payload
    result = send_signed(api, rpc, user, payload['transaction'])
    task = find_task_by_title(api, title)
    assert task is not None, f'created task {title!r} was not indexed'
    return task, result.tx_hash, payload


def accept_task(
    api: ApiClient,
    rpc: RpcClient,
    task_id: int,
    freelancer: User,
) -> TxResult:
    result, _ = post_and_send(api, rpc, freelancer, f'/api/tasks/{task_id}/accept', _UNSET)
    return result


def workflow_action(
    api: ApiClient,
    rpc: RpcClient,
    task_id: int,
    action: str,
    user: User,
    *,
    note: str,
    pay_amount: str | None = None,
) -> TxResult:
    body: dict[str, Any] = {'note': note}
    if pay_amount is not None:
        body['pay_amount'] = str(pay_amount)
    result, _ = post_and_send(api, rpc, user, f'/api/tasks/{task_id}/{action}', body)
    return result


def approve_task(
    api: ApiClient,
    rpc: RpcClient,
    task_id: int,
    customer: User,
    pay_amount: str | None = None,
) -> tuple[TxResult, dict[str, Any]]:
    body = _UNSET if pay_amount is None else {'pay_amount': str(pay_amount)}
    return post_and_send(api, rpc, customer, f'/api/tasks/{task_id}/approve', body)


def notifications_for(api: ApiClient, user: User) -> list[dict[str, Any]]:
    response = api.get('/api/notifications', token=user.api_token)
    assert response.status_code == 200, response.text
    return response.json()


def events_for(api: ApiClient, task_id: int) -> list[dict[str, Any]]:
    response = api.get('/api/events', params={'task_id': task_id})
    assert response.status_code == 200, response.text
    return response.json()


def current_balance_raw(api: ApiClient, user: User) -> int:
    response = api.get('/api/users/me', token=user.api_token)
    assert response.status_code == 200, response.text
    return int(response.json()['balance_raw'])


def raw_to_tokens(raw: int) -> Decimal:
    return Decimal(raw) / Decimal(10 ** TOKEN_DECIMALS)


def tokens_to_raw(tokens: str | Decimal) -> int:
    return int(Decimal(str(tokens)) * Decimal(10 ** TOKEN_DECIMALS))


def format_raw(raw: int, decimals: int = TOKEN_DECIMALS) -> str:
    whole, frac = divmod(int(raw), 10 ** decimals)
    if not frac:
        return str(whole)
    return f'{whole}.{frac:0{decimals}d}'.rstrip('0').rstrip('.')


# ---------------------------------------------------------------------------
# Direct calldata builders / raw transactions (independent from backend code)
# ---------------------------------------------------------------------------

APPROVE_SELECTOR = '0x095ea7b3'
BUY_SELECTOR = '0xa6f2ae3a'
BALANCE_OF_SELECTOR = '0x70a08231'
ALLOWANCE_SELECTOR = '0xdd62ed3e'
CREATE_TASK_SELECTOR = '0x52d70b9c'
ACCEPT_TASK_SELECTOR = '0x1bf6912d'
APPROVE_AND_PAY_SELECTOR = '0x0528d584'
CANCEL_TASK_SELECTOR = '0x7eec20a8'
CLAIM_AFTER_TIMEOUT_SELECTOR = '0x6f556d26'
SUBMIT_WORK_SELECTOR = '0xda8accf9'
REQUEST_REVISION_SELECTOR = '0xa36697d3'
OPEN_DISPUTE_SELECTOR = '0x36f691c4'
RESOLVE_DISPUTE_SELECTOR = '0x0aad80dc'
ZERO_WORD = '0' * 64


def word(value: int) -> str:
    return f'{int(value):064x}'


def address_word(address: str) -> str:
    return address.lower().removeprefix('0x').rjust(64, '0')


def encode_approve(spender: str, amount_raw: int) -> str:
    return APPROVE_SELECTOR + address_word(spender) + word(amount_raw)


def encode_create_task_data(
    amount_raw: int, period_seconds: int, title: str, description: str,
) -> str:
    args = abi_encode(
        ['uint128', 'uint64', 'string', 'string'],
        [amount_raw, period_seconds, title, description],
    )
    return CREATE_TASK_SELECTOR + args.hex()


def send_raw_contract_tx(
    rpc: RpcClient,
    private_key: str,
    *,
    to: str,
    data: str,
    value: int = 0,
    gas: int = 300_000,
) -> str:
    """Sign & broadcast a legacy tx locally (bypasses the backend), wait for success."""
    account = Account.from_key(private_key)
    nonce = int(rpc.call('eth_getTransactionCount', [account.address, 'pending']), 16)
    gas_price = int(rpc.call('eth_gasPrice', []), 16)
    tx = {
        'nonce': nonce,
        'gasPrice': gas_price,
        'gas': gas,
        'to': to_checksum_address(to),
        'value': value,
        'data': data,
        'chainId': CHAIN_ID,
    }
    signed = Account.sign_transaction(tx, private_key)
    raw = getattr(signed, 'raw_transaction', None) or getattr(signed, 'rawTransaction')
    raw_hex = '0x' + raw.hex() if isinstance(raw, (bytes, bytearray)) else str(raw)
    if not raw_hex.startswith('0x'):
        raw_hex = '0x' + raw_hex
    tx_hash = rpc.send_raw_transaction(raw_hex)
    rpc.wait_success(tx_hash)
    return tx_hash


def block_timestamp(rpc: RpcClient, block_number: int) -> int:
    block = rpc.call('eth_getBlockByNumber', [hex(block_number), False])
    assert block is not None, f'block {block_number} not found'
    return int(block['timestamp'], 16)


def events_for_tx(events: list[dict[str, Any]], tx_hash: str) -> list[dict[str, Any]]:
    return [event for event in events if event['tx_hash'] == tx_hash]


def notifications_messages(api: ApiClient, user: User) -> list[str]:
    return [item['message'] for item in notifications_for(api, user)]


def contract_balance_raw(rpc: RpcClient, info: dict[str, Any], address: str) -> int:
    """ERC-20 balanceOf(address) via raw eth_call, independent from the backend."""
    data = BALANCE_OF_SELECTOR + address_word(address)
    result = rpc.call_contract(info['contracts']['token'], data)
    return int(result, 16)


def allowance_raw(rpc: RpcClient, info: dict[str, Any], owner: str, spender: str) -> int:
    """ERC-20 allowance(owner, spender) via raw eth_call."""
    data = ALLOWANCE_SELECTOR + address_word(owner) + address_word(spender)
    result = rpc.call_contract(info['contracts']['token'], data)
    return int(result, 16)
