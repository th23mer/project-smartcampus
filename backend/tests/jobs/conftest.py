"""Fixtures des tests du worker (SA-49) : base db-test (transaction annulée) + Chroma de test.

Réutilisables par les scénarios de bout en bout (SA-50) : `worker_env` fournit une fabrique de
sessions liées à la connexion du test (mode savepoint), un stockage local temporaire, le
Chroma de test et un modèle d'embedding actif conforme aux doublures de `tests/rag/doubles.py`.
"""

from __future__ import annotations

from tests.api.conftest import (  # noqa: F401  (fixtures réexportées pour pytest)
    World,
    api,
    api_migrated,
    db_conn,
    db_session,
    world,
)
from tests.jobs.helpers import worker_env  # noqa: F401
from tests.rag.conftest import chroma_store  # noqa: F401
