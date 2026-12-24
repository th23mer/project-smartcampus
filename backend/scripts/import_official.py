"""Import du catalogue officiel IIT / ISB (données relevées sur iit.tn et isb.tn).

Les fiches viennent de `scripts/official_data/*.yaml` : chacune porte l'URL, la date du relevé et
l'extrait exact qui la justifie. Ce qui n'est pas publié par l'école reste absent (NULL, ou ligne
non créée). Rien n'est complété ni calculé ici.

Ce qui est chargé :
- institutions, formations et spécialités : publiées ;
- conditions d'admission : TOUJOURS en brouillon (année non précisée ; test, entretien et dossier
  souvent non mentionnés), à confirmer par un responsable ;
- frais : TOUJOURS en brouillon (montant ambigu, année non publiée), à confirmer par l'école ;
- matières des plans d'études : intitulés seuls. Aucun cursus n'est créé, car les coefficients et
  les volumes horaires, obligatoires en base, ne sont publiés nulle part ;
- rôles et comptes techniques sans connexion, auteurs du catalogue.

Idempotence : une fiche déjà importée (clé `record_key` dans `status_history`) n'est ni recréée ni
modifiée, même si un responsable l'a ensuite corrigée, archivée ou supprimée.
Provenance : `status_history.metadata` garde les sources de chaque fiche publiable.

Lancement (depuis `backend/`), seulement avec APP_ENV=dev ou test :
    uv run python scripts/import_official.py [--database-url URL] [--quiet]
"""

from __future__ import annotations

import argparse
import sys
import uuid
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

SCRIPTS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = SCRIPTS_DIR.parent
for _path in (BACKEND_DIR, SCRIPTS_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import dev_accounts as accounts  # noqa: E402
from sqlalchemy import create_engine, func, select  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.config import DEV_AUTH_ENVS, get_settings  # noqa: E402
from app.models import (  # noqa: E402
    AdmissionCondition,
    FeeSchedule,
    Institution,
    Programme,
    Role,
    Speciality,
    StatusHistory,
    Subject,
    UserAccount,
    UserRole,
)

DATA_DIR = SCRIPTS_DIR / "official_data"
IMPORT_REASON = "Import des données officielles"
INSTITUTION_IDS = {"IIT": accounts.IIT_ID, "ISB": accounts.ISB_ID}


class LegacyCatalogueError(RuntimeError):
    """La base contient encore l'ancien catalogue fictif."""


def load_data(name: str) -> dict[str, Any]:
    return yaml.safe_load((DATA_DIR / name).read_text(encoding="utf-8"))


def to_sync_url(url: str) -> str:
    """URL SQLAlchemy du pilote synchrone psycopg 3 (accepte asyncpg, psycopg ou libpq)."""
    scheme, sep, rest = url.partition("://")
    if not sep or not scheme.startswith("postgresql"):
        raise ValueError("URL PostgreSQL attendue (postgresql://, postgresql+asyncpg://…).")
    return f"postgresql+psycopg://{rest}"


def join_list(values: list[str] | None) -> str | None:
    return " ; ".join(values) if values else None


#: Les sites ne donnent pas l'année, et un test ou un entretien « non mentionné » n'est pas « non
#: exigé » : un responsable confirme chaque condition avant sa publication.
CONDITION_DRAFT_REASON = (
    "Année non précisée par la source ; dossier, test et entretien à confirmer par l'école."
)


def year_notice(academic_year: str, captured_on: date) -> str:
    return (
        f"Année {academic_year} : année en cours au relevé du {captured_on:%d/%m/%Y}, "
        "non précisée par la source."
    )


class OfficialImporter:
    """Crée les fiches manquantes dans une transaction ouverte par l'appelant."""

    def __init__(self, session: Session) -> None:
        self.s = session
        self.created: Counter[str] = Counter()
        self.existing: Counter[str] = Counter()
        catalogue = load_data("catalogue.yaml")
        self.catalogue = catalogue
        self.fees = load_data("fees.yaml")["fee_schedules"]
        self.plans = load_data("study_plans.yaml")["study_plans"]
        self.captured_on = date.fromisoformat(catalogue["captured_on"])
        self.academic_year: str = catalogue["reference_year"]
        self.programme_institution = {p["code"]: p["institution"] for p in catalogue["programmes"]}
        self.institution_ids: dict[str, uuid.UUID] = {}
        self.programme_ids: dict[str, uuid.UUID] = {}

    # --- primitives ---------------------------------------------------------------------------
    def get_or_create(self, model: type, lookup: dict[str, Any], values: dict[str, Any]) -> Any:
        stmt = select(model).filter_by(**lookup)
        row = self.s.scalars(stmt).one_or_none()
        if row is not None:
            self.existing[model.__tablename__] += 1
            return row
        row = model(**lookup, **values)
        self.s.add(row)
        self.s.flush()
        self.created[model.__tablename__] += 1
        return row

    def import_record(
        self,
        model: type,
        record_key: str,
        values: dict[str, Any],
        *,
        institution: str,
        sources: list[dict[str, Any]],
        status: str = "published",
        draft_reason: str | None = None,
    ) -> uuid.UUID:
        """Crée une fiche publiable avec sa provenance, une seule fois ; renvoie son identifiant.

        Le compte de développement de l'institution est inscrit comme auteur, mais l'historique
        dit la vérité : c'est le script (`system`) qui a créé et publié la fiche.
        """
        table = model.__tablename__
        known = self.s.scalar(
            select(StatusHistory.entity_id)
            .where(
                StatusHistory.entity_type == table,
                StatusHistory.metadata_["record_key"].astext == record_key,
            )
            .limit(1)
        )
        if known is not None:
            self.existing[table] += 1
            return known
        author = accounts.STAFF[accounts.AUTHORS[institution]]["id"]
        row = model(
            **values,
            valid_from=self.captured_on,
            publication_status="draft",
            created_by=author,
        )
        self.s.add(row)
        self.s.flush()
        if status == "published":
            row.publication_status = "published"
            row.published_by = author
            row.published_at = func.clock_timestamp()
            self.s.flush()
        self.s.add(
            StatusHistory(
                entity_type=table,
                entity_id=row.id,
                from_status=None,
                to_status=status,
                actor_type="system",
                reason=f"{IMPORT_REASON}. {draft_reason}" if draft_reason else IMPORT_REASON,
                metadata_={"record_key": record_key, "sources": sources},
            )
        )
        self.created[table] += 1
        return row.id

    # --- étapes -------------------------------------------------------------------------------
    def check_no_legacy_catalogue(self) -> None:
        """Refuse une base qui contient l'ancien catalogue de démonstration (codes communs)."""
        urls = self.s.scalars(select(Institution.website_url)).all()
        if any(url and url.rstrip("/").endswith("example.tn") for url in urls):
            raise LegacyCatalogueError(
                "la base contient l'ancien catalogue fictif ; ses lignes publiées sont figées. "
                "Lancez : make reset-db && make up && make migrate && make seed"
            )

    def import_accounts(self) -> None:
        for spec in accounts.STAFF.values():
            self.get_or_create(
                UserAccount,
                {"id": spec["id"]},
                {
                    "email": spec["email"],
                    "password_hash": accounts.NO_LOGIN_HASH,
                    "full_name": spec["full_name"],
                    "account_type": "staff",
                    "preferred_language": "fr",
                    "account_status": "active",
                    "email_verified_at": func.now(),
                },
            )

    def import_roles(self) -> None:
        role_ids: dict[str, uuid.UUID] = {}
        for spec in accounts.ROLES:
            role = self.get_or_create(
                Role,
                {"code": spec["code"]},
                {
                    "label": spec["label"],
                    "is_staff": spec["is_staff"],
                    "institution_id": self.institution_ids.get(spec["institution"]),
                },
            )
            role_ids[spec["code"]] = role.id
        for spec in accounts.STAFF.values():
            for code in spec["roles"]:
                self.get_or_create(UserRole, {"user_id": spec["id"], "role_id": role_ids[code]}, {})

    def import_institutions(self) -> None:
        for spec in self.catalogue["institutions"]:
            code = spec["code"]
            self.institution_ids[code] = self.import_record(
                Institution,
                f"institution:{code}",
                {
                    "id": INSTITUTION_IDS[code],
                    "code": code,
                    "name_fr": spec["name_fr"],
                    "city": spec["city"],
                    "website_url": spec["website_url"],
                    "description_fr": spec["description_fr"],
                },
                institution=code,
                sources=spec["sources"],
            )

    def import_programmes(self) -> None:
        for spec in self.catalogue["programmes"]:
            code = spec["code"]
            self.programme_ids[code] = self.import_record(
                Programme,
                f"programme:{code}",
                {
                    "institution_id": self.institution_ids[spec["institution"]],
                    "code": code,
                    "name_fr": spec["name_fr"],
                    "programme_type": spec["programme_type"],
                    "diploma_name_fr": spec["diploma_name_fr"],
                    "duration_years": spec["duration_years"],
                    "total_ects": spec["total_ects"],
                    "description_fr": spec["description_fr"],
                },
                institution=spec["institution"],
                sources=spec["sources"],
            )
        for spec in self.catalogue["specialities"]:
            programme = spec["programme"]
            self.import_record(
                Speciality,
                f"speciality:{programme}:{spec['code']}",
                {
                    "programme_id": self.programme_ids[programme],
                    "code": spec["code"],
                    "name_fr": spec["name_fr"],
                    "description_fr": spec["description_fr"],
                    "career_outcomes_fr": join_list(spec["career_outcomes_fr"]),
                },
                institution=self.programme_institution[programme],
                sources=spec["sources"],
            )

    def import_admission_conditions(self) -> None:
        for spec in self.catalogue["admission_conditions"]:
            programme = spec["programme"]
            notice = year_notice(self.academic_year, self.captured_on)
            self.import_record(
                AdmissionCondition,
                f"admission_condition:{programme}:{spec['entry_level']}:{self.academic_year}",
                {
                    "programme_id": self.programme_ids[programme],
                    "entry_level": spec["entry_level"],
                    "applicant_category": spec["applicant_category"],
                    "required_diploma": spec["required_diploma"],
                    "accepted_bac_sections": spec["accepted_bac_sections"],
                    "requires_application_file": spec["requires_application_file"],
                    "requires_test": spec["requires_test"],
                    "requires_interview": spec["requires_interview"],
                    "academic_year": self.academic_year,
                    "summary_fr": f"{spec['summary_fr']} {notice}",
                },
                institution=self.programme_institution[programme],
                sources=spec["sources"],
                status="draft",
                draft_reason=spec.get("draft_reason") or CONDITION_DRAFT_REASON,
            )

    def import_fees(self) -> None:
        for spec in self.fees:
            programme, category = spec["programme"], spec["student_category"]
            extracts = "\n".join(e for source in spec["sources"] for e in source["extracts"])
            amount = f"{spec['published_amount']} {spec['currency']}"
            self.import_record(
                FeeSchedule,
                f"fee_schedule:{programme}:{category}:{self.academic_year}",
                {
                    "programme_id": self.programme_ids[programme],
                    "study_year": spec["study_year"],
                    "student_category": category,
                    "academic_year": self.academic_year,
                    "currency": spec["currency"],
                    "registration_fee": Decimal(spec["registration_fee"]),
                    "annual_tuition_fee": Decimal(spec["published_amount"]),
                    "notes_fr": (
                        f"À CONFIRMER PAR L'ÉCOLE AVANT PUBLICATION. Le site affiche {amount} pour "
                        f"« {spec['published_period']} » sans dire s'il s'agit du total des "
                        f"9 mois ou d'un montant par mois : {amount} est recopié tel quel, "
                        f"sans calcul. {year_notice(self.academic_year, self.captured_on)}\n"
                        f"Extrait exact ({spec['sources'][0]['url']}) :\n{extracts}"
                    ),
                },
                institution=self.programme_institution[programme],
                sources=spec["sources"],
                status="draft",
                draft_reason="Montant ambigu et année non publiée : confirmation humaine requise.",
            )

    def import_subjects(self) -> None:
        """Référentiel des matières : code et intitulé (la source est dans study_plans.yaml)."""
        known = {(i, c) for i, c in self.s.execute(select(Subject.institution_id, Subject.code))}
        for plan in self.plans:
            institution_id = self.institution_ids[self.programme_institution[plan["programme"]]]
            names = {
                subject["code"]: subject["name"]
                for semester in plan["semesters"]
                for subject in semester["subjects"]
            }
            for code, name in names.items():
                if (institution_id, code) in known:
                    self.existing["subject"] += 1
                    continue
                self.s.add(Subject(institution_id=institution_id, code=code, name_fr=name))
                self.created["subject"] += 1
        self.s.flush()

    def run(self) -> None:
        self.check_no_legacy_catalogue()
        self.import_accounts()
        self.import_institutions()
        self.import_roles()
        self.import_programmes()
        self.import_admission_conditions()
        self.import_fees()
        self.import_subjects()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Importe le catalogue officiel IIT / ISB (dev et test seulement)."
    )
    parser.add_argument(
        "--database-url",
        help="URL de la base (rôle applicatif). Défaut : DATABASE_URL (.env ou environnement).",
    )
    parser.add_argument("--quiet", action="store_true", help="N'affiche pas le détail par table.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    if settings.app_env not in DEV_AUTH_ENVS:
        print(
            "ERREUR : cet import crée des comptes de développement ; il exige APP_ENV=dev ou test.",
            file=sys.stderr,
        )
        return 2
    url = args.database_url or settings.database_url
    if not url:
        print("ERREUR : aucune base indiquée (--database-url ou DATABASE_URL).", file=sys.stderr)
        return 2

    engine = create_engine(to_sync_url(url))
    try:
        with Session(engine) as session, session.begin():
            importer = OfficialImporter(session)
            importer.run()
    except (SQLAlchemyError, LegacyCatalogueError) as exc:
        print(f"ERREUR pendant l'import (aucune donnée écrite) : {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()

    created, existing = importer.created, importer.existing
    print(
        f"Import officiel terminé : {created.total()} ligne(s) créée(s), "
        f"{existing.total()} déjà présente(s)."
    )
    if not args.quiet:
        for table in sorted(created | existing):
            print(f"  {table:<22}{created[table]:>6} créée(s){existing[table]:>6} présente(s)")
        print("Frais : en brouillon, à confirmer par l'école avant publication.")
        print("Comptes techniques sans connexion (créer un compte staff via scripts/create_staff.py) :")
        for spec in accounts.STAFF.values():
            print(f"  {spec['id']}  {','.join(spec['roles'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
