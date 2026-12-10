from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from atlas.db.models import Direction, SignalStatus, TradingMode, UserRole


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    access_expires_at: datetime
    refresh_expires_at: datetime


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class RefreshIn(BaseModel):
    refresh_token: str


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=256)
    role: UserRole = UserRole.VIEWER


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    email: str
    role: UserRole
    is_active: bool
    created_at: datetime


class InstrumentOut(BaseModel):
    root: str
    name: str
    exchange: str
    asset_class: str
    currency: str
    tick_size: Decimal
    tick_value: Decimal
    multiplier: Decimal
    listed_months: list[int]
    physically_delivered: bool


class ContractOut(BaseModel):
    root: str
    symbol: str
    long_symbol: str
    year: int
    month: int
    last_trade_date: date
    first_notice_date: date | None
    roll_date: date
    source: str
    executable: bool = Field(description="True only for an actual listed contract (never a continuous series)")


class SessionOut(BaseModel):
    root: str
    at: datetime
    session: str
    is_open: bool
    trading_date: date
    reason: str
    source: str


class MarketOverviewItem(BaseModel):
    instrument: InstrumentOut
    front_contract: ContractOut
    session: SessionOut


class TradingModeOut(BaseModel):
    mode: TradingMode


class TradingModeIn(BaseModel):
    mode: TradingMode
    confirmation: str | None = Field(
        default=None, description="Must equal 'ENABLE CONFIRM & EXECUTE' to enable execution mode"
    )


class EmergencyStopIn(BaseModel):
    active: bool
    reason: str = Field(min_length=3, max_length=500)


class SignalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    root: str
    contract_symbol: str
    direction: Direction
    timeframe: str
    entry_price: Decimal | None
    entry_zone_low: Decimal | None
    entry_zone_high: Decimal | None
    stop_loss: Decimal
    take_profit_1: Decimal
    take_profit_2: Decimal
    take_profit_3: Decimal | None
    risk_reward: Decimal
    quality_score: Decimal
    probability: Decimal | None
    probability_calibrated: bool
    created_at: datetime
    expires_at: datetime
    supporting_strategies: list
    contradicting_strategies: list
    market_regime: str
    volatility: dict
    macro_context: dict
    news_context: dict
    explanation: str
    invalidation: list
    status: SignalStatus
    data_quality: str
    is_simulated: bool
    supersedes_id: uuid.UUID | None
