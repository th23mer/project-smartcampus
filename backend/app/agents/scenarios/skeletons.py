"""Scénario déclaré en squelette (ADR-07 §5) : `equivalence`.

Leurs étapes sont déclarées (questions versionnées dans `prompts/scenarios/<code>/`) pour que le
graphe soit complet, mais `available=False` : au démarrage, le scénario répond « démarche bientôt
disponible, un conseiller peut vous aider » avec le bouton `contact_human`.

**À compléter par leurs propriétaires** (voir `app/agents/README.md`) :

- `equivalence` : SA-70 à SA-72 (Mariem) — l'API `/equivalence-requests` fait la démarche, mais le
  chat ne sait ni recevoir un fichier ni faire relire une liste de matières : le scénario reste
  indisponible tant que ces deux étapes obligatoires n'existent pas dans le chat.

Pour activer un scénario : fournir `choices` (et `parse_text` si besoin) pour chaque étape, une
fonction `finish` qui appelle le service métier via un outil d'écriture du registre, puis
passer `available=True`.
"""

from __future__ import annotations

from app.agents.scenarios.base import Scenario, Step

EQUIVALENCE = Scenario(
    code="equivalence",
    steps=(
        Step("diploma"),
        Step("target_programme"),
        Step("documents"),
        Step("confirm", confirm=True),
    ),
    available=False,
    owners="SA-70 à SA-72 (Mariem)",
)
