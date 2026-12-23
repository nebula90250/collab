from decimal import Decimal

from pydantic import BaseModel, Field, field_validator


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=50)
    password: str = Field(min_length=6, max_length=128)
    wallet_address: str

    @field_validator('wallet_address')
    @classmethod
    def _wallet(cls, value: str) -> str:
        value = value.strip().lower()
        if not (value.startswith('0x') and len(value) == 42):
            raise ValueError('must be a 0x-prefixed 40 hex character address')
        int(value, 16)
        return value


class LoginRequest(BaseModel):
    username: str
    password: str


class AuthResponse(BaseModel):
    username: str
    wallet_address: str
    api_token: str


class TaskCreateRequest(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(default='', max_length=5000)
    amount: Decimal = Field(gt=0, description='Budget in whole COLLAB tokens, escrowed by createTask')
    delivery_period_days: int = Field(default=7, ge=1, le=365)


class ApproveRequest(BaseModel):
    pay_amount: Decimal | None = Field(default=None, gt=0, description='Defaults to the full escrow balance')


class BuyTokensRequest(BaseModel):
    eth_amount: Decimal = Field(gt=0, description='Native ETH to send to CollabToken.buy()')


class ConfirmRequest(BaseModel):
    tx_hash: str

    @field_validator('tx_hash')
    @classmethod
    def _hash(cls, value: str) -> str:
        value = value.strip().lower()
        if not (value.startswith('0x') and len(value) == 66):
            raise ValueError('must be a 0x-prefixed 32 byte transaction hash')
        return value
