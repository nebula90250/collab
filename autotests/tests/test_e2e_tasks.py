"""E2E: task creation (approval step + createTask), escrow balances and listing."""

from decimal import Decimal
import time

import pytest
from eth_abi import encode

from helpers import (
    APPROVE_SELECTOR,
    CANCEL_TASK_SELECTOR,
    CREATE_TASK_SELECTOR,
    ZERO_ADDRESS,
    address_word,
    allowance_raw,
    assert_api_error,
    assert_tx,
    assert_validation_error,
    contract_balance_raw,
    create_task,
    events_for,
    find_task_by_title,
    get_task,
    list_all_tasks,
    post_and_send,
    send_raw_contract_tx,
    send_signed,
    unique_title,
    word,
)

pytestmark = pytest.mark.integration

ESCROW_ABI_TUPLE = ['uint128', 'uint64', 'string', 'string']


def _me(api, user) -> dict:
    response = api.get('/api/users/me', token=user.api_token)
    assert response.status_code == 200, response.text
    return response.json()


def _escrow_balance(rpc, info) -> int:
    return contract_balance_raw(rpc, info, info['contracts']['escrow'])


def test_create_task_approval_step_then_indexed_task(api, rpc, customer):
    info = api.get('/api/info').json()
    token = info['contracts']['token']
    escrow = info['contracts']['escrow']
    escrow_before = _escrow_balance(rpc, info)

    title = unique_title('Create')
    description = 'Нужен адаптивный дизайн карточки товара'
    amount = '100'
    amount_raw = 100 * 10 ** 18
    days = 3
    body = {
        'title': title,
        'description': description,
        'amount': amount,
        'delivery_period_days': days,
    }

    # 1) First call: no allowance yet -> two-step approval payload without create tx.
    first = api.post('/api/tasks', body=body, token=customer.api_token)
    assert first.status_code == 201, first.text
    payload = first.json()
    assert payload['requires_signature'] is True
    assert set(payload) == {'requires_signature', 'steps', 'note'}
    assert [step['step'] for step in payload['steps']] == ['approve', 'create']
    assert payload['steps'][1]['transaction'] is None
    assert 'approve' in payload['note'] and 'COLLAB' in payload['note']
    approve_tx = payload['steps'][0]['transaction']
    assert_tx(approve_tx, sender=customer, to=token)
    assert approve_tx['data'] == APPROVE_SELECTOR + address_word(escrow) + word(amount_raw)
    assert f"calldata: {approve_tx['data']}" in approve_tx['signatureMessage']

    # No task has been created by the first call.
    assert find_task_by_title(api, title) is None
    assert _me(api, customer)['balance'] == '1000'

    # 2) Sign & confirm the approve transaction.
    approve_result = send_signed(api, rpc, customer, approve_tx)
    assert approve_result.confirm is not None
    receipt = approve_result.receipt
    assert approve_result.confirm == {
        'tx_hash': approve_result.tx_hash,
        'block_number': int(receipt['blockNumber'], 16),
        'gas_used': int(receipt['gasUsed'], 16),
    }
    assert allowance_raw(rpc, info, customer.wallet_address, escrow) == amount_raw
    assert _me(api, customer)['balance'] == '1000'
    assert find_task_by_title(api, title) is None

    # 3) Second call: allowance is sufficient -> a single createTask transaction.
    second = api.post('/api/tasks', body=body, token=customer.api_token)
    assert second.status_code == 201, second.text
    payload = second.json()
    assert payload['requires_signature'] is True
    assert set(payload) == {'requires_signature', 'transaction'}
    create_tx_payload = payload['transaction']
    assert_tx(create_tx_payload, sender=customer, to=escrow)
    assert create_tx_payload['data'].startswith(CREATE_TASK_SELECTOR)
    assert create_tx_payload['data'] == CREATE_TASK_SELECTOR + encode_create_task_args(
        amount_raw, days * 86_400, title, description,
    )

    create_result = send_signed(api, rpc, customer, create_tx_payload)
    create_hash = create_result.tx_hash

    # 4) Indexed task row.
    task = find_task_by_title(api, title)
    assert task is not None
    assert isinstance(task['id'], int) and task['id'] > 0
    assert isinstance(task['on_chain_id'], int) and task['on_chain_id'] > 0
    assert task['customer_id'] == customer.id
    assert task['customer_wallet'] == customer.wallet_address
    assert task['title'] == title
    assert task['description'] == description
    assert task['amount'] == '100.000000000000000000'
    assert task['amount_raw'] == str(amount_raw)
    assert task['amount_formatted'] == '100'
    assert task['status'] == 'open'
    assert task['freelancer_wallet'] is None
    assert task['create_tx_hash'] == create_hash
    assert task['accept_tx_hash'] is None
    assert task['settle_tx_hash'] is None
    assert task['created_at'] is not None
    assert task['accepted_at'] is None
    assert task['finished_at'] is None

    # 5) Token moved from the customer's wallet into escrow.
    assert _me(api, customer)['balance'] == '900'
    assert _me(api, customer)['balance_raw'] == str(900 * 10 ** 18)
    assert contract_balance_raw(rpc, info, customer.wallet_address) == 900 * 10 ** 18
    assert _escrow_balance(rpc, info) == escrow_before + amount_raw
    assert allowance_raw(rpc, info, customer.wallet_address, escrow) == 0

    # 6) Live on-chain view + history.
    detail = get_task(api, task['id'])
    assert detail['history'] == []
    assert 'paid' not in detail and 'refund' not in detail
    on_chain = detail['on_chain']
    assert on_chain['customer'] == customer.wallet_address
    assert on_chain['freelancer'] == ZERO_ADDRESS
    assert on_chain['amount'] == amount_raw
    assert on_chain['balance'] == amount_raw
    assert on_chain['createdAt'] > 0
    assert on_chain['acceptedAt'] == 0
    assert on_chain['deliveryPeriod'] == days * 86_400
    assert on_chain['status'] == 'open'
    assert on_chain['deadline'] == 0
    assert on_chain['title'] == title
    assert on_chain['description'] == description
    assert on_chain['amount_formatted'] == '100'
    assert on_chain['balance_formatted'] == '100'

    # 7) Chain event indexed once, attributed to this task.
    events = events_for(api, task['on_chain_id'])
    assert [event['event'] for event in events] == ['TaskCreated']
    event = events[0]
    assert event['contract'] == escrow
    assert event['tx_hash'] == create_hash
    assert event['block_number'] == create_result.confirm['block_number']
    assert event['task_id'] == task['on_chain_id']
    assert event['created_at'] is not None
    assert event['payload']['customer'] == customer.wallet_address
    assert event['payload']['amount'] == amount_raw
    # The decoder may keep a leading length byte; the title must still be present.
    assert event['payload']['title'].endswith(title)


def encode_create_task_args(amount_raw: int, period_seconds: int, title: str, description: str) -> str:
    return encode(ESCROW_ABI_TUPLE, [amount_raw, period_seconds, title, description]).hex()


def test_create_task_single_step_with_preexisting_allowance_and_boundaries(api, rpc, customer):
    info = api.get('/api/info').json()
    token = info['contracts']['token']
    escrow = info['contracts']['escrow']

    # Approve 500 COLLAB directly, bypassing the backend's approve step.
    approve_hash = send_raw_contract_tx(
        rpc, customer.private_key, to=token,
        data=APPROVE_SELECTOR + address_word(escrow) + word(500 * 10 ** 18),
    )
    assert approve_hash.startswith('0x')
    assert allowance_raw(rpc, info, customer.wallet_address, escrow) == 500 * 10 ** 18

    # 20 COLLAB -> direct single transaction, allowance 480 left.
    title_a = unique_title('DirectA')
    body_a = {'title': title_a, 'amount': '20', 'delivery_period_days': 2}
    first = api.post('/api/tasks', body=body_a, token=customer.api_token)
    assert first.status_code == 201
    payload_a = first.json()
    assert set(payload_a) == {'requires_signature', 'transaction'}
    assert payload_a['transaction']['data'].startswith(CREATE_TASK_SELECTOR)
    send_signed(api, rpc, customer, payload_a['transaction'])
    task_a = find_task_by_title(api, title_a)
    assert task_a is not None and task_a['status'] == 'open'
    assert task_a['amount_formatted'] == '20'
    assert _me(api, customer)['balance'] == '980'
    assert allowance_raw(rpc, info, customer.wallet_address, escrow) == 480 * 10 ** 18

    # 10 COLLAB -> still single transaction, allowance 470 left.
    title_b = unique_title('DirectB')
    body_b = {'title': title_b, 'amount': '10', 'delivery_period_days': 2}
    second = api.post('/api/tasks', body=body_b, token=customer.api_token)
    assert second.status_code == 201
    payload_b = second.json()
    assert set(payload_b) == {'requires_signature', 'transaction'}
    send_signed(api, rpc, customer, payload_b['transaction'])
    assert find_task_by_title(api, title_b) is not None
    assert _me(api, customer)['balance'] == '970'
    assert allowance_raw(rpc, info, customer.wallet_address, escrow) == 470 * 10 ** 18

    # 480 COLLAB -> allowance (470) is too low: approval step is required again.
    title_c = unique_title('DirectC')
    body_c = {'title': title_c, 'amount': '480', 'delivery_period_days': 2}
    third = api.post('/api/tasks', body=body_c, token=customer.api_token)
    assert third.status_code == 201
    payload_c = third.json()
    assert [step['step'] for step in payload_c['steps']] == ['approve', 'create']
    assert payload_c['steps'][0]['transaction']['data'] == (
        APPROVE_SELECTOR + address_word(escrow) + word(480 * 10 ** 18)
    )
    assert payload_c['steps'][1]['transaction'] is None

    # 470 COLLAB -> per contract allowance is only reduced on transfer, so this is direct.
    title_d = unique_title('DirectD')
    body_d = {'title': title_d, 'amount': '470', 'delivery_period_days': 2}
    fourth = api.post('/api/tasks', body=body_d, token=customer.api_token)
    assert fourth.status_code == 201
    assert set(fourth.json()) == {'requires_signature', 'transaction'}
    assert 'steps' not in fourth.json()
    # None of the unconfirmed transactions changed state.
    assert find_task_by_title(api, title_c) is None
    assert find_task_by_title(api, title_d) is None
    assert _me(api, customer)['balance'] == '970'
    assert allowance_raw(rpc, info, customer.wallet_address, escrow) == 470 * 10 ** 18


def test_create_task_without_tokens_reverts_after_approval(api, rpc, new_user):
    user = new_user('notokens')
    info = api.get('/api/info').json()
    title = unique_title('NoFunds')
    body = {'title': title, 'amount': '10', 'delivery_period_days': 1}

    first = api.post('/api/tasks', body=body, token=user.api_token)
    assert first.status_code == 201, first.text
    payload = first.json()
    assert [step['step'] for step in payload['steps']] == ['approve', 'create']
    assert_tx(payload['steps'][0]['transaction'], sender=user, to=info['contracts']['token'])
    send_signed(api, rpc, user, payload['steps'][0]['transaction'])

    second = api.post('/api/tasks', body=body, token=user.api_token)
    assert_api_error(second, 502, message='simulation reverted', error_type='ChainError')
    assert find_task_by_title(api, title) is None
    assert _me(api, user)['balance_raw'] == '0'


@pytest.mark.parametrize(('base', 'patch', 'field'), [
    ({'title': 'ab'}, {}, 'title'),
    ({'title': 'a' * 201}, {}, 'title'),
    ({'title': 'abc'}, {'title': None}, 'title'),
    ({'title': 'abc'}, {'amount': '0'}, 'amount'),
    ({'title': 'abc'}, {'amount': '-1'}, 'amount'),
    ({'title': 'abc'}, {'amount': '0.0000000000000000001'}, 'amount'),
    ({'title': 'abc'}, {'amount': '1' + '0' * 30}, 'amount'),
    ({'title': 'abc'}, {'amount': 'abc'}, 'amount'),
    ({'title': 'abc'}, {'amount': None}, 'amount'),
    ({'title': 'abc'}, {'delivery_period_days': 0}, 'delivery_period_days'),
    ({'title': 'abc'}, {'delivery_period_days': 366}, 'delivery_period_days'),
    ({'title': 'abc'}, {'description': 'd' * 5001}, 'description'),
])
def test_create_task_validation_422(api, customer, base, patch, field):
    body = {'title': 'abc', 'amount': '1', 'delivery_period_days': 7}
    body.update(base)
    body.update(patch)
    if patch.get(field) is None and field in patch:
        body.pop(field)
    response = api.post('/api/tasks', body=body, token=customer.api_token)
    detail = assert_validation_error(response)
    assert any(item['loc'][-1] == field for item in detail), detail
    assert _me(api, customer)['balance'] == '1000'  # nothing was created or spent


def test_create_task_validation_missing_required_fields(api, customer):
    response = api.post('/api/tasks', body={}, token=customer.api_token)
    detail = assert_validation_error(response)
    fields = {item['loc'][-1] for item in detail}
    assert {'title', 'amount'} <= fields

    response = api.post('/api/tasks', body={'title': 'Valid title'}, token=customer.api_token)
    detail = assert_validation_error(response)
    assert any(item['loc'][-1] == 'amount' for item in detail)


def test_create_task_accepts_boundary_values_without_sending(api, rpc, customer):
    valid_bodies = [
        {'title': 'abc', 'amount': '1', 'delivery_period_days': 1,
         'description': 'd' * 5000},
        {'title': 'a' * 200, 'amount': '0.000000000001', 'delivery_period_days': 365},
        {'title': 'Дизайн логотипа', 'amount': '12.5', 'delivery_period_days': 7},  # default description
        {'title': 'Emoji 🚀 title', 'amount': '0.1'},  # default delivery_period_days=7
    ]
    for body in valid_bodies:
        response = api.post('/api/tasks', body=body, token=customer.api_token)
        assert response.status_code == 201, f'{body}: {response.status_code} {response.text}'
        payload = response.json()
        # No allowance yet for these requests, so each returns the approval step.
        assert [step['step'] for step in payload['steps']] == ['approve', 'create']
    # Nothing was sent/broadcast: balance, allowance and task list are untouched.
    assert _me(api, customer)['balance'] == '1000'
    info = api.get('/api/info').json()
    assert allowance_raw(rpc, info, customer.wallet_address, info['contracts']['escrow']) == 0
    for body in valid_bodies:
        assert find_task_by_title(api, body['title']) is None


def test_list_tasks_filters_pagination_and_validation(api, rpc, customer):
    # created_at has second precision and the list is ordered only by it, so
    # wait across second boundaries to make newest-first order deterministic.
    time.sleep(1.05)
    open_title = unique_title('ListOpen')
    open_task, _, _ = create_task(
        api, rpc, customer, title=open_title, amount='5', days=2,
    )
    time.sleep(1.05)
    cancelled_title = unique_title('ListCancel')
    cancelled_task, _, _ = create_task(
        api, rpc, customer, title=cancelled_title, amount='6', days=2,
    )
    cancel_result, cancel_payload = post_and_send(
        api, rpc, customer, f"/api/tasks/{cancelled_task['id']}/cancel",
    )
    assert cancel_payload['transaction']['data'] == (
        CANCEL_TASK_SELECTOR + word(cancelled_task['on_chain_id'])
    )
    assert cancel_result.confirm is not None

    def listing(**params):
        response = api.get('/api/tasks', params=params)
        assert response.status_code == 200, response.text
        return response.json()

    open_ids = {task['id'] for task in listing(status='open', limit=200)}
    cancelled_ids = {task['id'] for task in listing(status='cancelled', limit=200)}
    assert open_task['id'] in open_ids and cancelled_task['id'] not in open_ids
    assert cancelled_task['id'] in cancelled_ids and open_task['id'] not in cancelled_ids
    assert open_ids.isdisjoint(cancelled_ids)
    # Every row in a filtered response has the requested status.
    assert all(task['status'] == 'open' for task in listing(status='open', limit=200))
    assert all(task['status'] == 'cancelled' for task in listing(status='cancelled', limit=200))

    all_tasks = list_all_tasks(api)
    assert [task['id'] for task in all_tasks].count(open_task['id']) == 1
    assert [task['id'] for task in all_tasks].count(cancelled_task['id']) == 1
    created = [task['created_at'] for task in all_tasks]
    assert created == sorted(created, reverse=True), 'list must be newest-first'
    open_index = next(i for i, task in enumerate(all_tasks) if task['id'] == open_task['id'])
    cancelled_index = next(i for i, task in enumerate(all_tasks) if task['id'] == cancelled_task['id'])
    assert cancelled_index < open_index  # cancelled task was created later

    # Pagination slices the same ordered list.
    page0 = listing(limit=1, offset=0)
    page1 = listing(limit=1, offset=1)
    assert len(page0) == len(page1) == 1
    assert page0[0]['id'] == all_tasks[0]['id']
    assert page1[0]['id'] == all_tasks[1]['id']
    assert page0[0]['id'] != page1[0]['id']
    assert listing(limit=1, offset=open_index)[0]['id'] == open_task['id']
    assert listing(limit=1, offset=cancelled_index)[0]['id'] == cancelled_task['id']
    # Offset past the end is an empty page, not an error.
    assert listing(limit=200, offset=len(all_tasks) + 100) == []

    for params in (
        {'status': 'nope'},
        {'status': 'OPEN'},  # exact enum value only
        {'limit': 0},
        {'limit': 201},
        {'limit': -1},
        {'limit': 'abc'},
        {'offset': -1},
        {'offset': 'abc'},
    ):
        response = api.get('/api/tasks', params=params)
        assert_validation_error(response)


def test_task_response_amount_formatting_is_exact(api, rpc, customer):
    task, _, _ = create_task(api, rpc, customer, title=unique_title('Fractions'), amount='0.000000000000000001', days=1)
    # `amount` is str(Decimal) as stored (which may use scientific notation for
    # tiny values); the formatted fields and raw integers are exact.
    assert Decimal(task['amount']) == Decimal('0.000000000000000001')
    assert task['amount_raw'] == '1'
    assert task['amount_formatted'] == '0.000000000000000001'
    detail = get_task(api, task['id'])
    assert detail['on_chain']['amount'] == 1
    assert detail['on_chain']['balance'] == 1
    assert detail['on_chain']['amount_formatted'] == '0.000000000000000001'
    assert detail['on_chain']['balance_formatted'] == '0.000000000000000001'
    assert _me(api, customer)['balance'] == '999.999999999999999999'
    # Take it back out of escrow via cancel so only this task's budget is locked.
    post_and_send(api, rpc, customer, f"/api/tasks/{task['id']}/cancel")
    assert _me(api, customer)['balance'] == '1000'
