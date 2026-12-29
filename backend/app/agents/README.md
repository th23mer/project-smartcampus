# `app/agents/` — agent unique + scénarios guidés (ADR-07, LangGraph)

Décision : ADR-07 (16/12/2026), un seul agent et quatre scénarios guidés, orchestrés avec LangGraph.
Règle : **le code d'abord, le LLM quand il le faut**. Schéma : `docs/agent-graph.mmd`
(régénéré par `uv run python scripts/export_agent_graph.py`).

## Fichiers

| Fichier | Rôle |
|---|---|
| `graph.py` | Graphe : `START → route → action / <scénario> / agent ⇄ tools / fallback`. `run_turn()` reprend un scénario en attente (`Command(resume=...)`) ou démarre un nouveau tour. |
| `routing.py` | Routeur en code pur : bouton → scénario ou action ; intention évidente (motifs FR + derja / Arabizi) → scénario ; sinon agent. |
| `agent_loop.py` | Nœuds `agent` (LLM + outils de lecture), `tools`, `fallback`, `action`. Limites `agent_max_steps` (5) et `agent_timeout_s` (45 s), appels répétés et tours par candidat (SA-63), `config/app.yaml`. |
| `tools_registry.py` | Registre unifié des outils (lecture / écriture / officiel) et de leurs sources, validation Pydantic, contexte de l'appelant injecté, rôles autorisés, `Confirmation` exigée pour écrire, tentatives d'écriture limitées, refus d'un outil désactivé. |
| `tool_admin.py` | Registre + interrupteurs en base pour l'admin plateforme (SA-67). |
| `scenarios/base.py` | Déclaration commune (`Scenario`, `Step`, `Choice`), analyseurs déterministes, extraction LLM, construction du sous-graphe. |
| `scenarios/preregistration.py` | Scénario complet (SA-74). |
| `scenarios/appointment.py` | Scénario complet (SA-76) : dossier → objet → créneau → confirmation, outil `book_appointment`. Entretien réservable après le QCM et la validation de son rapport (SA-80). |
| `scenarios/interview_mcq.py` | Test (QCM) passé dans le chat (SA-79) : consigne, « oui », 12 questions une par une, reprise ; sans LLM. |
| `scenarios/skeletons.py` | `equivalence` déclaré, `available=False`. |
| `citations.py` | Cartes sources (F1) : relevées par le code dans les résultats des outils, numérotées S1…S8. |
| `grounding.py` | Réponses fondées sur les documents (SA-55) : seuil `rag_min_similarity` sur le `score` des passages de `search_documents` (`tools_node`), puis fondement du tour (`grounded`, `partial`, `no_official_source`, `not_applicable`) ; sans aucune source officielle, une réponse fixe remplace le texte du LLM (`agent_node`). |
| `llm.py` | Client Chat Completions : `generate_reply` (historique) et `chat_with_tools` (outils, jetons, latence). |
| `state.py` | `AgentState` (persisté par le checkpointer) et `AgentContext` (contexte du tour, non persisté). |
| `prompts.py`, `actions.py` | Lecture des textes versionnés (`backend/prompts/`) ; fabrique des boutons. |

Branchement : `app/services/chat.py` → `GraphResponder` (toujours utilisé). État persistant :
checkpointer Postgres (`thread_id` = conversation, tables de la migration `0008`) ; sans
`DATABASE_URL` (tests), `MemorySaver`.

## Contrat d'API (chat)

- `MessageOut.route` : `action`, `scenario_code`, `scenario_llm`, `intent`, `agent`, `fallback`.
- `MessageOut.suggested_actions[]` : `{id, type, label, payload, requires_confirmation}`.
- Clic : `content = {"type": "action", "action_id": "...", "payload": {}}`. L'API vérifie que
  `action_id` figure dans le **dernier** message assistant (sinon 409 `CONFLICT`,
  `details.reason = "action_not_offered"`) et utilise l'action **enregistrée**.
- LLM absent ou en panne sur un chemin qui en a besoin : 503 / 504 inchangés (SA-5 §3.5).

## Pour Waddah (SA-61 / 62 / 63)

- **Ajouter un outil** : une entrée `ToolDef` dans `tools_registry.py` (nom, description FR,
  modèle Pydantic `extra="forbid"`, `access`, `kind`, `display_label`, `run(ctx, params)`,
  `allowed_roles` si l'outil n'est pas ouvert à tous, `source` pour un outil de lecture :
  `catalogue`, ou `official_documents` pour la recherche SA-53 ; `scenario` pour un outil
  d'écriture).
  Le contexte (`ctx.user`, `ctx.conversation_id`, `ctx.today`) vient du code ; ne jamais mettre
  d'identité dans le schéma d'entrée. Seuls les outils `read` sont montrés au LLM.
- **Sélection d'outils (SA-62)** : `llm_tools(availability)` renvoie les outils de lecture activés ; filtrer ici
  (par intention, par rôle) si le petit modèle se trompe.
- **Sécurité des actions (SA-63)** :
  - `execute_tool`, dans l'ordre : outil connu, activé, écriture couverte par une `Confirmation`
    valide, rôle de l'appelant dans `allowed_roles`, tentatives d'écriture sous la limite,
    arguments valides. Refus : `WRITE_REQUIRES_SCENARIO`, `CONFIRMATION_REQUIRED` (`reason` :
    `other_scenario`, `values_changed`, `expired`), `FORBIDDEN` (`account_required`,
    `role_not_allowed`), `RATE_LIMITED`.
  - **Confirmation explicite** : à l'étape `confirm=True`, seuls le bouton « oui » ou un « oui »
    écrit sans ambiguïté (`parse_explicit_yes_no`) confirment ; le LLM n'est jamais consulté.
    Le moteur crée alors une `Confirmation` (scénario, empreinte des valeurs récapitulées, heure),
    passée à `finish(ctx, data, confirmation)`. La boucle libre n'en a jamais.
  - **Appels répétés** (`agent_loop.tools_node`) : appel identique refusé (`DUPLICATE_CALL`),
    `agent_max_calls_per_tool` appels par outil et par tour (`TOOL_CALL_LIMIT`). Un appel
    identique compte comme erreur d'appel (une tolérée, puis `fallback`) ; un appel au-delà de la
    limite non, pour garder les résultats d'une comparaison.
  - **Limites dans le temps** : `agent_write_attempts_per_hour` tentatives d'écriture d'un outil
    par utilisateur ; `agent_candidate_turns_per_day` tours traités par le LLM par candidat
    (au-delà : réponse fixe, boutons et scénarios toujours utilisables). Compté dans
    `agent_action_log`.
  - Le garde-fou d'entrée et le contrôle de sortie (SA-4 §4.3) se branchent comme nœuds avant
    `route` et après `agent`. Le vérificateur de chiffres n'existe pas encore.
- Journal : chaque étape devient une ligne `agent_action_log` (`llm_call`, `tool_call`,
  `guardrail` ; la décision du routeur est une ligne `guardrail` de l'agent `router`).

## Orientation et tarifs (SA-65, SA-66)

- Formations, conditions, tarifs, éligibilité et passerelles passent par les outils du registre, qui
  ne lisent que le **publié et valide**. Les tarifs ne passent jamais par le RAG. Rien de publié :
  `published = false` et une consigne (`prompts/catalogue/`), jamais d'estimation.
- Résultat trop long pour le LLM (`tool_results.py`) : des éléments **entiers** sont retirés en fin
  de liste (`not_shown_count`) et les cartes sources ne citent que ce qu'il a reçu.
- `recommend_orientation` (candidat connecté) appelle `app/services/orientation.py`, comme
  `GET /orientation/recommendations`. Diplôme, notes et années d'études viennent **du dossier** ; le
  LLM ne transmet que le domaine, l'objectif et l'année cités dans la conversation.
- Études supérieures sans diplôme renseigné (`higher_diploma` du profil, « aucun » compris) : la
  question est posée avant toute recommandation.
- Information manquante : le code renvoie la question (`prompts/orientation/questions/`) et aucune
  recommandation. Résultat indicatif, non enregistré.

## Configuration par l'admin plateforme (SA-67)

- `GET /admin/agent-tools`, `PATCH /admin/agent-tools/{name}`, `PATCH /admin/agent-sources/{name}`
  (`If-Match` obligatoire), `GET /admin/agent-tools/history`.
- Tables `agent_tool_config` (aucune ligne = actif) et `agent_tool_config_history` (append-only).
- L'état est relu à chaque étape : il vaut dès le message suivant, pour la liste montrée au LLM
  **et** pour l'exécution (`TOOL_DISABLED`). Désactiver une source coupe tous ses outils.
- `ToolDef.depends_on` : un outil est coupé avec ceux dont il réutilise les données
  (`recommend_orientation`). `get_fees` coupé : l'orientation reste, sans aucun tarif, et le dit.
- `official_documents` est lue par `search_documents` (SA-53), proposé au LLM **seulement** si
  `RAG_COMPONENTS=bge-m3`, `BGE_M3_ONNX_DIR` et `RAG_READER_DATABASE_URL` sont définis
  (`ToolDef.is_configured`) ; sinon la source est « pas disponible » et l'appel est refusé
  (`TOOL_UNAVAILABLE`). Les passages qui énoncent un montant sont écartés en code : les frais
  passent seulement par `get_fees` (décision du 15/12).

## Pour les propriétaires des scénarios (Yosr SA-75/76 et SA-78–80, Mariem SA-70–72)

1. Écrire les questions dans `backend/prompts/scenarios/<code>/<étape>.txt` (champs `{nom}` =
   valeurs déjà collectées, `{<étape>_label}` = libellé choisi).
2. Pour chaque `Step` : `choices` (boutons calculés par le code), `parse_text` (déterministe :
   `parse_choice`, `parse_yes_no`, `parse_level`, `parse_academic_year` ou le vôtre), `confirm=True`
   sur l'étape de confirmation, `stop_on` pour une réponse qui termine la démarche. Prévoir
   `<étape>_empty.txt` (aucun choix possible).
3. Ajouter l'outil d'écriture (`access="write"`, ou `"official"` pour une demande de validation
   humaine, avec `scenario="<code>"` et `allowed_roles`) dans `tools_registry.py`. Le scénario
   doit avoir une étape `confirm=True` ; `finish(ctx, data, confirmation)` appelle l'outil avec
   `confirmation=confirmation, confirmed_values=data`. Sans confirmation, l'écriture est refusée.
4. Passer `available=True` et ajouter un test (voir `tests/api/test_agent_chat.py`).

Le LLM n'intervient dans un scénario que pour **choisir une valeur parmi les choix** quand la
réponse écrite est ambiguë (`extract_choice`, schéma JSON avec `enum`). Sans LLM, l'indisponibilité est
annoncée et la question est reposée. L'utilisateur sort d'un scénario par le bouton « Annuler » ou en écrivant « annuler ».