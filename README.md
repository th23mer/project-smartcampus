# SmartCampus AI

Plateforme conversationnelle et agentique d'orientation universitaire (IIT / ISB) : un candidat discute en français, en tunisien ou en Arabizi, reçoit une orientation justifiée, se pré-inscrit et est suivi jusqu'au rendez-vous d'inscription. Les décisions officielles restent humaines.

Projet du cours d'IA générative, 3e année génie informatique, IIT Sfax, 2026-2027.

> **État actuel (sprint « Socle Technique »)** : base de données, API du catalogue (formations, cursus, frais, conditions d'admission), squelette du frontend, environnement Docker, et (E3) **chat sans compte avec session visiteur et mémoire, connexion / inscription, rattachement de la conversation au compte**. Sans LLM configuré, l'assistant répond par un **message de secours** ; sans modèle d'embedding activé, l'indexation des documents attend (voir § 5).

---

## 1. Prérequis

| Outil | Version | Vérifier |
|---|---|---|
| Docker Engine + Compose v2 | Docker ≥ 24, Compose ≥ 2.24 | `docker info` doit répondre **sans sudo** (Linux : `sudo usermod -aG docker $USER`, puis se reconnecter). macOS / Windows : Docker Desktop (Windows : depuis WSL 2). |
| GNU make | toute version | `make --version` |
| uv, Node.js 24 | facultatifs | Seulement pour l'IDE ou lancer hors conteneur. Tout tourne dans Docker. |

## 2. Démarrage rapide

```bash
git clone https://github.com/th23mer/project-smartcampus.git
cd project-smartcampus

make env       # crée .env à partir de .env.example (mots de passe de dev, à remplacer)
make up        # construit et démarre db, db-test, chroma, chroma-test, backend, frontend, mailpit
make migrate   # crée les tables (migrations Alembic)
make seed      # importe le catalogue officiel IIT / ISB et les comptes staff de dev
```

Puis ouvrir :

| Service | Adresse |
|---|---|
| Application (frontend) | http://localhost:3000 |
| API : documentation interactive (Swagger) | http://localhost:8000/docs |
| API : documentation ReDoc | http://localhost:8000/redoc |
| API : santé | http://localhost:8000/api/v1/health/ready |
| Boîte mail de test (Mailpit) | http://localhost:8025 |
| Base vectorielle Chroma (API) | http://localhost:8001/api/v2/heartbeat |

Arrêter : `make stop` (conserve tout) ou `make down` (supprime les conteneurs, **garde** la base).

### Un port est déjà pris ?

Modifier les ports dans `.env`, puis `make up` :

```bash
DB_HOST_PORT=55432        # au lieu de 5432
FRONTEND_HOST_PORT=3100   # au lieu de 3000
```

Si vous changez `DB_HOST_PORT`, changez aussi le port dans `DATABASE_URL`, `MIGRATION_DATABASE_URL` et `RAG_READER_DATABASE_URL` (même chose pour `DB_TEST_HOST_PORT` et les variables `TEST_*`). Tous les ports sont ouverts sur `127.0.0.1` seulement.

## 3. Utiliser l'application (frontend)

Ouvrir http://localhost:3000.

**Comptes réels (E3)** :

- le chat de l'accueil fonctionne **sans compte** : au premier message, une session visiteur et une conversation sont créées (cookie httpOnly) ; le compteur « n/30 messages » s'affiche. Sans LLM branché, l'assistant répond par le **message de secours** (E4 branchera le modèle) ;
- **Se connecter** (`/connexion`) ou **Créer un compte** (`/inscription`, compte candidat, deux accords obligatoires) ;
- après connexion, si tu as discuté avant, la fenêtre **« Garder ta conversation ? »** demande ton accord (SA-29) ; « Oui » enregistre la conversation dans ton compte ;
- `/candidat` et `/staff` demandent une connexion avec le bon rôle ; la session est retrouvée au rechargement de la page, **Se déconnecter** la ferme ;
- compte staff : `make shell-backend` puis `uv run python scripts/create_staff.py --email … --full-name … --roles iit_academic_lead` (après `make seed`).

**Mon profil** (`/candidat/profil`) est relié à l'API : le candidat y saisit son bac, ses études et ses intérêts, dont l'orientation et la pré-inscription ont besoin. Les autres pages candidat et staff sont pour l'instant des **squelettes** : la structure est en place, le contenu métier arrive avec les prochains sprints. Un indicateur montre en permanence si le backend répond.

## 4. Utiliser l'API

Tout est sous `/api/v1`. Le plus simple est Swagger : http://localhost:8000/docs (bouton « Try it out »).

### Consulter le catalogue public (sans identité)

Seules les données **publiées et valides** à la date demandée sont renvoyées.

```bash
curl http://localhost:8000/api/v1/catalogue/institutions
curl "http://localhost:8000/api/v1/catalogue/programmes?q=informatique"
curl "http://localhost:8000/api/v1/catalogue/programmes/<programme_id>/fees?academic_year=2026-2027"
```

L'année universitaire est **obligatoire** pour les frais et les conditions d'admission (sinon `422 ACADEMIC_YEAR_REQUIRED`, avec la liste des années publiées).

**D'où viennent ces données ?** Des sites officiels [iit.tn](https://iit.tn/) et [isb.tn](https://isb.tn/), relevés le 18/12/2026 (`backend/scripts/official_data/`). Chaque fiche garde son URL, sa date et l'extrait exact ; ce que l'école ne publie pas reste absent.

- **Frais** : importés en **brouillon**, donc invisibles ici, car le site est ambigu (« 556DT/9 mois », sans année). Un responsable ou la direction les vérifie, les corrige ou les importe (Excel, CSV) dans la page `/staff/frais`, puis les publie. L'ISB ne publie pas ses frais.
- **Conditions d'admission** : importées en **brouillon** aussi : le site ne précise pas l'année et ne dit pas toujours s'il y a un test ou un entretien. Un responsable confirme puis publie.
- **Cursus** : aucun, car ni les coefficients ni les volumes horaires ne sont publiés. Les intitulés des matières sont importés.

### Agir comme responsable (routes `/staff/catalogue/...`)

En dev, l'identité passe par des en-têtes simulés (refusés hors `APP_ENV=dev|test`) :

| En-tête | Rôle |
|---|---|
| `X-Dev-User-Id` | UUID de l'utilisateur (obligatoire) |
| `X-Dev-Roles` | rôles séparés par des virgules, ex. `iit_academic_lead` |
| `X-Dev-Institution-Id` | périmètre : IIT `5eed0000-0000-4000-8000-000000001001`, ISB `5eed0000-0000-4000-8000-000000001002` |

Comptes staff de développement créés par `make seed` (aucune personne réelle, sans mot de passe utilisable, `APP_ENV=dev` ou `test` seulement) :

| Rôle | `X-Dev-User-Id` |
|---|---|
| Responsable académique IIT (A) | `5eed0000-0000-4000-8000-000000000001` |
| Responsable académique ISB | `5eed0000-0000-4000-8000-000000000003` |
| Responsable entretiens | `5eed0000-0000-4000-8000-000000000004` |
| Direction | `5eed0000-0000-4000-8000-000000000005` |
| Administrateur plateforme | `5eed0000-0000-4000-8000-000000000006` |

Exemple : lister les formations côté responsable IIT.

```bash
curl http://localhost:8000/api/v1/staff/catalogue/programmes \
  -H "X-Dev-User-Id: 5eed0000-0000-4000-8000-000000000001" \
  -H "X-Dev-Roles: iit_academic_lead" \
  -H "X-Dev-Institution-Id: 5eed0000-0000-4000-8000-000000001001"
```

### Cycle de publication d'une donnée officielle

`brouillon` → `publier` → `publiée` → `archiver`

- **Une seule personne** : le responsable crée le brouillon puis le publie lui-même (`POST …/{id}/publish` avec `If-Match`). La direction peut aussi publier. L'administrateur ne publie jamais (`403 FORBIDDEN`).
- Avant publication, le serveur vérifie les champs obligatoires (`valid_from`, période cohérente) et les règles métier (ex. somme des tranches = total des frais) : sinon `422 VALIDATION_ERROR`.
- Une donnée publiée est figée : pour la corriger, créer une **nouvelle version**.
- **Supprimer** n'est possible que pour un brouillon ; une donnée publiée s'archive.
- Les modifications utilisent l'en-tête `If-Match` (version reçue dans l'`ETag`) pour éviter d'écraser le travail d'un autre.

### Visiteurs, comptes et conversations (E3 : SA-25, SA-26, SA-28, SA-29)

Pré-requis : `JWT_SECRET` (32 caractères minimum) dans `.env`, puis `make migrate` (révision `0006`).
Dans Swagger (`/docs`), les cookies sont gérés par le navigateur ; le jeton d'accès se colle dans **Authorize**.

| Tâche | Routes | Règles |
|---|---|---|
| SA-25 Sessions visiteur | `POST /visitor-sessions`, `GET` / `DELETE /visitor-sessions/current` | cookie `sc_visitor` (httpOnly, jeton haché en base) ; session réutilisée par le même navigateur ; 24 h d'inactivité, 7 j max ; 30 messages / 24 h (`429 VISITOR_QUOTA_EXCEEDED`) ; « oublier ma session » ; purge 30 j après expiration (`python -m app.jobs.purge_visitor_sessions`) |
| SA-26 Mémoire | `POST` / `GET /conversations`, `GET /conversations/{id}`, `GET` / `POST /conversations/{id}/messages` | messages dans `message` ; chacun ne voit que ses conversations (404 sinon) ; envoi idempotent par `client_message_id` ; quota compté dans la même transaction ; contexte de l'agent = 20 derniers messages ; sans LLM branché : `503 LLM_UNAVAILABLE` + secours déterministe, message conservé |
| SA-28 Authentification | `POST /auth/register`, `/auth/login`, `/auth/refresh`, `/auth/logout`, `GET /auth/me` | inscription publique = candidat ; Argon2id ; JWT 15 min + cookie `sc_refresh` 7 j avec rotation ; 5 échecs / 15 min → 429 ; comptes staff : `uv run python scripts/create_staff.py --email … --full-name … --roles iit_academic_lead` |
| SA-29 Rattachement | `attach_offer` à l'inscription / connexion, puis `POST /auth/attach-visitor-session` | jeton candidat **et** cookie de la même session ; `consent` booléen strict ; refus = rien ne bouge ; accord = conversations déplacées vers le compte, consentement journalisé ; un seul propriétaire (409) |

Exemple rapide (curl garde les cookies dans `jar.txt`) :

```bash
API=http://localhost:8000/api/v1
curl -s -c jar.txt -b jar.txt -X POST $API/visitor-sessions -H 'Content-Type: application/json' -d '{}'
CONV=$(curl -s -c jar.txt -b jar.txt -X POST $API/conversations -H 'Content-Type: application/json' -d '{}' | jq -r .id)
curl -s -c jar.txt -b jar.txt -X POST $API/conversations/$CONV/messages -H 'Content-Type: application/json' \
  -d "{\"client_message_id\": \"$(uuidgen)\", \"content\": {\"type\": \"text\", \"text\": \"Bonjour\"}}"
curl -s -c jar.txt -b jar.txt -X POST $API/auth/register -H 'Content-Type: application/json' \
  -d '{"email":"candidat@example.com","password":"MotDePasse-2026","full_name":"Prénom Nom","consents":{"terms_accepted":true,"data_processing":true}}'
```

La réponse de l'inscription contient `attach_offer` ; le candidat accepte avec
`POST /auth/attach-visitor-session` (`{"visitor_session_id": "…", "consent": true}`, en-tête `Authorization: Bearer …`).

### Erreurs

Toutes les erreurs ont le même format :

```json
{ "error": { "code": "VALIDATION_ERROR", "message": "…", "details": [ … ], "request_id": "req_…" } }
```

Le `request_id` (aussi dans l'en-tête `X-Request-ID`) permet de retrouver la requête dans les journaux (`make logs SERVICE=backend`).

## 5. Ce qui attend un modèle

L'application n'affiche aucune réponse ni donnée simulée : sans modèle, elle attend et le dit.

| Élément | Sans modèle | Pour l'activer |
|---|---|---|
| Réponse de l'assistant | message de secours fixe (`503 LLM_UNAVAILABLE`), le message du candidat est conservé | `LLM_BASE_URL` et `LLM_MODEL` dans `.env` ; Qwen3-8B servi depuis Colab ou Kaggle : guide ci-dessous |
| Indexation des documents | le document est déposé, son job reste en file sans consommer d'essai (`waiting_reason` dans `GET /staff/sync-jobs`) ; publier est refusé (`409 NOT_INDEXED_YET`) ; les retraits sont traités | BGE-M3, désactivé par défaut : voir ci-dessous |

### Lancer le modèle (Qwen3-8B sur Colab)

Modèle par défaut : **Qwen3-8B**, plus léger, choisi pour être entraîné (`ml/lora_qwen3_8b/`). Pour Qwen3-14B, ajouter `MODEL=qwen3-14b` aux quatre commandes `make` ci-dessous. Les deux partagent la même adresse : un seul notebook à la fois.

Le modèle tourne sur un GPU gratuit de Google Colab ; l'application reste sur votre poste et l'appelle par une adresse ngrok. Chacun utilise **son propre** compte ngrok et sa propre clé.

**Avant de commencer** : un compte Google, un compte [ngrok](https://dashboard.ngrok.com/signup) gratuit, Python 3 sur le poste, et l'application installée (§ 2).

**Configuration, une seule fois**

1. Copier son adresse fixe dans ngrok, page [Domains](https://dashboard.ngrok.com/domains) (exemple : `mon-nom.ngrok-free.app`).
2. Lancer `make colab-setup` et coller cette adresse. La commande remplit `.env` et affiche une clé.
3. Ouvrir le [notebook](https://colab.research.google.com/github/th23mer/project-smartcampus/blob/main/colab/SmartCampus_Qwen3_8B.ipynb) (lien aussi affiché par `make colab-setup`), puis le panneau 🔑 **Secrets** à gauche, et ajouter :

   | Nom | Valeur |
   |---|---|
   | `NGROK_AUTHTOKEN` | l'**authtoken** de [cette page ngrok](https://dashboard.ngrok.com/get-started/your-authtoken) (le code seul, ni la commande, ni une clé d'API) |
   | `LLM_API_KEY` | la clé affichée par `make colab-setup` (aussi dans `.env`) |

4. Activer **Accès au notebook** pour les deux secrets.
5. Pour le modèle entraîné, ajouter de même `HF_TOKEN` (compte Hugging Face qui a fait l'entraînement) ; sinon, mettre `LORA = None` dans la première cellule de code.

**À chaque session**

1. Démarrer l'application : `make up`.
2. Lancer `make colab` : le notebook s'ouvre et la commande attend le modèle.
3. Dans Colab : **Exécution > Tout exécuter**. Le premier lancement est long (5 Go à télécharger).
4. Laisser l'étape 5 du notebook tourner. Sur le poste, `make colab` affiche une réponse du modèle et l'adresse du chat.
5. Après usage, dans Colab : **Exécution > Déconnecter et supprimer l'environnement d'exécution**.

**En cas de problème**

| Message | Solution |
|---|---|
| `ERR_NGROK_105` à l'étape 4 | `NGROK_AUTHTOKEN` n'est pas un authtoken. Le corriger, relancer la cellule de l'étape 1, puis les étapes 4 et 5 |
| `Il faut les deux secrets…` | un des deux secrets manque |
| `Secret HF_TOKEN absent…` | l'ajouter dans le panneau 🔑, ou mettre `LORA = None` pour le modèle d'origine |
| `autoriser l'accès du notebook` | activer l'accès dans le panneau 🔑, puis relancer la cellule |
| `Aucun GPU` | **Exécution > Modifier le type d'exécution > GPU T4** ; si aucun n'est disponible, réessayer plus tard |
| `clé refusée` (`make colab`) | `LLM_API_KEY` doit être identique dans Colab et dans `.env`. Après correction, relancer les étapes 1, 3, 4 et 5 |
| `make colab` attend sans fin | comparer l'adresse affichée à l'étape 4 avec `LLM_BASE_URL` dans `.env` ; si elles diffèrent, relancer `make colab-setup` avec la bonne, puis copier la nouvelle clé dans Colab |
| `quota mensuel ngrok atteint` | offre gratuite : 1 Go et 20 000 requêtes par mois |
| `un autre modèle … répond` | l'autre notebook tourne encore : l'arrêter, puis relancer |
| La session s'arrête | Colab gratuit peut la couper, surtout pour un usage de type serveur : relancer `make colab` |

Ne jamais mettre ces valeurs dans git, ni envoyer de données personnelles réelles au modèle. Sans compte ngrok, le notebook affiche un bloc provisoire à coller dans `.env`, à refaire à chaque session.

### Option 2 : lancer le modèle sur Kaggle

Même modèle, même adresse ngrok et même clé que Colab, avec un autre notebook : `kaggle/SmartCampus_Qwen3_8B_kaggle.ipynb`. Kaggle donne environ 30 h de GPU par semaine, avec un compteur visible : utile quand le quota de Colab est épuisé.

**Configuration, une seule fois**

1. Vérifier son compte [Kaggle](https://www.kaggle.com) par téléphone : sans cela, ni GPU ni Internet.
2. Kaggle : **Code > New Notebook**, puis **File > Import Notebook**, avec le lien `https://github.com/th23mer/project-smartcampus/blob/main/kaggle/SmartCampus_Qwen3_8B_kaggle.ipynb` (ou le fichier du dépôt).
3. Panneau de droite, **Settings** : **Accelerator > GPU T4 x2** et **Internet on**.
4. **Add-ons > Secrets** : `NGROK_AUTHTOKEN` et `LLM_API_KEY`, mêmes valeurs que pour Colab (la clé est dans `.env`), **cochées** pour ce notebook. Pour le modèle entraîné, ajouter `HF_TOKEN` (compte Hugging Face qui a fait l'entraînement) ; sinon, mettre `LORA = None` dans la première cellule de code.
5. Sur le poste : `make kaggle-setup`, puis coller le lien du notebook Kaggle (`https://www.kaggle.com/code/...`). Si l'adresse ngrok n'est pas encore configurée, la commande la demande d'abord.

**À chaque session** : `make kaggle`, puis **Run All** dans le notebook. Après usage : **Stop session**, le temps de GPU est compté tant que la session est ouverte.

| Message propre à Kaggle | Solution |
|---|---|
| `Il faut les deux secrets…` | un secret manque, ou n'est pas coché pour ce notebook |
| `Secret HF_TOKEN absent…` | l'ajouter et le cocher, ou mettre `LORA = None` pour le modèle d'origine |
| `Aucun GPU` | **Settings > Accelerator > GPU T4 x2** ; compte vérifié et quota de la semaine restant |
| `Pas d'accès à Internet` | **Settings > Internet on** (compte vérifié par téléphone) |
| `notebook Kaggle de … non configuré` | lancer `make kaggle-setup` |

Les autres messages sont ceux de Colab, ci-dessus. Une modification du notebook dans le dépôt n'arrive pas dans la copie Kaggle : la réimporter.

### Indexer les documents (BGE-M3)

**Activer l'indexation des documents (BGE-M3)** : compter 2,28 Go à télécharger et au moins 4 Go de mémoire libre pour le worker (estimation ; Docker Desktop à 2 Go ne suffit pas).

1. Télécharger les quatre fichiers ONNX hors du dépôt : commandes dans [`backend/app/rag/README.md`](backend/app/rag/README.md).
2. Dans `.env`, avec un chemin absolu :
   ```bash
   COMPOSE_FILE=docker-compose.yml:docker-compose.bge-m3.yml
   BGE_M3_ONNX_DIR=/home/moi/modeles/bge-m3/onnx
   ```
3. `make up`, puis `make activate-bge-m3` (`ARGS=--dry-run` pour voir sans écrire). Les documents en attente partent seuls.

Le même guide couvre le lancement sans Docker, le premier document, le remplacement d'un autre modèle et le retour en arrière. Limite connue : certains contenus Word (tableaux imbriqués, zones de texte, en-têtes, modifications suivies) sont ignorés sans avertissement.

**Base de dev créée avant le 18/12/2026** : la recréer avec `make reset-db` (**supprime** la base de dev), puis `make up && make migrate && make seed`. Les anciens vecteurs restent dans le volume Chroma mais ne sont jamais cités : la recherche ne garde que les passages présents dans PostgreSQL.

## 6. Commandes utiles

`make help` liste toutes les commandes. Les principales :

| Commande | Effet |
|---|---|
| `make up` / `make stop` / `make down` | démarrer / arrêter / supprimer les conteneurs (la base est conservée) |
| `make ps`, `make logs SERVICE=backend` | état des services, journaux |
| `make migrate`, `make migrate-status` | appliquer les migrations, voir la révision courante |
| `make seed` | importer le catalogue officiel ; relancé, il ne crée aucun doublon et ne modifie rien |
| `make test` | tous les tests (backend pytest + frontend vitest), ≈ 5 min |
| `make lint` | ruff, eslint, tsc |
| `make colab-setup`, `make colab` | brancher le modèle servi par Colab (§ 5) |
| `make kaggle-setup`, `make kaggle` | deuxième option : le modèle servi par Kaggle (§ 5) |
| `make activate-bge-m3` | activer BGE-M3 pour l'indexation des documents (§ 5) |
| `make psql`, `make shell-backend` | console SQL, shell dans le conteneur backend |
| `make reset-db` | **supprime** la base de dev (demande confirmation) |
| `make build` | reconstruire les images (après un changement de dépendances) |

Services optionnels : `docker compose --profile minio up -d` (stockage S3 MinIO, console http://localhost:9001), `--profile mlflow` (suivi des expériences), `make worker`.

## 7. Organisation du dépôt

| Dossier | Contenu |
|---|---|
| `backend/` | API FastAPI : `app/api` (routes), `app/services` (métier), `app/models` (tables), `app/tools` (outils de l'agent), `alembic/` (migrations), `scripts/import_official.py` et `scripts/official_data/` (catalogue officiel), `tests/` |
| `frontend/` | Next.js + Tailwind + shadcn/ui : espaces visiteur, candidat, staff ; client API dans `src/lib/api` |
| `infra/` | initialisation de PostgreSQL (rôles et droits) |
| `backend/app/rag/` | accès à la base vectorielle Chroma (`vector_store.py`) ; RAG complet par E4 |

## 8. Dépannage

| Symptôme | Solution |
|---|---|
| `make up` échoue : port déjà utilisé | changer le port dans `.env` (§ 2) |
| `permission denied` sur Docker | ajouter l'utilisateur au groupe `docker` et se reconnecter |
| `/health/ready` renvoie 503 | la base démarre encore : attendre ou `make ps` / `make logs SERVICE=db` |
| Erreur « relation does not exist » | lancer `make migrate` |
| Catalogue vide | lancer `make seed` |
| `make seed` signale l'ancien catalogue fictif (base d'avant le 18/12/2026) | `make reset-db` (**supprime** la base de dev), puis `make up && make migrate && make seed` |
| Erreur 401 `UNAUTHENTICATED` sur `/staff/...` | ajouter les en-têtes `X-Dev-*` (§ 4) |
| Après un changement de dépendances | `make build` puis `make up` |
| Base créée avant le passage à Chroma (erreur de migration, colonne `embedding`) | `make reset-db`, puis `make up && make migrate && make seed` |

Le catalogue vient des sites officiels IIT et ISB, avec sa source. Les comptes de développement et les données créées par les tests ne correspondent à personne : aucune donnée personnelle réelle.
