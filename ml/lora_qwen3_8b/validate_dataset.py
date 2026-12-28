"""Contrôle local d'un jeu d'entraînement avant de l'envoyer sur Kaggle (sans dépendance).

    python ml/lora_qwen3_8b/validate_dataset.py ml/lora_qwen3_8b/data/exemples_format.jsonl
    python ml/lora_qwen3_8b/validate_dataset.py data/train.jsonl data/val.jsonl data/test.jsonl

Erreurs (code de sortie 1) : format, outil ou argument inconnu, argument obligatoire absent,
question du test présente à l'entraînement. Avertissements : réponse attendue qui ne semble pas
en français, test non écrit par l'équipe, langue ou tâche sous-représentée.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
TASKS = {"tool_call", "clarify", "grounded_answer", "choice", "fallback"}
LANGS = {"fr", "derja", "arabizi", "mix"}
SOURCES = {"humain", "augmente", "exemple_fictif"}
ARABIC = re.compile("[" + chr(0x0600) + "-" + chr(0x06FF) + "]")


def load(paths: list[Path]) -> list[tuple[str, dict]]:
    rows = []
    for path in paths:
        default_split = path.stem if path.stem in {"train", "val", "test"} else None
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            ex = json.loads(line)
            if default_split and "split" not in ex:
                ex["split"] = default_split
            rows.append((f"{path.name}:{n}", ex))
    return rows


def check(ex: dict, tools: dict[str, dict]) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    if ex.get("task") not in TASKS:
        errors.append(f"task inconnue : {ex.get('task')}")
    if ex.get("lang") not in LANGS:
        errors.append(f"lang inconnue : {ex.get('lang')}")
    if ex.get("source") not in SOURCES:
        warnings.append(f"source absente ou inconnue : {ex.get('source')}")
    messages = ex.get("messages") or []
    if not messages or messages[-1].get("role") != "assistant":
        errors.append("le dernier message doit être la réponse attendue (assistant)")
        return errors, warnings
    for m in messages:
        if m.get("role") not in {"user", "assistant", "tool"}:
            errors.append(f"rôle interdit : {m.get('role')} (la consigne système est ajoutée par le notebook)")
        for call in m.get("tool_calls") or []:
            name = call.get("function", {}).get("name")
            if name not in tools:
                errors.append(f"outil inconnu : {name}")
                continue
            args = call["function"].get("arguments") or {}
            args = json.loads(args) if isinstance(args, str) else args
            schema = tools[name]["parameters"]
            unknown = set(args) - set(schema.get("properties", {}))
            missing = set(schema.get("required", [])) - set(args)
            if unknown:
                errors.append(f"{name} : argument(s) inconnu(s) {sorted(unknown)}")
            if missing:
                errors.append(f"{name} : argument(s) obligatoire(s) absent(s) {sorted(missing)}")
    target = messages[-1]
    task = ex.get("task")
    if task == "tool_call" and not target.get("tool_calls"):
        errors.append("tool_call : la réponse attendue doit appeler un outil")
    if task in {"clarify", "grounded_answer", "fallback"}:
        if target.get("tool_calls"):
            errors.append(f"{task} : la réponse attendue est un texte, sans appel d'outil")
        elif ARABIC.search(target.get("content") or ""):
            warnings.append("réponse attendue en écriture arabe : elle doit être en français")
    if task == "grounded_answer" and not any(m.get("role") == "tool" for m in messages):
        errors.append("grounded_answer : le contexte doit contenir le résultat d'un outil")
    if task == "choice":
        if ex.get("prompt") != "extraction":
            errors.append('choice : ajouter "prompt": "extraction"')
        try:
            json.loads(target.get("content") or "")["value"]
        except (ValueError, KeyError, TypeError):
            errors.append('choice : la réponse attendue doit être {"value": ...}')
    return errors, warnings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--spec", type=Path, default=HERE / "data" / "agent_spec.json")
    args = parser.parse_args()
    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    tools = {t["function"]["name"]: t["function"] for t in spec["tools"]}
    rows = load(args.files)

    n_errors = 0
    for where, ex in rows:
        errors, warnings = check(ex, tools)
        n_errors += len(errors)
        for e in errors:
            print(f"ERREUR  {where} ({ex.get('id')}) : {e}")
        for w in warnings:
            print(f"attention {where} ({ex.get('id')}) : {w}")

    def first_user(ex: dict) -> str:
        return next((str(m["content"]).strip().lower() for m in ex.get("messages", []) if m.get("role") == "user"), "")

    test = [ex for _, ex in rows if ex.get("split") == "test"]
    rest = [ex for _, ex in rows if ex.get("split") in {"train", "val"}]
    leak = {first_user(e) for e in test} & {first_user(e) for e in rest}
    for question in sorted(leak):
        print(f"ERREUR  question du test aussi à l'entraînement : {question!r}")
    n_errors += len(leak)
    not_human = sum(e.get("source") != "humain" for e in test)
    if not_human:
        print(f"attention {not_human} exemple(s) de test non écrits par l'équipe (source != 'humain')")

    counts = Counter((ex.get("split", "?"), ex.get("lang")) for _, ex in rows)
    print("\nExemples par découpage et par langue :")
    for split in sorted({s for s, _ in counts}):
        line = ", ".join(f"{lang} {counts[(split, lang)]}" for lang in sorted(LANGS))
        print(f"  {split:>5} : {line}")
    tasks = Counter(ex.get("task") for _, ex in rows)
    print("Par tâche :", dict(tasks))
    print(f"\n{len(rows)} exemples, {n_errors} erreur(s).")
    return 1 if n_errors else 0


if __name__ == "__main__":
    sys.exit(main())
