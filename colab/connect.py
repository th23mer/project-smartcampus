"""Relie l'application locale au modèle servi par Colab (`make colab-setup`, `make colab`).

Bibliothèque standard seulement : tourne sur le poste, hors des conteneurs.
- `setup` : une seule fois ; écrit l'adresse ngrok fixe et une clé dans `.env` ;
- `up` : à chaque session ; ouvre le notebook, attend le modèle, relance le backend, contrôle.
- `kaggle-setup` / `kaggle-up` : la même chose avec le notebook Kaggle (deuxième option) ; même
  adresse ngrok et même clé que Colab.
Dernier argument facultatif, le modèle : `qwen3-8b` (par défaut) ou `qwen3-14b`.
Le jeton ngrok ne passe jamais par ici : il va directement dans les secrets de Colab.
"""

from __future__ import annotations

import json
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / ".env"
REPO = "th23mer/project-smartcampus"
#: Par modèle : notebook Colab, notebook Kaggle, variable de .env du lien Kaggle personnel.
MODELS = {
    "qwen3-8b": (
        "colab/SmartCampus_Qwen3_8B.ipynb",
        "kaggle/SmartCampus_Qwen3_8B_kaggle.ipynb",
        "LLM_KAGGLE_NOTEBOOK_URL_8B",
    ),
    "qwen3-14b": (
        "colab/SmartCampus_Qwen3_14B.ipynb",
        "kaggle/SmartCampus_Qwen3_14B_kaggle.ipynb",
        "LLM_KAGGLE_NOTEBOOK_URL",
    ),
}
WAIT_MINUTES = 40


def read_env() -> dict[str, str]:
    if not ENV.is_file():
        sys.exit("ERREUR : fichier .env absent. Lancez : make env")
    pairs = (
        line.split("=", 1)
        for line in ENV.read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )
    return {k.strip(): v.strip().strip("\"'") for k, v in pairs}


def write_env(values: dict[str, str]) -> None:
    """Remplace les lignes existantes, ajoute les autres ; ne touche à rien d'autre."""
    left = dict(values)
    lines = []
    for line in ENV.read_text(encoding="utf-8").splitlines():
        key = line.split("=", 1)[0].strip()
        if key in values and "=" in line:
            if key in left:
                lines.append(f"{key}={left.pop(key)}")
            continue
        lines.append(line)
    lines += [f"{k}={v}" for k, v in left.items()]
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")


def clean_domain(text: str) -> str | None:
    """`https://nom.ngrok-free.app/` → `nom.ngrok-free.app` ; None si ce n'est pas un domaine."""
    domain = re.sub(r"^https?://", "", text.strip().lower()).split("/")[0]
    return domain if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", domain) else None


def published_blob(path: str) -> str | None:
    """`<branche>/<fichier>` sur GitHub : main, puis la branche courante ; None si absent."""
    current = subprocess.run(
        ["git", "branch", "--show-current"], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip()
    for branch in dict.fromkeys(b for b in ("main", current) if b):
        request = urllib.request.Request(
            f"https://raw.githubusercontent.com/{REPO}/{branch}/{path}", method="HEAD"
        )
        try:
            with urllib.request.urlopen(request, timeout=15):
                return f"{branch}/{path}"
        except OSError:
            continue
    return None


def notebook_link(model: str, kaggle: bool = False) -> str | None:
    """Lien à ouvrir (Colab) ou à importer (Kaggle) ; None si le notebook n'est pas sur GitHub."""
    blob = published_blob(MODELS[model][1 if kaggle else 0])
    if blob is None:
        return None
    if kaggle:
        return f"https://github.com/{REPO}/blob/{blob}"
    return f"https://colab.research.google.com/github/{REPO}/blob/{blob}"


def local_file(model: str, kaggle: bool = False) -> str:
    return f"pas encore sur GitHub, fichier à importer : {ROOT / MODELS[model][1 if kaggle else 0]}"


def setup(model: str) -> None:
    env = read_env()
    print("1. Compte gratuit : https://dashboard.ngrok.com/signup")
    print("2. Adresse fixe (« dev domain ») : https://dashboard.ngrok.com/domains\n")
    domain = clean_domain(input("Votre adresse ngrok : "))
    if domain is None:
        sys.exit("ERREUR : adresse non reconnue (exemple : mon-nom.ngrok-free.app).")
    base_url = f"https://{domain}/v1"
    # Relancé avec la même adresse : garder la clé déjà copiée dans Colab.
    key = env.get("LLM_API_KEY", "") if env.get("LLM_BASE_URL") == base_url else ""
    if len(key) < 32:
        key = secrets.token_urlsafe(32)
    write_env(
        {
            "LLM_BASE_URL": base_url,
            "LLM_MODEL": model,
            "LLM_API_KEY": key,
            "LLM_TIMEOUT_S": "90",
            "AGENT_TIMEOUT_S": "180",
            "LLM_PROBE_ENABLED": "true",
        }
    )
    print("\n.env est prêt. Dernière étape, dans Colab, panneau 🔑 Secrets :")
    print("  NGROK_AUTHTOKEN = https://dashboard.ngrok.com/get-started/your-authtoken")
    print(f"  LLM_API_KEY     = {key}")
    print("Autorisez l'accès du notebook aux deux. Ces valeurs ne vont jamais dans git.")
    print(f"\nNotebook : {notebook_link(model) or local_file(model)}")
    print("Ensuite, à chaque session : make colab")


def kaggle_setup(model: str) -> None:
    """Adresse ngrok et clé de Colab (créées au besoin), plus le lien du notebook Kaggle."""
    env = read_env()
    if not env.get("LLM_BASE_URL") or len(env.get("LLM_API_KEY", "")) < 32:
        setup(model)
    print(f"\nNotebook Kaggle ({model}) : Code > New Notebook > File > Import Notebook :")
    print(notebook_link(model, kaggle=True) or local_file(model, kaggle=True))
    url = input("Lien de votre notebook Kaggle (https://www.kaggle.com/code/...) : ").strip()
    if not re.fullmatch(r"https://www\.kaggle\.com/code/\S+", url):
        sys.exit("ERREUR : lien non reconnu (https://www.kaggle.com/code/...).")
    write_env({MODELS[model][2]: url})
    print("\nDans Kaggle : Settings > Accelerator > GPU T4 x2 et Internet on ;")
    print("Add-ons > Secrets : NGROK_AUTHTOKEN et LLM_API_KEY (valeur dans .env), cochés.")
    print("Ensuite, à chaque session : make kaggle")


def model_state(base_url: str, key: str, model: str) -> str:
    """`ready`, `other_model`, `offline` (pas encore prêt), `bad_key` ou `quota` (ngrok)."""
    request = urllib.request.Request(
        f"{base_url}/models", headers={"Authorization": f"Bearer {key}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            # llama-server répond quel que soit le nom demandé : vérifier ce qu'il sert vraiment.
            served = [m["id"] for m in json.load(response)["data"]]
            return "ready" if model in served else "other_model"
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            return "bad_key"
        body = exc.read(20000).decode(errors="replace")
        return "quota" if re.search(r"ERR_NGROK_72[57]\b", body) else "offline"
    except (OSError, ValueError, KeyError, TypeError):
        return "offline"


def wait_for_model(base_url: str, key: str, model: str, kaggle: bool = False) -> None:
    platform = "Kaggle" if kaggle else "Colab"
    state = model_state(base_url, key, model)
    if state == "offline":
        url = read_env().get(MODELS[model][2], "") if kaggle else notebook_link(model)
        if kaggle and not url:
            sys.exit(
                f"ERREUR : notebook Kaggle de {model} non configuré. "
                f"Lancez d'abord : make kaggle-setup MODEL={model}"
            )
        print(f"Notebook ({model}) : {url or local_file(model)}")
        run_all = "Run All" if kaggle else "Exécution > Tout exécuter"
        print(f"Dans le notebook : {run_all}. Attente du modèle (Ctrl+C pour arrêter)…")
        webbrowser.open(url or "https://colab.research.google.com/")
    deadline = time.monotonic() + WAIT_MINUTES * 60
    while state == "offline":
        if time.monotonic() > deadline:
            sys.exit(f"ERREUR : pas de modèle après {WAIT_MINUTES} min. Voir {platform}.")
        time.sleep(10)
        state = model_state(base_url, key, model)
    if state == "other_model":
        sys.exit(
            f"ERREUR : un autre modèle que {model} répond à cette adresse. "
            "Arrêter son notebook, puis relancer."
        )
    if state == "bad_key":
        sys.exit(
            f"ERREUR : clé refusée. Le secret LLM_API_KEY de {platform} doit être celui de .env."
        )
    if state == "quota":
        sys.exit("ERREUR : quota mensuel ngrok atteint. Voir https://dashboard.ngrok.com/usage")
    print(f"Modèle en ligne : {model}.")


def probe(port: str) -> None:
    """Une vraie question, par le backend."""
    request = urllib.request.Request(
        f"http://localhost:{port}/api/v1/llm/probe",
        data=json.dumps({"text": "Bonjour, présente-toi en une phrase."}).encode(),
        headers={"Content-Type": "application/json"},
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            body = response.read().decode()
    except urllib.error.HTTPError as exc:
        detail = exc.read(500).decode(errors="replace")
        sys.exit(f"ERREUR : le backend répond {exc.code} : {detail}")
    except OSError as exc:
        sys.exit(f"ERREUR : backend injoignable ({exc}). Voir : make logs SERVICE=backend")
    print(f"Réponse par l'application en {time.monotonic() - started:.0f} s : {body}")


def up(model: str, kaggle: bool = False) -> None:
    env = read_env()
    base_url, key = env.get("LLM_BASE_URL", "").rstrip("/"), env.get("LLM_API_KEY", "")
    if not base_url or not key:
        sys.exit("ERREUR : modèle non configuré. Lancez d'abord : make colab-setup")
    wait_for_model(base_url, key, model, kaggle)
    write_env({"LLM_MODEL": model})
    # Sans effet si les conteneurs tournent déjà avec ces réglages.
    subprocess.run(
        ["docker", "compose", "up", "-d", "--wait", "backend", "worker"], cwd=ROOT, check=True
    )
    probe(env.get("BACKEND_HOST_PORT") or "8000")
    print(f"Chat : http://localhost:{env.get('FRONTEND_HOST_PORT') or '3000'}")
    if kaggle:
        print("Après usage, dans Kaggle : Stop session.")
    else:
        print("Après usage, dans Colab : Exécution > Déconnecter et supprimer l'environnement.")


if __name__ == "__main__":
    commands = {
        "setup": setup,
        "up": up,
        "kaggle-setup": kaggle_setup,
        "kaggle-up": lambda model: up(model, kaggle=True),
    }
    chosen = sys.argv[2] if len(sys.argv) == 3 else "qwen3-8b"
    if len(sys.argv) not in (2, 3) or sys.argv[1] not in commands or chosen not in MODELS:
        sys.exit(f"Usage : connect.py setup|up|kaggle-setup|kaggle-up [{'|'.join(MODELS)}]")
    try:
        commands[sys.argv[1]](chosen)
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nArrêté.")
    except subprocess.CalledProcessError:
        sys.exit("ERREUR : les conteneurs n'ont pas démarré. Voir : make ps")
