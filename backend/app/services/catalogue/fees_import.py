"""Import d'un fichier de frais : aperçu, puis écriture en brouillons.

1. `preview` : lit le fichier, le compare à la base et renvoie ce qui serait fait, ligne par ligne
   (créer, modifier, inchangée, en erreur). N'écrit rien.
2. `apply` : refait le même calcul dans la transaction d'écriture. Une seule ligne en erreur →
   rien n'est écrit. L'empreinte de l'aperçu est exigée : si une grille a changé entre-temps, 409.

L'import ne touche que des **brouillons** : la publication reste une décision humaine
(`/publish`). Une grille publiée n'est jamais modifiée ; un nouveau brouillon est créé à côté.
Aucun LLM.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser
from app.models import FeeSchedule, Institution, PaymentPlan, Programme, Speciality
from app.schemas.catalogue_common import Money
from app.schemas.fees import FeeImportReport, FeeImportRow, FeeScheduleCreate, ImportIssue
from app.services.catalogue.fees import FEE_SPEC, money_columns
from app.services.catalogue.fees_file import CATEGORY_LABELS, FileRow, build_template, read_file
from app.services.catalogue.publication import compute_etag, scope_filter, staff_scope
from app.services.catalogue.tx import flush_or_translate, staff_transaction

#: Colonne du fichier → colonnes de `fee_schedule` qu'elle peut changer.
FIELD_OF = {
    "frais_inscription": "registration_fee",
    "autres_frais": "other_fees",
    "libelle_autres_frais": "other_fees_label_fr",
    "devise": "currency",
    "valide_du": "valid_from",
    "valide_au": "valid_to",
    "notes": "notes_fr",
}
TUITION_COLUMNS = ("scolarite_annuelle", "scolarite_mensuelle", "nombre_mois")
TUITION_FIELDS = ("annual_tuition_fee", "monthly_tuition_fee", "tuition_months")
COMPARED = (*FIELD_OF.values(), *TUITION_FIELDS)

#: Champ du schéma d'API → colonne du fichier (messages d'erreur).
API_TO_COLUMN = {
    "registration_fee": "frais_inscription",
    "tuition_fee": "scolarite_annuelle",
    "tuition_per_month": "scolarite_mensuelle",
    "other_fees": "autres_frais",
    "other_fees_label_fr": "libelle_autres_frais",
    "notes_fr": "notes",
}

Key = tuple[uuid.UUID, uuid.UUID | None, int | None, str, str]


@dataclass
class _Programme:
    id: uuid.UUID
    code: str
    name: str
    years: int
    institution: str
    in_scope: bool
    active: bool
    specialities: dict[str, tuple[uuid.UUID, str, bool]] = field(default_factory=dict)


@dataclass
class _Planned:
    """Décision prise pour une ligne."""

    row: FileRow
    action: str = "error"
    values: dict[str, Any] = field(default_factory=dict)
    target: FeeSchedule | None = None
    changes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


async def _programmes(session: AsyncSession, user: CurrentUser) -> dict[str, _Programme]:
    scope = await staff_scope(session, user)
    rows = await session.execute(
        select(Programme, Institution.code)
        .join(Institution, Institution.id == Programme.institution_id)
        .order_by(Institution.code, Programme.code)
    )
    by_id = {
        p.id: _Programme(
            id=p.id,
            code=p.code,
            name=p.name_fr,
            years=p.duration_years,
            institution=institution,
            in_scope=scope is None or p.institution_id in scope,
            active=p.publication_status != "archived",
        )
        for p, institution in rows
    }
    for s in await session.scalars(select(Speciality).order_by(Speciality.code)):
        by_id[s.programme_id].specialities[s.code.upper()] = (
            s.id,
            s.name_fr,
            s.publication_status != "archived",
        )
    return {p.code.upper(): p for p in by_id.values()}


def _key(row: FeeSchedule) -> Key:
    return (
        row.programme_id,
        row.speciality_id,
        row.study_year,
        row.student_category,
        row.academic_year,
    )


def _resolve(row: FileRow, programmes: dict[str, _Programme]) -> Key | None:
    """Clé métier de la ligne ; les codes inconnus deviennent des erreurs de la ligne."""
    v = row.values
    programme = programmes.get(v.get("code_formation") or "")
    if programme is None or not programme.active:
        if v.get("code_formation"):
            row.errors.append(("code_formation", f"formation inconnue : {v['code_formation']}"))
        return None
    if not programme.in_scope:
        row.errors.append(("code_formation", "formation hors de votre établissement"))
        return None
    speciality_id = None
    if code := v.get("code_specialite"):
        found = programme.specialities.get(code)
        if found is None or not found[2]:
            row.errors.append(
                ("code_specialite", f"spécialité inconnue dans {programme.code} : {code}")
            )
            return None
        speciality_id = found[0]
    year = v.get("annee_etude")
    if year is not None and not 1 <= year <= programme.years:
        row.errors.append(
            ("annee_etude", f"{programme.code} dure {programme.years} an(s) : {year} impossible")
        )
    if not v.get("categorie") or not v.get("annee_universitaire"):
        return None
    return (programme.id, speciality_id, year, v["categorie"], v["annee_universitaire"])


def _payload(row: FileRow, key: Key, base: FeeSchedule | None) -> dict[str, Any] | None:
    """Corps `FeeScheduleCreate` complet : valeurs du fichier, et valeurs actuelles du brouillon
    (sinon de la grille publiée) pour les colonnes absentes du fichier. Les règles croisées
    portent ainsi sur le résultat."""
    v = row.values

    def pick(column: str) -> Any:
        if column in v:
            return v[column]
        return getattr(base, FIELD_OF[column]) if base is not None else None

    currency = v["devise"]

    def money(amount: Decimal | None) -> dict[str, Any] | None:
        return None if amount is None else {"amount": amount, "currency": currency}

    annual, monthly, months = (v.get(c) for c in TUITION_COLUMNS)
    if not any(c in v for c in TUITION_COLUMNS) and base is not None:
        if base.monthly_tuition_fee is not None:
            monthly, months = base.monthly_tuition_fee, base.tuition_months
        else:
            annual = base.annual_tuition_fee
    if (monthly is None) != (months is None):
        row.errors.append(
            (
                "nombre_mois" if months is None else "scolarite_mensuelle",
                "scolarite_mensuelle et nombre_mois vont ensemble",
            )
        )
        return None
    if months is not None and not 1 <= months <= 12:
        row.errors.append(("nombre_mois", "de 1 à 12"))
        return None
    if (annual is None) == (monthly is None):
        row.errors.append(
            (
                "scolarite_annuelle",
                "remplir la scolarité annuelle, ou la scolarité mensuelle avec le nombre de mois"
                if annual is None
                else "scolarité donnée par an et par mois : garder une seule des deux",
            )
        )
        return None
    kept = [c for c in ("autres_frais",) if c not in v and pick(c)]
    if (
        base is not None
        and currency != base.currency
        and (kept or not any(c in v for c in TUITION_COLUMNS))
    ):
        row.errors.append(("devise", "changement de devise : redonner tous les montants"))
        return None
    per_month = None if monthly is None else {**(money(monthly) or {}), "months": months}
    return {
        "programme_id": key[0],
        "speciality_id": key[1],
        "study_year": key[2],
        "student_category": key[3],
        "academic_year": key[4],
        "registration_fee": money(v["frais_inscription"]),
        "tuition_fee": money(annual),
        "tuition_per_month": per_month,
        "other_fees": money(pick("autres_frais")),
        "other_fees_label_fr": pick("libelle_autres_frais"),
        "valid_from": pick("valide_du"),
        "valid_to": pick("valide_au"),
        "notes_fr": pick("notes"),
    }


def _validate(row: FileRow, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Mêmes règles que la saisie à l'écran (`FeeScheduleCreate`), puis colonnes de la table."""
    try:
        data = FeeScheduleCreate.model_validate(payload)
    except ValidationError as exc:
        for error in exc.errors():
            name = str(error["loc"][0]) if error["loc"] else None
            row.errors.append(
                (API_TO_COLUMN.get(name or ""), error["msg"].removeprefix("Value error, "))
            )
        return None
    return money_columns(data.model_dump())


async def _grids(
    session: AsyncSession, programme_ids: set[uuid.UUID], *, lock: bool
) -> dict[Key, dict[str, list[FeeSchedule]]]:
    """Brouillons et grilles publiées des formations du fichier, par clé métier."""
    query = (
        select(FeeSchedule)
        .where(
            FeeSchedule.programme_id.in_(programme_ids),
            FeeSchedule.publication_status.in_(("draft", "published")),
        )
        .order_by(FeeSchedule.id)
        .execution_options(populate_existing=True)
    )
    grids: dict[Key, dict[str, list[FeeSchedule]]] = {}
    for grid in await session.scalars(query.with_for_update() if lock else query):
        found = grids.setdefault(_key(grid), {"draft": [], "published": []})
        found[grid.publication_status].append(grid)
    return grids


def _changed(grid: FeeSchedule, values: dict[str, Any]) -> list[str]:
    return [c for c in COMPARED if getattr(grid, c) != values[c]]


async def _plan(
    session: AsyncSession, user: CurrentUser, rows: list[FileRow], *, lock: bool
) -> tuple[list[_Planned], dict[str, _Programme]]:
    """Décide, sans écrire, ce que devient chaque ligne."""
    programmes = await _programmes(session, user)
    keys = [_resolve(row, programmes) for row in rows]
    lines: dict[Key, list[int]] = {}
    for row, key in zip(rows, keys, strict=True):
        if key is not None:
            lines.setdefault(key, []).append(row.line)
    grids = await _grids(session, {k[0] for k in lines}, lock=lock)
    grid_ids = [g.id for found in grids.values() for g in (*found["draft"], *found["published"])]
    with_plans = set(
        await session.scalars(
            select(PaymentPlan.fee_schedule_id).where(PaymentPlan.fee_schedule_id.in_(grid_ids))
        )
    )

    planned: list[_Planned] = []
    for row, key in zip(rows, keys, strict=True):
        item = _Planned(row)
        planned.append(item)
        if key is None:
            continue
        if len(lines[key]) > 1:
            others = ", ".join(str(n) for n in lines[key] if n != row.line)
            row.errors.append((None, f"même grille que la ligne {others}"))
        found = grids.get(key, {"draft": [], "published": []})
        if len(found["draft"]) > 1:
            row.errors.append(
                (None, "plusieurs brouillons existent pour cette grille : en garder un seul")
            )
        if row.errors:
            continue
        draft = found["draft"][0] if found["draft"] else None
        published = max(found["published"], key=_rank, default=None)
        payload = _payload(row, key, draft or published)
        values = _validate(row, payload) if payload is not None else None
        if values is None:
            continue
        item.values, item.target = values, draft
        if draft is not None:
            item.changes = _changed(draft, values)
            item.action = "update" if item.changes else "unchanged"
            amounts = {"registration_fee", "other_fees", *TUITION_FIELDS}
            if draft.id in with_plans and amounts & set(item.changes):
                item.warnings.append(
                    "Les échéances de paiement de ce brouillon sont à revoir avant publication."
                )
        elif any(not _changed(grid, values) for grid in found["published"]):
            item.action = "unchanged"
        else:
            item.action = "create"
            if any(grid.id in with_plans for grid in found["published"]):
                item.warnings.append(
                    "Les plans de paiement de la grille publiée ne sont pas repris : pour les "
                    "garder, modifier la grille à l'écran."
                )
        if item.action != "unchanged":
            if found["published"]:
                item.warnings.append(
                    "Une grille est déjà publiée : elle reste en vigueur jusqu'à la publication "
                    "de ce brouillon."
                )
            if values["valid_from"] is None:
                item.warnings.append("Date « valide_du » à remplir avant publication.")
    return planned, programmes


def _fingerprint(planned: list[_Planned]) -> str:
    """Empreinte du résultat annoncé : lignes, décisions, valeurs et état des brouillons visés."""
    content = [
        [
            p.row.line,
            p.action,
            compute_etag(p.target) if p.target is not None else None,
            {k: str(v) for k, v in sorted(p.values.items())},
        ]
        for p in planned
    ]
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()[:32]


def _report(planned: list[_Planned], *, applied: bool) -> FeeImportReport:
    def out(p: _Planned) -> FeeImportRow:
        v, currency = p.values, p.values.get("currency", "TND")
        cells = p.row.values
        amounts = {}
        if v:
            total = v["registration_fee"] + v["annual_tuition_fee"] + v["other_fees"]
            amounts = {
                "tuition_fee": Money.of(v["annual_tuition_fee"], currency),
                "annual_total": Money.of(total, currency),
            }
        return FeeImportRow(
            line=p.row.line,
            action="error" if p.row.errors else p.action,
            programme_code=cells.get("code_formation"),
            speciality_code=cells.get("code_specialite"),
            academic_year=cells.get("annee_universitaire"),
            study_year=cells.get("annee_etude"),
            student_category=cells.get("categorie"),
            changes=p.changes,
            warnings=p.warnings,
            errors=[ImportIssue(column=c, message=m) for c, m in p.row.errors],
            **amounts,
        )

    rows = [out(p) for p in planned]
    counts = {a: sum(r.action == a for r in rows) for a in ("create", "update", "unchanged")}
    return FeeImportReport(
        applied=applied,
        fingerprint=_fingerprint(planned),
        created=counts["create"],
        updated=counts["update"],
        unchanged=counts["unchanged"],
        invalid=sum(bool(r.errors) for r in rows),
        rows=rows,
    )


async def preview(
    session: AsyncSession, user: CurrentUser, data: bytes, filename: str | None
) -> FeeImportReport:
    """Ce que ferait l'import, sans rien écrire."""
    rows = await asyncio.to_thread(read_file, data, filename)
    planned, _ = await _plan(session, user, rows, lock=False)
    return _report(planned, applied=False)


async def apply(
    session: AsyncSession,
    user: CurrentUser,
    data: bytes,
    filename: str | None,
    fingerprint: str,
) -> FeeImportReport:
    """Écrit les brouillons annoncés par l'aperçu : tout, ou rien."""
    rows = await asyncio.to_thread(read_file, data, filename)
    async with staff_transaction(session, user):
        # Deux imports simultanés créeraient deux brouillons de la même grille.
        await session.execute(select(func.pg_advisory_xact_lock(func.hashtext("fees_import"))))
        planned, _ = await _plan(session, user, rows, lock=True)
        report = _report(planned, applied=True)
        if report.invalid:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                message="Le fichier contient des erreurs : rien n'a été enregistré.",
                details=[
                    {"field": f"ligne {r.line}" + (f" · {e.column}" if e.column else ""),
                     "issue": e.message}
                    for r in report.rows
                    for e in r.errors
                ],
            )  # fmt: skip
        if report.fingerprint != fingerprint:
            raise AppError(
                ErrorCode.CONFLICT,
                message="Des grilles ont changé depuis l'aperçu : relancer l'aperçu.",
                details={"reason": "preview_outdated"},
            )
        for item in planned:
            if item.action == "create":
                session.add(
                    FeeSchedule(**item.values, publication_status="draft", created_by=user.id)
                )
            elif item.action == "update":
                for name in item.changes:
                    setattr(item.target, name, item.values[name])
        await flush_or_translate(session)
    return report


async def template(session: AsyncSession, user: CurrentUser, *, with_current: bool) -> bytes:
    """Classeur à remplir ; `with_current` : avec les brouillons, ou les grilles publiées quand il
    n'y a pas de brouillon."""
    programmes = [p for p in (await _programmes(session, user)).values() if p.in_scope and p.active]
    listed = [
        (p.institution, p.code, code, name)
        for p in programmes
        for code, name in [
            ("", p.name),
            *((c, n) for c, (_, n, active) in p.specialities.items() if active),
        ]
    ]
    rows: list[dict[str, Any]] = []
    if with_current:
        codes = {p.id: p.code for p in programmes}
        specialities = {sid: c for p in programmes for c, (sid, _, _) in p.specialities.items()}
        scope = scope_filter(FEE_SPEC, await staff_scope(session, user))
        query = select(FeeSchedule).where(
            FeeSchedule.publication_status.in_(("draft", "published")),
            FeeSchedule.programme_id.in_(codes),
        )
        current: dict[Key, FeeSchedule] = {}
        for grid in await session.scalars(query if scope is None else query.where(scope)):
            known = current.get(_key(grid))
            if known is None or _rank(grid) > _rank(known):
                current[_key(grid)] = grid
        rows = [
            _cells(g, codes[g.programme_id], specialities.get(g.speciality_id))
            for g in current.values()
        ]
        rows.sort(key=lambda r: tuple(str(r[c] or "") for c in SORTED_BY))
    return await asyncio.to_thread(build_template, listed, rows)


SORTED_BY = ("code_formation", "code_specialite", "annee_universitaire", "annee_etude", "categorie")


def _rank(grid: FeeSchedule) -> tuple[bool, date]:
    """Brouillon d'abord, puis la grille la plus récente."""
    return grid.publication_status == "draft", grid.valid_from or date.min


def _cells(grid: FeeSchedule, programme: str, speciality: str | None) -> dict[str, Any]:
    monthly = grid.monthly_tuition_fee is not None
    return {
        "code_formation": programme,
        "code_specialite": speciality,
        "annee_universitaire": grid.academic_year,
        "annee_etude": grid.study_year,
        "categorie": CATEGORY_LABELS[grid.student_category],
        "devise": grid.currency,
        "frais_inscription": grid.registration_fee,
        "scolarite_annuelle": None if monthly else grid.annual_tuition_fee,
        "scolarite_mensuelle": grid.monthly_tuition_fee,
        "nombre_mois": grid.tuition_months,
        "autres_frais": grid.other_fees or None,
        "libelle_autres_frais": grid.other_fees_label_fr,
        "valide_du": grid.valid_from,
        "valide_au": grid.valid_to,
        "notes": grid.notes_fr,
    }
