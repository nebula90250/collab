"""Pytest configuration and shared live-stack fixtures."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

AUTOTESTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = AUTOTESTS_DIR.parent
BACKEND_DIR = PROJECT_ROOT / 'backend'

# Allow unit tests to import backend modules (`app.chain.keccak`, ...).
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from helpers import (  # noqa: E402
    ApiClient,
    RpcClient,
    User,
    buy_tokens,
    create_task,
    register_arbiter,
    register_user,
)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line('markers', 'integration: needs running Docker stack (API + Anvil)')
    config.addinivalue_line('markers', 'frontend: exercises Node frontend server / node tests')


@pytest.fixture(scope='session')
def api() -> ApiClient:
    client = ApiClient()
    try:
        response = client.get('/api/health')
    except Exception as exc:  # noqa: BLE001 - give a precise message when the stack is down
        client.close()
        pytest.fail(
            f'Backend API is not reachable at {client.base_url}: {exc}. '
            'Start the stack first, e.g. '
            'docker compose -f docker-compose.yml -f autotests/docker/compose.chain.yml up -d'
        )
    if response.status_code != 200:
        client.close()
        pytest.fail(f'Backend health check failed: {response.status_code} {response.text}')
    yield client
    client.close()


@pytest.fixture(scope='session')
def rpc() -> RpcClient:
    client = RpcClient()
    try:
        chain_id = client.chain_id()
    except Exception as exc:  # noqa: BLE001
        client.close()
        pytest.fail(f'Anvil RPC is not reachable at {client.url}: {exc}')
    if chain_id != 31337:
        client.close()
        pytest.fail(f'Unexpected Anvil chain id: {chain_id} (expected 31337)')
    yield client
    client.close()


@pytest.fixture(scope='session')
def arbiter(api: ApiClient, rpc: RpcClient) -> User:
    return register_arbiter(api, rpc)


@pytest.fixture
def new_user(api: ApiClient, rpc: RpcClient):
    """Factory: creates a funded wallet (1 ETH) and registers a unique account."""

    def _make(prefix: str = 'at', *, fund_eth: str = '1') -> User:
        return register_user(api, rpc, prefix=prefix, fund_eth=fund_eth)

    return _make


@pytest.fixture
def customer(api: ApiClient, rpc: RpcClient) -> User:
    """Fresh customer with 1000 COLLAB (bought for 0.1 ETH)."""
    user = register_user(api, rpc, prefix='cust')
    result, _ = buy_tokens(api, rpc, user, '0.1')
    assert result.confirm is not None
    return user


@pytest.fixture
def freelancer(api: ApiClient, rpc: RpcClient) -> User:
    return register_user(api, rpc, prefix='free')


@pytest.fixture
def make_task(api: ApiClient, rpc: RpcClient):
    """Factory: creates a task with approval flow and returns (task, tx_hash, tx_payload)."""

    def _make(user: User, **kwargs):
        return create_task(api, rpc, user, **kwargs)

    return _make
