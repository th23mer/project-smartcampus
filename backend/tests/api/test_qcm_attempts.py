"""Tests SA-79 : composition du test, passation par l'API et dans le chat, reprise, délai.

Base `db-test` réelle, transaction annulée à la fin de chaque test ; aucun LLM configuré.
"""

from __future__ import annotations

import json
import random
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from app.agents.scenarios.base import Choice
from app.agents.scenarios.interview_mcq import parse_option
from app.core.errors import AppError
from app.models import McqCriterion, McqQuestion
from app.services.qcm_attempts import BACHELOR_TIERS, HIGHER_TIERS, draw
from tests.api.conftest import World
from tests.api.e3_helpers import send
from tests.api.test_agent_chat import assistant, button, click
from tests.api.test_agent_config import switch
from tests.api.test_appointments import _second_candidate, dossier, slot
from tests.api.test_preregistrations import YEAR

pytestmark = pytest.mark.db

ASK = "je voudrais passer le qcm"
ANSWER = "J'aime résoudre des problèmes concrets en équipe."
CRITERIA = {"motivation": 20, "logique": 30, "bases": 50}
#: Corrigé et rubriques internes : jamais dans une réponse envoyée au candidat.
SECRETS = (
    "correct_keys",
    "expected_points",
    "explanation",
    "criterion_key",
    "difficulty",
    "SECRET",
)


def question(
    level: int = 1, programme: uuid.UUID | None = None, n: int = 0, **over: Any
) -> McqQuestion:
    values: dict[str, Any] = {
        "programme_id": programme,
        "question_type": "choice",
        "topic": "suites",
        "criterion_key": "bases" if programme else "logique",
        "difficulty": level,
        "stem": f"Question {level}-{n} {uuid.uuid4().hex}",
        "options": [{"key": k, "text": f"Option {k}{n}"} for k in "ABC"],
        "correct_keys": ["B"],
        "origin": "staff",
        "explanation": "SECRET explication",
    }
    return McqQuestion(**(values | over))


def open_question(n: int) -> McqQuestion:
    return question(
        n=n,
        question_type="open",
        criterion_key="motivation",
        options=[],
        correct_keys=[],
        expected_points=["SECRET point"],
    )


async def bank(w: World, *, status: str = "validated", opened: int = 3) -> None:
    """Banque suffisante pour un bachelier, et critères de la formation."""
    questions = [open_question(n) for n in range(opened)]
    for level in (1, 3, 4):
        questions += [question(level, n=n) for n in range(2)]
        questions += [question(level, w.programme, n) for n in range(3)]
    for q in questions:
        q.status = status
        if status == "validated":
            q.validated_by = w.lead_a
    w.session.add_all(questions)
    for position, (key, weight) in enumerate(CRITERIA.items(), start=1):
        w.session.add(
            McqCriterion(
                programme_id=w.programme,
                key=key,
                label_fr=key,
                weight_percent=weight,
                position=position,
            )
        )
    await w.commit()


@pytest.fixture
async def campaign(world: World) -> World:
    await world.condition(YEAR)
    await world.commit()
    return world


async def ready(w: World, api: httpx.AsyncClient) -> str:
    """Banque prête et dossier vérifié, test non passé."""
    await bank(w)
    return await dossier(api, w, w.h_candidate(), mcq_done=False)


async def open_test(api: httpx.AsyncClient, pid: str, h: dict[str, str]) -> dict[str, Any]:
    r = await api.post(f"/preregistrations/{pid}/qcms", json={}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


async def begin(api: httpx.AsyncClient, pid: str, h: dict[str, str]) -> tuple[str, dict[str, Any]]:
    qid = (await open_test(api, pid, h))["id"]
    r = await api.post(f"/qcms/{qid}/start", headers=h)
    assert r.status_code == 200, r.text
    return qid, r.json()


def body_for(state: dict[str, Any]) -> dict[str, Any]:
    q = state["question"]
    if q["question_type"] == "open":
        return {"question_id": q["id"], "answer_text": ANSWER}
    return {"question_id": q["id"], "answer_key": "A"}


def error(r: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert r.status_code == status, r.text
    err = r.json()["error"]
    assert err["code"] == code, err
    return err["details"] or {}


# --- Composition (sans HTTP) ----------------------------------------------------------------------


def pool(levels: tuple[int, ...], speciality: uuid.UUID | None = None) -> list[McqQuestion]:
    programme = uuid.uuid4()
    out = [open_question(n) for n in range(4)]
    for level in levels:
        out += [question(level, n=n) for n in range(3)]
        out += [question(level, programme, n) for n in range(4)]
        if speciality:
            out.append(question(level, programme, 9, speciality_id=speciality))
    return out


@pytest.mark.parametrize(
    ("tiers", "levels"), [(BACHELOR_TIERS, (1, 2, 3, 4)), (HIGHER_TIERS, (3, 4, 5))]
)
def test_tirage_suit_la_grille(tiers, levels) -> None:
    speciality = uuid.uuid4()
    for seed in range(20):
        test = draw(
            pool((1, 2, 3, 4, 5), speciality),
            set(CRITERIA),
            tiers,
            speciality,
            random.Random(seed),
        )
        assert len(test) == 12 and len({q.stem for q in test}) == 12
        for i, tier in enumerate(tiers):
            block = test[3 * i : 3 * i + 3]
            assert all(q.difficulty in tier for q in block)
            assert [q.programme_id is None for q in block] == [True, False, False]
            assert any(q.speciality_id == speciality for q in block)
        assert all(q.difficulty in levels for q in test[:9])
        assert [q.question_type for q in test[9:]] == ["open"] * 3
        assert {q.criterion_key for q in test} == set(CRITERIA)


def test_tirage_incomplet_ou_critere_sans_question() -> None:
    with pytest.raises(AppError) as exc:
        draw(pool((1, 3)), set(CRITERIA), BACHELOR_TIERS, None)
    assert exc.value.details["reason"] == "not_enough_questions"
    assert {m["group"] for m in exc.value.details["missing"]} == {"aptitude", "programme"}
    with pytest.raises(AppError) as exc:
        draw(pool((1, 3, 4)), set(CRITERIA) | {"gestion"}, BACHELOR_TIERS, None)
    assert exc.value.details == {"reason": "criterion_not_covered", "criteria": ["gestion"]}
    with pytest.raises(AppError) as exc:
        draw(pool((1, 3, 4)), set(), BACHELOR_TIERS, None)
    assert exc.value.details["reason"] == "criteria_not_defined"


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("B", "q:B"),
        ("b)", "q:B"),
        ("réponse b", "q:B"),
        ("la C.", "q:C"),
        ("48", "q:C"),
        ("B. 36", "q:B"),
        ("D", None),
        ("A ou B", None),
        ("pas B", None),
        ("4", None),
        ("je ne sais pas", None),
    ],
)
def test_reconnaissance_d_un_choix(answer: str, expected: str | None) -> None:
    choices = [
        Choice(f"q:{k}", f"{k}. {v}", aliases=(k, v))
        for k, v in {"A": "30", "B": "36", "C": "48"}.items()
    ]
    assert parse_option(answer, choices).value == expected


# --- API ------------------------------------------------------------------------------------------


async def test_passation_complete_sans_jamais_montrer_le_corrige(
    campaign: World, api: httpx.AsyncClient, db_conn
) -> None:
    w, h = campaign, campaign.h_candidate()
    pid = await ready(w, api)
    qid, state = await begin(api, pid, h)
    assert state["qcm"]["status"] == "in_progress" and state["qcm"]["question_count"] == 12
    seen = [json.dumps(state)]
    for done in range(12):
        assert state["question"]["position"] == done + 1
        error(await api.post(f"/qcms/{qid}/submit", headers=h), 409, "QCM_NOT_AVAILABLE")
        r = await api.post(f"/qcms/{qid}/answers", json=body_for(state), headers=h)
        assert r.status_code == 200, r.text
        state = r.json()
        assert state["qcm"]["answered_count"] == done + 1
        seen.append(r.text)
    assert state["question"] is None
    r = await api.post(f"/qcms/{qid}/submit", headers=h)
    assert r.json()["status"] == "submitted" and r.json()["submitted_at"]
    seen += [r.text, (await api.get("/qcms", headers=h)).text]
    assert not [s for s in SECRETS if any(s in body for body in seen)]

    rows = (
        await db_conn.execute(
            text(
                "SELECT answer_keys, answer_text, is_correct FROM mcq_attempt_item"
                " WHERE mcq_attempt_id = :q ORDER BY position"
            ),
            {"q": qid},
        )
    ).all()
    assert rows[:9] == [(["A"], None, None)] * 9  # la correction est faite par SA-80
    assert rows[9:] == [(None, ANSWER, None)] * 3
    history = await db_conn.execute(
        text("SELECT to_status FROM status_history WHERE entity_id = :q ORDER BY changed_at"),
        {"q": qid},
    )
    assert sorted(history.scalars()) == ["assigned", "in_progress", "submitted"]
    # Un seul essai ; l'entretien attend la validation du rapport (SA-80).
    r = await api.post(f"/preregistrations/{pid}/qcms", json={}, headers=h)
    assert error(r, 409, "QCM_NOT_AVAILABLE")["reason"] == "single_attempt"
    s = await slot(api, w.h_lead_a())
    r = await api.post(
        "/appointments", json={"preregistration_id": pid, "slot_id": s["id"]}, headers=h
    )
    assert error(r, 409, "CONFLICT")["reason"] == "mcq_report_pending"


async def test_reponse_definitive_et_reprise(campaign: World, api: httpx.AsyncClient) -> None:
    w, h = campaign, campaign.h_candidate()
    pid = await ready(w, api)
    qid, first = await begin(api, pid, h)
    r = await api.post(
        f"/qcms/{qid}/answers",
        json={"question_id": first["question"]["id"], "answer_key": "Z"},
        headers=h,
    )
    assert error(r, 422, "VALIDATION_ERROR")
    r = await api.post(f"/qcms/{qid}/answers", json=body_for(first), headers=h)
    second = r.json()
    r = await api.post(f"/qcms/{qid}/answers", json=body_for(first), headers=h)
    assert error(r, 409, "QCM_NOT_AVAILABLE")["reason"] == "not_current_question"
    # Reprise : même test, même question ; rouvrir renvoie aussi ce test.
    r = await api.post(f"/qcms/{qid}/start", headers=h)
    assert r.json()["question"] == second["question"]
    assert (await open_test(api, pid, h))["id"] == qid


async def test_questions_figees(campaign: World, api: httpx.AsyncClient) -> None:
    w, h = campaign, campaign.h_candidate()
    pid = await ready(w, api)
    qid, state = await begin(api, pid, h)
    await w.session.execute(text("UPDATE mcq_question SET stem = stem || ' modifiée'"))
    await w.commit()
    r = await api.post(f"/qcms/{qid}/start", headers=h)
    assert r.json()["question"] == state["question"]


async def test_brouillons_jamais_poses_et_responsable_prevenu(
    campaign: World, api: httpx.AsyncClient, db_conn
) -> None:
    w, h = campaign, campaign.h_candidate()
    role = (
        await db_conn.execute(
            text(
                "INSERT INTO role (code, label, is_staff) VALUES ('iit_academic_lead', 'r', true)"
                " ON CONFLICT (code) DO UPDATE SET is_staff = true RETURNING id"
            )
        )
    ).scalar_one()
    await db_conn.execute(
        text("INSERT INTO user_role (user_id, role_id) VALUES (:u, :r) ON CONFLICT DO NOTHING"),
        {"u": w.lead_a, "r": role},
    )
    # L'établissement de test porte un code aléatoire : celui du rôle « responsable IIT ».
    await db_conn.execute(text("UPDATE institution SET code = 'IIT' WHERE id = :i"), {"i": w.iit})
    await bank(w, status="draft")
    pid = await dossier(api, w, h, mcq_done=False)
    for _ in range(2):
        r = await api.post(f"/preregistrations/{pid}/qcms", json={}, headers=h)
        assert error(r, 409, "QCM_NOT_AVAILABLE")["reason"] == "not_enough_questions"
    assert len((await api.get("/qcms", headers=h)).json()["items"]) == 0
    # Une seule alerte non lue par responsable.
    alerts = await db_conn.execute(
        text(
            "SELECT count(*) FROM notification WHERE type = 'qcm_bank_incomplete' AND user_id = :u"
        ),
        {"u": w.lead_a},
    )
    assert alerts.scalar_one() == 1


async def test_critere_d_une_autre_specialite_non_exige(
    campaign: World, api: httpx.AsyncClient
) -> None:
    """Le dossier n'a pas de spécialité : le critère propre à une spécialité ne bloque pas."""
    w, h = campaign, campaign.h_candidate()
    await bank(w)
    w.session.add(
        McqCriterion(
            programme_id=w.programme, key="donnees", label_fr="d", weight_percent=1, position=9
        )
    )
    extra = question(1, w.programme, criterion_key="donnees", speciality_id=w.speciality)
    extra.status, extra.validated_by = "validated", w.lead_a
    w.session.add(extra)
    await w.commit()
    pid = await dossier(api, w, h, mcq_done=False)
    assert (await open_test(api, pid, h))["question_count"] == 12


async def test_dossier_non_verifie(campaign: World, api: httpx.AsyncClient) -> None:
    w, h = campaign, campaign.h_candidate()
    await bank(w)
    pid = await dossier(api, w, h, submit=False)
    r = await api.post(f"/preregistrations/{pid}/qcms", json={}, headers=h)
    assert error(r, 409, "QCM_NOT_AVAILABLE")["reason"] == "preregistration_status"


async def test_delai_depasse_puis_reouverture_par_le_responsable(
    campaign: World, api: httpx.AsyncClient
) -> None:
    w, h, lead = campaign, campaign.h_candidate(), campaign.h_lead_a()
    pid = await ready(w, api)
    qid, state = await begin(api, pid, h)
    await w.session.execute(
        text("UPDATE mcq_attempt SET expires_at = now() - interval '1 minute' WHERE id = :q"),
        {"q": qid},
    )
    await w.commit()
    assert (await api.get(f"/qcms/{qid}", headers=h)).json()["status"] == "expired"
    r = await api.post(f"/qcms/{qid}/answers", json=body_for(state), headers=h)
    error(r, 410, "QCM_EXPIRED")
    r = await api.post(f"/preregistrations/{pid}/qcms", json={}, headers=h)
    assert error(r, 409, "QCM_NOT_AVAILABLE")["reason"] == "single_attempt"
    # Le responsable rouvre un test, avec un motif.
    url = f"/preregistrations/{pid}/qcms"
    error(await api.post(url, json={}, headers=lead), 422, "VALIDATION_ERROR")
    r = await api.post(url, json={"reason": "Panne de connexion"}, headers=lead)
    assert r.status_code == 201 and r.json()["assigned_by"] == str(w.lead_a)
    assert (await open_test(api, pid, h))["id"] == r.json()["id"]
    error(await api.post(url, json={"reason": "encore"}, headers=lead), 409, "CONFLICT")


async def test_annulation_par_le_staff(campaign: World, api: httpx.AsyncClient) -> None:
    w, h, lead = campaign, campaign.h_candidate(), campaign.h_lead_a()
    pid = await ready(w, api)
    qid, state = await begin(api, pid, h)
    url = f"/qcms/{qid}/cancel"
    error(await api.post(url, json={"reason": "x"}, headers=h), 403, "FORBIDDEN")
    r = await api.post(url, json={"reason": "Question erronée"}, headers=lead)
    assert r.json()["status"] == "cancelled"
    error(await api.post(url, json={"reason": "x"}, headers=lead), 409, "INVALID_STATUS_TRANSITION")
    r = await api.post(f"/qcms/{qid}/answers", json=body_for(state), headers=h)
    assert error(r, 409, "QCM_NOT_AVAILABLE")["reason"] == "status_cancelled"


async def test_droits(campaign: World, api: httpx.AsyncClient) -> None:
    w, h = campaign, campaign.h_candidate()
    pid = await ready(w, api)
    qid, state = await begin(api, pid, h)
    other = await _second_candidate(w)
    for who in (other, w.h_isb()):
        error(await api.get(f"/qcms/{qid}", headers=who), 404, "NOT_FOUND")
        assert len((await api.get("/qcms", headers=who)).json()["items"]) == 0
    error(await api.post(f"/qcms/{qid}/start", headers=other), 404, "NOT_FOUND")
    lead = w.h_lead_a()
    assert (await api.get(f"/qcms/{qid}", headers=lead)).json()["answered_count"] == 0
    r = await api.post(f"/qcms/{qid}/answers", json=body_for(state), headers=lead)
    error(r, 403, "FORBIDDEN")
    error(await api.get("/qcms", headers=w.h_admin()), 403, "FORBIDDEN")


async def test_cle_d_idempotence_obligatoire(campaign: World, api_raw: httpx.AsyncClient) -> None:
    h = campaign.h_candidate()
    qid = uuid.uuid4()
    for path in (f"/preregistrations/{qid}/qcms", f"/qcms/{qid}/answers", f"/qcms/{qid}/submit"):
        details = error(await api_raw.post(path, json={}, headers=h), 422, "VALIDATION_ERROR")
        assert details[0]["field"] == "Idempotency-Key"


# --- Chat -----------------------------------------------------------------------------------------


async def ask(api: httpx.AsyncClient, h: dict[str, str]) -> tuple[str, dict[str, Any]]:
    conv = (await api.post("/conversations", json={}, headers=h)).json()["id"]
    return conv, assistant(await send(api, conv, ASK, headers=h))


async def launch(
    api: httpx.AsyncClient, h: dict[str, str], pid: str
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Choix du dossier puis « oui » : (conversation, consigne, première question)."""
    conv, msg = await ask(api, h)
    intro = assistant(await click(api, conv, button(msg, value=pid), h))
    return conv, intro, assistant(await send(api, conv, "oui", headers=h))


def options(msg: dict[str, Any]) -> list[str]:
    return [a["id"] for a in msg["suggested_actions"] if a["type"] == "choose"]


async def test_chat_de_bout_en_bout_sans_llm(
    campaign: World, api: httpx.AsyncClient, db_conn
) -> None:
    w, h = campaign, campaign.h_candidate()
    pid = await ready(w, api)
    conv, msg = await ask(api, h)
    msg = assistant(await click(api, conv, button(msg, value=pid), h))
    assert "12 questions" in msg["text"] and "définitive" in msg["text"]
    assert len((await api.get("/qcms", headers=h)).json()["items"]) == 0  # rien avant le « oui »
    msg = assistant(await send(api, conv, "oui", headers=h))
    texts = []
    for n in range(1, 13):
        assert f"Question {n} sur 12" in msg["text"], msg["text"]
        texts.append(json.dumps(msg, ensure_ascii=False))
        if n <= 9:
            assert len(options(msg)) == 3
            # Un clic une fois sur deux, sinon la lettre écrite.
            r = (
                await click(api, conv, options(msg)[1], h)
                if n % 2
                else await send(api, conv, "réponse C", headers=h)
            )
        else:
            assert options(msg) == []
            r = await send(api, conv, ANSWER, headers=h)
        msg = assistant(r)
    assert "Votre test est terminé" in msg["text"]
    assert "Un responsable va l'étudier" in msg["text"] and msg["suggested_actions"] == []
    assert not [s for s in SECRETS if any(s in t for t in texts)]
    [qcm] = (await api.get("/qcms", headers=h)).json()["items"]
    assert (qcm["status"], qcm["answered_count"]) == ("submitted", 12)
    keys = await db_conn.execute(
        text(
            "SELECT answer_keys[1] FROM mcq_attempt_item WHERE mcq_attempt_id = :q"
            " AND answer_keys IS NOT NULL ORDER BY position"
        ),
        {"q": qcm["id"]},
    )
    assert keys.scalars().all() == ["B", "C", "B", "C", "B", "C", "B", "C", "B"]
    # L'outil d'écriture sert une seule fois ; le journal ne contient pas les réponses.
    logs = (
        await db_conn.execute(
            text(
                "SELECT tool_name, arguments::text || coalesce(result::text, '')"
                " FROM agent_action_log WHERE conversation_id = :c"
            ),
            {"c": conv},
        )
    ).all()
    assert [name for name, _ in logs].count("start_interview_mcq") == 1
    assert not [t for _, t in logs if t and (ANSWER in t or "SECRET" in t)]


async def test_chat_pause_et_reprise_dans_une_autre_conversation(
    campaign: World, api: httpx.AsyncClient
) -> None:
    w, h = campaign, campaign.h_candidate()
    pid = await ready(w, api)
    conv, _, msg = await launch(api, h, pid)
    msg = assistant(await click(api, conv, options(msg)[0], h))
    assert "Question 2 sur 12" in msg["text"] and "Réponse enregistrée" in msg["text"]
    current = msg["text"].split("Question 2 sur 12")[1]
    msg = assistant(await send(api, conv, "pause", headers=h))
    assert "en pause à la question 2 sur 12" in msg["text"]
    assert [a["type"] for a in msg["suggested_actions"]] == ["start_interview_mcq"]

    conv, msg = await ask(api, h)
    assert "à reprendre (1/12)" in msg["suggested_actions"][0]["label"]
    msg = assistant(await click(api, conv, button(msg, value=pid), h))
    assert "question 2 sur 12" in msg["text"]
    msg = assistant(await send(api, conv, "oui", headers=h))
    assert msg["text"].split("Question 2 sur 12")[1] == current
    assert len((await api.get("/qcms", headers=h)).json()["items"]) == 1


async def test_chat_deux_fenetres_ne_repondent_pas_a_la_mauvaise_question(
    campaign: World, api: httpx.AsyncClient
) -> None:
    w, h = campaign, campaign.h_candidate()
    pid = await ready(w, api)
    one, _, msg_one = await launch(api, h, pid)
    two, _, msg_two = await launch(api, h, pid)
    three, _, _ = await launch(api, h, pid)
    assistant(await click(api, one, options(msg_one)[0], h))
    # Même question affichée ailleurs : ni le bouton ni le texte ne répondent à la question 2.
    msg = assistant(await click(api, two, options(msg_two)[1], h))
    assert "Question 2 sur 12" in msg["text"]
    msg = assistant(await send(api, three, "B", headers=h))
    assert "avait déjà une réponse" in msg["text"] and "Question 2 sur 12" in msg["text"]
    [qcm] = (await api.get("/qcms", headers=h)).json()["items"]
    assert qcm["answered_count"] == 1
    # La fenêtre à jour continue normalement ensuite.
    msg = assistant(await click(api, three, options(msg)[0], h))
    assert "Question 3 sur 12" in msg["text"]


async def test_chat_reponse_illisible_ou_trop_courte(
    campaign: World, api: httpx.AsyncClient
) -> None:
    w, h = campaign, campaign.h_candidate()
    pid = await ready(w, api)
    conv, _, msg = await launch(api, h, pid)
    msg = assistant(await send(api, conv, "A ou B", headers=h))
    assert "pas bien compris" in msg["text"] and "Question 1 sur 12" in msg["text"]
    for _ in range(9):
        msg = assistant(await send(api, conv, "a", headers=h))
    assert "Question 10 sur 12" in msg["text"]
    msg = assistant(await send(api, conv, "ok", headers=h))
    assert "trop courte" in msg["text"] and "Question 10 sur 12" in msg["text"]
    # Une réponse libre peut commencer par « Arrêter » sans quitter le test.
    msg = assistant(await send(api, conv, "Arrêter mes études serait un échec.", headers=h))
    assert "Question 11 sur 12" in msg["text"]


async def test_chat_explique_pourquoi_le_test_est_ferme(
    campaign: World, api: httpx.AsyncClient
) -> None:
    w, h = campaign, campaign.h_candidate()
    _, msg = await ask(api, h)
    assert [a["type"] for a in msg["suggested_actions"]] == ["start_preregistration"]
    pid = await dossier(api, w, h, submit=False)
    _, msg = await ask(api, h)
    assert "complet et vérifié" in msg["text"]
    await api.post(
        f"/preregistrations/{pid}/transitions", json={"target_status": "submitted"}, headers=h
    )
    # Banque vide : aucun test créé, message honnête.
    _, _, msg = await launch(api, h, pid)
    assert "pas encore prêt" in msg["text"]
    assert len((await api.get("/qcms", headers=h)).json()["items"]) == 0
    await bank(w)
    conv, _, msg = await launch(api, h, pid)
    await w.session.execute(text("UPDATE mcq_attempt SET expires_at = now() - interval '1 hour'"))
    await w.commit()
    msg = assistant(await click(api, conv, options(msg)[0], h))
    assert "n'est plus ouvert" in msg["text"]
    _, msg = await ask(api, h)
    assert "n'est plus ouvert" in msg["text"]


async def test_chat_outil_desactive_par_l_admin(campaign: World, api: httpx.AsyncClient) -> None:
    r = await switch(api, campaign, "start_interview_mcq", False)
    assert r.status_code == 200, r.text
    _, msg = await ask(api, campaign.h_candidate())
    assert "momentanément indisponible" in msg["text"]
