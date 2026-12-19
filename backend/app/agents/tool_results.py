"""Résultat d'un outil ramené à la taille du message envoyé au LLM.

Seuls des éléments **entiers** sont retirés, en fin de liste, et leur nombre est indiqué : le JSON
reste valide et aucun montant n'est coupé au milieu.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from app.agents.prompts import load_prompt

#: Liste principale de chaque outil ; son compte retiré est `not_shown_count`.
MAIN_LISTS = ("results", "options", "conditions", "fee_schedules", "verdicts", "recommendations")


def to_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _drop_installments(data: dict[str, Any]) -> None:
    """Retire les échéances de paiement (les plans et les totaux restent) et le dit."""
    plans = [p for s in data.get("fee_schedules") or [] for p in s.get("payment_plans") or []]
    if any(p.get("installments") for p in plans):
        for plan in plans:
            plan.pop("installments", None)
        data["installments_notice"] = load_prompt("catalogue/installments_not_shown.txt")


def fit_result(result: dict[str, Any], max_chars: int) -> dict[str, Any]:
    """`result` inchangé s'il tient dans `max_chars`, sinon une copie raccourcie."""
    if len(to_json(result)) <= max_chars:
        return result
    out = copy.deepcopy(result)

    def shorten(owner: dict[str, Any], key: str, count_key: str, already: int = 0) -> None:
        items = owner.get(key)
        if not isinstance(items, list):
            return
        while items and len(to_json(out)) > max_chars:
            items.pop()
            already += 1
            owner[count_key] = already

    data = out.get("data")
    if not isinstance(data, dict):
        shorten(out, "details", "not_shown_count")
        return out
    _drop_installments(data)
    if "verdicts" in data and len(to_json(out)) > max_chars:
        data.pop("criteria", None)  # copie à plat des critères déjà présents dans `verdicts`
    shorten(data, "prerequisites", "prerequisites_not_shown_count")
    for key in MAIN_LISTS:
        if isinstance(data.get(key), list):
            # Une recherche peut déjà ne montrer qu'une partie de `total`.
            hidden = data.get("total", len(data[key])) - len(data[key])
            shorten(data, key, "not_shown_count", data.get("not_shown_count", hidden))
    if "truncated" in data and data.get("not_shown_count"):
        data["truncated"] = True
    return out
