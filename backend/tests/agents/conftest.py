"""Fixtures des tests de l'agent : même base réelle que `tests/api` (transaction annulée)."""

from tests.api.conftest import (  # noqa: F401  (fixtures réexportées pour pytest)
    api,
    api_migrated,
    db_conn,
    db_session,
    world,
)
