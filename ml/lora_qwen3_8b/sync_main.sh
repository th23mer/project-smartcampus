#!/usr/bin/env bash
# Aligne la branche partagée du fine-tuning sur le travail de l'équipe, puis sur main.
# Fusion (merge), jamais de rebase ni de push forcé sur une branche partagée (AGENTS.md).
#
#   bash ml/lora_qwen3_8b/sync_main.sh
#
# À lancer au début de chaque séance de travail et après chaque pull request fusionnée dans main.
set -euo pipefail

BRANCH="feat/lora-qwen3-8b-kaggle"
cd "$(git rev-parse --show-toplevel)"

if [ "$(git branch --show-current)" != "$BRANCH" ]; then
  echo "Se placer d'abord sur la branche : git switch $BRANCH"
  exit 1
fi
if ! git diff --quiet || ! git diff --cached --quiet; then
  echo "Modifications non commitées : les commiter (ou git stash) avant de synchroniser."
  exit 1
fi

git fetch origin --prune

# 1. Le travail des autres membres sur la branche partagée.
if git ls-remote --exit-code --heads origin "$BRANCH" >/dev/null 2>&1; then
  if ! git merge --no-edit "origin/$BRANCH"; then
    echo "Conflit avec la branche partagée : le résoudre, git add, git commit, puis relancer ce script."
    exit 1
  fi
fi

# 2. main.
if ! git merge --no-edit origin/main; then
  echo "Conflit avec main : le résoudre, git add, git commit, puis relancer ce script."
  echo "Pour le notebook : garder train_lora_kaggle.py, puis python ml/lora_qwen3_8b/build_notebook.py."
  exit 1
fi

# 3. Contrôles (spec de l'agent à jour, notebook régénéré, exemples valides).
python ml/lora_qwen3_8b/check_alignment.py || {
  echo "Corriger les points ci-dessus, commiter, puis : git push origin $BRANCH"
  exit 1
}
echo "Prêt : git push origin $BRANCH"
