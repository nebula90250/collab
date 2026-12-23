import hashlib
import os
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import UserDataset
from app.errors import ConflictError, ForbiddenError

_PASSWORD_SALT = os.environ.get('PASSWORD_SALT', 'collab-testnet')


def hash_password(password: str) -> str:
    return hashlib.sha256(f'{_PASSWORD_SALT}:{password}'.encode()).hexdigest()


class AccountService:
    """Registration / login. Demo-grade password handling on purpose."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def register(self, username: str, password: str, wallet_address: str) -> UserDataset:
        wallet = wallet_address.lower()
        if await self.session.scalar(select(UserDataset).where(UserDataset.username == username)):
            raise ConflictError('username already taken')
        if await self.session.scalar(select(UserDataset).where(UserDataset.wallet_address == wallet)):
            raise ConflictError('wallet already registered')

        user = UserDataset(
            username=username,
            password_hash=hash_password(password),
            wallet_address=wallet,
            api_token=uuid.uuid4().hex,
        )
        self.session.add(user)
        await self.session.commit()
        return user

    async def login(self, username: str, password: str) -> UserDataset:
        user = await self.session.scalar(select(UserDataset).where(UserDataset.username == username))
        if user is None or user.password_hash != hash_password(password):
            raise ForbiddenError('invalid credentials')
        user.api_token = uuid.uuid4().hex
        await self.session.commit()
        return user
