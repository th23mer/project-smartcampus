"""Enregistrer et activer BGE-M3, le modèle d'embedding des documents (suite de SA-45).

L'indexation attend tant qu'aucune ligne de `embedding_model` n'est active. Ce script crée cette
ligne (ou réutilise l'existante) et l'active, en **une transaction**. Les caractéristiques viennent
de `BgeM3Embedder` (`app/rag/bge_m3.py`) ; les poids ne sont ni lus ni chargés.

    uv run python scripts/activate_embedding_model.py --dry-run   # montre, n'écrit rien
    uv run python scripts/activate_embedding_model.py
    uv run python scripts/activate_embedding_model.py --replace   # un autre modèle est actif

Documents existants :

- un job enregistré sans modèle part tout seul : le worker lui donne le modèle actif ;
- un job en file pour un autre modèle serait ignoré par le worker (`model_inactive`) : il est
  redirigé vers BGE-M3, ou clos si la version a déjà un job valable ;
- une version indexée avec un autre modèle n'est plus citée dès l'activation (la vue
  `v_searchable_chunk` ne garde que le modèle actif) : elle repasse `not_indexed` et une
  réindexation est mise en file. Ses anciens passages restent en base, jamais cités ;
- une version en échec attend une relance manuelle, comme d'habitude (SA-14 §5.4).

Relancé, le script ne change rien, sauf réparer une version restée sans job. Deux lancements
simultanés passent l'un après l'autre. Le rôle applicatif (`DATABASE_URL`) suffit.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import dispose_engine, get_sessionmaker
from app.models import Document, DocumentVersion, EmbeddingModel, Job, SyncJob
from app.rag.bge_m3 import BgeM3Embedder
from app.services.documents.changes import (
    ACTIVE_JOB_STATUSES,
    DocumentChange,
    SyncOperation,
    SyncTrigger,
    build_dedup_key,
    record_change,
)

#: BGE-M3 produit des vecteurs normalisés, comparés par cosinus (défaut de `search_text`).
DISTANCE = "cosine"

#: Attente du verrou sur `embedding_model`, puis des lignes (moins que `deadlock_timeout`, 1 s :
#: en cas de croisement avec une requête de l'application, c'est le script qui renonce).
MODEL_LOCK_TIMEOUT = "10s"
ROW_LOCK_TIMEOUT = "500ms"
#: Codes PostgreSQL « verrou non obtenu » et « interblocage ».
LOCK_ERRORS = frozenset({"55P03", "40P01"})


class ActivationRefusedError(RuntimeError):
    """Activation refusée : rien n'est écrit."""


@dataclass
class ActivationReport:
    """Ce que l'activation a changé."""

    created: bool = False
    activated: bool = False
    replaced: str | None = None
    jobs_redirected: int = 0
    jobs_closed: int = 0
    versions_to_reindex: int = 0
    #: Parmi elles, versions publiées : plus citées avant leur réindexation.
    published_to_reindex: int = 0
    versions_requeued: int = 0


@dataclass
class IndexState:
    """État des versions non archivées."""

    indexed: int = 0
    waiting: int = 0
    #: Parmi les versions en attente : réindexations après un changement de modèle.
    reindexing: int = 0
    failed: int = 0


def _label(model: EmbeddingModel) -> str:
    return f"{model.name}@{model.revision}"


def _expected() -> dict[str, object]:
    return {
        "dimension": BgeM3Embedder.dimension,
        "max_input_tokens": BgeM3Embedder.max_input_tokens,
        "distance": DISTANCE,
    }


async def _find_bge_m3(session: AsyncSession) -> EmbeddingModel | None:
    return await session.scalar(
        select(EmbeddingModel)
        .where(
            EmbeddingModel.name == BgeM3Embedder.model_name,
            EmbeddingModel.revision == BgeM3Embedder.model_revision,
        )
        .execution_options(populate_existing=True)
    )


def _alive_versions():
    """Versions encore utiles : ni archivées, ni d'un document archivé, ni retirées."""
    return (
        select(DocumentVersion)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            DocumentVersion.publication_status != "archived",
            Document.archived_at.is_(None),
            DocumentVersion.index_status != "removed",
        )
        .order_by(DocumentVersion.created_at, DocumentVersion.id)
        .execution_options(populate_existing=True)
    )


def _active_upserts():
    return (
        select(Job, SyncJob)
        .join(SyncJob, SyncJob.job_id == Job.id)
        .where(
            Job.status.in_(ACTIVE_JOB_STATUSES),
            SyncJob.operation == SyncOperation.UPSERT.value,
        )
        .order_by(Job.created_at, Job.id)
        .execution_options(populate_existing=True)
    )


async def _check_other_active(
    session: AsyncSession, active: EmbeddingModel, *, replace: bool
) -> None:
    if replace:
        return
    indexed, published = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(DocumentVersion.publication_status == "published"),
            )
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(
                DocumentVersion.index_status == "indexed",
                DocumentVersion.indexed_model_id == active.id,
                DocumentVersion.publication_status != "archived",
                Document.archived_at.is_(None),
            )
        )
    ).one()
    raise ActivationRefusedError(
        f"un autre modèle est actif : {_label(active)}. Le remplacer rend ses passages "
        f"inutilisables : {indexed} version(s) à réindexer, dont {published} publiée(s) qui ne "
        "seront plus citées avant leur réindexation. Aucun document n'est supprimé. "
        "Pour remplacer : ajouter --replace."
    )


async def _redirect_jobs(
    session: AsyncSession, target_id: uuid.UUID, report: ActivationReport
) -> set[uuid.UUID]:
    """Jobs en file visant un autre modèle → BGE-M3. Renvoie les versions qui ont un job."""
    jobs = (await session.execute(_active_upserts().with_for_update(of=Job))).all()
    covered = {
        sync.document_version_id for _, sync in jobs if sync.embedding_model_id in (None, target_id)
    }
    for job, sync in jobs:
        if sync.embedding_model_id in (None, target_id) or job.status == "running":
            continue
        if sync.document_version_id in covered:
            # Même issue que dans le worker pour un modèle inactif : l'historique reste lisible.
            job.status = "skipped"
            job.result = {"operation": sync.operation, "reason": "model_inactive"}
            job.finished_at = func.now()
            report.jobs_closed += 1
        else:
            job.dedup_key = build_dedup_key(
                document_version_id=sync.document_version_id,
                operation=sync.operation,
                embedding_model_id=target_id,
            )
            sync.embedding_model_id = target_id
            covered.add(sync.document_version_id)
            report.jobs_redirected += 1
        await session.flush()
    return covered


async def _requeue_versions(
    session: AsyncSession,
    target_id: uuid.UUID,
    covered: set[uuid.UUID],
    report: ActivationReport,
) -> None:
    """Versions indexées avec un autre modèle, ou restées sans job : une indexation en file."""
    for version in (await session.scalars(_alive_versions())).all():
        stale = version.index_status == "indexed" and version.indexed_model_id != target_id
        if stale:
            version.index_status = "not_indexed"
            version.indexed_model_id, version.indexed_at = None, None
            report.versions_to_reindex += 1
            report.published_to_reindex += version.publication_status == "published"
        elif version.index_status in ("indexed", "failed"):
            continue
        if version.id in covered:
            continue
        await record_change(
            session,
            document_version=version,
            change=DocumentChange.MODEL_CHANGED if stale else DocumentChange.VERSION_ADDED,
            requested_by=None,
        )
        report.versions_requeued += 1
    await session.flush()


async def activate_bge_m3(session: AsyncSession, *, replace: bool = False) -> ActivationReport:
    """Active BGE-M3 dans la transaction de l'appelant, sans commit.

    Lève `ActivationRefusedError` avant toute écriture.
    """
    # Verrou exclusif : une requête qui a lu le modèle actif finit avant nous, une autre attend
    # la fin. Aucun job ne peut donc être enregistré pour l'ancien modèle après notre passage.
    await session.execute(text(f"SET LOCAL lock_timeout = '{MODEL_LOCK_TIMEOUT}'"))
    await session.execute(text("LOCK TABLE embedding_model IN ACCESS EXCLUSIVE MODE"))
    await session.execute(text(f"SET LOCAL lock_timeout = '{ROW_LOCK_TIMEOUT}'"))

    report = ActivationReport()
    model = await _find_bge_m3(session)
    if model is not None:
        different = [
            f"{name} = {getattr(model, name)} en base, {value} attendu"
            for name, value in _expected().items()
            if getattr(model, name) != value
        ]
        if different:
            raise ActivationRefusedError(
                f"{_label(model)} existe déjà avec d'autres caractéristiques "
                f"({' ; '.join(different)}). Corriger ou renommer cette ligne à la main."
            )

    active = await session.scalar(
        select(EmbeddingModel)
        .where(EmbeddingModel.is_active)
        .execution_options(populate_existing=True)
    )
    already_active = active is not None and model is not None and active.id == model.id
    if active is not None and not already_active:
        await _check_other_active(session, active, replace=replace)
    if not already_active:
        running = await session.scalar(
            select(func.count())
            .select_from(Job)
            .join(SyncJob, SyncJob.job_id == Job.id)
            .where(Job.status == "running", SyncJob.operation == SyncOperation.UPSERT.value)
        )
        if running:
            raise ActivationRefusedError(
                f"{running} indexation(s) en cours avec l'ancien modèle. Attendre leur fin ou "
                "arrêter le worker. Si un worker a été tué, son job est repris par un worker "
                "au bout de 10 minutes : relancer ensuite cette commande."
            )

    if active is not None and not already_active:
        report.replaced = _label(active)
        active.is_active = False
        await session.flush()  # avant l'activation : un seul modèle actif (index unique)
    if model is None:
        model = EmbeddingModel(
            name=BgeM3Embedder.model_name,
            revision=BgeM3Embedder.model_revision,
            is_active=True,
            **_expected(),
        )
        session.add(model)
        report.created = True
    report.activated = not already_active
    model.is_active = True
    await session.flush()

    covered = await _redirect_jobs(session, model.id, report)
    await _requeue_versions(session, model.id, covered, report)
    return report


async def read_state(session: AsyncSession) -> IndexState:
    """État réel de l'indexation avec BGE-M3 (lecture seule)."""
    model = await _find_bge_m3(session)
    triggers: dict[uuid.UUID, set[str]] = {}
    for _, sync in (await session.execute(_active_upserts())).all():
        triggers.setdefault(sync.document_version_id, set()).add(sync.trigger)
    state = IndexState()
    for version in (await session.scalars(_alive_versions())).all():
        if (
            model is not None
            and version.index_status == "indexed"
            and version.indexed_model_id == model.id
        ):
            state.indexed += 1
        elif version.id in triggers:
            state.waiting += 1
            state.reindexing += SyncTrigger.MODEL_CHANGED.value in triggers[version.id]
        elif version.index_status == "failed":
            state.failed += 1
    return state


def render(
    report: ActivationReport,
    state: IndexState,
    *,
    target: str,
    rag_components: str,
    dry_run: bool,
) -> str:
    """Compte rendu affiché : changements, état réel, étapes restantes."""
    name = f"{BgeM3Embedder.model_name}@{BgeM3Embedder.model_revision}"
    lines = [f"Base : {target}"]
    if dry_run:
        lines.append("ESSAI (--dry-run) : rien n'est écrit. Voici ce que ferait la commande.")
    lines += ["", "Changements"]
    if report.activated:
        origin = "ligne créée" if report.created else "ligne existante réutilisée"
        lines.append(f"  Modèle activé : {name} ({origin})")
    else:
        lines.append(f"  Modèle déjà actif : {name}")
    if report.replaced:
        lines.append(f"  Modèle désactivé : {report.replaced} (ligne conservée)")
    lines += [
        f"  Versions à réindexer (autre modèle) : {report.versions_to_reindex}, dont "
        f"{report.published_to_reindex} publiée(s), non citées en attendant",
        f"  Indexations mises en file : {report.versions_requeued}",
        f"  Jobs en file redirigés vers BGE-M3 : {report.jobs_redirected} ; "
        f"clos car en double : {report.jobs_closed}",
        "",
        "État après l'essai (annulé)" if dry_run else "État",
        f"  Versions indexées avec BGE-M3 : {state.indexed}",
        f"  Versions en attente d'indexation : {state.waiting}, dont {state.reindexing} "
        "à réindexer après un changement de modèle",
        f"  Versions en échec, à relancer à la main : {state.failed}",
        "",
        "Reste à faire",
        "  1. RAG_COMPONENTS=bge-m3 pour l'API et le worker "
        f"(vu par cette commande : {rag_components})",
        "  2. BGE_M3_ONNX_DIR : dossier des quatre fichiers ONNX, pour le worker",
        "  3. Redémarrer l'API et le worker : les versions en attente partent seules",
        "  Détail : backend/app/rag/README.md",
    ]
    return "\n".join(lines)


async def run(*, replace: bool, dry_run: bool) -> str:
    settings = get_settings()
    url = make_url(settings.database_url)
    try:
        async with get_sessionmaker()() as session:
            report = await activate_bge_m3(session, replace=replace)
            state = await read_state(session)
            if dry_run:
                await session.rollback()
            else:
                await session.commit()
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) in LOCK_ERRORS:
            raise ActivationRefusedError(
                "la base est occupée par une autre opération. Relancer dans un instant."
            ) from exc
        raise
    finally:
        await dispose_engine()
    return render(
        report,
        state,
        target=f"{url.database} sur {url.host}:{url.port or 5432}",
        rag_components=settings.rag_components,
        dry_run=dry_run,
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Enregistrer et activer le modèle BGE-M3.")
    parser.add_argument(
        "--replace",
        action="store_true",
        help="remplacer un autre modèle actif (ses documents sont à réindexer)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="montrer les changements sans rien écrire"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    if not get_settings().database_url:
        raise SystemExit("Erreur : DATABASE_URL n'est pas définie.")
    try:
        print(asyncio.run(run(replace=args.replace, dry_run=args.dry_run)))
    except ActivationRefusedError as exc:
        raise SystemExit(f"Refusé, rien n'est écrit : {exc}") from exc


if __name__ == "__main__":
    main()
