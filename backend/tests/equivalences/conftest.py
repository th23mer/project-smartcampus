"""Fixtures des équivalences : PostgreSQL réel, stockage réel (`LocalFileStorage`), LLM et
embedder remplacés par des doublures de test (voir `helpers.py`)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from app.core.storage import LocalFileStorage, get_storage
from tests.api.conftest import (  # noqa: F401 (fixtures pytest réexportées)
    World,
    api,
    api_migrated,
    api_raw,
    db_conn,
    db_session,
    world,
)
from tests.equivalences.helpers import Scene, app_of, build_scene


@pytest.fixture
def storage(tmp_path: Path, api: httpx.AsyncClient) -> Iterator[LocalFileStorage]:  # noqa: F811
    store = LocalFileStorage(tmp_path / "storage")
    app = app_of(api)
    app.dependency_overrides[get_storage] = lambda: store
    yield store
    app.dependency_overrides.pop(get_storage, None)


@pytest.fixture
async def scene(
    world: World,  # noqa: F811
    api: httpx.AsyncClient,  # noqa: F811
    db_conn,  # noqa: F811
    storage: LocalFileStorage,
) -> Scene:
    return await build_scene(world, api, db_conn, storage)
