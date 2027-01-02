"""Compare des modèles sur 60 questions (français, derja, Arabizi) : le premier geste de l'agent.

Même consigne, mêmes outils de lecture et même client LLM que l'application ; seul le modèle
change. Rien n'est exécuté : on regarde quel outil le modèle demande, avec quels arguments.
Une session par modèle servi, puis la comparaison (depuis `backend/`, sans base de données) :

    uv run python -m evals.slm_arabizi.run mesure qwen3-14b
    uv run python -m evals.slm_arabizi.run mesure qwen3-8b --model qwen3-8b
    uv run python -m evals.slm_arabizi.run compare qwen3-14b qwen3-8b

L'adresse et la clé viennent du `.env` (LLM_BASE_URL, LLM_API_KEY). Une mesure interrompue
reprend où elle s'est arrêtée ; `--neuf` recommence. `--jeu cases_v2.json` pose le second jeu.

Non mesuré : la réponse rédigée après le résultat d'un outil, et la qualité du français (les
textes sont gardés dans `resultats/` pour être relus).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from app.agents.agent_loop import AGENT_PROMPT
from app.agents.conversation_context import build_conversation_context
from app.agents.llm import chat_completion_target, chat_with_tools
from app.agents.prompts import render_prompt
from app.agents.routing import detect_intent
from app.agents.tools_registry import REGISTRY
from app.core.config import Settings, get_settings
from app.core.errors import AppError

HERE = Path(__file__).parent
RESULTS = HERE / "resultats"
LANGS = ("fr", "derja", "arabizi")
#: Date fixe : la consigne contient la date du jour, elle doit être la même pour tous les modèles.
TODAY = "2026-12-28"


def load_cases(name: str = "cases.json") -> list[dict[str, Any]]:
    return json.loads((HERE / name).read_text(encoding="utf-8"))["cases"]


def messages_for(text: str) -> list[dict[str, Any]]:
    """Même assemblage que `agent_loop._initial_messages`, sans historique."""
    turns = build_conversation_context([], text, max_history_messages=0)
    addendum = render_prompt(AGENT_PROMPT, {"today": TODAY})
    turns[0] = {"role": "system", "content": f"{turns[0]['content']}\n\n{addendum}"}
    return turns


def valid_arguments(name: str, arguments: str) -> bool:
    tool = REGISTRY.get(name)
    if tool is None:
        return False
    try:
        tool.input_model.model_validate(json.loads(arguments))
    except (ValueError, ValidationError):
        return False
    return True


def judge(case: dict[str, Any], calls: list[dict[str, str]], text: str | None) -> str:
    """`bon`, `precision` (question posée au candidat, à relire) ou `mauvais`."""
    expected = case["expected"]
    wanted = {expected, *case.get("accept", [])}
    if calls:
        return "bon" if calls[0]["name"] in wanted else "mauvais"
    if expected.startswith("none:"):
        return "bon"
    if "?" in (text or "") or "؟" in (text or ""):
        return "bon" if "ask" in wanted else "precision"
    return "mauvais"


def names_programme(case: dict[str, Any], calls: list[dict[str, str]]) -> bool | None:
    """La formation dite par le candidat est-elle dans l'appel ? `None` si rien à vérifier."""
    if not calls or not case.get("programme"):
        return None
    arguments = json.dumps(json.loads(calls[0]["arguments"]), ensure_ascii=False).lower()
    return any(word in arguments for word in case["programme"])


def result_path(label: str) -> Path:
    return RESULTS / f"{label}.json"


def save(label: str, model: str, rows: dict[int, dict[str, Any]]) -> None:
    RESULTS.mkdir(exist_ok=True)
    data = {"label": label, "model": model, "today": TODAY, "rows": list(rows.values())}
    result_path(label).write_text(
        json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )


async def served_models(settings: Settings, client: httpx.AsyncClient) -> list[str] | None:
    """Modèles annoncés par le serveur ; `None` s'il ne répond pas."""
    headers = {}
    if settings.llm_api_key is not None:
        headers["Authorization"] = f"Bearer {settings.llm_api_key.get_secret_value()}"
    url = f"{str(settings.llm_base_url).rstrip('/')}/models"
    try:
        response = await client.get(url, headers=headers, timeout=20)
        response.raise_for_status()
        return [m["id"] for m in response.json()["data"]]
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None


async def measure(
    label: str, model: str | None, timeout_s: float, fresh: bool, cases: str = "cases.json"
) -> int:
    settings = get_settings()
    # Délai large : on mesure la latence, on ne veut pas la confondre avec une erreur.
    update: dict[str, Any] = {"llm_timeout_s": timeout_s}
    if model:
        update["llm_model"] = model
    settings = settings.model_copy(update=update)
    target = chat_completion_target(settings)
    if target is None:
        print("LLM non configuré : LLM_BASE_URL et LLM_MODEL dans .env.")
        return 1
    tools = [t.openai_spec() for t in REGISTRY.values() if t.access == "read"]

    rows: dict[int, dict[str, Any]] = {}
    if result_path(label).exists() and not fresh:
        previous = json.loads(result_path(label).read_text(encoding="utf-8"))
        if previous["model"] != target[1]:
            print(f"{label} a été mesuré avec {previous['model']} : autre nom, ou --neuf.")
            return 1
        rows = {r["id"]: r for r in previous["rows"] if not r.get("error")}
        if rows and not rows.keys() <= {c["id"] for c in load_cases(cases)}:
            print(f"{label} a été mesuré sur un autre jeu de questions : autre nom, ou --neuf.")
            return 1

    failures = 0
    async with httpx.AsyncClient() as client:
        # llama-server ignore le nom demandé : sans ce contrôle, on mesurerait un autre modèle.
        served = await served_models(settings, client)
        if served is None or target[1] not in served:
            print(f"{target[1]} n'est pas servi. En ligne : {served or 'aucun modèle'}.")
            return 1
        for case in load_cases(cases):
            # Démarches guidées : le code décide, pas le modèle (voir la partie « routeur »).
            if case["expected"].startswith("route:") or case["id"] in rows:
                continue
            row: dict[str, Any] = {k: case[k] for k in ("id", "lang", "text", "expected")}
            try:
                result = await chat_with_tools(
                    settings, messages_for(case["text"]), client, tools=tools
                )
            except AppError as exc:
                rows[case["id"]] = row | {"error": str(exc.code)}
                failures += 1
                print(f"{case['id']:>2} {case['lang']:<8} ERREUR {exc.code}", flush=True)
                if failures == 3 and len(rows) == 3:
                    print("Trois échecs d'affilée dès le début : le modèle est-il en ligne ?")
                    save(label, target[1], rows)
                    return 1
                continue
            calls = [{"name": c.name, "arguments": c.arguments} for c in result.tool_calls]
            row |= {
                "calls": calls,
                "reply": result.text,
                "verdict": judge(case, calls, result.text),
                "arguments_ok": all(valid_arguments(**c) for c in calls) if calls else None,
                "programme_ok": names_programme(case, calls),
                "latency_s": round(result.latency_ms / 1000, 1),
                "tokens_in": result.tokens_in,
                "tokens_out": result.tokens_out,
            }
            rows[case["id"]] = row
            save(label, target[1], rows)
            shown = calls[0]["name"] if calls else (result.text or "")[:60]
            print(f"{case['id']:>2} {case['lang']:<8} {row['verdict']:<9} {shown}", flush=True)
    save(label, target[1], rows)
    report([label])
    return 1 if failures else 0


def router_report(cases: list[dict[str, Any]]) -> None:
    """Le routeur est du code : même résultat pour tous les modèles."""
    print("Routeur (code, identique pour tous les modèles)")
    for lang in LANGS:
        wanted = [c for c in cases if c["lang"] == lang and c["expected"].startswith("route:")]
        ok = [c for c in wanted if detect_intent(c["text"]) == c["expected"].split(":")[1]]
        print(f"  {lang:<8} démarches reconnues {len(ok)}/{len(wanted)}")
    for case in cases:
        found = detect_intent(case["text"])
        expected = case["expected"]
        if expected.startswith("route:"):
            if found != expected.split(":")[1]:
                print(f"    manquée : {case['id']} {case['text']}")
        elif found:
            print(f"    prise à tort pour {found} : {case['id']} {case['text']}")


def report(labels: list[str]) -> int:
    missing = [label for label in labels if not result_path(label).exists()]
    if missing:
        print("Pas encore mesuré :", ", ".join(missing))
        return 1
    header = ("modèle", "langue", "bons", "précision", "mauvais", "erreurs", "args", "médiane s")
    print("{:<16}{:<10}{:>7}{:>11}{:>9}{:>9}{:>8}{:>11}".format(*header))
    for label in labels:
        rows = json.loads(result_path(label).read_text(encoding="utf-8"))["rows"]
        for lang in (*LANGS, "total"):
            part = [r for r in rows if lang in (r["lang"], "total")]
            done = [r for r in part if not r.get("error")]
            count = {
                v: sum(r["verdict"] == v for r in done) for v in ("bon", "precision", "mauvais")
            }
            called = [r for r in done if r["calls"]]
            args = f"{sum(r['arguments_ok'] for r in called)}/{len(called)}"
            median = f"{statistics.median(r['latency_s'] for r in done):.1f}" if done else "-"
            print(
                f"{label:<16}{lang:<10}{count['bon']:>4}/{len(part):<3}{count['precision']:>10}"
                f"{count['mauvais']:>9}{len(part) - len(done):>9}{args:>8}{median:>11}"
            )
        named = [r["programme_ok"] for r in rows if r.get("programme_ok") is not None]
        if named:
            print(f"{label:<16}formation reprise dans l'appel : {sum(named)}/{len(named)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("mesure", help="interroge le modèle en ligne")
    run.add_argument("label", help="nom du fichier de résultats, par exemple qwen3-8b")
    run.add_argument("--model", help="remplace LLM_MODEL")
    run.add_argument("--timeout", type=float, default=180)
    run.add_argument("--neuf", action="store_true", help="recommence au lieu de reprendre")
    run.add_argument("--jeu", default="cases.json", help="fichier de questions")
    compare = commands.add_parser("compare", help="tableau par modèle et par langue")
    compare.add_argument("labels", nargs="+")
    commands.add_parser("routeur", help="contrôle du routeur, sans modèle")
    args = parser.parse_args()
    if args.command == "mesure":
        return asyncio.run(measure(args.label, args.model, args.timeout, args.neuf, args.jeu))
    if args.command == "compare":
        return report(args.labels)
    router_report(load_cases())
    return 0


if __name__ == "__main__":
    sys.exit(main())
