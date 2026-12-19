"""Boutons proposés avec une réponse (`message.suggested_actions`, contrat `SuggestedAction`).

Chaque bouton a un `id` unique **dans son message** : le front renvoie seulement cet `id`
(`{"type": "action", "action_id": ...}`) et l'API vérifie qu'il figure dans le dernier message
assistant de la conversation. Le type et le `payload` utilisés sont ceux **enregistrés** par le
serveur, jamais ceux envoyés par le navigateur : un bouton ne peut pas être forgé.
"""

from __future__ import annotations

from typing import Any

from app.agents.prompts import load_prompt


def action(
    action_id: str,
    type_: str,
    label: str,
    payload: dict[str, Any] | None = None,
    *,
    requires_confirmation: bool = False,
) -> dict[str, Any]:
    return {
        "id": action_id,
        "type": type_,
        "label": label,
        "payload": payload or {},
        "requires_confirmation": requires_confirmation,
    }


def contact_human() -> dict[str, Any]:
    return action(
        "contact_human",
        "contact_human",
        load_prompt("actions/contact_human_label.txt"),
        requires_confirmation=True,
    )


def create_account() -> dict[str, Any]:
    return action(
        "create_account",
        "create_account",
        load_prompt("actions/create_account_label.txt"),
        requires_confirmation=True,
    )


def complete_profile() -> dict[str, Any]:
    return action(
        "complete_profile", "complete_profile", load_prompt("actions/complete_profile_label.txt")
    )


def cancel() -> dict[str, Any]:
    return action("cancel", "cancel", load_prompt("actions/cancel_label.txt"))


def start_scenario(scenario: str) -> dict[str, Any]:
    """Bouton qui démarre un scénario guidé (ex. après un outil d'écriture refusé)."""
    from app.agents.routing import ACTION_SCENARIOS

    type_ = next(t for t, s in ACTION_SCENARIOS.items() if s == scenario)
    return action(f"start_{scenario}", type_, load_prompt(f"scenarios/{scenario}/start_label.txt"))
