"""Retours 👍/👎 sur les réponses de l'agent (SA-5 ; ADR-07 §6, collecte pour le RLHF).

Règles (code déterministe, pas de LLM) :

- seul un message **assistant** d'une conversation de l'appelant peut être noté ; une
  conversation d'un autre (ou un message absent de la conversation) répond 404 ;
- un seul retour par message (contrainte `unique`) : un second envoi **remplace** le premier ;
- la lecture staff est **agrégée** (compteurs par jour et par raison) : aucun texte de
  conversation ni commentaire n'en sort (D-F).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import Date, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models import Message, MessageFeedback
from app.schemas.feedback import (
    FeedbackDay,
    FeedbackIn,
    FeedbackOut,
    FeedbackReasonCount,
    FeedbackSummary,
)
from app.services import conversations as conv_svc

#: Période par défaut de la lecture staff (jours).
DEFAULT_SUMMARY_DAYS = 30


@dataclass(frozen=True)
class FeedbackResult:
    feedback: FeedbackOut
    #: Vrai pour un premier retour (201), faux pour un remplacement (200).
    created: bool


def feedback_out(row: MessageFeedback) -> FeedbackOut:
    return FeedbackOut(
        id=row.id,
        message_id=row.message_id,
        rating=row.rating,  # type: ignore[arg-type]
        reason=row.reason,  # type: ignore[arg-type]
        comment=row.comment,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def submit(
    session: AsyncSession,
    caller: conv_svc.ChatCaller,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    data: FeedbackIn,
) -> FeedbackResult:
    """Crée ou remplace le retour de l'appelant sur une réponse de l'agent."""
    conv = await conv_svc.get_owned(session, caller, conversation_id)
    msg = await session.scalar(
        select(Message).where(Message.id == message_id, Message.conversation_id == conv.id)
    )
    if msg is None:
        raise AppError(ErrorCode.NOT_FOUND, details={"resource": "message"})
    if msg.role != "assistant":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            details=[{"field": "message_id", "issue": "not_assistant_message", "location": "path"}],
        )

    comment = (data.comment or "").strip() or None
    author_user = caller.user.id if caller.user else None
    author_visitor = caller.visitor.id if caller.visitor and not caller.user else None
    row = await session.scalar(
        select(MessageFeedback).where(MessageFeedback.message_id == msg.id).with_for_update()
    )
    created = row is None
    if row is None:
        row = MessageFeedback(message_id=msg.id)
        session.add(row)
    row.rating = data.rating
    row.reason = data.reason
    row.comment = comment
    row.author_user_id = author_user
    row.author_visitor_session_id = author_visitor
    await session.flush()
    await session.refresh(row)
    out = feedback_out(row)
    await session.commit()
    return FeedbackResult(out, created)


def _rate(part: int, total: int) -> float:
    return round(part / total, 4) if total else 0.0


async def summary(
    session: AsyncSession, date_from: date | None = None, date_to: date | None = None
) -> FeedbackSummary:
    """Taux de 👍/👎 par jour (UTC) et répartition des 👎 par raison, sur [date_from, date_to]."""
    date_to = date_to or datetime.now(UTC).date()
    date_from = date_from or date_to - timedelta(days=DEFAULT_SUMMARY_DAYS - 1)
    if date_from > date_to:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            details=[{"field": "from", "issue": "after_to", "location": "query"}],
        )
    day = cast(func.timezone("UTC", MessageFeedback.created_at), Date)
    where = (day >= date_from, day <= date_to)

    per_day = await session.execute(
        select(day.label("day"), MessageFeedback.rating, func.count())
        .where(*where)
        .group_by(day, MessageFeedback.rating)
        .order_by(day)
    )
    days: dict[date, dict[str, int]] = {}
    for d, rating, count in per_day:
        days.setdefault(d, {"up": 0, "down": 0})[rating] = count
    by_day = [
        FeedbackDay(day=d, up=c["up"], down=c["down"], up_rate=_rate(c["up"], c["up"] + c["down"]))
        for d, c in sorted(days.items())
    ]

    reasons = await session.execute(
        select(MessageFeedback.reason, func.count())
        .where(*where, MessageFeedback.rating == "down")
        .group_by(MessageFeedback.reason)
    )
    reason_counts = {(r or "unspecified"): n for r, n in reasons}
    up = sum(c["up"] for c in days.values())
    down = sum(c["down"] for c in days.values())
    down_reasons = [
        FeedbackReasonCount(reason=r, count=n, rate=_rate(n, down))  # type: ignore[arg-type]
        for r, n in sorted(reason_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return FeedbackSummary(
        date_from=date_from,
        date_to=date_to,
        total=up + down,
        up=up,
        down=down,
        up_rate=_rate(up, up + down) if up + down else None,
        by_day=by_day,
        down_reasons=down_reasons,
    )
