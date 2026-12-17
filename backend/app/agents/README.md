# `app/agents/` — agent unique + scénarios guidés (ADR-07, LangGraph)

Décision : `sprints/sprint-2-services-ia/docs-src/ADR-07-agent-unique-scenarios.md`.
Règle : **le code d'abord, le LLM quand il le faut**. Schéma : `docs/agent-graph.mmd`
(régénéré par `uv run python scripts/export_agent_graph.py`).

## Fichiers

| Fichier | Rôle |
|---|---|
| `graph.py` | Graphe : `START → route → action / <scénario> / agent ⇄ tools / fallback`. `run_turn()` reprend un scénario en attente (`Command(resume=...)`) ou démarre un nouveau tour. |
| `routing.py` | Routeur en code pur : bouton → scénario ou action ; intention évidente (motifs FR + derja / Arabizi) → scénario ; sinon agent. |
| `agent_loop.py` | Nœuds `agent` (LLM + outils de lecture), `tools`, `fallback`, `action`. Limites `agent_max_steps` (5) et `agent_timeout_s` (45 s), `config/app.yaml`. |
| `tools_registry.py` | Registre unifié des outils (lecture / écriture / officiel), validation Pydantic, contexte de l'appelant injecté, droits. |
| `scenarios/base.py` | Déclaration commune (`Scenario`, `Step`, `Choice`), analyseurs déterministes, extraction LLM, construction du sous-graphe. |
| `scenarios/preregistration.py` | Scénario complet (SA-74). |
| `scenarios/skeletons.py` | `appointment`, `interview_mcq`, `equivalence` déclarés, `available=False`. |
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
  modèle Pydantic `extra="forbid"`, `access`, `kind`, `display_label`, `run(ctx, params)`).
  Le contexte (`ctx.user`, `ctx.conversation_id`, `ctx.today`) vient du code ; ne jamais mettre
  d'identité dans le schéma d'entrée. Seuls les outils `read` sont montrés au LLM.
- **Sélection d'outils (SA-62)** : `llm_tools()` renvoie tout le registre de lecture ; filtrer ici
  (par intention, par rôle) si le petit modèle se trompe.
- **Sécurité (SA-63)** : les gardes sont dans `execute_tool` (outil inconnu, classe, droits,
  validation) et `agent_loop.tools_node` (une seule erreur d'appel tolérée, puis `fallback`).
  Le garde-fou d'entrée et le contrôle de sortie (SA-4 §4.3) se branchent comme nœuds avant
  `route` et après `agent`. Le vérificateur de chiffres n'existe pas encore.
- Journal : chaque étape devient une ligne `agent_action_log` (`llm_call`, `tool_call`,
  `guardrail` ; la décision du routeur est une ligne `guardrail` de l'agent `router`).

## Pour les propriétaires des scénarios (Yosr SA-75/76 et SA-78–80, Mariem SA-70–72)

1. Écrire les questions dans `backend/prompts/scenarios/<code>/<étape>.txt` (champs `{nom}` =
   valeurs déjà collectées, `{<étape>_label}` = libellé choisi).
2. Pour chaque `Step` : `choices` (boutons calculés par le code), `parse_text` (déterministe :
   `parse_choice`, `parse_yes_no`, `parse_level`, `parse_academic_year` ou le vôtre), `confirm=True`
   sur l'étape de confirmation, `stop_on` pour une réponse qui termine la démarche. Prévoir
   `<étape>_empty.txt` (aucun choix possible).
3. Ajouter l'outil d'écriture (`access="write"`, ou `"official"` pour une demande de validation
   humaine) dans `tools_registry.py` et l'appeler dans `finish` avec `allow_write=True`.
4. Passer `available=True` et ajouter un test (voir `tests/api/test_agent_chat.py`).

Le LLM n'intervient dans un scénario que pour **choisir une valeur parmi les choix** quand la
réponse écrite est ambiguë (`extract_choice`, schéma JSON avec `enum`). Sans LLM, la question
est reposée. L'utilisateur sort d'un scénario par le bouton « Annuler » ou en écrivant « annuler ».
