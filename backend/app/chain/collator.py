"""Chain -> database collator.

Pulls `eth_getLogs` for the escrow and token contracts and applies the decoded events:

  TaskCreated      new task row (wallets that never registered are skipped; they are
                   picked up later by `sync_missing_tasks`)
  TaskAccepted     task -> in_progress, freelancer wallet set
  TaskPaid         task -> completed, notifications to customer + freelancer
  TaskCancelled    task -> cancelled
  TimeoutClaimed   task -> completed

Every raw log is stored exactly once (unique on tx_hash + log_index).
"""

import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.chain.abi import (
    EVENT_TOPICS,
    DecodedLog,
    decode_eth_call,
    decode_log,
)
from app.config import Settings
from app.chain.eth import EthClient
from app.errors import ChainError
from app.db.models import (
    ChainEventDataset,
    IndexerStateDataset,
    NotificationDataset,
    TaskDataset,
    TaskStatus,
    UserDataset,
)

log = logging.getLogger(__name__)


def fmt_tokens(raw: int, decimals: int) -> str:
    whole, frac = divmod(raw, 10 ** decimals)
    if frac:
        text = f'{whole}.{frac:0{decimals}d}'.rstrip('0')
    else:
        text = str(whole)
    return text.removesuffix('.')


def ts(raw: int) -> datetime | None:
    return datetime.fromtimestamp(raw, tz=timezone.utc) if raw else None


_sync_lock = asyncio.Lock()


class Collator:
    def __init__(self, session: AsyncSession, eth: EthClient, settings: Settings) -> None:
        self.session = session
        self.eth = eth
        self.settings = settings
        self.notices: list[NotificationDataset] = []

    # ------------------------------------------------------------------
    # Entry point used by both the background task and the HTTP endpoint
    # ------------------------------------------------------------------

    async def sync(self) -> int:
        async with _sync_lock:
            return await self._sync()

    async def _sync(self) -> int:
        if not self.settings.contracts_configured:
            raise ChainError('contracts are not configured (set TOKEN_ADDRESS / ESCROW_ADDRESS)')

        # Read first, write later: the background indexer and `confirm` can both call
        # `sync`, and if both read `last_block` before either commits they would both
        # insert the same logs (unique on tx_hash + log_index -> IntegrityError).
        state = await self._state()
        last_block = state.last_block
        head = await self.eth.block_number()

        raw_logs: list[dict] = []
        for block_from in range(last_block + 1, head + 1, self.settings.log_block_range):
            block_to = min(block_from + self.settings.log_block_range - 1, head)
            for address in (self.settings.escrow_address, self.settings.token_address):
                raw_logs.extend(await self.eth.get_logs(
                    address,
                    [[topic for topic in EVENT_TOPICS.values()]],
                    block_from,
                    block_to,
                ))

        # Only this read-to-commit section mutates the session; a concurrent run that read
        # the same `last_block` finds the rows already stored (`_handle_log` skips them).
        state = await self._state()
        for raw in raw_logs:
            await self._handle_log(raw)

        state.last_block = max(state.last_block, head)
        tasks_imported = state.tasks_imported
        await self.session.commit()
        await self._flush_notices()

        if not tasks_imported:
            # The background indexer and `confirm` may run `sync` concurrently; both may
            # see `tasks_imported == False`. Re-reading state after the commit keeps the
            # import from running twice (duplicate task rows).
            state = await self._state()
            if state.tasks_imported:
                return head
            await self.sync_missing_tasks()
            state.tasks_imported = True
            await self.session.commit()
        return head

    async def _state(self) -> IndexerStateDataset:
        state = await self.session.get(IndexerStateDataset, 1)
        if state is None:
            state = IndexerStateDataset(id=1, last_block=0, tasks_imported=False)
            self.session.add(state)
            await self.session.flush()
        return state

    # ------------------------------------------------------------------
    # Task import (tasks SQL has no row for, e.g. created before indexing)
    # ------------------------------------------------------------------

    async def sync_missing_tasks(self) -> None:
        count = await self.eth.call_uint256(
            self.settings.escrow_address, 'taskCount', [], []
        )
        known = set(
            (await self.session.scalars(select(TaskDataset.on_chain_id))).all()
        )
        for task_id in range(1, count + 1):
            if task_id in known:
                continue
            raw = await self.eth.call(
                self.settings.escrow_address, 'getTask', ['uint256'], [f'{task_id:064x}']
            )
            decoded = decode_eth_call(raw)
            if decoded['status'] == 'none':
                continue
            await self._import_task_from_chain(task_id, decoded)
        # The caller commits, so re-check before committing: a concurrent run
        # (background indexer vs. `confirm`) must not insert the same task twice.
        known = set(
            (await self.session.scalars(select(TaskDataset.on_chain_id))).all()
        )
        for obj in list(self.session.new):
            if isinstance(obj, TaskDataset) and obj.on_chain_id in known:
                self.session.expunge(obj)
        await self.session.commit()

    async def _import_task_from_chain(self, task_id: int, decoded: dict) -> None:
        customer = await self._user_by_wallet(decoded['customer'])
        if customer is None:
            return
        task = TaskDataset(
            on_chain_id=task_id,
            customer_id=customer.id,
            title=decoded['title'] or f'Task #{task_id}',
            description=decoded['description'],
            amount=self._amount(decoded['amount']),
            status=TaskStatus(decoded['status']),
            freelancer_wallet=decoded['freelancer'] if decoded['freelancer'] != '0x' + '0' * 40 else None,
            created_at=ts(decoded['createdAt']) or datetime.now(timezone.utc),
            accepted_at=ts(decoded['acceptedAt']),
        )
        self.session.add(task)

    # ------------------------------------------------------------------
    # Log handling
    # ------------------------------------------------------------------

    async def _handle_log(self, raw: dict) -> bool:
        decoded = decode_log(raw)
        if decoded is None:
            return False

        exists = await self.session.scalar(
            select(ChainEventDataset.id).where(
                ChainEventDataset.tx_hash == decoded.tx_hash,
                ChainEventDataset.log_index == decoded.log_index,
            )
        )
        if exists:
            return False

        event = ChainEventDataset(
            event_name=decoded.name,
            contract_address=decoded.data.get('log_address', ''),
            tx_hash=decoded.tx_hash,
            log_index=decoded.log_index,
            block_number=decoded.block_number,
            task_id=decoded.task_id,
            payload={k: v for k, v in decoded.data.items() if k != 'log_address'},
        )
        self.session.add(event)
        await self.session.flush()

        await self._apply(decoded, event)
        return True

    async def _apply(self, ev: DecodedLog, event: ChainEventDataset) -> None:
        if ev.name == 'Transfer':
            return  # token transfers are informational only

        task_id = ev.task_id
        if task_id is None:
            return

        task = await self.session.scalar(
            select(TaskDataset).where(TaskDataset.on_chain_id == task_id)
        )

        if ev.name == 'TaskCreated':
            if task is not None:
                return  # already imported (e.g. via sync_missing_tasks)
            customer = await self._user_by_wallet(ev.data.get('customer', ''))
            if customer is None:
                return  # unregistered wallet -> picked up by sync_missing_tasks
            raw = await self.eth.call(
                self.settings.escrow_address, 'getTask', ['uint256'], [f'{task_id:064x}']
            )
            onchain = decode_eth_call(raw)
            title = onchain['title']
            description = onchain['description']
            amount = onchain['amount']
            created_at = ts(onchain['createdAt'])
            self.session.add(TaskDataset(
                on_chain_id=task_id,
                customer_id=customer.id,
                title=(title or f'Task #{task_id}')[:200],
                description=description,
                amount=self._amount(amount),
                status=TaskStatus.OPEN,
                create_tx_hash=ev.tx_hash,
                created_at=created_at or datetime.now(timezone.utc),
            ))
            return

        if task is None:
            return

        if ev.name == 'TaskAccepted':
            task.status = TaskStatus.IN_PROGRESS
            task.freelancer_wallet = ev.data.get('freelancer')
            task.accept_tx_hash = ev.tx_hash
            task.accepted_at = datetime.now(timezone.utc)
            freelancer = await self._user_by_wallet(task.freelancer_wallet or '')
            if freelancer is not None:
                self.notices.append(NotificationDataset(
                    user_id=task.customer_id,
                    event_id=event.id,
                    message=f'Freelancer accepted your task #{task_id} "{task.title[:100]}".',
                ))
        elif ev.name == 'Workflow':
            task.status = TaskStatus(ev.data['stage'])
            label = {
                TaskStatus.SUBMITTED: 'Работа передана на проверку',
                TaskStatus.REVISION: 'Запрошена доработка',
                TaskStatus.DISPUTED: 'Открыт спор',
                TaskStatus.COMPLETED: 'Арбитр вынес решение',
            }[task.status]
            recipients = {task.customer_id}
            worker = await self._user_by_wallet(task.freelancer_wallet or '')
            if worker:
                recipients.add(worker.id)
            if task.status == TaskStatus.DISPUTED:
                address = await self.eth.call(self.settings.escrow_address, 'admin', [], [])
                arbiter = await self._user_by_wallet('0x' + address[-40:])
                if arbiter:
                    recipients.add(arbiter.id)
            for uid in recipients:
                self.notices.append(NotificationDataset(
                    user_id=uid, event_id=event.id, message=f'№{task_id} · {label}',
                ))
        elif ev.name == 'TaskPaid':
            task.status = TaskStatus.COMPLETED
            task.settle_tx_hash = ev.tx_hash
            task.finished_at = datetime.now(timezone.utc)
            paid = fmt_tokens(ev.data.get('paid', 0), self.settings.token_decimals)
            refund = fmt_tokens(ev.data.get('refund', 0), self.settings.token_decimals)
            released = f'{paid} COLLAB released to the freelancer'
            if ev.data.get('refund'):
                released += f' and {refund} COLLAB refunded'
            self.notices.append(NotificationDataset(
                user_id=task.customer_id,
                event_id=event.id,
                message=f'Task #{task_id} settled. {released}.',
            ))
            freelancer = await self._user_by_wallet(task.freelancer_wallet or '')
            if freelancer is not None:
                self.notices.append(NotificationDataset(
                    user_id=freelancer.id,
                    event_id=event.id,
                    message=f'You were paid {paid} COLLAB for task #{task_id} "{task.title[:100]}".',
                ))
        elif ev.name == 'TaskCancelled':
            task.status = TaskStatus.CANCELLED
            task.settle_tx_hash = ev.tx_hash
            task.finished_at = datetime.now(timezone.utc)
            self.notices.append(NotificationDataset(
                user_id=task.customer_id,
                event_id=event.id,
                message=f'Task #{task_id} was cancelled and refunded.',
            ))
        elif ev.name == 'TimeoutClaimed':
            task.status = TaskStatus.COMPLETED
            task.settle_tx_hash = ev.tx_hash
            task.finished_at = datetime.now(timezone.utc)
            freelancer = await self._user_by_wallet(task.freelancer_wallet or '')
            if freelancer is not None:
                self.notices.append(NotificationDataset(
                    user_id=freelancer.id,
                    event_id=event.id,
                    message=f'Review deadline passed for task #{task_id}; escrow claimed.',
                ))

        await self.session.flush()

    async def _flush_notices(self) -> None:
        if self.notices:
            self.session.add_all(self.notices)
            self.notices.clear()
            await self.session.commit()

    async def _user_by_wallet(self, wallet: str) -> UserDataset | None:
        if not wallet:
            return None
        return await self.session.scalar(
            select(UserDataset).where(UserDataset.wallet_address == wallet.lower())
        )

    def _amount(self, raw: int):
        from decimal import Decimal
        return Decimal(raw) / Decimal(10) ** self.settings.token_decimals


# re-exported so callers can import everything from one place
__all__ = ['Collator', 'fmt_tokens']
