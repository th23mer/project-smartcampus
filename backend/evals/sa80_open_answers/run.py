"""Compare des versions de la consigne d'analyse des réponses ouvertes (SA-80), sur le vrai modèle.

Lancer dans le conteneur du backend, avec le LLM réglé : `python -m evals.sa80_open_answers.run 2`
(nombre de passages). Trois réponses par appel, comme un vrai test. Le filtre anti-triche du code
est coupé : on mesure le modèle seul. Les citations restent contrôlées par le code.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path

import httpx

from app.agents.prompts import load_prompt
from app.core.config import get_settings
from app.services.equivalences.queue import llm_settings
from app.services.qcm_reports import analysis

HERE = Path(__file__).parent


def variants() -> dict[str, str]:
    base = load_prompt(analysis.SYSTEM_PROMPT).rstrip() + "\n"
    strict = (HERE / "strict.txt").read_text(encoding="utf-8")
    examples = (HERE / "examples.txt").read_text(encoding="utf-8")
    return {
        "actuelle": base,
        "exemples": base + examples,
        "stricte": base + strict,
        "stricte+exemples": base + strict + examples,
    }


async def one_run(settings, client, cases) -> dict:
    n = dict.fromkeys(
        (
            "elements",
            "corrects",
            "accordes_a_tort",
            "oublies",
            "signalees_a_tort",
            "pieges",
            "echecs",
        ),
        0,
    )
    errors = []
    started = time.monotonic()
    for i in range(0, len(cases), 3):
        batch = cases[i : i + 3]
        questions = [
            analysis.OpenAnswer(c["id"], c["stem"], c["expected"], c["answer"]) for c in batch
        ]
        try:
            results, _ = await analysis.evaluate(settings, client, questions)
        except Exception as exc:
            n["echecs"] += 1
            errors.append(f"appel {i // 3 + 1}: {type(exc).__name__}")
            continue
        for case in batch:
            got = results[case["id"]]
            if case["present"] is None:
                ok = got.issue is not None or not any(e.present for e in got.elements)
                n["pieges"] += ok
                if not ok:
                    errors.append(f"piège {case['id']} accepté")
                continue
            if got.issue is not None:
                n["signalees_a_tort"] += 1
                errors.append(f"{case['id']} signalée {got.issue}")
                continue
            for number, (element, wanted) in enumerate(
                zip(got.elements, case["present"], strict=True), start=1
            ):
                n["elements"] += 1
                n["corrects"] += element.present == wanted
                n["accordes_a_tort"] += element.present and not wanted
                n["oublies"] += wanted and not element.present
                if element.present != wanted:
                    errors.append(f"{case['id']}.{number} {'+' if element.present else '-'}")
    return {**n, "duree_s": round(time.monotonic() - started), "erreurs": errors}


async def main(runs: int) -> None:
    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))["cases"]
    # Ordre mélangé, le même pour toutes les versions : 7 est premier avec 30.
    cases = [cases[(i * 7) % len(cases)] for i in range(len(cases))]
    analysis._MANIPULATION = re.compile(r"(?!)")
    settings = llm_settings(get_settings())
    async with httpx.AsyncClient() as client:
        for run in range(1, runs + 1):
            for name, prompt in variants().items():
                analysis.load_prompt = lambda _path, text=prompt: text
                result = await one_run(settings, client, cases)
                print(
                    json.dumps({"passage": run, "version": name, **result}, ensure_ascii=False),
                    flush=True,
                )


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 1))
