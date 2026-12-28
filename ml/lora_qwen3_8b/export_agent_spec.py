"""Exporte la consigne système et les schémas d'outils de l'agent pour l'entraînement LoRA.

Le notebook d'entraînement doit voir **exactement** ce que voit le LLM en production :
même consigne système (`chat_system_fr.txt` + `agent_tools_fr.txt`) et mêmes outils de
lecture (`llm_tools`). Sinon l'adaptateur apprend un format qui n'existe pas à l'inférence.

À lancer depuis `backend/` après chaque changement d'outil ou de consigne :

    uv run python ../ml/lora_qwen3_8b/export_agent_spec.py

Écrit `ml/lora_qwen3_8b/data/agent_spec.json` (à joindre au jeu de données Kaggle).
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND))

from app.agents.agent_loop import AGENT_PROMPT  # noqa: E402
from app.agents.conversation_context import SYSTEM_INSTRUCTION  # noqa: E402
from app.agents.prompts import load_prompt  # noqa: E402
from app.agents.tools_registry import REGISTRY  # noqa: E402

#: Consignes du choix dans une liste (route `scenario_llm`, `scenarios/base.extract_choice`).
EXTRACTION_SYSTEM = "scenarios/extraction_system_fr.txt"
EXTRACTION_USER = "scenarios/extraction_user_fr.txt"

OUT = Path(__file__).resolve().parent / "data" / "agent_spec.json"


def _git_commit() -> str | None:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=BACKEND,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def main() -> None:
    # Tous les outils de lecture, search_documents compris (montré au LLM quand le RAG est
    # configuré). L'admin peut en couper : l'entraînement voit la liste complète.
    tools = [t.openai_spec() for t in REGISTRY.values() if t.access == "read"]
    spec = {
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": _git_commit(),
        # Même assemblage que agent_loop._initial_messages ; {today} remplacé par exemple.
        "system_prompt_template": f"{SYSTEM_INSTRUCTION}\n\n{load_prompt(AGENT_PROMPT)}",
        "extraction_system_prompt": load_prompt(EXTRACTION_SYSTEM),
        "extraction_user_template": load_prompt(EXTRACTION_USER),
        "tool_names": [t["function"]["name"] for t in tools],
        "tools": tools,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{len(tools)} outils exportés dans {OUT}")


if __name__ == "__main__":
    main()
