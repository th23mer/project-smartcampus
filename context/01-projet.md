# Le projet

## En une phrase
SmartCampus AI est une plateforme conversationnelle et agentique d'orientation universitaire pour l'**IIT** (Licence, Prépa, Ingénierie) et l'**ISB**. Un candidat discute en français, en tunisien ou en Arabizi, par texte ou audio ; il reçoit une orientation justifiée, se pré-inscrit, passe un QCM ciblé et est suivi jusqu'au rendez-vous d'inscription. Les décisions officielles restent humaines.

## Cadre
- Cours d'IA générative, 3e année génie informatique, IIT Sfax, 2026-2027.
- Le backlog (tâches `SA-xx`) est dans « Project Supervision ». On le suit ; la créativité vient en plus.
- Le sujet impose d'**adapter au moins un modèle au tunisien / Arabizi** et d'évaluer objectivement compréhension, intentions et qualité des réponses.

## Acteurs
| Type | Accès |
|---|---|
| Visiteur | Sans compte, session temporaire, chat libre |
| Candidat (`candidate`) | Compte : profil, pré-inscription, équivalence, QCM, rendez-vous |
| Staff | Sous-rôles cumulables : `iit_academic_lead`, `isb_academic_lead`, `interview_lead`, `direction`, `platform_admin` |

Parcours : conversation → orientation → informations officielles → pré-inscription et QCM → entretien / rendez-vous → inscription. L'**équivalence** (étudiants en transfert) est un processus à part, ajouté par le backlog.

## Équipe
| Membre | Sprint 1 | Sprint 2 (répartition du 15/12/2026) |
|---|---|---|
| Thamer | E2 données et catalogue (SA-10) | SA-41, 42, 46, 48, 49, 50 |
| Yosr | E1 architecture (SA-1) | SA-74 à 80 |
| Mariem | E3 visiteurs, mémoire, authentification (SA-23) | SA-65, 66, 67, 70, 71, 72 |
| Waddah | E4 évaluation des LLM (SA-32 à 34) | SA-55, 61, 62, 63 |
| Oussema (aussi écrit « Ossema ») | E4 intégration du LLM (SA-36 à 38) | SA-44, 45, 53, 54, 57, 58 |

Ne pas coder la tâche d'un autre sans l'accord de Thamer : passer par une interface.

## Git : avant de toucher au code

1. **Récupérer le code d'abord** : `git switch main && git pull --ff-only`. Si ça échoue, s'arrêter et demander ; ne rien forcer.
2. **Regarder ce que les autres ont poussé** : `git fetch --prune && git branch -r`. Si la tâche existe déjà sur une branche ou dans `main`, prévenir son propriétaire au lieu de la refaire.
3. **Créer une branche depuis `main` à jour** : `git switch -c feat/sa-XX-sujet` (ou `fix/`, `docs/`). Une branche par tâche.
4. **Ne jamais pousser sur `main`**, ni commiter dessus, même pour une petite correction. Pousser sa branche, puis ouvrir une pull request.
5. **Avant la pull request** : reprendre `main` (`git fetch && git merge origin/main`), lancer les tests et le lint.
6. **Ne jamais réécrire ni supprimer la branche d'un autre**, ni forcer un push, sans l'accord de Thamer.
7. **L'auteur du commit est le membre de l'équipe**, jamais l'outil : vérifier `git config user.name` et `git config user.email`. Aucun nom d'assistant ou d'agent IA dans les commits (auteur, message, `Co-Authored-By`).

## Règles de travail
- **Demander à Thamer** toute décision non triviale, en choix multiple avec une option recommandée.
- **Français** pour les documents et les commentaires de code ; identifiants en anglais `snake_case` (exception : séries du bac et matières).
- Commits conventionnels (`feat`, `fix`, `docs`…) avec la clé de la tâche. Règles Git : section précédente.
- **Rien de faux dans l'application** : ni données inventées, ni réponse simulée, ni valeur en dur à la place d'un calcul ou d'un modèle. Ce qui manque s'affiche comme manquant. Les doublures (LLM, embeddings) restent dans `backend/tests/`.
- Tout modèle pris sur étagère est signalé et justifié dans `03-decisions.md`. Une bibliothèque n'est pas un modèle.
- Aucun secret, aucune donnée personnelle réelle, aucun support de cours protégé dans un dépôt public. Ce dépôt est public.
- Ne jamais lancer `make reset-db` sans demander : la base de dev est effacée.
- Une seule session pytest à la fois sur `db-test`.
