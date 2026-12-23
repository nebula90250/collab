from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', env_file_encoding='utf-8', extra='ignore')

    app_name: str = 'Collab Freelance API'
    debug: bool = False

    database_url: str = 'sqlite+aiosqlite:///./collab.sqlite3'

    # Chain configuration (Hardhat / Anvil / any EVM testnet)
    rpc_url: str = 'http://127.0.0.1:8545'
    chain_id: int = 31337
    token_address: str = '0x0000000000000000000000000000000000000000'
    escrow_address: str = '0x0000000000000000000000000000000000000000'
    token_decimals: int = 18

    # How often the background indexer pulls new logs
    indexer_enabled: bool = True
    indexer_interval_seconds: float = 2.0
    log_block_range: int = 5000

    @field_validator('token_address', 'escrow_address')
    @classmethod
    def _lower(cls, value: str) -> str:
        return value.lower()

    @property
    def contracts_configured(self) -> bool:
        zero = '0x' + '0' * 40
        return self.token_address != zero and self.escrow_address != zero


@lru_cache
def get_settings() -> Settings:
    return Settings()
