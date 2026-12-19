"""SA-44 : extraction en mémoire des documents officiels, sans OCR."""

import re
import unicodedata
from dataclasses import dataclass
from io import BytesIO
from typing import Literal

from docx import Document
from docx.table import Table
from pypdf import PdfReader

from app.rag.pipeline import (
    ExtractedDocument,
    PageSpan,
    PipelineContractError,
    UnsupportedMimeTypeError,
)

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@dataclass(frozen=True)
class TextBlock:
    text: str
    page: int | None = None
    section: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExtractionResult(ExtractedDocument):
    blocks: tuple[TextBlock, ...] = ()
    status: Literal["success", "partial", "failed"] = "success"
    warnings: tuple[str, ...] = ()
    error: str | None = None


def _clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    return unicodedata.normalize("NFC", re.sub(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", "", text)).strip()


def _pdf(data: bytes) -> tuple[list[TextBlock], list[PageSpan], list[str]]:
    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted:
        raise PipelineContractError("PDF chiffré.")
    blocks, pages, warnings = [], [], []
    offset = 0
    for number in range(1, len(reader.pages) + 1):
        start = offset
        try:
            page = reader.pages[number - 1]
            text = _clean(page.extract_text())
            if text:
                # Le séparateur appartient à la page suivante, même après une page vide.
                offset += len(text) + int(bool(blocks))
                blocks.append(TextBlock(text, page=number))
            else:
                # Examiner les opérations réellement dessinées, pas les ressources
                # potentiellement partagées avec une page blanche.
                contents = page.get_contents()
                if contents is not None and any(
                    op in (b"Do", b"INLINE IMAGE", b"Tj", b"TJ", b"'", b'"')
                    for _, op in contents.operations
                ):
                    warnings.append(f"Page {number} : contenu sans texte exploitable.")
        except Exception:
            # Les erreurs des flux PDF peuvent être locales à une seule page.
            warnings.append(f"Page {number} illisible.")
        pages.append(PageSpan(number, start, offset))
    return blocks, pages, warnings


def _rows(table: Table) -> list[str]:
    rows = [[_clean(cell.text) for cell in row.cells] for row in table.rows]
    if not rows:
        return []
    header = rows[0]
    # Seul le marquage explicite Word justifie de répéter les libellés.
    marked = table.rows[0]._tr.xpath(
        "./w:trPr/w:tblHeader[not(@w:val) or @w:val='1' or @w:val='true' or @w:val='on']"
    )
    if (
        marked
        and any(any(row) for row in rows[1:])
        and not table._tbl.xpath("./w:tr[position() > 1]/w:trPr/w:tblHeader")
        and all(header)
        and len(set(header)) == len(header)
        and all(len(row) == len(table.columns) for row in rows)
        and not table._tbl.xpath(".//w:gridSpan | .//w:vMerge")
    ):
        return [
            " | ".join(f"{key}: {value}" for key, value in zip(header, row, strict=True))
            for row in rows[1:]
            if any(row)
        ]
    return [" | ".join(row) for row in rows if any(row)]


def _docx(data: bytes) -> list[TextBlock]:
    document = Document(BytesIO(data))
    headings: dict[int, str] = {}
    blocks = []
    for item in document.iter_inner_content():
        if isinstance(item, Table):
            lines = _rows(item)
        else:
            text = _clean(item.text)
            if not text:
                continue
            match = re.fullmatch(r"(?:Heading|Titre) ([1-9])", item.style.name, re.I)
            if match:
                level = int(match[1])
                headings = {k: v for k, v in headings.items() if k < level}
                headings[level] = text
            lines = [text]
        blocks.extend(TextBlock(line, section=tuple(headings.values())) for line in lines)
    return blocks


def extract_document(data: bytes, mime_type: str) -> ExtractionResult:
    """Retourne un diagnostic exploitable même en cas d'échec."""
    pages, warnings = [], []
    try:
        if mime_type == PDF:
            blocks, pages, warnings = _pdf(data)
        elif mime_type == DOCX:
            blocks = _docx(data)
        else:
            raise UnsupportedMimeTypeError("Type MIME non pris en charge.")
        if not blocks:
            raise PipelineContractError("Aucun texte exploitable.")
    except PipelineContractError as exc:
        error = str(exc)
    except Exception:
        # Les lecteurs de conteneurs, flux et XML ne partagent pas de classe d'erreur.
        error = "Fichier illisible ou corrompu."
    else:
        status = "partial" if warnings else "success"
        return ExtractionResult(
            text="\n".join(block.text for block in blocks),
            mime_type=mime_type,
            blocks=tuple(blocks),
            pages=tuple(pages),
            status=status,
            warnings=tuple(warnings),
            metadata={"status": status, "warnings": warnings, "ocr": False},
        )
    return ExtractionResult(
        text="", mime_type=mime_type, status="failed", error=error, warnings=tuple(warnings)
    )


class DocumentExtractor:
    """Adaptateur TextExtractor : un échec définitif interrompt la chaîne SA-43."""

    extractor_version = "pdf-docx-v1"

    def extract(self, data: bytes, mime_type: str) -> ExtractionResult:
        result = extract_document(data, mime_type)
        if result.error:
            if mime_type not in (PDF, DOCX):
                raise UnsupportedMimeTypeError(result.error)
            raise PipelineContractError(result.error)
        return result
