# Contexte du projet pour les agents

Ce que tout agent (ou nouveau membre) doit savoir **avant de coder**. Une décision inscrite ici ne se rediscute pas : on l'applique, ou on demande à Thamer de la changer.

> **Avant toute modification** : récupérer le code (`git switch main && git pull --ff-only`), puis créer une branche. **Ne jamais pousser sur `main`.** Règles complètes : [`01-projet.md`](01-projet.md), section « Git ».

| Fichier | Contenu | Quand |
|---|---|---|
| [`01-projet.md`](01-projet.md) | But, acteurs, équipe, règles Git et de travail | toujours |
| [`02-architecture.md`](02-architecture.md) | Composants, agent, données, invariants, éléments provisoires | toujours |
| [`03-decisions.md`](03-decisions.md) | Décisions en vigueur, remplacées, points ouverts | toujours |
| [`05-avancement.md`](05-avancement.md) | Ce qui est fait et ce qui reste | toujours |
| [`06-adr-07-architecture-agentique.md`](06-adr-07-architecture-agentique.md) | Architecture agentique : options comparées, qui fait quoi (agent, backend, humain) | en touchant à l'agent |
| [`04-registre-conception.md`](04-registre-conception.md) | Les 153 décisions détaillées de la conception | en cherchant un sujet précis |

## Si deux sources se contredisent
1. Ce que demande Thamer.
2. La décision la plus récente de `03-decisions.md`.
3. Le code, face à un document de conception.

Signaler l'écart au lieu de le corriger en silence.

## Tenir ce dossier à jour
- Nouvelle décision : dans `03-decisions.md`, avec la date et la raison, dans la même pull request.
- Décision changée : déplacer l'ancienne dans « Décisions remplacées ».
- Ce dépôt est **public** : aucun secret, aucune donnée personnelle, aucune remarque sur une personne.
