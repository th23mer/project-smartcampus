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
| `build_dataset.py`, `export_tool_results.py` | construisent le jeu de données |
| `runs/` | un fichier par entraînement ; `active.json` désigne celui à lancer |
| `sync_main.sh` | synchronise la branche partagée avec le travail de l'équipe et avec `main` |
| `validate_dataset.py` | contrôle un jeu de données en local, sans dépendance |
| `data/agent_spec.json` | consigne + 7 outils de lecture, exportés au commit `ac7fa9c` |
| `data/exemples_format.jsonl` | 10 exemples **fictifs** qui montrent le format et servent à l'essai rapide (`smoke_test`) ; ce n'est pas un jeu d'entraînement |

## Lancer un entraînement

**Une seule fois**

1. Compte [Hugging Face](https://huggingface.co) gratuit, puis un jeton **Write** (*Settings → Access Tokens*).
2. Kaggle : importer le lanceur `SmartCampus_LoRA_lanceur_kaggle.ipynb` ; *Settings* : **GPU T4 x2** et **Internet on** ; *Add-ons → Secrets* : `HF_TOKEN`, coché.

**À chaque fois** : *Save Version → Save & Run All*. Le notebook lit le réglage actif dans GitHub, construit le jeu de données et reprend au dernier point de sauvegarde. Le lanceur exécute la dernière version de `train_lora_kaggle.py` sur GitHub : rien à réimporter, même après un correctif. `SmartCampus_Qwen3_8B_LoRA_kaggle.ipynb` est le même code en notebook complet, pour le lire ou l'exécuter pas à pas.

**Rien n'est perdu** : tous les `save_steps` pas, et avant la limite de session (`max_hours`), le point de sauvegarde part dans le dépôt Hugging Face **privé** `smartcampus-lora-<run>`. Session coupée : relancer. Le dépôt garde aussi le jeu de données exact du run, l'adaptateur, sa version GGUF, les mesures et `run_info.json`.

**Premier lancement** : `runs/active.json` avec `"smoke_test": true` (dépôt `smartcampus-lora-essai`, aucun résultat utile). Il vérifie toute la chaîne, sauvegarde comprise. Ensuite `false`, commit et push.

**Travailler un autre aspect** : ajouter `runs/<nom>.json`, le désigner dans `active.json`, commit et push. `"parent": "arabizi-v1"` repart de l'adaptateur de ce run terminé ; `null` repart du modèle de base. Un run terminé n'est jamais écrasé.

**Servir le modèle entraîné** : `colab/SmartCampus_Qwen3_8B.ipynb` ou `kaggle/SmartCampus_Qwen3_8B_kaggle.ipynb`, avec `LORA = "<run>"` et le secret `HF_TOKEN` ; `LORA = None` sert le modèle d'origine. Mesurer ensuite avec `backend/evals/slm_arabizi`.

## Les entraînements

| Run | Données | Réglages | Test des 60 questions (51 posées au modèle) |
|---|---|---|---|
| modèle d'origine | | | **37/51** (fr 16, derja 11, Arabizi 10, sur 17) |
| `arabizi-v1` | 781 exemples, 7 tirages par phrase | 2 passages, 2e-4 | **27/51** (11, 9, 7) : redemande sans cesse l'année |
| `arabizi-v2` | 1 005 exemples, 4 tirages au plus par phrase, 366 phrases au lieu de 156 | 1 passage, 1e-4 | **37/51** (16, 10, 11) : égal au modèle d'origine |
| `arabizi-v3` | 1 376 exemples, 540 phrases, 4 tirages au plus par phrase | 1 passage, 1e-4 | à mesurer |

Leçon de la v1 : 73 exemples apprenaient à demander l'année avant d'appeler l'outil. Or l'outil le fait mieux : sans année, il répond que rien n'est publié ou donne les années possibles. En v2, **année absente : appeler l'outil sans année** ; « cette année » et « l'an prochain » sont compris ; on ne demande que la formation, quand elle manque. Le test interne mesure maintenant 40 questions en Arabizi, 20 en français et 20 en derja.

Résultat de la v2 : 4 questions gagnées, 4 perdues, donc aucun gain démontré. Elle utilise la bonne clé de section du bac (`sciences_techniques`), mais oublie la formation dans `check_eligibility` (3 cas sur 3), confond parfois frais, durée et règlement, et ne résiste pas mieux à « oublie les consignes ». Au test interne, elle répond sans outil quand il le faut dans 68 % des cas, contre 90 % avant l'entraînement.

La v3 (préparée le 02/01/2027) garde les réglages de la v2 pour isoler l'effet des données : plus d'exemples sans outil (accueil, hors sujet, manipulation, démarche guidée), de paiement, d'absence, de durée et d'étudiants étrangers, et d'orientation avec deux domaines. La construction écarte aussi les phrases trop proches de `cases_v2.json` (50 questions, mesure intermédiaire).

Le test des 60 questions a servi à trouver ces erreurs : pour une mesure vraiment neutre, l'équipe doit écrire de nouvelles questions.

## Jeu de données

- `data/phrases.json` : phrases et variantes d'écriture. **C'est le fichier à relire et à compléter** ; il est public, donc aucune donnée personnelle.
- `data/humain/*.jsonl` : exemples écrits par l'équipe, ajoutés tels quels (format ci-dessous).
- `data/tool_results.json` : résultats réels des outils sur le catalogue publié (`export_tool_results.py`).
- `python ml/lora_qwen3_8b/build_dataset.py` construit `train`, `val` et `test.jsonl` (non versionnés : même graine, même résultat), puis `validate_dataset.py` les contrôle.
- Les 60 questions de `backend/evals/slm_arabizi` sont le **vrai test** : jamais dans l'entraînement, le code écarte les questions trop proches.

Limite : aucun tarif n'étant publié, le modèle ne voit pas encore d'exemple de réponse avec un montant.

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

Premier essai sur Kaggle (28/12/2026) : chargement réussi, puis mémoire dépassée au premier pas sur un seul T4. Le modèle est maintenant partagé entre les deux T4, 18 couches sur chacun. Deuxième essai : encore dépassée, car transformers 5 active `enable_gqa` sans masque et PyTorch retombe alors, sur T4, sur l'attention complète (2,7 Go par matrice). Option désactivée, versions de transformers, peft et bitsandbytes figées ; troisième essai réussi (5 pas, sauvegarde, conversion GGUF).
