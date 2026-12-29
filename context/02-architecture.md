# L'architecture

> État au 20/12/2026. Détail de l'agent : `backend/app/agents/README.md`.

## Vue d'ensemble
Monolithe modulaire : un backend FastAPI et un worker du même code. Schéma imprimable : [`docs/architecture.pdf`](../docs/architecture.pdf).

![Schéma de l'architecture](../docs/architecture.png)

```
Next.js ── REST /api/v1 ──► FastAPI
                             ├─ services déterministes (catalogue, frais, dossiers, documents, auth)
                             └─ couche agentique (graphe LangGraph → outils → services)
PostgreSQL 16 : vérité, file de jobs, état du graphe      Chroma : vecteurs seulement
MinIO (S3) : fichiers      LLM : Qwen3 sur Colab (llama-server, API Chat Completions)
Worker : indexation, équivalences (FOR UPDATE SKIP LOCKED)
```

## Invariants (ne pas casser)
1. **Le LLM ne calcule jamais** un montant, une date, une éligibilité, un créneau, un droit ou un statut. Le code le fait, exposé comme outil.
2. **Officiel ou rien** : l'agent ne lit que du publié et valide à la date du jour. Sinon il le dit et propose un contact humain.
3. **Les tarifs passent par `get_fees`, jamais par le RAG.** L'année universitaire est obligatoire ; si elle manque, l'agent la demande.
4. **L'humain décide** : admission, orientation officielle, équivalence, publication.
5. **Le code d'abord** : pas d'appel au LLM si la réponse est évidente ou déterminable par le code.
6. **Aucune donnée simulée dans l'application.** Sans modèle, on attend et on l'affiche. Les doublures du LLM et de l'embedder vivent sous `backend/tests/`.
7. **Aucune écriture par la boucle libre de l'agent** : elle passe par un scénario, après confirmation explicite (bouton ou « oui » écrit sans ambiguïté, jamais interprétée par le LLM). `execute_tool` refuse toute écriture sans `Confirmation` valide (SA-63).
8. **L'identité de l'appelant vient du code**, jamais d'un argument fourni par le LLM.
9. **PostgreSQL fait foi** ; Chroma est une copie reconstruite. La vue `v_searchable_chunk` décide de ce qui est citable.
10. **Prompts = fichiers versionnés** dans `backend/prompts/`, jamais en dur.

## L'agent (ADR-07)
Un seul agent et quatre scénarios guidés dans un graphe LangGraph, avec l'état de chaque conversation dans PostgreSQL.

| Route | LLM | Quand |
|---|---|---|
| `action` | non | clic sur un bouton (vérifié : il doit venir du dernier message de l'assistant) |
| `intent` | non | demande évidente reconnue par motifs (français, derja, Arabizi) |
| `scenario_code` | non | réponse comprise par le code dans un scénario |
| `scenario_llm` | court | réponse ambiguë : le LLM choisit dans une liste |
| `agent` | oui | question libre : agent ⇄ outils, 5 étapes et 45 s au plus |
| `fallback` | non | texte fixe + contact humain |

| Scénario | État |
|---|---|
| `preregistration` | actif (SA-74) |
| `appointment` | actif (SA-76) |
| `interview_mcq` | actif (SA-79) : test de 12 questions validées, sans LLM. À la remise, le worker prépare le rapport (SA-80, `app/services/qcm_reports/`) : le code corrige et note, le LLM analyse les réponses ouvertes et rédige ; un responsable valide, puis l'entretien est réservable |
| `equivalence` | squelette ; l'API SA-70 à 72 existe |

- **Registre unique** des outils : `backend/app/agents/tools_registry.py`. Lecture : `search_catalogue`, `explore_paths_from`, `get_fees`, `get_admission_conditions`, `check_eligibility`, `recommend_orientation`. Écriture : `create_preregistration`, `book_appointment`, `start_interview_mcq`. Le LLM ne voit que la lecture.
- **Sécurité des actions (SA-63)** : rôles autorisés vérifiés avant chaque exécution ; appel identique jamais rejoué dans un tour, 4 appels par outil et par tour (les outils lisent une formation à la fois) ; 3 tentatives d'écriture par outil et par heure ; 60 tours traités par le LLM par candidat sur 24 h. Valeurs dans `config/app.yaml`.
- L'admin plateforme active ou coupe outils et sources en base (SA-67) ; il ne peut pas en créer.
- Chaque étape est tracée dans `agent_action_log`.
- **Cartes sources** : `citations.py` relève les sources officielles dans les résultats des outils (S1 à S8).
- LLM absent : 503 ou 504, message du candidat conservé, texte fixe et boutons.

## Documents et RAG
Dépôt (PDF / DOCX) → MinIO → `job` + `sync_job` dans la même transaction → worker : extraire, découper, vectoriser → publication humaine → citable.

- Indexation dès le dépôt ; publication refusée tant que la version n'est pas indexée (`409 NOT_INDEXED_YET`).
- Les interfaces sont dans `backend/app/rag/pipeline.py`, le choix des composants dans `components.py`. L'extraction, le découpage et BGE-M3 (SA-44, SA-45) sont branchés mais **désactivés par défaut** (`RAG_COMPONENTS=none`) : les jobs attendent que le modèle soit activé (`backend/app/rag/README.md`).
- **Outil `search_documents`** (SA-53, source `official_documents`) : lit `v_searchable_chunk` avec le rôle `smartcampus_rag_reader`, filtre facultatif IIT / ISB (les documents sans établissement sont inclus dans chaque filtre). Proposé au LLM **seulement** si `RAG_COMPONENTS=bge-m3`, `BGE_M3_ONNX_DIR` et `RAG_READER_DATABASE_URL` sont définis ; sinon la source est « pas disponible » dans l'admin et l'appel est refusé (`TOOL_UNAVAILABLE`).
- **Aucun montant par le RAG** : le code écarte tout passage qui énonce un montant (monnaie, ou rubrique de frais chiffrée) et l'indique au modèle ; les frais passent par `get_fees`.
- L'API charge BGE-M3 (environ 2,3 Go) au **premier** appel de `search_documents`, une fois par processus ; la surcharge `docker-compose.bge-m3.yml` monte les poids dans `backend` et `worker`.
- **Réponses avec sources** (SA-55, `app/agents/grounding.py`) : `search_documents` rend un `score` (similarité cosinus) par passage ; un passage n'est transmis au LLM et cité que si ce score atteint `rag_min_similarity` (0,5, provisoire). Le seuil ne change pas l'ordre des passages, décidé par la recherche. Le contrôle de SA-54 vérifie ensuite les passages cités. Après toutes les recherches du tour, le code décide `grounding` : `grounded` (source officielle et réponse suffisante) ; `partial` (rien de fiable dans les documents, autre source officielle, réponse jugée insuffisante) ; `no_official_source` (aucun passage fiable ni autre source : réponse fixe et bouton « contacter un conseiller ») ; `not_applicable`. Une recherche en panne, ou des passages fiables écartés pour un montant, ne valent pas « aucune source ». Si un outil attend une précision du candidat, ou si seul un montant a été écarté, la question du LLM est gardée.
- **Lacunes** : la question d'une réponse `partial` ou `no_official_source`, nettoyée des données personnelles, est rangée dans `knowledge_gap` (exigé par la base pour `no_official_source`). L'API expose `grounding` (`{status, knowledge_gap_id}`) avec `citations` sur chaque réponse.

## Orientation et équivalences
- **Orientation** (SA-66) : code seul. Diplôme, notes et années viennent du dossier. Information manquante : questions, aucune recommandation. 3 formations au plus, résultat indicatif.
- **Équivalence** (SA-70 à 72) : le LLM extrait et le code vérifie que chaque valeur est dans le PDF ; le candidat confirme ; les embeddings proposent des paires ; le code calcule ; le LLM explique ; le staff décide. Poids et seuils dans `backend/config/app.yaml`, **à valider par l'équipe pédagogique**.

## Où est quoi
| Chemin | Rôle |
|---|---|
| `backend/app/api/v1/` | routes |
| `backend/app/services/` | règles métier |
| `backend/app/agents/`, `app/tools/` | graphe, scénarios, registre, outils |
| `backend/app/rag/`, `app/jobs/` | RAG, worker et tâches planifiables |
| `backend/app/models/`, `backend/alembic/versions/` | tables, migrations (0001 à 0015) |
| `backend/config/app.yaml` ; `.env` | réglages non secrets ; secrets |
| `backend/scripts/official_data/` | catalogue officiel relevé sur iit.tn et isb.tn |
| `frontend/src/app/` | espaces visiteur, candidat, staff (page Profil du candidat reliée à l'API ; autres pages candidat et staff : surtout des squelettes) |

Pile : Python 3.12, FastAPI, SQLAlchemy 2 async, Alembic, `uv`, LangGraph 1.3.3 ; Next.js, Tailwind, shadcn/ui ; Docker Compose. Lancement et tests : `README.md`.

## Provisoire : les en-têtes `X-Dev-*`
Le sélecteur de rôle du front est **retiré** (21/12) : tous les espaces passent par la connexion ; les comptes staff se créent avec `scripts/create_staff.py`. En dev et test, le backend accepte encore des en-têtes `X-Dev-*`, utilisés par les tests. Rien de nouveau ne doit en dépendre.

Reste à enlever :
- backend : `DevHeaderAuthBackend` dans `app/core/security.py`, le réglage dans `app/core/config.py`, `scripts/dev_accounts.py` et son appel dans `scripts/import_official.py` ;
- tests : passer des en-têtes `X-Dev-*` à de vrais jetons, supprimer `tests/verification/test_selecteur_de_role.py` ;
- `README.md` : les passages sur les en-têtes.

## Prévu, pas construit
Évaluation de la recherche documentaire (SA-58), vérificateur de chiffres, garde-fou d'entrée, flux SSE, détection de langue et repli par langue, audio (STT), relances et e-mails, LoRA tunisien / Arabizi, RLHF.
