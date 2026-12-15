"""Activer le faux embedder (`fake-hash-embedder`) sur une base déjà semée (dev).

Tant que `RAG_COMPONENTS=fake` (avant SA-44 / SA-45), le worker n'indexe qu'avec le faux
embedder de `app/rag/fakes.py` : le modèle d'embedding **actif** en base doit avoir les mêmes
nom, révision et dimension, sinon les jobs `upsert` restent en file. Une base semée avant le
2026-12-15 a `BAAI/bge-m3` actif ; ce script, dans une seule transaction :

1. crée la ligne `fake-hash-embedder` si elle manque ;
2. désactive tout autre modèle actif (il reste enregistré, rien n'est supprimé) ;
3. active `fake-hash-embedder` (contrainte `uq_embedding_model_active` : un seul actif).

Idempotent : relancé, il ne change rien. Refusé en production et si `RAG_COMPONENTS` n'est
pas `fake`. Lancement (depuis `backend/`) :

    uv run python scripts/activate_fake_embedder.py
    uv run python scripts/activate_fake_embedder.py --database-url URL
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = SCRIPTS_DIR.parent
for _path in (BACKEND_DIR, SCRIPTS_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from seed import to_sync_url  # noqa: E402
from seed_data.embedding import FAKE_EMBEDDING_MODEL  # noqa: E402
from sqlalchemy import create_engine, select, update  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.models import EmbeddingModel  # noqa: E402


def activate_fake_embedder(session: Session) -> str:
    """Rend le faux embedder seul modèle actif ; renvoie un compte rendu court."""
    spec = dict(FAKE_EMBEDDING_MODEL)
    name, revision = spec.pop("name"), spec.pop("revision")
    model = session.scalars(
        select(EmbeddingModel).where(
            EmbeddingModel.name == name, EmbeddingModel.revision == revision
        )
    ).one_or_none()
    if model is not None and model.is_active:
        return f"{name}@{revision} est déjà le modèle actif : rien à faire."
    others = session.execute(
        update(EmbeddingModel)
        .where(EmbeddingModel.is_active)
        .values(is_active=False)
        .returning(EmbeddingModel.name, EmbeddingModel.revision)
    ).all()
    # Le désactivé doit être écrit avant l'activation (index unique partiel).
    session.flush()
    if model is None:
        spec["is_active"] = True
        session.add(EmbeddingModel(name=name, revision=revision, **spec))
        created = " (ligne créée)"
    else:
        if model.dimension != spec["dimension"]:
            raise SystemExit(
                f"Erreur : {name}@{revision} est enregistré en dimension {model.dimension}, "
                f"le faux embedder produit {spec['dimension']}."
            )
        model.is_active = True
        created = ""
    session.flush()
    previous = ", ".join(f"{n}@{r}" for n, r in others) or "aucun"
    return f"{name}@{revision} activé{created} ; désactivé : {previous}."


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Active le faux embedder (RAG_COMPONENTS=fake) sur une base déjà semée."
    )
    parser.add_argument(
        "--database-url",
        help="URL de la base (rôle applicatif). Défaut : DATABASE_URL (.env ou environnement).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    from app.core.config import get_settings

    settings = get_settings()
    if settings.app_env == "prod":
        print("ERREUR : interdit en production.", file=sys.stderr)
        return 2
    if settings.rag_components != "fake":
        print(
            f"ERREUR : RAG_COMPONENTS={settings.rag_components} : le faux embedder ne sert "
            "qu'avec RAG_COMPONENTS=fake.",
            file=sys.stderr,
        )
        return 2
    url = args.database_url or settings.database_url
    if not url:
        print("ERREUR : aucune base indiquée (--database-url ou DATABASE_URL).", file=sys.stderr)
        return 2
    engine = create_engine(to_sync_url(url))
    try:
        with Session(engine) as session, session.begin():
            print(activate_fake_embedder(session))
    except SQLAlchemyError as exc:
        print(f"ERREUR (aucune modification écrite) : {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
