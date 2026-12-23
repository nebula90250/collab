import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# What we want to store
#
# Datasets below are descriptions of what is persisted. Each has its own type so
# it can be a distinct Dishka provider key.
# ---------------------------------------------------------------------------

class UserDataset(Base):
    """A platform account. Password hashing is intentionally simple for a demo."""

    __tablename__ = 'users'

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    # Wallet that signs on-chain transactions on behalf of this user.
    wallet_address: Mapped[str] = mapped_column(String(42), unique=True, index=True)
    api_token: Mapped[str] = mapped_column(
        String(64), unique=True, default=lambda: uuid.uuid4().hex, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    tasks: Mapped[list['TaskDataset']] = relationship(back_populates='customer')


class TaskStatus(str, enum.Enum):
    """Mirrors CollabEscrow.TaskStatus (None is represented by "no row")."""

    OPEN = 'open'
    IN_PROGRESS = 'in_progress'
    COMPLETED = 'completed'
    CANCELLED = 'cancelled'
    SUBMITTED = 'submitted'
    REVISION = 'revision'
    DISPUTED = 'disputed'


class TaskDataset(Base):
    __tablename__ = 'tasks'
    __table_args__ = (UniqueConstraint('on_chain_id', name='uq_tasks_on_chain_id'),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    on_chain_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default='')
    amount: Mapped[float] = mapped_column(Numeric(30, 18))
    status: Mapped[TaskStatus] = mapped_column(Enum(TaskStatus), default=TaskStatus.OPEN, index=True)

    freelancer_wallet: Mapped[str | None] = mapped_column(String(42), nullable=True)
    create_tx_hash: Mapped[str | None] = mapped_column(String(66), nullable=True, index=True)
    accept_tx_hash: Mapped[str | None] = mapped_column(String(66), nullable=True)
    settle_tx_hash: Mapped[str | None] = mapped_column(String(66), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    customer: Mapped[UserDataset] = relationship(back_populates='tasks')


class ChainEventDataset(Base):
    """Raw indexed contract log, one row per (tx_hash, log_index)."""

    __tablename__ = 'chain_events'
    __table_args__ = (UniqueConstraint('tx_hash', 'log_index', name='uq_chain_events_log'),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_name: Mapped[str] = mapped_column(String(64), index=True)
    contract_address: Mapped[str] = mapped_column(String(42), index=True)
    tx_hash: Mapped[str] = mapped_column(String(66), index=True)
    log_index: Mapped[int] = mapped_column(Integer)
    block_number: Mapped[int] = mapped_column(Integer)
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)  # JSON
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class NotificationDataset(Base):
    __tablename__ = 'notifications'

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    event_id: Mapped[int | None] = mapped_column(ForeignKey('chain_events.id'), nullable=True)
    message: Mapped[str] = mapped_column(String(255))
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped[UserDataset] = relationship()


class IndexerStateDataset(Base):
    """Single-row table holding the last processed block."""

    __tablename__ = 'indexer_state'

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    last_block: Mapped[int] = mapped_column(Integer, default=0)
    tasks_imported: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=func.now()
    )
