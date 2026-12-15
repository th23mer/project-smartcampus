"""Interfaces de la chaîne d'indexation des documents officiels (SA-43 ; SA-46 pour le contrat).

Chaîne exécutée par le worker `vector_sync` (SA-49) pour une version de document :

    fichier (octets, type MIME)
      → TextExtractor.extract()  → ExtractedDocument   (SA-44 : extraction du texte)
      → Chunker.chunk()          → list[ChunkDraft]     (SA-45 : découpage en passages)
      → Embedder.embed()         → list[list[float]]    (SA-45 : représentations vectorielles)
      → app/rag/indexing.py      → `document_chunk` (PostgreSQL) + vecteurs (Chroma)

Ce module ne contient **que** les contrats (protocoles + structures de données) et les
vérifications déterministes de ces contrats (`check_chunks`, `check_embeddings`). Les
implémentations réelles (lecture PDF/DOCX, découpage, modèle d'embedding) sont écrites par
SA-44 et SA-45 ; des faux déterministes pour les tests sont dans `app/rag/fakes.py`.

Les trois étapes sont **synchrones** (calcul local, souvent CPU/GPU) : le worker les appelle
hors de toute transaction, via `asyncio.to_thread`, puis écrit le résultat en une transaction
(SA-14 §5.3).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

#: Tolérance sur la norme L2 d'un vecteur annoncé comme normalisé.
NORM_TOLERANCE = 1e-3


class PipelineContractError(ValueError):
    """Une étape de la chaîne ne respecte pas son contrat (erreur définitive, pas transitoire)."""


class UnsupportedMimeTypeError(PipelineContractError):
    """Type de fichier que l'extracteur ne sait pas lire."""


# --- Structures de données ----------------------------------------------------------------------


@dataclass(frozen=True)
class PageSpan:
    """Une page du texte extrait : numéro (à partir de 1) et positions `[char_start, char_end)`
    dans `ExtractedDocument.text`."""

    number: int
    char_start: int
    char_end: int


@dataclass(frozen=True)
class ExtractedDocument:
    """Texte brut d'une version de document, tel que le rend l'extracteur (SA-44).

    - `text` : texte complet, en Unicode normalisé NFC, sans caractères de contrôle autres que
      `\\n` (les sauts de page sont décrits par `pages`, pas par des caractères) ;
    - `pages` : découpage en pages, contigu et croissant, couvrant `text` (vide si le format
      n'a pas de pages, ex. texte brut ou Markdown) ;
    - `language` : code `LANG_CODE` détecté (`fr`, `ar`…) ou `None` (la langue déclarée de la
      version fait alors foi) ;
    - `metadata` : informations de l'extraction (méthode, OCR oui/non, nombre de tableaux…),
      valeurs JSON simples ; recopiées dans `document_chunk.metadata`.
    """

    text: str
    mime_type: str
    pages: tuple[PageSpan, ...] = ()
    language: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def page_of(self, offset: int) -> int | None:
        """Numéro de la page qui contient la position `offset` (None si pas de pages)."""
        for page in self.pages:
            if page.char_start <= offset < page.char_end:
                return page.number
        return self.pages[-1].number if self.pages and offset >= self.pages[-1].char_end else None


@dataclass(frozen=True)
class ChunkDraft:
    """Passage produit par le découpage (SA-45), avant enregistrement.

    - `index` : rang du passage dans la version, **0, 1, 2… sans trou** (devient
      `document_chunk.chunk_index`) ;
    - `content` : texte du passage, non vide (c'est ce texte qui est vectorisé et cité) ;
    - `char_start` / `char_end` : positions `[début, fin)` dans `ExtractedDocument.text`,
      `char_end > char_start` ;
    - `token_count` : nombre de jetons au sens du tokenizer du modèle d'embedding, > 0 ;
    - `page_start` / `page_end` : pages couvertes (None si le format n'a pas de pages) ;
    - `section_path` : titre(s) de la section, ex. `Chapitre 2 > Frais` (pris en compte par
      la recherche plein texte) ;
    - `metadata` : informations propres au passage (ex. `{"is_table": true}`).
    """

    index: int
    content: str
    char_start: int
    char_end: int
    token_count: int
    page_start: int | None = None
    page_end: int | None = None
    section_path: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


# --- Interfaces ---------------------------------------------------------------------------------


@runtime_checkable
class TextExtractor(Protocol):
    """Extraction du texte d'un fichier officiel (SA-44).

    Contrat de l'implémentation réelle :
    - accepte au minimum `application/pdf` et le DOCX
      (`application/vnd.openxmlformats-officedocument.wordprocessingml.document`) ; tout type
      non pris en charge lève `UnsupportedMimeTypeError` ;
    - est **déterministe** : mêmes octets → même `ExtractedDocument` (la version est immuable,
      ses passages ne doivent dépendre que de son hash, du modèle et de `chunker_version`) ;
    - ne fait aucun accès réseau ni écriture en base ; une erreur de lecture (fichier corrompu,
      PDF chiffré) lève `PipelineContractError` (échec définitif du job, pas de nouvel essai).
    """

    #: Identifiant de version de l'extracteur (ex. `extractor-v1`), recopié dans les métadonnées.
    extractor_version: str

    def extract(self, data: bytes, mime_type: str) -> ExtractedDocument: ...


@runtime_checkable
class Chunker(Protocol):
    """Découpage du texte extrait en passages pertinents (SA-45).

    Contrat de l'implémentation réelle :
    - rend des `ChunkDraft` d'index 0..n-1 dans l'ordre du texte, chacun non vide, de taille
      compatible avec `Embedder.max_input_tokens` (un passage trop long serait tronqué par le
      modèle) ;
    - est déterministe ; tout changement de paramètres (taille, recouvrement, règles) change
      `chunker_version` (il entre dans la `dedup_key` du job et dans `sync_job.chunker_version`).
    """

    #: Version du découpage (ex. `chunker-v1`), écrite dans `sync_job.chunker_version`.
    chunker_version: str

    def chunk(self, doc: ExtractedDocument) -> list[ChunkDraft]: ...


@runtime_checkable
class Embedder(Protocol):
    """Calcul des représentations vectorielles (embeddings) des passages (SA-45).

    Contrat de l'implémentation réelle :
    - `model_name` et `model_revision` sont **exactement** `embedding_model.name` /
      `.revision` de la ligne active en base (sinon l'indexation est refusée) ;
    - `dimension` = `embedding_model.dimension` ; chaque vecteur a exactement cette longueur ;
    - `embed(texts)` rend **un vecteur par texte, dans le même ordre** que `texts`, en nombres
      finis (`float`, pas de NaN) ;
    - les vecteurs sont **normalisés** (norme L2 = 1) quand `embedding_model.distance` vaut
      `cosine` ou `inner_product` ; la même fonction sert aux passages et aux questions
      (préfixe éventuel « query: / passage: » géré par l'implémentation via `is_query`) ;
    - aucun appel réseau vers un service externe non validé (modèle hébergé localement ou sur
      l'infrastructure de l'équipe) ; déterministe à matériel égal.
    """

    model_name: str
    model_revision: str
    dimension: int
    #: Taille maximale d'entrée du modèle, en jetons (None = inconnue).
    max_input_tokens: int | None

    def embed(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]]: ...


# --- Vérifications déterministes des contrats --------------------------------------------------


def check_chunks(doc: ExtractedDocument, chunks: Sequence[ChunkDraft]) -> None:
    """Vérifie les passages rendus par un `Chunker` (lève `PipelineContractError`)."""
    for expected, chunk in enumerate(chunks):
        where = f"passage {chunk.index}"
        if chunk.index != expected:
            raise PipelineContractError(
                f"Index de passages non contigus : {chunk.index} au lieu de {expected}."
            )
        if not chunk.content.strip():
            raise PipelineContractError(f"{where} : contenu vide.")
        if not 0 <= chunk.char_start < chunk.char_end <= len(doc.text):
            raise PipelineContractError(
                f"{where} : positions [{chunk.char_start}, {chunk.char_end}) hors du texte."
            )
        if chunk.token_count <= 0:
            raise PipelineContractError(f"{where} : token_count doit être > 0.")
        if (
            chunk.page_start is not None
            and chunk.page_end is not None
            and chunk.page_end < chunk.page_start
        ):
            raise PipelineContractError(f"{where} : page_end < page_start.")


def check_embeddings(
    texts: Sequence[str],
    vectors: Sequence[Sequence[float]],
    *,
    dimension: int,
    normalized: bool,
) -> None:
    """Vérifie la sortie d'un `Embedder` : nombre, ordre (un par texte), dimension, finitude,
    norme L2 = 1 si `normalized` (lève `PipelineContractError`)."""
    if len(vectors) != len(texts):
        raise PipelineContractError(
            f"{len(vectors)} vecteurs pour {len(texts)} textes : un vecteur par texte attendu."
        )
    for i, vector in enumerate(vectors):
        if len(vector) != dimension:
            raise PipelineContractError(
                f"Vecteur {i} de dimension {len(vector)} : {dimension} attendue."
            )
        if not all(math.isfinite(x) for x in vector):
            raise PipelineContractError(f"Vecteur {i} : valeur non finie (NaN ou infini).")
        if normalized:
            norm = math.sqrt(sum(x * x for x in vector))
            if abs(norm - 1.0) > NORM_TOLERANCE:
                raise PipelineContractError(f"Vecteur {i} non normalisé (norme {norm:.4f}).")
