"""Tiny async JSON-RPC client: just the handful of calls the platform needs."""

import itertools
from typing import Any

import httpx

from app.chain.keccak import selector
from app.errors import ChainError

_UINT256_MAX = (1 << 256) - 1


def encode_address(value: str) -> str:
    return value.lower().replace('0x', '').rjust(64, '0')


def encode_uint256(value: int) -> str:
    if value < 0 or value > _UINT256_MAX:
        raise ValueError(f'uint256 out of range: {value}')
    return f'{value:064x}'


def encode_bytes32(value: str) -> str:
    """Right-pad arbitrary string data (title/description) into one 32-byte word."""
    raw = value.encode('utf-8', 'replace')[:32]
    return raw.hex().ljust(64, '0')


class EthClient:
    def __init__(self, rpc_url: str) -> None:
        self._rpc_url = rpc_url
        self._ids = itertools.count(1)
        self._http = httpx.AsyncClient(timeout=20.0)

    async def close(self) -> None:
        await self._http.aclose()

    async def rpc(self, method: str, params: list[Any]) -> Any:
        payload = {'jsonrpc': '2.0', 'id': next(self._ids), 'method': method, 'params': params}
        try:
            response = await self._http.post(self._rpc_url, json=payload)
        except httpx.HTTPError as exc:
            raise ChainError(f'RPC node unreachable at {self._rpc_url}: {exc}') from exc

        if response.status_code >= 400:
            raise ChainError(f'RPC node returned HTTP {response.status_code}')

        body = response.json()
        if 'error' in body:
            error = body['error']
            message = error.get('message', error) if isinstance(error, dict) else error
            raise ChainError(f'RPC error: {message}')
        return body.get('result')

    # --- read helpers -----------------------------------------------------

    async def call(self, to: str, function: str, arg_types: list[str], args: list[int | str],
                   from_address: str | None = None) -> str:
        """eth_call a contract view/custom function; returns the raw hex result."""
        data = selector(function, arg_types) + ''.join(args)  # type: ignore[arg-type]
        tx: dict[str, str] = {'to': to, 'data': data}
        if from_address:
            tx['from'] = from_address
        result = await self.rpc('eth_call', [tx, 'latest'])
        if result is None:
            raise ChainError(f'eth_call {function} returned nothing (is the contract deployed?)')
        return result

    async def call_uint256(self, to: str, function: str, arg_types: list[str], args: list[int | str]) -> int:
        raw = await self.call(to, function, arg_types, args)
        return _decode_uint(raw, 0)

    async def get_logs(self, address: str, topics: list[str | None], from_block: int, to_block: int) -> list[dict]:
        return await self.rpc('eth_getLogs', [{
            'address': address,
            'fromBlock': hex(from_block),
            'toBlock': hex(to_block),
            'topics': topics,
        }]) or []

    async def block_number(self) -> int:
        return int(await self.rpc('eth_blockNumber', []), 16)

    async def chain_id(self) -> int:
        return int(await self.rpc('eth_chainId', []), 16)

    async def gas_price(self) -> int:
        return int(await self.rpc('eth_gasPrice', []), 16)

    async def nonce(self, address: str) -> int:
        return int(await self.rpc('eth_getTransactionCount', [address, 'pending']), 16)

    async def estimate_gas(self, tx: dict[str, str]) -> int:
        try:
            return int(await self.rpc('eth_estimateGas', [tx]), 16)
        except ChainError:
            return 300_000

    async def send_raw_transaction(self, raw_hex: str) -> str:
        return await self.rpc('eth_sendRawTransaction', [raw_hex])

    async def receipt(self, tx_hash: str) -> dict | None:
        return await self.rpc('eth_getTransactionReceipt', [tx_hash])

    async def eth_call_raw(self, tx: dict[str, str]) -> str:
        return await self.rpc('eth_call', [tx, 'latest'])


def _decode_uint(hex_str: str, index: int) -> int:
    body = hex_str[2:] if hex_str.startswith('0x') else hex_str
    chunk = body[index * 64:(index + 1) * 64]
    if not chunk:
        raise ChainError('short return data from contract')
    return int(chunk, 16)


def decode_address(word: str) -> str:
    body = word[2:] if word.startswith('0x') else word
    return '0x' + body[-40:]
