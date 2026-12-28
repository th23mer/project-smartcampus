"""Construit le notebook Kaggle à partir de train_lora_kaggle.py (format « percent »).

Le .py est la source (lisible dans une pull request) ; le .ipynb est généré :

    python ml/lora_qwen3_8b/build_notebook.py

Cellules : une ligne « # %% » ouvre une cellule de code, « # %% [markdown] » une cellule de
texte (le « # » de chaque ligne est retiré).
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "train_lora_kaggle.py"
TARGET = HERE / "SmartCampus_Qwen3_8B_LoRA_kaggle.ipynb"


def cells(text: str) -> list[dict]:
    out: list[dict] = []
    kind, lines = None, []

    def flush() -> None:
        if kind is None:
            return
        body = "\n".join(lines).strip("\n")
        if kind == "markdown":
            body = "\n".join(line[2:] if line.startswith("# ") else line.lstrip("#") for line in body.split("\n"))
        source = [line + "\n" for line in body.split("\n")]
        source[-1] = source[-1].rstrip("\n")
        cell = {"cell_type": kind, "metadata": {}, "source": source}
        if kind == "code":
            cell |= {"execution_count": None, "outputs": []}
        out.append(cell)

    for line in text.split("\n"):
        if line.startswith("# %%"):
            flush()
            kind, lines = ("markdown" if "[markdown]" in line else "code"), []
        else:
            lines.append(line)
    flush()
    return out


def main() -> None:
    notebook = {
        "cells": cells(SOURCE.read_text(encoding="utf-8")),
        "metadata": {
            "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
            "language_info": {"name": "python"},
            "kaggle": {"accelerator": "gpu", "isGpuEnabled": True, "isInternetEnabled": True},
        },
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    TARGET.write_text(json.dumps(notebook, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(notebook['cells'])} cellules écrites dans {TARGET.name}")


if __name__ == "__main__":
    main()
