from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.db.models import Contract as ContractRow
from atlas.db.models import DateSource
from atlas.domain.instruments import INSTRUMENTS, contract_chain


async def sync_contract_calendar(session: AsyncSession, on: date, ahead: int = 4) -> int:
    """Upsert computed contract dates for the next `ahead` contracts of every instrument.
    Rows whose dates came from a provider are never overwritten by computed values."""
    n = 0
    for root in INSTRUMENTS:
        for c in contract_chain(root, on, ahead):
            stmt = insert(ContractRow).values(
                root=c.root,
                year=c.year,
                month=c.month,
                symbol=c.symbol,
                long_symbol=c.long_symbol,
                last_trade_date=c.last_trade_date,
                first_notice_date=c.first_notice_date,
                roll_date=c.roll_date,
                date_source=DateSource.COMPUTED,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["long_symbol"],
                set_={
                    "last_trade_date": stmt.excluded.last_trade_date,
                    "first_notice_date": stmt.excluded.first_notice_date,
                    "roll_date": stmt.excluded.roll_date,
                },
                where=ContractRow.date_source == DateSource.COMPUTED,
            )
            await session.execute(stmt)
            n += 1
    await session.commit()
    return n


async def stored_contracts(session: AsyncSession, root: str) -> list[ContractRow]:
    rows = await session.execute(
        select(ContractRow).where(ContractRow.root == root).order_by(ContractRow.last_trade_date)
    )
    return list(rows.scalars())
