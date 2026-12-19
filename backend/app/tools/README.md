# `app/tools/` — outils exposés à l'agent

Enveloppes typées des services, sans LLM. Elles sont déclarées dans `app/agents/tools_registry.py`
(seul registre), qui valide les arguments et injecte l'identité de l'appelant : l'agent n'a jamais
plus de droits que l'utilisateur servi.

| Fichier | Outils |
|---|---|
| `search_catalogue.py` | `search_catalogue`, `explore_paths_from` |
| `catalogue_tools.py` | `get_fees`, `get_admission_conditions`, `check_eligibility` |
| `orientation.py` | `recommend_orientation` (SA-66) |
