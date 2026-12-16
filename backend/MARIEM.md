# Parcours candidat • SA-64 et SA-69

Branche feat/mariem-orientation-equivalence basée sur 7dd6ffc. SA-70 est réimplémenté à partir des modèles de main. Comparer avec toute branche personnelle avant fusion. Aucune migration supplémentaire. Aucun changement aux services de préinscription ou de rendez-vous.

## Recette Swagger à réaliser avec PostgreSQL

Dans /docs, utiliser un compte candidat authentifié et renseigner son profil via PUT /api/v1/candidates/me/profile. Choisir des centres d'intérêt présents au catalogue.

1. GET /api/v1/orientation/recommendations?academic_year=2026-2027. Vérifier les formations, sources, termes et critères indicatifs de première année. Au plus dix recherches, cinq propositions. Le registre de consultation est dans app/tools/orientation_config.py. Le branchement au dialogue LLM reste à valider avec l'équipe.
2. Relever l'UUID d'un cursus ingénieur publié contenant des matières obligatoires en première année. POST /api/v1/equivalences avec un UUID neuf dans Idempotency-Key. Exemple à adapter

```json
{"target_curriculum_id":"00000000-0000-0000-0000-000000000000","target_level":1,"origin_institution_name":"Institut exemple","origin_programme_label":"Licence informatique","items":[{"origin_subject_label":"Algorithmique 1","origin_credits":5,"origin_hours":42,"origin_grade":14}]}
```

3. GET /api/v1/equivalences/{key} avec l'id créé. Vérifier le refus avec un autre candidat.
4. POST /api/v1/equivalences/{key}/comparison puis /report avec le même corps, soit {}, soit {"UUID-de-la-ligne":{"content":"tri et récursivité","skills":"analyser la complexité"}}. Les compléments sont temporaires. Le rapport texte ne modifie aucune décision.
5. Enregistrer les captures des réponses réelles. Ne pas diffuser de jeton ou de données personnelles.

## Hypothèses à confirmer

Année cible seule, hors options. Jaccard sur intitulé, contenu et compétences (poids 4, 3, 3), ratios plafonnés pour heures et crédits (1 chacun). Champs indisponibles exclus. Appariement glouton unique dès 45 %, équivalence proposée dès 80 %. Moyenne sur le cursus cible, zéro en cas d'absence. Les synonymes peuvent être manqués et un intitulé seul peut suffire. Seuils à valider pédagogiquement. Aucun avis officiel automatique.

## Tests depuis backend

```sh
uv sync --frozen
uv run python -m pytest -q tests/test_mariem.py
uv run python -m pytest -q -m "not db"
```

La validation PostgreSQL et la recette Swagger authentifiée restent à faire sur l'environnement de test du groupe.

## SA-70 retrouvé • parcours PDF

La migration originale 0007_sa70_corrections suit 0006_refresh_token et ajoute candidate_attachment.equivalence_corrections (JSONB). Sur une base déjà en 0007, vérifier que la colonne existe. Ne pas réécrire la version Alembic. Les fichiers locaux de l'ancien clone ne sont pas transférés par Git.

Sous /api/v1 avec un compte candidat et son profil

1. POST /equivalence-requests avec les quatre champs du dossier manuel, sans items. Garder id.
2. POST /equivalence-requests/{request_id}/attachments avec grade_transcript et un PDF texte. Exemple de ligne « Algorithmique 1 - 14,5/20 - 5 ECTS ». Pas d'OCR des scans.
3. GET /equivalence-requests/{request_id}/attachments/{attachment_id}/extraction. Vérifier les lignes reconnues et les autres.
4. PUT /equivalence-requests/{request_id}/attachments/{attachment_id}/corrections avec les matières complètes confirmées, même sans changement.

```json
{"subjects":[{"subject":"Algorithmique 1","grade_out_of_20":14.5,"credits":5,"hours":42}]}
```

5. GET /equivalences/{key} avec le même identifiant de dossier, puis les opérations comparison et report. Les matières saisies manuellement ont priorité si présentes. Sinon, les lignes sont dérivées du relevé corrigé sans dupliquer les données. Les descriptifs PDF ne sont pas associés automatiquement. Utiliser details par identifiant pour ajouter les contenus et compétences.
