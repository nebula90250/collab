"""E2E: meta endpoints, CORS, docs and on-chain configuration of the live stack."""

import pytest

from helpers import format_raw, get_task

pytestmark = pytest.mark.integration

HEX_ADDR = '0x' + '0' * 40


def test_health(api):
    response = api.get('/api/health')
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('application/json')
    assert response.json() == {'status': 'ok'}


def test_info_reports_reachable_chain_and_deployed_contracts(api, rpc):
    response = api.get('/api/info')
    assert response.status_code == 200
    info = response.json()

    assert info['app'] == 'Collab Freelance API'
    chain = info['chain']
    assert chain['reachable'] is True
    assert chain['chain_id'] == 31337
    assert chain['node_chain_id'] == rpc.chain_id() == 31337
    assert isinstance(chain['block_number'], int) and chain['block_number'] > 0
    assert chain['block_number'] >= rpc.block_number() - 1
    assert 'error' not in chain
    # rpc_url is the in-network address from .env; it must be configured at all.
    assert chain['rpc_url'].startswith('http')

    contracts = info['contracts']
    assert contracts['token_decimals'] == 18
    for key in ('token', 'escrow'):
        address = contracts[key]
        assert len(address) == 42 and address.startswith('0x')
        assert address == address.lower()
        assert address != HEX_ADDR
        # Contract bytecode must actually be deployed at the reported address.
        code = rpc.get_code(address)
        assert code not in ('0x', '0x0', None), f'no bytecode at {key} {address}'
    assert contracts['token'] != contracts['escrow']


def test_token_price_matches_contract_value(api):
    response = api.get('/api/tokens/price')
    assert response.status_code == 200
    price = response.json()

    assert set(price) == {'price_per_token_wei', 'price_per_token_eth'}
    wei = int(price['price_per_token_wei'])
    assert wei > 0
    assert price['price_per_token_eth'] == format_raw(wei, 18)
    # The deployed CollabToken starts at 0.0001 ETH per whole token.
    assert price['price_per_token_eth'] == '0.0001'


def test_cors_allows_browser_frontend_on_other_origin(api):
    origin = 'http://localhost:5173'

    simple = api.get('/api/health', headers={'Origin': origin})
    assert simple.status_code == 200
    assert simple.headers.get('access-control-allow-origin') == '*'

    preflight = api.request(
        'OPTIONS',
        '/api/tasks',
        headers={
            'Origin': origin,
            'Access-Control-Request-Method': 'POST',
            'Access-Control-Request-Headers': 'X-API-Token, Content-Type',
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers.get('access-control-allow-origin') == '*'
    allowed_methods = preflight.headers.get('access-control-allow-methods', '')
    assert 'POST' in allowed_methods
    allowed_headers = preflight.headers.get('access-control-allow-headers', '').lower()
    assert 'x-api-token' in allowed_headers
    assert 'content-type' in allowed_headers


def test_openapi_documents_all_public_routes(api):
    response = api.get('/openapi.json')
    assert response.status_code == 200
    schema = response.json()
    assert schema['info']['title'] == 'Collab Freelance API'
    paths = schema['paths']
    expected = {
        '/api/health',
        '/api/info',
        '/api/auth/register',
        '/api/auth/login',
        '/api/users/me',
        '/api/tokens/price',
        '/api/tokens/buy',
        '/api/tasks',
        '/api/tasks/confirm',
        '/api/tasks/{task_id}',
        '/api/tasks/{task_id}/accept',
        '/api/tasks/{task_id}/approve',
        '/api/tasks/{task_id}/cancel',
        '/api/tasks/{task_id}/claim',
        '/api/tasks/{task_id}/{action}',
        '/api/notifications',
        '/api/events',
        '/api/indexer/sync',
        '/api/indexer/import-tasks',
    }
    assert expected <= set(paths)


def test_unknown_routes_and_wrong_methods(api):
    missing = api.get('/api/does-not-exist')
    assert missing.status_code == 404
    assert missing.json() == {'detail': 'Not Found'}

    wrong_method = api.get('/api/auth/register')
    assert wrong_method.status_code == 405
    assert wrong_method.json() == {'detail': 'Method Not Allowed'}

    wrong_method = api.request('DELETE', '/api/tasks/1')
    assert wrong_method.status_code == 405


def test_get_task_not_found_and_invalid_id(api):
    missing = api.get('/api/tasks/999999999')
    assert missing.status_code == 404
    assert missing.json() == {
        'error': 'task 999999999 not found',
        'type': 'NotFoundError',
    }

    invalid = api.get('/api/tasks/not-a-number')
    assert invalid.status_code == 422
    detail = invalid.json()['detail']
    assert detail and detail[0]['loc'] == ['path', 'task_id']


def test_get_task_route_does_not_swallow_confirm(api, new_user):
    """`/api/tasks/confirm` must be matched before `/api/tasks/{task_id}`."""
    user = new_user('route')
    response = api.post('/api/tasks/confirm', body={'tx_hash': '0x1234'})
    assert response.status_code == 422
    assert response.json()['detail'][0]['loc'] == ['body', 'tx_hash']
    # and the user really exists so the 422 is about the payload, not auth
    assert api.get('/api/users/me', token=user.api_token).status_code == 200
