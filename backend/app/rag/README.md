# `app/rag/` — recherche documentaire (E4)

Découpage, embeddings, retriever hybride sur les `document_chunk` des versions publiées
(décisions C4/D-K) :

- branche **vectorielle** : Chroma (`vector_store.py`, décision du 2026-11-29, remplace pgvector).
  Chroma ne garde que les vecteurs, avec l'`id` PostgreSQL du passage ;
- branche **plein texte** : `tsvector` 'simple' de `document_chunk` (PostgreSQL) ;
- fusion des deux listes en Python (ex. RRF), puis relecture des passages dans la vue
  `v_searchable_chunk` (rôle `smartcampus_rag_reader`) : seule cette vue dit ce qui est citable.

## Indexation avec BGE-M3

Désactivée par défaut (`RAG_COMPONENTS=none`) : les documents attendent en file. Pour indexer, il
faut trois choses, dans n'importe quel ordre : les poids sur le disque, le modèle **actif en base**,
et `RAG_COMPONENTS=bge-m3` pour l'API **et** le worker.

Réglages figés dans `bge_m3.py` : `BAAI/bge-m3` à la révision
`5617a9f61b028005a4858fdac845db406aefb181`, ONNX sur CPU, 1024 dimensions, distance cosinus, capacité
de 8192 jetons, passages de 512 jetons au plus (jetons spéciaux compris).

**Mémoire** : les poids seuls occupent 2,27 Go. Docker Desktop réglé à 2 Go ne suffit pas. Prévoir
au moins 4 Go libres pour le worker, en plus des autres services (estimation, pas une mesure).
L'API charge aussi BGE-M3 au premier appel de `search_documents`, une fois par processus.
La surcharge Compose monte les mêmes poids en lecture seule dans les deux services.
La recherche exige `RAG_READER_DATABASE_URL` avec le rôle `smartcampus_rag_reader`.
Sans BGE-M3 ou sans ce lecteur, `search_documents` n'est pas proposé à l'agent (source
« pas disponible » dans l'admin). Les frais restent réservés à `get_fees` : les passages qui
énoncent un montant sont écartés en code avant d'être rendus au modèle.

### 1. Télécharger les quatre fichiers (2,28 Go)

Hors du dépôt, une seule fois :

```bash
export BGE_M3_ONNX_DIR="$HOME/modeles/bge-m3/onnx"
REVISION=5617a9f61b028005a4858fdac845db406aefb181
URL="https://huggingface.co/BAAI/bge-m3/resolve/$REVISION/onnx"
mkdir -p "$BGE_M3_ONNX_DIR"
curl -fL -o "$BGE_M3_ONNX_DIR/model.onnx" "$URL/model.onnx"
curl -fL -o "$BGE_M3_ONNX_DIR/Constant_7_attr__value" "$URL/Constant_7_attr__value"
curl -fL -o "$BGE_M3_ONNX_DIR/tokenizer.json" "$URL/tokenizer.json"
curl -fL -C - -o "$BGE_M3_ONNX_DIR/model.onnx_data" "$URL/model.onnx_data"   # relancer reprend
ls -l "$BGE_M3_ONNX_DIR"
```

| Fichier | Taille (octets) |
|---|---|
| `model.onnx` | 724 923 |
| `model.onnx_data` | 2 266 820 608 |
| `Constant_7_attr__value` | 65 552 |
| `tokenizer.json` | 17 082 821 |

Le worker vérifie les empreintes SHA-256 à chaque démarrage et s'arrête si un fichier diffère.

### 2. Avec Docker

Ajouter à `.env` (chemin absolu, sans `~` ni `$HOME`) :

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.bge-m3.yml
BGE_M3_ONNX_DIR=/home/moi/modeles/bge-m3/onnx
```

Laisser `RAG_COMPONENTS` tel quel dans `.env` : le second fichier Compose le règle pour l'API et le
worker. Puis :

```bash
make up                                  # recrée l'API et le worker
make migrate                             # si la base est neuve, puis make seed
make activate-bge-m3 ARGS=--dry-run      # montre les changements, n'écrit rien
make activate-bge-m3
make logs SERVICE=worker                 # « Composants conformes au modèle actif »
```

Au premier démarrage, le worker installe `onnxruntime` et `tokenizers` : il lui faut Internet.
`make worker-once` ne les installe pas : ne pas l'utiliser dans ce mode.

### 2 bis. Sans Docker pour l'API et le worker

PostgreSQL, Chroma et MinIO restent dans Docker. Dans `.env` :

```bash
RAG_COMPONENTS=bge-m3
BGE_M3_ONNX_DIR=/home/moi/modeles/bge-m3/onnx
```

```bash
docker compose up -d --wait db chroma minio
docker compose stop backend worker       # ils n'ont pas les poids dans ce mode
cd backend
uv sync --locked --extra bge-m3
uv run --locked --extra bge-m3 alembic upgrade head
uv run --locked --extra bge-m3 python scripts/activate_embedding_model.py --dry-run
uv run --locked --extra bge-m3 python scripts/activate_embedding_model.py
uv run --locked --extra bge-m3 uvicorn app.main:app --port 8000      # un terminal
uv run --locked --extra bge-m3 python -m app.jobs.worker             # un autre terminal
```

### 3. Premier document

Responsable IIT de développement (`make seed`), avec un PDF qui contient du texte :

```bash
API=http://localhost:8000/api/v1
H=(-H "X-Dev-User-Id: 5eed0000-0000-4000-8000-000000000001" -H "X-Dev-Roles: iit_academic_lead"
   -H "X-Dev-Institution-Id: 5eed0000-0000-4000-8000-000000001001")
curl -s -X POST "$API/staff/documents" "${H[@]}" -H "Idempotency-Key: $(uuidgen)" \
  -F "file=@guide.pdf;type=application/pdf" \
  -F 'metadata={"title":"Guide des admissions","doc_type":"official_guide"}'
curl -s "$API/staff/sync-jobs" "${H[@]}"     # status : queued, running, puis succeeded
```

`waiting_reason` dit pourquoi un document attend ; il est vide quand tout est en place. Une fois
`succeeded`, un responsable publie la version
(`POST /staff/documents/{document_id}/versions/{version_id}/publish`) : elle devient citable. Les
documents déposés avant l'activation partent seuls.

**Limite connue** : dans un fichier Word, les tableaux imbriqués, zones de texte, en-têtes et
modifications suivies sont ignorés **sans avertissement**. Relire ces documents, ou déposer un PDF.

### La commande d'activation

`scripts/activate_embedding_model.py` (`make activate-bge-m3`) lit les caractéristiques dans
`BgeM3Embedder`, sans charger les poids, et écrit en une transaction. Le rôle applicatif suffit : il
peut modifier `embedding_model` et y poser le verrou qui évite les activations simultanées.

| Situation | Effet |
|---|---|
| Première fois | ligne créée et activée ; les jobs en attente partent seuls |
| Déjà active | rien, sauf remettre en file une version restée sans job |
| Même nom et révision, autres caractéristiques | refus |
| Autre modèle actif | refus, sauf avec `--replace` |
| Indexation en cours pendant un changement de modèle | refus : attendre ou arrêter le worker |

Avec `--replace` (`make activate-bge-m3 ARGS=--replace`), les versions indexées avec l'ancien modèle
ne sont **plus citées** avant leur réindexation, mise en file une seule fois. Aucun document n'est
supprimé. Les anciens passages et vecteurs restent stockés, jamais cités ; ils disparaissent quand la
version est retirée.

### Revenir en arrière

- **Suspendre l'indexation** : avec Docker, retirer `COMPOSE_FILE` de `.env` puis `make up` ; sans
  Docker, `RAG_COMPONENTS=none` puis redémarrer. Les nouveaux documents attendent ; ceux déjà publiés
  restent citables.
- **Ne plus rien citer** : en plus, dans `make psql`,
  `UPDATE embedding_model SET is_active = false WHERE is_active;`. Relancer la commande d'activation
  rétablit tout, sans réindexer.

### Tester

Sans les poids : `pytest tests/jobs/test_activate_embedding_model.py`. Avec les poids, définir
`BGE_M3_ONNX_DIR` et les variables des services de test, puis
`uv run --locked --extra bge-m3 pytest -q tests/jobs/test_bge_m3_worker.py`. Ce test active le modèle
dans une transaction annulée sur la base de test et utilise un préfixe Chroma temporaire.

La collection Chroma des passages est `<préfixe>__chunks__BAAI-bge-m3__<révision>`. La clé d'un job
inclut le budget de jetons et la révision du tokenizer.

### Reclassement conditionnel de search_documents (SA-58)

Activer `RAG_BM25_ENABLED=true` dans l’environnement du backend pour reclasser les passages.
Par défaut, l’option est désactivée. Aucune réindexation n’est nécessaire.

Après le contrôle de citabilité et l’exclusion des montants, avant la limite de réponse,
BM25 utilise le texte intégral des candidats éligibles et la question (k1 = 1,5 et b = 0,75).
Les statistiques sont locales à cette liste, y compris les candidats supplémentaires
demandés par l’outil. La normalisation applique casefold, NFKD, suppression des accents,
découpage en mots Unicode et exclusion d’une liste fixe de mots vides français.

Un terme partagé suffit, sauf les sigles GLSI et ARSI du corpus de validation.
Ces deux sigles participent au calcul une fois le reclassement déclenché. Un mot générique
comme « semestre » peut donc suffire. Sans correspondance admissible ou à égalité de
scores BM25, l’ordre BGE-M3 est conservé.

Le champ public `score` reste la similarité vectorielle et peut ne plus être décroissant.
Un consommateur qui retrie par score annule le reclassement des passages retenus.
Les montants restent exclus et `withheld_score` reste leur meilleure similarité.

#### Résultats exploratoires

Avec les paramètres habituels de `search_documents`, sur les formulations ayant une
réponse dans le corpus, le nombre de passages pertinents au rang 1 passe de 9/12 à
11/12 sur SA-57 et de 3/5 à 4/5 sur V01–V06. Le top-2 reste inchangé dans les deux
jeux (12/12 et 5/5). Ces mesures portent sur la recherche documentaire seule.
La validation de bout en bout du chat combinant SA-55 et SA-58 reste à faire.
