"""Texte d'un PDF, page par page (SA-70). Pas d'OCR : un scan est signalé clairement."""

from __future__ import annotations

import io

from pypdf import PdfReader

#: Code stable → message montré au candidat (la saisie manuelle reste toujours possible).
PDF_ERRORS: dict[str, str] = {
    "pdf_unreadable": "Ce PDF est illisible ou protégé. Saisissez vos matières à la main.",
    "pdf_too_long": "Ce PDF a trop de pages pour être lu. Saisissez vos matières à la main.",
    "pdf_without_text": (
        "Ce PDF est une image scannée sans texte lisible. Saisissez vos matières à la main ou "
        "déposez un PDF contenant du texte."
    ),
}


class PdfTextError(Exception):
    """Aucun texte exploitable ; `code` est une clé de `PDF_ERRORS`."""

    def __init__(self, code: str) -> None:
        super().__init__(PDF_ERRORS[code])
        self.code = code


def pdf_pages(data: bytes, max_pages: int) -> tuple[list[str], list[int]]:
    """Texte des pages lisibles et numéros (dès 1) des pages sans texte, souvent scannées.

    `PdfTextError` s'il n'y a rien à lire.
    """
    try:
        reader = PdfReader(io.BytesIO(data))
        if len(reader.pages) > max_pages:
            raise PdfTextError("pdf_too_long")
        pages = [page.extract_text() for page in reader.pages]
    except PdfTextError:
        raise
    except Exception as exc:  # fichier fourni par un tiers : pypdf lève des erreurs très variées
        raise PdfTextError("pdf_unreadable") from exc
    unread = [n for n, text in enumerate(pages, 1) if not any(c.isalnum() for c in text)]
    readable = [text for n, text in enumerate(pages, 1) if n not in unread]
    if not readable:
        raise PdfTextError("pdf_without_text")
    return readable, unread


def segments(page: str, max_chars: int) -> list[str]:
    """Découpe une page trop longue entre deux lignes (jamais au milieu d'une ligne)."""
    parts: list[str] = []
    current = ""
    for line in page.splitlines(keepends=True):
        if current and len(current) + len(line) > max_chars:
            parts.append(current)
            current = ""
        current += line
    if current.strip():
        parts.append(current)
    return parts
