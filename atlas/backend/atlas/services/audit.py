from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.logging import request_id_var
from atlas.db.models import AuditLog

log = logging.getLogger("atlas.audit")


async def audit(
    session: AsyncSession,
    action: str,
    entity: str,
    *,
    entity_id: str | None = None,
    actor: uuid.UUID | None = None,
    details: dict | None = None,
    ip: str | None = None,
) -> None:
    """Append an audit record in the caller's transaction (committed together with the change)."""
    session.add(
        AuditLog(
            action=action,
            entity=entity,
            entity_id=entity_id,
            actor_user_id=actor,
            details=details or {},
            ip=ip,
            request_id=request_id_var.get(),
        )
    )
    log.info(
        "audit",
        extra={"action": action, "entity": entity, "entity_id": entity_id, "actor": str(actor) if actor else None},
    )
