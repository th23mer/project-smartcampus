"""Lecture d'un fichier de frais (Excel ou CSV) et modèle à télécharger.

Aucun accès à la base ici : le fichier devient une liste de lignes (`FileRow`) dont chaque cellule
est convertie par une règle fixe. Une valeur ambiguë est **refusée** avec un message, jamais
devinée : « 1.234 » peut vouloir dire 1234 ou 1,234. `fees_import.py` compare ensuite les lignes
à la base.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from app.core.errors import AppError, ErrorCode

MAX_FILE_BYTES = 1024 * 1024
MAX_ROWS = 500
#: Taille décompressée maximale d'un classeur (un .xlsx est une archive ZIP).
MAX_UNZIPPED_BYTES = 20 * 1024 * 1024
SHEET = "Frais"

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class CellError(ValueError):
    """Valeur refusée ; le message est montré tel quel au responsable."""


# --- Conversion des cellules ---------------------------------------------------------------------


def _text(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # Excel rend « 2 » sous la forme 2.0
    return str(value).strip()


def parse_amount(value: Any) -> Decimal:
    """Montant ≥ 0, au plus 3 décimales. Virgule ou point pour les décimales, espaces entre les
    milliers. « 1.234 » et « 1,234 » sont ambigus : refusés."""
    if isinstance(value, bool | date):
        raise CellError("montant attendu")
    if isinstance(value, int | float):
        amount = Decimal(repr(round(value, 6)))
    else:
        raw = re.sub(r"\s", "", str(value))
        if not re.fullmatch(r"\d+(?:[.,]\d+)?", raw):
            raise CellError(f"montant illisible : « {value} » (écrire par exemple 1234,500)")
        if re.fullmatch(r"[1-9]\d{0,2}[.,]\d{3}", raw):
            whole, decimals = re.split(r"[.,]", raw)
            raise CellError(
                f"montant ambigu : « {value} » (écrire {whole}{decimals} pour les milliers, "
                f"ou {whole},{decimals}0 pour les décimales)"
            )
        try:
            amount = Decimal(raw.replace(",", "."))
        except InvalidOperation as exc:  # pragma: no cover (le motif l'exclut)
            raise CellError(f"montant illisible : « {value} »") from exc
    if not amount.is_finite() or amount < 0:
        raise CellError("montant négatif")
    if amount != amount.quantize(Decimal("0.001")):
        raise CellError("au plus 3 décimales")
    return amount.quantize(Decimal("0.001"))


def parse_int(value: Any) -> int:
    text = _text(value)
    if isinstance(value, bool) or not re.fullmatch(r"\d{1,2}", text):
        raise CellError(f"nombre entier attendu, reçu « {value} »")
    return int(text)


def parse_date(value: Any) -> date:
    """Date Excel, AAAA-MM-JJ ou JJ/MM/AAAA."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _text(value)
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise CellError(f"date illisible : « {value} » (JJ/MM/AAAA)")


def fold(value: str) -> str:
    """Minuscules sans accents, espaces et tirets en « _ » (en-têtes, catégories)."""
    text = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[\s\-]+", "_", text.strip().lower())


CATEGORIES = {
    "tunisien": "tunisian",
    "tunisienne": "tunisian",
    "tunisian": "tunisian",
    "etranger": "foreign",
    "etrangere": "foreign",
    "international": "foreign",
    "foreign": "foreign",
}
CATEGORY_LABELS = {"tunisian": "tunisien", "foreign": "étranger"}


def parse_category(value: Any) -> str:
    try:
        return CATEGORIES[fold(_text(value))]
    except KeyError:
        raise CellError(f"« tunisien » ou « étranger » attendu, reçu « {value} »") from None


def parse_currency(value: Any) -> str:
    code = _text(value).upper()
    code = {"DT": "TND", "€": "EUR"}.get(code, code)
    if not re.fullmatch(r"[A-Z]{3}", code):
        raise CellError(f"devise illisible : « {value} » (TND ou EUR)")
    return code


def parse_year(value: Any) -> str:
    text = _text(value).replace("/", "-")
    match = re.fullmatch(r"(\d{4})-(\d{4})", text)
    if not match or int(match[2]) != int(match[1]) + 1:
        raise CellError(f"année attendue au format 2026-2027, reçu « {value} »")
    return text


def parse_code(value: Any) -> str:
    return _text(value).upper()


# --- Colonnes ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Column:
    """Colonne du fichier : en-tête, conversion, aide affichée dans le modèle."""

    name: str
    parse: Callable[[Any], Any]
    help: str
    required: bool = False
    width: int = 18


COLUMNS: tuple[Column, ...] = (
    Column("code_formation", parse_code, "Code exact de la feuille Formations.", required=True),
    Column("code_specialite", parse_code, "Vide : toutes les spécialités."),
    Column("annee_universitaire", parse_year, "Exemple : 2026-2027.", required=True, width=20),
    Column("annee_etude", parse_int, "1, 2, 3… Vide : toutes les années."),
    Column("categorie", parse_category, "tunisien ou étranger.", required=True),
    Column("devise", parse_currency, "TND ou EUR, la même pour toute la ligne.", required=True),
    Column("frais_inscription", parse_amount, "Droit d'inscription, par an.", required=True),
    Column(
        "scolarite_annuelle",
        parse_amount,
        "Total pour l'année. À remplir si la scolarité n'est pas donnée par mois.",
    ),
    Column(
        "scolarite_mensuelle",
        parse_amount,
        "Montant d'un mois, avec nombre_mois. Le total annuel est calculé.",
        width=20,
    ),
    Column("nombre_mois", parse_int, "Nombre de mois payés, de 1 à 12."),
    Column("autres_frais", parse_amount, "Autres frais annuels. Vide : aucun."),
    Column("libelle_autres_frais", _text, "Obligatoire si autres_frais est rempli.", width=26),
    Column(
        "valide_du",
        parse_date,
        "Date à partir de laquelle ce tarif peut être donné aux candidats. "
        "Obligatoire pour publier.",
    ),
    Column("valide_au", parse_date, "Fin de validité, ce jour exclu. Vide : sans fin."),
    Column("notes", _text, "Texte visible par les candidats.", width=40),
)
BY_NAME = {c.name: c for c in COLUMNS}


@dataclass
class FileRow:
    """Ligne du fichier. `values` : colonnes présentes, `None` si la cellule est vide."""

    line: int
    values: dict[str, Any] = field(default_factory=dict)
    errors: list[tuple[str | None, str]] = field(default_factory=list)


# --- Lecture -------------------------------------------------------------------------------------


def _refused(issue: str, message: str) -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        message=message,
        details=[{"field": "file", "issue": issue, "location": "body"}],
    )


#: Formule sans résultat enregistré : à signaler, sinon la cellule passerait pour vide.
_NO_VALUE = object()


def _xlsx_rows(data: bytes) -> Iterable[Sequence[Any]]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(i.file_size for i in archive.infolist()) > MAX_UNZIPPED_BYTES:
                raise _refused("too_large", "Classeur trop volumineux une fois décompressé.")
        values = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        formulas = load_workbook(io.BytesIO(data), read_only=True)
        name = SHEET if SHEET in values.sheetnames else values.sheetnames[0]
        limit = {"max_row": MAX_ROWS + 2, "max_col": 50, "values_only": True}
        pairs = zip(values[name].iter_rows(**limit), formulas[name].iter_rows(**limit), strict=True)
        return [
            tuple(
                _NO_VALUE if v is None and f is not None else v
                for v, f in zip(row, source, strict=True)
            )
            for row, source in pairs
        ]
    except AppError:
        raise
    except Exception as exc:  # openpyxl lève des erreurs variées sur un classeur abîmé
        raise _refused("unreadable", "Classeur Excel illisible ou abîmé.") from exc


def _csv_rows(data: bytes) -> Iterable[Sequence[Any]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")  # CSV enregistré par Excel sous Windows
    if "\x00" in text:
        raise _refused("unreadable", "Fichier CSV illisible.")
    header = text.lstrip().split("\n", 1)[0]
    delimiter = max(";,\t", key=header.count)
    try:
        return list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True))
    except csv.Error as exc:
        raise _refused("unreadable", f"Fichier CSV illisible : {exc}.") from exc


def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def read_file(data: bytes, filename: str | None) -> list[FileRow]:
    """Lignes du fichier. Le format vient du contenu (.xlsx = archive ZIP), pas du nom.

    Une colonne absente du fichier est absente de `values` : elle ne changera rien.
    """
    if not data:
        raise _refused("empty", "Le fichier est vide.")
    if data.startswith(b"PK"):
        rows = _xlsx_rows(data)
    elif data.startswith(b"\xd0\xcf\x11\xe0") or data.startswith(b"%PDF"):
        raise AppError(
            ErrorCode.UNSUPPORTED_MEDIA_TYPE,
            message="Format non pris en charge : enregistrer en .xlsx ou en .csv.",
            details={"accepted": [".xlsx", ".csv"]},
        )
    else:
        rows = _csv_rows(data)

    numbered = [(n, row) for n, row in enumerate(rows, start=1) if not all(map(_is_empty, row))]
    if not numbered:
        raise _refused("empty", "Le fichier est vide.")
    header = [None if _is_empty(h) else fold(_text(h)) for h in numbered[0][1]]
    named = [h for h in header if h]
    unknown = [h for h in named if h not in BY_NAME]
    if unknown:
        raise _refused("unknown_columns", f"Colonnes inconnues : {', '.join(unknown)}.")
    twice = sorted({h for h in named if named.count(h) > 1})
    if twice:
        raise _refused("duplicate_columns", f"Colonnes en double : {', '.join(twice)}.")
    missing = [c.name for c in COLUMNS if c.required and c.name not in named]
    if missing:
        raise _refused("missing_columns", f"Colonnes manquantes : {', '.join(missing)}.")
    if len(numbered) == 1:
        raise _refused("no_rows", "Le fichier ne contient aucune ligne de frais.")
    if len(numbered) - 1 > MAX_ROWS:
        raise _refused("too_many_rows", f"Au plus {MAX_ROWS} lignes par fichier.")
    return [_read_row(line, header, cells) for line, cells in numbered[1:]]


def _read_row(line: int, header: Sequence[str | None], cells: Sequence[Any]) -> FileRow:
    row = FileRow(line)
    if any(not _is_empty(c) for c in cells[len(header) :]):
        row.errors.append((None, "plus de cellules que de colonnes"))
    for i, name in enumerate(header):
        value = cells[i] if i < len(cells) else None
        if name is None:
            if not _is_empty(value):
                row.errors.append((None, f"valeur sous une colonne sans titre : « {value} »"))
            continue
        column = BY_NAME[name]
        if value is _NO_VALUE:
            row.errors.append((name, "formule sans résultat : ouvrir et enregistrer dans Excel"))
        elif _is_empty(value):
            row.values[name] = None
            if column.required:
                row.errors.append((name, "obligatoire"))
        else:
            try:
                row.values[name] = column.parse(value)
            except CellError as exc:
                row.errors.append((name, str(exc)))
    return row


# --- Modèle à télécharger ----------------------------------------------------------------------


def build_template(
    programmes: Sequence[tuple[str, str, str, str]], rows: Sequence[dict[str, Any]]
) -> bytes:
    """Classeur : feuille `Frais` à remplir (avec les grilles `rows`), `Formations` et `Aide`.

    `programmes` : (établissement, code formation, code spécialité, nom).
    """
    book = Workbook()
    sheet = book.active
    sheet.title = SHEET
    sheet.append([c.name for c in COLUMNS])
    for values in rows:
        sheet.append([values.get(c.name) for c in COLUMNS])
    choices = DataValidation(type="list", formula1='"tunisien,étranger"', allow_blank=True)
    sheet.add_data_validation(choices)
    for i, column in enumerate(COLUMNS, start=1):
        letter = get_column_letter(i)
        sheet.column_dimensions[letter].width = column.width
        if column.name == "categorie":
            choices.add(f"{letter}2:{letter}{MAX_ROWS + 1}")
    sheet.freeze_panes = "A2"

    codes = book.create_sheet("Formations")
    codes.append(["etablissement", "code_formation", "code_specialite", "nom"])
    for programme in programmes:
        codes.append(list(programme))
    aide = book.create_sheet("Aide")
    aide.append(["colonne", "obligatoire", "explication"])
    for column in COLUMNS:
        aide.append([column.name, "oui" if column.required else "", column.help])
    aide.append([])
    aide.append(["", "", "L'import crée ou modifie des brouillons ; rien n'est publié."])
    aide.append(["", "", "Une colonne supprimée du fichier ne change rien aux grilles."])
    aide.append(["", "", "Une cellule vide efface la valeur du brouillon."])
    for other, widths in ((codes, (16, 18, 18, 60)), (aide, (24, 12, 90))):
        for i, width in enumerate(widths, start=1):
            other.column_dimensions[get_column_letter(i)].width = width
    for ws in book.worksheets:
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for cells in ws.iter_rows(min_row=2):
            for cell in cells:
                if isinstance(cell.value, str):
                    cell.data_type = "s"  # un texte qui commence par « = » n'est pas une formule
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
