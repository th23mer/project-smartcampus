"""Doublures de test de la chaîne d'indexation : extraction, découpage, embedding.

Elles ne servent qu'aux tests : l'application n'en contient aucune et attend un vrai modèle.
Elles respectent les contrats de `app/rag/pipeline.py` :

- `Utf8TextExtractor` lit du texte UTF-8, pages séparées par `\\f`. Il ne lit **pas** un vrai
  PDF/DOCX : les tests déposent du texte sous un type MIME officiel ;
- `ParagraphChunker` fait un passage par paragraphe ; les titres `#` donnent la section ;
- `WordHashEmbedder` hache les mots : deux textes qui partagent des mots sont proches. Cela
  suffit pour vérifier le filtrage et ne mesure **aucune** qualité sémantique.
"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections.abc import Sequence

from app.models import enums
from app.rag.components import RagComponents
from app.rag.pipeline import (
    ChunkDraft,
    ExtractedDocument,
    PageSpan,
    PipelineContractError,
    UnsupportedMimeTypeError,
)

_WORD = re.compile(r"\w+", re.UNICODE)
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n")


def _words(text: str) -> list[str]:
    """Mots en minuscules, sans accents (é → e), pour `WordHashEmbedder`."""
    flat = unicodedata.normalize("NFKD", text.lower())
    flat = "".join(c for c in flat if not unicodedata.combining(c))
    return _WORD.findall(flat)


class Utf8TextExtractor:
    """Fichier texte UTF-8, pages séparées par `\\f`."""

    extractor_version = "test-utf8-extractor-v1"

    def extract(self, data: bytes, mime_type: str) -> ExtractedDocument:
        if mime_type not in enums.DOCUMENT_MIME_TYPE:
            raise UnsupportedMimeTypeError(f"Type de fichier non pris en charge : {mime_type}.")
        try:
            raw = data.decode("utf-8").replace("\r\n", "\n")  # copie de travail Windows
        except UnicodeDecodeError as exc:
            raise PipelineContractError("Fichier illisible : texte UTF-8 attendu.") from exc
        parts = unicodedata.normalize("NFC", raw).split("\f")
        text_parts: list[str] = []
        pages: list[PageSpan] = []
        offset = 0
        for number, part in enumerate(parts, start=1):
            if text_parts:  # les pages sont jointes par un saut de ligne
                text_parts.append("\n")
                offset += 1
            text_parts.append(part)
            pages.append(PageSpan(number=number, char_start=offset, char_end=offset + len(part)))
            offset += len(part)
        return ExtractedDocument(
            text="".join(text_parts),
            mime_type=mime_type,
            pages=tuple(pages) if len(parts) > 1 else (),
        )


class ParagraphChunker:
    """Un passage par paragraphe, section donnée par les titres `#`."""

    chunker_version = "test-paragraph-chunker-v1"

    def chunk(self, doc: ExtractedDocument) -> list[ChunkDraft]:
        chunks: list[ChunkDraft] = []
        headings: list[str] = []
        start = 0
        for match in [*_PARAGRAPH_BREAK.finditer(doc.text), None]:
            end = match.start() if match else len(doc.text)
            block = doc.text[start:end]
            block_start = start
            start = match.end() if match else len(doc.text)
            heading = _HEADING.match(block.strip())
            if heading and "\n" not in block.strip():
                level = len(heading.group(1))
                headings = [*headings[: level - 1], heading.group(2)]
                continue
            content = block.strip()
            if not content:
                continue
            c_start = block_start + block.index(content)
            c_end = c_start + len(content)
            chunks.append(
                ChunkDraft(
                    index=len(chunks),
                    content=content,
                    char_start=c_start,
                    char_end=c_end,
                    token_count=max(1, len(_words(content))),
                    page_start=doc.page_of(c_start),
                    page_end=doc.page_of(c_end - 1),
                    section_path=" > ".join(headings) or None,
                )
            )
        return chunks


class WordHashEmbedder:
    """Sac de mots haché (SHA-256), vecteurs normalisés."""

    model_name = "test-word-hash-embedder"
    model_revision = "v1"
    max_input_tokens = 512

    def __init__(self, dimension: int = 64) -> None:
        self.dimension = dimension

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        for word in _words(text):
            digest = hashlib.sha256(word.encode()).digest()
            vector[int.from_bytes(digest[:4], "big") % self.dimension] += 1.0
        norm = math.sqrt(sum(x * x for x in vector))
        if norm == 0:  # texte sans aucun mot : vecteur unitaire arbitraire
            vector[0] = norm = 1.0
        return [x / norm for x in vector]

    def embed(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]]:
        return [self._vector(t) for t in texts]


def double_components(dimension: int = 64) -> RagComponents:
    """Les trois doublures, sous la forme attendue par le worker."""
    return RagComponents(
        extractor=Utf8TextExtractor(),
        chunker=ParagraphChunker(),
        embedder=WordHashEmbedder(dimension=dimension),
    )
