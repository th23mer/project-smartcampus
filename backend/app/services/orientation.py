"""Orientation adaptée au profil (SA-66) : comparaison **déterministe** au catalogue publié.

Déroulé :

1. le code vérifie les informations nécessaires (diplômes, niveau, domaine, objectif, année). S'il
   en manque, il renvoie les questions à poser (`prompts/orientation/questions/`) et **aucune
   recommandation** ;
2. les formations du domaine sont cherchées dans le catalogue publié (`search_catalogue`) ;
3. l'année d'entrée et la catégorie de candidat viennent du dossier : un bachelier entre en 1re
   année ; après `n` années d'études, au plus en année `n + 1`, selon les conditions publiées ;
4. chaque formation passe par `check_eligibility`. Un critère KO, une condition réservée à
   d'autres profils ou l'absence de condition publiée l'écarte, avec la raison ; un critère
   inconnu reste « à vérifier » ;
5. les tarifs viennent du catalogue ; un tarif non publié est signalé, jamais estimé.

Aucun LLM ici et aucune écriture : le résultat est indicatif, la décision reste humaine (P4).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.prompts import load_prompt, render_prompt
from app.core.security import CurrentUser
from app.models import (
    AdmissionCondition,
    CandidateProfile,
    FeeSchedule,
)
from app.schemas.admission import (
    AdmissionConditionOfficial,
    BacProfile,
    ConditionVerdict,
    PrerequisiteOfficial,
    grade_str,
)
from app.schemas.orientation import (
    AcademicSituation,
    MissingInformation,
    OfficialFee,
    OrientationCriterion,
    OrientationFees,
    OrientationResult,
    ProgrammeAssessment,
    SetAsideProgramme,
)
from app.schemas.programmes import ProgrammeRef, SpecialityRef
from app.services import candidate_profile as profiles
from app.services.catalogue.admission import check_eligibility, official_conditions
from app.services.catalogue.fees import official_fees
from app.services.catalogue.programmes import fold, get_programme_detail, tokens_of
from app.services.catalogue.publication import official_academic_years, official_speciality_codes
from app.services.preregistrations import bac_profile
from app.tools.search_catalogue import CatalogueHit, SearchCatalogueInput, search_catalogue

#: Résultats lus par mot-clé (plafond de `search_catalogue`).
SEARCH_LIMIT = 25
#: Meilleur verdict d'abord.
STATUS_RANK = {"met": 0, "unknown": 1, "not_met": 2}
COMPATIBILITY = {"met": "high", "unknown": "medium"}
HIGHER_EDUCATION_CATEGORIES = ("transfer_student", "higher_education_graduate")


@dataclass(frozen=True)
class Situation:
    """Ce que le dossier permet d'établir, sans rien supposer."""

    profile: CandidateProfile
    higher_education_years: int
    #: Diplôme du supérieur, « none » si le candidat n'en a aucun, None si inconnu.
    diploma: str | None
    has_higher_education: bool

    @property
    def max_entry_level(self) -> int | None:
        if not self.has_higher_education:
            return 1
        return self.higher_education_years + 1 if self.higher_education_years else None

    def accepts(self, condition: AdmissionConditionOfficial) -> bool:
        """La condition concerne-t-elle ce candidat (catégorie et année d'entrée) ?"""
        if not self.has_higher_education:
            return condition.applicant_category == "new_bachelor" and condition.entry_level == 1
        limit = self.max_entry_level
        return condition.applicant_category in HIGHER_EDUCATION_CATEGORIES and (
            limit is None or condition.entry_level <= limit
        )

    def for_condition(self, condition: AdmissionConditionOfficial) -> BacProfile:
        """Profil du dossier, pour la catégorie et l'année d'entrée de la condition."""
        profile = bac_profile(self.profile, condition.entry_level)
        return profile.model_copy(update={"applicant_category": condition.applicant_category})


def read_situation(profile: CandidateProfile) -> Situation:
    records = list(profile.academic_records)
    years = {r.year for r in records if r.record_type == "university_year"}
    diploma = profiles.higher_diploma(profile)
    return Situation(
        profile=profile,
        higher_education_years=len(years),
        diploma=diploma.diploma if diploma else None,
        has_higher_education=any(r.record_type != "bac" for r in records),
    )


# --- Informations manquantes --------------------------------------------------------------------


def _question(field: str, provide_via: str, **values: object) -> MissingInformation:
    choices = values.pop("choices", [])
    return MissingInformation(
        field=field,  # type: ignore[arg-type]
        question=render_prompt(f"orientation/questions/{field}.txt", values),
        provide_via=provide_via,  # type: ignore[arg-type]
        choices=choices,  # type: ignore[arg-type]
    )


def _missing_from_profile(profile: CandidateProfile | None) -> list[MissingInformation]:
    """Diplôme et niveau : ils ne viennent que du dossier."""
    if profile is None:
        return [_question("diploma", "profile"), _question("education_level", "profile")]
    missing = []
    bac = bac_profile(profile, 1)
    if bac.bac_section is None:
        missing.append(_question("diploma", "profile"))
    elif bac.bac_average is None:
        missing.append(_question("bac_average", "profile"))
    situation = read_situation(profile)
    if profile.candidate_type == "transfer" and not situation.has_higher_education:
        missing.append(_question("education_level", "profile"))
    if situation.has_higher_education and situation.diploma is None:
        missing.append(_question("higher_diploma", "profile"))
    return missing


def _usable_keywords(values: Sequence[str]) -> list[str]:
    """Mots-clés non vides, sans doublon. Ils ne sont jamais découpés par le code."""
    out: dict[str, str] = {}
    for value in values:
        if any(ch.isalnum() for ch in value) and tokens_of(value):
            out.setdefault(fold(value), value.strip()[:200])
    return list(out.values())


async def _published_years(session: AsyncSession, as_of: date) -> list[str]:
    years: set[str] = set()
    for model in (AdmissionCondition, FeeSchedule):
        years.update(await official_academic_years(session, model, as_of))
    return sorted(years)


# --- Comparaison d'une formation ----------------------------------------------------------------


@dataclass(frozen=True)
class Comparison:
    """Meilleure condition applicable d'une formation (ou d'une de ses spécialités)."""

    condition: AdmissionConditionOfficial
    verdict: ConditionVerdict
    missing_information: list[str]


async def _best_comparison(
    session: AsyncSession,
    situation: Situation,
    conditions: Sequence[AdmissionConditionOfficial],
    as_of: date,
    speciality_id: uuid.UUID | None,
) -> Comparison | None:
    """Compare le dossier à chaque condition applicable ; meilleur verdict, puis année la plus
    haute (le parcours le plus court pour le candidat)."""
    found = []
    for condition in conditions:
        result = await check_eligibility(
            session,
            condition.programme_id,
            condition.academic_year,
            as_of,
            situation.for_condition(condition),
            speciality_id=speciality_id,
        )
        found += [
            Comparison(condition, verdict, result.missing_information)
            for verdict in result.verdicts
        ]
    return min(
        found,
        key=lambda c: (STATUS_RANK[c.verdict.status], -c.condition.entry_level),
        default=None,
    )


def _criteria(
    hit: CatalogueHit,
    keywords: Sequence[str],
    comparison: Comparison,
    prerequisites: Sequence[PrerequisiteOfficial],
) -> list[OrientationCriterion]:
    out = [
        OrientationCriterion(
            criterion="domain",
            label="Domaine recherché",
            assessment="met",
            expected=list(keywords),
            actual=hit.name,
            explanation=f"La fiche officielle correspond à : {', '.join(keywords)}.",
            computed_by="tool:search_catalogue",
            source=hit.source,
        )
    ]
    out += [
        OrientationCriterion(
            criterion=c.criterion,
            label=c.label,
            assessment=c.status,
            expected=c.expected,
            actual=c.actual,
            explanation=c.explanation,
            computed_by="tool:check_eligibility",
            source=comparison.verdict.source,
        )
        for c in comparison.verdict.criteria
    ]
    out += [
        OrientationCriterion(
            criterion="prerequisite",
            label="Prérequis du cursus" if p.is_mandatory else "Prérequis conseillé",
            assessment="unknown",
            expected=p.label,
            explanation=f"{p.label} : à vérifier avec le responsable de la formation.",
            computed_by="tool:get_admission_conditions",
            source=p.source,
        )
        for p in prerequisites
    ]
    return out


async def _fees(
    session: AsyncSession,
    programme_id: uuid.UUID,
    speciality_id: uuid.UUID | None,
    academic_year: str,
    entry_level: int,
    as_of: date,
) -> OrientationFees:
    """Tarifs publiés de l'année d'entrée : formation, et spécialités qui ont leur propre grille.
    Toutes les catégories tarifaires sont rendues (le dossier ne dit pas laquelle s'applique)."""
    scopes: list[uuid.UUID | None] = [speciality_id]
    if speciality_id is None:
        scopes += await official_speciality_codes(
            session, FeeSchedule, programme_id, as_of, academic_year
        )
    schedules = {}
    for scope in scopes:
        data = await official_fees(
            session,
            programme_id,
            academic_year,
            as_of,
            speciality_id=scope,
            study_year=entry_level,
        )
        schedules |= {s.id: s for s in data.fee_schedules}
    return OrientationFees(
        published=bool(schedules),
        notice=None if schedules else load_prompt("catalogue/fees_not_published.txt"),
        schedules=[
            OfficialFee(
                speciality_id=str(s.speciality_id) if s.speciality_id else None,
                study_year=s.study_year,
                student_category=s.student_category,
                registration_fee=s.registration_fee,
                tuition_fee=s.tuition_fee,
                other_fees=s.other_fees,
                annual_total=s.annual_total,
                source=s.source,
            )
            for s in schedules.values()
        ],
    )


def _hidden_fees() -> OrientationFees:
    """Outil des tarifs coupé par l'admin : aucun tarif n'est lu, et c'est dit."""
    return OrientationFees(
        published=False, notice=load_prompt("catalogue/fees_disabled.txt"), schedules=[]
    )


def _reasons(
    keywords: Sequence[str], comparison: Comparison, fees: OrientationFees, with_fees: bool
) -> list[str]:
    level = comparison.condition.entry_level
    entry = "1re année" if level == 1 else f"{level}e année"
    criteria = comparison.verdict.criteria
    met = [c.label for c in criteria if c.status == "met"]
    unknown = [c.label for c in criteria if c.status == "unknown"]
    reasons = [
        f"Domaine : la formation correspond à {', '.join(keywords)}.",
        f"Niveau : dossier comparé à la condition publiée pour une entrée en {entry}.",
        f"Condition officielle publiée : « {comparison.condition.label} »",
    ]
    if met:
        reasons.append(f"Critères publiés satisfaits : {', '.join(met)}.")
    if unknown:
        reasons.append(f"Critères à vérifier : {', '.join(unknown)}.")
    if with_fees and not fees.published:
        reasons.append("Tarif officiel non publié pour cette année.")
    return reasons


def _targets(hit: CatalogueHit, detail: dict, own: set[uuid.UUID]) -> list[SpecialityRef | None]:
    """Formation entière, puis chaque spécialité du domaine qui a **sa propre** condition.

    Si le mot-clé vise la formation elle-même, toutes ses spécialités comptent."""
    specialities = hit.matched_specialities or [
        SpecialityRef(id=s["id"], code=s["code"], name=s["name"]) for s in detail["specialities"]
    ]
    return [None, *(s for s in specialities if s.id in own)]


async def _assess_programme(
    session: AsyncSession,
    situation: Situation,
    hit: CatalogueHit,
    keywords: list[str],
    academic_year: str,
    as_of: date,
    with_fees: bool,
) -> tuple[list[ProgrammeAssessment], list[SetAsideProgramme]]:
    detail = await get_programme_detail(session, hit.programme_id, as_of)
    own = await official_speciality_codes(
        session, AdmissionCondition, hit.programme_id, as_of, academic_year
    )
    programme = ProgrammeRef(
        id=hit.programme_id,
        code=hit.code,
        name=hit.name,
        institution=hit.institution,
        level=hit.level,
    )
    kept: list[ProgrammeAssessment] = []
    aside: list[SetAsideProgramme] = []
    others: list[AdmissionConditionOfficial] = []
    for speciality in _targets(hit, detail, set(own)):
        speciality_id = speciality.id if speciality else None
        published = await official_conditions(
            session, hit.programme_id, academic_year, as_of, speciality_id=speciality_id
        )
        applicable = [c for c in published.conditions if situation.accepts(c)]
        comparison = await _best_comparison(session, situation, applicable, as_of, speciality_id)
        if comparison is None:
            others += published.conditions
            continue
        verdict = comparison.verdict
        if verdict.status == "not_met":
            aside.append(
                SetAsideProgramme(
                    programme=programme,
                    speciality=speciality,
                    reason_code="criteria_not_met",
                    reasons=[c.explanation for c in verdict.criteria if c.status == "not_met"],
                    source=verdict.source,
                )
            )
            continue
        condition = comparison.condition
        fees = (
            await _fees(
                session,
                hit.programme_id,
                speciality_id,
                academic_year,
                condition.entry_level,
                as_of,
            )
            if with_fees
            else _hidden_fees()
        )
        kept.append(
            ProgrammeAssessment(
                programme=programme,
                speciality=speciality,
                matched_specialities=hit.matched_specialities,
                matched_keywords=keywords,
                entry_level=condition.entry_level,
                applicant_category=condition.applicant_category,
                compatibility_level=COMPATIBILITY[verdict.status],  # type: ignore[arg-type]
                reasons=_reasons(keywords, comparison, fees, with_fees),
                criteria=_criteria(hit, keywords, comparison, published.prerequisites),
                missing_information=comparison.missing_information,
                next_steps=verdict.next_steps,
                career_outcomes=detail["career_outcomes"],
                fees=fees,
                source=hit.source,
            )
        )
    if not kept and not aside and others:
        aside.append(
            SetAsideProgramme(
                programme=programme,
                speciality=None,
                reason_code="other_applicants_only",
                reasons=[
                    f"Condition publiée pour un autre profil que le vôtre : {summary}"
                    for summary in dict.fromkeys(c.label for c in others)
                ],
                source=others[0].source,
            )
        )
    elif not kept and not aside:
        aside.append(
            SetAsideProgramme(
                programme=programme,
                speciality=None,
                reason_code="conditions_not_published",
                reasons=[
                    f"Aucune condition d'admission n'est publiée pour {academic_year} : "
                    "la compatibilité ne peut pas être vérifiée."
                ],
                source=hit.source,
            )
        )
    return kept, aside


async def _search(
    session: AsyncSession, keywords: Sequence[str], as_of: date
) -> list[tuple[CatalogueHit, list[str]]]:
    """Formations publiées du domaine, avec les mots-clés qui les ont trouvées. Les plus citées
    d'abord, puis l'ordre de pertinence du catalogue (nom avant description)."""
    found: dict[uuid.UUID, tuple[CatalogueHit, list[str]]] = {}
    position: dict[uuid.UUID, int] = {}
    for keyword in keywords:
        hits = await search_catalogue(
            session, SearchCatalogueInput(query=keyword, on_date=as_of, limit=SEARCH_LIMIT)
        )
        for rank, hit in enumerate(hits.results):
            position[hit.programme_id] = min(rank, position.get(hit.programme_id, rank))
            known = found.setdefault(hit.programme_id, (hit, []))
            known[1].append(keyword)
            refs = {s.id: s for s in (*known[0].matched_specialities, *hit.matched_specialities)}
            known[0].matched_specialities = list(refs.values())
    return sorted(found.values(), key=lambda f: (-len(f[1]), position[f[0].programme_id]))


# --- Cas d'usage ----------------------------------------------------------------------------------


async def recommend(
    session: AsyncSession,
    user: CurrentUser,
    *,
    academic_year: str | None,
    as_of: date,
    max_results: int,
    domain_keywords: Sequence[str] = (),
    goal: str | None = None,
    with_fees: bool = True,
) -> OrientationResult:
    """Formations recommandées pour le candidat connecté, ou questions à lui poser.

    `domain_keywords` et `goal` viennent de la conversation (outil de l'agent) et l'emportent sur
    le profil ; l'API ne les fournit pas et utilise les intérêts et l'objectif déclarés.
    `with_fees=False` (outil `get_fees` coupé) : même comparaison, sans lire aucun tarif.
    """
    profiles.ensure_candidate(user)
    profile = await profiles.load(session, user.id)
    told = _usable_keywords(domain_keywords)
    keywords = told or _usable_keywords([str(i) for i in (profile.interests if profile else [])])
    told_goal = (goal or "").strip() or None
    final_goal = told_goal or ((profile.goals or "").strip() or None if profile else None)
    years = await _published_years(session, as_of)

    missing = _missing_from_profile(profile)
    if not keywords:
        missing.append(_question("domain", "answer"))
    if final_goal is None:
        missing.append(_question("goal", "answer"))
    if years and academic_year not in years:
        missing.append(_question("academic_year", "answer", years=", ".join(years), choices=years))

    situation = read_situation(profile) if profile else None
    result = OrientationResult(
        status="incomplete",
        as_of=as_of,
        academic_year=academic_year,
        situation=_situation_out(situation) if situation else None,
        domain_keywords=keywords,
        domain_origin=("conversation" if told else "profile") if keywords else None,
        goal=final_goal,
        goal_origin=("conversation" if told_goal else "profile") if final_goal else None,
        missing=missing,
        next_question=missing[0].question if missing else None,
        recommendations=[],
        other_eligible_count=0,
        set_aside=[],
        disclaimer=load_prompt("orientation/disclaimer.txt"),
    )
    if not years:
        result.status = "no_official_data"
        result.missing = []
        result.next_question = None
        result.disclaimer = load_prompt("orientation/no_official_data.txt")
        return result
    if missing or situation is None or academic_year is None:
        return result

    hits = await _search(session, keywords, as_of)
    if not hits:
        result.status = "no_match"
        result.next_question = render_prompt(
            "orientation/questions/domain_no_match.txt", {"keywords": ", ".join(keywords)}
        )
        return result
    kept: list[ProgrammeAssessment] = []
    for hit, matched in hits:
        good, aside = await _assess_programme(
            session, situation, hit, matched, academic_year, as_of, with_fees
        )
        kept += good
        result.set_aside += aside
    kept.sort(key=lambda a: a.compatibility_level != "high")  # tri stable : pertinence conservée
    result.status = "ready" if kept else "no_recommendation"
    result.recommendations = kept[:max_results]
    result.other_eligible_count = max(len(kept) - max_results, 0)
    return result


def _situation_out(situation: Situation) -> AcademicSituation:
    bac = bac_profile(situation.profile, 1)
    diploma = None if situation.diploma == "none" else situation.diploma
    no_higher_diploma = situation.diploma == "none" or not situation.has_higher_education
    if diploma is None and bac.bac_section and no_higher_diploma:
        diploma = "baccalaureate"
    return AcademicSituation(
        bac_section=bac.bac_section,
        bac_average=grade_str(bac.bac_average),
        highest_diploma=diploma,
        higher_education_years=situation.higher_education_years,
        max_entry_level=situation.max_entry_level,
    )
