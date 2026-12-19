# `app/rag/` — recherche documentaire (E4)

Découpage, embeddings, retriever hybride sur les `document_chunk` des versions publiées
(décisions C4/D-K) :

- branche **vectorielle** : Chroma (`vector_store.py`, décision du 2026-11-29, remplace pgvector).
  Chroma ne garde que les vecteurs, avec l'`id` PostgreSQL du passage ;
- branche **plein texte** : `tsvector` 'simple' de `document_chunk` (PostgreSQL) ;
- fusion des deux listes en Python (ex. RRF), puis relecture des passages dans la vue
  `v_searchable_chunk` (rôle `smartcampus_rag_reader`) : seule cette vue dit ce qui est citable.

L'extraction (SA-44), le découpage et les embeddings (SA-45) ne sont pas livrés : `RAG_COMPONENTS=none`,
`build_components()` renvoie `None` et l'indexation attend en file (`components.py`). Aucun composant
de remplacement n'existe dans l'application ; les doublures sont dans `tests/rag/doubles.py`.

Pour brancher les vrais : ajouter une valeur au `Literal` de `rag_components` (`app/core/config.py`),
la traiter dans `build_components`, puis enregistrer le modèle (nom, révision réelle, dimension) actif
dans `embedding_model`. L'outil `search_documents` reste **à remplir par E4**.
