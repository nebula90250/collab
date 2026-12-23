import logging
from decimal import Decimal
from typing import Any, Literal

from dishka import FromDishka
from dishka.integrations.fastapi import DishkaRoute
from fastapi import APIRouter, Body, Depends, Query

from app.api.deps import get_current_user
from app.chain.collator import Collator, fmt_tokens
from app.chain.eth import EthClient
from app.config import Settings
from app.db.models import ChainEventDataset, NotificationDataset, TaskDataset, TaskStatus, UserDataset
from app.schemas import (
    ApproveRequest,
    BuyTokensRequest,
    ConfirmRequest,
    LoginRequest,
    RegisterRequest,
    TaskCreateRequest,
    WorkflowRequest,
)
from app.services.access import AccessService
from app.services.accounts import AccountService
from app.services.tasks import TaskService

log = logging.getLogger(__name__)

api = APIRouter(prefix='/api', route_class=DishkaRoute)


# ---------------------------------------------------------------------------
# Serialisers
# ---------------------------------------------------------------------------

def task_out(task: TaskDataset, settings: Settings) -> dict[str, Any]:
    decimals = settings.token_decimals
    raw = int(Decimal(task.amount).scaleb(decimals))
    return {
        'id': task.id,
        'on_chain_id': task.on_chain_id,
        'customer_id': task.customer_id,
        'customer_wallet': task.customer.wallet_address if task.customer else None,
        'title': task.title,
        'description': task.description,
        'amount': str(task.amount),
        'amount_raw': str(raw),
        'amount_formatted': fmt_tokens(raw, decimals),
        'status': task.status.value,
        'freelancer_wallet': task.freelancer_wallet,
        'create_tx_hash': task.create_tx_hash,
        'accept_tx_hash': task.accept_tx_hash,
        'settle_tx_hash': task.settle_tx_hash,
        'created_at': task.created_at.isoformat() if task.created_at else None,
        'accepted_at': task.accepted_at.isoformat() if task.accepted_at else None,
        'finished_at': task.finished_at.isoformat() if task.finished_at else None,
    }


def user_out(user: UserDataset, token: str | None = None) -> dict[str, Any]:
    payload = {'id': user.id, 'username': user.username, 'wallet_address': user.wallet_address}
    if token is not None:
        payload['api_token'] = token
    return payload


def notification_out(item: NotificationDataset) -> dict[str, Any]:
    return {
        'id': item.id,
        'message': item.message,
        'is_read': item.is_read,
        'created_at': item.created_at.isoformat() if item.created_at else None,
    }


def event_out(item: ChainEventDataset) -> dict[str, Any]:
    return {
        'event': item.event_name,
        'contract': item.contract_address,
        'block_number': item.block_number,
        'tx_hash': item.tx_hash,
        'task_id': item.task_id,
        'payload': item.payload,
        'created_at': item.created_at.isoformat() if item.created_at else None,
    }


# ---------------------------------------------------------------------------
# Meta
# ---------------------------------------------------------------------------

@api.get('/health')
async def health() -> dict:
    return {'status': 'ok'}


@api.get('/info')
async def info(settings: FromDishka[Settings], eth: FromDishka[EthClient]) -> dict[str, Any]:
    chain: dict[str, Any] = {'rpc_url': settings.rpc_url, 'chain_id': settings.chain_id, 'reachable': False}
    try:
        chain.update({
            'reachable': True,
            'block_number': await eth.block_number(),
            'node_chain_id': await eth.chain_id(),
        })
    except Exception as exc:  # noqa: BLE001 - /info must never fail
        chain['error'] = str(exc)

    return {
        'app': settings.app_name,
        'chain': chain,
        'contracts': {
            'token': settings.token_address,
            'escrow': settings.escrow_address,
            'token_decimals': settings.token_decimals,
        },
    }


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

@api.post('/auth/register', status_code=201)
async def register(payload: RegisterRequest, accounts: FromDishka[AccountService]) -> dict:
    user = await accounts.register(payload.username, payload.password, payload.wallet_address)
    return user_out(user, user.api_token)


@api.post('/auth/login')
async def login(payload: LoginRequest, accounts: FromDishka[AccountService]) -> dict:
    user = await accounts.login(payload.username, payload.password)
    return user_out(user, user.api_token)


@api.get('/users/me')
async def me(
    user: UserDataset = Depends(get_current_user),
    eth: FromDishka[EthClient] = None,
    settings: FromDishka[Settings] = None,
) -> dict:
    raw = await eth.call_uint256(
        settings.token_address,
        'balanceOf',
        ['address'],
        [user.wallet_address.removeprefix('0x').rjust(64, '0')],
    )
    return {
        **user_out(user),
        'is_arbiter': user.wallet_address == '0x' + (
            await eth.call(settings.escrow_address, 'admin', [], [])
        )[-40:].lower(),
        'balance': fmt_tokens(raw, settings.token_decimals),
        'balance_raw': str(raw),
    }


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------

@api.get('/tokens/price')
async def token_price(eth: FromDishka[EthClient], settings: FromDishka[Settings]) -> dict:
    price = await eth.call_uint256(settings.token_address, 'pricePerToken', [], [])
    return {'price_per_token_wei': str(price), 'price_per_token_eth': fmt_tokens(price, 18)}


@api.post('/tokens/buy')
async def buy_tokens(
    payload: BuyTokensRequest,
    user: UserDataset = Depends(get_current_user),
    tasks: FromDishka[TaskService] = None,
) -> dict:
    return await tasks.buy_tokens(user, payload.eth_amount)


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------

@api.get('/tasks')
async def list_tasks(
    access: FromDishka[AccessService],
    settings: FromDishka[Settings],
    status: TaskStatus | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[dict]:
    items = await access.list_tasks(status, limit, offset)
    return [task_out(task, settings) for task in items]


@api.get('/tasks/{task_id}')
async def get_task(
    task_id: int,
    access: FromDishka[AccessService],
    tasks: FromDishka[TaskService],
    settings: FromDishka[Settings],
) -> dict:
    task = await access.get_task(task_id)
    payload = task_out(task, settings)
    payload['history'] = []
    if task.on_chain_id is not None:
        for ev in reversed(await access.events(task.on_chain_id)):
            if ev.event_name == 'Workflow':
                payload['history'].append(ev.payload)
            if ev.event_name in ('TaskPaid', 'TimeoutClaimed'):
                payload['paid'] = fmt_tokens(ev.payload.get('paid', ev.payload.get('amount', 0)), settings.token_decimals)
                payload['refund'] = fmt_tokens(ev.payload.get('refund', 0), settings.token_decimals)
    try:
        payload['on_chain'] = await tasks.on_chain(task)
    except Exception as exc:  # noqa: BLE001
        payload['on_chain_error'] = str(exc)
    return payload


@api.post('/tasks', status_code=201)
async def create_task(
    payload: TaskCreateRequest,
    user: UserDataset = Depends(get_current_user),
    tasks: FromDishka[TaskService] = None,
) -> dict:
    return await tasks.create_task(
        user, payload.title, payload.description, payload.amount, payload.delivery_period_days,
    )


@api.post('/tasks/confirm')
async def confirm_tx(payload: ConfirmRequest, tasks: FromDishka[TaskService]) -> dict:
    """Wait for a signed tx to be mined, then re-index so the task state is fresh."""
    return await tasks.wait_for_tx(payload.tx_hash)


@api.post('/tasks/{task_id}/accept')
async def accept_task(
    task_id: int,
    user: UserDataset = Depends(get_current_user),
    access: FromDishka[AccessService] = None,
    tasks: FromDishka[TaskService] = None,
) -> dict:
    return await tasks.accept_task(user, await access.get_task(task_id))


@api.post('/tasks/{task_id}/approve')
async def approve_task(
    task_id: int,
    user: UserDataset = Depends(get_current_user),
    access: FromDishka[AccessService] = None,
    tasks: FromDishka[TaskService] = None,
    body: ApproveRequest | None = Body(default=None),
) -> dict:
    return await tasks.approve_task(user, await access.get_task(task_id), body.pay_amount if body else None)


@api.post('/tasks/{task_id}/cancel')
async def cancel_task(
    task_id: int,
    user: UserDataset = Depends(get_current_user),
    access: FromDishka[AccessService] = None,
    tasks: FromDishka[TaskService] = None,
) -> dict:
    return await tasks.cancel_task(user, await access.get_task(task_id))


@api.post('/tasks/{task_id}/claim')
async def claim_task(
    task_id: int,
    user: UserDataset = Depends(get_current_user),
    access: FromDishka[AccessService] = None,
    tasks: FromDishka[TaskService] = None,
) -> dict:
    return await tasks.claim_task(user, await access.get_task(task_id))


# ---------------------------------------------------------------------------
# Notifications / events / indexer
# ---------------------------------------------------------------------------

@api.post('/tasks/{task_id}/{action}')
async def workflow(
    task_id: int,
    action: Literal['submit', 'revision', 'dispute', 'resolve'],
    payload: WorkflowRequest,
    user: UserDataset = Depends(get_current_user),
    access: FromDishka[AccessService] = None,
    tasks: FromDishka[TaskService] = None,
) -> dict:
    task = await access.get_task(task_id)
    return await tasks.workflow(user, task, action, payload.note, payload.pay_amount)


@api.get('/notifications')
async def notifications(
    user: UserDataset = Depends(get_current_user),
    access: FromDishka[AccessService] = None,
) -> list[dict]:
    return [notification_out(item) for item in await access.notifications(user)]


@api.get('/events')
async def events(
    access: FromDishka[AccessService],
    task_id: int | None = Query(default=None),
) -> list[dict]:
    return [event_out(item) for item in await access.events(task_id)]


@api.post('/indexer/sync')
async def indexer_sync(collator: FromDishka[Collator]) -> dict:
    return {'block_number': await collator.sync()}


@api.post('/indexer/import-tasks')
async def indexer_import_tasks(collator: FromDishka[Collator]) -> dict:
    await collator.sync_missing_tasks()
    return {'status': 'ok'}
