"""Import du catalogue officiel (`scripts/import_official.py`) sur la vraie base de test.

Le script est lancé deux fois en sous-processus, comme par `make seed`. On vérifie que chaque
donnée a une source officielle, que les deux passes donnent les mêmes lignes, qu'aucun frais n'est
publié et que rien n'est inventé (pas de cursus, pas de candidat, pas de modèle).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

import psycopg
import pytest
import yaml
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.tools.catalogue_tools import (
    CheckEligibilityInput,
    GetFeesInput,
    check_eligibility,
    get_fees,
)
from tests.conftest import db_test_env, plain_url, reset_schema, run_python, table_counts

BACKEND_DIR = Path(__file__).resolve().parents[1]
SCRIPT = "scripts/import_official.py"
DATA_DIR = BACKEND_DIR / "scripts" / "official_data"
OFFICIAL_HOSTS = {"iit.tn", "isb.tn"}
PUBLISHABLE = ("institution", "programme", "speciality", "admission_condition", "fee_schedule")
DAY = "2026-12-18"


def load(name: str) -> dict:
    return yaml.safe_load((DATA_DIR / name).read_text(encoding="utf-8"))


CATALOGUE = load("catalogue.yaml")
FEES = load("fees.yaml")["fee_schedules"]
PLANS = load("study_plans.yaml")["study_plans"]
RECORDS = [
    *CATALOGUE["institutions"],
    *CATALOGUE["programmes"],
    *CATALOGUE["specialities"],
    *CATALOGUE["admission_conditions"],
    *FEES,
]


# --- Fichiers de données --------------------------------------------------------------------------
def test_chaque_fiche_a_url_date_et_extrait() -> None:
    sources = [s for record in RECORDS for s in record["sources"]] + [p["source"] for p in PLANS]
    assert all(record["sources"] for record in RECORDS)
    for source in sources:
        assert urlparse(source["url"]).hostname in OFFICIAL_HOSTS
        assert date.fromisoformat(source["captured_on"]) <= date(2026, 12, 18)
        assert source["extracts"] and all(e.strip() for e in source["extracts"])


def test_textes_et_montants_recopies_de_l_extrait() -> None:
    """Descriptions, débouchés et montants figurent mot pour mot dans l'extrait de la fiche."""
    for record in RECORDS:
        extracts = [e for s in record["sources"] for e in s["extracts"]]
        if record.get("description_fr"):
            assert record["description_fr"] in extracts
        for outcome in record.get("career_outcomes_fr") or []:
            assert outcome in extracts
    for fee in FEES:
        unit = "DT" if fee["currency"] == "TND" else "€"
        extracts = fee["sources"][0]["extracts"]
        assert f"{fee['published_amount']}{unit}/{fee['published_period']}*" in extracts[0]
        assert f"{fee['registration_fee']} {unit}" in extracts[-1]


def test_matieres_codes_coherents() -> None:
    """Un code = un seul intitulé ; les crédits n'existent que si le plan les publie."""
    for plan in PLANS:
        names: dict[str, str] = {}
        for semester in plan["semesters"]:
            for subject in semester["subjects"]:
                first = names.setdefault(subject["code"], subject["name"])
                assert first.lower() == subject["name"].lower()
                assert ("credits" in subject) == plan["credits_published"]


# --- Garde-fous sans base -------------------------------------------------------------------------
@pytest.mark.parametrize("app_env", ["staging", "prod"])
def test_import_refuse_hors_dev_et_test(app_env: str) -> None:
    res = run_python(
        [SCRIPT, "--database-url", "postgresql://x:x@127.0.0.1:1/x"],
        APP_ENV=app_env,
        JWT_SECRET="test-only-jwt-secret-for-pytest-0123456789abcdef",
    )
    assert res.returncode == 2
    assert "APP_ENV=dev ou test" in res.stderr


def test_jeu_fictif_refuse_hors_test_et_absent_de_l_application() -> None:
    res = run_python(
        ["tests/demo_seed/seed.py", "--database-url", "postgresql://x:x@127.0.0.1:1/x"],
        APP_ENV="dev",
    )
    assert res.returncode == 2
    assert "réservé aux tests" in res.stderr
    assert "tests/" in (BACKEND_DIR / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for folder in ("app", "scripts"):
        for path in (BACKEND_DIR / folder).rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            assert "demo_seed" not in source and "seed_data" not in source, path


# --- Import réel sur PostgreSQL -------------------------------------------------------------------
@pytest.fixture(scope="module")
def imported(test_db_schema: str) -> Iterator[dict]:
    app_url = db_test_env("TEST_DATABASE_URL")
    url = plain_url(app_url)
    if any(table_counts(url).values()):
        reset_schema()
    try:
        # Ancien catalogue fictif présent : refus, rien n'est écrit.
        with psycopg.connect(url) as conn:
            author = conn.execute(
                "INSERT INTO user_account (email, password_hash, full_name, account_type)"
                " VALUES ('ancien@example.tn', '!', 'Compte fictif', 'staff') RETURNING id"
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO institution (code, name_fr, city, website_url, created_by)"
                " VALUES ('IIT', 'Ancien catalogue', 'Sfax', 'https://iit.example.tn', %s)",
                (author,),
            )
        refused = run_python([SCRIPT, "--database-url", app_url])
        refused_counts = table_counts(url)
        with psycopg.connect(url) as conn:
            conn.execute("DELETE FROM institution")
            conn.execute("DELETE FROM user_account")

        passes, counts = [], []
        for _ in range(2):
            passes.append(run_python([SCRIPT, "--database-url", app_url]))
            assert passes[-1].returncode == 0, passes[-1].stderr
            counts.append(table_counts(url))
        yield {
            "url": url,
            "app_url": app_url,
            "passes": passes,
            "counts": counts,
            "refused": refused,
            "refused_counts": refused_counts,
        }
    finally:
        reset_schema()


@pytest.fixture
def db(imported: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(imported["url"]) as conn:
        yield conn
        conn.rollback()


@pytest.mark.db
def test_ancien_catalogue_fictif_refuse(imported: dict) -> None:
    assert imported["refused"].returncode == 1
    assert "ancien catalogue fictif" in imported["refused"].stderr
    assert imported["refused_counts"]["programme"] == 0
    assert imported["refused_counts"]["user_account"] == 1  # l'auteur de l'ancien catalogue


@pytest.mark.db
def test_deux_passes_memes_lignes(imported: dict) -> None:
    first, second = imported["counts"]
    assert first == second
    assert "0 ligne(s) créée(s)" in imported["passes"][1].stdout
    subjects = {
        (plan["programme"], s["code"])
        for plan in PLANS
        for semester in plan["semesters"]
        for s in semester["subjects"]
    }
    assert first["institution"] == 2
    assert first["programme"] == len(CATALOGUE["programmes"])
    assert first["speciality"] == len(CATALOGUE["specialities"])
    assert first["admission_condition"] == len(CATALOGUE["admission_conditions"])
    assert first["fee_schedule"] == len(FEES)
    assert first["subject"] == len(subjects)


@pytest.mark.db
def test_rien_d_invente(imported: dict) -> None:
    counts = imported["counts"][1]
    for table in ("curriculum", "curriculum_subject", "bridge", "payment_plan"):
        assert counts[table] == 0
    for table in ("candidate_profile", "embedding_model", "document", "conversation"):
        assert counts[table] == 0
    assert counts["user_account"] == 5  # comptes staff de développement


@pytest.mark.db
@pytest.mark.parametrize("table", PUBLISHABLE)
def test_chaque_ligne_a_sa_source_en_base(db: psycopg.Connection, table: str) -> None:
    rows = db.execute(
        f"SELECT t.id, h.actor_type, h.requires_human, h.metadata FROM {table} t"
        " LEFT JOIN status_history h ON h.entity_id = t.id AND h.entity_type = %s",
        (table,),
    ).fetchall()
    assert rows
    for _, actor_type, requires_human, metadata in rows:
        assert (actor_type, requires_human) == ("system", False)
        for source in metadata["sources"]:
            assert urlparse(source["url"]).hostname in OFFICIAL_HOSTS
            assert source["captured_on"] == DAY and source["extracts"]


@pytest.mark.db
def test_aucun_frais_publie(db: psycopg.Connection) -> None:
    rows = db.execute("SELECT publication_status, published_at, notes_fr FROM fee_schedule")
    for status, published_at, notes in rows.fetchall():
        assert (status, published_at) == ("draft", None)
        assert "À CONFIRMER PAR L'ÉCOLE" in notes and "9 mois*" in notes


@pytest.mark.db
def test_conditions_en_brouillon_avant_confirmation_humaine(db: psycopg.Connection) -> None:
    """Année absente des sites : aucune condition n'est publiée sans un responsable."""
    rows = db.execute(
        "SELECT publication_status, published_at, count(*) FROM admission_condition GROUP BY 1, 2"
    ).fetchall()
    assert rows == [("draft", None, 22)]
    missing = db.execute(
        "SELECT code FROM programme p WHERE NOT EXISTS"
        " (SELECT 1 FROM admission_condition c WHERE c.programme_id = p.id)"
    ).fetchall()
    assert missing == [("LIC-DAFF",)]  # conditions non publiées par l'ISB


@pytest.mark.db
def test_identifiants_de_l_authentification_simulee(db: psycopg.Connection) -> None:
    institutions = dict(db.execute("SELECT code, id::text FROM institution").fetchall())
    assert institutions == {
        "IIT": "5eed0000-0000-4000-8000-000000001001",
        "ISB": "5eed0000-0000-4000-8000-000000001002",
    }
    perimeter = db.execute(
        "SELECT u.id::text, i.code FROM user_account u JOIN user_role ur ON ur.user_id = u.id"
        " JOIN role r ON r.id = ur.role_id JOIN institution i ON i.id = r.institution_id"
        " ORDER BY 1"
    ).fetchall()
    assert perimeter == [
        ("5eed0000-0000-4000-8000-000000000001", "IIT"),
        ("5eed0000-0000-4000-8000-000000000003", "ISB"),
    ]


@pytest.mark.db
async def test_outils_de_l_agent_sur_les_donnees_officielles(imported: dict) -> None:
    """Conditions et frais non confirmés : l'agent ne voit ni les unes ni les autres."""
    engine = create_async_engine(imported["app_url"], poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            verdicts = {}
            for section in ("mathematiques", "lettres"):
                res = await check_eligibility(
                    session,
                    CheckEligibilityInput.model_validate(
                        {
                            "programme_code": "PREPA",
                            "academic_year": "2026-2027",
                            "as_of": DAY,
                            "profile": {
                                "applicant_category": "new_bachelor",
                                "entry_level": 1,
                                "bac_section": section,
                            },
                        }
                    ),
                )
                assert res.ok, res
                verdicts[section] = res.data.status
            assert set(verdicts.values()) == {"no_official_condition"}
            fees = await get_fees(
                session,
                GetFeesInput.model_validate(
                    {"programme_code": "PREPA", "academic_year": "2026-2027", "as_of": DAY}
                ),
            )
            assert "556" not in fees.model_dump_json()
    finally:
        await engine.dispose()


@pytest.mark.db
def test_correction_humaine_conservee(imported: dict) -> None:
    """Dernier test du module : un brouillon corrigé ou supprimé n'est pas rétabli."""
    with psycopg.connect(imported["url"]) as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM fee_schedule ORDER BY id LIMIT 2")]
        conn.execute("UPDATE fee_schedule SET notes_fr = 'Vérifié' WHERE id = %s", (ids[0],))
        conn.execute("DELETE FROM fee_schedule WHERE id = %s", (ids[1],))
    res = run_python([SCRIPT, "--database-url", imported["app_url"]])
    assert res.returncode == 0, res.stderr
    assert "0 ligne(s) créée(s)" in res.stdout
    with psycopg.connect(imported["url"]) as conn:
        notes = dict(conn.execute("SELECT id, notes_fr FROM fee_schedule").fetchall())
    assert len(notes) == len(FEES) - 1
    assert notes[ids[0]] == "Vérifié"
