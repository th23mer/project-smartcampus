# `app/rag/` — recherche documentaire (E4)

Découpage, embeddings, retriever hybride sur les `document_chunk` des versions publiées
(décisions C4/D-K) :

- branche **vectorielle** : Chroma (`vector_store.py`, décision du 2026-11-29, remplace pgvector).
  Chroma ne garde que les vecteurs, avec l'`id` PostgreSQL du passage ;
- branche **plein texte** : `tsvector` 'simple' de `document_chunk` (PostgreSQL) ;
- fusion des deux listes en Python (ex. RRF), puis relecture des passages dans la vue
  `v_searchable_chunk` (rôle `smartcampus_rag_reader`) : seule cette vue dit ce qui est citable.

Le calcul des embeddings, le découpage et l'outil `search_documents` sont **à remplir par E4**.
