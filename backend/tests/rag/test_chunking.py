"""Contrats de découpage sur des documents synthétiques SA-44 et du texte brut."""

from io import BytesIO

import pytest
from docx import Document
from docx.oxml import OxmlElement

from app.rag.chunking import DocumentChunker
from app.rag.extraction import DOCX, PDF, DocumentExtractor, ExtractionResult, TextBlock
from app.rag.pipeline import Chunker, ExtractedDocument, PipelineContractError, check_chunks
from tests.rag.test_extraction import _pdf


def _checked(doc, chunker):
    assert isinstance(chunker, Chunker)
    chunks = chunker.chunk(doc)
    check_chunks(doc, chunks)
    assert chunks == chunker.chunk(doc)
    previous = 0
    for index, chunk in enumerate(chunks):
        assert chunk.index == index
        assert previous <= chunk.char_start
        assert not doc.text[previous : chunk.char_start].strip()
        assert doc.text[chunk.char_start : chunk.char_end] == chunk.content
        assert 0 < chunk.token_count == chunker.count_tokens(chunk.content) <= chunker.max_tokens
        previous = chunk.char_end
    assert not doc.text[previous:].strip()
    return chunks


def test_repeated_blocks_include_separator_in_budget():
    doc = ExtractionResult(text="abc\nabc\nabc", mime_type=DOCX, blocks=(TextBlock("abc"),) * 3)
    chunks = _checked(doc, DocumentChunker(len, 7))
    assert [(c.char_start, c.char_end) for c in chunks] == [(0, 7), (8, 11)]
    assert len(_checked(doc, DocumentChunker(len, 6))) == 3


def test_word_sections_and_table_row():
    word = Document()
    word.add_heading("Guide", level=1)
    word.add_heading("Tarifs", level=2)
    word.add_paragraph("Avant")
    table = word.add_table(rows=2, cols=2)
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    for cell, value in zip(table.rows[0].cells, ("Cycle", "Frais"), strict=True):
        cell.text = value
    table.cell(1, 0).text = "A"
    table.cell(1, 1).text = "100"
    word.add_heading("Annexe", level=1)
    output = BytesIO()
    word.save(output)
    doc = DocumentExtractor().extract(output.getvalue(), DOCX)
    chunks = _checked(doc, DocumentChunker(len, 21))
    assert [(c.content, c.section_path) for c in chunks] == [
        ("Guide", "Guide"),
        ("Tarifs\nAvant", "Guide > Tarifs"),
        ("Cycle: A | Frais: 100", "Guide > Tarifs"),
        ("Annexe", "Annexe"),
    ]
    assert (chunks[2].char_start, chunks[2].char_end) == (19, 40)


def test_pdf_preserves_page_numbers_and_ranges():
    doc = DocumentExtractor().extract(_pdf("Alpha", "", "Beta"), PDF)
    separate = _checked(doc, DocumentChunker(len, 5))
    assert [(c.page_start, c.page_end) for c in separate] == [(1, 1), (3, 3)]
    [merged] = _checked(doc, DocumentChunker(len, 10))
    assert (merged.page_start, merged.page_end) == (1, 3)


def test_long_block_sentences_then_words():
    text = "Un deux. Trois quatre cinq. Six sept huit neuf."
    doc = ExtractionResult(text=text, mime_type=DOCX, blocks=(TextBlock(text, section=("A",)),))
    chunks = _checked(doc, DocumentChunker(lambda s: len(s.split()), 3))
    assert [c.content for c in chunks] == [
        "Un deux.",
        "Trois quatre cinq.",
        "Six sept huit",
        "neuf.",
    ]
    assert all(c.section_path == "A" for c in chunks)


def test_plain_text_without_blocks_and_long_word():
    doc = ExtractedDocument(text="  abcdefghij\nxyz  ", mime_type="text/plain")
    chunks = _checked(doc, DocumentChunker(len, 4))
    assert [c.content for c in chunks] == ["abcd", "efgh", "ij", "xyz"]
    assert all(c.page_start is None and c.section_path is None for c in chunks)


@pytest.mark.parametrize("text", ["", " \n  "])
def test_empty_document(text):
    assert _checked(ExtractedDocument(text, "text/plain"), DocumentChunker(len, 5)) == []


def test_invalid_budget_and_counter():
    with pytest.raises(ValueError):
        DocumentChunker(len, 0)
    doc = ExtractedDocument("A", "text/plain")
    with pytest.raises(PipelineContractError):
        DocumentChunker(lambda _: 2, 1).chunk(doc)
    with pytest.raises(PipelineContractError):
        DocumentChunker(lambda _: 0, 1).chunk(doc)


def test_inconsistent_source_blocks():
    doc = ExtractionResult(text="a b", mime_type=DOCX, blocks=(TextBlock("a"), TextBlock("b")))
    with pytest.raises(PipelineContractError):
        DocumentChunker(len, 5).chunk(doc)
