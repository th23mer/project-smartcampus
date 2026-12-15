"""Passe d'expiration des versions de documents (SA-50, SA-14 §5.1 et §5.5).

Une version publiée dont `valid_to` (borne exclue) est passée n'est déjà plus citable : la vue
`v_searchable_chunk` filtre par date. Cette passe l'**archive** (`published → archived`, trace
`status_history` d'acteur `system`) et crée le job `vector_sync` `delete` (`trigger = expired`)
qui retirera ses passages de PostgreSQL et de Chroma. Elle est idempotente (aucun doublon de
job) et ne relance pas un retrait en échec (relance manuelle).

Lancement (à planifier une fois par jour, par cron ou par le worker de jobs) :

    uv run python -m app.jobs.expire_versions
"""

from __future__ import annotations

import asyncio

from app.core.db import dispose_engine, get_sessionmaker
from app.services.documents.recovery import ExpirationReport, expire_versions


async def run_once() -> ExpirationReport:
    """Une passe dans une transaction courte, validée à la fin."""
    async with get_sessionmaker()() as session:
        report = await expire_versions(session)
        await session.commit()
    return report


async def main() -> None:
    report = await run_once()
    await dispose_engine()
    print(
        f"Date de référence : {report.today} ; versions archivées : {len(report.archived)} ; "
        f"retraits mis en file : {len(report.queued)} ; "
        f"en attente de relance manuelle : {len(report.waiting_manual_retry)}"
    )


if __name__ == "__main__":
    asyncio.run(main())
