# Décisions en vigueur

> Sauf mention contraire, décisions de Thamer. Année : 2026. Détail de conception : `04-registre-conception.md`.

## Projet et méthode
| Date | Décision | Pourquoi |
|---|---|---|
| 15/11 | On suit le backlog officiel ; la créativité vient en plus | périmètre commun |
| 16/11 | Un agent par tâche, documents en français | choix de Thamer |
| 19/12 | **Récupérer le code, créer une branche, jamais de push sur `main`** ; pull request pour fusionner | éviter le travail en double |
| 19/12 | L'auteur d'un commit est le membre de l'équipe, jamais un outil | choix de Thamer |
| 19/12 | Sélecteur de rôle et en-têtes `X-Dev-*` gardés **provisoirement**, à retirer dès que la connexion couvre tous les rôles (liste dans `02-architecture.md`) | parcourir les espaces pendant le développement |
| 18/12 | **Pas de données fictives, de mocks ni de raccourcis dans l'application** ; tests sur de vrais services, doublures pour le LLM et l'embedder seulement | voir « Modèles et données » |

## Agent et LLM
| Date | Décision | Pourquoi |
|---|---|---|
| 16/12 | **Un agent + 4 scénarios guidés** ([ADR-07](06-adr-07-architecture-agentique.md)) | petit modèle : moins d'appels, plus fiable |
| 16/12 | **LangGraph**, état dans PostgreSQL | reprise des démarches, schéma du graphe montrable |
| 16/12 | **Le code d'abord, le LLM quand il le faut** | fiabilité, latence, pannes |
| 19/12 | **Un seul agent gardé : `graph.py`** (scénarios guidés, boutons, état conservé, réglages admin), avec les cartes sources, le nettoyage du raisonnement et l'heure réelle des étapes repris de SA-62 (Waddah) | deux agents avaient été écrits en parallèle |
| 19/12 | Cartes sources relevées **par le code** dans les résultats des outils, 8 au plus, données précises avant les fiches | le LLM n'invente pas de source |
| 15/12 | **Tarifs par un outil**, pas par le RAG | le LLM a transformé « 556 DT/9 mois » en « ~6 672 DT/an » |
| 15/12 | Modèle retenu par l'évaluation de Waddah : **Qwen3-14B** 4 bits ; repli Qwen3 4B sans GPU. Oussema a validé l'intégration avec **Qwen3-8B** : c'est un réglage (`LLM_MODEL`) | meilleur en Arabizi (12/15) et en repli (6/8) || 28/12 | **Essai de Qwen3-8B à la place de Qwen3-14B**, puis entraînement LoRA pour mieux comprendre l'Arabizi et la derja ; modèle par défaut de `make colab` et `make kaggle` (`MODEL=qwen3-14b` pour revenir). Choix final après comparaison sur les mêmes questions (`backend/evals/slm_arabizi`) | plus léger : moins de ressources, place pour l'entraînement |

| 15/12 | Décision de repli et messages de repli **dans le code** (langue détectée, seuil RAG) ; consigne explicite de langue de réponse | recommandation de Waddah ; pas encore construit |
| 16/12 | Hébergement du LLM : **Google Colab pour l'instant** (`colab/SmartCampus_Qwen3_14B.ipynb`, Qwen3-14B Q4_K_M) | pas de GPU utilisable dans le Student Pack |
| 20/12 | **Adresse fixe par ngrok** (compte gratuit, un par personne) et clé fixe, gardées dans `.env` et les secrets de Colab ; `make colab` fait le branchement. Cloudflare reste le secours sans compte | l'adresse et la clé changeaient à chaque session |
| 21/12 | **Kaggle en deuxième option** pour le LLM (notebook `kaggle/`, `make kaggle-setup` puis `make kaggle`), même adresse ngrok et même clé ; Colab reste l'option principale | quota gratuit de Colab épuisé sans prévenir ; Kaggle : environ 30 h de GPU par semaine |
| 16/11 | LLM indisponible : erreur + secours déterministe, aucun texte généré | ne rien inventer |
| 18/12 | Réglages des outils de l'agent en base, modifiables par l'admin plateforme seul | SA-67 |
| 20/12 | **Confirmation avant écriture** : bouton « oui » ou « oui » écrit sans ambiguïté ; le LLM n'interprète jamais une confirmation ; toute écriture exige une `Confirmation` liée au scénario, aux valeurs récapitulées et à un délai de 10 min (Waddah, SA-63, à valider en revue) | une réponse ambiguë interprétée « oui » par le LLM pouvait écrire |
| 20/12 | **Limites des appels** : appel identique jamais rejoué dans un tour, 4 appels par outil et par tour (les outils lisent une formation à la fois), 3 tentatives d'écriture par outil et par heure, 60 tours LLM par candidat sur 24 h ; réglables dans `config/app.yaml` (Waddah, SA-63, à valider en revue) | boucles du petit modèle, coût de Colab ; comptage dans `agent_action_log`, sans Redis |

## Entraînement (prévu)
| Date | Décision |
|---|---|
| 16/12 | RLHF **classique** : SFT → modèle de récompense → PPO. Passage à DPO / KTO possible s'il ne tient pas sur GPU gratuit : **prévenir Thamer avant** |
| 16/12 | Retours 👍/👎 collectés dès maintenant ; usage pour l'entraînement seulement avec le consentement `model_improvement`, jamais pré-coché |
| 16/12 | Jeu d'entraînement synthétique ou produit par l'équipe |
| 15/12 | LoRA pour la derja toujours prévue ; fine-tuning et LLMOps plus tard |
| 29/12 | Données LoRA v2 : quand l'année manque, le modèle appelle `get_fees` ou `get_admission_conditions` **sans année** ; il ne demande que la formation | l'outil sait seul si une année est publiée ; `arabizi-v1`, qui demandait l'année d'abord, a baissé à 27/51 (37/51 sans entraînement) |

## Modèles et données
| Date | Décision | Pourquoi |
|---|---|---|
| 18/12 | **Sans modèle réel, les jobs restent en file** ; rien n'est inventé | pas de faux résultats |
| 18/12 | **Catalogue issu des sites officiels** iit.tn et isb.tn, source et extrait gardés par fiche | données exactes |
| 18/12 | Tarifs et conditions importés en **brouillon** jusqu'à confirmation par un responsable ; aucun cursus importé | année et sens de « 556DT/9 mois » ambigus ; coefficients et heures non publiés |
| 20/12 | Embeddings (SA-45) : **BAAI/bge-m3** en ONNX sur CPU, révision figée, 1024 dimensions, **512 jetons par passage**. **Désactivé par défaut** (`RAG_COMPONENTS=none`) ; activé en base par `make activate-bge-m3` | bon en français et en arabe, gratuit, local ; poids de 2,27 Go, trop lourds pour tous les postes |
| 19/12 | Extraction : **`pypdf`** + `python-docx`, pas d'OCR, pages scannées signalées (SA-44 et SA-70) | une seule bibliothèque PDF, licences permissives |

## Parcours du candidat
| Date | Décision | Pourquoi |
|---|---|---|
| 20/12 | **Le candidat réserve lui-même un créneau libre**, dans le chat ou par l'API (proposé par Yosr, SA-75 et SA-76, confirmé par Thamer) | choix de l'équipe |
| 20/12 | **Entretien avec un responsable après le test** : préinscription vérifiée et QCM terminé, sans condition de score ; vaut aussi pour les créneaux proposés par le staff (proposé par Yosr, SA-76, confirmé par Thamer) | choix de l'équipe |
| 20/12 | **Test (QCM) lancé par le candidat dès le dossier vérifié** (`under_review`) : 12 questions validées, 7 jours sans chronomètre, réponses définitives, un seul essai ; un responsable peut en rouvrir un (proposé par Yosr, SA-79, confirmé par Thamer) | choix de l'équipe |
| 20/12 | **Rapport du test validé par le responsable académique avant l'entretien** : tant qu'il n'est pas validé, aucun entretien n'est réservable ; ce n'est pas un avis d'admission et il n'y a pas de seuil de score (Yosr, SA-80, **à confirmer par Thamer** : complète la règle ci-dessus) | le responsable arrive préparé à l'entretien |
| 20/12 | **Note du test** (SA-80) : calculée par le code, 1 point par bon choix ou par élément attendu trouvé, pondérée par critère sur 100. Réponse ouverte non fiable : signalée et non comptée ; critère non mesuré : poids réparti sur les autres (Yosr, à confirmer par Thamer). Niveaux (75 et 50) dans `app.yaml`, à valider par l'équipe pédagogique | le LLM ne calcule jamais la note |

## Stockage et infrastructure
| Date | Décision | Pourquoi |
|---|---|---|
| 29/11 | **Chroma** pour les vecteurs ; texte, plein texte et filtre « citable » dans PostgreSQL | choix de Thamer |
| 15/12 | **MinIO** par défaut (image de Yosr), disque local pour tests et secours | stockage S3 |
| 16/11 | File de jobs = table `job` + worker `SKIP LOCKED` ; ni Celery ni Redis | une file, un worker |
| 16/11 | RAG hybride prévu dans le schéma (`tsv` configuration `simple`) ; fusion des scores à décider par l'équipe RAG | noms, sigles, chiffres exacts |
| 16/11 | `uv`, SQLAlchemy 2 async + asyncpg, Alembic, Next.js + Tailwind + shadcn/ui, ports sur 127.0.0.1 | choix de Thamer |

## Catalogue et publication
| Date | Décision |
|---|---|
| 29/11 | **Publication directe par une seule personne** : `draft → published → archived`. Publient : l'auteur, un responsable du périmètre ou la direction. **L'admin ne publie jamais** |
| 17/11 | Donnée publiée modifiée par une révision ou une nouvelle version ; l'ancienne reste visible jusqu'à la publication. `replace_current` explicite, sinon `409 VALIDITY_OVERLAP` |
| 21/11 | Suppression réelle des **brouillons** du catalogue seulement ; le publié s'archive (`409 only_draft_deletable`) |
| 21/12 | **La direction saisit, modifie et importe aussi les frais**, pour l'IIT et l'ISB (les frais seulement ; formations et conditions restent aux responsables). L'admin lit sans modifier |
| 21/12 | **Scolarité saisie par an ou par mois** : le code calcule le montant annuel (mois × montant) et garde la saisie d'origine |
| 21/12 | **Import des frais par fichier Excel ou CSV** (`openpyxl`) : aperçu ligne par ligne, tout ou rien, **brouillons seulement** ; une grille publiée n'est jamais modifiée. Un montant ambigu (« 1.234 ») est refusé |
| 16/11 | Une grille de frais et un jeu de conditions **par année universitaire** ; sans année, `422 ACADEMIC_YEAR_REQUIRED` |
| 16/11 | Séries du bac et matières en français `snake_case` |
| 21/12 | `get_fees`, `get_admission_conditions` et `check_eligibility` acceptent **`programme_name`** (nom ou mots-clés) à la place du code : une règle fixe le résout (mots de niveau et d'établissement = filtres, autres mots = dans le nom ou le code) ; une seule formation → réponse, plusieurs → `NOT_FOUND` avec `candidates`. Code inconnu → `suggestions` de codes proches. Constat en direct : le modèle demandait le code au candidat ou inventait `ING-INF` |
| 21/12 | `search_catalogue` : une `speciality` sans résultat est **recherchée comme mots-clés** (`notice` le dit) ; zéro résultat renvoie un conseil d'élargir. Constat en direct : « informatique » en spécialité faisait conclure « l'IIT n'a pas de licence en informatique » |

## Documents
| Date | Décision |
|---|---|
| 16/11 | Indexation dès le dépôt ; publication refusée tant que non indexé |
| 15/12 | Une version n'est jamais supprimée physiquement, même en brouillon : archivage + retrait des vecteurs |
| 15/12 | Contenu identique déposé deux fois → 409 |
| 15/12 | Les responsables IIT / ISB déposent dans leur institution et peuvent créer des documents communs ; admin partout ; la direction ne dépose pas ; hors périmètre → 404 |
| 15/12 | Relance = nouveau job, sans doublon ; responsables et admin peuvent relancer, documents communs compris |
| 15/12 | L'échéance archive la version (acteur `system`) |
| 15/12 | Ni drapeau « confidentiel » ni filtre par formation pour l'instant (confirmé en SA-53, voir 21/12) |
| 21/12 | SA-53 : la recherche documentaire filtre seulement par établissement (IIT / ISB), **sans drapeau « confidentiel » ni filtre par formation** ; seules les versions publiées, valides et indexées sont citables |
| 21/12 | **Les documents sans établissement** (documents communs) sont inclus dans **chaque** recherche filtrée par établissement |
| 21/12 | **Montants écartés en code** de la recherche documentaire : un passage qui énonce un montant (DT, TND, dinar, د.ت, دينار, euro, ou rubrique Frais / Tarif / Scolarité chiffrée) n'est jamais rendu ; le résultat le signale et renvoie à `get_fees` (application de la décision du 15/12) |
| 21/12 | `search_documents` **proposé seulement si BGE-M3 et le lecteur RAG sont configurés** (`RAG_COMPONENTS=bge-m3`, `BGE_M3_ONNX_DIR`, `RAG_READER_DATABASE_URL`) ; sinon source « pas disponible » dans l'admin |
| 21/12 | **L'API charge BGE-M3** (environ 2,3 Go) au premier appel de `search_documents`, une fois par processus, en plus du worker |

## Candidats, entretien, équivalence
| Date | Décision |
|---|---|
| 16/11 | Session visiteur : 24 h d'inactivité, 7 jours au plus, 30 messages par 24 h, purge à 30 jours ; audio 7 jours ; anonymisation à 12 mois |
| 16/11 | Rattacher une conversation à un compte : consentement explicite + preuve de propriété |
| 16/11 | Le staff voit des synthèses ; le texte brut seulement avec le consentement `raw_conversation_access` |
| 16/11 | Un refus est toujours humain ; le code signale une inéligibilité, sans rejeter |
| 16/11 | QCM composé depuis une banque validée par le staff ; score caché au candidat (retour qualitatif), non éliminatoire |
| 24/11 | Entretien : QCM corrigé par le code, questions ouvertes par le LLM selon des critères, avec un indice de confiance ; réponses non fiables signalées |
| 24/11 | Équivalence hybride : embeddings proposent, code calcule, LLM explique, staff décide |
| 23/11 | Authentification : Argon2id, JWT 15 min, refresh 7 jours avec rotation, mémoire de 20 messages |

## Décisions remplacées (ne pas réutiliser)
| Ancienne | Remplacée par | Date |
|---|---|---|
| Double validation « 4 yeux », `pending_review`, `FOUR_EYES_REQUIRED` | publication directe | 29/11 |
| pgvector et index HNSW | Chroma | 29/11 |
| SeaweedFS optionnel, disque par défaut | MinIO par défaut | 15/12 |
| 5 agents spécialisés + orchestrateur | 1 agent + 4 scénarios, LangGraph | 16/12 |
| `pdfplumber` pour les PDF | `pypdf` | 19/12 |
| Second agent `orchestrator.py` / `registry.py`, `AGENT_ENABLED` (SA-62) | `graph.py`, qui en reprend les cartes sources | 19/12 |
| Faux modèle d'embedding actif en dev | les jobs attendent un vrai modèle | 18/12 |
| Catalogue de démonstration synthétique | catalogue officiel | 18/12 |
| Pas de création libre d'un rendez-vous par le candidat (SA-5 D23) | le candidat réserve un créneau libre (SA-75) | 20/12 |
| Lancement automatique du QCM à `interview_stage` (SA-5) | lancé par le candidat dès le dossier vérifié (SA-79) | 20/12 |
| Frais rédigés par les responsables IIT / ISB seuls (SA-5 §4) | la direction aussi | 21/12 |
| Dossiers `prompts/`, `evals/`, `ml/`, `data/` à la racine | en pratique, prompts dans `backend/prompts/` ; les autres n'existent pas | constat |

## Points ouverts (demander, ne pas deviner)
- Sens et année de « 556DT/9 mois » ; conditions d'admission à confirmer par un responsable.
- Poids et seuils d'équivalence à valider par l'équipe pédagogique, dont le seuil de contenu (0,5) ajouté le 19/12.
- **Orientation et équivalence**, à trancher : effet de l'objectif du candidat sur le classement (SA-66) ; import des 4 cursus d'ingénieur en brouillon, coefficient facultatif (SA-71) ; correction d'une ligne déjà décidée et `partially_approved` imposé si une ligne est refusée (SA-72) ; lecture par motif des relevés simples avant le LLM (SA-70) ; vérificateur de chiffres et badge « aucune source » (SA-65).
- Page Profil du candidat : construite le 19/12 (`/candidat/profil`), le bouton « Compléter mon profil » du chat y mène. Reste à confirmer : le tutoiement, alors que les textes de l'agent vouvoient.
- Fournisseur LLM de secours pour une démonstration (Colab coupe et change d'URL).
- Nombre de passages donnés à l'agent et évaluation de la recherche (SA-58).
- Extraction Word (SA-44) : certains contenus sont ignorés sans avertissement (tableaux imbriqués, zones de texte, en-têtes, suivi des modifications). L'extracteur est branché avec BGE-M3 : à corriger, et relire les documents Word d'ici là.
- Hébergement de la reconnaissance vocale (Whisper).