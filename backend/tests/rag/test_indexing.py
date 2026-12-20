"""SA-46 : alimentation de la base vectorielle et recherche limitée au publié et autorisé.

- Tests unitaires (sans serveur) : contrats de la chaîne (`app/rag/pipeline.py`) et
  doublures déterministes (`tests/rag/doubles.py`).
- Tests marqués `db` + `chroma` : documents de test (`tests/rag/fixtures/`)
  insérés directement avec les modèles SQLAlchemy, indexés dans PostgreSQL + Chroma, puis
  recherchés : seuls les passages de `v_searchable_chunk` doivent revenir.
"""

from __future__ import annotations

import hashlib
import math
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Document,
    DocumentChunk,
    DocumentProgramme,
    DocumentVersion,
    EmbeddingModel,
    Job,
    SyncJob,
)
from app.rag.indexing import (
    IndexingError,
    check_embedder,
    chunk_uuid,
    citable_version_ids,
    index_document_version,
    model_ref,
    prepare_chunks,
    remove_version_index,
    search_citable_passages,
    search_text,
)
from app.rag.pipeline import (
    ChunkDraft,
    Chunker,
    Embedder,
    ExtractedDocument,
    PipelineContractError,
    TextExtractor,
    UnsupportedMimeTypeError,
    check_chunks,
    check_embeddings,
)
from app.rag.vector_store import VectorHit, VectorKind, VectorStore
from tests.rag.conftest import World
from tests.rag.doubles import ParagraphChunker, Utf8TextExtractor, WordHashEmbedder

FIXTURES = Path(__file__).parent / "fixtures"
MD = "text/markdown"
QUESTION = "Quels sont les frais d'inscription ?"
GUIDE_V2 = "DOCUMENT DE TEST, sans valeur officielle : Guide de la Licence (version 2)"

extractor, chunker, embedder = (
    Utf8TextExtractor(),
    ParagraphChunker(),
    WordHashEmbedder(dimension=64),
)


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


# --- Contrats et doublures (sans serveur) ------------------------------------------------------


def test_les_doublures_respectent_les_interfaces() -> None:
    assert isinstance(extractor, TextExtractor)
    assert isinstance(chunker, Chunker)
    assert isinstance(embedder, Embedder)


def test_extraction_decoupage_pages_et_sections() -> None:
    doc = extractor.extract(fixture_bytes("guide_licence_v2.md"), MD)
    assert [p.number for p in doc.pages] == [1, 2]
    chunks = chunker.chunk(doc)
    check_chunks(doc, chunks)
    assert [c.index for c in chunks] == [0, 1, 2]
    assert chunks[0].section_path == f"{GUIDE_V2} > Frais"
    assert (chunks[0].page_start, chunks[2].page_start) == (1, 2)
    assert chunks[2].section_path == f"{GUIDE_V2} > Calendrier"
    for c in chunks:  # les positions désignent bien le texte du passage
        assert doc.text[c.char_start : c.char_end] == c.content


def test_embeddings_de_test_deterministes_normalises_et_ordonnes() -> None:
    texts = ["frais d'inscription", "calendrier des examens", "Frais d’INSCRIPTION"]
    v1, v2 = embedder.embed(texts), embedder.embed(texts)
    assert v1 == v2
    check_embeddings(texts, v1, dimension=64, normalized=True)
    cos = sum(a * b for a, b in zip(v1[0], v1[2], strict=True))
    assert math.isclose(cos, 1.0)  # accents et majuscules ignorés


def test_verifications_de_contrat() -> None:
    doc = ExtractedDocument(text="abc def", mime_type=MD)
    with pytest.raises(PipelineContractError, match="contigus"):
        check_chunks(
            doc, [ChunkDraft(index=1, content="abc", char_start=0, char_end=3, token_count=1)]
        )
    with pytest.raises(PipelineContractError, match="hors du texte"):
        check_chunks(
            doc, [ChunkDraft(index=0, content="abc", char_start=0, char_end=99, token_count=1)]
        )
    with pytest.raises(PipelineContractError, match="un vecteur par texte"):
        check_embeddings(["a", "b"], [[1.0, 0.0]], dimension=2, normalized=True)
    with pytest.raises(PipelineContractError, match="dimension"):
        check_embeddings(["a"], [[1.0]], dimension=2, normalized=False)
    with pytest.raises(PipelineContractError, match="non normalisé"):
        check_embeddings(["a"], [[1.0, 1.0]], dimension=2, normalized=True)
    with pytest.raises(PipelineContractError, match="non finie"):
        check_embeddings(["a"], [[math.nan, 0.0]], dimension=2, normalized=False)
    with pytest.raises(UnsupportedMimeTypeError):
        extractor.extract(b"x", "image/png")


def test_embedder_different_du_modele_en_base_refuse() -> None:
    row = EmbeddingModel(name="BAAI/bge-m3", revision="r1", dimension=1024, distance="cosine")
    with pytest.raises(IndexingError, match="différent du modèle"):
        check_embedder(embedder, row)


def test_identifiants_de_passages_deterministes() -> None:
    v, m = uuid.uuid4(), uuid.uuid4()
    assert chunk_uuid(v, m, 0) == chunk_uuid(v, m, 0) != chunk_uuid(v, m, 1)


def test_chaine_complete_sans_base() -> None:
    prepared = prepare_chunks(
        fixture_bytes("guide_licence_v2.md"),
        MD,
        extractor=extractor,
        chunker=chunker,
        embedder=embedder,
    )
    assert len(prepared.chunks) == len(prepared.embeddings) == 3
    assert prepared.chunker_version == "test-paragraph-chunker-v1"


# --- Jeu de documents en base -------------------------------------------------------------------

TODAY = date.today()


@dataclass
class Corpus:
    """Documents de test en base, modèle actif et passages indexés (dans la transaction)."""

    session: AsyncSession
    store: VectorStore
    world: World
    model: EmbeddingModel

    async def document(
        self,
        code: str,
        *,
        institution: uuid.UUID | Literal["iit"] | None = "iit",
        archived: bool = False,
    ) -> Document:
        doc = Document(
            code=f"{code}-{self.world.tag}",
            document_type="official_guide",
            title_fr=f"Document de test {code}",
            institution_id=self.world.iit if institution == "iit" else institution,
            owner_user_id=self.world.lead_a,
            created_by=self.world.lead_a,
            archived_at=datetime(2026, 3, 1, tzinfo=UTC) if archived else None,
        )
        self.session.add(doc)
        await self.session.flush()
        self.session.add(DocumentProgramme(document_id=doc.id, programme_id=self.world.programme))
        await self.session.flush()
        return doc

    async def version(
        self,
        doc: Document,
        number: int,
        fixture: str,
        status: str,
        *,
        valid_from: date = date(2025, 9, 1),
        valid_to: date | None = None,
        language: str = "fr",
    ) -> DocumentVersion:
        data = fixture_bytes(fixture)
        cols: dict = {
            "publication_status": status,
            "valid_from": valid_from,
            "valid_to": valid_to,
            "created_by": self.world.lead_a,
        }
        if status in ("published", "archived"):
            cols |= {
                "published_by": self.world.lead_a,
                "published_at": datetime(2025, 8, 1, tzinfo=UTC),
            }
        v = DocumentVersion(
            document_id=doc.id,
            version_number=number,
            content_sha256=hashlib.sha256(data).hexdigest(),
            storage_path=f"official/{uuid.uuid4()}",
            original_filename=fixture,
            mime_type=MD,
            size_bytes=len(data),
            language=language,
            **cols,
        )
        self.session.add(v)
        await self.session.flush()
        return v

    async def sync_job(self, v: DocumentVersion) -> uuid.UUID:
        """Job `vector_sync` + `sync_job` (normalement créés par SA-48 ; ici à la main)."""
        job = Job(
            job_type="vector_sync",
            dedup_key=f"vector_sync:{v.id}:upsert:{self.model.id}:test-paragraph-chunker-v1",
            concurrency_key=f"document:{v.document_id}",
        )
        self.session.add(job)
        await self.session.flush()
        self.session.add(
            SyncJob(
                job_id=job.id,
                document_id=v.document_id,
                document_version_id=v.id,
                operation="upsert",
                trigger="version_created",
                embedding_model_id=self.model.id,
                chunker_version="test-paragraph-chunker-v1",
            )
        )
        await self.session.flush()
        return job.id

    async def index(self, v: DocumentVersion, fixture: str, sync_job_id: uuid.UUID | None = None):
        return await index_document_version(
            self.session,
            self.store,
            version_id=v.id,
            sync_job_id=sync_job_id or await self.sync_job(v),
            data=fixture_bytes(fixture),
            extractor=extractor,
            chunker=chunker,
            embedder=embedder,
        )

    async def search(self, question: str = QUESTION, n: int = 50, **filters):
        return await search_text(
            self.session, self.store, embedder, question, n_results=n, **filters
        )

    async def raw_vector_ids(self, n: int = 50) -> set[str]:
        """Tous les vecteurs proches dans Chroma, **sans** le filtre de la vue."""
        [q] = embedder.embed([QUESTION], is_query=True)
        hits = await self.store.query(VectorKind.CHUNK, model_ref(self.model), q, n_results=n)
        return {h.id for h in hits}


@pytest.fixture
async def corpus(db_session: AsyncSession, chroma_store: VectorStore, world: World) -> Corpus:
    # Un seul modèle actif : on désactive l'éventuel modèle existant (annulé en fin de test).
    await db_session.execute(
        update(EmbeddingModel).where(EmbeddingModel.is_active).values(is_active=False)
    )
    model = EmbeddingModel(
        name=embedder.model_name,
        revision=embedder.model_revision,
        dimension=embedder.dimension,
        distance="cosine",
        max_input_tokens=embedder.max_input_tokens,
        is_active=True,
    )
    db_session.add(model)
    await db_session.flush()
    return Corpus(session=db_session, store=chroma_store, world=world, model=model)


def markers(passages) -> set[str]:
    """Mots-repères (en majuscules) des passages renvoyés."""
    return {
        w
        for p in passages
        for w in p.content.replace(".", " ").split()
        if w.isupper() and len(w) > 6
    }


@pytest.mark.db
@pytest.mark.chroma
async def test_alimentation_postgresql_et_chroma(corpus: Corpus) -> None:
    doc = await corpus.document("GUIDE-LIC")
    v = await corpus.version(doc, 1, "guide_licence_v2.md", "published")
    result = await corpus.index(v, "guide_licence_v2.md")
    s = corpus.session

    # PostgreSQL : un `document_chunk` par passage, avec page, section, métadonnées.
    rows = (
        await s.scalars(
            select(DocumentChunk)
            .where(DocumentChunk.document_version_id == v.id)
            .order_by(DocumentChunk.chunk_index)
        )
    ).all()
    assert [r.id for r in rows] == result.chunk_ids and len(rows) == 3
    assert rows[0].page_start == 1 and rows[2].page_start == 2
    assert rows[0].section_path.endswith("> Frais")
    assert rows[0].metadata_["chunker_version"] == "test-paragraph-chunker-v1"
    await s.refresh(v)
    assert (v.index_status, v.indexed_model_id) == ("indexed", corpus.model.id)
    sync = await s.scalar(select(SyncJob).where(SyncJob.document_version_id == v.id))
    assert sync.chunks_written == 3

    # Chroma : un vecteur par passage, même identifiant, métadonnées associées.
    ids = await corpus.raw_vector_ids()
    assert ids == {str(i) for i in result.chunk_ids}
    [q] = embedder.embed(["frais d'inscription 300 dinars"])
    [hit] = await corpus.store.query(VectorKind.CHUNK, model_ref(corpus.model), q, n_results=1)
    assert hit.id == str(result.chunk_ids[0])
    assert hit.metadata["document_id"] == str(doc.id)
    assert hit.metadata["document_version_id"] == str(v.id)
    assert hit.metadata["programme_ids"] == str(corpus.world.programme)
    assert hit.metadata["language"] == "fr" and hit.metadata["page_start"] == 1
    assert hit.metadata["section_path"].endswith("> Frais")

    # Et la recherche vérifiée le retrouve.
    found = await corpus.search()
    assert {p.chunk_id for p in found} <= set(result.chunk_ids)
    assert found[0].document_code == doc.code and found[0].version_number == 1


@pytest.mark.db
@pytest.mark.chroma
async def test_recherche_uniquement_publie_et_autorise(corpus: Corpus) -> None:
    """Brouillon, archivé, remplacé, document retiré, pas encore valide → jamais retournés."""
    guide = await corpus.document("GUIDE-LIC")
    v1 = await corpus.version(guide, 1, "guide_licence_v1.md", "published", valid_to=TODAY)
    v2 = await corpus.version(guide, 2, "guide_licence_v2.md", "published", valid_from=TODAY)
    draft = await corpus.version(
        await corpus.document("REGL"), 1, "reglement_brouillon.md", "draft"
    )
    archived = await corpus.version(
        await corpus.document("BROCH"),
        1,
        "brochure_archivee.md",
        "archived",
        valid_to=date(2025, 12, 31),
        valid_from=date(2024, 9, 1),
    )
    retired_doc = await corpus.document("FAQ")
    retired = await corpus.version(retired_doc, 1, "faq_document_retire.md", "published")
    future = await corpus.version(
        await corpus.document("FUTUR"),
        1,
        "guide_futur.md",
        "published",
        valid_from=TODAY + timedelta(days=365),
    )
    isb = await corpus.version(
        await corpus.document("ISB", institution=corpus.world.isb), 1, "guide_isb.md", "published"
    )
    # Tout est indexé (indexation dès le dépôt, D-C), sauf l'archivé qui est refusé.
    for v, f in [
        (v1, "guide_licence_v1.md"),
        (v2, "guide_licence_v2.md"),
        (draft, "reglement_brouillon.md"),
        (retired, "faq_document_retire.md"),
        (future, "guide_futur.md"),
        (isb, "guide_isb.md"),
    ]:
        await corpus.index(v, f)
    with pytest.raises(IndexingError, match="archivé"):
        await corpus.index(archived, "brochure_archivee.md")
    # Le document « retiré » l'est après son indexation.
    await corpus.session.execute(
        update(Document).where(Document.id == retired_doc.id).values(archived_at=func.now())
    )

    # Chroma contient bien les vecteurs des versions exclues…
    assert len(await corpus.raw_vector_ids()) == 2 + 3 + 1 + 1 + 1 + 1
    # … mais la recherche ne rend que le publié, valide, indexé, non retiré.
    found = await corpus.search()
    assert markers(found) == {"TARIFACTUEL", "CALENDRIERACTUEL", "TARIFISB"}
    assert len(found) == 4 and {p.document_version_id for p in found} == {v2.id, isb.id}
    # Le plus proche d'abord ; question ciblée sur un mot-repère d'un brouillon : rien ne fuit.
    assert [p.distance for p in found] == sorted(p.distance for p in found)
    leak = await corpus.search("BROUILLONSECRET 400 dinars")
    assert "BROUILLONSECRET" not in markers(leak)

    # Filtres facultatifs : institution et langue.
    only_isb = await corpus.search(institution_id=corpus.world.isb)
    assert markers(only_isb) == {"TARIFISB"}
    assert await corpus.search(language="ar") == []


@pytest.mark.db
@pytest.mark.chroma
async def test_perimetres_institutionnels_et_documents_communs(
    corpus: Corpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    iit, isb = corpus.world.iit, corpus.world.isb
    versions = []
    for code, institution, filename, status in [
        ("IIT", iit, "guide_licence_v1.md", "published"),
        ("ISB", isb, "guide_isb.md", "published"),
        ("COMMUN", None, "faq_document_retire.md", "published"),
        ("BROUILLON", None, "reglement_brouillon.md", "draft"),
    ]:
        doc = await corpus.document(code, institution=institution)
        await corpus.session.refresh(doc)
        assert doc.institution_id == institution
        version = await corpus.version(doc, 1, filename, status)
        indexed = await corpus.index(version, filename)
        versions.append((version, indexed.chunk_ids[0]))

    (a, _), (b, foreign_chunk), (common, common_chunk), (draft, _) = versions
    for scope, expected in [
        (iit, {a.id, common.id}),
        (isb, {b.id, common.id}),
        (None, {a.id, b.id, common.id}),
    ]:
        allowed = await citable_version_ids(corpus.session, institution_id=scope)
        assert set(allowed) == expected
        found = await corpus.search(institution_id=scope)
        assert {p.document_version_id for p in found} == expected
        assert all(p.document_version_id != draft.id for p in found)

    assert await corpus.search(institution_id=iit, document_ids=[b.document_id]) == []

    # Même si Chroma renvoie un passage ISB en tête, PostgreSQL doit l'écarter.
    hits = [VectorHit(str(foreign_chunk), 0.1, {}), VectorHit(str(common_chunk), 0.2, {})]
    monkeypatch.setattr(corpus.store, "query", AsyncMock(return_value=hits))
    [passage] = await corpus.search(institution_id=iit)
    assert passage.chunk_id == common_chunk
    assert passage.institution_id is None


@pytest.mark.db
@pytest.mark.chroma
async def test_brouillon_plus_proche_ecarte_et_publie_retourne(corpus: Corpus) -> None:
    """Le brouillon le plus proche ne doit pas occuper l'unique place demandée."""
    institution = corpus.world.isb
    draft_file = "reglement_brouillon.md"
    published_file = "guide_isb.md"
    draft = await corpus.version(
        await corpus.document("REGL", institution=institution), 1, draft_file, "draft"
    )
    published = await corpus.version(
        await corpus.document("GUIDE", institution=institution), 1, published_file, "published"
    )
    (draft_id,) = (await corpus.index(draft, draft_file)).chunk_ids
    (published_id,) = (await corpus.index(published, published_file)).chunk_ids

    question = "Les frais d'inscription pourraient passer à 400 dinars. BROUILLONSECRET"
    [vector] = embedder.embed([question], is_query=True)
    hits = await corpus.store.query(VectorKind.CHUNK, model_ref(corpus.model), vector, n_results=2)
    assert [hit.id for hit in hits] == [str(draft_id), str(published_id)]
    assert hits[0].distance < hits[1].distance

    [passage] = await search_text(
        corpus.session, corpus.store, embedder, question, n_results=1, institution_id=institution
    )
    assert passage.chunk_id == published_id
    assert passage.document_version_id == published.id


@pytest.mark.db
@pytest.mark.chroma
async def test_dedoublonnage_par_chunk_id_garde_le_premier_hit(
    corpus: Corpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = await corpus.document("GUIDE-LIC")
    version = await corpus.version(doc, 1, "guide_licence_v1.md", "published")
    a, b = (await corpus.index(version, "guide_licence_v1.md")).chunk_ids
    hits = [
        VectorHit(str(a), 0.1, {}),
        VectorHit(str(a), 0.2, {}),
        VectorHit(str(b), 0.3, {}),
    ]
    monkeypatch.setattr(corpus.store, "query", AsyncMock(return_value=hits))

    passages = await corpus.search(n=3)
    assert [(p.chunk_id, p.distance) for p in passages] == [(a, 0.1), (b, 0.3)]
    assert all(p.document_id == doc.id and p.document_version_id == version.id for p in passages)
    assert passages[0].section_path.endswith(" > Frais")
    assert passages[1].section_path.endswith(" > Calendrier")


@pytest.mark.db
@pytest.mark.chroma
async def test_version_non_indexee_ou_en_echec_jamais_retournee(corpus: Corpus) -> None:
    doc = await corpus.document("ECHEC")
    v = await corpus.version(doc, 1, "guide_licence_v2.md", "published")
    await corpus.index(v, "guide_licence_v2.md")
    assert markers(await corpus.search())  # citable
    await corpus.session.execute(
        update(DocumentVersion).where(DocumentVersion.id == v.id).values(index_status="failed")
    )
    assert await corpus.search() == []


@pytest.mark.db
@pytest.mark.chroma
async def test_archivage_puis_retrait_des_passages(corpus: Corpus) -> None:
    doc = await corpus.document("GUIDE-LIC")
    v = await corpus.version(doc, 1, "guide_licence_v2.md", "published")
    await corpus.index(v, "guide_licence_v2.md")
    assert len(await corpus.search()) == 3

    # Archivage : la vue l'exclut immédiatement, même avant le retrait des vecteurs.
    await corpus.session.execute(
        update(DocumentVersion)
        .where(DocumentVersion.id == v.id)
        .values(publication_status="archived")
    )
    assert await corpus.search() == []
    assert len(await corpus.raw_vector_ids()) == 3

    # Retrait (job delete du worker) : PostgreSQL et Chroma vidés, idempotent.
    assert await remove_version_index(corpus.session, corpus.store, version_id=v.id) == 3
    assert await remove_version_index(corpus.session, corpus.store, version_id=v.id) == 0
    assert await corpus.raw_vector_ids() == set()
    count = await corpus.session.scalar(
        select(func.count())
        .select_from(DocumentChunk)
        .where(DocumentChunk.document_version_id == v.id)
    )
    assert count == 0
    await corpus.session.refresh(v)
    assert v.index_status == "removed"


@pytest.mark.db
@pytest.mark.chroma
async def test_reindexation_idempotente(corpus: Corpus) -> None:
    doc = await corpus.document("GUIDE-LIC")
    v = await corpus.version(doc, 1, "guide_licence_v2.md", "published")
    # Même job rejoué (reprise après erreur transitoire, SA-14 §5.4).
    job = await corpus.sync_job(v)
    first = await corpus.index(v, "guide_licence_v2.md", job)
    second = await corpus.index(v, "guide_licence_v2.md", job)
    assert first.chunk_ids == second.chunk_ids
    assert await corpus.raw_vector_ids() == {str(i) for i in first.chunk_ids}
    count = await corpus.session.scalar(
        select(func.count())
        .select_from(DocumentChunk)
        .where(DocumentChunk.document_version_id == v.id)
    )
    assert count == 3


@pytest.mark.db
@pytest.mark.chroma
async def test_vecteur_orphelin_ou_modele_inactif_jamais_cite(corpus: Corpus) -> None:
    doc = await corpus.document("GUIDE-LIC")
    v = await corpus.version(doc, 1, "guide_licence_v2.md", "published")
    result = await corpus.index(v, "guide_licence_v2.md")
    ref = model_ref(corpus.model)
    # Vecteur écrit dans Chroma sans ligne PostgreSQL (ex. rollback après l'écriture Chroma).
    [q] = embedder.embed([QUESTION])
    orphan = str(uuid.uuid4())
    await corpus.store.upsert(
        VectorKind.CHUNK, ref, [orphan], [q], [{"document_version_id": str(v.id)}]
    )
    found = await search_citable_passages(
        corpus.session, corpus.store, query_embedding=q, model=ref, n_results=10
    )
    assert orphan not in {str(p.chunk_id) for p in found}
    assert {p.chunk_id for p in found} == set(result.chunk_ids)

    # Changement de modèle actif : les passages de l'ancien modèle ne sont plus citables.
    await corpus.session.execute(
        update(EmbeddingModel).where(EmbeddingModel.id == corpus.model.id).values(is_active=False)
    )
    assert await corpus.search() == []


@pytest.mark.db
@pytest.mark.chroma
async def test_sync_job_incoherent_refuse(corpus: Corpus) -> None:
    doc = await corpus.document("GUIDE-LIC")
    v1 = await corpus.version(doc, 1, "guide_licence_v1.md", "draft")
    v2 = await corpus.version(doc, 2, "guide_licence_v2.md", "draft")
    job_v1 = await corpus.sync_job(v1)
    with pytest.raises(IndexingError, match="sync_job"):
        await index_document_version(
            corpus.session,
            corpus.store,
            version_id=v2.id,
            sync_job_id=job_v1,
            data=fixture_bytes("guide_licence_v2.md"),
            extractor=extractor,
            chunker=chunker,
            embedder=embedder,
        )
