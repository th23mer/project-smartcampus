# %% [markdown]
# # SmartCampus AI — Fine-tuning QLoRA de Qwen3-8B (Kaggle)
#
# **But** : adapter Qwen3-8B pour qu'il **comprenne le français, la derja et l'Arabizi** et **réponde toujours en français**, en appelant les bons outils de l'agent (décision du 23/12/2026).
#
# Même démarche que l'atelier 4 (résumé avec GPT-2) : SFT avec le contexte masqué (`-100`), LoRA/QLoRA avec PEFT, jeux train / validation / test séparés, comparaison **avant / après** sur le même test.
#
# **Avant de lancer**
# 1. *Settings → Accelerator* : **GPU T4** (un seul GPU est utilisé). *Internet* : **activé** (téléchargement du modèle, ~16 Go).
# 2. *Add-ons → Secrets* : `HF_TOKEN` (jeton Hugging Face en **écriture**), coché pour ce notebook.
# 3. *Save Version → Save & Run All* : le calcul tourne sans navigateur ouvert.
#
# **Rien à réimporter ensuite.** Le notebook lit dans GitHub le réglage actif (`runs/active.json`), les phrases et les outils, et construit le jeu de données. Chaque point de sauvegarde part dans un dépôt Hugging Face **privé** ; relancer le notebook reprend au dernier. Pour travailler un autre aspect : un nouveau fichier dans `runs/` (voir `README.md`).
#
# **Sorties** (`/kaggle/working`, et dans le dépôt privé) : `adapter/` (LoRA), `metrics_*.csv`, `predictions_*.jsonl`, `loss.png`, `run_info.json`.
#
# Fichier généré depuis `ml/lora_qwen3_8b/train_lora_kaggle.py` par `build_notebook.py` : modifier le `.py`, pas le notebook.

# %%
%pip install -q -U "transformers==5.27.1" "peft==0.22.0" "bitsandbytes==0.51.0" "accelerate>=1.0" "datasets>=3.0" sacrebleu rouge-score

# %%
import glob
import json
import math
import os
import random
import re
import sys
import time
from collections import Counter
from pathlib import Path

# À placer avant torch : limite la fragmentation de la mémoire GPU.
os.environ["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"

import bitsandbytes
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import peft
import torch
import torch.nn.functional as F
import transformers
from datasets import Dataset
from peft import LoraConfig, PeftModel, get_peft_model
from rouge_score import rouge_scorer
from sacrebleu.metrics import CHRF
from transformers import AutoConfig, AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, Trainer, TrainerCallback, TrainingArguments
from transformers.integrations import sdpa_attention

assert torch.cuda.is_available(), "Aucun GPU : choisir l'accélérateur GPU T4 dans Settings."
print("GPU :", torch.cuda.get_device_name(0), "| nombre :", torch.cuda.device_count())
VERSIONS = {
    "torch": torch.__version__,
    "transformers": transformers.__version__,
    "peft": peft.__version__,
    "bitsandbytes": bitsandbytes.__version__,
}
print(VERSIONS)

# %% [markdown]
# ## Réglages
# Toutes les valeurs du run sont ici et sont recopiées dans `run_info.json`.

# %%
CFG = {
    "model_id": "Qwen/Qwen3-8B",
    # True : essai rapide de la chaîne sur exemples_format.jsonl (5 pas, aucun résultat utile).
    "smoke_test": True,
    # Consigne + 7 schémas d'outils = ~4 750 jetons avant la conversation (mesuré le 23/12 au
    # commit ac7fa9c) : la longueur réelle de chaque exemple est affichée en partie 2.
    "max_seq_len": 6144,
    "lora_r": 16,
    "lora_alpha": 32,
    "lora_dropout": 0.05,
    "target_modules": ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
    "learning_rate": 2e-4,
    "epochs": 2,
    "batch_size": 1,
    "grad_accum": 8,
    "warmup_share": 0.05,
    "eval_steps": 100,
    "save_steps": 100,
    "seed": 42,
    # Mesurer le modèle de base sur le même test, avant l'entraînement.
    "eval_baseline": True,
    # None : tout le test ; un entier pour aller plus vite.
    "max_eval_examples": None,
    "max_new_tokens": 512,
    # Reprise : chemin d'un checkpoint (sortie d'une version précédente ajoutée en entrée).
    "resume_from": None,
    # Arrêt propre avant la limite de session de Kaggle : sauvegarde, puis reprise au lancement suivant.
    "max_hours": 9,
    # Convertit l'adaptateur pour llama-server --lora (partie 8, à vérifier au premier essai).
    "export_gguf": True,
    # Date mise dans la consigne quand un exemple n'en donne pas.
    "default_today": "2026-12-23",
}
OUT = Path("/kaggle/working")
T_START = time.time()

# %% [markdown]
# ### Réglage actif, sauvegarde et reprise
# Le dépôt privé `smartcampus-lora-<run>` garde : le jeu de données exact, le dernier point de sauvegarde (`last-checkpoint/`), puis l'adaptateur, les mesures et `run_info.json` (run terminé).

# %%
import shutil
import subprocess

from huggingface_hub import HfApi, snapshot_download
from kaggle_secrets import UserSecretsClient

GITHUB = "https://github.com/th23mer/project-smartcampus"
# Branche de travail d'abord ; main une fois la branche fusionnée et supprimée.
BRANCHES = ["feat/lora-qwen3-8b-kaggle", "main"]
SRC = Path("/tmp/smartcampus")

for branch in BRANCHES:
    shutil.rmtree(SRC, ignore_errors=True)
    clone = ["git", "clone", "-q", "--depth", "1", "--branch", branch, GITHUB, str(SRC)]
    if subprocess.run(clone).returncode == 0:
        break
else:
    raise RuntimeError("Dépôt GitHub illisible : vérifier Settings → Internet.")
LORA_DIR = SRC / "ml" / "lora_qwen3_8b"
DATA_DIR = LORA_DIR / "data"

active = json.loads((LORA_DIR / "runs" / "active.json").read_text(encoding="utf-8"))
RUN = json.loads((LORA_DIR / "runs" / f"{active['run']}.json").read_text(encoding="utf-8"))
unknown = set(RUN["config"]) - set(CFG)
assert not unknown, f"Réglages inconnus dans runs/{active['run']}.json : {sorted(unknown)}"
CFG |= RUN["config"]
CFG["smoke_test"] = bool(active["smoke_test"])
RUN_NAME = "essai" if CFG["smoke_test"] else active["run"]

try:
    HF_TOKEN = UserSecretsClient().get_secret("HF_TOKEN")
except Exception:
    raise RuntimeError("Secret HF_TOKEN absent ou non coché : sans lui, le travail serait perdu.") from None
hub = HfApi(token=HF_TOKEN)
HF_USER = hub.whoami()["name"]


def repo_of(run):
    return f"{HF_USER}/smartcampus-lora-{run}"


HUB_REPO = repo_of(RUN_NAME)
hub.create_repo(HUB_REPO, private=True, exist_ok=True)
assert hub.repo_info(HUB_REPO).private, f"{HUB_REPO} est public : le rendre privé avant de continuer."
saved = set(hub.list_repo_files(HUB_REPO))
if "run_info.json" in saved and not CFG["smoke_test"]:
    raise RuntimeError(f"Le run {RUN_NAME} est terminé. Créer un nouveau fichier dans runs/ et l'activer.")
RESUMING = "last-checkpoint/trainer_state.json" in saved and not CFG["smoke_test"]

if RESUMING:
    # Le jeu exact du début du run, même si les phrases ont changé depuis dans GitHub.
    local = snapshot_download(
        HUB_REPO, token=HF_TOKEN, local_dir="/tmp/reprise", allow_patterns=["last-checkpoint/*", "dataset/*", "metrics_base*"]
    )
    DATA_DIR = Path(local) / "dataset"
    CFG["resume_from"] = str(Path(local) / "last-checkpoint")
    print("Reprise du run", RUN_NAME, "depuis", HUB_REPO)
else:
    subprocess.run([sys.executable, str(LORA_DIR / "build_dataset.py")], check=True)
    hub.upload_folder(
        repo_id=HUB_REPO, folder_path=str(DATA_DIR), path_in_repo="dataset", allow_patterns=["*.jsonl", "agent_spec.json"],
        commit_message="Jeu de données du run",
    )
    print("Nouveau run", RUN_NAME, "→", HUB_REPO, "| parent :", RUN["parent"])

random.seed(CFG["seed"])
np.random.seed(CFG["seed"])
torch.manual_seed(CFG["seed"])

# %% [markdown]
# ## Partie 1 — Données : chargement, contrôle et découpage

# %%
def find_input(name):
    if (DATA_DIR / name).exists():
        return DATA_DIR / name
    hits = sorted(glob.glob(f"/kaggle/input/**/{name}", recursive=True))
    if hits:
        return Path(hits[0])
    return Path(name) if Path(name).exists() else None


def read_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


spec_path = find_input("agent_spec.json")
assert spec_path, "agent_spec.json introuvable : l'ajouter au jeu de données (export_agent_spec.py)."
SPEC = json.loads(spec_path.read_text(encoding="utf-8"))
TOOL_NAMES = set(SPEC["tool_names"])
print("Consigne et outils du commit", SPEC.get("git_commit"), "exportés le", SPEC.get("exported_at"))
print("Outils :", sorted(TOOL_NAMES))

if CFG["smoke_test"]:
    path = find_input("exemples_format.jsonl")
    assert path, "exemples_format.jsonl introuvable dans le jeu de données."
    rows = read_jsonl(path)
else:
    rows = []
    for split in ("train", "val", "test"):
        path = find_input(f"{split}.jsonl")
        if path:
            rows += [{**r, "split": split} for r in read_jsonl(path)]
    if not rows:
        path = find_input("dataset.jsonl")
        assert path, "Aucun fichier de données : train/val/test.jsonl ou dataset.jsonl."
        rows = read_jsonl(path)
print(len(rows), "exemples lus")

# %%
TASKS = {"tool_call", "clarify", "grounded_answer", "choice", "fallback"}
LANGS = {"fr", "derja", "arabizi", "mix"}


def check(ex):
    errors = []
    if ex.get("task") not in TASKS:
        errors.append(f"task inconnue : {ex.get('task')}")
    if ex.get("lang") not in LANGS:
        errors.append(f"lang inconnue : {ex.get('lang')}")
    messages = ex.get("messages") or []
    if not messages or messages[-1].get("role") != "assistant":
        errors.append("le dernier message doit être la réponse attendue (assistant)")
    if not any(m.get("role") == "user" for m in messages):
        errors.append("aucun message user")
    for m in messages:
        for call in m.get("tool_calls") or []:
            name = call.get("function", {}).get("name")
            if name not in TOOL_NAMES:
                errors.append(f"outil inconnu : {name}")
    return errors


bad = {ex.get("id", i): e for i, ex in enumerate(rows) if (e := check(ex))}
for key, errors in list(bad.items())[:20]:
    print("✗", key, errors)
assert not bad, f"{len(bad)} exemple(s) invalide(s) : corriger le jeu (validate_dataset.py en local)."


def stratified_split(rows, val_share=0.1, test_share=0.1, seed=42):
    """Découpage par (langue, tâche), pour que chaque langue soit mesurée."""
    rng = random.Random(seed)
    groups = {}
    for r in rows:
        groups.setdefault((r["lang"], r["task"]), []).append(r)
    for items in groups.values():
        rng.shuffle(items)
        n = len(items)
        n_test = max(1, round(n * test_share)) if n >= 3 else 0
        n_val = max(1, round(n * val_share)) if n >= 3 else 0
        for i, r in enumerate(items):
            r["split"] = "test" if i < n_test else "val" if i < n_test + n_val else "train"


if any("split" not in r for r in rows):
    print("Pas de champ split : découpage stratifié par (langue, tâche).")
    stratified_split(rows, seed=CFG["seed"])

train_rows = [r for r in rows if r["split"] == "train"]
val_rows = [r for r in rows if r["split"] == "val"]
test_rows = [r for r in rows if r["split"] == "test"]


def first_user(r):
    return next(str(m["content"]) for m in r["messages"] if m["role"] == "user").strip().lower()


# Le test ne doit jamais recouper l'entraînement, et doit être écrit par l'équipe.
leak = {first_user(r) for r in test_rows} & {first_user(r) for r in train_rows + val_rows}
assert not leak, f"Questions du test présentes à l'entraînement : {sorted(leak)[:5]}"
not_human = [r.get("id") for r in test_rows if r.get("source") != "humain"]
if not_human and not CFG["smoke_test"]:
    print(f"⚠ {len(not_human)} exemple(s) de test non écrits par l'équipe : résultats optimistes.")

stats = pd.DataFrame([{"split": r["split"], "task": r["task"], "lang": r["lang"]} for r in rows])
display(pd.crosstab([stats.split, stats.task], stats.lang, margins=True))

# %% [markdown]
# ## Partie 2 — Gabarit de chat de Qwen3 et masquage des labels
# Un exemple = un contexte (consigne système + outils + messages) → **une** réponse attendue (le dernier message). Comme dans l'atelier 4, seuls les jetons de la réponse comptent dans la perte (`-100` ailleurs).
#
# La consigne et les schémas d'outils viennent de `agent_spec.json`, exporté du code de l'agent : le modèle est entraîné sur **exactement** ce qu'il voit en production. Le gabarit est celui de Qwen3 sans raisonnement, comme llama-server en production (`--jinja --reasoning-budget 0`).

# %%
tok = AutoTokenizer.from_pretrained(CFG["model_id"])
tok.padding_side = "right"
if tok.pad_token is None:
    tok.pad_token = tok.eos_token


def system_prompt(ex):
    if ex.get("prompt") == "extraction":
        return SPEC["extraction_system_prompt"]
    return SPEC["system_prompt_template"].replace("{today}", ex.get("today") or CFG["default_today"])


def tools_for(ex):
    return None if ex.get("prompt") == "extraction" else SPEC["tools"]


def as_template_message(m):
    m = dict(m)
    if m.get("content") is None:
        m["content"] = ""
    return m


def split_example(ex):
    messages = [{"role": "system", "content": system_prompt(ex)}]
    messages += [as_template_message(m) for m in ex["messages"]]
    return messages[:-1], messages[-1]


def render(messages, tools, generation_prompt):
    return tok.apply_chat_template(
        messages,
        tools=tools,
        add_generation_prompt=generation_prompt,
        enable_thinking=False,
        tokenize=False,
    )


def build_features(ex):
    context, target = split_example(ex)
    tools = tools_for(ex)
    prompt = render(context, tools, True)
    full = render([*context, target], tools, False)
    if not full.startswith(prompt):
        return None, "prefixe_different"
    prompt_ids = tok(prompt, add_special_tokens=False)["input_ids"]
    full_ids = tok(full, add_special_tokens=False)["input_ids"]
    if full_ids[: len(prompt_ids)] != prompt_ids:
        return None, "frontiere_de_jetons"
    if len(full_ids) > CFG["max_seq_len"]:
        return None, "trop_long"
    labels = [-100] * len(prompt_ids) + full_ids[len(prompt_ids):]
    return {"input_ids": full_ids, "attention_mask": [1] * len(full_ids), "labels": labels}, None


def featurize(rows, name):
    features, dropped, lengths = [], Counter(), []
    for ex in rows:
        feature, why = build_features(ex)
        if feature:
            features.append(feature)
            lengths.append(len(feature["input_ids"]))
        else:
            dropped[why] += 1
    if lengths:
        print(
            f"{name} : {len(features)} gardés, écartés {dict(dropped)} | jetons : "
            f"min {min(lengths)}, médiane {int(np.median(lengths))}, max {max(lengths)}"
        )
    return features


train_feats = featurize(train_rows, "train")
val_feats = featurize(val_rows, "val")
assert train_feats, "Aucun exemple d'entraînement utilisable."

# %%
sample = train_feats[0]
learned = [t for t, label in zip(sample["input_ids"], sample["labels"]) if label != -100]
print("Jetons du contexte (masqués) :", sum(label == -100 for label in sample["labels"]))
print("Jetons appris :", len(learned))
print("--- Ce que le modèle apprend à produire ---")
print(tok.decode(learned))

# %% [markdown]
# ## Partie 3 — Qwen3-8B en 4 bits (QLoRA)
# Le T4 n'a pas de bf16 : calculs en fp16. Le corps du modèle est figé en 4 bits (NF4) ; seuls les adaptateurs LoRA seront entraînés.

# %%
bnb = BitsAndBytesConfig(
    load_in_4bit=True,
    bnb_4bit_quant_type="nf4",
    bnb_4bit_use_double_quant=True,
    bnb_4bit_compute_dtype=torch.float16,
)

# Attention économe en mémoire. Sans masque, transformers 5 active `enable_gqa`, que l'attention
# économe de PyTorch ne gère pas ; sur T4, il ne reste alors que le calcul complet : une matrice de
# 2,7 Go par couche pour ~4 750 jetons. Sans cette option, les clés sont répétées : même résultat.
if hasattr(sdpa_attention, "use_gqa_in_sdpa"):
    sdpa_attention.use_gqa_in_sdpa = lambda *args, **kwargs: False


def split_device_map(n_layers, n_gpus):
    """Moitié des couches sur chaque T4. Le Trainer reconnaît ce partage et garde des lots de 1."""
    if n_gpus < 2:
        return {"": 0}
    layers = {f"model.layers.{i}": int(i >= n_layers // 2) for i in range(n_layers)}
    return {"model.embed_tokens": 0, "model.rotary_emb": 0, **layers, "model.norm": 1, "lm_head": 1}


def gpu_memory(read):
    return " + ".join(f"{read(i) / 1e9:.1f}" for i in range(torch.cuda.device_count())) + " Go"


# Un seul T4 ne suffit pas pour ~4 750 jetons par exemple (mémoire dépassée au premier essai, 28/12).
if torch.cuda.device_count() < 2:
    print("⚠ Un seul GPU : choisir GPU T4 x2 dans Settings, sinon la mémoire risque de manquer.")
n_layers = AutoConfig.from_pretrained(CFG["model_id"]).num_hidden_layers
model = AutoModelForCausalLM.from_pretrained(
    CFG["model_id"],
    quantization_config=bnb,
    device_map=split_device_map(n_layers, torch.cuda.device_count()),
    dtype=torch.float16,
)
model.config.pad_token_id = tok.pad_token_id
print("Mémoire GPU après chargement :", gpu_memory(torch.cuda.memory_allocated))

# %% [markdown]
# ## Partie 4 — Évaluation (identique avant et après l'entraînement)
# Résultats par langue et par tâche :
# - **appel d'outil** : JSON valide, bon outil, arguments exacts, arguments « souples » (formation désignée par son code, son id ou son nom ; autres valeurs exactes) ;
# - **réponse en texte** (précision, réponse fondée, repli) : aucun outil appelé à tort, **réponse en français**, **chiffres fidèles** (tout chiffre de la réponse figure dans le contexte), chrF et ROUGE-L face à la référence ;
# - **choix dans une liste** : bonne valeur ;
# - latence par exemple.
#
# Le contrôle « en français » est une règle simple (écriture arabe, mots d'Arabizi, mots outils français) : relire les prédictions signalées.

# %%
TOOL_CALL = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)
THINK = re.compile(r"<think>.*?</think>", re.S)


def parse_output(text):
    text = THINK.sub("", text.split("<|im_end|>")[0]).strip()
    calls, invalid = [], 0
    for raw in TOOL_CALL.findall(text):
        try:
            obj = json.loads(raw)
            calls.append((obj["name"], obj.get("arguments") or {}))
        except (ValueError, KeyError, TypeError):
            invalid += 1
    return TOOL_CALL.sub("", text).strip(), calls, invalid


def reference_calls(target):
    calls = []
    for call in target.get("tool_calls") or []:
        args = call["function"].get("arguments") or {}
        calls.append((call["function"]["name"], json.loads(args) if isinstance(args, str) else args))
    return calls


def norm(value):
    if isinstance(value, dict):
        return clean(value)
    if isinstance(value, list):
        return [norm(v) for v in value]
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = " ".join(value.lower().split())
        try:
            return float(text.replace(",", "."))
        except ValueError:
            return text
    return value


def clean(args):
    return {k: norm(v) for k, v in (args or {}).items() if v not in (None, "", [], {})}


ID_KEYS = {"programme_code", "programme_id", "programme_name"}


def args_soft(pred, ref):
    p, r = clean(pred), clean(ref)
    ids_ok = not (ID_KEYS & r.keys()) or bool(ID_KEYS & p.keys())
    return ids_ok and all(p.get(k) == v for k, v in r.items() if k not in ID_KEYS)


ARABIC = re.compile("[" + chr(0x0600) + "-" + chr(0x06FF) + "]")
DIGIT_GROUP_SPACE = "[ " + chr(0xA0) + chr(0x202F) + "]"
DERJA_WORDS = {
    "nheb", "n7eb", "nhab", "chnowa", "chnoua", "3andi", "3andek", "barcha", "mta3", "kifech",
    "kifach", "ya3ni", "fama", "famma", "9adech", "kadech", "chhal", "bech", "ena", "inti",
    "enti", "ahna", "zeda", "wala", "mouch", "mich",
}
FR_WORDS = set(
    "le la les de des du un une et est pour vous votre vos en au aux que qui pas ne avec sur "
    "dans ce cette il elle sont être peut pouvez".split()
)


def arabizi_word(word):
    if word in DERJA_WORDS:
        return True
    mixed = re.search(r"[a-z][2379]|[2379][a-z]", word)
    ordinal = re.fullmatch(r"\d+(e|er|ere|eme|ème)", word)
    return bool(mixed) and not ordinal


def is_french(text):
    letters = re.findall(r"[^\W\d_]", text)
    if not letters or len(ARABIC.findall(text)) / len(letters) > 0.05:
        return False
    words = re.findall(r"[0-9a-zàâçéèêëîïôûùüÿœ']+", text.lower())
    if not words or sum(map(arabizi_word, words)) / len(words) > 0.10:
        return False
    return sum(w in FR_WORDS for w in words) / len(words) >= 0.08


NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def numbers(text):
    text = re.sub(r"(?<=\d)" + DIGIT_GROUP_SPACE + r"(?=\d{3}\b)", "", text)  # « 1 200 » → 1200
    return {float(n.replace(",", ".")) for n in NUMBER.findall(text)}


def numbers_faithful(text, context):
    allowed = set()
    for m in context:
        allowed |= numbers(str(m.get("content") or ""))
        for call in m.get("tool_calls") or []:
            allowed |= numbers(json.dumps(call, ensure_ascii=False))
    return numbers(text) <= allowed


class WordTokenizer:
    """Mots avec accents (le tokenizer par défaut de rouge-score retire les accents)."""

    def tokenize(self, text):
        return re.findall(r"\w+", text.lower())


ROUGE = rouge_scorer.RougeScorer(["rougeL"], tokenizer=WordTokenizer())
CHRF_METRIC = CHRF()


def score(ex, output):
    context, target = split_example(ex)
    text, calls, invalid = parse_output(output)
    refs = reference_calls(target)
    row = {"id": ex.get("id"), "task": ex["task"], "lang": ex["lang"]}
    if ex["task"] == "choice":
        match = re.search(r"\{.*\}", text, re.S)
        try:
            got = json.loads(match.group(0)).get("value") if match else "__invalide__"
        except ValueError:
            got = "__invalide__"
        row["choix_ok"] = got == json.loads(target["content"]).get("value")
    elif refs:
        row["json_ok"] = bool(calls) and invalid == 0
        row["outil_ok"] = sorted(n for n, _ in calls) == sorted(n for n, _ in refs)
        pairs = list(zip(sorted(calls, key=lambda c: c[0]), sorted(refs, key=lambda c: c[0])))
        row["args_exacts"] = row["outil_ok"] and all(clean(p[1]) == clean(r[1]) for p, r in pairs)
        row["args_souples"] = row["outil_ok"] and all(args_soft(p[1], r[1]) for p, r in pairs)
    else:
        reference = target.get("content") or ""
        row["sans_outil_ok"] = not calls and invalid == 0
        row["francais"] = is_french(text)
        row["chiffres_fideles"] = numbers_faithful(text, context)
        row["chrF"] = CHRF_METRIC.sentence_score(text, [reference]).score
        row["rougeL"] = ROUGE.score(reference, text)["rougeL"].fmeasure * 100
    return row


@torch.no_grad()  # pas inference_mode : le même modèle est entraîné juste après
def generate(model, ex):
    context, _ = split_example(ex)
    prompt = render(context, tools_for(ex), True)
    enc = tok(prompt, return_tensors="pt", add_special_tokens=False).to(model.device)
    out = model.generate(
        **enc,
        max_new_tokens=CFG["max_new_tokens"],
        do_sample=False,
        temperature=None,
        top_p=None,
        top_k=None,
        pad_token_id=tok.pad_token_id,
    )
    return tok.decode(out[0, enc["input_ids"].shape[1]:], skip_special_tokens=False)


def evaluate(model, rows, label):
    model.eval()
    if CFG["max_eval_examples"]:
        rows = rows[: CFG["max_eval_examples"]]
    predictions, scores, start = [], [], time.time()
    for i, ex in enumerate(rows, 1):
        t0 = time.time()
        output = generate(model, ex)
        row = score(ex, output) | {"latence_s": round(time.time() - t0, 2)}
        scores.append(row)
        predictions.append({**row, "sortie": output})
        if i % 10 == 0 or i == len(rows):
            print(f"{label} : {i}/{len(rows)} ({time.time() - start:.0f} s)")
    with open(OUT / f"predictions_{label}.jsonl", "w", encoding="utf-8") as f:
        for p in predictions:
            f.write(json.dumps(p, ensure_ascii=False) + "\n")
    return pd.DataFrame(scores)


METRICS = [
    "json_ok", "outil_ok", "args_exacts", "args_souples", "sans_outil_ok", "francais",
    "chiffres_fideles", "chrF", "rougeL", "choix_ok", "latence_s",
]


def summarize(df, label):
    cols = [c for c in METRICS if c in df]
    values = df[cols].astype(float)
    by_lang = pd.concat([df[["lang"]], values], axis=1).groupby("lang").mean()
    by_task = pd.concat([df[["task"]], values], axis=1).groupby("task").mean().round(3)
    table = pd.concat([by_lang, values.mean().to_frame("ensemble").T]).round(3)
    table.to_csv(OUT / f"metrics_{label}_par_langue.csv")
    by_task.to_csv(OUT / f"metrics_{label}_par_tache.csv")
    return table, by_task


results = {}
BASE_CSV = {k: f"metrics_base_par_{k}.csv" for k in ("langue", "tache")}
if RESUMING and all(f in saved for f in BASE_CSV.values()):
    results["base"] = tuple(pd.read_csv(Path("/tmp/reprise") / f, index_col=0) for f in BASE_CSV.values())
    print("Mesure du modèle de base : reprise du premier lancement.")
elif CFG["eval_baseline"] and test_rows:
    base_df = evaluate(model, test_rows, "base")
    results["base"] = summarize(base_df, "base")
    for f in BASE_CSV.values():
        hub.upload_file(repo_id=HUB_REPO, path_or_fileobj=str(OUT / f), path_in_repo=f)
if "base" in results:
    display(results["base"][0])
    display(results["base"][1])

# %% [markdown]
# ## Partie 5 — Adaptateurs LoRA et entraînement
# Les poids LoRA restent en fp32 (PEFT), le modèle figé en 4 bits et fp16. Le gradient checkpointing économise la mémoire des activations (séquences de ~5 000 jetons).
#
# **Perte sur la réponse seule, calculée seulement là** : le contexte fait ~4 750 jetons et le vocabulaire de Qwen3 ~152 000 mots ; les logits complets d'une séquence prendraient plusieurs Go en fp32. On ne projette sur le vocabulaire que les positions de la réponse (celles dont le label n'est pas `-100`) : même perte que dans l'atelier 4, beaucoup moins de mémoire.

# %%
model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
model.enable_input_require_grads()
model.config.use_cache = False
lora_config = LoraConfig(
    r=CFG["lora_r"],
    lora_alpha=CFG["lora_alpha"],
    lora_dropout=CFG["lora_dropout"],
    target_modules=CFG["target_modules"],
    bias="none",
    task_type="CAUSAL_LM",
)
if RUN["parent"] and not CFG["smoke_test"]:
    # Continuer un run terminé : ses adaptateurs servent de départ.
    parent = snapshot_download(
        repo_of(RUN["parent"]), token=HF_TOKEN, local_dir="/tmp/parent", allow_patterns=["adapter/*"]
    )
    model = PeftModel.from_pretrained(model, str(Path(parent) / "adapter"), is_trainable=True)
else:
    model = get_peft_model(model, lora_config)
model.print_trainable_parameters()

# %%
def collate(batch):
    width = max(len(b["input_ids"]) for b in batch)

    def pad(seq, value):
        return seq + [value] * (width - len(seq))

    return {
        "input_ids": torch.tensor([pad(b["input_ids"], tok.pad_token_id) for b in batch]),
        "attention_mask": torch.tensor([pad(b["attention_mask"], 0) for b in batch]),
        "labels": torch.tensor([pad(b["labels"], -100) for b in batch]),
    }


smoke = CFG["smoke_test"]
grad_accum = 1 if smoke else CFG["grad_accum"]
steps_per_epoch = math.ceil(len(train_feats) / (CFG["batch_size"] * grad_accum))
total_steps = 5 if smoke else steps_per_epoch * CFG["epochs"]
has_val = bool(val_feats)
training_args = TrainingArguments(
    output_dir=str(OUT / "checkpoints"),
    num_train_epochs=CFG["epochs"],
    max_steps=total_steps if smoke else -1,
    per_device_train_batch_size=CFG["batch_size"],
    per_device_eval_batch_size=1,
    gradient_accumulation_steps=grad_accum,
    learning_rate=CFG["learning_rate"],
    lr_scheduler_type="cosine",
    warmup_steps=max(1, int(CFG["warmup_share"] * total_steps)),
    logging_steps=1 if smoke else 10,
    eval_strategy="steps" if has_val else "no",
    eval_steps=total_steps if smoke else CFG["eval_steps"],
    save_strategy="steps",
    save_steps=total_steps if smoke else CFG["save_steps"],
    save_total_limit=3,
    fp16=True,
    optim="paged_adamw_8bit",
    gradient_checkpointing=True,
    gradient_checkpointing_kwargs={"use_reentrant": False},
    report_to="none",
    # Chaque point de sauvegarde part dans le dépôt privé (sous-dossier last-checkpoint).
    push_to_hub=True,
    hub_model_id=HUB_REPO,
    hub_token=HF_TOKEN,
    hub_private_repo=True,
    hub_strategy="checkpoint",
    hub_always_push=True,
    seed=CFG["seed"],
    remove_unused_columns=False,
    label_names=["labels"],
)


class TimeLimit(TrainerCallback):
    """Sauvegarde et arrête l'entraînement avant la fin de la session Kaggle."""

    def on_step_end(self, args, state, control, **kwargs):
        if time.time() - T_START > CFG["max_hours"] * 3600:
            control.should_save = True
            control.should_training_stop = True


class AnswerOnlyLossTrainer(Trainer):
    """Perte calculée uniquement sur les jetons de la réponse (labels != -100)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # La perte est normalisée ici par le nombre de jetons de réponse du pas complet
        # (num_items_in_batch) : le Trainer ne doit pas la rediviser.
        self.model_accepts_loss_kwargs = True

    def compute_loss(self, model, inputs, return_outputs=False, num_items_in_batch=None):
        labels = inputs.pop("labels")
        causal_lm = model.get_base_model()  # Qwen3ForCausalLM avec les couches LoRA injectées
        # Sans remplissage (lots de 1), pas de masque à construire : l'attention est déjà causale.
        mask = inputs["attention_mask"]
        hidden = causal_lm.model(
            input_ids=inputs["input_ids"], attention_mask=None if mask.all() else mask
        ).last_hidden_state
        # Modèle partagé : la sortie est sur le second GPU, les labels sur le premier.
        targets = labels[:, 1:].to(hidden.device)
        keep = targets != -100
        logits = causal_lm.lm_head(hidden[:, :-1][keep]).float()
        # Le Trainer exige la perte sur le GPU d'entrée.
        loss = F.cross_entropy(logits, targets[keep], reduction="sum").to(labels.device)
        denominator = num_items_in_batch if num_items_in_batch else keep.sum().to(loss.device)
        loss = loss / denominator
        # Un dict, pas None : l'évaluation du Trainer lit les sorties (sinon TypeError à la validation).
        return (loss, {"loss": loss}) if return_outputs else loss


trainer = AnswerOnlyLossTrainer(
    model=model,
    args=training_args,
    train_dataset=Dataset.from_list(train_feats),
    eval_dataset=Dataset.from_list(val_feats) if has_val else None,
    data_collator=collate,
    callbacks=[TimeLimit()],
)
# Rendre la mémoire gardée par la mesure du modèle de base.
torch.cuda.empty_cache()
t0 = time.time()
# Calcul complet interdit pendant l'entraînement : mieux vaut une erreur claire que la mémoire dépassée.
torch.backends.cuda.enable_math_sdp(False)
try:
    train_result = trainer.train(resume_from_checkpoint=CFG["resume_from"])
finally:
    torch.backends.cuda.enable_math_sdp(True)
train_minutes = (time.time() - t0) / 60
finished = trainer.state.global_step >= trainer.state.max_steps
# Dernier point envoyé explicitement : la session peut se fermer ensuite sans rien perdre.
if hasattr(trainer, "_finish_current_push"):
    trainer._finish_current_push()
checkpoints = sorted((OUT / "checkpoints").glob("checkpoint-*"), key=lambda p: int(p.name.split("-")[1]))
hub.upload_folder(
    repo_id=HUB_REPO, folder_path=str(checkpoints[-1]), path_in_repo="last-checkpoint", delete_patterns=["*"],
    commit_message=f"Point de sauvegarde, pas {trainer.state.global_step}",
)
print(f"Pas {trainer.state.global_step}/{trainer.state.max_steps}, sauvegardé dans {HUB_REPO}.")
if not finished:
    print("⏸ Temps écoulé : relancer ce notebook, il reprendra ici.")
print(f"Entraînement : {train_minutes:.1f} min | mémoire GPU max : {gpu_memory(torch.cuda.max_memory_allocated)}")

# %%
history = pd.DataFrame(trainer.state.log_history)
plt.figure(figsize=(7, 4))
if "loss" in history:
    h = history.dropna(subset=["loss"])
    plt.plot(h["step"], h["loss"], label="entraînement")
if "eval_loss" in history:
    h = history.dropna(subset=["eval_loss"])
    plt.plot(h["step"], h["eval_loss"], "o-", label="validation")
plt.xlabel("pas")
plt.ylabel("perte")
plt.title("Qwen3-8B QLoRA — SmartCampus")
plt.legend()
plt.tight_layout()
plt.savefig(OUT / "loss.png", dpi=120)
plt.show()

# %% [markdown]
# ## Partie 6 — Évaluation après l'entraînement et comparaison

# %%
model.gradient_checkpointing_disable()
model.config.use_cache = True
if test_rows and finished:
    lora_df = evaluate(model, test_rows, "lora")
    results["lora"] = summarize(lora_df, "lora")
    display(results["lora"][0])
    display(results["lora"][1])
    if "base" in results:
        gain = (results["lora"][0] - results["base"][0]).round(3)
        gain.to_csv(OUT / "metrics_gain_par_langue.csv")
        print("Gain LoRA − base (positif = mieux, sauf pour la latence) :")
        display(gain)

# %% [markdown]
# ## Partie 7 — Sauvegarde de l'adaptateur et du rapport du run

# %%
adapter_dir = OUT / "adapter"
if finished:
    model.save_pretrained(adapter_dir)
    tok.save_pretrained(adapter_dir)
    hub.upload_folder(repo_id=HUB_REPO, folder_path=str(adapter_dir), path_in_repo="adapter", commit_message="Adaptateur final")
    size_mb = sum(f.stat().st_size for f in adapter_dir.rglob("*") if f.is_file()) / 1e6
    print(f"Adaptateur envoyé (privé) : {HUB_REPO}/adapter ({size_mb:.0f} Mo)")

# %% [markdown]
# ## Partie 8 (facultative) — Adaptateur au format GGUF pour llama-server
# En production, llama-server charge **Qwen3-8B** en GGUF (pas le 14B) et l'adaptateur :
# `llama-server -m Qwen3-8B-Q4_K_M.gguf --lora smartcampus-lora-f16.gguf --jinja --reasoning-budget 0 ...`
#
# Commande de conversion à vérifier au premier essai : le script de llama.cpp évolue.

# %%
gguf = OUT / "smartcampus-lora-f16.gguf"
if finished and CFG["export_gguf"]:
    # Même version de llama.cpp que les notebooks qui servent le modèle. Un échec ici ne perd rien :
    # l'adaptateur est déjà envoyé.
    base_dir = snapshot_download(CFG["model_id"], allow_patterns=["*.json", "*.txt", "tokenizer*"])
    steps = [
        ["git", "clone", "-q", "--depth", "1", "--branch", "b12752", "https://github.com/ggml-org/llama.cpp", "/tmp/llama.cpp"],
        [sys.executable, "-m", "pip", "install", "-q", "gguf", "sentencepiece"],
        [sys.executable, "/tmp/llama.cpp/convert_lora_to_gguf.py", "--base", base_dir, "--outtype", "f16",
         "--outfile", str(gguf), str(adapter_dir)],
    ]  # fmt: skip
    if all(subprocess.run(step).returncode == 0 for step in steps) and gguf.exists():
        hub.upload_file(repo_id=HUB_REPO, path_or_fileobj=str(gguf), path_in_repo=gguf.name)
        print("Adaptateur GGUF envoyé :", gguf.name)
    else:
        print("⚠ Conversion GGUF échouée : l'adaptateur reste disponible dans", HUB_REPO)

# %% [markdown]
# ## Partie 9 — Rapport du run
# `run_info.json` est envoyé en dernier : il marque le run comme terminé.

# %%
if finished:
    info = {
        "run": RUN_NAME,
        "description": RUN["description"],
        "parent": RUN["parent"],
        "config": CFG,
        "versions": VERSIONS,
        "agent_spec_commit": SPEC.get("git_commit"),
        "agent_spec_exported_at": SPEC.get("exported_at"),
        "examples": {"train": len(train_feats), "val": len(val_feats), "test": len(test_rows)},
        "train_minutes_last_session": round(train_minutes, 1),
        "train_loss": train_result.training_loss,
        "metrics_par_langue": {k: v[0].to_dict() for k, v in results.items()},
    }
    (OUT / "run_info.json").write_text(json.dumps(info, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for pattern in ("metrics_*.csv", "predictions_*.jsonl", "loss.png", "run_info.json"):
        for f in sorted(OUT.glob(pattern)):
            hub.upload_file(repo_id=HUB_REPO, path_or_fileobj=str(f), path_in_repo=f.name)
    print("✓ Run terminé et sauvegardé :", HUB_REPO)

# %% [markdown]
# ## Lecture des résultats
# - Comparer **base** et **LoRA** langue par langue (`metrics_gain_par_langue.csv`) : le but est de gagner en derja et en Arabizi **sans perdre en français**.
# - Relire dans `predictions_lora.jsonl` les réponses non françaises et les chiffres non fidèles signalés.
# - Pour la soutenance : tableau par langue (base / LoRA), courbe `loss.png`, quelques exemples avant / après.
