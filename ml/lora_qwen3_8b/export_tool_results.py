"""Résultats réels des outils (catalogue publié) pour les exemples `grounded_answer`.

Lecture seule. Depuis la racine du dépôt, application démarrée :

    docker compose exec -T backend uv run --frozen --no-sync python - \\
        < ml/lora_qwen3_8b/export_tool_results.py > ml/lora_qwen3_8b/data/tool_results.json
"""

import asyncio
import json
import uuid

from app.agents.tools_registry import CallerContext, execute_tool
from app.core.config import get_settings
from app.core.db import get_engine, get_sessionmaker

NAMES = [
    ("licence informatique", "IIT"), ("mécatronique", "IIT"), ("SEIER", "IIT"),
    ("génie civil", "IIT"), ("génie industriel", "IIT"), ("génie mécanique", "IIT"),
    ("génie des procédés", "IIT"), ("architecture", "IIT"), ("cybersécurité", "IIT"),
    ("business intelligence", "ISB"), ("comptabilité", "ISB"), ("marketing digital", "ISB"),
    ("MBA", "ISB"), ("droit privé", "ISB"), ("médecine", None), ("pharmacie", None),
]  # fmt: skip
CALLS = [("search_catalogue", {"query": q} | ({"institution": i} if i else {})) for q, i in NAMES]
CALLS += [("search_catalogue", {"institution": "IIT", "level": "preparatory"})]
CALLS += [
    (tool, {"programme_name": name, "academic_year": "2026-2027"})
    for tool in ("get_fees", "get_admission_conditions")
    for name in ("licence informatique", "cycle préparatoire")
]
# Année absente : l'outil dit lui-même que rien n'est publié, ou donne les années possibles.
CALLS += [("get_fees", {"programme_name": n}) for n in ("MBA", "génie civil", "licence mécatronique", "architecture")]
CALLS += [
    ("get_admission_conditions", {"programme_name": n})
    for n in ("génie industriel", "licence gestion", "cycle ingénieur", "licence", "master")
]
CALLS += [
    ("search_catalogue", {"query": "génie informatique"}),
    ("search_catalogue", {"institution": "IIT", "level": "engineering"}),
    ("search_catalogue", {"institution": "IIT", "level": "licence"}),
    ("search_catalogue", {"institution": "ISB", "level": "licence"}),
    ("explore_paths_from", {"programme_code": "PREPA"}),
    ("explore_paths_from", {"programme_code": "LIC-INFO"}),
    ("recommend_orientation", {"domain_keywords": ["informatique"]}),
]


async def main() -> None:
    out = []
    async with get_sessionmaker()() as session:
        for name, arguments in CALLS:
            ctx = CallerContext(session, get_settings(), uuid.uuid4())
            outcome = await execute_tool(name, arguments, ctx)
            out.append({"name": name, "arguments": arguments, "content": outcome.for_llm()})
        await session.rollback()
    await get_engine().dispose()
    print(json.dumps(out, ensure_ascii=False, indent=1))


asyncio.run(main())
