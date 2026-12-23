"""E2E: full FreelanceEscrow workflow through the live backend + Anvil."""

import pytest
from eth_abi import decode

from helpers import (
    ACCEPT_TASK_SELECTOR,
    APPROVE_AND_PAY_SELECTOR,
    CANCEL_TASK_SELECTOR,
    CLAIM_AFTER_TIMEOUT_SELECTOR,
    OPEN_DISPUTE_SELECTOR,
    REQUEST_REVISION_SELECTOR,
    RESOLVE_DISPUTE_SELECTOR,
    SUBMIT_WORK_SELECTOR,
    ZERO_ADDRESS,
    accept_task,
    approve_task,
    assert_api_error,
    assert_tx,
    assert_validation_error,
    block_timestamp,
    create_task,
    events_for,
    find_task_by_title,
    get_task,
    notifications_for,
    notifications_messages,
    post_and_send,
    tokens_to_raw,
    unique_title,
    word,
    workflow_action,
)

pytestmark = pytest.mark.integration

REVIEW_PERIOD = 2 * 86_400
DAY = 86_400
ZERO_TOPIC = '0x' + '0' * 64


def _me(api, user) -> dict:
    response = api.get('/api/users/me', token=user.api_token)
    assert response.status_code == 200, response.text
    return response.json()


def _balance(api, user) -> str:
    return _me(api, user)['balance']


def _messages(api, user) -> list[str]:
    return notifications_messages(api, user)


def _post(api, user, task_id, action, body=None):
    return api.post(f'/api/tasks/{task_id}/{action}', body=body, token=user.api_token)


def _setup_accepted(api, rpc, customer, freelancer, *, amount='100', days=2, title=None):
    task, _, _ = create_task(api, rpc, customer, title=title or unique_title(), amount=amount, days=days)
    accept_result = accept_task(api, rpc, task['id'], freelancer)
    return task, accept_result


# ---------------------------------------------------------------------------
# Accept
# ---------------------------------------------------------------------------

def test_accept_task_flow_permissions_and_indexing(api, rpc, customer, freelancer, new_user, arbiter):
    info = api.get('/api/info').json()
    escrow = info['contracts']['escrow']
    other = new_user('other')
    title = unique_title('Accept')
    task, _, _ = create_task(api, rpc, customer, title=title, amount='40', days=2)
    cid = task['on_chain_id']

    # Customer cannot take their own task.
    response = _post(api, customer, task['id'], 'accept')
    assert_api_error(response, 409, message='you cannot take your own task', error_type='ConflictError')

    # The escrow admin (Anvil #0) is forbidden by the contract itself.
    response = _post(api, arbiter, task['id'], 'accept')
    assert_api_error(response, 502, message='simulation reverted', error_type='ChainError')
    assert 'Arbiter cannot trade' in response.json()['error']

    # Freelancer gets an unsigned acceptTask transaction.
    result, payload = post_and_send(api, rpc, freelancer, f"/api/tasks/{task['id']}/accept")
    assert payload['requires_signature'] is True
    assert set(payload) == {'requires_signature', 'transaction'}
    tx = payload['transaction']
    assert_tx(tx, sender=freelancer, to=escrow)
    assert tx['data'] == ACCEPT_TASK_SELECTOR + word(cid)
    assert tx['data'][10:] == word(cid)
    assert f"calldata: {tx['data']}" in tx['signatureMessage']

    detail = get_task(api, task['id'])
    assert detail['status'] == 'in_progress'
    assert detail['freelancer_wallet'] == freelancer.wallet_address
    assert detail['accept_tx_hash'] == result.tx_hash
    assert detail['accepted_at'] is not None
    assert detail['create_tx_hash'] == task['create_tx_hash']
    assert detail['finished_at'] is None
    assert detail['history'] == []
    assert 'paid' not in detail and 'refund' not in detail

    on_chain = detail['on_chain']
    assert on_chain['status'] == 'in_progress'
    assert on_chain['customer'] == customer.wallet_address
    assert on_chain['freelancer'] == freelancer.wallet_address
    assert on_chain['amount'] == tokens_to_raw('40')
    assert on_chain['balance'] == tokens_to_raw('40')
    assert on_chain['acceptedAt'] > 0
    assert on_chain['deliveryPeriod'] == 2 * DAY
    assert on_chain['deadline'] == on_chain['acceptedAt'] + 2 * DAY
    assert on_chain['title'] == title
    assert on_chain['amount_formatted'] == '40'
    assert on_chain['balance_formatted'] == '40'

    # Someone else can no longer take an in-progress task.
    response = _post(api, other, task['id'], 'accept')
    assert_api_error(
        response, 409,
        message='task is in_progress, only open tasks can be taken',
        error_type='ConflictError',
    )
    # Customer trying to accept again fails on the "own task" rule first.
    response = _post(api, customer, task['id'], 'accept')
    assert_api_error(response, 409, message='you cannot take your own task', error_type='ConflictError')

    # Events: TaskAccepted on top of TaskCreated.
    events = events_for(api, cid)
    assert [event['event'] for event in events] == ['TaskAccepted', 'TaskCreated']
    accepted_event = events[0]
    assert accepted_event['contract'] == escrow
    assert accepted_event['tx_hash'] == result.tx_hash
    assert accepted_event['block_number'] == result.confirm['block_number']
    assert accepted_event['task_id'] == cid
    assert accepted_event['payload'] == {'freelancer': freelancer.wallet_address}
    assert events[1]['tx_hash'] == task['create_tx_hash']
    assert events[1]['payload']['customer'] == customer.wallet_address
    assert events[1]['payload']['amount'] == tokens_to_raw('40')
    assert events[1]['payload']['title'].endswith(title)

    # Only the customer is notified about acceptance.
    assert _messages(api, customer) == [
        f'Freelancer accepted your task #{cid} "{title}".',
    ]
    assert notifications_for(api, freelancer) == []
    assert notifications_for(api, other) == []
    notification = notifications_for(api, customer)[0]
    assert set(notification) == {'id', 'message', 'is_read', 'created_at'}
    assert notification['is_read'] is False

    # Money is still in escrow, nobody was paid yet.
    assert _balance(api, customer) == '960'
    assert _balance(api, freelancer) == '0'


# ---------------------------------------------------------------------------
# Submit -> revision -> resubmit -> approve
# ---------------------------------------------------------------------------

def test_submit_revision_approve_full_payment(api, rpc, customer, freelancer, new_user, arbiter):
    info = api.get('/api/info').json()
    escrow = info['contracts']['escrow']
    other = new_user('other')
    title = unique_title('Flow')
    task, accept_result = _setup_accepted(api, rpc, customer, freelancer, amount='100', days=2, title=title)
    tid = task['id']
    cid = task['on_chain_id']
    accepted_at = get_task(api, tid)['on_chain']['acceptedAt']
    assert _balance(api, customer) == '900'
    assert _balance(api, freelancer) == '0'

    # --- submit permissions & validation ---------------------------------
    for actor in (customer, other):
        response = _post(api, actor, tid, 'submit', {'note': 'не мой таск'})
        assert_api_error(response, 403, message='Нет прав на это действие', error_type='ForbiddenError')
    for bad_note in ('', '   ', 'x' * 1001, 'bad\x00note'):
        response = _post(api, freelancer, tid, 'submit', {'note': bad_note})
        detail = assert_validation_error(response)
        assert any(item['loc'][-1] == 'note' for item in detail)
    assert assert_validation_error(_post(api, freelancer, tid, 'submit', {}))

    submit_note = 'Готово: результат по ссылке'
    submit_res, submit_payload = post_and_send(
        api, rpc, freelancer, f'/api/tasks/{tid}/submit', {'note': submit_note},
    )
    submit_tx = submit_payload['transaction']
    assert_tx(submit_tx, sender=freelancer, to=escrow)
    assert submit_tx['data'].startswith(SUBMIT_WORK_SELECTOR)
    assert decode(['uint256', 'string'], bytes.fromhex(submit_tx['data'][10:])) == (cid, submit_note)
    submit_block_ts = block_timestamp(rpc, int(submit_res.receipt['blockNumber'], 16))

    detail = get_task(api, tid)
    assert detail['status'] == 'submitted'
    oc = detail['on_chain']
    assert oc['status'] == 'submitted'
    assert oc['acceptedAt'] == accepted_at
    assert oc['deadline'] == submit_block_ts + REVIEW_PERIOD
    deadline_1 = oc['deadline']
    assert detail['history'] == [{
        'actor': freelancer.wallet_address,
        'stage': 'submitted',
        'deadline': deadline_1,
        'note': submit_note,
    }]
    assert _balance(api, customer) == '900' and _balance(api, freelancer) == '0'
    submitted_label = f'№{cid} · Работа передана на проверку'
    assert sorted(_messages(api, customer)) == sorted([
        f'Freelancer accepted your task #{cid} "{title}".', submitted_label,
    ])
    assert _messages(api, freelancer) == [submitted_label]

    # --- approve permissions & amount validation --------------------------
    for actor in (freelancer, other):
        response = _post(api, actor, tid, 'approve')
        assert_api_error(response, 403, message='only the customer of this task can do that', error_type='ForbiddenError')
    for bad_payment in ('0', '-1', 'abc'):
        response = _post(api, customer, tid, 'approve', {'pay_amount': bad_payment})
        assert assert_validation_error(response)
    for wrong_amount in ('99', '100.000000000000000001', '101', '0.5'):
        response = _post(api, customer, tid, 'approve', {'pay_amount': wrong_amount})
        assert_api_error(
            response, 409,
            message='approve requires full balance 100',
            error_type='ConflictError',
        )

    # --- request revision --------------------------------------------------
    response = _post(api, freelancer, tid, 'revision', {'note': 'я не заказчик'})
    assert_api_error(response, 403, message='Нет прав на это действие', error_type='ForbiddenError')
    response = _post(api, customer, tid, 'revision', {'note': ''})
    assert assert_validation_error(response)
    revision_note = 'Добавьте мобильную версию'
    revision_res, revision_payload = post_and_send(
        api, rpc, customer, f'/api/tasks/{tid}/revision', {'note': revision_note},
    )
    revision_tx = revision_payload['transaction']
    assert_tx(revision_tx, sender=customer, to=escrow)
    assert revision_tx['data'].startswith(REQUEST_REVISION_SELECTOR)
    assert decode(['uint256', 'string'], bytes.fromhex(revision_tx['data'][10:])) == (cid, revision_note)
    revision_block_ts = block_timestamp(rpc, int(revision_res.receipt['blockNumber'], 16))

    detail = get_task(api, tid)
    assert detail['status'] == 'revision'
    oc = detail['on_chain']
    assert oc['status'] == 'revision'
    assert oc['deadline'] == revision_block_ts + REVIEW_PERIOD
    deadline_2 = oc['deadline']
    assert detail['history'] == [
        {'actor': freelancer.wallet_address, 'stage': 'submitted', 'deadline': deadline_1, 'note': submit_note},
        {'actor': customer.wallet_address, 'stage': 'revision', 'deadline': deadline_2, 'note': revision_note},
    ]
    revision_label = f'№{cid} · Запрошена доработка'
    assert sorted(_messages(api, customer)) == sorted([
        f'Freelancer accepted your task #{cid} "{title}".', submitted_label, revision_label,
    ])
    assert sorted(_messages(api, freelancer)) == sorted([submitted_label, revision_label])

    # --- resubmit after revision ------------------------------------------
    resubmit_note = 'Готово v2: мобильная версия добавлена'
    resubmit_res, resubmit_payload = post_and_send(
        api, rpc, freelancer, f'/api/tasks/{tid}/submit', {'note': resubmit_note},
    )
    resubmit_tx = resubmit_payload['transaction']
    assert resubmit_tx['data'].startswith(SUBMIT_WORK_SELECTOR)
    assert decode(['uint256', 'string'], bytes.fromhex(resubmit_tx['data'][10:])) == (cid, resubmit_note)
    resubmit_block_ts = block_timestamp(rpc, int(resubmit_res.receipt['blockNumber'], 16))

    detail = get_task(api, tid)
    assert detail['status'] == 'submitted'
    oc = detail['on_chain']
    assert oc['deadline'] == resubmit_block_ts + REVIEW_PERIOD
    deadline_3 = oc['deadline']
    assert detail['history'] == [
        {'actor': freelancer.wallet_address, 'stage': 'submitted', 'deadline': deadline_1, 'note': submit_note},
        {'actor': customer.wallet_address, 'stage': 'revision', 'deadline': deadline_2, 'note': revision_note},
        {'actor': freelancer.wallet_address, 'stage': 'submitted', 'deadline': deadline_3, 'note': resubmit_note},
    ]
    assert sorted(_messages(api, customer)) == sorted([
        f'Freelancer accepted your task #{cid} "{title}".',
        submitted_label, revision_label, submitted_label,
    ])
    assert sorted(_messages(api, freelancer)) == sorted([
        submitted_label, revision_label, submitted_label,
    ])

    # --- approve & full payout (no body => full escrow balance) -----------
    approve_res, approve_payload = approve_task(api, rpc, tid, customer)
    approve_tx = approve_payload['transaction']
    assert_tx(approve_tx, sender=customer, to=escrow)
    assert approve_tx['data'] == APPROVE_AND_PAY_SELECTOR + word(cid) + word(tokens_to_raw('100'))
    assert f"calldata: {approve_tx['data']}" in approve_tx['signatureMessage']

    detail = get_task(api, tid)
    assert detail['status'] == 'completed'
    assert detail['paid'] == '100'
    assert detail['refund'] == '0'
    assert detail['settle_tx_hash'] == approve_res.tx_hash
    assert detail['finished_at'] is not None
    assert detail['freelancer_wallet'] == freelancer.wallet_address
    oc = detail['on_chain']
    assert oc['status'] == 'completed'
    assert oc['amount'] == tokens_to_raw('100')
    assert oc['balance'] == 0
    assert oc['deadline'] == 0
    assert oc['amount_formatted'] == '100'
    assert oc['balance_formatted'] == '0'
    assert detail['history'] == [
        {'actor': freelancer.wallet_address, 'stage': 'submitted', 'deadline': deadline_1, 'note': submit_note},
        {'actor': customer.wallet_address, 'stage': 'revision', 'deadline': deadline_2, 'note': revision_note},
        {'actor': freelancer.wallet_address, 'stage': 'submitted', 'deadline': deadline_3, 'note': resubmit_note},
    ]

    # Balances: customer paid exactly the escrowed 100, freelancer received all of it.
    assert _balance(api, customer) == '900'
    assert _me(api, customer)['balance_raw'] == str(tokens_to_raw('900'))
    assert _balance(api, freelancer) == '100'
    assert _me(api, freelancer)['balance_raw'] == str(tokens_to_raw('100'))

    # Events, newest first.
    events = events_for(api, cid)
    assert [event['event'] for event in events] == [
        'TaskPaid', 'Workflow', 'Workflow', 'Workflow', 'TaskAccepted', 'TaskCreated',
    ]
    paid_event = events[0]
    assert paid_event['contract'] == escrow
    assert paid_event['tx_hash'] == approve_res.tx_hash
    assert paid_event['block_number'] == approve_res.confirm['block_number']
    assert paid_event['task_id'] == cid
    assert paid_event['payload'] == {
        'actor': freelancer.wallet_address,
        'paid': tokens_to_raw('100'),
        'refund': 0,
    }
    assert [event['payload']['stage'] for event in events[1:4]] == ['submitted', 'revision', 'submitted']
    assert [event['payload']['actor'] for event in events[1:4]] == [
        freelancer.wallet_address, customer.wallet_address, freelancer.wallet_address,
    ]
    assert [event['payload']['note'] for event in events[1:4]] == [resubmit_note, revision_note, submit_note]
    assert events[1]['payload']['deadline'] == deadline_3
    assert events[2]['payload']['deadline'] == deadline_2
    assert events[3]['payload']['deadline'] == deadline_1

    # Final notifications.
    customer_msgs = _messages(api, customer)
    freelancer_msgs = _messages(api, freelancer)
    assert sorted(customer_msgs) == sorted([
        f'Freelancer accepted your task #{cid} "{title}".',
        submitted_label, revision_label, submitted_label,
        f'Task #{cid} settled. 100 COLLAB released to the freelancer.',
    ])
    assert sorted(freelancer_msgs) == sorted([
        submitted_label, revision_label, submitted_label,
        f'You were paid 100 COLLAB for task #{cid} "{title}".',
    ])
    for item in notifications_for(api, customer) + notifications_for(api, freelancer):
        assert item['is_read'] is False
        assert item['created_at']

    # --- terminal task refuses every further action ------------------------
    response = _post(api, customer, tid, 'approve')
    assert_api_error(
        response, 409,
        message='task is completed, only submitted tasks can be approved',
        error_type='ConflictError',
    )
    response = _post(api, customer, tid, 'cancel')
    assert_api_error(response, 409, message='task is completed', error_type='ConflictError')
    for actor, action, body in (
        (freelancer, 'submit', {'note': 'ещё раз'}),
        (customer, 'revision', {'note': 'ещё раз'}),
        (customer, 'dispute', {'note': 'ещё раз'}),
        (freelancer, 'dispute', {'note': 'ещё раз'}),
    ):
        response = _post(api, actor, tid, action, body)
        assert_api_error(response, 409, message='Обновите статус задания', error_type='ConflictError')
    for actor in (customer, freelancer):
        response = _post(api, actor, tid, 'resolve', {'note': 'ещё раз', 'pay_amount': '50'})
        assert_api_error(response, 403, message='Нет прав на это действие', error_type='ForbiddenError')
    response = _post(api, arbiter, tid, 'resolve', {'note': 'ещё раз', 'pay_amount': '50'})
    assert_api_error(response, 409, message='Обновите статус задания', error_type='ConflictError')
    response = _post(api, customer, tid, 'claim')
    assert_api_error(response, 409, message='task is completed', error_type='ConflictError')
    # Action validation happens before the handler.
    assert assert_validation_error(_post(api, freelancer, tid, 'submit', {'note': ''}))
    assert _balance(api, customer) == '900' and _balance(api, freelancer) == '100'


# ---------------------------------------------------------------------------
# Dispute & resolve
# ---------------------------------------------------------------------------

def test_dispute_and_partial_resolve_by_arbiter(api, rpc, customer, freelancer, new_user, arbiter):
    info = api.get('/api/info').json()
    escrow = info['contracts']['escrow']
    other = new_user('other')
    title = unique_title('Dispute')
    task, _ = _setup_accepted(api, rpc, customer, freelancer, amount='50', days=1, title=title)
    tid = task['id']
    cid = task['on_chain_id']
    submit_note = 'Результат готов'
    submit_res = workflow_action(api, rpc, tid, 'submit', freelancer, note=submit_note)
    submit_ts = block_timestamp(rpc, int(submit_res.receipt['blockNumber'], 16))
    submit_deadline = submit_ts + REVIEW_PERIOD
    submitted_label = f'№{cid} · Работа передана на проверку'
    accept_msg = f'Freelancer accepted your task #{cid} "{title}".'

    # Non-parties cannot open a dispute.
    response = _post(api, other, tid, 'dispute', {'note': 'чужой спор'})
    assert_api_error(response, 403, message='Нет прав на это действие', error_type='ForbiddenError')
    # Invalid notes are rejected by the schema.
    for bad_note in ('', '   ', 'x' * 1001, 'bad\x00note'):
        assert assert_validation_error(_post(api, customer, tid, 'dispute', {'note': bad_note}))

    arbiter_before = set(_messages(api, arbiter))
    dispute_note = 'Результат не соответствует ТЗ'
    dispute_res, dispute_payload = post_and_send(
        api, rpc, customer, f'/api/tasks/{tid}/dispute', {'note': dispute_note},
    )
    dispute_tx = dispute_payload['transaction']
    assert_tx(dispute_tx, sender=customer, to=escrow)
    assert dispute_tx['data'].startswith(OPEN_DISPUTE_SELECTOR)
    assert decode(['uint256', 'string'], bytes.fromhex(dispute_tx['data'][10:])) == (cid, dispute_note)

    detail = get_task(api, tid)
    assert detail['status'] == 'disputed'
    assert detail['on_chain']['status'] == 'disputed'
    assert detail['on_chain']['deadline'] == 0
    assert detail['settle_tx_hash'] is None and detail['finished_at'] is None
    assert detail['history'] == [
        {'actor': freelancer.wallet_address, 'stage': 'submitted', 'deadline': submit_deadline, 'note': submit_note},
        {'actor': customer.wallet_address, 'stage': 'disputed', 'deadline': 0, 'note': dispute_note},
    ]
    dispute_label = f'№{cid} · Открыт спор'
    assert sorted(_messages(api, customer)) == sorted([accept_msg, submitted_label, dispute_label])
    assert sorted(_messages(api, freelancer)) == sorted([submitted_label, dispute_label])
    assert set(_messages(api, arbiter)) - arbiter_before == {dispute_label}
    assert _messages(api, other) == []
    # Funds are frozen in escrow while disputed.
    assert _balance(api, customer) == '950' and _balance(api, freelancer) == '0'

    # --- resolve validation & permissions ----------------------------------
    for actor in (customer, freelancer, other):
        response = _post(api, actor, tid, 'resolve', {'note': 'решение'})
        assert_api_error(response, 409, message='Укажите выплату в пределах бюджета', error_type='ConflictError')
        response = _post(api, actor, tid, 'resolve', {'note': 'решение', 'pay_amount': '10'})
        assert_api_error(response, 403, message='Нет прав на это действие', error_type='ForbiddenError')
    response = _post(api, arbiter, tid, 'resolve', {'note': 'решение'})
    assert_api_error(response, 409, message='Укажите выплату в пределах бюджета', error_type='ConflictError')
    for too_much in ('50.000000000000000001', '51', '1000'):
        response = _post(api, arbiter, tid, 'resolve', {'note': 'решение', 'pay_amount': too_much})
        assert_api_error(response, 409, message='Укажите выплату в пределах бюджета', error_type='ConflictError')
    for bad_payment in ('-1', 'abc', '0.0000000000000000001'):
        assert assert_validation_error(
            _post(api, arbiter, tid, 'resolve', {'note': 'решение', 'pay_amount': bad_payment})
        )
    for bad_note in ('', '   ', 'x' * 1001, 'bad\x00note'):
        assert assert_validation_error(
            _post(api, arbiter, tid, 'resolve', {'note': bad_note, 'pay_amount': '10'})
        )

    # --- partial payout: 20.5 to freelancer, 29.5 refunded ------------------
    resolve_note = 'Частичная выплата: работа выполнена наполовину'
    resolve_res, resolve_payload = post_and_send(
        api, rpc, arbiter, f'/api/tasks/{tid}/resolve',
        {'note': resolve_note, 'pay_amount': '20.5'},
    )
    resolve_tx = resolve_payload['transaction']
    assert_tx(resolve_tx, sender=arbiter, to=escrow)
    assert resolve_tx['data'].startswith(RESOLVE_DISPUTE_SELECTOR)
    assert decode(
        ['uint256', 'uint128', 'string'], bytes.fromhex(resolve_tx['data'][10:]),
    ) == (cid, tokens_to_raw('20.5'), resolve_note)

    detail = get_task(api, tid)
    assert detail['status'] == 'completed'
    assert detail['paid'] == '20.5'
    assert detail['refund'] == '29.5'
    assert detail['settle_tx_hash'] == resolve_res.tx_hash
    assert detail['finished_at'] is not None
    oc = detail['on_chain']
    assert oc['status'] == 'completed'
    assert oc['balance'] == 0
    assert oc['deadline'] == 0
    assert oc['amount_formatted'] == '50'
    assert oc['balance_formatted'] == '0'
    assert detail['history'] == [
        {'actor': freelancer.wallet_address, 'stage': 'submitted', 'deadline': submit_deadline, 'note': submit_note},
        {'actor': customer.wallet_address, 'stage': 'disputed', 'deadline': 0, 'note': dispute_note},
        {'actor': arbiter.wallet_address, 'stage': 'completed', 'deadline': 0, 'note': resolve_note},
    ]

    # 950 -> +29.5 refund = 979.5; freelancer 20.5
    assert _balance(api, customer) == '979.5'
    assert _me(api, customer)['balance_raw'] == str(tokens_to_raw('979.5'))
    assert _balance(api, freelancer) == '20.5'
    assert _me(api, freelancer)['balance_raw'] == str(tokens_to_raw('20.5'))
    assert _balance(api, arbiter) == '10000000'  # arbiter never trades or pays fees from tokens

    events = events_for(api, cid)
    assert [event['event'] for event in events] == [
        'TaskPaid', 'Workflow', 'Workflow', 'Workflow', 'TaskAccepted', 'TaskCreated',
    ]
    paid_event = events[0]
    assert paid_event['tx_hash'] == resolve_res.tx_hash
    assert paid_event['block_number'] == resolve_res.confirm['block_number']
    assert paid_event['contract'] == escrow
    assert paid_event['task_id'] == cid
    assert paid_event['payload'] == {
        'actor': freelancer.wallet_address,
        'paid': tokens_to_raw('20.5'),
        'refund': tokens_to_raw('29.5'),
    }
    assert events[1]['payload'] == {
        'actor': arbiter.wallet_address, 'stage': 'completed', 'deadline': 0, 'note': resolve_note,
    }
    assert events[2]['payload'] == {
        'actor': customer.wallet_address, 'stage': 'disputed', 'deadline': 0, 'note': dispute_note,
    }
    assert events[3]['payload']['stage'] == 'submitted'
    assert events[3]['payload']['note'] == submit_note

    settled_msg = f'Task #{cid} settled. 20.5 COLLAB released to the freelancer and 29.5 COLLAB refunded.'
    paid_msg = f'You were paid 20.5 COLLAB for task #{cid} "{title}".'
    decision_label = f'№{cid} · Арбитр вынес решение'
    assert sorted(_messages(api, customer)) == sorted([
        accept_msg, submitted_label, dispute_label, decision_label, settled_msg,
    ])
    assert sorted(_messages(api, freelancer)) == sorted([
        submitted_label, dispute_label, decision_label, paid_msg,
    ])
    # The arbiter gets the "dispute opened" notice, not the settlement notice.
    assert set(_messages(api, arbiter)) - arbiter_before == {dispute_label}

    # Resolving a completed task is refused.
    response = _post(api, arbiter, tid, 'resolve', {'note': 'ещё раз', 'pay_amount': '1'})
    assert_api_error(response, 409, message='Обновите статус задания', error_type='ConflictError')
    assert _balance(api, customer) == '979.5' and _balance(api, freelancer) == '20.5'


def test_dispute_from_revision_and_full_resolve(api, rpc, customer, freelancer, arbiter):
    info = api.get('/api/info').json()
    escrow = info['contracts']['escrow']
    title = unique_title('RevDispute')
    task, _ = _setup_accepted(api, rpc, customer, freelancer, amount='40', days=1, title=title)
    tid = task['id']
    cid = task['on_chain_id']
    workflow_action(api, rpc, tid, 'submit', freelancer, note='первая версия')
    workflow_action(api, rpc, tid, 'revision', customer, note='нужны правки')

    arbiter_before = set(_messages(api, arbiter))
    dispute_note = 'Правки не согласованы, нужен арбитр'
    dispute_res = workflow_action(api, rpc, tid, 'dispute', freelancer, note=dispute_note)

    detail = get_task(api, tid)
    assert detail['status'] == 'disputed'
    assert detail['on_chain']['deadline'] == 0
    assert [item['stage'] for item in detail['history']] == ['submitted', 'revision', 'disputed']
    assert detail['history'][-1] == {
        'actor': freelancer.wallet_address, 'stage': 'disputed', 'deadline': 0, 'note': dispute_note,
    }
    assert detail['history'][1]['actor'] == customer.wallet_address
    dispute_label = f'№{cid} · Открыт спор'
    assert set(_messages(api, arbiter)) - arbiter_before == {dispute_label}
    assert _balance(api, customer) == '960' and _balance(api, freelancer) == '0'

    # Full payout: paid == amount, refund == 0.
    resolve_note = 'Полная выплата исполнителю'
    resolve_res, resolve_payload = post_and_send(
        api, rpc, arbiter, f'/api/tasks/{tid}/resolve',
        {'note': resolve_note, 'pay_amount': '40'},
    )
    assert_tx(resolve_payload['transaction'], sender=arbiter, to=escrow)
    detail = get_task(api, tid)
    assert detail['status'] == 'completed'
    assert detail['paid'] == '40'
    assert detail['refund'] == '0'
    assert detail['settle_tx_hash'] == resolve_res.tx_hash
    assert detail['finished_at'] is not None
    assert [item['stage'] for item in detail['history']] == ['submitted', 'revision', 'disputed', 'completed']
    assert detail['history'][-1] == {
        'actor': arbiter.wallet_address, 'stage': 'completed', 'deadline': 0, 'note': resolve_note,
    }
    assert _balance(api, customer) == '960'
    assert _balance(api, freelancer) == '40'

    events = events_for(api, cid)
    assert [event['event'] for event in events] == [
        'TaskPaid', 'Workflow', 'Workflow', 'Workflow', 'Workflow', 'TaskAccepted', 'TaskCreated',
    ]
    assert events[0]['payload'] == {
        'actor': freelancer.wallet_address, 'paid': tokens_to_raw('40'), 'refund': 0,
    }
    assert [event['payload']['stage'] for event in events[1:5]] == [
        'completed', 'disputed', 'revision', 'submitted',
    ]
    assert [event['payload']['actor'] for event in events[1:5]] == [
        arbiter.wallet_address, freelancer.wallet_address, customer.wallet_address, freelancer.wallet_address,
    ]

    # No refund => the "and X COLLAB refunded" part must be omitted.
    settled_msg = f'Task #{cid} settled. 40 COLLAB released to the freelancer.'
    paid_msg = f'You were paid 40 COLLAB for task #{cid} "{title}".'
    customer_msgs = _messages(api, customer)
    assert settled_msg in customer_msgs
    assert all('refunded' not in msg for msg in customer_msgs)
    assert paid_msg in _messages(api, freelancer)
    assert set(_messages(api, arbiter)) - arbiter_before == {dispute_label}


def test_worker_can_dispute_from_in_progress_and_zero_payout(api, rpc, customer, freelancer, arbiter):
    title = unique_title('ZeroPay')
    task, _ = _setup_accepted(api, rpc, customer, freelancer, amount='30', days=1, title=title)
    tid = task['id']
    cid = task['on_chain_id']

    arbiter_before = set(_messages(api, arbiter))
    dispute_note = 'Не могу выполнить задачу'
    workflow_action(api, rpc, tid, 'dispute', freelancer, note=dispute_note)
    detail = get_task(api, tid)
    assert detail['status'] == 'disputed'
    assert detail['history'] == [{
        'actor': freelancer.wallet_address, 'stage': 'disputed', 'deadline': 0, 'note': dispute_note,
    }]
    dispute_label = f'№{cid} · Открыт спор'
    assert set(_messages(api, arbiter)) - arbiter_before == {dispute_label}
    assert _balance(api, customer) == '970' and _balance(api, freelancer) == '0'

    resolve_note = 'Возврат заказчику в полном объёме'
    resolve_res, resolve_payload = post_and_send(
        api, rpc, arbiter, f'/api/tasks/{tid}/resolve',
        {'note': resolve_note, 'pay_amount': '0'},
    )
    assert_tx(resolve_payload['transaction'], sender=arbiter, to=api.get('/api/info').json()['contracts']['escrow'])

    detail = get_task(api, tid)
    assert detail['status'] == 'completed'
    assert detail['paid'] == '0'
    assert detail['refund'] == '30'
    assert detail['settle_tx_hash'] == resolve_res.tx_hash
    assert detail['on_chain']['status'] == 'completed'
    assert detail['on_chain']['balance'] == 0
    assert detail['on_chain']['deadline'] == 0
    assert _balance(api, customer) == '1000'
    assert _balance(api, freelancer) == '0'

    events = events_for(api, cid)
    assert [event['event'] for event in events] == [
        'TaskPaid', 'Workflow', 'Workflow', 'TaskAccepted', 'TaskCreated',
    ]
    assert events[0]['payload'] == {
        'actor': freelancer.wallet_address, 'paid': 0, 'refund': tokens_to_raw('30'),
    }
    assert events[1]['payload'] == {
        'actor': arbiter.wallet_address, 'stage': 'completed', 'deadline': 0, 'note': resolve_note,
    }
    assert events[2]['payload']['stage'] == 'disputed'

    customer_msgs = _messages(api, customer)
    assert f'Task #{cid} settled. 0 COLLAB released to the freelancer and 30 COLLAB refunded.' in customer_msgs
    assert f'You were paid 0 COLLAB for task #{cid} "{title}".' in _messages(api, freelancer)
    assert set(_messages(api, arbiter)) - arbiter_before == {dispute_label}


# ---------------------------------------------------------------------------
# Cancel & timeout claim
# ---------------------------------------------------------------------------

def test_accepted_task_cancel_before_and_after_delivery_deadline(api, rpc, customer, freelancer, new_user):
    info = api.get('/api/info').json()
    escrow = info['contracts']['escrow']
    other = new_user('other')
    title = unique_title('CancelAcc')
    task, _ = _setup_accepted(api, rpc, customer, freelancer, amount='25', days=1, title=title)
    tid = task['id']
    cid = task['on_chain_id']
    accept_msg = f'Freelancer accepted your task #{cid} "{title}".'
    assert _balance(api, customer) == '975'

    # Only the customer may cancel.
    for actor in (freelancer, other):
        response = _post(api, actor, tid, 'cancel')
        assert_api_error(response, 403, message='only the customer of this task can do that', error_type='ForbiddenError')

    # Before the delivery deadline the contract refuses with "Cannot cancel".
    response = _post(api, customer, tid, 'cancel')
    assert_api_error(response, 502, message='simulation reverted', error_type='ChainError')
    assert 'Cannot cancel' in response.json()['error']
    assert get_task(api, tid)['status'] == 'in_progress'
    assert _balance(api, customer) == '975'

    # Move chain time past the delivery deadline.
    rpc.increase_time(DAY + 5)

    result, payload = post_and_send(api, rpc, customer, f'/api/tasks/{tid}/cancel')
    tx = payload['transaction']
    assert_tx(tx, sender=customer, to=escrow)
    assert tx['data'] == CANCEL_TASK_SELECTOR + word(cid)

    detail = get_task(api, tid)
    assert detail['status'] == 'cancelled'
    assert detail['settle_tx_hash'] == result.tx_hash
    assert detail['finished_at'] is not None
    assert detail['freelancer_wallet'] == freelancer.wallet_address
    assert detail['history'] == []
    assert 'paid' not in detail and 'refund' not in detail
    oc = detail['on_chain']
    assert oc['status'] == 'cancelled'
    assert oc['balance'] == 0
    assert oc['amount'] == tokens_to_raw('25')
    assert oc['deadline'] == 0
    assert oc['balance_formatted'] == '0'

    # The budget is refunded in full.
    assert _balance(api, customer) == '1000'
    assert _me(api, customer)['balance_raw'] == str(tokens_to_raw('1000'))
    assert _balance(api, freelancer) == '0'

    events = events_for(api, cid)
    assert [event['event'] for event in events] == ['TaskCancelled', 'TaskAccepted', 'TaskCreated']
    cancelled_event = events[0]
    assert cancelled_event['contract'] == escrow
    assert cancelled_event['tx_hash'] == result.tx_hash
    assert cancelled_event['block_number'] == result.confirm['block_number']
    assert cancelled_event['payload'] == {
        'actor': customer.wallet_address, 'amount': tokens_to_raw('25'),
    }

    cancel_msg = f'Task #{cid} was cancelled and refunded.'
    assert sorted(_messages(api, customer)) == sorted([accept_msg, cancel_msg])
    assert _messages(api, freelancer) == []
    assert notifications_for(api, other) == []

    # Terminal state.
    response = _post(api, customer, tid, 'cancel')
    assert_api_error(response, 409, message='task is cancelled', error_type='ConflictError')
    response = _post(api, other, tid, 'accept')
    assert_api_error(response, 409, message='task is cancelled, only open tasks can be taken', error_type='ConflictError')
    response = _post(api, customer, tid, 'approve')
    assert_api_error(
        response, 409,
        message='task is cancelled, only submitted tasks can be approved',
        error_type='ConflictError',
    )


def test_cancel_open_task_immediately_and_permissions(api, rpc, customer, freelancer, new_user):
    other = new_user('other')
    title = unique_title('CancelOpen')
    task, _, _ = create_task(api, rpc, customer, title=title, amount='15', days=2)
    tid = task['id']
    cid = task['on_chain_id']
    assert _balance(api, customer) == '985'

    for actor in (freelancer, other):
        response = _post(api, actor, tid, 'cancel')
        assert_api_error(response, 403, message='only the customer of this task can do that', error_type='ForbiddenError')

    result, payload = post_and_send(api, rpc, customer, f'/api/tasks/{tid}/cancel')
    assert payload['transaction']['data'] == CANCEL_TASK_SELECTOR + word(cid)
    detail = get_task(api, tid)
    assert detail['status'] == 'cancelled'
    assert detail['settle_tx_hash'] == result.tx_hash
    assert detail['finished_at'] is not None
    assert detail['freelancer_wallet'] is None
    assert detail['on_chain']['status'] == 'cancelled'
    assert detail['on_chain']['balance'] == 0
    assert detail['on_chain']['deadline'] == 0
    assert detail['history'] == []
    assert _balance(api, customer) == '1000'

    assert [event['event'] for event in events_for(api, cid)] == ['TaskCancelled', 'TaskCreated']
    assert _messages(api, customer) == [f'Task #{cid} was cancelled and refunded.']
    assert _messages(api, freelancer) == []

    # Terminal state: no workflow action is possible on an open-cancelled task.
    response = _post(api, customer, tid, 'cancel')
    assert_api_error(response, 409, message='task is cancelled', error_type='ConflictError')
    response = _post(api, freelancer, tid, 'submit', {'note': 'попытка'})
    assert_api_error(response, 403, message='Нет прав на это действие', error_type='ForbiddenError')
    response = _post(api, customer, tid, 'dispute', {'note': 'попытка'})
    assert_api_error(response, 409, message='Обновите статус задания', error_type='ConflictError')
    response = _post(api, freelancer, tid, 'claim')
    assert_api_error(response, 409, message='task is cancelled', error_type='ConflictError')


def test_claim_after_review_timeout(api, rpc, customer, freelancer, new_user):
    info = api.get('/api/info').json()
    escrow = info['contracts']['escrow']
    other = new_user('other')
    title = unique_title('Claim')
    task, _ = _setup_accepted(api, rpc, customer, freelancer, amount='11', days=1, title=title)
    tid = task['id']
    cid = task['on_chain_id']
    accept_msg = f'Freelancer accepted your task #{cid} "{title}".'

    # Claim is only for submitted tasks.
    response = _post(api, freelancer, tid, 'claim')
    assert_api_error(response, 409, message='task is in_progress', error_type='ConflictError')

    submit_note = 'Сдал работу в срок'
    submit_res = workflow_action(api, rpc, tid, 'submit', freelancer, note=submit_note)
    submit_ts = block_timestamp(rpc, int(submit_res.receipt['blockNumber'], 16))
    submit_deadline = submit_ts + REVIEW_PERIOD
    submitted_label = f'№{cid} · Работа передана на проверку'

    # Only the assigned freelancer may call claim.
    for actor in (customer, other):
        response = _post(api, actor, tid, 'claim')
        assert_api_error(
            response, 403,
            message='only the assigned freelancer can claim after the deadline',
            error_type='ForbiddenError',
        )
    # Before the 48h review deadline the contract simulation reverts.
    response = _post(api, freelancer, tid, 'claim')
    assert_api_error(response, 502, message='simulation reverted', error_type='ChainError')
    assert get_task(api, tid)['status'] == 'submitted'
    assert _balance(api, freelancer) == '0'

    rpc.increase_time(REVIEW_PERIOD + 5)
    result, payload = post_and_send(api, rpc, freelancer, f'/api/tasks/{tid}/claim')
    tx = payload['transaction']
    assert_tx(tx, sender=freelancer, to=escrow)
    assert tx['data'] == CLAIM_AFTER_TIMEOUT_SELECTOR + word(cid)
    assert f"calldata: {tx['data']}" in tx['signatureMessage']

    detail = get_task(api, tid)
    assert detail['status'] == 'completed'
    assert detail['paid'] == '11'
    assert detail['refund'] == '0'
    assert detail['settle_tx_hash'] == result.tx_hash
    assert detail['finished_at'] is not None
    assert detail['history'] == [{
        'actor': freelancer.wallet_address, 'stage': 'submitted', 'deadline': submit_deadline, 'note': submit_note,
    }]
    oc = detail['on_chain']
    assert oc['status'] == 'completed'
    assert oc['balance'] == 0
    assert oc['deadline'] == 0
    assert oc['amount_formatted'] == '11'
    assert oc['balance_formatted'] == '0'

    assert _balance(api, customer) == '989'
    assert _balance(api, freelancer) == '11'
    assert _me(api, freelancer)['balance_raw'] == str(tokens_to_raw('11'))

    events = events_for(api, cid)
    assert [event['event'] for event in events] == [
        'TimeoutClaimed', 'Workflow', 'TaskAccepted', 'TaskCreated',
    ]
    claimed_event = events[0]
    assert claimed_event['contract'] == escrow
    assert claimed_event['tx_hash'] == result.tx_hash
    assert claimed_event['block_number'] == result.confirm['block_number']
    assert claimed_event['task_id'] == cid
    assert claimed_event['payload'] == {
        'actor': freelancer.wallet_address, 'amount': tokens_to_raw('11'),
    }
    assert events[1]['payload'] == {
        'actor': freelancer.wallet_address, 'stage': 'submitted', 'deadline': submit_deadline, 'note': submit_note,
    }

    # Only the freelancer gets the timeout notification; customer keeps the earlier two.
    assert sorted(_messages(api, freelancer)) == sorted([
        submitted_label,
        f'Review deadline passed for task #{cid}; escrow claimed.',
    ])
    assert sorted(_messages(api, customer)) == sorted([accept_msg, submitted_label])
    assert notifications_for(api, other) == []

    response = _post(api, freelancer, tid, 'claim')
    assert_api_error(response, 409, message='task is completed', error_type='ConflictError')
    assert _balance(api, customer) == '989' and _balance(api, freelancer) == '11'


# ---------------------------------------------------------------------------
# Expired deadlines & generic errors
# ---------------------------------------------------------------------------

def test_expired_delivery_and_review_deadlines(api, rpc, customer, freelancer):
    # --- delivery deadline: submitWork reverts after it ---------------------
    task_a, _ = _setup_accepted(api, rpc, customer, freelancer, amount='10', days=1)
    tid_a = task_a['id']
    rpc.increase_time(DAY + 5)
    response = _post(api, freelancer, tid_a, 'submit', {'note': 'слишком поздно'})
    assert_api_error(response, 502, message='simulation reverted', error_type='ChainError')
    assert 'Delivery expired' in response.json()['error']
    detail_a = get_task(api, tid_a)
    assert detail_a['status'] == 'in_progress'
    assert detail_a['history'] == []
    assert _balance(api, freelancer) == '0'

    # --- review deadline: revision & dispute revert after it ----------------
    title_b = unique_title('ReviewExpired')
    task_b, _ = _setup_accepted(api, rpc, customer, freelancer, amount='12', days=1, title=title_b)
    tid_b = task_b['id']
    submit_note = 'Сдал до истечения срока'
    workflow_action(api, rpc, tid_b, 'submit', freelancer, note=submit_note)
    rpc.increase_time(REVIEW_PERIOD + 5)

    for action in ('revision', 'dispute'):
        response = _post(api, customer, tid_b, action, {'note': 'просрочено'})
        assert_api_error(response, 502, message='simulation reverted', error_type='ChainError')
        assert 'Review expired' in response.json()['error'], response.json()

    detail_b = get_task(api, tid_b)
    assert detail_b['status'] == 'submitted'
    assert [item['stage'] for item in detail_b['history']] == ['submitted']
    assert detail_b['on_chain']['status'] == 'submitted'

    # The customer can still approve after the review window (approveAndPay
    # does not check the review deadline; only claim/timeout uses it).
    approve_res, _ = post_and_send(api, rpc, customer, f'/api/tasks/{tid_b}/approve')
    detail_b = get_task(api, tid_b)
    assert detail_b['status'] == 'completed'
    assert detail_b['paid'] == '12'
    assert detail_b['refund'] == '0'
    assert detail_b['settle_tx_hash'] == approve_res.tx_hash
    assert _balance(api, freelancer) == '12'


def test_workflow_route_errors(api, rpc, customer, freelancer):
    task, _, _ = create_task(api, rpc, customer, amount='5', days=2)
    tid = task['id']

    # Only the four workflow actions are accepted by the generic route.
    for action in ('unknown', 'delete', 'ACCEPT', 'submitWork'):
        response = _post(api, freelancer, tid, action, {'note': 'x'})
        detail = assert_validation_error(response)
        assert any(item['loc'][:2] == ['path', 'action'] for item in detail), detail

    for body in (None, {}, {'note': ''}, {'note': '   '}, {'note': 123}, {'note': 'x' * 1001}):
        response = _post(api, freelancer, tid, 'submit', body)
        assert_validation_error(response)

    response = _post(api, freelancer, 999999999, 'submit', {'note': 'x'})
    assert_api_error(response, 404, message='task 999999999 not found', error_type='NotFoundError')
    response = _post(api, freelancer, 'abc', 'submit', {'note': 'x'})
    assert_validation_error(response)

    for action in ('accept', 'approve', 'cancel', 'claim'):
        response = _post(api, freelancer, 999999999, action)
        assert_api_error(response, 404, message='task 999999999 not found', error_type='NotFoundError')

    # Workflow actions on an open task fail with the status check (or permission).
    response = _post(api, freelancer, tid, 'submit', {'note': 'ещё рано'})
    assert_api_error(response, 403, message='Нет прав на это действие', error_type='ForbiddenError')
    response = _post(api, customer, tid, 'approve')
    assert_api_error(
        response, 409,
        message='task is open, only submitted tasks can be approved',
        error_type='ConflictError',
    )
    response = _post(api, customer, tid, 'claim')
    assert_api_error(response, 409, message='task is open', error_type='ConflictError')
    # The task was not modified by any of the failed calls.
    detail = get_task(api, tid)
    assert detail['status'] == 'open'
    assert detail['history'] == []
    assert find_task_by_title(api, task['title'])['status'] == 'open'
