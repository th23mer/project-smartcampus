"""Outils d'agent déterministes du catalogue (SA-21) : `get_fees`, `get_admission_conditions`,
`check_eligibility`.

**Pas de LLM ici.** Ces fonctions lisent seulement des données **publiées et valides** à la date
(défaut : aujourd'hui à Tunis) et appellent les mêmes services que les endpoints publics
(SA-5 §2.1). Les montants et totaux viennent de la base (colonne générée `annual_total`) ;
l'éligibilité est un calcul de code, critère par critère.

Contrat pour E4 (orchestrateur) :

- chaque outil est une coroutine `outil(session, params, *, user=None)` ; `params` est un modèle
  Pydantic (schéma JSON prêt pour le « tool calling » : `TOOL_SPECS`) ;
- le résultat est **toujours** un objet : succès `{"ok": true, "data": ...}` ou erreur
  structurée `{"ok": false, "code", "message", "details"}` (jamais d'exception métier) ;
- `ACADEMIC_YEAR_REQUIRED` (D-J) : l'année manque → `details.available_academic_years` liste les
  années officielles ; **l'agent demande l'année au candidat** (ne pas deviner) ;
- rien de publié : `published = false` et `notice` (ou `NOT_FOUND`, `reason =
  not_published`, si aucune année n'est publiée) ; l'agent le dit et n'estime rien ;
- `NOT_FOUND` : formation / spécialité inconnue ou non publiée à la date ;
- chaque donnée renvoyée porte une carte `source` (entity_type, entity_id, version,
  published_at, valid_from, valid_to) à citer dans la réponse (F1) ;
- `user` est accepté pour l'uniformité des outils (l'agent n'a jamais plus de droits que
  l'utilisateur servi) ; ces lectures sont publiques et ne l'utilisent pas.

Les formations et spécialités se désignent par **code** (ex. `LIC-INFO`, `GLSI`, SA-12 §0) ou
par identifiant.
"""

from __future__ import annotations

import difflib
import uuid
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.prompts import load_prompt, render_prompt
from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser
from app.models import AdmissionCondition, FeeSchedule, Institution, Programme, Speciality
from app.schemas.admission import (
    AdmissionConditionsResponse,
    ApplicantCategory,
    BacProfile,
    EligibilityResult,
)
from app.schemas.catalogue_common import AcademicYear
from app.schemas.fees import FeesResponse
from app.services.catalogue import admission as admission_svc
from app.services.catalogue import fees as fees_svc
from app.services.catalogue import programmes as programmes_svc
from app.services.catalogue.publication import (
    official_filter,
    official_speciality_codes,
    today_tunis,
)

# --- Contrats communs ----------------------------------------------------------------------------


class ToolError(BaseModel):
    """Erreur structurée renvoyée à l'agent (codes SA-5 §1.4)."""

    ok: Literal[False] = False
    code: str = Field(examples=["ACADEMIC_YEAR_REQUIRED"])
    message: str
    details: Any = None


class ProgrammeTarget(BaseModel):
    """Formation visée (code ou id) et spécialité facultative (code ou id)."""

    model_config = ConfigDict(extra="forbid")

    programme_code: str | None = Field(default=None, examples=["LIC-INFO"])
    programme_id: uuid.UUID | None = None
    programme_name: str | None = Field(
        default=None,
        max_length=200,
        description=(
            "Nom ou mots-clés de la formation (ex. « licence informatique »), si le code est "
            "inconnu : l'outil le retrouve, ou liste les formations possibles."
        ),
        examples=["licence informatique"],
    )
    speciality_code: str | None = Field(default=None, examples=["GLSI"])
    speciality_id: uuid.UUID | None = None
    academic_year: AcademicYear | None = Field(
        default=None,
        description=(
            "Année universitaire (ex. 2026-2027). Obligatoire : si elle manque, l'outil renvoie "
            "ACADEMIC_YEAR_REQUIRED avec les années disponibles, et l'agent la demande."
        ),
    )
    as_of: date | None = Field(
        default=None, description="Date de référence ; défaut : aujourd'hui (Africa/Tunis)."
    )

    @model_validator(mode="after")
    def _one_programme(self) -> ProgrammeTarget:
        given = [self.programme_code, self.programme_id, self.programme_name]
        if sum(v is not None for v in given) != 1:
            raise ValueError(
                "indiquer exactement un de programme_code, programme_id ou programme_name ; "
                "code inconnu : passer le nom de la formation dans programme_name (ne pas le "
                "demander au candidat)"
            )
        if self.speciality_code is not None and self.speciality_id is not None:
            raise ValueError("indiquer au plus un de speciality_code ou speciality_id")
        return self


class GetFeesInput(ProgrammeTarget):
    """Entrée de `get_fees`."""

    study_year: int | None = Field(
        default=None, ge=1, le=6, description="Année d'études (1 = 1re année) ; défaut : toutes."
    )
    student_category: Literal["tunisian", "foreign"] | None = Field(
        default=None, description="Catégorie tarifaire ; défaut : toutes."
    )


class GetAdmissionConditionsInput(ProgrammeTarget):
    """Entrée de `get_admission_conditions`."""

    entry_level: int | None = Field(default=None, ge=1, le=5)
    applicant_category: (
        Literal["new_bachelor", "higher_education_graduate", "transfer_student"] | None
    ) = None


class EligibilityProfile(BacProfile):
    """Profil fourni par le LLM : catégorie et année d'entrée obligatoires, jamais supposées."""

    applicant_category: ApplicantCategory = Field(
        description=(
            "Situation dite par le candidat : new_bachelor (nouveau bachelier), "
            "higher_education_graduate (diplômé du supérieur), transfer_student (en transfert). "
            "À demander si elle est inconnue."
        )
    )
    entry_level: int = Field(
        ge=1, le=5, description="Année d'entrée visée (1 = 1re année). À demander si inconnue."
    )


class CheckEligibilityInput(ProgrammeTarget):
    """Entrée de `check_eligibility` : cible + profil scolaire (clés FR, C1)."""

    profile: EligibilityProfile


class PublishedResult(BaseModel):
    """Dit explicitement si une donnée officielle existe pour la demande."""

    ok: Literal[True] = True
    published: bool
    notice: str | None = Field(
        default=None, description="Consigne : rien de publié, ou données propres à une spécialité."
    )


class FeesResult(PublishedResult):
    data: FeesResponse


class AdmissionConditionsResult(PublishedResult):
    data: AdmissionConditionsResponse


class EligibilityToolResult(PublishedResult):
    data: EligibilityResult


# --- Résolution des cibles -----------------------------------------------------------------------


#: Message lu par le LLM : il doit corriger le code, pas conclure que la formation n'existe pas.
UNKNOWN_CODE = (
    "Code de formation inconnu ou non publié à cette date. Reprendre un code de suggestions, ou "
    "le trouver avec search_catalogue ; ne pas conclure que la formation n'existe pas."
)


MAX_CANDIDATES = 8
AMBIGUOUS_NAME = (
    "Plusieurs formations correspondent : reprendre le code de la bonne dans candidates, ou "
    "demander au candidat laquelle (en citant leurs noms)."
)
UNKNOWN_NAME = (
    "Aucune formation publiée ne correspond à ce nom. Essayer d'autres mots-clés avec "
    "search_catalogue avant de conclure qu'elle n'existe pas."
)


async def _close_programmes(session: AsyncSession, code: str, as_of: date) -> list[dict[str, str]]:
    """Formations publiées dont le code ressemble au code donné (ex. ING-INF → ING-INFO)."""
    rows = (
        await session.execute(
            select(Programme.code, Programme.name_fr).where(official_filter(Programme, as_of))
        )
    ).all()
    names = {c.upper(): n for c, n in rows}
    close = difflib.get_close_matches(code.strip().upper(), list(names), n=3, cutoff=0.6)
    return [{"code": c, "name": names[c]} for c in close]


#: Mots du nom qui désignent un niveau ou un établissement : ils filtrent, ils ne cherchent pas.
_NAME_LEVELS = {
    "licence": "licence",
    "master": "master",
    "mastere": "master",
    "ingenieur": "engineering",
    "ingenieurs": "engineering",
    "ingenierie": "engineering",
    "prepa": "preparatory",
    "preparatoire": "preparatory",
}
_NAME_NOISE = frozenset({"cycle", "formation", "diplome", "programme", "national", "nationale"})


async def _programme_by_name(session: AsyncSession, name: str, as_of: date) -> uuid.UUID:
    """Nom ou mots-clés → formation publiée, par une règle fixe ; sinon erreur avec candidates.

    Les mots de niveau (« licence », « ingénieur »…) et d'établissement (« IIT ») filtrent ces
    champs ; tous les autres mots doivent apparaître dans le nom ou le code de la formation.
    """
    tokens = programmes_svc.significant(programmes_svc.tokens_of(name))
    rows = (
        await session.execute(
            select(Programme.id, Programme.code, Programme.name_fr, Programme.programme_type)
            .add_columns(Institution.code)
            .join(Institution, Institution.id == Programme.institution_id)
            .where(official_filter(Programme, as_of), official_filter(Institution, as_of))
        )
    ).all()
    institutions = {inst.lower() for *_, inst in rows}
    levels = {_NAME_LEVELS[t] for t in tokens if t in _NAME_LEVELS}
    wanted_inst = {t for t in tokens if t in institutions}
    words = [
        t for t in tokens if t not in _NAME_LEVELS and t not in wanted_inst and t not in _NAME_NOISE
    ]
    matches = [
        row
        for row in rows
        if (not levels or row[3] in levels)
        and (not wanted_inst or row[4].lower() in wanted_inst)
        and all(
            programmes_svc.text_matches(programmes_svc.fold(f"{row[1]} {row[2]}"), w) for w in words
        )
    ]
    if len(matches) == 1:
        return matches[0][0]
    candidates = [
        {"code": code, "name": label, "institution": inst}
        for _, code, label, _, inst in sorted(matches, key=lambda r: r[1])[:MAX_CANDIDATES]
    ]
    raise AppError(
        ErrorCode.NOT_FOUND,
        message=AMBIGUOUS_NAME if candidates else UNKNOWN_NAME,
        details={"programme_name": name, "candidates": candidates},
    )


async def _resolve(
    session: AsyncSession, target: ProgrammeTarget, as_of: date
) -> tuple[uuid.UUID, uuid.UUID | None]:
    """Code → identifiant (formation publiée et valide ; spécialité de cette formation)."""
    programme_id = target.programme_id
    if target.programme_name is not None:
        programme_id = await _programme_by_name(session, target.programme_name, as_of)
    if target.programme_code is not None:
        programme_id = await session.scalar(
            select(Programme.id).where(
                func.upper(Programme.code) == target.programme_code.strip().upper(),
                official_filter(Programme, as_of),
            )
        )
        if programme_id is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                message=UNKNOWN_CODE,
                details={
                    "programme_code": target.programme_code,
                    "suggestions": await _close_programmes(session, target.programme_code, as_of),
                },
            )
    speciality_id = target.speciality_id
    if target.speciality_code is not None:
        speciality_id = await session.scalar(
            select(Speciality.id).where(
                Speciality.programme_id == programme_id,
                func.upper(Speciality.code) == target.speciality_code.strip().upper(),
                official_filter(Speciality, as_of),
            )
        )
        if speciality_id is None:
            codes = (
                await session.scalars(
                    select(Speciality.code).where(
                        Speciality.programme_id == programme_id,
                        official_filter(Speciality, as_of),
                    )
                )
            ).all()
            raise AppError(
                ErrorCode.NOT_FOUND,
                message="Spécialité introuvable pour cette formation ou non publiée.",
                details={
                    "speciality_code": target.speciality_code,
                    "official_codes": sorted(codes),
                },
            )
    return programme_id, speciality_id


async def _safe[T](call: Callable[[], Awaitable[T]]) -> T | ToolError:
    try:
        return await call()
    except AppError as exc:
        return ToolError(code=str(exc.code), message=exc.message, details=exc.details)


async def _not_published_notice(
    session: AsyncSession,
    model: type[FeeSchedule] | type[AdmissionCondition],
    programme_id: uuid.UUID,
    speciality_id: uuid.UUID | None,
    academic_year: str | None,
    as_of: date,
) -> str:
    """Texte versionné : rien de publié, ou seulement publié par spécialité."""
    prefix = "fees" if model is FeeSchedule else "conditions"
    if speciality_id is None:
        codes = await official_speciality_codes(session, model, programme_id, as_of, academic_year)
        if codes:
            return render_prompt(
                f"catalogue/{prefix}_by_speciality.txt", {"codes": ", ".join(codes.values())}
            )
    return load_prompt(f"catalogue/{prefix}_not_published.txt")


async def _other_grids_notice(
    session: AsyncSession,
    model: type[FeeSchedule] | type[AdmissionCondition],
    programme_id: uuid.UUID,
    speciality_id: uuid.UUID | None,
    academic_year: str,
    as_of: date,
) -> str | None:
    """Données de la formation trouvées sans spécialité : signale celles qui ont les leurs."""
    if speciality_id is not None:
        return None
    codes = await official_speciality_codes(session, model, programme_id, as_of, academic_year)
    if not codes:
        return None
    prefix = "fees" if model is FeeSchedule else "conditions"
    return render_prompt(
        f"catalogue/{prefix}_also_by_speciality.txt", {"codes": ", ".join(codes.values())}
    )


async def _ensure_some_year(
    session: AsyncSession,
    model: type[FeeSchedule] | type[AdmissionCondition],
    exc: AppError,
    programme_id: uuid.UUID,
    speciality_id: uuid.UUID | None,
    as_of: date,
) -> AppError:
    """Sans aucune année publiée, demander l'année au candidat n'aurait pas de sens."""
    no_year = exc.code == ErrorCode.ACADEMIC_YEAR_REQUIRED and not exc.details.get(
        "available_academic_years"
    )
    if not no_year:
        return exc
    notice = await _not_published_notice(session, model, programme_id, speciality_id, None, as_of)
    return AppError(ErrorCode.NOT_FOUND, message=notice, details={"reason": "not_published"})


# --- Outils ------------------------------------------------------------------------------------


async def get_fees(
    session: AsyncSession, params: GetFeesInput, *, user: CurrentUser | None = None
) -> FeesResult | ToolError:
    """Frais officiels d'une formation pour une année universitaire (D-A, D-J)."""

    async def run() -> FeesResult:
        as_of = params.as_of or today_tunis()
        programme_id, speciality_id = await _resolve(session, params, as_of)
        try:
            data = await fees_svc.official_fees(
                session,
                programme_id,
                params.academic_year,
                as_of,
                speciality_id=speciality_id,
                study_year=params.study_year,
                student_category=params.student_category,
            )
        except AppError as exc:
            raise await _ensure_some_year(
                session, FeeSchedule, exc, programme_id, speciality_id, as_of
            ) from exc
        if data.fee_schedules:
            notice = await _other_grids_notice(
                session, FeeSchedule, programme_id, speciality_id, data.academic_year, as_of
            )
            return FeesResult(published=True, notice=notice, data=data)
        notice = await _not_published_notice(
            session, FeeSchedule, programme_id, speciality_id, params.academic_year, as_of
        )
        return FeesResult(published=False, notice=notice, data=data)

    return await _safe(run)


async def get_admission_conditions(
    session: AsyncSession,
    params: GetAdmissionConditionsInput,
    *,
    user: CurrentUser | None = None,
) -> AdmissionConditionsResult | ToolError:
    """Conditions d'admission officielles d'une rentrée (D-I, D-J)."""

    async def run() -> AdmissionConditionsResult:
        as_of = params.as_of or today_tunis()
        programme_id, speciality_id = await _resolve(session, params, as_of)
        try:
            data = await admission_svc.official_conditions(
                session,
                programme_id,
                params.academic_year,
                as_of,
                speciality_id=speciality_id,
                entry_level=params.entry_level,
                applicant_category=params.applicant_category,
            )
        except AppError as exc:
            raise await _ensure_some_year(
                session, AdmissionCondition, exc, programme_id, speciality_id, as_of
            ) from exc
        if data.conditions:
            notice = await _other_grids_notice(
                session, AdmissionCondition, programme_id, speciality_id, data.academic_year, as_of
            )
            return AdmissionConditionsResult(published=True, notice=notice, data=data)
        notice = await _not_published_notice(
            session, AdmissionCondition, programme_id, speciality_id, params.academic_year, as_of
        )
        return AdmissionConditionsResult(published=False, notice=notice, data=data)

    return await _safe(run)


async def check_eligibility(
    session: AsyncSession, params: CheckEligibilityInput, *, user: CurrentUser | None = None
) -> EligibilityToolResult | ToolError:
    """Compare le profil bac aux conditions publiées : verdict critère par critère
    (`met` / `not_met` / `unknown`) + source officielle. **Indicatif** : la décision reste
    humaine ; l'agent doit le dire et demander les informations de `missing_information`."""

    async def run() -> EligibilityToolResult:
        as_of = params.as_of or today_tunis()
        programme_id, speciality_id = await _resolve(session, params, as_of)
        try:
            data = await admission_svc.check_eligibility(
                session,
                programme_id,
                params.academic_year,
                as_of,
                params.profile,
                speciality_id=speciality_id,
            )
        except AppError as exc:
            raise await _ensure_some_year(
                session, AdmissionCondition, exc, programme_id, speciality_id, as_of
            ) from exc
        if data.verdicts:
            return EligibilityToolResult(published=True, data=data)
        notice = await _not_published_notice(
            session, AdmissionCondition, programme_id, speciality_id, params.academic_year, as_of
        )
        return EligibilityToolResult(published=False, notice=notice, data=data)

    return await _safe(run)


# --- Déclaration pour E4 -------------------------------------------------------------------------

#: Description des outils pour l'orchestrateur (nom, description FR, schéma JSON d'entrée).
TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "get_fees",
        "kind": "deterministic",
        "description": (
            "Frais officiels (inscription, scolarité, autres frais, total annuel, plans de "
            "paiement) d'une formation pour une année universitaire. Exige academic_year : "
            "sinon renvoie ACADEMIC_YEAR_REQUIRED et la liste des années disponibles ; "
            "demander alors l'année au candidat. Ne jamais recalculer les montants."
        ),
        "input_schema": GetFeesInput.model_json_schema(),
        "function": get_fees,
    },
    {
        "name": "get_admission_conditions",
        "kind": "deterministic",
        "description": (
            "Conditions d'admission officielles (diplôme, séries du bac, moyenne, notes "
            "minimales, test, entretien) et prérequis d'une formation pour une rentrée. "
            "Exige academic_year (même règle que get_fees)."
        ),
        "input_schema": GetAdmissionConditionsInput.model_json_schema(),
        "function": get_admission_conditions,
    },
    {
        "name": "check_eligibility",
        "kind": "deterministic",
        "description": (
            "Vérifie, par le code, si un profil de bachelier (série, moyenne, notes par matière, "
            "clés françaises) satisfait les conditions publiées d'une formation. Renvoie un "
            "verdict par critère (met / not_met / unknown) et les informations manquantes. "
            "Exige profile.applicant_category et profile.entry_level : si le candidat ne les a "
            "pas dits, les lui demander avant l'appel, ne jamais les supposer. "
            "Résultat indicatif : la décision d'admission appartient au responsable."
        ),
        "input_schema": CheckEligibilityInput.model_json_schema(),
        "function": check_eligibility,
    },
]

__all__ = [
    "TOOL_SPECS",
    "AdmissionConditionsResult",
    "CheckEligibilityInput",
    "EligibilityProfile",
    "EligibilityToolResult",
    "FeesResult",
    "GetAdmissionConditionsInput",
    "GetFeesInput",
    "ToolError",
    "check_eligibility",
    "get_admission_conditions",
    "get_fees",
]
