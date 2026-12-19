# Consignes pour les agents de code

À lire avant toute modification, par l'agent comme par la personne qui l'utilise.

**Lire ensuite [`context/`](context/README.md)** : projet, architecture, décisions et avancement.

## Git : avant de toucher au code

1. **Récupérer le code d'abord** : `git switch main && git pull --ff-only`. Si ça échoue, s'arrêter et demander ; ne rien forcer.
2. **Regarder ce que les autres ont poussé** : `git fetch --prune && git branch -r`. Si la tâche existe déjà sur une branche ou dans `main`, prévenir son propriétaire au lieu de la refaire.
3. **Créer une branche depuis `main` à jour** : `git switch -c feat/sa-XX-sujet` (ou `fix/`, `docs/`). Une branche par tâche.
4. **Ne jamais pousser sur `main`**, ni commiter dessus, même pour une petite correction. Pousser sa branche, puis ouvrir une pull request.
5. **Avant la pull request** : reprendre `main` (`git fetch && git merge origin/main`), lancer les tests et le lint.
6. **Ne jamais réécrire ni supprimer la branche d'un autre**, ni forcer un push, sans son accord.
7. **L'auteur du commit est le membre de l'équipe**, jamais l'outil : vérifier `git config user.name` et `git config user.email`. Aucun nom d'assistant ou d'agent IA dans les commits (auteur, message, `Co-Authored-By`).

## Règles du projet

1. **Rien de faux dans l'application** : ni données inventées, ni réponse simulée, ni valeur en dur à la place d'un calcul ou d'un modèle. Ce qui manque s'affiche comme manquant. Les doublures du LLM et des embeddings restent dans `backend/tests/`.
2. **Le LLM ne calcule jamais** un montant, une date, une éligibilité, un droit ou un statut : le code le fait, exposé comme outil dans `backend/app/agents/tools_registry.py`.
3. **Un seul agent** : `backend/app/agents/graph.py`. Ajouter un outil ou un scénario, ne pas créer un second agent ni un second registre.
4. **Officiel ou rien** : seules les données publiées et valides sont montrées, avec leur source. Les frais passent par `get_fees`, jamais par la recherche documentaire.
5. **L'humain décide** : admission, orientation officielle, équivalence, publication.
6. **Migrations** : une seule tête Alembic. Vérifier `alembic heads` après avoir repris `main`, renuméroter la sienne si besoin.
7. Français pour les commentaires et les documents ; identifiants en anglais `snake_case`. Prompts dans `backend/prompts/`, jamais dans le code.
8. Aucun secret ni donnée personnelle réelle dans le dépôt, qui est public.
9. Ne pas coder la tâche d'un autre membre sans son accord.
10. Le sélecteur de rôle et les en-têtes `X-Dev-*` sont provisoires : ne rien construire dessus, les retirer dès que la connexion couvre tous les rôles (`context/02-architecture.md`).

## Vérifier son travail

```bash
make build && make up && make migrate
make test
make lint
```

Une seule session de tests à la fois sur la base de test. Ne pas lancer `make reset-db` sans demander : la base de développement est effacée.

Lancement et architecture : `README.md`, `backend/app/agents/README.md`.
