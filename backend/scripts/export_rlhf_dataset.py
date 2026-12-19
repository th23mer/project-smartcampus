"""Export des données RLHF (ADR-07 §6) : jeux JSONL du modèle de récompense et des prompts PPO.

Deux fichiers sont écrits dans `--out` :

- `reward_dataset.jsonl` : une ligne par réponse notée 👍/👎 :
  `{"id", "prompt": [{"role", "content"}, ...], "completion", "label", "rating", "reason"}`.
  `prompt` = contexte de la conversation jusqu'à la question (incluse), `completion` = réponse
  de l'agent, `label` = 1 (👍) ou 0 (👎). Format directement utilisable par un modèle de
  récompense « ponctuel » et par KTO (plan B) ; les paires `chosen/rejected` viendront plus
  tard.
- `ppo_prompts.jsonl` : une ligne par question d'utilisateur : `{"id", "prompt": [...]}`.

Règles :

- **seulement** les conversations dont le titulaire (candidat ou session visiteur) a le
  consentement `model_improvement` **actif** (dernière ligne du journal) : un retrait exclut la
  conversation dès l'export suivant ;
- **anonymisation** (code, pas de LLM) : e-mails, téléphones, CIN et noms connus du titulaire
  remplacés par `[EMAIL]`, `[TELEPHONE]`, `[CIN]`, `[NOM]`.

    uv run python scripts/export_rlhf_dataset.py --out data/rlhf
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Consent, Conversation, Message, MessageFeedback, UserAccount

REWARD_FILE = "reward_dataset.jsonl"
PROMPTS_FILE = "ppo_prompts.jsonl"
#: Nombre maximal de messages de contexte gardés avant la question (comme la mémoire de l'agent).
DEFAULT_CONTEXT_MESSAGES = 10
CONSENT_TYPE = "model_improvement"

# --- Anonymisation -----------------------------------------------------------------------------

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# CIN tunisienne : 8 chiffres, annoncée par « CIN » / « carte d'identité » / « bataka ».
_CIN_KEYWORD = re.compile(
    r"(?i:\b(cin|c\.i\.n|carte d'identit[ée]|bataka|بطاقة))([^\d\n]{0,15})\d{8}\b"
)
# Téléphone : indicatif +216/00216 facultatif, puis 8 chiffres (espaces ou points permis)
# commençant par 2 à 9 (mobiles et fixes tunisiens). Le tiret est exclu pour ne pas
# confondre une année universitaire (« 2026-2027 ») avec un numéro.
_PHONE = re.compile(r"(?:(?:\+|00)216[\s.]?)?\b[2-9]\d(?:[\s.]?\d){6}\b")
# Reste : 8 chiffres commençant par 0 ou 1 → forme d'une CIN.
_CIN_BARE = re.compile(r"\b[01]\d{7}\b")
# Présentations courantes (français, dialecte en arabizi) : le ou les mots en majuscule qui
# suivent sont un nom.
_INTRO = re.compile(
    r"\b(?i:(je m'appelle|mon nom est|mon prénom est|ismi|esmi))\s+"
    r"([A-ZÀ-Ý][\w'-]+(?:\s+[A-ZÀ-Ý][\w'-]+)?)"
)


def anonymize(text: str, names: Iterable[str] = ()) -> str:
    """Remplace e-mails, CIN, téléphones et noms connus par des marqueurs."""
    out = _EMAIL.sub("[EMAIL]", text)
    out = _CIN_KEYWORD.sub(lambda m: f"{m.group(1)}{m.group(2)}[CIN]", out)
    out = _PHONE.sub("[TELEPHONE]", out)
    out = _CIN_BARE.sub("[CIN]", out)
    tokens = {t for n in names if n for t in re.split(r"\s+", n.strip()) if len(t) >= 3}
    for token in sorted(tokens, key=len, reverse=True):
        out = re.sub(rf"(?i)\b{re.escape(token)}\b", "[NOM]", out)
    out = re.sub(r"\[NOM\](?:\s+\[NOM\])+", "[NOM]", out)
    return _INTRO.sub(lambda m: f"{m.group(1)} [NOM]", out)


# --- Extraction depuis la base ----------------------------------------------------------------


@dataclass
class ExportResult:
    reward: list[dict[str, Any]] = field(default_factory=list)
    prompts: list[dict[str, Any]] = field(default_factory=list)
    conversations: int = 0


async def _latest_consent(
    session: AsyncSession, *, user_id: uuid.UUID | None, visitor_id: uuid.UUID | None
) -> bool:
    holder = Consent.user_id == user_id if user_id else Consent.visitor_session_id == visitor_id
    granted = await session.scalar(
        select(Consent.granted)
        .where(holder, Consent.consent_type == CONSENT_TYPE)
        .order_by(Consent.recorded_at.desc(), Consent.created_at.desc())
        .limit(1)
    )
    return bool(granted)


async def consented_conversations(session: AsyncSession) -> list[Conversation]:
    """Conversations dont le titulaire a le consentement `model_improvement` actif.

    Le dernier état est relu pour chaque titulaire (volume modeste : jeu du projet)."""
    rows = await session.scalars(
        select(Conversation).order_by(Conversation.created_at, Conversation.id)
    )
    kept: list[Conversation] = []
    cache: dict[tuple[Any, Any], bool] = {}
    for conv in rows:
        key = (conv.user_id, None if conv.user_id else conv.visitor_session_id)
        if key not in cache:
            cache[key] = await _latest_consent(session, user_id=key[0], visitor_id=key[1])
        if cache[key]:
            kept.append(conv)
    return kept


def _turn(role: str, content: str, names: Sequence[str]) -> dict[str, str]:
    return {"role": role, "content": anonymize(content, names)}


async def export_from_db(
    session: AsyncSession, context_messages: int = DEFAULT_CONTEXT_MESSAGES
) -> ExportResult:
    """Construit les deux jeux à partir des conversations consenties (anonymisées)."""
    result = ExportResult()
    for conv in await consented_conversations(session):
        names: list[str] = []
        if conv.user_id:
            full_name = await session.scalar(
                select(UserAccount.full_name).where(UserAccount.id == conv.user_id)
            )
            names = [full_name] if full_name else []
        rows = list(
            await session.execute(
                select(Message, MessageFeedback)
                .outerjoin(MessageFeedback, MessageFeedback.message_id == Message.id)
                .where(
                    and_(
                        Message.conversation_id == conv.id,
                        Message.role.in_(("user", "assistant")),
                        Message.content.is_not(None),
                    )
                )
                .order_by(Message.seq)
            )
        )
        if not rows:
            continue
        result.conversations += 1
        history: list[dict[str, str]] = []
        for msg, fb in rows:
            turn = _turn(msg.role, msg.content or "", names)
            if msg.role == "user":
                history.append(turn)
                result.prompts.append(
                    {"id": f"{conv.id}:{msg.seq}", "prompt": history[-context_messages:]}
                )
                continue
            if fb is not None and history and history[-1]["role"] == "user":
                result.reward.append(
                    {
                        "id": str(fb.id),
                        "prompt": history[-context_messages:],
                        "completion": turn["content"],
                        "label": 1 if fb.rating == "up" else 0,
                        "rating": fb.rating,
                        "reason": fb.reason,
                    }
                )
            history.append(turn)
    return result


# --- Écriture ---------------------------------------------------------------------------------


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            count += 1
    return count


def write_result(result: ExportResult, out_dir: Path) -> dict[str, int]:
    return {
        "conversations": result.conversations,
        "reward": write_jsonl(out_dir / REWARD_FILE, result.reward),
        "prompts": write_jsonl(out_dir / PROMPTS_FILE, result.prompts),
    }


async def _export_db(context_messages: int) -> ExportResult:
    from app.core.db import dispose_engine, get_sessionmaker

    try:
        async with get_sessionmaker()() as session:
            return await export_from_db(session, context_messages)
    finally:
        await dispose_engine()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export des données RLHF (JSONL).")
    parser.add_argument("--out", type=Path, default=Path("data/rlhf"))
    parser.add_argument("--context-messages", type=int, default=DEFAULT_CONTEXT_MESSAGES)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    result = asyncio.run(_export_db(args.context_messages))
    stats = write_result(result, args.out)
    print(
        f"{stats['conversations']} conversation(s) ; {stats['reward']} réponse(s) notée(s) "
        f"-> {args.out / REWARD_FILE} ; {stats['prompts']} prompt(s) -> {args.out / PROMPTS_FILE}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
