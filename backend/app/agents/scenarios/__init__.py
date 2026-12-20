"""Scénarios guidés (ADR-07) : déclarations et registre `SCENARIOS` (code → scénario)."""

from __future__ import annotations

from app.agents.scenarios.appointment import SCENARIO as APPOINTMENT
from app.agents.scenarios.base import Scenario
from app.agents.scenarios.interview_mcq import SCENARIO as INTERVIEW_MCQ
from app.agents.scenarios.preregistration import SCENARIO as PREREGISTRATION
from app.agents.scenarios.skeletons import EQUIVALENCE

SCENARIOS: dict[str, Scenario] = {
    s.code: s for s in (PREREGISTRATION, APPOINTMENT, INTERVIEW_MCQ, EQUIVALENCE)
}

__all__ = ["SCENARIOS", "Scenario"]
