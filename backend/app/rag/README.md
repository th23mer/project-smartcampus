# `app/rag/` — recherche documentaire (E4)

Découpage, embeddings, retriever hybride sur les `document_chunk` des versions publiées
(décisions C4/D-K) :

- branche **vectorielle** : Chroma (`vector_store.py`, décision du 2026-11-29, remplace pgvector).
  Chroma ne garde que les vecteurs, avec l'`id` PostgreSQL du passage ;
- branche **plein texte** : `tsvector` 'simple' de `document_chunk` (PostgreSQL) ;
- fusion des deux listes en Python (ex. RRF), puis relecture des passages dans la vue
  `v_searchable_chunk` (rôle `smartcampus_rag_reader`) : seule cette vue dit ce qui est citable.

## Indexation locale

Par défaut, `RAG_COMPONENTS=none` laisse les indexations en file. Pour activer la chaîne
PDF/DOCX, définir `RAG_COMPONENTS=bge-m3` sur l'API et le worker. Le découpeur compte
512 jetons au maximum par passage, jetons spéciaux compris. La clé du job inclut le budget
et la révision du tokenizer.

Le worker attend `BGE_M3_ONNX_DIR` pointant vers le dossier `onnx/` de `BAAI/bge-m3`
à la révision `5617a9f61b028005a4858fdac845db406aefb181`. Les quatre fichiers requis
et leurs empreintes SHA-256 sont dans `bge_m3.py`. Le chargement est local.
Depuis `backend/`, utiliser `uv run --locked --extra bge-m3 python -m app.jobs.worker`.
Avec Docker Compose, définir le chemin absolu sur l'hôte et ajouter
`-f docker-compose.yml -f docker-compose.bge-m3.yml` à la commande Compose.

La configuration ne modifie aucune ligne de `embedding_model`. Le modèle actif doit
correspondre au nom et à la révision ci-dessus, avec 1024 dimensions, distance cosinus
et capacité de 8192 jetons. La collection des passages est
`<préfixe>__chunks__BAAI-bge-m3__<révision>`.

Pour tester, définir seulement le chemin des poids et les variables des services de test,
puis lancer `uv run --locked --extra bge-m3 pytest -q tests/jobs/test_bge_m3_worker.py`.
Le test du worker active le modèle dans une transaction annulée sur la base de test et
utilise un préfixe Chroma temporaire.
