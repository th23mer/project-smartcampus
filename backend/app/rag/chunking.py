"""Découpage déterministe de SA-45, sans dépendance à un modèle particulier."""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from app.rag.extraction import ExtractionResult
from app.rag.pipeline import ChunkDraft, ExtractedDocument, PipelineContractError, check_chunks

_BOUNDARIES = (re.compile(r"\n+"), re.compile(r"(?<=[.!?؟。])\s+"), re.compile(r"\s+"))


@dataclass(frozen=True)
class _Span:
    start: int
    end: int
    section: tuple[str, ...] = ()
    page: int | None = None


def _blocks(doc: ExtractedDocument) -> Iterator[_Span]:
    if not isinstance(doc, ExtractionResult) or not doc.blocks:
        yield _Span(0, len(doc.text))
        return

    # SA-44 joint les blocs par un seul saut de ligne, y compris les lignes de tableau.
    end = 0
    for index, block in enumerate(doc.blocks):
        start = end + int(index > 0)
        end = start + len(block.text)
        if (index and doc.text[start - 1 : start] != "\n") or doc.text[start:end] != block.text:
            raise PipelineContractError("Les blocs ne correspondent pas au texte extrait.")
        yield _Span(start, end, block.section, block.page)
    if end != len(doc.text):
        raise PipelineContractError("Les blocs ne couvrent pas tout le texte extrait.")


class DocumentChunker:
    """Regroupe les blocs d'une même section, sans chevauchement ni troncature."""

    def __init__(
        self,
        count_tokens: Callable[[str], int],
        max_tokens: int,
        *,
        counter_version: str = "v1",
    ) -> None:
        if max_tokens <= 0:
            raise ValueError("Le budget de jetons doit être positif.")
        self.count_tokens = count_tokens
        self.max_tokens = max_tokens
        self.chunker_version = self.version(max_tokens, counter_version)

    @staticmethod
    def version(max_tokens: int, counter_version: str) -> str:
        return f"chunker-v1-{max_tokens}-{counter_version}"

    def _parts(self, text: str, start: int, end: int, level: int = 0) -> Iterator[tuple[int, int]]:
        """Conserver le bloc entier si possible, puis essayer lignes, phrases et mots."""
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if start == end:
            return
        if self.count_tokens(text[start:end]) <= self.max_tokens:
            yield start, end
            return
        if level < len(_BOUNDARIES):
            for match in _BOUNDARIES[level].finditer(text, start, end):
                yield from self._parts(text, start, match.start(), level + 1)
                start = match.end()
            yield from self._parts(text, start, end, level + 1)
            return

        # Mot sans séparateur : chercher un préfixe vérifié, sans supposer un jeton par caractère.
        while start < end:
            # Borner la recherche localement pour éviter de recompter tout le suffixe.
            low, high = start, min(start + self.max_tokens, end)
            while high <= end and self.count_tokens(text[start:high]) <= self.max_tokens:
                low = high
                high = min(start + 2 * (high - start), end + 1)
            while high - low > 1:
                mid = (low + high) // 2
                if self.count_tokens(text[start:mid]) <= self.max_tokens:
                    low = mid
                else:
                    high = mid
            if low == start:
                raise PipelineContractError("Budget insuffisant pour un caractère du texte.")
            yield start, low
            start = low

    def chunk(self, doc: ExtractedDocument) -> list[ChunkDraft]:
        chunks: list[ChunkDraft] = []
        pending: _Span | None = None
        last_page = None

        def emit(span: _Span, end_page: int | None) -> None:
            content = doc.text[span.start : span.end]
            chunks.append(
                ChunkDraft(
                    index=len(chunks),
                    content=content,
                    token_count=self.count_tokens(content),
                    char_start=span.start,
                    char_end=span.end,
                    page_start=span.page or doc.page_of(span.start),
                    page_end=end_page or doc.page_of(span.end - 1),
                    section_path=" > ".join(span.section) or None,
                )
            )

        for block in _blocks(doc):
            for start, end in self._parts(doc.text, block.start, block.end):
                # Recompter sur le texte exact : les séparateurs aussi peuvent coûter des jetons.
                if pending is not None:
                    if pending.section != block.section or (
                        self.count_tokens(doc.text[pending.start : end]) > self.max_tokens
                    ):
                        emit(pending, last_page)
                    else:
                        pending = _Span(pending.start, end, pending.section, pending.page)
                        last_page = block.page
                        continue
                pending = _Span(start, end, block.section, block.page)
                last_page = block.page
        if pending is not None:
            emit(pending, last_page)

        check_chunks(doc, chunks)
        for chunk in chunks:
            if doc.text[chunk.char_start : chunk.char_end] != chunk.content:
                raise PipelineContractError("Le passage ne correspond pas au texte source.")
            if chunk.token_count > self.max_tokens:
                raise PipelineContractError("Passage trop long pour le budget de jetons.")
        return chunks
