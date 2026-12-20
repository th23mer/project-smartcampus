"""Questions de test de la banque QCM (SA-78), chargées en **brouillon**.

Lancement (depuis `backend/`, après `alembic upgrade head` et `scripts/import_official.py`) :
    uv run python scripts/seed_qcm.py                      # base de dev (DATABASE_URL)
    uv run python scripts/seed_qcm.py --database-url URL   # autre base

Les questions sont dans `seed_data/qcm_questions.json`. Elles ont été proposées par l'IA
(`origin = ai_generated`) : un responsable doit les valider avant tout usage, ce que ce script
ne fait jamais. Chaque question est contrôlée par le même schéma que l'API.

Idempotence : une question est reconnue par (formation, énoncé), quel que soit son état ; elle
n'est ni recréée, ni modifiée si elle existe déjà. Tout est écrit dans une seule transaction.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
for _path in (SCRIPTS_DIR.parent, SCRIPTS_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from import_official import to_sync_url  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.models import McqQuestion, Programme, Speciality, StatusHistory  # noqa: E402
from app.schemas.qcm import QcmQuestionCreate  # noqa: E402

DATA_FILE = SCRIPTS_DIR / "seed_data" / "qcm_questions.json"


def load_questions(
    path: Path = DATA_FILE,
) -> list[tuple[str | None, str | None, QcmQuestionCreate]]:
    """Lit et contrôle les questions : (formation, spécialité, question), codes ou None."""
    rows: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    return [
        (row.pop("programme_code"), row.pop("speciality_code"), QcmQuestionCreate(**row))
        for row in rows
    ]


def seed_questions(session: Session) -> tuple[int, int]:
    """Crée les questions absentes ; renvoie (créées, déjà présentes)."""
    questions = load_questions()
    programmes = {code: pid for code, pid in session.execute(select(Programme.code, Programme.id))}
    specialities = {
        (pid, code): sid
        for pid, code, sid in session.execute(
            select(Speciality.programme_id, Speciality.code, Speciality.id)
        )
    }
    unknown = {code for code, _, _ in questions if code and code not in programmes}
    unknown |= {
        f"{code}/{spec}"
        for code, spec, _ in questions
        if spec and code in programmes and (programmes[code], spec) not in specialities
    }
    if unknown:
        raise ValueError(f"absents du catalogue : {', '.join(sorted(unknown))}")
    known = {(q.programme_id, q.stem) for q in session.scalars(select(McqQuestion))}
    created = 0
    for code, spec, data in questions:
        programme_id = programmes[code] if code else None
        if (programme_id, data.stem) in known:
            continue
        question = McqQuestion(
            **data.model_dump(exclude={"programme_id", "speciality_id"}),
            programme_id=programme_id,
            speciality_id=specialities[(programme_id, spec)] if spec else None,
            status="draft",
        )
        session.add(question)
        session.flush()
        session.add(
            StatusHistory(
                entity_type="mcq_question",
                entity_id=question.id,
                from_status=None,
                to_status="draft",
                actor_type="ai_agent",
                requires_human=False,
                metadata_={"source": "seed_qcm"},
            )
        )
        created += 1
    return created, len(questions) - created


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Charge les questions de test du QCM (SA-78).")
    parser.add_argument("--database-url", help="base visée (défaut : DATABASE_URL)")
    args = parser.parse_args(argv)
    settings = get_settings()
    url = args.database_url or settings.database_url
    if not url:
        print("ERREUR : aucune base indiquée (--database-url ou DATABASE_URL).", file=sys.stderr)
        return 2
    if settings.app_env == "prod":
        print("ERREUR : les questions de test sont interdites en production.", file=sys.stderr)
        return 2
    engine = create_engine(to_sync_url(url))
    try:
        with Session(engine) as session, session.begin():
            created, existing = seed_questions(session)
    except (SQLAlchemyError, ValueError) as exc:
        print(f"ERREUR (aucune question écrite) : {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    print(f"Questions QCM : {created} créée(s) en brouillon, {existing} déjà présente(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
