"""Per-request access helpers: authentication, state-changing operations that need
on-chain transactions, and queries used by the HTTP layer."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.chain.eth import EthClient, encode_address
from app.chain.tx import FunctionCall, UnsignedTx, build_tx, encode_create_task
from app.config import Settings
from app.db.models import (
    ChainEventDataset,
    NotificationDataset,
    TaskDataset,
    TaskStatus,
    UserDataset,
)
from app.errors import ForbiddenError, NotFoundError

SessionMaker = type[AsyncSession]


class AccessService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # --- auth -------------------------------------------------------------

    async def user_by_token(self, token: str) -> UserDataset:
        user = await self.session.scalar(
            select(UserDataset).where(UserDataset.api_token == token)
        )
        if user is None:
            raise ForbiddenError('invalid or missing API token')
        return user

    # --- queries ----------------------------------------------------------

    async def get_task(self, task_id: int) -> TaskDataset:
        task = await self.session.scalar(
            select(TaskDataset).options(selectinload(TaskDataset.customer)).where(TaskDataset.id == task_id)
        )
        if task is None:
            raise NotFoundError(f'task {task_id} not found')
        return task

    async def list_tasks(self, status: TaskStatus | None = None, limit: int = 50, offset: int = 0) -> list[TaskDataset]:
        query = (
            select(TaskDataset)
            .options(selectinload(TaskDataset.customer))
            .order_by(TaskDataset.created_at.desc())
        )
        if status is not None:
            query = query.where(TaskDataset.status == status)
        return list((await self.session.scalars(query.limit(limit).offset(offset))).all())

    async def notifications(self, user: UserDataset) -> list[NotificationDataset]:
        return list((await self.session.scalars(
            select(NotificationDataset)
            .where(NotificationDataset.user_id == user.id)
            .order_by(NotificationDataset.created_at.desc())
            .limit(100)
        )).all())

    async def events(self, task_id: int | None = None) -> list[ChainEventDataset]:
        query = select(ChainEventDataset).order_by(ChainEventDataset.block_number.desc(), ChainEventDataset.id.desc())
        if task_id is not None:
            query = query.where(ChainEventDataset.task_id == task_id)
        return list((await self.session.scalars(query.limit(200))).all())

    # --- safe transaction builders ---------------------------------------

    async def build_create_task_tx(
        self, eth: EthClient, settings: Settings, user: UserDataset,
        amount_raw: int, delivery_period: int, title: str, description: str,
    ) -> UnsignedTx:
        call = FunctionCall(
            address=settings.escrow_address,
            signature='createTask(uint128,uint64,string,string)',
            args_hex=encode_create_task(amount_raw, delivery_period, title, description),
        )
        return await build_tx(eth, user.wallet_address, call)

    async def build_token_approval_tx(self, eth: EthClient, settings: Settings, user: UserDataset, amount_raw: int) -> UnsignedTx:
        """ERC20 approve(escrow, amount) that must be mined before createTask."""
        call = FunctionCall(
            address=settings.token_address,
            signature='approve(address,uint256)',
            args_hex=encode_address(settings.escrow_address) + f'{amount_raw:064x}',
        )
        return await build_tx(eth, user.wallet_address, call)

    async def allowance(self, eth: EthClient, settings: Settings, owner: str, spender: str) -> int:
        return await eth.call_uint256(
            settings.token_address, 'allowance', ['address', 'address'],
            [encode_address(owner), encode_address(spender)],
        )

    async def build_accept_tx(self, eth: EthClient, settings: Settings, user: UserDataset, on_chain_id: int) -> UnsignedTx:
        call = FunctionCall(
            address=settings.escrow_address,
            signature='acceptTask(uint256)',
            args_hex=f'{on_chain_id:064x}',
        )
        return await build_tx(eth, user.wallet_address, call)

    async def build_approve_tx(self, eth: EthClient, settings: Settings, user: UserDataset, on_chain_id: int, pay_raw: int) -> UnsignedTx:
        call = FunctionCall(
            address=settings.escrow_address,
            signature='approveAndPay(uint256,uint128)',
            args_hex=f'{on_chain_id:064x}{pay_raw:064x}',
        )
        return await build_tx(eth, user.wallet_address, call)

    async def build_cancel_tx(self, eth: EthClient, settings: Settings, user: UserDataset, on_chain_id: int) -> UnsignedTx:
        call = FunctionCall(
            address=settings.escrow_address,
            signature='cancelTask(uint256)',
            args_hex=f'{on_chain_id:064x}',
        )
        return await build_tx(eth, user.wallet_address, call)

    async def build_claim_tx(self, eth: EthClient, settings: Settings, user: UserDataset, on_chain_id: int) -> UnsignedTx:
        call = FunctionCall(
            address=settings.escrow_address,
            signature='claimAfterTimeout(uint256)',
            args_hex=f'{on_chain_id:064x}',
        )
        return await build_tx(eth, user.wallet_address, call)

    async def build_buy_tx(self, eth: EthClient, settings: Settings, user: UserDataset, eth_wei: int) -> UnsignedTx:
        call = FunctionCall(
            address=settings.token_address,
            signature='buy()',
            args_hex='',
            value=eth_wei,
        )
        return await build_tx(eth, user.wallet_address, call)
