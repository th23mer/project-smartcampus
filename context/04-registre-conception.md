# Registre des décisions de conception (sprint 1)

> Les 153 décisions des documents SA-3, 4, 5, 12, 13 et 14, validées le 16/11/2026 (une par une ou en bloc par Thamer). La colonne « Depuis » signale celles qui ont changé : **elle l'emporte sur le texte**. Une case vide signifie qu'aucun changement n'est consigné, pas que la fonction est déjà codée.

## SA-3 · Acteurs et processus (E1)

| # | Décision | Depuis |
|---|---|---|
| D1 | Un enum de statut par objet (pré-inscription, QCM, rendez-vous, entretien, équivalence, recommandation) plutôt qu'un statut unique géant. |  |
| D2 | Rattachement visiteur → candidat : consentement explicite (case jamais pré-cochée) + vérification de propriété par le jeton de session du même navigateur. |  |
| D3 | Session expirée puis purgée après un délai de conservation (valeur à fixer avec E3, proposition 30 jours). |  |
| D4 | La shortlist IA est montrée au candidat comme « non officielle » ; seul le parcours choisi est soumis au responsable de l'institution (IIT ou ISB). |  |
| D5 | Le dossier ne passe en phase QCM/entretien que si la recommandation est confirmed/adjusted et l'équivalence éventuelle à l'état final (garde codée). |  |
| D6 | Décision d'admission (admitted / waitlisted / rejected) prise par le responsable académique de l'institution ; le responsable entretiens donne un avis (interview_outcome). |  |
| D7 | Un refus est toujours humain : le code peut signaler une inéligibilité, jamais rejeter seul. |  |
| D8 | Clôture « abandoned » confirmée par un humain après escalade ; aucune clôture automatique. |  |
| D9 | QCM composé par l'IA à partir d'une banque de questions validées par le staff ; correction par code ; QCM non éliminatoire (sert l'entretien). | Complétée 24/11 : questions ouvertes ajoutées au QCM |
| D10 | Liste d'attente (waitlisted) ajoutée. |  |
| D11 | Un report de rendez-vous = annulation + nouveau rendez-vous (pas de statut « reporté »). |  |
| D12 | Réservation de créneau sans validation staff : les créneaux publiés par le staff valent pré-validation. |  |
| D13 | Équivalence : décision humaine ligne à ligne puis décision globale ; si l'analyse IA échoue, revue manuelle complète. |  |
| D14 | Direction en lecture seule ; admin plateforme sans accès au contenu des dossiers par défaut. |  |
| D15 | staff_role cumulables via une table de liaison ; enum institution (iit, isb) pour le périmètre. |  |
| D16 | account_status avec pending_verification (vérification de l'e-mail). |  |
| D17 | Inscription finale (enrolled) posée par le responsable académique après le rendez-vous d'inscription effectué. |  |
| D18 | Publication des données officielles à double validation : draft → pending_review → published → archived ; published_by ≠ submitted_by (contrainte SQL). | REMPLACÉE 29/11 : publication directe |
| D19 | Droits de soumission/publication : voir le tableau de P8 (auteur = responsable académique de l'institution, ou admin pour les documents ; publieur = un autre responsable de la même institution ou la direction). | REMPLACÉE 29/11 : publication directe ; l'admin ne publie toujours pas |
| D20 | Le staff voit des synthèses de conversation et les faits du profil ; le brut seulement avec un consentement dédié (consent_type raw_conversation_access). |  |
| D21 | LLM indisponible : erreur claire + secours déterministe (liens vers fiches catalogue/FAQ publiées, proposition de rendez-vous), aucun texte généré ; aucune transition ai_agent ne s'exécute. |  |
| D22 | Nouveaux enums conversation_status, slot_status, candidate_document_review_status (valeurs imposées) ; journal nommé status_history. |  |
| D23 | knowledge_gap_status = open, in_progress, resolved, dismissed ; resolved posé par code quand le contenu lié est publié. mcq_question_status = draft, validated, retired avec validation simple. |  |
| D24 | Révision d'une entité stable publiée via une révision en attente (catalogue_revision) : published → pending_review, version publiée visible jusqu'à publication de la révision, 4 yeux, rejet = révision abandonnée. | Révision gardée, sans `pending_review` ni 4 yeux (29/11) |

## SA-4 · Architecture technique (E1)

| # | Décision | Depuis |
|---|---|---|
| D1 | **Monolithe modulaire** : un seul backend FastAPI qui héberge services classiques et couche agentique (+ un processus worker du même code). |  |
| D2 | **Streaming du chat en SSE** (ADR-09), événements alignés sur SA-5 § 3.3 (`message.accepted`, `transcription.completed`, `tool_call.*`, `citation`, `delta`, `fallback`, `message.completed`, `error`). |  |
| D3 | **File de jobs = table PostgreSQL + worker Python** (ADR-06). — **Modifiée 16/11 (C3)** : table générique `job` (types `vector_sync`, `email`, `follow_up`, `equivalence_analysis`, `purge`, …) ; champs de la sync vectorielle dans une table fille `sync_job` (PK = FK `job.id`) ou un payload typé, au choix de SA-14. |  |
| D4 | **Stockage : disque local par défaut, SeaweedFS (S3) optionnel** derrière `FileStorage` (ADR-05). | REMPLACÉE 15/12 : MinIO par défaut |
| D5 | **RAG hybride** (pgvector + plein texte PostgreSQL), recherche limitée aux versions publiées et valides. — **Validée 16/11 (C4)** : hybride **dès le schéma** (`document_chunk.tsv` générée + index GIN, config `simple` ou `french` signalée par E2) ; fusion des scores décidée par E4. | Hybride gardé ; pgvector REMPLACÉ par Chroma (29/11) |
| D6 | **Vérificateur déterministe des chiffres** en sortie (montants/dates de la réponse = sorties d'outils). |  |
| D7 | **Permissions vérifiées dans chaque outil** avec le contexte de l'appelant injecté par le code. |  |
| D8 | Arborescence : `prompts/`, `evals/`, **`ml/`**, **`data/`** à la racine ; sous-dossiers backend `rag/`, `providers/`, `jobs/`, `config/` en plus de ceux de SA-7. — **Validée 16/11 (C8)** : la vision v1 (`ai/`) est remplacée. Sous-dossiers backend : proposés. | En pratique : `backend/prompts/` ; `evals/`, `ml/`, `data/` n'existent pas |
| D9 | Configuration non secrète en **YAML** + secrets en `.env` via `pydantic-settings`. |  |
| D10 | **Cibles de latence** du § 9.3 (premier jeton p95 < 3 s, réponse complète p95 < 10 s…). |  |
| D11 | **Observabilité minimale** : journaux JSON + tables de journal + `/health`. |  |
| D12 | **E-mail via SMTP**, Mailpit en dev, invitation de RDV en `.ics`. |  |
| D13 | **Orchestrateur (ADR-07) et stratégie LLM (ADR-08) laissés OUVERTS** ; seules les interfaces `AgentRuntime` et `LLMClient` sont imposées. | TRANCHÉE 16/12 : LangGraph (ADR-07), Qwen3 sur Colab |
| D14 | Hébergement du **STT Whisper** (local faster-whisper vs API) ouvert, derrière `SttClient`. | Toujours ouverte |
| D15 | **PostgreSQL 16** (`pgvector/pgvector:pg16`), index **HNSW**. | PostgreSQL 16 gardé ; pgvector / HNSW REMPLACÉS par Chroma (29/11) |
| D16 | **Secours déterministe si le LLM est indisponible** : événement `fallback` + message clair, liens vers fiches catalogue/FAQ publiées, proposition de RDV, aucun texte généré (§ 5, § 9.5). — **Validée 16/11 (D-E)** |  |
| D17 | **Publication en double validation (4 yeux)** des données officielles : `draft → pending_review → published`, `published_by <> submitted_by`. — **Validée 16/11 (D-B)** | REMPLACÉE 29/11 : publication directe |
| D18 | **Indexation RAG dès le dépôt** (brouillon indexé, invisible au RAG, prévisualisation staff) ; publication refusée tant que non indexé. — **Validée 16/11 (D-C)** |  |
| D19 | **Audio conservé 7 jours** puis supprimé par le job `purge` ; transcription conservée ; règles de rétention D-D appliquées par ce même job. — **Validée 16/11 (C7, D-D)** |  |
| D20 | Le staff voit des **synthèses** de conversation + les faits du profil ; brut seulement avec consentement dédié. — **Validée 16/11 (D-F)** |  |
| D21 | Synthèses produites par un job asynchrone `conversation_summary` (fermeture ou inactivité de la conversation). |  |
| D22 | **Propriété des tables** : `agent_action_log`, `knowledge_gap` (et `notification`, `idempotency_key`, `message_feedback`) définies par E2 dans SA-13 ; `catalogue_audit_log` dans SA-12 ; demandes de validation lues via la vue `v_pending_validation` (SA-13). — **Validée 16/11 (C5)** |  |

## SA-5 · Contrats d'API et rôles (E1)

| # | Décision | Depuis |
|---|---|---|
| D1 | **Versionnement** : `/api/v1` dans l'URL ; ajouts compatibles sans nouvelle version. |  |
| D2 | **Conventions de forme** : Chemins `kebab-case` au pluriel, JSON `snake_case`, UUID v4, dates UTC ISO 8601, montants en chaîne décimale (3 décimales, TND). |  |
| D3 | **Identification** : JWT d'accès 15 min (Bearer) + refresh opaque 7 j en cookie httpOnly avec rotation ; visiteur identifié par cookie opaque `sc_visitor`. |  |
| D4 | **Valeurs visiteur** : Expiration après 24 h d'inactivité, 7 jours au plus ; 30 messages par 24 h ; purge 30 j après expiration ; audio 7 j ; anonymisation des comptes candidats inactifs à 12 mois ; bouton « oublier ma session » (`DELETE /visitor-sessions/current`). |  |
| D5 | **Accès à la ressource d'un autre** : Réponse `404 NOT_FOUND` (pas `403`). |  |
| D6 | **Format d'erreur** : Enveloppe unique `{"error": {code, message, details, request_id}}`, aussi pour les événements SSE `error`. |  |
| D7 | **Pagination** : Offset `page` / `page_size` (défaut 20, max 100) pour les listes ; curseur pour les messages de chat. |  |
| D8 | **Idempotence** : `Idempotency-Key` **obligatoire** sur les créations et transitions à effet métier ; 24 h ; 5xx non mémorisées ; chat via `client_message_id`. |  |
| D9 | **Transitions de statut** : `POST /{ressource}/{id}/transitions` générique + quelques actions nommées porteuses de données (`/book`, `/review`, `/publish`, `/result`). |  |
| D10 | **Concurrence** : `If-Match` / `ETag` obligatoire sur l'édition et la publication du catalogue ; facultatif ailleurs. |  |
| D11 | **Chat : transport** : Un seul `POST`, mode choisi par `Accept` : SSE (`text/event-stream`) ou JSON bloquant ; lecture SSE via `fetch` ; pas de reprise `Last-Event-ID`. |  |
| D12 | **Chat : audio** : Multipart sur le même endpoint ; webm/ogg/mp4/mpeg/wav ; 10 Mo et 120 s max ; transcription renvoyée et affichée ; **audio conservé 7 jours** puis supprimé par un job de purge ; transcription conservée. |  |
| D13 | **Chat : visibilité des outils** : L'utilisateur voit libellé, nature, statut, durée et résumé de chaque appel d'outil ; arguments et résultats bruts réservés à l'admin. |  |
| D14 | **Chat : délais et pannes** : LLM 45 s au total et 10 s avant le premier événement utile ; STT 20 s. Si le LLM tombe : `503 LLM_UNAVAILABLE` (ou `504 LLM_TIMEOUT`), message utilisateur conservé et **secours déterministe** : texte fixe, liens vers les fiches catalogue et FAQ officielles publiées, proposition de rendez-vous ; événement SSE `fallback` ; aucun texte généré. |  |
| D15 | **Codes de langue** : `fr`, `aeb_arab`, `aeb_latn`, `ar`, `en`, `mixed`, `unknown`. |  |
| D16 | **Lecture des conversations par le staff** : Le staff voit des **synthèses** des conversations (`/conversation-summaries`) et les faits du profil ; le texte brut seulement si le candidat a donné le consentement dédié `raw_conversation_access`, chaque lecture étant journalisée. |  |
| D17 | **Rôles direction et admin** : Direction : lecture seule des **listes** (candidats, pré-inscriptions), statistiques et radar des lacunes ; pas de fiche détaillée, QCM, entretien ni pièce ; peut publier une donnée officielle soumise par un autre (D-H). Admin plateforme : comptes, documents, banque QCM, jobs, journaux pseudonymisés, **sans** accès aux dossiers candidats. | « soumise par un autre » caduc : publication directe (29/11) |
| D18 | **Qui décide l'admission** : Le responsable académique de l'institution (IIT ou ISB) passe `admitted` / `waitlisted` / `rejected` / `enrolled` ; le responsable entretiens donne un avis. |  |
| D19 | **Éligibilité** : Calculée par le code et jointe au dossier, mais **non bloquante** à la création de la pré-inscription. |  |
| D20 | **Catalogue : séparation lecture / écriture** : Lecture publique sous `/catalogue/...` (publié et valide aujourd'hui seulement) ; écriture et brouillons sous `/staff/catalogue/{entity}` ; `valid_at` réservé au staff. |  |
| D21 | **Catalogue : modification d'une donnée publiée** : Ligne publiée **immuable** ; on crée une nouvelle version (`/new-version`). **Double validation** pour le catalogue, les frais, les conditions et les documents : `draft → pending_review` (`/submit`, resp. académique ou admin), puis `pending_review → published` (`/publish`, resp. académique de l'institution, **autre personne** que le soumetteur, sinon `403 FOUR_EYES_REQUIRED`), ou `/reject` (retour en brouillon, motif). Documents : indexés dès le dépôt, publication refusée tant que non indexés (`409 NOT_INDEXED_YET`). | Immuabilité gardée ; double validation REMPLACÉE (29/11) |
| D22 | **QCM** : Banque de questions validée par le staff (`/qcm-questions`, table `mcq_question`) ; l'IA compose chaque QCM depuis cette banque, le code contrôle et corrige ; le candidat ne voit **ni score ni corrigé**, il reçoit un retour qualitatif (`/qcms/{id}/feedback` = `mcq_attempt.candidate_feedback`) ; score et synthèse IA réservés au staff ; QCM non éliminatoire. | Complétée 24/11 : questions ouvertes ajoutées |
| D23 | **Rendez-vous** : Le rendez-vous est créé par le code (ou proposé par le staff) en statut `proposed` ; le candidat choisit un créneau (`/book`) puis confirme ; pas de création libre par le candidat. | À confirmer : SA-75 permet au candidat de réserver directement un créneau libre |
| D24 | **Équivalences** : Le candidat ne voit pas les propositions de l'IA ligne par ligne, seulement la décision finale ; la décision globale exige que toutes les lignes soient décidées. |  |
| D25 | **Agent et actions** : L'agent agit avec les droits de l'utilisateur, ne peut créer qu'un **brouillon** de pré-inscription et ne soumet jamais rien ; les actions passent par des `suggested_actions` à confirmer. |  |
| D26 | **Enums ajoutés par SA-5** : Noms et valeurs repris des décisions du 16/11 : `ConversationStatus` (open, closed, archived), `SlotStatus` (open, closed, cancelled), `CandidateDocumentReviewStatus` (pending, accepted, rejected), `McqQuestionStatus`, `KnowledgeGapStatus` (open, in_progress, resolved, dismissed), `PublicationStatus` + `pending_review`, `ConsentType` et `FeedbackReason` (SA-13), `BacSection` en clés françaises (C1). Restent proposés par SA-5 : `IndexStatus`, `SyncJobStatus`, `ProgrammeLevel`. | `pending_review` supprimé (29/11) |
| D27 | **Qui soumet, qui publie** : Catalogue (formations, cursus, conditions, frais) : un responsable IIT/ISB rédige et soumet ; un **autre** responsable de la même institution ou la direction publie ou renvoie. Documents RAG : admin ou responsable dépose et soumet ; responsable ou direction publie. L'admin ne publie jamais. Erreur dédiée `403 FOUR_EYES_REQUIRED` si la même personne soumet et publie (contrainte `published_by <> submitted_by`). | REMPLACÉE 29/11 : publication directe |
| D28 | **Consentements** : Endpoints `/candidates/me/consents`  ; types de SA-13 dont `raw_conversation_access` ; `data_processing` non retirable tant qu'un dossier est actif. |  |
| D29 | **Frais par année universitaire** : `GET /catalogue/programmes/{id}/fees` et `/admission-conditions` : une grille ou un jeu de conditions par année universitaire ; `academic_year` **obligatoire** ; sans elle, `422 ACADEMIC_YEAR_REQUIRED` avec `details.available_academic_years` ; l'agent demande l'année au candidat. Mêmes règles pour les outils `get_fees` et `get_admission_conditions`. |  |
| D30 | **Endpoints annexes** : Ajout de `/admin/users`, `/admin/agent-actions`, `/stats/funnel`, `/knowledge-gaps`, `/notifications` au-delà des domaines demandés. |  |

## SA-12 · Catalogue académique (E2)

| # | Décision | Depuis |
|---|---|---|
| D1 | **Type de clé primaire** : `uuid` + `gen_random_uuid()` partout |  |
| D2 | **Unicité des versions publiées** : Contrainte d'exclusion GiST partielle sur `daterange` (`btree_gist`) |  |
| D3 | **Sémantique des dates** : `[valid_from, valid_to)` : fin **exclue**, `valid_to NULL` = sans fin |  |
| D4 | **Ce qui est versionné** : Versions pour curriculum, admission_condition, fee_schedule, bridge ; programme/speciality/institution = une ligne par entité, publiable, éditée sur place |  |
| D5 | **`subject` non publiable** : visible uniquement via un cursus publié |  |
| D6 | **`academic_year` et clé d'exclusion des frais** : **Modifiée 16/11 (D-A)** : une grille officielle **par année universitaire** ; `academic_year` dans la clé de `ex_fee_schedule_one_published` ; `get_fees(programme/speciality, academic_year, date)` |  |
| D7 | **Précédence des grilles** : la plus spécifique l'emporte (spécialité > formation, année d'études > toutes) |  |
| D8 | **Énumérations** : `text + CHECK` |  |
| D9 | **Montants** : `numeric(12,3)` + `currency char(3) DEFAULT 'TND'` ; total annuel en colonne générée |  |
| D10 | **Frais en colonnes fixes** : inscription, scolarité, autres frais (+ libellé) |  |
| D11 | **Deux tables ajoutées** : `admission_subject_requirement`, `payment_installment` |  |
| D12 | **Séries du bac et clés de matières** : **Modifiée 16/11 (C1)** : clés **françaises** `snake_case`, identiques à SA-13 : `mathematiques`, `sciences_experimentales`, `sciences_techniques`, `sciences_informatique`, `economie_gestion`, `lettres`, `sport` ; `subject_key` en français (`mathematiques`, `physique`, `informatique`…). Stockage `text[]` + CHECK |  |
| D13 | **Catégories de candidats** : `new_bachelor`, `higher_education_graduate`, `transfer_student` |  |
| D14 | **Catégorie tarifaire** : `tunisian` / `foreign` |  |
| D15 | **Semestre** : numéro global 1..10 |  |
| D16 | **`updated_at`** : trigger générique `set_updated_at()` |  |
| D17 | **Version publiée figée** : règle de service SA-21 + trigger de garde proposé pour SA-17 |  |
| D18 | **Texte arabe** : colonnes `name_ar` optionnelles sur institution, programme, speciality, subject |  |
| D19 | **Double validation de la publication** : **Validée 16/11 (D-B, D-H)** : statut `pending_review`, colonnes `submitted_by` / `submitted_at` dans le bloc commun, `CHECK (published_by <> submitted_by)`, rejet `pending_review → draft`. Rôles : un responsable IIT/ISB soumet ; un autre responsable de la même institution ou la direction publie ; jamais l'admin plateforme | REMPLACÉE 29/11 : publication directe |
| D20 | **`academic_year` dans les autres clés d'exclusion** : **Validée 16/11 (D-I)** : `admission_condition` : **oui** (conditions par rentrée) ; `curriculum` : **non** (version valable jusqu'à son remplacement) ; `bridge` : non |  |
| D21 | **Journal d'audit du catalogue** : **Validée 16/11 (C5)** sur le principe. Mise en œuvre proposée : une table `catalogue_audit_log` append-only, trigger générique `audit_catalogue()`, auteur lu dans `app.current_user_id` (`SET LOCAL`), avant/après en `jsonb` |  |
| D22 | **Comportement de `get_fees` / `get_admission_conditions` sans année** : **Modifiée 16/11 (D-J)** : l'année est **obligatoire**. Sans elle, erreur structurée `ACADEMIC_YEAR_REQUIRED` avec la liste des années officielles publiées (Q1 bis, sans montants) ; l'agent demande l'année au candidat |  |

## SA-13 · Utilisateurs et candidatures (E2)

| # | Décision | Depuis |
|---|---|---|
| D1 | **Clés primaires** : uuid (gen_random_uuid()) partout, FK en uuid : convention commune E2 (SA-12 §0). |  |
| D2 | **Enums** : text + CHECK (col IN (...)) ; statuts repris tels quels de SA-3 ; listes nommées en section 5. |  |
| D3 | **Historique des statuts** : Une table générique status_history (entity_type, entity_id) + statut courant sur chaque entité. |  |
| D4 | **Table de validation humaine** : Pas de table dédiée : la validation est portée par l'entité (decided_by, reviewed_by) + status_history.requires_human ; vue v_pending_validation pour la file du staff. |  |
| D5 | **Propriété d'une conversation** : Deux FK exclusives (visitor_session_id XOR user_id) ; au rattachement, bascule + origin_visitor_session_id. |  |
| D6 | **Rattachement SA-29** : Table conversation_attachment portant conversation_attachment_status (SA-3). |  |
| D7 | **Jeton de session visiteur** : Seul le hash SHA-256 du jeton est stocké ; id uuid public distinct du jeton. |  |
| D8 | **Quotas visiteurs** : Compteurs dans visitor_session ; limites (30 messages) dans la config YAML. |  |
| D9 | **Appels d'outils et journal des agents** : tool_calls et sources en jsonb dans message (mémoire rejouable) ; détail complet de chaque étape dans agent_action_log, défini ici. |  |
| D10 | **Rôle 'system'** : Non stocké : le prompt système est un fichier versionné, référencé par prompt_version. |  |
| D11 | **Audio** : message.audio_storage_path + audio_purge_at = transcription + 7 jours ; suppression par le job purge. |  |
| D12 | **QCM** : Banque mcq_question obligatoire (draft / validated / retired, validée par le staff) ; l'IA compose à partir des questions validated ; copie figée dans mcq_attempt_item ; correction par code. | Complétée 24/11 : questions ouvertes ajoutées |
| D13 | **Matières d'un relevé** : Table fille academic_record_subject avec subject_key. |  |
| D14 | **Équivalence : IA vs humain** : Colonnes ai_* et final_* séparées sur chaque ligne ; decision selon SA-3 ; preregistration_id sur la demande. |  |
| D15 | **Rendez-vous** : slot_id NULL tant que 'proposed' (offered_slot_ids) ; index unique partiel sur slot_id pour scheduled/confirmed ; report = annulation + nouveau rendez-vous. |  |
| D16 | **Chevauchement de créneaux** : Contrainte EXCLUDE (btree_gist) par responsable. |  |
| D17 | **Entretien avant rendez-vous** : interview créé dès awaiting_scheduling, appointment_id NULL puis rempli. |  |
| D18 | **Décisions d'admission** : Portées par preregistration.status + decided_by obligatoire. |  |
| D19 | **Relances** : Table follow_up ; l'envoi passe par la table job générique (C3). |  |
| D20 | **Périmètre des responsables** : role.institution_id (iit_academic_lead → IIT). |  |
| D21 | **Rétention** : 24 h d'inactivité (7 j max), 30 messages, purge à +30 j, audio 7 j, anonymisation à 12 mois, bouton « oublier ma session ». |  |
| D22 | **Statuts absents de SA-3** : conversation_status, slot_status, mcq_question_status, knowledge_gap_status. |  |
| D23 | **Montants et notes** : Montants numeric(12,3) TND, notes numeric(4,2) 0..20. |  |
| D24 | **Journal d'audit du catalogue** : Non couvert par SA-13. |  |
| D25 | **Clés du bac et des matières** : Clés françaises snake_case : 7 sections (bac_section) et 18 matières (bac_subject_key), listes fermées par CHECK. |  |
| D26 | **Codes de langue** : fr, aeb_arab, aeb_latn, ar, en, mixed, unknown (SA-5). |  |
| D27 | **Accès du staff aux conversations** : Le staff voit conversation.summary + faits du profil ; le brut seulement si le dernier consentement raw_conversation_access est accordé (Q12). |  |
| D28 | **Score du QCM** : score et ai_summary réservés au staff ; candidate_feedback (qualitatif) montré au candidat ; non éliminatoire. |  |
| D29 | **Lacunes de connaissance** : Deux tables : knowledge_gap (groupe, statut, résolution) et knowledge_gap_question (une question, embedding) ; rattachement immédiat au groupe le plus proche, regroupement hebdomadaire. | Vecteurs dans Chroma (29/11) |
| D30 | **Idempotence** : Table idempotency_key (24 h, réponse rejouée, hash du corps) ; le chat utilise message.client_message_id. |  |
| D31 | **Motifs de retour** : feedback_reason : incorrect_information, outdated_information, not_understood, wrong_language, incomplete, other ; un retour par message. |  |
| D32 | **Notifications** : Table notification in-app ; l'e-mail est un job séparé (C3) lié par email_job_id. |  |
| D33 | **Rétention du journal des agents** : arguments / result mis à NULL après 90 jours ; mesures conservées. |  |
| D34 | **Secours LLM indisponible** : finish_reason = fallback_deterministic (réponse sans texte généré, D-E). |  |
| D35 | **Ville plutôt que gouvernorat** : candidate_profile.city (nom du champ SA-5). |  |

## SA-14 · Documents et synchronisation (E2)

| # | Décision | Depuis |
|---|---|---|
| D0 | **Conventions** : Alignement complet SA-12 ; `code` métier sur `document` seulement |  |
| D1 | **Séparation officiel / candidat** : **Tables séparées** (`candidate_attachment`) |  |
| D2 | **Dimension de l'embedding** : `vector(D)` fixe, D paramètre de migration (1024 provisoire) | REMPLACÉE 29/11 : vecteurs dans Chroma |
| D3 | **Filtre RAG** : **Jointure** (vue `v_searchable_chunk`) |  |
| D4 | **Index vectoriel** : **HNSW** cosinus (16 / 64) | REMPLACÉE 29/11 : Chroma |
| D5 | **Moment de l'indexation** : Job dès le dépôt (brouillon indexé, invisible, prévisualisation) |  |
| D6 | **Publication** : Refusée tant que la version n'est pas `indexed` |  |
| D7 | **Suppression** : Archivage, jamais de suppression physique (sauf brouillons) | Durcie 15/12 : les brouillons non plus ne sont jamais supprimés |
| D8 | **File de jobs** : Table `job` générique + worker Python (`SKIP LOCKED`) ; aussi e-mails, relances, analyse d'équivalence, purge |  |
| D9 | **Lien document ↔ programme** : `institution_id` (NULL = commun) + N-N `document_programme` |  |
| D10 | **Types de documents** : `official_guide`, `regulation`, `brochure`, `faq` |  |
| D11 | **Validité** : Motif SA-12 : `validity daterange` générée + `ex_document_version_validity` |  |
| D12 | **Rétention des pièces** : Purge en 2 étapes (`deleted_at`, puis fichier + ligne) par job `purge` ; colonne `retention_until` retirée |  |
| D13 | **Plein texte** : Colonne `tsv` générée + GIN dans le schéma ; fusion des scores par E4 |  |
| D14 | **Spécialisation de `job`** : Table fille `sync_job` (PK = FK) pour `vector_sync` ; payload jsonb typé (Pydantic) pour les autres types |  |
| D15 | **Configuration plein texte** : `'simple'` |  |
| D16 | **Rétention des jobs terminés** : 90 jours puis suppression (sauf `vector_sync` référencés par des chunks) |  |
| D17 | **Publication des documents** : Double validation : `pending_review`, `submitted_by`, `published_by <> submitted_by` | REMPLACÉE 29/11 : publication directe |
| D18 | **Référentiels partagés** : Langues SA-5 ; `review_status` = `candidate_document_review_status` |  |
| D19 | **Rôles de publication des documents** : Admin plateforme ou responsable IIT/ISB dépose et soumet ; responsable ou direction publie ; l'admin ne publie jamais ; contrainte `published_by <> submitted_by` | REMPLACÉE 29/11 : publication directe ; l'admin ne publie toujours pas |
