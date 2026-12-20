"""Questions sans réponse officielle (radar F8, SA-13 §4.H) : enregistrement minimal (SA-55).

Quand l'agent répond sans source officielle (`grounding = no_official_source`) ou avec une
source partielle (`partial`), la question est rangée dans une lacune `knowledge_gap` :

- le texte est **nettoyé des données personnelles** avant d'être stocké (e-mails, téléphones,
  numéros d'identité, liens) ;
- une lacune **ouverte** au libellé identique (même établissement) est réutilisée, sinon une
  nouvelle est créée ;
- la question (`knowledge_gap_question`) est rattachée au message de l'utilisateur ; le message
  de l'assistant porte `knowledge_gap_id` (contrainte `ck_message_knowledge_gap` : une réponse
  `no_official_source` sans lacune est refusée par la base).

Le regroupement sémantique des questions (vecteurs dans Chroma, F8) et la clôture par un humain
ne sont pas faits ici.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import KnowledgeGap, KnowledgeGapQuestion, enums

#: Grounding qui donne lieu à une lacune (contrainte de `knowledge_gap_question`).
GAP_GROUNDINGS = frozenset({"no_official_source", "partial"})
#: Lacunes encore traitées par l'équipe : une nouvelle question s'y ajoute.
_OPEN_STATUSES = ("open", "in_progress")
MAX_QUESTION_CHARS = 1000
MAX_LABEL_CHARS = 200
MAX_EXAMPLES = 5
EMPTY_QUESTION = "(question sans texte)"

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL = re.compile(r"\bhttps?://\S+|\bwww\.\S+", re.IGNORECASE)
#: Téléphone : +216 ou 00216 facultatif, puis 8 chiffres (espaces, points ou tirets permis).
_PHONE = re.compile(r"(?:(?:\+|00)\s?\d{2,3}[\s.-]?)?\b\d{2}(?:[\s.-]?\d{3}){2}\b")
#: Identifiants : suite d'au moins 6 chiffres (CIN, passeport, numéro de dossier...).
_ID_NUMBER = re.compile(r"\b[A-Za-z]{0,2}\d{6,}\b")


def scrub(text: str) -> str:
    """Retire les données personnelles reconnaissables d'une question avant de la stocker."""
    out = _EMAIL.sub("[e-mail]", text)
    out = _URL.sub("[lien]", out)
    # Une suite d'au moins 6 chiffres (CIN, téléphone écrit d'un bloc) : numéro, d'abord.
    out = _ID_NUMBER.sub("[numéro]", out)
    out = _PHONE.sub("[téléphone]", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out[:MAX_QUESTION_CHARS] or EMPTY_QUESTION


def cluster_label(clean_question: str) -> str:
    """Libellé d'une lacune : la question nettoyée, en minuscules, sans ponctuation finale."""
    label = clean_question.lower().rstrip(" ?!.…")
    return label[:MAX_LABEL_CHARS] or EMPTY_QUESTION


@dataclass(frozen=True)
class RecordedGap:
    knowledge_gap_id: uuid.UUID
    question_id: uuid.UUID


async def record_question(
    session: AsyncSession,
    *,
    question: str | None,
    grounding: str,
    now: datetime,
    message_id: uuid.UUID | None = None,
    institution_id: uuid.UUID | None = None,
    language: str | None = None,
) -> RecordedGap:
    """Range une question sans réponse officielle dans une lacune (réutilisée ou créée)."""
    if grounding not in GAP_GROUNDINGS:
        raise ValueError(f"grounding sans lacune : {grounding}")
    clean = scrub(question or "")
    label = cluster_label(clean)
    gap = await session.scalar(
        select(KnowledgeGap)
        .where(
            KnowledgeGap.cluster_label == label,
            KnowledgeGap.status.in_(_OPEN_STATUSES),
            KnowledgeGap.institution_id.is_(None)
            if institution_id is None
            else KnowledgeGap.institution_id == institution_id,
        )
        .order_by(KnowledgeGap.last_seen_at.desc())
        .limit(1)
        .with_for_update()
    )
    if gap is None:
        gap = KnowledgeGap(
            cluster_label=label,
            institution_id=institution_id,
            status="open",
            question_count=0,
            example_questions=[],
            first_seen_at=now,
            last_seen_at=now,
        )
        session.add(gap)
    gap.question_count = (gap.question_count or 0) + 1
    gap.last_seen_at = now
    examples = list(gap.example_questions or [])
    if clean not in examples and len(examples) < MAX_EXAMPLES:
        gap.example_questions = [*examples, clean]
    await session.flush()
    item = KnowledgeGapQuestion(
        knowledge_gap_id=gap.id,
        message_id=message_id,
        question_text=clean,
        language=language if language in enums.LANG_CODE else None,
        grounding=grounding,
        asked_at=now,
    )
    session.add(item)
    await session.flush()
    return RecordedGap(knowledge_gap_id=gap.id, question_id=item.id)
