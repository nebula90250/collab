"""Task lifecycle. State-changing endpoints never move money themselves; they return an
unsigned transaction, the client wallet signs & broadcasts it, then
`POST /api/tasks/confirm` makes the server wait for the receipt and re-index."""

import asyncio
import time
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.chain.abi import decode_eth_call
from app.chain.collator import Collator, fmt_tokens
from app.chain.eth import EthClient
from app.chain.tx import FunctionCall, UnsignedTx, build_tx, encode_note
from app.config import Settings
from app.db.models import TaskDataset, TaskStatus, UserDataset
from app.errors import ChainError, ConflictError, ForbiddenError
from app.services.access import AccessService

ZERO_ADDRESS = '0x' + '0' * 40


class TaskService:
    def __init__(
        self,
        session: AsyncSession,
        eth: EthClient,
        settings: Settings,
        collator: Collator,
        access: AccessService,
    ) -> None:
        self.session = session
        self.eth = eth
        self.settings = settings
        self.collator = collator
        self.access = access

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def to_raw(self, amount: Decimal) -> int:
        return int(amount.scaleb(self.settings.token_decimals))

    async def balance_of(self, wallet: str) -> tuple[int, str]:
        raw = await self.eth.call_uint256(
            self.settings.token_address,
            'balanceOf',
            ['address'],
            [wallet.removeprefix('0x').rjust(64, '0')],
        )
        return raw, fmt_tokens(raw, self.settings.token_decimals)

    async def on_chain(self, task: TaskDataset) -> dict | None:
        """Live view of the escrow record (source of truth) if it has a chain id."""
        if task.on_chain_id is None:
            return None
        raw = await self.eth.call(
            self.settings.escrow_address, 'getTask', ['uint256'], [f'{task.on_chain_id:064x}']
        )
        decoded = decode_eth_call(raw)
        decoded['deadline'] = await self.eth.call_uint256(
            self.settings.escrow_address, 'deadlineOf', ['uint256'], [f'{task.on_chain_id:064x}']
        )
        decoded['amount_formatted'] = fmt_tokens(decoded['amount'], self.settings.token_decimals)
        decoded['balance_formatted'] = fmt_tokens(decoded['balance'], self.settings.token_decimals)
        return decoded

    async def _require_customer(self, task: TaskDataset, user: UserDataset) -> None:
        if task.customer_id != user.id:
            raise ForbiddenError('only the customer of this task can do that')

    async def _token_price(self) -> int:
        return await self.eth.call_uint256(self.settings.token_address, 'pricePerToken', [], [])

    # ------------------------------------------------------------------
    # Create / accept / settle
    # ------------------------------------------------------------------

    async def create_task(
        self, user: UserDataset, title: str, description: str,
        amount: Decimal, delivery_period_days: int,
    ) -> dict:
        if self.settings.escrow_address == ZERO_ADDRESS:
            raise ConflictError('escrow contract is not configured')
        amount_raw = self.to_raw(amount)
        if amount_raw <= 0:
            raise ConflictError('amount must be greater than zero')

        approve = await self.access.build_token_approval_tx(self.eth, self.settings, user, amount_raw)
        # createTask pulls the budget with transferFrom, so simulate the approval first
        # when the current allowance is too low (gas estimation on eth_call can't see it).
        allowance = await self.access.allowance(
            self.eth, self.settings, user.wallet_address, self.settings.escrow_address
        )
        if allowance < amount_raw:
            return {
                'requires_signature': True,
                'steps': [
                    {'step': 'approve', 'transaction': approve.to_dict()},
                    {'step': 'create', 'transaction': None},
                ],
                'note': (
                    f'approve the escrow contract to spend {fmt_tokens(amount_raw, self.settings.token_decimals)} '
                    'COLLAB, mine it, then call this endpoint again for the createTask transaction'
                ),
            }

        unsigned = await self.access.build_create_task_tx(
            self.eth, self.settings, user, amount_raw, delivery_period_days * 86_400, title, description,
        )
        return _tx_payload(unsigned)

    async def accept_task(self, user: UserDataset, task: TaskDataset) -> dict:
        if task.on_chain_id is None:
            raise ConflictError('task is not indexed on-chain yet, retry in a few seconds')
        if task.customer_id == user.id:
            raise ConflictError('you cannot take your own task')
        if task.status != TaskStatus.OPEN:
            raise ConflictError(f'task is {task.status.value}, only open tasks can be taken')

        unsigned = await self.access.build_accept_tx(self.eth, self.settings, user, task.on_chain_id)
        return _tx_payload(unsigned)

    async def approve_task(self, user: UserDataset, task: TaskDataset, pay_amount: Decimal | None) -> dict:
        await self._require_customer(task, user)
        if task.on_chain_id is None:
            raise ConflictError('task is not indexed on-chain yet')
        if task.status != TaskStatus.SUBMITTED:
            raise ConflictError(f'task is {task.status.value}, only submitted tasks can be approved')

        on_chain = await self.on_chain(task) or {}
        balance = int(on_chain.get('balance') or 0)
        pay_raw = self.to_raw(pay_amount) if pay_amount is not None else balance
        if pay_raw != balance:
            raise ConflictError(
                f'approve requires full balance {fmt_tokens(balance, self.settings.token_decimals)}'
            )

        unsigned = await self.access.build_approve_tx(self.eth, self.settings, user, task.on_chain_id, pay_raw)
        return _tx_payload(unsigned)

    async def workflow(self, user: UserDataset, task: TaskDataset, action: str,
                       note: str, pay_amount: Decimal | None) -> dict:
        if task.on_chain_id is None:
            raise ConflictError('Задание ещё не подтверждено')
        worker = task.freelancer_wallet == user.wallet_address
        customer = task.customer_id == user.id
        active = (TaskStatus.IN_PROGRESS, TaskStatus.REVISION)
        methods = {
            'submit': ('submitWork(uint256,string)', active, worker),
            'revision': ('requestRevision(uint256,string)', (TaskStatus.SUBMITTED,), customer),
            'dispute': ('openDispute(uint256,string)', (*active, TaskStatus.SUBMITTED), worker or customer),
            'resolve': ('resolveDispute(uint256,uint128,string)', (TaskStatus.DISPUTED,), False),
        }
        signature, statuses, allowed = methods[action]
        paid = None
        if action == 'resolve':
            admin = await self.eth.call(self.settings.escrow_address, 'admin', [], [])
            allowed = user.wallet_address == '0x' + admin[-40:].lower()
            if pay_amount is None or pay_amount > task.amount:
                raise ConflictError('Укажите выплату в пределах бюджета')
            paid = self.to_raw(pay_amount)
        if not allowed:
            raise ForbiddenError('Нет прав на это действие')
        if task.status not in statuses:
            raise ConflictError('Обновите статус задания')
        call = FunctionCall(self.settings.escrow_address, signature,
                            encode_note(task.on_chain_id, note, paid))
        return _tx_payload(await build_tx(self.eth, user.wallet_address, call))

    async def cancel_task(self, user: UserDataset, task: TaskDataset) -> dict:
        await self._require_customer(task, user)
        if task.on_chain_id is None:
            raise ConflictError('task is not indexed on-chain yet')
        if task.status not in (TaskStatus.OPEN, TaskStatus.IN_PROGRESS):
            raise ConflictError(f'task is {task.status.value}')

        unsigned = await self.access.build_cancel_tx(self.eth, self.settings, user, task.on_chain_id)
        return _tx_payload(unsigned)

    async def claim_task(self, user: UserDataset, task: TaskDataset) -> dict:
        if task.on_chain_id is None:
            raise ConflictError('task is not indexed on-chain yet')
        if task.status != TaskStatus.SUBMITTED:
            raise ConflictError(f'task is {task.status.value}')
        if (task.freelancer_wallet or '') != user.wallet_address:
            raise ForbiddenError('only the assigned freelancer can claim after the deadline')

        unsigned = await self.access.build_claim_tx(self.eth, self.settings, user, task.on_chain_id)
        return _tx_payload(unsigned)

    async def buy_tokens(self, user: UserDataset, eth_amount: Decimal) -> dict:
        """Pays native testnet ETH into CollabToken.buy() which mints $COLLAB to the user."""
        if self.settings.token_address == ZERO_ADDRESS:
            raise ConflictError('token contract is not configured')
        wei = int(eth_amount * Decimal(10 ** 18))
        if wei <= 0:
            raise ConflictError('eth_amount must be positive')

        unsigned = await self.access.build_buy_tx(self.eth, self.settings, user, wei)
        # Simulated on-chain quote (we already eth_called buy() successfully above).
        _, balance = await self.balance_of(user.wallet_address)
        price = await self._token_price()
        if price <= 0:
            raise ChainError('token pricePerToken() returned zero')
        tokens = fmt_tokens(wei * 10 ** 18 // price, 18)

        return {
            **_tx_payload(unsigned),
            'tokens_to_receive': tokens,
            'current_balance': balance,
        }

    # ------------------------------------------------------------------
    # After the user signs and broadcasts: confirm, then index
    # ------------------------------------------------------------------

    async def wait_for_tx(self, tx_hash: str, timeout: float = 120.0) -> dict:
        deadline = time.monotonic() + timeout
        receipt = None
        while time.monotonic() < deadline:
            receipt = await self.eth.receipt(tx_hash)
            if receipt is not None:
                break
            await asyncio.sleep(1.0)
        if receipt is None:
            raise ChainError(f'transaction {tx_hash} was not mined within {int(timeout)}s')

        if int(receipt.get('status') or '0x0', 16) != 1:
            raise ChainError(f'transaction {tx_hash} reverted on-chain')

        # Index the receipt immediately so the API answers with fresh state.
        await self.collator.sync()
        return {
            'tx_hash': tx_hash,
            'block_number': int(receipt.get('blockNumber') or '0x0', 16),
            'gas_used': int(receipt.get('gasUsed') or '0x0', 16),
        }


def _tx_payload(unsigned: UnsignedTx) -> dict:
    return {'requires_signature': True, 'transaction': unsigned.to_dict()}
