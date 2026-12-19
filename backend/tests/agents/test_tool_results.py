"""SA-65 : un résultat trop long perd des éléments entiers, jamais la fin de son JSON."""

from __future__ import annotations

import json
from typing import Any

from app.agents.citations import collect_citations
from app.agents.tools_registry import MAX_RESULT_CHARS, ToolOutcome


def sent(data: dict[str, Any]) -> tuple[dict[str, Any], ToolOutcome]:
    outcome = ToolOutcome("outil", "succeeded", {"ok": True, "data": data})
    text = outcome.for_llm()
    assert len(text) <= MAX_RESULT_CHARS
    return json.loads(text)["data"], outcome


def schedule(i: int, notes: str = "") -> dict[str, Any]:
    installments = [{"installment_no": n, "amount": {"amount": f"{n}00.000"}} for n in range(12)]
    return {
        "annual_total": {"amount": f"{i}800.000", "currency": "TND"},
        "notes_fr": notes,
        "payment_plans": [{"code": "T-12", "installments": installments}],
        "source": {"entity_type": "fee_schedule", "entity_id": f"f{i}"},
    }


def test_resultat_court_inchange() -> None:
    data = {"fee_schedules": [schedule(1)]}
    shown, outcome = sent(data)
    assert shown == data and outcome.shown_result() is outcome.result


def test_recherche_longue_compte_et_sources_de_ce_qui_est_montre() -> None:
    results = [
        {"name": "x" * 500, "source": {"entity_type": "programme", "entity_id": f"p{i}"}}
        for i in range(25)
    ]
    shown, outcome = sent({"total": 40, "truncated": False, "results": results})
    kept = len(shown["results"])
    assert 0 < kept < 25 and shown["results"] == results[:kept]
    assert shown["not_shown_count"] == 40 - kept and shown["truncated"] is True
    cards = collect_citations(outcome.shown_result())
    assert [c["source"]["entity_id"] for c in cards] == [f"p{i}" for i in range(kept)]
    assert len(outcome.result["data"]["results"]) == 25  # le journal garde tout


def test_tarifs_echeances_retirees_avant_les_grilles() -> None:
    shown, _ = sent({"fee_schedules": [schedule(i) for i in range(10)]})
    assert len(shown["fee_schedules"]) == 10 and "not_shown_count" not in shown
    assert all("installments" not in s["payment_plans"][0] for s in shown["fee_schedules"])
    assert "échéances" in shown["installments_notice"]

    shown, _ = sent({"fee_schedules": [schedule(i, "n" * 900) for i in range(10)]})
    kept = len(shown["fee_schedules"])
    assert 0 < kept < 10 and shown["not_shown_count"] == 10 - kept
    assert shown["fee_schedules"][-1]["annual_total"]["amount"] == f"{kept - 1}800.000"


def test_eligibilite_sans_la_copie_des_criteres() -> None:
    criteria = [{"criterion": f"c{i}", "explanation": "e" * 300} for i in range(12)]
    shown, _ = sent({"status": "met", "verdicts": [{"criteria": criteria}], "criteria": criteria})
    assert shown["verdicts"] == [{"criteria": criteria}] and "criteria" not in shown
