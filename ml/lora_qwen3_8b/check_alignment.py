"""Vérifie que la branche du fine-tuning reste alignée sur main et sur le code de l'agent.

    python ml/lora_qwen3_8b/check_alignment.py

Contrôles (code de sortie 1 si l'un échoue) :
1. la branche n'est pas en retard sur origin/main (sinon : sync_main.sh) ;
2. agent_spec.json est à jour : aucun fichier qui définit les outils ou la consigne de l'agent
   n'a changé depuis le commit de l'export (sinon : réexporter, export_agent_spec.py) ;
3. le notebook correspond à sa source train_lora_kaggle.py (sinon : build_notebook.py) ;
4. les exemples du format passent le validateur.
Faire « git fetch origin » avant (sync_main.sh le fait).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))

from build_notebook import SOURCE, TARGET, cells  # noqa: E402

#: Fichiers dont dépendent la consigne et les schémas d'outils montrés au LLM.
SPEC_SOURCES = [
    "backend/app/agents/tools_registry.py",
    "backend/app/agents/agent_loop.py",
    "backend/app/agents/conversation_context.py",
    "backend/app/agents/scenarios/base.py",
    "backend/app/tools",
    "backend/app/schemas",
    "backend/prompts/agent_tools_fr.txt",
    "backend/prompts/chat_system_fr.txt",
    "backend/prompts/scenarios/extraction_system_fr.txt",
    "backend/prompts/scenarios/extraction_user_fr.txt",
]


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, encoding="utf-8")


def main() -> int:
    problems = []

    behind = git("rev-list", "--count", "HEAD..origin/main")
    if behind.returncode != 0:
        problems.append("origin/main introuvable : faire git fetch origin")
    elif int(behind.stdout.strip() or 0):
        problems.append(f"branche en retard de {behind.stdout.strip()} commit(s) sur main : lancer sync_main.sh")

    spec = json.loads((HERE / "data" / "agent_spec.json").read_text(encoding="utf-8"))
    commit = spec.get("git_commit")
    if not commit or git("cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
        problems.append(f"commit de l'export inconnu ({commit}) : réexporter agent_spec.json")
    else:
        changed = git("diff", "--name-only", commit, "HEAD", "--", *SPEC_SOURCES).stdout.split()
        if changed:
            problems.append(
                "outils ou consigne de l'agent modifiés depuis l'export "
                f"({commit}) : réexporter agent_spec.json (export_agent_spec.py). Fichiers : "
                + ", ".join(changed[:8])
            )

    expected = cells(SOURCE.read_text(encoding="utf-8"))
    current = json.loads(TARGET.read_text(encoding="utf-8"))["cells"] if TARGET.exists() else None
    if current != expected:
        problems.append("notebook différent de sa source : lancer build_notebook.py (ne pas modifier le .ipynb à la main)")

    validation = subprocess.run(
        [sys.executable, "-X", "utf8", str(HERE / "validate_dataset.py"), str(HERE / "data" / "exemples_format.jsonl")],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if validation.returncode != 0:
        problems.append("exemples_format.jsonl ne passe pas validate_dataset.py")

    for p in problems:
        print("✗", p)
    if not problems:
        print("✓ aligné sur main, agent_spec.json à jour, notebook régénéré, exemples valides")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
