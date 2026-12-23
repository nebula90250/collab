"""E2E: event log indexing, indexer sync/import endpoints and DB import."""

import uuid

import pytest
from eth_account import Account

from helpers import (
    BUY_SELECTOR,
    ZERO_ADDRESS,
    accept_task,
    allowance_raw,
    contract_balance_raw,
    create_task,
    encode_approve,
    encode_create_task_data,
    events_for,
    find_task_by_title,
    fund_wallet,
    get_task,
    list_all_tasks,
    register_user,
    send_raw_contract_tx,
    tokens_to_raw,
    unique_title,
)

pytestmark = pytest.mark.integration

KNOWN_EVENTS = {
    'TaskCreated', 'Workflow', 'TaskAccepted', 'TaskPaid',
    'TaskCancelled', 'TimeoutClaimed', 'Transfer',
}


def test_indexer_sync_and_import_endpoints(api, rpc):
    assert api.get('/api/indexer/sync').status_code == 405
    assert api.get('/api/indexer/import-tasks').status_code == 405

    head_before = rpc.block_number()
    first = api.post('/api/indexer/sync')
    assert first.status_code == 200, first.text
    body = first.json()
    assert set(body) == {'block_number'}
    assert isinstance(body['block_number'], int)
    assert body['block_number'] >= head_before
    assert body['block_number'] <= rpc.block_number()

    second = api.post('/api/indexer/sync')
    assert second.status_code == 200
    assert second.json()['block_number'] >= body['block_number']

    imported = api.post('/api/indexer/import-tasks')
    assert imported.status_code == 200, imported.text
    assert imported.json() == {'status': 'ok'}


def test_events_endpoint_shape_ordering_and_filters(api, rpc, customer):
    info = api.get('/api/info').json()
    response = api.get('/api/events')
    assert response.status_code == 200
    events = response.json()
    assert isinstance(events, list) and events
    assert len(events) <= 200

    for event in events:
        assert set(event) == {
            'event', 'contract', 'block_number', 'tx_hash',
            'task_id', 'payload', 'created_at',
        }
        assert event['event'] in KNOWN_EVENTS
        assert event['contract'] in (info['contracts']['token'], info['contracts']['escrow'])
        assert isinstance(event['block_number'], int) and event['block_number'] >= 0
        assert isinstance(event['tx_hash'], str) and len(event['tx_hash']) == 66
        assert event['tx_hash'].startswith('0x')
        assert event['task_id'] is None or isinstance(event['task_id'], int)
        assert isinstance(event['payload'], dict)
        assert event['created_at']

    # Newest blocks first.
    block_numbers = [event['block_number'] for event in events]
    assert block_numbers == sorted(block_numbers, reverse=True)

    # The customer fixture's buy transaction minted 1000 COLLAB: a token Transfer.
    mint = [
        event for event in events
        if event['event'] == 'Transfer'
        and event['contract'] == info['contracts']['token']
        and event['payload'].get('to') == customer.wallet_address
        and event['payload'].get('value') == tokens_to_raw('1000')
    ]
    assert len(mint) == 1, 'expected exactly one indexed mint Transfer for the fresh customer'
    mint_event = mint[0]
    assert mint_event['task_id'] is None
    assert mint_event['payload'] == {
        'from': ZERO_ADDRESS,
        'to': customer.wallet_address,
        'value': tokens_to_raw('1000'),
    }

    # Unknown task filter -> empty list.
    missing = api.get('/api/events', params={'task_id': 999999999})
    assert missing.status_code == 200
    assert missing.json() == []

    # Filter returns exactly the task-level events for our task.
    title = unique_title('Events')
    task, create_hash, _ = create_task(api, rpc, customer, title=title, amount='7', days=2)
    cid = task['on_chain_id']
    filtered = api.get('/api/events', params={'task_id': cid})
    assert filtered.status_code == 200
    task_events = filtered.json()
    assert [event['event'] for event in task_events] == ['TaskCreated']
    assert all(event['task_id'] == cid for event in task_events)
    assert task_events[0]['tx_hash'] == create_hash
    assert task_events[0]['payload']['customer'] == customer.wallet_address
    assert task_events[0]['payload']['amount'] == tokens_to_raw('7')
    assert task_events[0]['payload']['title'].endswith(title)
    assert task_events == events_for(api, cid)

    # Filter is typed as an integer.
    assert api.get('/api/events', params={'task_id': 'abc'}).status_code == 422


def test_sync_missing_tasks_imports_task_created_before_registration(api, rpc):
    info = api.get('/api/info').json()
    token = info['contracts']['token']
    escrow = info['contracts']['escrow']

    # 1) A wallet that is not registered on the platform yet.
    account = Account.create()
    wallet = account.address.lower()
    private_key = account.key.hex()
    fund_wallet(rpc, wallet, '1')

    # Buy 1000 COLLAB and pre-approve 30 for escrow using raw transactions only.
    buy_tx = send_raw_contract_tx(
        rpc, private_key, to=token, data=BUY_SELECTOR, value=10 ** 17, gas=200_000,
    )
    rpc.wait_success(buy_tx)
    assert contract_balance_raw(rpc, info, wallet) == tokens_to_raw('1000')

    approve_tx = send_raw_contract_tx(
        rpc, private_key, to=token, data=encode_approve(escrow, tokens_to_raw('30')),
    )
    rpc.wait_success(approve_tx)
    assert allowance_raw(rpc, info, wallet, escrow) == tokens_to_raw('30')

    title = unique_title('Imported')
    description = 'Создано до регистрации на платформе'
    create_tx = send_raw_contract_tx(
        rpc, private_key, to=escrow,
        data=encode_create_task_data(tokens_to_raw('30'), 86_400, title, description),
        gas=500_000,
    )
    create_receipt = rpc.wait_success(create_tx)
    create_block = int(create_receipt['blockNumber'], 16)

    # 2) Indexer pulls the logs, but cannot create a task for an unknown wallet.
    sync = api.post('/api/indexer/sync')
    assert sync.status_code == 200
    assert sync.json()['block_number'] >= create_block
    assert find_task_by_title(api, title) is None
    # Log was stored regardless and awaits the account.
    pending = [
        event for event in api.get('/api/events').json()
        if event['event'] == 'TaskCreated' and event['tx_hash'] == create_tx
    ]
    assert len(pending) == 1
    assert pending[0]['task_id'] is not None
    cid = pending[0]['task_id']
    assert pending[0]['block_number'] == create_block
    assert pending[0]['contract'] == escrow
    assert pending[0]['payload']['customer'] == wallet
    assert pending[0]['payload']['amount'] == tokens_to_raw('30')

    # 3) Register the wallet, then import tasks missing from the DB.
    username = f'imported_{uuid.uuid4().hex[:10]}'
    password = f'Pass-{uuid.uuid4().hex[:12]}'
    registered = api.post('/api/auth/register', body={
        'username': username, 'password': password, 'wallet_address': account.address,
    })
    assert registered.status_code == 201, registered.text
    user_token = registered.json()['api_token']

    # The log itself does not create the task retroactively during sync; import does.
    assert find_task_by_title(api, title) is None
    imported = api.post('/api/indexer/import-tasks')
    assert imported.status_code == 200
    assert imported.json() == {'status': 'ok'}

    task = find_task_by_title(api, title)
    assert task is not None
    assert task['on_chain_id'] == cid
    assert task['customer_id'] == registered.json()['id']
    assert task['customer_wallet'] == wallet
    assert task['title'] == title
    assert task['description'] == description
    assert task['amount'] == '30.000000000000000000'
    assert task['amount_raw'] == str(tokens_to_raw('30'))
    assert task['amount_formatted'] == '30'
    assert task['status'] == 'open'
    assert task['freelancer_wallet'] is None
    # Imported from contract state: the creation tx hash is not part of getTask().
    assert task['create_tx_hash'] is None
    assert task['accept_tx_hash'] is None
    assert task['settle_tx_hash'] is None
    assert task['created_at'] is not None
    assert task['accepted_at'] is None
    assert task['finished_at'] is None

    detail = get_task(api, task['id'])
    assert detail['history'] == []
    oc = detail['on_chain']
    assert oc['customer'] == wallet
    assert oc['freelancer'] == ZERO_ADDRESS
    assert oc['amount'] == tokens_to_raw('30')
    assert oc['balance'] == tokens_to_raw('30')
    assert oc['status'] == 'open'
    assert oc['title'] == title
    assert oc['description'] == description
    assert oc['deliveryPeriod'] == 86_400
    assert oc['createdAt'] > 0
    assert oc['deadline'] == 0

    me = api.get('/api/users/me', token=user_token).json()
    assert me['balance'] == '970'
    assert me['balance_raw'] == str(tokens_to_raw('970'))
    assert me['is_arbiter'] is False

    # The earlier TaskCreated event is now visible through the task filter.
    events = events_for(api, cid)
    assert [event['event'] for event in events] == ['TaskCreated']
    assert events[0]['tx_hash'] == create_tx
    assert events[0]['payload']['title'].endswith(title)

    # 4) Repeating sync/import is idempotent: no duplicate rows, logs or tasks.
    assert api.post('/api/indexer/sync').status_code == 200
    assert api.post('/api/indexer/import-tasks').status_code == 200
    assert api.post('/api/indexer/import-tasks').status_code == 200
    matching = [item for item in list_all_tasks(api) if item['title'] == title]
    assert len(matching) == 1
    assert matching[0]['id'] == task['id']
    assert events_for(api, cid) == events

    # The imported task can be accepted normally by a freelancer.
    freelancer = register_user(api, rpc, prefix='impfree')
    accept_task(api, rpc, task['id'], freelancer)
    updated = get_task(api, task['id'])
    assert updated['status'] == 'in_progress'
    assert updated['freelancer_wallet'] == freelancer.wallet_address
    assert [event['event'] for event in events_for(api, cid)] == ['TaskAccepted', 'TaskCreated']


def test_repeated_sync_does_not_duplicate_events(api, rpc, customer):
    task, create_hash, _ = create_task(api, rpc, customer, amount='8', days=2)
    cid = task['on_chain_id']
    before = events_for(api, cid)
    assert [event['event'] for event in before] == ['TaskCreated']

    for _ in range(3):
        assert api.post('/api/indexer/sync').status_code == 200
        assert api.post('/api/indexer/import-tasks').status_code == 200

    after = events_for(api, cid)
    assert after == before
    matching = [item for item in list_all_tasks(api) if item['title'] == task['title']]
    assert len(matching) == 1
    # Event payload and block metadata stay intact.
    assert after[0]['tx_hash'] == create_hash
    assert after[0]['block_number'] == int(rpc.wait_success(create_hash)['blockNumber'], 16)
