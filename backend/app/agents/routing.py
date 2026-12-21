"""Routeur déterministe d'un tour (ADR-07 : « le code d'abord, le LLM quand il le faut »).

Aucun LLM ici. Ordre des décisions pour un nouveau tour (aucun scénario en attente) :

1. clic sur un bouton (action vérifiée par l'API) → scénario correspondant ou action simple ;
2. intention **évidente** reconnue par motifs (français + quelques formes derja / Arabizi) →
   démarrer le scénario ;
3. sinon → boucle de l'agent (LLM + outils).

Un scénario **en attente** d'une réponse ne passe pas par ce routeur : le répondeur reprend le
graphe là où il s'est arrêté (`Command(resume=...)`).
"""

from __future__ import annotations

import re
import unicodedata

from app.agents.state import TurnInput

#: Les quatre démarches guidées (ADR-07 §2).
SCENARIOS = ("preregistration", "appointment", "interview_mcq", "equivalence")

#: Bouton → scénario démarré par ce bouton.
ACTION_SCENARIOS = {
    "start_preregistration": "preregistration",
    "book_appointment": "appointment",
    "start_interview_mcq": "interview_mcq",
    "start_mcq": "interview_mcq",
    "start_equivalence": "equivalence",
}


def normalize(text: str) -> str:
    """Minuscules, sans accents, apostrophes et espaces uniformisés (comparaisons du code)."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.replace("’", "'").replace("`", "'").lower()
    return re.sub(r"\s+", " ", text).strip()


# Motifs sur le texte normalisé. Volontairement prudents : un doute → l'agent répond.
_TARGETS: dict[str, re.Pattern[str]] = {
    "preregistration": re.compile(
        r"\b(pre-? ?inscri\w*|inscri(re|ption|s|vez|t)\b|m'inscrire|candidater|candidature"
        r"|postuler|n?tsajel|nsajel|nsejel|tasjil|tasjel)"
    ),
    "appointment": re.compile(r"\b(rendez-? ?vous|rdv|maw3[ie]d|mou3ad)\b"),
    "equivalence": re.compile(r"\b(equivalen[cs]e|mo?u?3adla|mo3adala)\b"),
    "interview_mcq": re.compile(
        r"\b(entretien|qcm|test d'admission|(?:le|mon|un) test|e?5tibar|ikhtibar)\b"
    ),
}
#: Formule de demande (« je veux… », « nheb… ») : sans elle, seul un message très court compte.
_REQUEST = re.compile(
    r"\b(je veux|je voudrais|je souhaite|j'aimerais|je peux|puis-je|comment|aide[sz]?-moi"
    r"|commencer|demarrer|lancer|faire|prendre|passer|deposer|demander|nheb|n7eb|nhab|n7ab"
    r"|bghit|theb|t7eb|3awni|aawni|ena nheb)\b"
)
#: Question d'information (frais, dates…) : laissée à l'agent et à ses outils.
_INFO = re.compile(
    r"\b(frais|prix|cout|combien|tarif|9adech|9adeh|kadech|qadech|quand|date limite"
    r"|conditions?|documents?|papiers?)\b"
)
_SHORT_MESSAGE_WORDS = 4
#: « rdv pour l'entretien », « réserver mon entretien », « rendez-vous d'inscription » : deux
#: démarches citées, mais c'est bien un rendez-vous qui est demandé.
_APPOINTMENT_FOR = re.compile(
    r"\b(rendez-? ?vous|rdv)\s+(pour\s+|de\s+|d')(l'|un\s+|mon\s+|une\s+)?(entretien|inscription)\b"
    r"|\b(reserver|reservation|fixer|planifier|n?a?7jez)\b.{0,15}\bentretien\b"
)


def detect_intent(text: str) -> str | None:
    """Scénario demandé de façon évidente, sinon `None` (l'agent décidera)."""
    norm = normalize(text)
    if not norm or _INFO.search(norm):
        return None
    hits = [code for code, pattern in _TARGETS.items() if pattern.search(norm)]
    if _APPOINTMENT_FOR.search(norm):
        hits = ["appointment"]
    if len(hits) != 1:
        return None
    if _REQUEST.search(norm) or len(norm.split()) <= _SHORT_MESSAGE_WORDS:
        return hits[0]
    return None


def route_turn(turn: TurnInput) -> tuple[str, str | None]:
    """Décide le chemin d'un nouveau tour : `(route, scénario)`.

    `route` ∈ {`action`, `intent`, `agent`} ; `scénario` est le code à démarrer ou `None`.
    """
    if turn.get("kind") == "action" and turn.get("action"):
        action_type = turn["action"].get("type", "")
        return "action", ACTION_SCENARIOS.get(action_type)
    scenario = detect_intent(turn.get("text", ""))
    if scenario is not None:
        return "intent", scenario
    return "agent", None
