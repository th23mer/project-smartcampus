"""Tests SA-78 : banque de questions QCM et critères d'évaluation par formation.

Base `db-test` réelle, transaction annulée à la fin de chaque test (voir `conftest.py`).
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.api.conftest import World, headers

pytestmark = pytest.mark.db

CRITERIA = {
    "items": [
        {"key": "motivation", "label_fr": "Motivation", "weight_percent": 20},
        {"key": "logique", "label_fr": "Logique", "weight_percent": 30},
        {"key": "bases", "label_fr": "Bases scolaires", "weight_percent": 50},
    ]
}


def choice(programme: uuid.UUID | None = None, **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "programme_id": str(programme) if programme else None,
        "topic": "suites",
        "criterion_key": "logique",
        "difficulty": 1,
        "stem": "Quel nombre complète la suite 3, 6, 12, 24 ?",
        "options": [
            {"key": "A", "text": "30"},
            {"key": "B", "text": "36"},
            {"key": "C", "text": "48"},
        ],
        "correct_keys": ["C"],
    }
    return body | over


def open_question(programme: uuid.UUID | None = None, **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "programme_id": str(programme) if programme else None,
        "question_type": "open",
        "topic": "motivation",
        "criterion_key": "motivation",
        "difficulty": 1,
        "stem": "Pourquoi as-tu choisi cette formation ?",
        "expected_points": ["un intérêt concret", "un exemple personnel"],
    }
    return body | over


async def create(api: httpx.AsyncClient, h: dict[str, str], body: dict[str, Any]) -> dict:
    r = await api.post("/qcm-questions", json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


async def set_criteria(api: httpx.AsyncClient, w: World) -> None:
    r = await api.put(f"/qcm-criteria/{w.programme}", json=CRITERIA, headers=w.h_lead_a())
    assert r.status_code == 200, r.text


async def h_interview(w: World) -> dict[str, str]:
    user = await w.user("entretiens")
    await w.commit()
    return headers("interview_lead", user=user)


def reason(r: httpx.Response) -> str:
    return r.json()["error"]["details"]["reason"]


# --- Questions ------------------------------------------------------------------------------------


async def test_cycle_de_vie(world: World, api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    h = world.h_lead_a()
    await set_criteria(api, world)
    q = await create(api, h, choice(world.programme))
    assert q["status"] == "draft" and q["origin"] == "staff"
    assert q["programme_code"] == world.programme_code
    assert q["created_by"] == str(world.lead_a) and q["validated_by"] is None

    url = f"/qcm-questions/{q['id']}"
    r = await api.patch(url, json={"difficulty": 2, "explanation": "On double."}, headers=h)
    assert r.status_code == 200, r.text
    assert (r.json()["difficulty"], r.json()["explanation"]) == (2, "On double.")

    r = await api.post(f"{url}/validate", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "validated" and r.json()["validated_by"] == str(world.lead_a)

    # Validée : ni modifiable, ni validable une seconde fois.
    r = await api.patch(url, json={"difficulty": 3}, headers=h)
    assert r.status_code == 409 and reason(r) == "only_draft_is_editable"
    r = await api.post(f"{url}/validate", headers=h)
    assert r.status_code == 409 and reason(r) == "only_draft_can_be_validated"

    r = await api.patch(url, json={"status": "retired", "reason": "Trop connue"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "retired" and r.json()["retired_at"]
    r = await api.patch(url, json={"status": "retired"}, headers=h)
    assert r.status_code == 409 and reason(r) == "already_retired"

    rows = (
        await db_session.execute(
            text(
                "SELECT from_status, to_status, requires_human, reason FROM status_history "
                "WHERE entity_type = 'mcq_question' AND entity_id = :id"
            ),
            {"id": q["id"]},
        )
    ).all()
    assert {tuple(x) for x in rows} == {
        (None, "draft", False, None),
        ("draft", "validated", True, None),
        ("validated", "retired", False, "Trop connue"),
    }


async def test_question_refusee_sans_validation(world: World, api: httpx.AsyncClient) -> None:
    """SA-3 P8 : `draft → retired` est permis, sans validateur."""
    q = await create(api, world.h_lead_a(), choice(world.programme))
    r = await api.patch(
        f"/qcm-questions/{q['id']}", json={"status": "retired"}, headers=world.h_lead_a()
    )
    assert r.status_code == 200, r.text
    assert r.json()["validated_by"] is None


async def test_question_ouverte(world: World, api: httpx.AsyncClient) -> None:
    await set_criteria(api, world)
    q = await create(api, world.h_lead_a(), open_question(world.programme))
    assert q["options"] == [] and q["correct_keys"] == []
    assert q["expected_points"] == ["un intérêt concret", "un exemple personnel"]
    r = await api.post(f"/qcm-questions/{q['id']}/validate", headers=world.h_lead_a())
    assert r.status_code == 200, r.text


@pytest.mark.parametrize(
    "over",
    [
        {"correct_keys": ["D"]},
        {"correct_keys": []},
        {"correct_keys": ["A", "B"]},
        {"options": [{"key": "C", "text": "48"}]},
        {"options": [{"key": "C", "text": "48"}, {"key": "C", "text": "30"}]},
        {"options": [{"key": "A", "text": "Oui"}, {"key": "C", "text": "oui"}]},
        {"expected_points": ["inutile"]},
        {"question_type": "open"},
        {"difficulty": 6},
        {"difficulty": 0},
        {"criterion_key": "Pas Valide"},
        {"origin": "ai_generated"},
        {"generator_model": "qwen3"},
        {"stem": "   "},
        {"status": "validated"},
    ],
)
async def test_saisies_refusees(world: World, api: httpx.AsyncClient, over: dict) -> None:
    r = await api.post(
        "/qcm-questions", json=choice(world.programme, **over), headers=world.h_lead_a()
    )
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_correction_incoherente_refusee(world: World, api: httpx.AsyncClient) -> None:
    h = world.h_lead_a()
    q = await create(api, h, choice(world.programme))
    url = f"/qcm-questions/{q['id']}"
    for body in (
        {"correct_keys": ["F"]},
        {"question_type": "open"},
        {"stem": None},
        {},
        {"status": "retired", "difficulty": 2},
        {"reason": "sans retrait"},
    ):
        r = await api.patch(url, json=body, headers=h)
        assert r.status_code == 422, (body, r.text)
    r = await api.get(url, headers=h)
    assert r.json()["correct_keys"] == ["C"] and r.json()["question_type"] == "choice"


async def test_doublon(world: World, api: httpx.AsyncClient) -> None:
    h = world.h_lead_a()
    first = await create(api, h, choice(world.programme))
    same = choice(world.programme, stem=first["stem"].upper())
    r = await api.post("/qcm-questions", json=same, headers=h)
    assert r.status_code == 409 and reason(r) == "duplicate_question"
    # Une question retirée ne bloque plus.
    await api.patch(f"/qcm-questions/{first['id']}", json={"status": "retired"}, headers=h)
    await create(api, h, same)


async def test_question_ia_reste_un_brouillon(world: World, api: httpx.AsyncClient) -> None:
    q = await create(
        api,
        world.h_lead_a(),
        choice(world.programme, origin="ai_generated", generator_model="modele-fictif"),
    )
    assert q["status"] == "draft" and q["origin"] == "ai_generated"


async def test_filtres_et_pagination(world: World, api: httpx.AsyncClient) -> None:
    hi = await h_interview(world)
    common = await create(api, hi, choice(stem="Question commune 100% logique ?"))
    easy = await create(api, hi, choice(world.programme, stem="Question facile ?"))
    hard = await create(api, hi, choice(world.programme, stem="Question dure ?", difficulty=5))
    opened = await create(api, hi, open_question(world.programme))

    async def ids(**params: Any) -> set[str]:
        r = await api.get("/qcm-questions", params=params, headers=hi)
        assert r.status_code == 200, r.text
        return {i["id"] for i in r.json()["items"]}

    pid = str(world.programme)
    assert await ids(programme_id=pid) == {easy["id"], hard["id"], opened["id"]}
    assert common["id"] in await ids(common=True) and easy["id"] not in await ids(common=True)
    assert await ids(programme_id=pid, difficulty=5) == {hard["id"]}
    assert await ids(programme_id=pid, question_type="open") == {opened["id"]}
    assert await ids(programme_id=pid, criterion_key="motivation") == {opened["id"]}
    assert await ids(programme_id=pid, topic="SUITES") == {easy["id"], hard["id"]}
    assert await ids(q="100%") == {common["id"]}  # « % » n'est pas un joker
    assert await ids(programme_id=pid, status="validated") == set()

    r = await api.get("/qcm-questions", params={"programme_id": pid, "page_size": 2}, headers=hi)
    assert len(r.json()["items"]) == 2 and r.json()["meta"]["total_items"] == 3


# --- Droits ---------------------------------------------------------------------------------------


async def test_candidat_et_direction_refuses(world: World, api: httpx.AsyncClient) -> None:
    q = await create(api, world.h_lead_a(), choice(world.programme))
    for h in (world.h_candidate(), world.h_direction()):
        for method, path, body in (
            ("GET", "/qcm-questions", None),
            ("GET", f"/qcm-questions/{q['id']}", None),
            ("POST", "/qcm-questions", choice(world.programme)),
            ("PATCH", f"/qcm-questions/{q['id']}", {"difficulty": 2}),
            ("POST", f"/qcm-questions/{q['id']}/validate", None),
            ("GET", f"/qcm-criteria/{world.programme}", None),
            ("PUT", f"/qcm-criteria/{world.programme}", CRITERIA),
        ):
            r = await api.request(method, path, json=body, headers=h)
            assert r.status_code == 403, (method, path, r.text)
            assert "correct_keys" not in r.text


async def test_perimetre_des_responsables(world: World, api: httpx.AsyncClient) -> None:
    iit, isb = world.h_lead_a(), world.h_isb()
    q = await create(api, iit, choice(world.programme))
    url = f"/qcm-questions/{q['id']}"

    for r in (
        await api.get(url, headers=isb),
        await api.patch(url, json={"difficulty": 2}, headers=isb),
        await api.post(f"{url}/validate", headers=isb),
        await api.post("/qcm-questions", json=choice(world.programme), headers=isb),
        await api.get(f"/qcm-criteria/{world.programme}", headers=isb),
        await api.put(f"/qcm-criteria/{world.programme}", json=CRITERIA, headers=isb),
    ):
        assert r.status_code == 403 and reason(r) == "out_of_scope", r.text
    r = await api.get("/qcm-questions", params={"page_size": 100}, headers=isb)
    assert q["id"] not in {i["id"] for i in r.json()["items"]}


async def test_questions_communes(world: World, api: httpx.AsyncClient) -> None:
    """Lues par tous les responsables, gérées par le responsable entretiens."""
    hi = await h_interview(world)
    r = await api.post("/qcm-questions", json=choice(), headers=world.h_lead_a())
    assert r.status_code == 403 and reason(r) == "common_question"
    q = await create(api, hi, choice())
    r = await api.get(f"/qcm-questions/{q['id']}", headers=world.h_isb())
    assert r.status_code == 200 and r.json()["programme_code"] is None
    r = await api.post(f"/qcm-questions/{q['id']}/validate", headers=world.h_lead_a())
    assert r.status_code == 403
    r = await api.post(f"/qcm-questions/{q['id']}/validate", headers=hi)
    assert r.status_code == 200, r.text


async def test_admin_redige_mais_ne_valide_pas(world: World, api: httpx.AsyncClient) -> None:
    h = world.h_admin()
    q = await create(api, h, choice(world.programme))
    for r in (
        await api.post(f"/qcm-questions/{q['id']}/validate", headers=h),
        await api.patch(f"/qcm-questions/{q['id']}", json={"status": "retired"}, headers=h),
        await api.put(f"/qcm-criteria/{world.programme}", json=CRITERIA, headers=h),
    ):
        assert r.status_code == 403, r.text


async def test_cle_idempotence(world: World, api_raw: httpx.AsyncClient) -> None:
    h = world.h_lead_a()
    r = await api_raw.post("/qcm-questions", json=choice(world.programme), headers=h)
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["field"] == "Idempotency-Key"
    keyed = h | {"Idempotency-Key": str(uuid.uuid4())}
    first = await api_raw.post("/qcm-questions", json=choice(world.programme), headers=keyed)
    again = await api_raw.post("/qcm-questions", json=choice(world.programme), headers=keyed)
    assert first.status_code == again.status_code == 201
    assert first.json()["id"] == again.json()["id"]
    assert again.headers["Idempotent-Replayed"] == "true"


async def test_objets_inconnus(world: World, api: httpx.AsyncClient) -> None:
    h, missing = world.h_lead_a(), uuid.uuid4()
    for r in (
        await api.get(f"/qcm-questions/{missing}", headers=h),
        await api.patch(f"/qcm-questions/{missing}", json={"difficulty": 2}, headers=h),
        await api.post(f"/qcm-questions/{missing}/validate", headers=h),
        await api.post("/qcm-questions", json=choice(missing), headers=h),
        await api.get(f"/qcm-criteria/{missing}", headers=h),
        await api.put(f"/qcm-criteria/{missing}", json=CRITERIA, headers=h),
    ):
        assert r.status_code == 404, r.text


# --- Critères -------------------------------------------------------------------------------------


async def test_criteres_par_formation(world: World, api: httpx.AsyncClient) -> None:
    h, url = world.h_lead_a(), f"/qcm-criteria/{world.programme}"
    r = await api.get(url, headers=h)
    assert r.status_code == 200 and r.json()["items"] == [] and r.json()["total_percent"] == 0

    await set_criteria(api, world)
    r = await api.get(url, headers=h)
    assert [c["key"] for c in r.json()["items"]] == ["motivation", "logique", "bases"]
    assert r.json()["total_percent"] == 100

    # Remplacement complet : ordre, poids, ajout et suppression.
    items = [
        {"key": "espace", "label_fr": "Vision dans l'espace", "weight_percent": 60},
        {"key": "motivation", "label_fr": "Motivation", "weight_percent": 40},
    ]
    r = await api.put(url, json={"items": items}, headers=h)
    assert r.status_code == 200, r.text
    assert [(c["key"], c["weight_percent"]) for c in r.json()["items"]] == [
        ("espace", 60),
        ("motivation", 40),
    ]


@pytest.mark.parametrize(
    "items",
    [
        [],
        [{"key": "logique", "label_fr": "Logique", "weight_percent": 90}],
        [
            {"key": "logique", "label_fr": "Logique", "weight_percent": 50},
            {"key": "logique", "label_fr": "Encore", "weight_percent": 50},
        ],
        [
            {"key": "logique", "label_fr": "Logique", "weight_percent": 100},
            {"key": "bases", "label_fr": "Bases", "weight_percent": 0},
        ],
    ],
)
async def test_criteres_refuses(world: World, api: httpx.AsyncClient, items: list) -> None:
    r = await api.put(
        f"/qcm-criteria/{world.programme}", json={"items": items}, headers=world.h_lead_a()
    )
    assert r.status_code == 422, r.text


async def test_validation_exige_un_critere_defini(world: World, api: httpx.AsyncClient) -> None:
    h = world.h_lead_a()
    q = await create(api, h, choice(world.programme, criterion_key="espace"))
    r = await api.post(f"/qcm-questions/{q['id']}/validate", headers=h)
    assert r.status_code == 409 and reason(r) == "criteria_not_defined"
    await set_criteria(api, world)
    r = await api.post(f"/qcm-questions/{q['id']}/validate", headers=h)
    assert r.status_code == 409 and reason(r) == "unknown_criterion"


async def test_critere_utilise_non_supprimable(world: World, api: httpx.AsyncClient) -> None:
    h = world.h_lead_a()
    await set_criteria(api, world)
    q = await create(api, h, choice(world.programme))
    assert (await api.post(f"/qcm-questions/{q['id']}/validate", headers=h)).status_code == 200
    items = {"items": [{"key": "bases", "label_fr": "Bases", "weight_percent": 100}]}
    url = f"/qcm-criteria/{world.programme}"
    r = await api.put(url, json=items, headers=h)
    assert r.status_code == 409 and reason(r) == "criterion_in_use"
    assert r.json()["error"]["details"]["criterion_keys"] == ["logique"]
    await api.patch(f"/qcm-questions/{q['id']}", json={"status": "retired"}, headers=h)
    r = await api.put(url, json=items, headers=h)
    assert r.status_code == 200, r.text


async def test_question_de_specialite(world: World, api: httpx.AsyncClient) -> None:
    h, spec = world.h_lead_a(), str(world.speciality)
    q = await create(api, h, choice(world.programme, speciality_id=spec))
    other = await create(api, h, choice(world.programme, stem="Question sans spécialité ?"))
    assert q["speciality_id"] == spec and other["speciality_id"] is None
    r = await api.get("/qcm-questions", params={"speciality_id": spec}, headers=h)
    assert {i["id"] for i in r.json()["items"]} == {q["id"]}

    hi = await h_interview(world)
    for programme in (None, world.isb_programme):  # sans formation, puis d'une autre formation
        r = await api.post("/qcm-questions", json=choice(programme, speciality_id=spec), headers=hi)
        assert r.status_code == 422, r.text
