"""Scénario guidé `appointment` (SA-76) : réserver un rendez-vous avec un humain.

Étapes : dossier → objet → créneau → récapitulatif et confirmation, puis appel de l'outil
d'écriture `book_appointment` (service SA-75) **après la confirmation explicite** du candidat.

Règles (toutes dans `app/services/appointments.py`, le scénario ne fait que les présenter) :

- réservé au candidat connecté qui a une préinscription non finale ;
- conseiller : dès le brouillon ; entretien : dossier vérifié **et** QCM terminé ; inscription :
  candidat admis ;
- seuls les créneaux libres du bon type et de l'établissement de la formation sont proposés ; si
  le responsable en a proposé au candidat, ce sont ceux-là ;
- un rendez-vous annulé par l'établissement est signalé avant la première question.

Le LLM n'aide qu'à comprendre une réponse écrite ambiguë, parmi les choix affichés : un créneau est
d'abord cherché par `parse_slot` (code), et la confirmation n'est **jamais** interprétée par le LLM.

Le QCM se passe dans le chat, sans rendez-vous (scénario `interview_mcq`, SA-79).
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from app.agents import actions
from app.agents.prompts import load_prompt, render_prompt
from app.agents.routing import normalize
from app.agents.scenarios.base import (
    AMBIGUOUS,
    Choice,
    Parsed,
    Scenario,
    Step,
    parse_choice,
    reply,
    yes_no_choices,
)
from app.agents.state import AgentContext, AgentReply
from app.agents.tools_registry import Confirmation, execute_tool
from app.core.errors import ErrorCode
from app.core.pagination import MAX_PAGE_SIZE, PageParams
from app.schemas.appointments import SlotOut
from app.services import appointments, preregistrations
from app.services.agent_config import load_availability
from app.services.catalogue.publication import TUNIS

CODE = "appointment"
TOOL = "book_appointment"
#: Nombre maximal de créneaux proposés (les plus proches d'abord).
MAX_SLOTS = 8
WEEKDAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
#: Entretien pas encore ouvert : le choix reste visible et sa réponse explique pourquoi.
MCQ_REQUIRED = "interview_mcq_required"
REPORT_PENDING = "interview_report_pending"
NOT_READY = "interview_not_ready"
#: Raison du service → réponse du scénario.
MCQ_BLOCKERS = {"mcq_required": MCQ_REQUIRED, "mcq_report_pending": REPORT_PENDING}
#: Étapes du dossier qui précèdent l'entretien.
BEFORE_REVIEW = ("draft", "submitted", "incomplete")
ALIASES = {
    "advisory": ("conseiller", "conseil", "orientation"),
    "interview": ("entretien", "interview"),
    "enrolment": ("inscription", "inscription finale"),
}


def _prompt(name: str) -> str:
    return f"scenarios/{CODE}/{name}.txt"


async def _open_preregistrations(ctx: AgentContext) -> list[Any]:
    """Dossiers non finaux du candidat connecté, du plus récent au plus ancien."""
    caller = ctx.caller
    assert caller.user is not None
    page = await preregistrations.list_(
        caller.session, caller.user, PageParams(page_size=MAX_PAGE_SIZE)
    )
    open_statuses = appointments.ALLOWED_PREREG_STATUSES["advisory"]
    return [p for p in page.items if p.status in open_statuses]


def _reason_labels() -> dict[str, str]:
    lines = load_prompt(_prompt("reason_labels")).splitlines()
    return dict(line.split(" : ", 1) for line in lines if line)


def slot_label(slot: SlotOut) -> str:
    """« jeudi 24/12/2026 à 10:00, sur place, Salle B12 » (heure de Tunis)."""
    local = slot.starts_at.astimezone(TUNIS)
    mode = "en ligne" if slot.mode == "online" else "sur place"
    place = f", {slot.location}" if slot.location else ""
    return f"{WEEKDAYS[local.weekday()]} {local:%d/%m/%Y à %H:%M}, {mode}{place}"


async def _cancellation_notice(
    ctx: AgentContext, preregistration_ids: list[uuid.UUID]
) -> str | None:
    """Rendez-vous annulé par l'établissement : dit au candidat dès qu'il revient."""
    caller = ctx.caller
    assert caller.user is not None
    appt = await appointments.last_staff_cancellation(
        caller.session, caller.user, preregistration_ids
    )
    if appt is None or appt.slot is None:
        return None
    values = {
        "reason_label": _reason_labels()[appt.type],
        "slot_label": slot_label(appt.slot),
        "cancel_reason": appt.cancel_reason or "non précisé",
    }
    return render_prompt(_prompt("cancelled_by_staff"), values)


async def on_start(ctx: AgentContext, data: dict[str, Any]) -> AgentReply | None:
    if not ctx.caller.is_candidate:
        return reply(load_prompt(_prompt("need_account")), [actions.create_account()])
    if not (await load_availability(ctx.caller.session)).allows(TOOL, None):
        return reply(load_prompt(_prompt("disabled")), [actions.contact_human()])
    open_preregs = await _open_preregistrations(ctx)
    if not open_preregs:
        return reply(
            load_prompt(_prompt("need_preregistration")),
            [actions.start_scenario("preregistration")],
        )
    data["notice"] = await _cancellation_notice(ctx, [p.id for p in open_preregs])
    return None


async def preregistration_choices(ctx: AgentContext, data: dict[str, Any]) -> list[Choice]:
    return [
        Choice(str(p.id), f"{p.programme.name} ({p.academic_year})", aliases=(p.programme.code,))
        for p in await _open_preregistrations(ctx)
    ]


async def reason_choices(ctx: AgentContext, data: dict[str, Any]) -> list[Choice]:
    """Objets réservables ; l'entretien verrouillé reste affiché avec son explication."""
    caller = ctx.caller
    assert caller.user is not None
    prereg_id = uuid.UUID(data["preregistration"])
    blocked = await appointments.bookable_types(caller.session, caller.user, prereg_id)
    if all(blocked.values()):
        # Rien à réserver : le message de fin rappelle aussi la condition de l'entretien.
        return []
    labels = _reason_labels()
    status = (await preregistrations.get(caller.session, caller.user, prereg_id)).status
    choices = []
    for type_ in ("advisory", "interview", "enrolment"):
        value = type_
        if blocked[type_] in MCQ_BLOCKERS:
            value = MCQ_BLOCKERS[blocked[type_]]
        elif type_ == "interview" and blocked[type_] == "status" and status in BEFORE_REVIEW:
            value = NOT_READY
        elif blocked[type_] is not None:
            continue
        choices.append(Choice(value, labels[type_], aliases=ALIASES[type_]))
    return choices


# Motifs sur le texte normalisé (minuscules, sans accents), en français et en tunisien.
_DAYS = tuple(
    re.compile(rf"\b({pattern})\b")
    for pattern in (
        "lundi|e?th?nin",
        "mardi|e?th?leth|e?tlath",
        "mercredi|l?[ae]rb[3e]a",
        "jeudi|l?e?khmis|l?5mis",
        "vendredi|e?j[eo]m3a",
        "samedi|e?sebt",
        "dimanche|l?a7ad",
    )
)
_MONTHS = [
    "janvier",
    "fevrier",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "aout",
    "septembre",
    "octobre",
    "novembre",
    "decembre",
]
_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/\d{2,4})?\b")
_DATE_TEXT = re.compile(rf"\b(\d{{1,2}}|1er|premier) ({'|'.join(_MONTHS)})\b")
_DAY_OF_MONTH = re.compile(r"\ble (\d{1,2})\b(?!\s*(?:h|:|/))")
_TIME = re.compile(r"\b(\d{1,2})\s*(?:h(?:eures?)?|:)\s*(\d{2})?\b")
_AFTERNOON = re.compile(r"\b(apres[- ]?midi|aprem|l?3chiya|l?3achiya)\b")
_MORNING = re.compile(r"\b(matin|matinee|e?sbe7|e?sba7)\b")
_RANKS = (
    (0, re.compile(r"\b(premiere?|1er|1ere|loula?|plus tot|plus proche)\b")),
    (1, re.compile(r"\b(deuxieme|second|2e|2eme|th[ea]nya?)\b")),
    (2, re.compile(r"\b(troisieme|3e|3eme|th[ea]lth?a?)\b")),
    (-1, re.compile(r"\b(dernier|derniere|plus tard|le?khra?)\b")),
)
#: « pas jeudi », « sauf le matin » : le code ne devine pas.
_NEGATION = re.compile(r"\b(pas|sauf|sans|mouch|ni)\b")
_LABEL = re.compile(r"^(\w+) (\d{2})/(\d{2})/\d{4} a (\d{2}):(\d{2})")


def parse_slot(text: str, choices: list[Choice]) -> Parsed:
    """Créneau écrit en clair : jour, date, heure, matin / après-midi, « le premier ».

    Les critères se cumulent (« jeudi matin ») ; il faut qu'il reste **un seul** créneau, sinon la
    réponse est ambiguë (LLM, puis question reposée). Un rang compte parmi les créneaux retenus,
    dans l'ordre affiché (« jeudi, le premier »).
    """
    norm = normalize(text)
    if _NEGATION.search(norm):
        return AMBIGUOUS
    days = {i for i, pattern in enumerate(_DAYS) if pattern.search(norm)}
    dates = {(int(d), int(m)) for d, m in _DATE.findall(norm)}
    for day, month in _DATE_TEXT.findall(norm):
        dates.add((1 if day in ("1er", "premier") else int(day), _MONTHS.index(month) + 1))
    month_days = set() if dates else {int(d) for d in _DAY_OF_MONTH.findall(norm)}
    times = {(int(h), int(m) if m else None) for h, m in _TIME.findall(norm)}
    afternoon, morning = bool(_AFTERNOON.search(norm)), bool(_MORNING.search(norm))
    rank_text = _DATE_TEXT.sub(" ", norm)
    ranks = [rank for rank, pattern in _RANKS if pattern.search(rank_text)]

    kept = []
    for choice in choices:
        match = _LABEL.match(normalize(choice.label))
        if match is None:
            continue
        weekday = WEEKDAYS.index(match[1])
        day, month, hour, minute = (int(match[i]) for i in range(2, 6))
        if (
            (days and weekday not in days)
            or (dates and (day, month) not in dates)
            or (month_days and day not in month_days)
            or (times and not {(hour, minute), (hour, None)} & times)
            or (morning != afternoon and morning != (hour < 12))
        ):
            continue
        kept.append(choice)
    if len(ranks) == 1 and -len(kept) <= ranks[0] < len(kept):
        return Parsed.of(kept[ranks[0]])
    filtered = days or dates or month_days or times or morning != afternoon
    if filtered and not ranks and len(kept) == 1:
        return Parsed.of(kept[0])
    return parse_choice(text, choices)


async def slot_choices(ctx: AgentContext, data: dict[str, Any]) -> list[Choice]:
    """Créneaux proposés par le responsable s'il y en a, sinon créneaux libres.

    Note dans `data` la proposition à accepter et la phrase d'introduction de la question.
    """
    caller = ctx.caller
    assert caller.user is not None
    offer = await appointments.slot_offer(
        caller.session,
        caller.user,
        uuid.UUID(data["preregistration"]),
        data["reason"],
        PageParams(page_size=MAX_SLOTS),
    )
    proposed = offer.appointment_id is not None
    data["proposal"] = str(offer.appointment_id) if proposed else None
    data["slot_intro"] = load_prompt(_prompt("slot_proposed" if proposed else "slot_free"))
    # Deux responsables libres à la même heure et au même lieu : un seul bouton.
    unique: dict[str, Choice] = {}
    for slot in offer.slots:
        label = slot_label(slot)
        unique.setdefault(label, Choice(str(slot.id), label))
    return list(unique.values())


async def yes_no(ctx: AgentContext, data: dict[str, Any]) -> list[Choice]:
    return yes_no_choices()


async def finish(
    ctx: AgentContext, data: dict[str, Any], confirmation: Confirmation | None
) -> AgentReply:
    """Écriture **après confirmation** : le service refait tous les contrôles, avec verrou.

    `execute_tool` vérifie la `Confirmation` (scénario, valeurs, délai) et les droits (SA-63)."""
    outcome = await execute_tool(
        TOOL,
        {
            "preregistration_id": data["preregistration"],
            "slot_id": data["slot"],
            "appointment_id": data.get("proposal"),
        },
        ctx.caller,
        confirmation=confirmation,
        confirmed_values=data,
    )
    ctx.record(
        agent=f"scenario:{CODE}",
        step_type="tool_call",
        tool_name=outcome.name,
        tool_kind=outcome.kind,
        status=outcome.status,
        duration_ms=outcome.duration_ms,
        arguments=outcome.arguments,
        result=outcome.result,
        result_summary=outcome.summary,
        error_code=outcome.error_code,
    )
    if outcome.ok:
        return reply(render_prompt(_prompt("done"), data))
    if outcome.error_code == ErrorCode.SLOT_UNAVAILABLE:
        # Créneau pris entre le récapitulatif et le « oui » : on propose de recommencer.
        return reply(render_prompt(_prompt("slot_taken"), data), [actions.start_scenario(CODE)])
    values = {**data, "error": outcome.result.get("message") or outcome.error_code}
    return reply(
        render_prompt(_prompt("failed"), values), [actions.contact_human()], "fallback_human"
    )


SCENARIO = Scenario(
    code=CODE,
    steps=(
        Step("preregistration", choices=preregistration_choices),
        Step(
            "reason",
            choices=reason_choices,
            stop_on={v: v for v in (MCQ_REQUIRED, REPORT_PENDING, NOT_READY)},
            stop_start={MCQ_REQUIRED: "interview_mcq"},
        ),
        Step("slot", choices=slot_choices, parse_text=parse_slot),
        Step(
            "confirm",
            choices=yes_no,
            confirm=True,
            stop_on={"no": "not_confirmed"},
        ),
    ),
    on_start=on_start,
    finish=finish,
    owners="SA-75 / SA-76 (Yosr)",
)
