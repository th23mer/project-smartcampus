"""Sélecteur de rôle de développement : ses identités staff agissent vraiment (provisoire).

À supprimer avec le sélecteur et les en-têtes `X-Dev-*` (`context/02-architecture.md`).

Les en-têtes sont construits depuis `scripts/dev_accounts.py`. Le premier test vérifie que
`frontend/src/lib/api/dev-identity.ts` propose exactement ces comptes : un identifiant absent de la
base fait refuser toutes les écritures du catalogue (403 `unknown_staff_account`).
"""

from __future__ import annotations

import re
import runpy
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import FeeSchedule, Institution, Programme

BACKEND_DIR = Path(__file__).resolve().parents[2]
SWITCHER = BACKEND_DIR.parent / "frontend" / "src" / "lib" / "api" / "dev-identity.ts"

ACCOUNTS = runpy.run_path(str(BACKEND_DIR / "scripts" / "dev_accounts.py"))
INSTITUTIONS = {"IIT": str(ACCOUNTS["IIT_ID"]), "ISB": str(ACCOUNTS["ISB_ID"])}

#: Rôle → (identifiant du compte, établissement ou None).
STAFF = {
    role: (str(spec["id"]), INSTITUTIONS.get(spec["institution"]))
    for spec in ACCOUNTS["STAFF"].values()
    for role in spec["roles"]
}
LEADS = {"iit_academic_lead": "LIC-INFO", "isb_academic_lead": "LIC-BECO"}

FEES = "/staff/catalogue/fee-schedules"
official = pytest.mark.usefixtures("official_catalogue")

#: Une ligne staff du sélecteur : ["rôle", "Staff · libellé", "identifiant", "établissement" | null]
_ROW = re.compile(r'\["(\w+)", "Staff · [^"]*", "([0-9a-f-]{36})", (?:"([0-9a-f-]{36})"|null)\]')


def h(role: str) -> dict[str, str]:
    """En-têtes envoyés par le sélecteur pour ce rôle."""
    user, institution = STAFF[role]
    out = {"X-Dev-User-Id": user, "X-Dev-Roles": role}
    if institution:
        out["X-Dev-Institution-Id"] = institution
    return out


def test_selecteur_et_comptes_identiques() -> None:
    if not SWITCHER.exists():
        pytest.skip("frontend/ absent (conteneur backend) : lancer pytest depuis le dépôt")
    source = SWITCHER.read_text(encoding="utf-8")
    rows = _ROW.findall(source)
    # Une ligne écrite autrement échapperait à la comparaison.
    assert len(rows) == source.count('"Staff · ')
    assert {role: (user, inst or None) for role, user, inst in rows} == STAFF
    assert len(rows) == len(ACCOUNTS["STAFF"])


async def programme_id(session: AsyncSession, code: str) -> str:
    return str(await session.scalar(select(Programme.id).where(Programme.code == code)))


async def create_fee(api, session: AsyncSession, role: str, programme: str):
    """Brouillon de frais ; montants propres à ce test, annulés avec sa transaction."""
    body = {
        "programme_id": await programme_id(session, programme),
        "academic_year": "2027-2028",
        "registration_fee": {"amount": "300.000", "currency": "TND"},
        "tuition_fee": {"amount": "6800.000", "currency": "TND"},
        "valid_from": "2027-03-01",
    }
    return await api.post(FEES, json=body, headers=h(role))


async def publish_imported_fee(api, session: AsyncSession, role: str):
    """Publie un brouillon de frais importé (formation IIT)."""
    query = select(FeeSchedule.id).join(Programme, Programme.id == FeeSchedule.programme_id)
    row_id = await session.scalar(query.where(Programme.code == "LIC-INFO").limit(1))
    url = f"{FEES}/{row_id}"
    etag = (await api.get(url, headers=h("platform_admin"))).headers["ETag"]  # l'admin lit tout
    return await api.post(f"{url}/publish", headers=h(role) | {"If-Match": etag})


@official
@pytest.mark.db
@pytest.mark.parametrize("role", STAFF)
async def test_identite_connue_en_base(api, role: str) -> None:
    r = await api.get("/auth/me", headers=h(role))
    assert r.status_code == 200, r.text
    assert (r.json()["id"], r.json()["roles"]) == (STAFF[role][0], [role])


@official
@pytest.mark.db
@pytest.mark.parametrize("role", LEADS)
async def test_responsable_ecrit_dans_son_etablissement_seulement(
    api, db_session: AsyncSession, role: str
) -> None:
    for programme in LEADS.values():
        r = await create_fee(api, db_session, role, programme)
        if programme == LEADS[role]:
            assert r.status_code == 201, r.text
            assert r.json()["created_by"] == STAFF[role][0]
        else:
            assert r.status_code == 403, r.text
            assert r.json()["error"]["details"] == {"reason": "out_of_scope"}


@official
@pytest.mark.db
@pytest.mark.parametrize("role", ["interview_lead", "direction", "platform_admin"])
async def test_autres_roles_ne_redigent_pas_le_catalogue(
    api, db_session: AsyncSession, role: str
) -> None:
    r = await create_fee(api, db_session, role, "LIC-INFO")
    assert (r.status_code, r.json()["error"]["details"]) == (403, None)  # rôle, pas compte inconnu


@official
@pytest.mark.db
@pytest.mark.parametrize(
    ("role", "expected"),
    [
        ("iit_academic_lead", 200),
        ("isb_academic_lead", 404),
        ("interview_lead", 403),
        ("direction", 200),
        ("platform_admin", 403),
    ],
)
async def test_publication(api, db_session: AsyncSession, role: str, expected: int) -> None:
    r = await publish_imported_fee(api, db_session, role)
    assert r.status_code == expected, r.text
    if expected == 200:
        assert r.json()["published_by"] == STAFF[role][0]
    else:
        assert r.json()["error"]["details"] is None  # refus de droit, pas compte inconnu


@official
@pytest.mark.db
@pytest.mark.parametrize("institution", INSTITUTIONS)
async def test_responsable_entretiens_publie_un_creneau(
    api, db_session: AsyncSession, institution: str
) -> None:
    body = {
        "type": "interview",
        "institution_id": str(
            await db_session.scalar(select(Institution.id).where(Institution.code == institution))
        ),
        "starts_at": "2027-06-20T09:00:00+01:00",
        "ends_at": "2027-06-20T09:30:00+01:00",
    }
    r = await api.post("/appointment-slots", json=body, headers=h("interview_lead"))
    assert r.status_code == 201, r.text
    assert r.json()["staff_user_id"] == STAFF["interview_lead"][0]


@official
@pytest.mark.db
async def test_admin_regle_l_agent(api) -> None:
    tools = (await api.get("/admin/agent-tools", headers=h("platform_admin"))).json()["tools"]
    etag = next(t["etag"] for t in tools if t["name"] == "get_fees")
    r = await api.patch(
        "/admin/agent-tools/get_fees",
        json={"is_enabled": False, "reason": "Test"},
        headers=h("platform_admin") | {"If-Match": etag},
    )
    assert r.status_code == 200, r.text
    assert r.json()["updated_by"] == STAFF["platform_admin"][0]
