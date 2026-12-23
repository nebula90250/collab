from collections.abc import AsyncIterable

from dishka import Provider, Scope, provide
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from app.chain.collator import Collator
from app.chain.eth import EthClient
from app.config import Settings, get_settings
from app.db.models import Base
from app.services.access import AccessService
from app.services.accounts import AccountService
from app.services.tasks import TaskService


class DbProvider(Provider):
    scope = Scope.APP

    @provide
    def settings(self) -> Settings:
        return get_settings()

    @provide
    async def engine(self, settings: Settings) -> AsyncIterable[AsyncEngine]:
        engine = create_async_engine(settings.database_url, echo=settings.debug)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            if conn.dialect.name == 'postgresql':
                for stage in ('SUBMITTED', 'REVISION', 'DISPUTED'):
                    await conn.exec_driver_sql(f"ALTER TYPE taskstatus ADD VALUE IF NOT EXISTS '{stage}'")
        yield engine
        await engine.dispose()

    @provide
    def session_maker(self, engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
        return async_sessionmaker(engine, expire_on_commit=False)

    @provide(scope=Scope.REQUEST)
    async def session(self, maker: async_sessionmaker[AsyncSession]) -> AsyncIterable[AsyncSession]:
        async with maker() as session:
            yield session


class ChainProvider(Provider):
    scope = Scope.APP

    @provide
    async def eth(self, settings: Settings) -> AsyncIterable[EthClient]:
        client = EthClient(settings.rpc_url)
        yield client
        await client.close()


class RequestProvider(Provider):
    scope = Scope.REQUEST

    @provide
    def collator(self, session: AsyncSession, eth: EthClient, settings: Settings) -> Collator:
        return Collator(session, eth, settings)

    @provide
    def access(self, session: AsyncSession) -> AccessService:
        return AccessService(session)

    @provide
    def accounts(self, session: AsyncSession) -> AccountService:
        return AccountService(session)

    @provide
    def tasks(
        self,
        session: AsyncSession,
        eth: EthClient,
        settings: Settings,
        collator: Collator,
        access: AccessService,
    ) -> TaskService:
        return TaskService(session, eth, settings, collator, access)


__all__ = ['DbProvider', 'ChainProvider', 'RequestProvider']
