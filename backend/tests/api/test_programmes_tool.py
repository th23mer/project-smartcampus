"""Tests SA-20 : outils d'agent `search_catalogue` et `explore_paths_from` (sans LLM)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.tools.search_catalogue import (
    TOOLS,
    ExplorePathsInput,
    SearchCatalogueInput,
    explore_paths_from,
    search_catalogue,
)
from tests.api.conftest import World
from tests.api.test_programmes import add_bridge, add_programme

pytestmark = pytest.mark.db


async def test_search_catalogue_par_specialite_et_source(db_session: AsyncSession, world: World):
    w = world
    await add_programme(w, f"ING-{w.tag}", "Cycle ingénieur (test)", ptype="engineering")
    await add_programme(w, f"BR-{w.tag}", "Licence brouillon logiciel", status="draft")
    out = await search_catalogue(
        db_session, SearchCatalogueInput(query="génie LOGICIEL", institution=f"T{w.tag}")
    )
    assert out.total == 1 and not out.truncated
    hit = out.results[0]
    assert hit.programme_id == w.programme and hit.level == "licence"
    assert [s.code for s in hit.matched_specialities] == ["GL"]
    assert hit.source.entity_type == "programme" and hit.source.entity_id == w.programme
    assert hit.api_path == f"/api/v1/catalogue/programmes/{w.programme}"

    by_level = await search_catalogue(
        db_session, SearchCatalogueInput(institution=f"T{w.tag}", level="prepa")
    )
    assert by_level.total == 0
    limited = await search_catalogue(
        db_session, SearchCatalogueInput(institution=f"T{w.tag}", limit=1)
    )
    assert limited.total == 2 and len(limited.results) == 1 and limited.truncated


async def test_domaine_mis_dans_speciality_cherche_comme_mots_cles(
    db_session: AsyncSession, world: World
):
    """Cas réel : « informatique » passé en spécialité ne trouvait rien (« pas de formation »)."""
    scope = f"T{world.tag}"
    out = await search_catalogue(
        db_session,
        SearchCatalogueInput(institution=scope, level="licence", speciality="informatique"),
    )
    assert [h.programme_id for h in out.results] == [world.programme]
    assert out.notice and "mots-clés" in out.notice
    exact = await search_catalogue(
        db_session, SearchCatalogueInput(institution=scope, speciality="GL")
    )
    assert exact.total == 1 and exact.notice is None
    empty = await search_catalogue(
        db_session, SearchCatalogueInput(institution=scope, speciality="astronomie")
    )
    assert empty.total == 0 and empty.notice and "query seule" in empty.notice


async def test_mot_court_seulement_en_mot_entier(db_session: AsyncSession, world: World):
    """« IA » ne trouve plus « étudiants » ; les mots-outils ne filtrent pas."""
    w = world
    scope = f"T{w.tag}"
    await add_programme(w, f"ETU-{w.tag}", "Formation des étudiants (test)")
    target = await add_programme(
        w, f"DATA-{w.tag}", "Science des données", description_fr="Données, IA et statistique."
    )
    arabic = await add_programme(w, f"AR-{w.tag}", "Cursus arabe", name_ar="علوم البحر")

    async def found(query: str) -> list[uuid.UUID]:
        out = await search_catalogue(
            db_session, SearchCatalogueInput(query=query, institution=scope)
        )
        return [r.programme_id for r in out.results]

    assert await found("IA") == [target.id]
    assert await found("l") == [] and await found("بحر") == []
    assert await found("علوم") == [arabic.id]
    assert await found("licence en informatique") == [w.programme]
    hit = (
        await search_catalogue(db_session, SearchCatalogueInput(query="GL", institution=scope))
    ).results
    assert [s.code for s in hit[0].matched_specialities] == ["GL"]
    # « ici » est dans « logiciel » : la spécialité GL ne correspond pas.
    by_name = SearchCatalogueInput(speciality="ici", institution=scope)
    assert (await search_catalogue(db_session, by_name)).total == 0


async def test_search_catalogue_erreurs_structurees(db_session: AsyncSession, world: World):
    with pytest.raises(AppError) as info:
        await search_catalogue(db_session, SearchCatalogueInput(level="doctorat"))
    assert info.value.code == "VALIDATION_ERROR"
    with pytest.raises(ValueError):
        SearchCatalogueInput(limit=500)


async def test_explore_paths_from_duree_calculee(db_session: AsyncSession, world: World):
    w = world
    prepa = await add_programme(
        w, f"PREPA-{w.tag}", "Prépa intégrée (test)", ptype="preparatory", duration=2
    )
    eng = await add_programme(
        w, f"ING-{w.tag}", "Cycle ingénieur (test)", ptype="engineering", duration=3
    )
    lic = await add_programme(w, f"LIC2-{w.tag}", "Licence (test)", duration=3)
    await add_bridge(w, prepa.id, eng.id, entry=1, after=2)  # 2 + 3 = 5 ans
    await add_bridge(w, prepa.id, lic.id, entry=2, after=1)  # 1 + (3 - 2 + 1) = 3 ans
    await add_bridge(w, prepa.id, w.programme, entry=1, after=2, status="draft")

    out = await explore_paths_from(db_session, ExplorePathsInput(programme_code=prepa.code))
    assert out.from_programme.id == prepa.id
    assert [(o.to_programme.code, o.total_duration_years) for o in out.options] == [
        (lic.code, 3),
        (eng.code, 5),
    ]
    assert all(o.source.entity_type == "bridge" for o in out.options)

    with pytest.raises(AppError) as info:
        await explore_paths_from(db_session, ExplorePathsInput(programme_code="INCONNU"))
    assert info.value.code == "NOT_FOUND"
    with pytest.raises(AppError) as info:
        await explore_paths_from(db_session, ExplorePathsInput(programme_id=uuid.uuid4()))
    assert info.value.code == "NOT_FOUND"
    with pytest.raises(AppError) as info:
        await explore_paths_from(db_session, ExplorePathsInput())
    assert info.value.code == "VALIDATION_ERROR"


def test_contrats_json_schema():
    """Les schémas d'entrée sont exportables pour la déclaration des outils (E4)."""
    for name, (_fn, inp, out, description) in TOOLS.items():
        schema = inp.model_json_schema()
        assert schema["type"] == "object" and schema.get("additionalProperties") is False, name
        assert out.model_json_schema()["type"] == "object"
        assert description
