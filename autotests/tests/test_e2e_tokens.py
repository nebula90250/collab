"""E2E: token price / buying COLLAB for test ETH through signed transactions."""

from decimal import Decimal

import pytest

from helpers import (
    BUY_SELECTOR,
    CHAIN_ID,
    ZERO_ADDRESS,
    ApiClient,
    assert_api_error,
    assert_tx,
    assert_validation_error,
    contract_balance_raw,
    events_for_tx,
    notifications_for,
    register_user,
    send_raw_contract_tx,
    sign_transaction,
    tokens_to_raw,
    buy_tokens,
)

pytestmark = pytest.mark.integration

ZERO_TOPIC_FROM = '0x' + '0' * 24 + '0' * 40


def _me(api: ApiClient, user) -> dict:
    response = api.get('/api/users/me', token=user.api_token)
    assert response.status_code == 200, response.text
    return response.json()


def test_buy_tokens_mints_after_signed_transaction_and_confirm(api, rpc, new_user):
    user = new_user('buyer')
    info = api.get('/api/info').json()
    token = info['contracts']['token']

    eth_before = rpc.get_balance(user.wallet_address)
    assert _me(api, user)['balance_raw'] == '0'

    response = api.post('/api/tokens/buy', body={'eth_amount': '0.1'}, token=user.api_token)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload['requires_signature'] is True
    assert payload['tokens_to_receive'] == '1000'  # 0.1 ETH / 0.0001 ETH per token
    assert payload['current_balance'] == '0'
    tx = payload['transaction']
    assert_tx(tx, sender=user, to=token, value=10 ** 17)
    assert tx['value'] == str(10 ** 17)
    assert tx['data'] == BUY_SELECTOR
    assert f"calldata: {tx['data']}" in tx['signatureMessage']
    assert 'chainId: 31337' in tx['signatureMessage']

    # Sign locally, broadcast, then confirm with a normalised (upper-case 0X) hash.
    raw = sign_transaction(user.private_key, tx)
    tx_hash = rpc.send_raw_transaction(raw)
    receipt = rpc.wait_success(tx_hash)
    gas_used = int(receipt['gasUsed'], 16)
    block_number = int(receipt['blockNumber'], 16)

    confirm = api.post('/api/tasks/confirm', body={'tx_hash': '0X' + tx_hash[2:].upper()})
    assert confirm.status_code == 200, confirm.text
    expected_confirm = {'tx_hash': tx_hash, 'block_number': block_number, 'gas_used': gas_used}
    assert confirm.json() == expected_confirm
    # confirm is idempotent (it only waits for the receipt and re-syncs)
    again = api.post('/api/tasks/confirm', body={'tx_hash': tx_hash})
    assert again.status_code == 200
    assert again.json() == expected_confirm

    profile = _me(api, user)
    assert profile['balance'] == '1000'
    assert profile['balance_raw'] == str(tokens_to_raw('1000'))
    assert profile['is_arbiter'] is False
    assert contract_balance_raw(rpc, info, user.wallet_address) == tokens_to_raw('1000')
    assert rpc.get_balance(user.wallet_address) == eth_before - 10 ** 17 - gas_used * int(tx['gasPrice'])

    # The mint is indexed as a Transfer event (plus no task-level events).
    events = api.get('/api/events').json()
    tx_events = events_for_tx(events, tx_hash)
    assert len(tx_events) == 1, tx_events
    event = tx_events[0]
    assert event['event'] == 'Transfer'
    assert event['contract'] == token
    assert event['task_id'] is None
    assert event['block_number'] == block_number
    assert event['tx_hash'] == tx_hash
    assert event['created_at']
    assert event['payload'] == {
        'from': ZERO_ADDRESS,
        'to': user.wallet_address,
        'value': tokens_to_raw('1000'),
    }
    assert notifications_for(api, user) == []


def test_buy_tokens_repeated_keeps_quote_in_sync(api, rpc, new_user):
    user = new_user('buyer2')

    first_res, first_payload = buy_tokens(api, rpc, user, '0.01')
    assert first_payload['tokens_to_receive'] == '100'  # 0.01 ETH
    assert first_payload['current_balance'] == '0'
    assert first_res.confirm is not None
    assert _me(api, user)['balance'] == '100'

    second_res, second_payload = buy_tokens(api, rpc, user, '0.05')
    assert second_payload['tokens_to_receive'] == '500'
    assert second_payload['current_balance'] == '100'
    assert_tx(
        second_payload['transaction'], sender=user,
        to=api.get('/api/info').json()['contracts']['token'], value=5 * 10 ** 16,
    )
    assert second_res.tx_hash != first_res.tx_hash
    assert _me(api, user)['balance'] == '600'
    assert Decimal(_me(api, user)['balance']) == Decimal('600')


@pytest.mark.parametrize('body', [
    {},
    {'eth_amount': '0'},
    {'eth_amount': '-0.1'},
    {'eth_amount': 'abc'},
    {'eth_amount': None},
])
def test_buy_tokens_validation_422(api, new_user, body):
    user = new_user('buyval')
    response = api.post('/api/tokens/buy', body=body, token=user.api_token)
    detail = assert_validation_error(response)
    assert any(item['loc'][:2] == ['body', 'eth_amount'] for item in detail), detail


def test_buy_tokens_amount_below_one_wei_is_rejected(api, new_user):
    # BuyTokensRequest has no decimal_places limit, so sub-wei amounts pass
    # schema validation but truncate to 0 wei and are rejected by the service.
    user = new_user('buyval')
    response = api.post(
        '/api/tokens/buy', body={'eth_amount': '0.0000000000000000001'},
        token=user.api_token,
    )
    assert_api_error(response, 409, message='eth_amount must be positive', error_type='ConflictError')
    assert _me(api, user)['balance_raw'] == '0'


def test_buy_tokens_missing_body_is_422(api, new_user):
    user = new_user('buyval')
    response = api.post('/api/tokens/buy', token=user.api_token)
    detail = assert_validation_error(response)
    assert detail[0]['loc'] == ['body']


def test_buy_tokens_without_eth_reverts_simulation(api, rpc, new_user):
    user = new_user('broke', fund_eth='0')
    response = api.post('/api/tokens/buy', body={'eth_amount': '0.1'}, token=user.api_token)
    assert_api_error(response, 502, message='simulation reverted', error_type='ChainError')
    assert 'Insufficient funds' in response.json()['error']
    assert _me(api, user)['balance_raw'] == '0'


@pytest.mark.parametrize('tx_hash', [
    '',
    '0x1234',
    'ab' * 32,            # missing 0x
    '0x' + 'a' * 63,      # too short
    '0x' + 'a' * 65,      # too long
])
def test_confirm_validates_tx_hash(api, tx_hash):
    response = api.post('/api/tasks/confirm', body={'tx_hash': tx_hash})
    detail = assert_validation_error(response)
    assert detail[0]['loc'] == ['body', 'tx_hash']


def test_direct_raw_purchase_and_confirm_without_backend_payload(api, rpc, new_user):
    """Confirm also works for transactions built entirely outside the backend."""
    user = new_user('rawbuy')
    info = api.get('/api/info').json()
    tx_hash = send_raw_contract_tx(
        rpc, user.private_key,
        to=info['contracts']['token'], data=BUY_SELECTOR, value=10 ** 16, gas=200_000,  # 0.01 ETH -> 100 COLLAB
    )
    receipt = rpc.wait_success(tx_hash)
    confirm = api.post('/api/tasks/confirm', body={'tx_hash': tx_hash})
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()['gas_used'] == int(receipt['gasUsed'], 16)
    assert _me(api, user)['balance'] == '100'
