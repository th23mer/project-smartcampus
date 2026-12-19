"""Documents synthétiques construits en mémoire pour SA-44."""

from io import BytesIO

import pytest
from docx import Document
from docx.oxml import OxmlElement
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.rag.extraction import DOCX, PDF, DocumentExtractor, extract_document
from app.rag.pipeline import PipelineContractError, TextExtractor, UnsupportedMimeTypeError


def _pdf(*pages: str, encrypted: bool = False) -> bytes:
    writer = PdfWriter()
    for text in pages:
        page = writer.add_blank_page(width=300, height=300)
        if not text:
            continue
        stream = DecodedStreamObject()
        if text == "<image>":
            stream.set_data(b"q BI /W 1 /H 1 /CS /G /BPC 8 ID \x00 EI Q")
        else:
            font = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }
            )
            page["/Resources"][NameObject("/Font")] = DictionaryObject({NameObject("/F"): font})
            stream.set_data(f"BT /F 12 Tf 20 200 Td ({text}) Tj ET".encode())
        page.replace_contents(stream)
    if encrypted:
        writer.encrypt("test")
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_pdf_pages_and_blank():
    extractor = DocumentExtractor()
    assert isinstance(extractor, TextExtractor)
    result = extractor.extract(_pdf("Alpha", "", "Beta"), PDF)
    assert result.status == "success"
    assert not result.warnings
    assert result.text == "Alpha\nBeta"
    assert [block.page for block in result.blocks] == [1, 3]
    assert result.page_of(result.text.index("Beta")) == 3
    assert [(p.char_start, p.char_end) for p in result.pages] == [(0, 5), (5, 5), (5, 10)]


def test_pdf_partial_image():
    result = extract_document(_pdf("Alpha", "<image>", "Beta"), PDF)
    assert result.status == "partial"
    assert result.text == "Alpha\nBeta"
    assert result.warnings == ("Page 2 : contenu sans texte exploitable.",)
    assert result.metadata["status"] == "partial"


@pytest.mark.parametrize("marked", [True, False])
def test_docx_sections_and_table(marked):
    doc = Document()
    doc.add_heading("Guide", level=1)
    doc.add_heading("Tarifs", level=2)
    doc.add_paragraph("Avant")
    table = doc.add_table(rows=0, cols=2)
    for values in [("Cycle", "Frais"), ("A", "100"), ("B", "200")]:
        row = table.add_row()
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value
    if marked:
        table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    doc.add_paragraph("Apre\u0300s")
    doc.add_heading("Annexe", level=1)
    output = BytesIO()
    doc.save(output)
    result = extract_document(output.getvalue(), DOCX)
    assert result.status == "success"
    rows = (
        ["Cycle: A | Frais: 100", "Cycle: B | Frais: 200"]
        if marked
        else ["Cycle | Frais", "A | 100", "B | 200"]
    )
    assert result.text.splitlines() == ["Guide", "Tarifs", "Avant", *rows, "Après", "Annexe"]
    assert all(block.section == ("Guide", "Tarifs") for block in result.blocks[1:-1])
    assert result.blocks[-1].section == ("Annexe",)


@pytest.mark.parametrize(
    "data,mime",
    [
        (b"invalid", PDF),
        (b"invalid", DOCX),
        (_pdf(""), PDF),
        (_pdf("<image>"), PDF),
        (_pdf("Alpha", encrypted=True), PDF),
    ],
)
def test_failure(data, mime):
    result = extract_document(data, mime)
    assert result.status == "failed"
    assert result.error and not result.text
    with pytest.raises(PipelineContractError):
        DocumentExtractor().extract(data, mime)


@pytest.mark.parametrize("second_header", [False, True])
def test_keep_header_when_no_data_or_multiple_headers(second_header):
    doc = Document()
    table = doc.add_table(rows=2, cols=1)
    table.cell(0, 0).text = "Cycle"
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    if second_header:
        table.cell(1, 0).text = "Option"
        table.rows[1]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    output = BytesIO()
    doc.save(output)
    result = extract_document(output.getvalue(), DOCX)
    assert result.text == ("Cycle\nOption" if second_header else "Cycle")


def test_unsupported_type():
    with pytest.raises(UnsupportedMimeTypeError):
        DocumentExtractor().extract(b"", "text/plain")
