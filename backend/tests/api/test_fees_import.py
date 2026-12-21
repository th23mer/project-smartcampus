"""Saisie et import des frais : scolarité par mois, droits de la direction, fichier Excel / CSV."""

from __future__ import annotations

import io
from datetime import date
from decimal import Decimal

import pytest
from openpyxl import Workbook, load_workbook

from app.core.errors import AppError
from app.services.catalogue.fees_file import CellError, parse_amount, parse_date, read_file
from tests.api.conftest import World

BASE = "/staff/catalogue/fee-schedules"
HEADER = (
    "code_formation;annee_universitaire;categorie;devise;frais_inscription;"
    "scolarite_annuelle;scolarite_mensuelle;nombre_mois;valide_du"
)
YEAR = "2027-2028"


# --- Lecture des cellules (sans base) ------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("800", "800.000"),
        ("1 234,5", "1234.500"),
        ("1\N{NARROW NO-BREAK SPACE}234,500", "1234.500"),
        ("0,500", "0.500"),
        (667, "667.000"),
        (667.5, "667.500"),
        (1234.5600000000001, "1234.560"),
    ],
)
def test_montant_lu(raw, expected):
    assert parse_amount(raw) == Decimal(expected)


@pytest.mark.parametrize(
    "raw", ["1.234", "1,234", "1,234.50", "-5", -5, "667 DT", "abc", 1.23456, True, float("nan")]
)
def test_montant_ambigu_ou_invalide_refuse(raw):
    with pytest.raises(CellError):
        parse_amount(raw)


def test_date_lue():
    assert parse_date("01/09/2027") == parse_date("2027-09-01") == date(2027, 9, 1)
    with pytest.raises(CellError):
        parse_date("09/2027")


@pytest.mark.parametrize(
    ("content", "issue"),
    [
        (b"", "empty"),
        (b"code_formation;prix\nX;1", "unknown_columns"),
        (b"code_formation;devise\nX;TND", "missing_columns"),
        (HEADER.encode(), "no_rows"),
        (b"PK casse", "unreadable"),
    ],
)
def test_fichier_refuse(content, issue):
    with pytest.raises(AppError) as info:
        read_file(content, "frais.csv")
    assert info.value.details[0]["issue"] == issue


def test_formule_sans_resultat_signalee():
    book = Workbook()
    book.active.append(HEADER.split(";"))
    book.active.append(["X", YEAR, "tunisien", "TND", 800, "=1000*2", None, None, None])
    out = io.BytesIO()
    book.save(out)
    [row] = read_file(out.getvalue(), "frais.xlsx")
    assert [c for c, _ in row.errors] == ["scolarite_annuelle"]


# --- Outils ---------------------------------------------------------------------------------------


def line(w: World, **kw) -> str:
    values = {
        "code": w.programme_code,
        "year": YEAR,
        "cat": "tunisien",
        "cur": "TND",
        "reg": "800",
        "annual": "6500",
        "monthly": "",
        "months": "",
        "from": "01/09/2026",
    } | kw
    return ";".join(values.values())


def csv_file(*lines: str, header: str = HEADER) -> bytes:
    return "\n".join([header, *lines]).encode()


async def send(api, headers, content: bytes, fingerprint: str | None = None):
    return await api.post(
        f"{BASE}/import",
        files={"file": ("frais.csv", content)},
        params={"fingerprint": fingerprint} if fingerprint else {},
        headers=headers,
    )


async def run_import(api, headers, content: bytes) -> dict:
    """Aperçu puis application."""
    r = await send(api, headers, content)
    assert r.status_code == 200, r.text
    assert r.json()["applied"] is False
    r = await send(api, headers, content, r.json()["fingerprint"])
    assert r.status_code == 200, r.text
    return r.json()


async def grids(api, w: World, status: str | None = None) -> list[dict]:
    params = {"programme_id": str(w.programme)} | ({"publication_status": status} if status else {})
    r = await api.get(BASE, params=params, headers=w.h_lead_a())
    assert r.status_code == 200, r.text
    return r.json()["items"]


# --- Scolarité par mois --------------------------------------------------------------------------


@pytest.mark.db
async def test_scolarite_par_mois_calculee_et_rendue_par_l_agent(api, world: World, db_session):
    from app.tools.catalogue_tools import GetFeesInput, get_fees

    w = world
    body = {
        "programme_id": str(w.programme),
        "academic_year": YEAR,
        "registration_fee": {"amount": "800", "currency": "TND"},
        "tuition_per_month": {"amount": "667.500", "months": 9},
        "valid_from": "2026-06-01",
    }
    r = await api.post(BASE, json=body, headers=w.h_lead_a())
    assert r.status_code == 201, r.text
    grid = r.json()
    assert grid["tuition_fee"]["amount"] == "6007.500"
    assert grid["annual_total"]["amount"] == "6807.500"
    assert (grid["tuition_per_month"]["amount"], grid["tuition_months"]) == ("667.500", 9)

    r = await api.post(
        f"{BASE}/{grid['id']}/publish", headers=w.h_lead_a() | {"If-Match": grid["etag"]}
    )
    assert r.status_code == 200, r.text
    result = await get_fees(
        db_session,
        GetFeesInput(programme_code=w.programme_code, academic_year=YEAR, as_of=date(2026, 12, 21)),
    )
    [fee] = result.data.fee_schedules
    assert (fee.tuition_fee.amount, fee.annual_total.amount) == ("6007.500", "6807.500")
    assert (fee.tuition_per_month.amount, fee.tuition_months) == ("667.500", 9)


@pytest.mark.db
async def test_passer_de_mensuel_a_annuel_efface_la_saisie_mensuelle(api, world: World):
    w = world
    money = {"amount": "800", "currency": "TND"}
    body = {
        "programme_id": str(w.programme),
        "academic_year": YEAR,
        "registration_fee": money,
        "tuition_per_month": {"amount": "667", "months": 9},
    }
    # Ni les deux, ni aucun des deux.
    r = await api.post(BASE, json=body | {"tuition_fee": money}, headers=w.h_lead_a())
    assert r.status_code == 422
    neither = {k: v for k, v in body.items() if k != "tuition_per_month"}
    assert (await api.post(BASE, json=neither, headers=w.h_lead_a())).status_code == 422

    r = await api.post(BASE, json=body, headers=w.h_lead_a())
    url, etag = f"{BASE}/{r.json()['id']}", r.json()["etag"]
    r = await api.patch(
        url,
        json={"tuition_fee": {"amount": "7000", "currency": "TND"}},
        headers=w.h_lead_a() | {"If-Match": etag},
    )
    assert r.status_code == 200, r.text
    assert r.json()["tuition_fee"]["amount"] == "7000.000"
    assert r.json()["tuition_per_month"] is None and r.json()["tuition_months"] is None

    # Changer la devise d'un seul montant convertirait les autres en silence : refusé.
    r = await api.patch(
        url,
        json={"tuition_fee": {"amount": "2000", "currency": "EUR"}},
        headers=w.h_lead_a() | {"If-Match": r.json()["etag"]},
    )
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["field"] == "registration_fee"


# --- Import --------------------------------------------------------------------------------------


@pytest.mark.db
async def test_apercu_n_ecrit_rien_puis_import_en_brouillon(api, world: World):
    w = world
    content = csv_file(
        line(w), line(w, cat="étranger", cur="EUR", annual="", monthly="189", months="9")
    )
    r = await send(api, w.h_lead_a(), content)
    assert r.status_code == 200, r.text
    report = r.json()
    assert (report["created"], report["invalid"]) == (2, 0)
    assert report["rows"][1]["tuition_fee"] == {"amount": "1701.000", "currency": "EUR"}
    assert await grids(api, w) == []

    r = await send(api, w.h_lead_a(), content, report["fingerprint"])
    assert r.status_code == 200, r.text
    assert r.json()["applied"] is True
    found = await grids(api, w)
    assert {g["publication_status"] for g in found} == {"draft"}
    assert {g["currency"] for g in found} == {"TND", "EUR"}

    # Le même fichier ne crée pas de doublon.
    again = await run_import(api, w.h_lead_a(), content)
    assert (again["created"], again["updated"], again["unchanged"]) == (0, 0, 2)
    assert len(await grids(api, w)) == 2

    # Un montant changé met à jour le brouillon existant.
    changed = await run_import(api, w.h_lead_a(), csv_file(line(w, annual="6800")))
    assert changed["rows"][0]["changes"] == ["annual_tuition_fee"]
    assert len(await grids(api, w)) == 2


@pytest.mark.db
async def test_une_ligne_en_erreur_bloque_tout_le_fichier(api, world: World):
    w = world
    content = csv_file(
        line(w),
        line(w, code="INCONNU"),
        line(w, cat="étranger", annual="6500", monthly="600", months="9"),
        line(w, year="2028-2029", reg="1,234"),
        line(w, year="2029-2030", monthly="600", annual=""),
        line(w),
    )
    r = await send(api, w.h_lead_a(), content)
    assert r.status_code == 200, r.text
    rows = r.json()["rows"]
    columns = [[e["column"] for e in row["errors"]] for row in rows]
    assert columns == [
        [None],  # même grille que la ligne 7
        ["code_formation"],
        ["scolarite_annuelle"],
        ["frais_inscription"],
        ["nombre_mois"],
        [None],
    ]
    assert rows[0]["line"] == 2
    r = await send(api, w.h_lead_a(), content, r.json()["fingerprint"])
    assert r.status_code == 422
    assert await grids(api, w) == []


@pytest.mark.db
async def test_grille_publiee_jamais_modifiee_par_l_import(api, world: World):
    w = world
    row = await w.fee(YEAR, "published", valid_from="2026-06-01")
    await w.commit()
    report = await run_import(api, w.h_lead_a(), csv_file(line(w, annual="7000")))
    assert report["created"] == 1
    assert len(report["rows"][0]["warnings"]) == 2  # déjà publiée, plans non repris
    [published] = await grids(api, w, "published")
    assert published["id"] == str(row.id)
    assert published["tuition_fee"]["amount"] == "6500.000"

    # Publier le brouillon demande de confirmer le remplacement.
    [draft] = await grids(api, w, "draft")
    url, h = f"{BASE}/{draft['id']}/publish", w.h_lead_a() | {"If-Match": draft["etag"]}
    assert (await api.post(url, headers=h)).status_code == 409
    r = await api.post(url, json={"replace_current": True}, headers=h)
    assert r.status_code == 200, r.text
    r = await api.get(
        f"/catalogue/programmes/{w.programme}/fees",
        params={"academic_year": YEAR, "date": "2026-12-21"},
    )
    assert [f["tuition_fee"]["amount"] for f in r.json()["fee_schedules"]] == ["7000.000"]


@pytest.mark.db
async def test_apercu_perime_refuse(api, world: World):
    w = world
    await w.fee(YEAR, "draft", plans=False, valid_from="2026-09-01")
    await w.commit()
    content = csv_file(line(w, annual="7000"))
    report = (await send(api, w.h_lead_a(), content)).json()
    [draft] = await grids(api, w)
    r = await api.patch(
        f"{BASE}/{draft['id']}",
        json={"notes_fr": "Modifiée entre-temps"},
        headers=w.h_lead_a() | {"If-Match": draft["etag"]},
    )
    assert r.status_code == 200
    r = await send(api, w.h_lead_a(), content, report["fingerprint"])
    assert r.status_code == 409
    assert r.json()["error"]["details"]["reason"] == "preview_outdated"
    [draft] = await grids(api, w)
    assert draft["tuition_fee"]["amount"] == "6500.000"


@pytest.mark.db
async def test_colonne_absente_ne_change_rien_et_cellule_vide_efface(api, world: World):
    w = world
    grid = await w.fee(YEAR, "draft", plans=False, valid_from="2026-09-01")
    grid.notes_fr = "Note à garder"
    await w.commit()
    await run_import(api, w.h_lead_a(), csv_file(line(w, annual="7000")))
    [draft] = await grids(api, w)
    assert draft["notes_fr"] == "Note à garder"
    await run_import(
        api, w.h_lead_a(), csv_file(line(w, annual="7000") + ";", header=f"{HEADER};notes")
    )
    [draft] = await grids(api, w)
    assert draft["notes_fr"] is None


@pytest.mark.db
async def test_droits_de_l_import(api, world: World):
    w = world
    content = csv_file(line(w))
    for h in (w.h_admin(), w.h_candidate()):
        assert (await send(api, h, content)).status_code == 403
        assert (await api.get(f"{BASE}/import-template", headers=h)).status_code == 403
    r = await send(api, w.h_isb(), content)
    assert [e["column"] for e in r.json()["rows"][0]["errors"]] == ["code_formation"]
    # La direction importe pour tous les établissements, et reste l'auteur tracé.
    await run_import(api, w.h_direction(), content)
    [draft] = await grids(api, w)
    assert draft["created_by"] == str(w.direction)


@pytest.mark.db
async def test_modele_rempli_reimporte_sans_changement(api, world: World):
    w = world
    await w.fee(YEAR, "draft", plans=False)
    await w.fee("2026-2027", "published")
    await w.commit()
    r = await api.get(
        f"{BASE}/import-template", params={"with_current": True}, headers=w.h_lead_a()
    )
    assert r.status_code == 200
    book = load_workbook(io.BytesIO(r.content))
    assert book.sheetnames == ["Frais", "Formations", "Aide"]
    assert w.programme_code in {row[1].value for row in book["Formations"].iter_rows(min_row=2)}
    r = await send(api, w.h_lead_a(), r.content)
    assert r.status_code == 200, r.text
    assert (r.json()["unchanged"], r.json()["invalid"]) == (2, 0)


@pytest.mark.db
async def test_fichier_trop_grand(api, world: World):
    r = await send(api, world.h_lead_a(), b"x" * (1024 * 1024 + 70 * 1024))
    assert r.status_code == 413
