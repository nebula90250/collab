"""E2E: registration, login, token auth and validation on the live backend."""

import re
import uuid

import pytest
from eth_account import Account

from helpers import (
    assert_api_error,
    assert_validation_error,
    register_user,
)

pytestmark = pytest.mark.integration

TOKEN_RE = re.compile(r'^[0-9a-f]{32}$')  # uuid4().hex


def _unique(prefix: str = 'auth') -> str:
    return f'{prefix}_{uuid.uuid4().hex[:10]}'


def _wallet() -> str:
    return Account.create().address


def _register(api, username: str, password: str, wallet: str):
    return api.post('/api/auth/register', body={
        'username': username,
        'password': password,
        'wallet_address': wallet,
    })


def test_register_login_me_flow(api):
    username = _unique()
    password = 'secret-pass-123'
    wallet = _wallet()  # checksummed mixed-case address on purpose

    response = _register(api, username, password, wallet)
    assert response.status_code == 201, response.text
    data = response.json()
    assert isinstance(data['id'], int) and data['id'] > 0
    assert data['username'] == username
    assert data['wallet_address'] == wallet.lower()  # normalised to lowercase
    assert TOKEN_RE.match(data['api_token'])
    first_token = data['api_token']

    # /users/me: no private data, live on-chain balance, arbiter flag
    me = api.get('/api/users/me', token=first_token)
    assert me.status_code == 200
    profile = me.json()
    assert profile == {
        'id': data['id'],
        'username': username,
        'wallet_address': wallet.lower(),
        'is_arbiter': False,
        'balance': '0',
        'balance_raw': '0',
    }

    # login rotates the API token
    bad = api.post('/api/auth/login', body={'username': username, 'password': 'wrong-password'})
    assert_api_error(bad, 403, message='invalid credentials', error_type='ForbiddenError')
    unknown = api.post('/api/auth/login', body={'username': _unique(), 'password': password})
    assert_api_error(unknown, 403, message='invalid credentials', error_type='ForbiddenError')

    login = api.post('/api/auth/login', body={'username': username, 'password': password})
    assert login.status_code == 200
    logged_in = login.json()
    assert set(logged_in) == {'id', 'username', 'wallet_address', 'api_token'}
    assert logged_in['id'] == data['id']
    assert logged_in['wallet_address'] == wallet.lower()
    assert TOKEN_RE.match(logged_in['api_token'])
    assert logged_in['api_token'] != first_token

    # old token is invalidated by login, new one works
    assert_api_error(
        api.get('/api/users/me', token=first_token),
        403,
        message='invalid or missing API token',
        error_type='ForbiddenError',
    )
    assert api.get('/api/users/me', token=logged_in['api_token']).status_code == 200


def test_register_trims_and_normalises_wallet(api):
    username = _unique()
    wallet = _wallet()
    body = {
        'username': username,
        'password': 'secret-pass-123',
        'wallet_address': f'  0X{wallet[2:].upper()}  ',
    }
    response = api.post('/api/auth/register', body=body)
    assert response.status_code == 201, response.text
    assert response.json()['wallet_address'] == wallet.lower()


def test_duplicate_username_and_wallet_conflict(api):
    username = _unique()
    wallet = _wallet()
    assert _register(api, username, 'secret-pass-123', wallet).status_code == 201

    same_name = _register(api, username, 'another-pass-1', _wallet())
    assert_api_error(same_name, 409, message='username already taken', error_type='ConflictError')

    same_wallet = _register(api, _unique(), 'another-pass-1', wallet)
    assert_api_error(same_wallet, 409, message='wallet already registered', error_type='ConflictError')

    same_wallet_upper = _register(api, _unique(), 'another-pass-1', '0X' + wallet[2:].upper())
    assert_api_error(same_wallet_upper, 409, message='wallet already registered', error_type='ConflictError')


@pytest.mark.parametrize(('body', 'fields'), [
    ({}, ['username', 'password', 'wallet_address']),
    ({'username': 'ab', 'password': '123456', 'wallet_address': '0x' + 'a' * 40}, ['username']),
    ({'username': 'a' * 51, 'password': '123456', 'wallet_address': '0x' + 'a' * 40}, ['username']),
    ({'username': 'validname', 'password': '12345', 'wallet_address': '0x' + 'a' * 40}, ['password']),
    ({'username': 'validname', 'password': 'p' * 129, 'wallet_address': '0x' + 'a' * 40}, ['password']),
    ({'username': 'validname', 'password': '123456', 'wallet_address': '0x1234'}, ['wallet_address']),
    ({'username': 'validname', 'password': '123456', 'wallet_address': 'a' * 42}, ['wallet_address']),
    ({'username': 'validname', 'password': '123456', 'wallet_address': '0x' + 'a' * 41}, ['wallet_address']),
    ({'username': 'validname', 'password': '123456', 'wallet_address': '0x' + 'g' * 40}, ['wallet_address']),
    # username/password are not auto-trimmed: whitespace still counts toward limits
    ({'username': '  ', 'password': '123456', 'wallet_address': '0x' + 'a' * 40}, ['username']),
])
def test_register_validation_422(api, body, fields):
    response = api.post('/api/auth/register', body=body)
    detail = assert_validation_error(response)
    bad_fields = {item['loc'][-1] for item in detail}
    for field in fields:
        assert field in bad_fields, f'{field} missing from validation errors: {detail}'


def test_register_requires_json_body(api):
    for kwargs in ({'content': b''}, {'content': b'not json', 'headers': {'Content-Type': 'application/json'}}):
        response = api.request('POST', '/api/auth/register', **kwargs)
        assert response.status_code == 422

    missing_pw = api.post('/api/auth/login', body={'username': 'someone'})
    detail = assert_validation_error(missing_pw)
    assert detail[0]['loc'] == ['body', 'password']


def test_login_validation_accepts_any_short_or_long_credentials(api):
    # LoginRequest has no length constraints: bad credentials are a 403, not a 422.
    response = api.post('/api/auth/login', body={'username': 'x', 'password': 'y'})
    assert_api_error(response, 403, message='invalid credentials', error_type='ForbiddenError')


PROTECTED_ENDPOINTS = [
    ('GET', '/api/users/me', None),
    ('GET', '/api/notifications', None),
    ('POST', '/api/tokens/buy', {'eth_amount': '0.1'}),
    ('POST', '/api/tasks', {'title': 'Auth check', 'amount': '1'}),
    ('POST', '/api/tasks/1/accept', None),
    ('POST', '/api/tasks/1/approve', None),
    ('POST', '/api/tasks/1/cancel', None),
    ('POST', '/api/tasks/1/claim', None),
    ('POST', '/api/tasks/1/submit', {'note': 'x'}),
    ('POST', '/api/tasks/1/revision', {'note': 'x'}),
    ('POST', '/api/tasks/1/dispute', {'note': 'x'}),
    ('POST', '/api/tasks/1/resolve', {'note': 'x', 'pay_amount': '1'}),
]


@pytest.mark.parametrize(('method', 'path', 'body'), PROTECTED_ENDPOINTS)
@pytest.mark.parametrize('token', [None, 'not-a-real-token', ''])
def test_protected_endpoints_require_valid_token(api, method, path, body, token):
    headers = {} if token is None else {'X-API-Token': token}
    kwargs = {'headers': headers}
    if body is not None:
        kwargs['json'] = body
    response = api.request(method, path, **kwargs)
    assert_api_error(
        response,
        403,
        message='invalid or missing API token',
        error_type='ForbiddenError',
    )


def test_lowercase_header_name_is_accepted(api, rpc):
    user = register_user(api, rpc, prefix='hdr', fund_eth='0')
    response = api.get('/api/users/me', headers={'x-api-token': user.api_token})
    assert response.status_code == 200
    assert response.json()['username'] == user.username
