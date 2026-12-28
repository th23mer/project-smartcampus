# Fine-tuning QLoRA de Qwen3-8B (Kaggle)

But : que le modèle **comprenne le français, la derja et l'Arabizi** et **réponde toujours en français**, en appelant les bons outils de l'agent (décision de Thamer du 23/12/2026). Méthode de l'atelier 4 du cours : SFT avec le contexte masqué (`-100`), LoRA/QLoRA avec PEFT, train / validation / test, comparaison avant / après.

Modèle pris sur étagère : `Qwen/Qwen3-8B` (déjà retenu dans `context/03-decisions.md`) ; on n'entraîne que l'adaptateur LoRA.

## Travail à plusieurs sur la branche `feat/lora-qwen3-8b-kaggle`

Branche **partagée** et séparée de `main`, tenue alignée sur `main` pendant tout le travail.

1. **En début de séance**, et après chaque pull request fusionnée dans `main` : `bash ml/lora_qwen3_8b/sync_main.sh`. Il récupère le travail des autres, fusionne `origin/main` et lance `check_alignment.py`.
2. **Fusion, jamais de rebase** de commits déjà poussés, **jamais de push forcé** (`AGENTS.md`). Petits commits, poussés souvent.
3. **Le notebook ne se modifie pas à la main** : on modifie `train_lora_kaggle.py`, puis `python ml/lora_qwen3_8b/build_notebook.py`. En cas de conflit sur le `.ipynb`, on résout la source et on régénère.
4. **Quand `main` change un outil ou la consigne de l'agent**, `check_alignment.py` le signale : réexporter `agent_spec.json` (étape 1 ci-dessous), commiter, et relancer l'essai rapide. Sinon le modèle apprend un format qui n'existe plus.
5. **Pour éviter les conflits**, chacun travaille dans ses propres fichiers (par exemple un fichier de données par personne, fusionnés au moment de l'envoi sur Kaggle).
6. **Retour dans `main`** par une pull request : `sync_main.sh`, tests et lint du backend, `context/05-avancement.md` mis à jour.

## Fichiers

| Fichier | Rôle |
|---|---|
| `train_lora_kaggle.py` | **source** du notebook (format « percent ») : c'est lui qu'on modifie |
| `SmartCampus_Qwen3_8B_LoRA_kaggle.ipynb` | notebook à importer dans Kaggle, généré par `build_notebook.py` |
| `export_agent_spec.py` | exporte du code de l'agent la consigne système et les schémas des outils → `data/agent_spec.json` |
| `check_alignment.py` | contrôle l'alignement : retard sur `main`, `agent_spec.json` périmé, notebook non régénéré, exemples invalides |
| `sync_main.sh` | synchronise la branche partagée avec le travail de l'équipe et avec `main` |
| `validate_dataset.py` | contrôle un jeu de données en local, sans dépendance |
| `data/agent_spec.json` | consigne + 7 outils de lecture, exportés au commit `ac7fa9c` |
| `data/exemples_format.jsonl` | 10 exemples **fictifs** qui montrent le format et servent à l'essai rapide (`smoke_test`) ; ce n'est pas un jeu d'entraînement |

## Étapes

1. **Exporter la consigne et les outils** (à refaire après tout changement d'outil ou de consigne, sinon le modèle apprend un format périmé) : dans `backend/`, `uv run python ../ml/lora_qwen3_8b/export_agent_spec.py`.
2. **Écrire le jeu de données** (format ci-dessous) dans `train.jsonl`, `val.jsonl`, `test.jsonl`, puis `python ml/lora_qwen3_8b/validate_dataset.py train.jsonl val.jsonl test.jsonl`. Ces fichiers ne vont **pas** dans le dépôt public tant qu'ils n'ont pas été relus (aucune donnée personnelle réelle).
3. **Créer un jeu de données Kaggle privé** (*Datasets → New Dataset*) avec `agent_spec.json`, `exemples_format.jsonl` et les trois fichiers.
4. **Importer le notebook** (*Create → Notebook → File → Import Notebook*), puis *Settings* : accélérateur **GPU T4**, **Internet activé** (compte vérifié par téléphone). *Add Input* : le jeu de données.
5. **Essai rapide** avec `smoke_test=True` (réglage par défaut) : vérifie le chargement, le gabarit, le masquage, 5 pas d'entraînement et l'évaluation sur 2 exemples.
6. **Vrai run** : `smoke_test=False`, puis *Save Version → Save & Run All* (tourne sans navigateur). Durée et mémoire réelles : affichées par le notebook et dans `run_info.json`.
7. **Récupérer** `adapter/`, les `metrics_*.csv`, `predictions_*.jsonl`, `loss.png` dans l'onglet *Output*. Pour reprendre un run coupé : ajouter la sortie précédente en entrée et mettre le chemin du checkpoint dans `resume_from`.
8. **Servir** : llama-server avec **Qwen3-8B** en GGUF et l'adaptateur converti (partie 8 du notebook, `export_gguf=True`) : `llama-server -m Qwen3-8B-Q4_K_M.gguf --lora smartcampus-lora-f16.gguf --jinja --reasoning-budget 0 …`. Le backend ne change pas.

## Format d'un exemple (une ligne JSON)

```json
{"id": "ex-01", "task": "tool_call", "lang": "arabizi", "source": "humain", "split": "train", "today": "2026-12-23",
 "messages": [
   {"role": "user", "content": "9adech les frais mta3 licence informatique l 3am 2026-2027 ?"},
   {"role": "assistant", "content": "", "tool_calls": [{"type": "function", "function": {"name": "get_fees", "arguments": {"programme_name": "licence informatique", "academic_year": "2026-2027"}}}]}
 ]}
```

- La **consigne système n'est pas dans l'exemple** : le notebook l'ajoute depuis `agent_spec.json` (avec `today`), avec les outils.
- Le **dernier message** est la réponse que le modèle apprend ; tout ce qui précède est du contexte masqué.
- `split` est facultatif si les fichiers s'appellent `train/val/test.jsonl`.

| Champ | Valeurs |
|---|---|
| `task` | `tool_call` (appeler le bon outil), `clarify` (demander l'information manquante), `grounded_answer` (répondre à partir du résultat d'un outil), `choice` (choisir une valeur dans une liste, avec `"prompt": "extraction"`), `fallback` (hors sujet, non publié, incompris) |
| `lang` | langue **du candidat** : `fr`, `derja` (lettres arabes), `arabizi`, `mix` |
| `source` | `humain` (écrit par l'équipe), `augmente` (variante produite par un LLM puis relue), `exemple_fictif` |

## Conventions des réponses attendues

- **Toujours en français**, plus simple quand le candidat écrit en derja ou en Arabizi.
- **Aucun fait inventé** : chiffres, dates et conditions viennent seulement d'un résultat d'outil présent dans le contexte, recopiés tels quels. Une question de précision ne propose pas d'exemple de valeur.
- Les **résultats d'outils** des exemples `grounded_answer` doivent être produits par les **vrais outils** (catalogue officiel), pas écrits à la main. Ceux de `exemples_format.jsonl` ont une forme simplifiée.
- Formation désignée par `programme_name` tant que le candidat ne cite pas de code (consigne de l'agent).
- Le **test** est écrit **à la main par l'équipe** (`source: "humain"`), jamais généré, et ne recoupe pas l'entraînement (le notebook et le validateur le vérifient).
- Équilibre visé : environ un quart par langue, toutes les tâches dans chaque langue.

## Mesures (par langue et par tâche, base puis LoRA)

Appel d'outil : JSON valide, bon outil, arguments exacts, arguments souples. Texte : aucun outil à tort, **réponse en français**, **chiffres fidèles** (tout chiffre de la réponse est dans le contexte), chrF, ROUGE-L. Choix : bonne valeur. Latence.

## Ce que le contrôle local a vérifié (23/12/2026, sans GPU)

Avec le vrai tokenizer de Qwen3-8B : gabarit sans raisonnement, masquage (contexte ~4 770 jetons masqués, réponse seule apprise), et mesures sur des sorties parfaites (toutes à 1 ou 100) et sur des cas négatifs (Arabizi, derja, chiffre inventé, mauvaise année). **Pas encore vérifié** : chargement du modèle, mémoire et durée sur T4, conversion GGUF. C'est le rôle de l'essai rapide.

## Points de mémoire

Chaque appel de l'agent envoie ~4 750 jetons avant la conversation (`check_eligibility` seul : 1 424). D'où `max_seq_len=6144` et une perte calculée seulement sur les jetons de la réponse : les logits complets (longueur × 152 000 mots) ne tiendraient pas confortablement sur un T4.
