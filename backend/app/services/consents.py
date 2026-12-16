"""Consentements du candidat depuis son espace (SA-5 `GET/PUT /candidates/me/consents`).

Le journal `consent` est en ajout seul : donner ou retirer un consentement ajoute une ligne ;
l'état courant est la ligne la plus récente. Règles (jamais déduites par le LLM) :

- rien n'est pré-coché : un type jamais renseigné vaut `granted = False` ;
- le retrait prend effet **immédiatement** (l'export RLHF lit le dernier état à chaque passage) ;
- seuls les types de `SELF_SERVICE_TYPES` se gèrent ici. `data_processing` (retrait bloqué tant
  qu'un dossier est actif), `terms_accepted`, `conversation_link` et `parent_share` suivent leurs
  propres parcours (inscription, pré-inscription, rattachement).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser
from app.models import Consent
from app.models.enums import CONSENT_TYPE
from app.schemas.feedback import ConsentOut

#: Consentements modifiables par le candidat depuis son espace.
SELF_SERVICE_TYPES: frozenset[str] = frozenset(
    {"model_improvement", "raw_conversation_access", "contact_by_email"}
)


def ensure_candidate(user: CurrentUser) -> None:
    if user.is_staff:
        raise AppError(ErrorCode.FORBIDDEN)


async def latest(session: AsyncSession, user_id: uuid.UUID, consent_type: str) -> Consent | None:
    """Dernière ligne du journal pour ce type (ou None si jamais renseigné)."""
    return await session.scalar(
        select(Consent)
        .where(Consent.user_id == user_id, Consent.consent_type == consent_type)
        .order_by(Consent.recorded_at.desc(), Consent.created_at.desc())
        .limit(1)
    )


def _out(consent_type: str, row: Consent | None) -> ConsentOut:
    return ConsentOut(
        consent_type=consent_type,  # type: ignore[arg-type]
        granted=bool(row.granted) if row else False,
        recorded_at=row.recorded_at if row else None,
        editable=consent_type in SELF_SERVICE_TYPES,
    )


async def list_mine(session: AsyncSession, user: CurrentUser) -> list[ConsentOut]:
    ensure_candidate(user)
    return [_out(t, await latest(session, user.id, t)) for t in CONSENT_TYPE]


async def set_mine(
    session: AsyncSession,
    settings: Settings,
    user: CurrentUser,
    consent_type: str,
    granted: bool,
) -> ConsentOut:
    """Ajoute une ligne au journal (accord ou retrait), effet immédiat."""
    ensure_candidate(user)
    if consent_type not in SELF_SERVICE_TYPES:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            details=[{"field": "consent_type", "issue": "not_editable", "location": "path"}],
        )
    row = Consent(
        user_id=user.id,
        consent_type=consent_type,
        granted=granted,
        policy_version=settings.consent_policy_version,
        channel="web_form",
        # Horodatage applicatif (et non `now()` de la transaction) pour départager deux
        # changements rapprochés : le plus récent fait foi.
        recorded_at=datetime.now(UTC),
    )
    session.add(row)
    await session.flush()
    await session.refresh(row)
    out = _out(consent_type, row)
    await session.commit()
    return out
