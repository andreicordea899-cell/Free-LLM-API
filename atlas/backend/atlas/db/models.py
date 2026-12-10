"""ORM models. The schema itself is owned by Alembic migrations (migrations/versions)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from atlas.domain.calendar import DayKind


class Base(DeclarativeBase):
    pass


def _enum(e: type[StrEnum], name: str) -> Enum:
    return Enum(e, name=name, values_callable=lambda x: [m.value for m in x], create_type=False)


class UserRole(StrEnum):
    ADMIN = "admin"
    TRADER = "trader"
    VIEWER = "viewer"


class TradingMode(StrEnum):
    SIGNAL_ONLY = "SIGNAL_ONLY"
    CONFIRM_AND_EXECUTE = "CONFIRM_AND_EXECUTE"


class Direction(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"


class SignalStatus(StrEnum):
    NEW = "NEW"
    ACTIVE = "ACTIVE"
    MODIFIED = "MODIFIED"  # superseded by a newer revision (new row, supersedes_id)
    INVALIDATED = "INVALIDATED"
    EXPIRED = "EXPIRED"
    CLOSED = "CLOSED"


class DataQuality(StrEnum):
    LIVE = "live"
    DELAYED = "delayed"
    HISTORICAL = "historical"
    SIMULATED = "simulated"


class SeriesKind(StrEnum):
    CONTRACT = "contract"  # a single executable contract
    CONTINUOUS_BACK_ADJUSTED = "continuous_back_adjusted"  # analysis only, never executable
    CONTINUOUS_UNADJUSTED = "continuous_unadjusted"  # analysis only, never executable


class DateSource(StrEnum):
    COMPUTED = "computed"
    PROVIDER = "provider"


class User(Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(_enum(UserRole, "user_role"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Instrument(Base):
    __tablename__ = "instruments"
    root: Mapped[str] = mapped_column(String(8), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    exchange: Mapped[str] = mapped_column(String(16))
    asset_class: Mapped[str] = mapped_column(String(32))
    currency: Mapped[str] = mapped_column(String(3))
    tick_size: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    tick_value: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    multiplier: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    listed_months: Mapped[list] = mapped_column(JSONB)
    physically_delivered: Mapped[bool] = mapped_column(Boolean)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    meta: Mapped[dict] = mapped_column("metadata", JSONB, default=dict)
    contracts: Mapped[list[Contract]] = relationship(back_populates="instrument")


class Contract(Base):
    __tablename__ = "contracts"
    __table_args__ = (UniqueConstraint("root", "year", "month", name="uq_contract_root_ym"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    root: Mapped[str] = mapped_column(ForeignKey("instruments.root"), index=True)
    year: Mapped[int] = mapped_column(Integer)
    month: Mapped[int] = mapped_column(Integer)
    symbol: Mapped[str] = mapped_column(String(16))
    long_symbol: Mapped[str] = mapped_column(String(16), unique=True)
    last_trade_date: Mapped[date] = mapped_column(Date)
    first_notice_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    roll_date: Mapped[date] = mapped_column(Date)
    date_source: Mapped[DateSource] = mapped_column(_enum(DateSource, "date_source"))
    provider_expiration: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    provider_tick_size: Mapped[Decimal | None] = mapped_column(Numeric(18, 9), nullable=True)
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reconciliation: Mapped[dict] = mapped_column(JSONB, default=dict)
    instrument: Mapped[Instrument] = relationship(back_populates="contracts")


class MarketBar(Base):
    """OHLCV bars. TimescaleDB hypertable on `ts` when the extension is available."""

    __tablename__ = "market_bars"
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    root: Mapped[str] = mapped_column(String(8), primary_key=True)
    series: Mapped[SeriesKind] = mapped_column(_enum(SeriesKind, "series_kind"), primary_key=True)
    contract_symbol: Mapped[str] = mapped_column(String(16), primary_key=True)  # '' for continuous series
    timeframe: Mapped[str] = mapped_column(String(8), primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    open: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    high: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    low: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    close: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    volume: Mapped[int] = mapped_column(BigInteger)
    quality: Mapped[DataQuality] = mapped_column(_enum(DataQuality, "data_quality"))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    trading_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    trade_count: Mapped[int] = mapped_column(Integer, default=0)
    has_gaps: Mapped[bool] = mapped_column(Boolean, default=False)
    complete: Mapped[bool] = mapped_column(Boolean, default=True)
    source_contract: Mapped[str | None] = mapped_column(String(16), nullable=True)  # continuous series only


class DataQualityEvent(Base):
    """Append-only log of validation and feed events (DB trigger forbids UPDATE/DELETE)."""

    __tablename__ = "data_quality_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    provider: Mapped[str] = mapped_column(String(32))
    root: Mapped[str | None] = mapped_column(String(8), nullable=True)
    contract_symbol: Mapped[str | None] = mapped_column(String(16), nullable=True)
    issue: Mapped[str] = mapped_column(String(48))
    severity: Mapped[str] = mapped_column(String(16))
    message: Mapped[str] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)


class TradingSessionRow(Base):
    __tablename__ = "trading_sessions"
    root: Mapped[str] = mapped_column(ForeignKey("instruments.root"), primary_key=True)
    trading_date: Mapped[date] = mapped_column(Date, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    opens_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closes_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    segments: Mapped[list] = mapped_column(JSONB, default=list)
    source: Mapped[str] = mapped_column(String(32))
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CalendarOverrideRow(Base):
    __tablename__ = "calendar_overrides"
    __table_args__ = (UniqueConstraint("day", "root", name="uq_calendar_override_day_root"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    day: Mapped[date] = mapped_column(Date)
    root: Mapped[str] = mapped_column(String(8))
    kind: Mapped[DayKind] = mapped_column(_enum(DayKind, "day_kind"))
    halt_et: Mapped[time | None] = mapped_column(Time, nullable=True)
    source: Mapped[str] = mapped_column(String(32))
    reference: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Signal(Base):
    """Trading signal (spec Part IX). Price levels are immutable after insert (DB trigger);
    a change is a new row with `supersedes_id` and the old row goes to MODIFIED."""

    __tablename__ = "signals"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    dedupe_key: Mapped[str] = mapped_column(String(200), unique=True)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("signals.id"), nullable=True)
    root: Mapped[str] = mapped_column(ForeignKey("instruments.root"), index=True)
    contract_symbol: Mapped[str] = mapped_column(String(16))
    direction: Mapped[Direction] = mapped_column(_enum(Direction, "direction"))
    timeframe: Mapped[str] = mapped_column(String(8))
    entry_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    entry_zone_low: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    entry_zone_high: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    stop_loss: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    take_profit_1: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    take_profit_2: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    take_profit_3: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    risk_reward: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    quality_score: Mapped[Decimal] = mapped_column(Numeric(6, 3))
    probability: Mapped[Decimal | None] = mapped_column(Numeric(6, 5), nullable=True)
    probability_calibrated: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    supporting_strategies: Mapped[list] = mapped_column(JSONB, default=list)
    contradicting_strategies: Mapped[list] = mapped_column(JSONB, default=list)
    market_regime: Mapped[str] = mapped_column(String(64))
    volatility: Mapped[dict] = mapped_column(JSONB, default=dict)
    macro_context: Mapped[dict] = mapped_column(JSONB, default=dict)
    news_context: Mapped[dict] = mapped_column(JSONB, default=dict)
    explanation: Mapped[str] = mapped_column(Text)
    invalidation: Mapped[list] = mapped_column(JSONB, default=list)
    status: Mapped[SignalStatus] = mapped_column(_enum(SignalStatus, "signal_status"), default=SignalStatus.NEW)
    data_quality: Mapped[DataQuality] = mapped_column(_enum(DataQuality, "data_quality"))
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False)


class SignalEvent(Base):
    """Append-only status history of a signal."""

    __tablename__ = "signal_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    signal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("signals.id"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    from_status: Mapped[SignalStatus | None] = mapped_column(_enum(SignalStatus, "signal_status"), nullable=True)
    to_status: Mapped[SignalStatus] = mapped_column(_enum(SignalStatus, "signal_status"))
    reason: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)


class AuditLog(Base):
    """Append-only (UPDATE/DELETE blocked by trigger)."""

    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    action: Mapped[str] = mapped_column(String(64), index=True)
    entity: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class SystemSetting(Base):
    __tablename__ = "system_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
