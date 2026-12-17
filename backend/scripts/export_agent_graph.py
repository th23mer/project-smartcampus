"""Exporte le schéma du graphe de l'agent (ADR-07) en Mermaid pour la soutenance.

Usage (depuis backend/) :
    uv run python scripts/export_agent_graph.py [chemin]   # défaut : ../docs/agent-graph.mmd

Le schéma est généré par LangGraph (`draw_mermaid()`, sous-graphes des scénarios dépliés) :
il suit toujours le code. Aucune base ni LLM n'est nécessaire.
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from app.agents.graph import compiled_graph  # noqa: E402

DEFAULT_OUTPUT = BACKEND_DIR.parent / "docs" / "agent-graph.mmd"


def main(argv: list[str]) -> int:
    output = Path(argv[1]) if len(argv) > 1 else DEFAULT_OUTPUT
    mermaid = compiled_graph().get_graph(xray=True).draw_mermaid()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(mermaid, encoding="utf-8")
    print(f"Schéma du graphe écrit dans {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
