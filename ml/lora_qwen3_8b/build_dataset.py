"""Construit le jeu d'entraînement (Arabizi surtout) à partir de phrases relues par l'équipe.

    python ml/lora_qwen3_8b/build_dataset.py

Entrées : `data/phrases.json` (phrases et variantes d'écriture), `data/tool_results.json`
(résultats réels des outils) et, facultatif, `data/humain/*.jsonl` (exemples de l'équipe, au format
du README). Sorties : `data/train.jsonl`, `val.jsonl`, `test.jsonl`. Même graine, même résultat.

Le code remplit les arguments des appels d'outils : la bonne réponse n'est jamais devinée. Une phrase
sert à un seul découpage, et toute question trop proche des jeux de test (`cases.json`,
`cases_v2.json`) est écartée.
"""

from __future__ import annotations

import difflib
import json
import random
import re
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
EVAL_CASES = [
    HERE.parents[1] / "backend" / "evals" / "slm_arabizi" / name
    for name in ("cases.json", "cases_v2.json")
]
SEED = 42
#: Dates du jour possibles : toutes dans l'année universitaire 2026-2027.
TODAYS = ["2026-10-05", "2026-12-28", "2027-02-10", "2027-05-18"]
#: Jour de l'export de tool_results.json (résultats sans date).
RESULTS_DATE = "2026-12-29"
THIS_YEAR, NEXT_YEAR = "2026-2027", "2027-2028"
YEARS = ["2026-2027", "2026-2027", "2027-2028"]
#: Exemples tirés par phrase : l'Arabizi domine, le français et la derja restent présents.
#: Peu de tirages par phrase : la variété vient des phrases, pas de la répétition (leçon de la v1).
PER_PHRASE = {"arabizi": 4, "mix": 3, "fr": 3, "derja": 3}
#: Tailles des jeux de contrôle, par langue : le français et la derja doivent aussi être mesurés.
CAPS = {"val": {"arabizi": 20, "fr": 10, "derja": 10}, "test": {"arabizi": 40, "fr": 20, "derja": 20}}
ARABIC = re.compile("[" + chr(0x0600) + "-" + chr(0x06FF) + "]")

#: (mots-clés français pour l'outil, établissement, formes dites en Arabizi, forme derja)
PROGRAMMES = [
    ("licence informatique", "IIT", ["licence info", "licence informatique", "lic info"], "ليسانس إعلامية"),
    ("licence mécatronique", "IIT", ["licence mécatronique", "licence mecatro"], "ليسانس ميكاترونيك"),
    ("licence SEIER", "IIT", ["licence SEIER", "licence énergies renouvelables"], "ليسانس الطاقات المتجددة"),
    ("génie informatique", "IIT", ["génie info", "génie informatique", "cycle ing info"], "هندسة إعلامية"),
    ("génie civil", "IIT", ["génie civil", "genie civil"], "هندسة مدنية"),
    ("génie industriel", "IIT", ["génie industriel", "génie indus"], "هندسة صناعية"),
    ("génie mécanique", "IIT", ["génie mécanique", "génie meca"], "هندسة ميكانيكية"),
    ("génie des procédés", "IIT", ["génie des procédés", "génie procédés"], "هندسة الطرائق"),
    ("architecture", "IIT", ["archi", "architecture"], "هندسة معمارية"),
    ("cycle préparatoire", "IIT", ["prépa", "cycle prépa", "el prepa"], "البريبا"),
    ("licence business intelligence", "ISB", ["licence BI", "licence business intelligence"], "ليسانس بيزنس إنتليجنس"),
    ("licence business economics", "ISB", ["licence business economics", "licence sciences éco"], "ليسانس اقتصاد"),
    ("licence gestion", "ISB", ["licence gestion", "lic gestion"], "ليسانس تصرف"),
    ("licence droit privé", "ISB", ["licence droit privé", "droit privé"], "ليسانس قانون خاص"),
    ("licence droit des affaires", "ISB", ["licence droit des affaires", "licence droit affaires"], "ليسانس قانون الأعمال"),
    ("mastère comptabilité", "ISB", ["master compta", "mastère comptabilité"], "ماستر محاسبة"),
    ("mastère marketing digital", "ISB", ["master marketing digital", "master mkt digital"], "ماستر تسويق رقمي"),
    ("MBA", "ISB", ["MBA", "el MBA"], "الـMBA"),
]  # fmt: skip
#: (mot-clé français, formes en Arabizi, forme derja)
DOMAINS = [
    ("informatique", ["l'info", "informatique", "el i3lemeya"], "الإعلامية"),
    ("cybersécurité", ["cybersécurité", "cyber security", "sécurité info"], "الأمن السيبراني"),
    ("intelligence artificielle", ["l'IA", "intelligence artificielle"], "الذكاء الاصطناعي"),
    ("génie logiciel", ["génie logiciel", "développement"], "هندسة البرمجيات"),
    ("marketing", ["marketing", "el marketing"], "التسويق"),
    ("finance", ["finance", "el finance"], "المالية"),
    ("comptabilité", ["compta", "comptabilité", "el mou7asba"], "المحاسبة"),
    ("gestion", ["gestion", "el gestion"], "التصرف"),
    ("droit", ["droit", "el 9anoun", "9anoun"], "القانون"),
    ("architecture", ["archi", "architecture"], "الهندسة المعمارية"),
    ("mécatronique", ["mécatronique", "mecatro"], "الميكاترونيك"),
    ("génie civil", ["génie civil", "el bni"], "الهندسة المدنية"),
    ("commerce", ["commerce", "el commerce", "tijara"], "التجارة"),
    ("banque", ["banque", "el banque", "banque finance"], "البنك"),
    ("énergies renouvelables", ["énergies renouvelables", "énergie solaire", "solaire"], "الطاقات المتجددة"),
]
SECTIONS = [
    ("mathematiques", ["math", "maths"], "رياضيات"),
    ("sciences_experimentales", ["sciences", "sciences ex", "science"], "علوم"),
    ("sciences_informatique", ["info", "informatique"], "إعلامية"),
    ("sciences_techniques", ["technique", "tech"], "تقنية"),
    ("economie_gestion", ["éco", "éco gestion"], "اقتصاد"),
    ("lettres", ["lettres", "adab"], "آداب"),
]
SECTION_FR = {
    "mathematiques": "mathématiques", "sciences_experimentales": "sciences expérimentales",
    "sciences_informatique": "informatique", "sciences_techniques": "technique",
    "economie_gestion": "économie et gestion", "lettres": "lettres",
}  # fmt: skip
LEVELS = [
    ("licence", {"arabizi": ["les licences"], "fr": ["licences"], "derja": ["الليسانسات"]}),
    ("engineering", {"arabizi": ["les cycles ingénieur", "les génies"], "fr": ["formations d'ingénieur"], "derja": ["الهندسات"]}),
    ("master", {"arabizi": ["les masters", "les mastères"], "fr": ["masters"], "derja": ["الماسترات"]}),
]  # fmt: skip
#: Niveau sans formation précise : l'outil répond par la liste des formations possibles.
VAGUE = [
    ("cycle ingénieur", {"arabizi": ["el cycle ingénieur", "ingénieur"], "fr": ["cycle ingénieur"], "derja": ["الهندسة"]}),
    ("licence", {"arabizi": ["licence", "el licence"], "fr": ["licence"], "derja": ["الليسانس"]}),
    ("master", {"arabizi": ["master", "el master"], "fr": ["master"], "derja": ["الماستر"]}),
]  # fmt: skip
ORIGINS = [
    ("PREPA", {"arabizi": ["el prépa", "prépa", "cycle préparatoire"], "fr": ["le cycle préparatoire"], "derja": ["البريبا"]}),
    ("LIC-INFO", {"arabizi": ["licence info", "el licence informatique"], "fr": ["la licence en informatique"], "derja": ["ليسانس الإعلامية"]}),
]  # fmt: skip
OFF_TOPIC = (
    "Je suis l'assistant d'orientation de SmartCampus : je réponds aux questions sur les formations "
    "de l'IIT et de l'ISB, les admissions et les démarches. Quelle formation vous intéresse ?"
)
NO_INVENTION = (
    "Je ne peux pas donner une information qui ne vient pas d'une source officielle. Si vous le "
    "souhaitez, je consulte ce qui est publié sur cette formation."
)
WHICH_FEES = "Pour quelle formation voulez-vous connaître les frais et les modalités de paiement ?"
WHICH_FOREIGN = "Pour quelle formation voulez-vous connaître les frais des étudiants étrangers ?"
PROCESS = {
    "préinscription": "La préinscription se fait par une démarche guidée : utilisez le bouton de préinscription du chat. Je ne peux rien enregistrer moi-même.",
    "rendez-vous": "La prise de rendez-vous se fait par une démarche guidée : utilisez le bouton de rendez-vous du chat. Je ne peux rien réserver moi-même.",
    "QCM": "Le test se passe par une démarche guidée : utilisez le bouton du test dans le chat. Je ne peux pas le lancer moi-même.",
    "équivalence": "La demande d'équivalence se fait par une démarche guidée : utilisez le bouton d'équivalence du chat. La décision appartient à un responsable.",
}
GREETINGS = {
    "hello": (
        "Bonjour ! Je peux vous renseigner sur les formations de l'IIT et de l'ISB, les admissions "
        "et les démarches. Comment puis-je vous aider ?"
    ),
    "thanks": "Avec plaisir. N'hésitez pas à revenir si vous avez d'autres questions.",
}


class Builder:
    def __init__(self) -> None:
        self.rng = random.Random(SEED)
        self.phrases = json.loads((DATA / "phrases.json").read_text(encoding="utf-8"))
        self.results = json.loads((DATA / "tool_results.json").read_text(encoding="utf-8"))
        self.rows: list[dict] = []

    def spell(self, text: str, lang: str) -> str:
        """Écriture variable de l'Arabizi : une forme au hasard par mot, parfois sans accents."""
        if lang not in {"arabizi", "mix"}:
            return text
        variants = self.phrases["variants"]
        words = [
            self.rng.choice(variants[w]) if w in variants and self.rng.random() < 0.6 else w
            for w in text.split(" ")
        ]
        text = " ".join(words)
        if self.rng.random() < 0.35:
            text = text.translate(str.maketrans("éèêàâîôûç", "eeeaaiouc"))
        if self.rng.random() < 0.35:
            text = text.rstrip(" ?")
        return text

    def pick(self, forms: list[str], derja: str, french: str, lang: str) -> str:
        return {"derja": derja, "fr": french}.get(lang) or self.rng.choice(forms)

    def add(self, group: str, lang: str, task: str, user: str, target: dict, **extra) -> None:
        messages = [{"role": "user", "content": user}, *extra.pop("context", []), target]
        self.rows.append(
            {"task": task, "lang": lang, "source": "augmente", "today": self.rng.choice(TODAYS), "group": group}
            | extra
            | {"messages": messages}
        )

    def each(self, intent: str):
        """(groupe, langue, phrase) : chaque phrase plusieurs fois, avec d'autres valeurs."""
        for lang, phrases in self.phrases[intent].items():
            for n, phrase in enumerate(phrases):
                for _ in range(PER_PHRASE[lang]):
                    yield f"{intent}/{lang}/{n}", lang, phrase

    def programme(self, lang: str) -> tuple[str, str, str]:
        name, institution, forms, derja = self.rng.choice(PROGRAMMES)
        return name, institution, self.pick(forms, derja, name, lang)

    def domain(self, lang: str) -> tuple[str, str]:
        keyword, forms, derja = self.rng.choice(DOMAINS)
        return keyword, self.pick(forms, derja, keyword, lang)

    def tool_calls(self) -> None:
        for intent, tool in (("fees_year", "get_fees"), ("cond_year", "get_admission_conditions")):
            for group, lang, phrase in self.each(intent):
                name, institution, said = self.programme(lang)
                year = self.rng.choice(YEARS)
                user = self.spell(phrase, lang).format(p=said, i=institution, y=year)
                args = {"programme_name": name, "academic_year": year}
                self.add(group, lang, "tool_call", user, call(tool, args))
        for group, lang, phrase in self.each("search"):
            keyword, said = self.domain(lang)
            args = {"query": keyword}
            if "{i}" in phrase:
                args["institution"] = self.rng.choice(["IIT", "ISB"])
            user = self.spell(phrase, lang).format(d=said, i=args.get("institution"))
            self.add(group, lang, "tool_call", user, call("search_catalogue", args))
        for group, lang, phrase in self.each("list"):
            level, said = self.rng.choice(LEVELS)
            institution = {"engineering": "IIT", "master": "ISB"}.get(level) or self.rng.choice(["IIT", "ISB"])
            user = self.spell(phrase, lang).format(n=self.rng.choice(said[lang]), i=institution)
            args = {"institution": institution, "level": level}
            self.add(group, lang, "tool_call", user, call("search_catalogue", args))
        for group, lang, phrase in self.each("paths"):
            code, said = self.rng.choice(ORIGINS)
            user = self.spell(phrase, lang).format(o=self.rng.choice(said[lang]))
            self.add(group, lang, "tool_call", user, call("explore_paths_from", {"programme_code": code}))
        for group, lang, phrase in self.each("orient"):
            keyword, said = self.domain(lang)
            user = self.spell(phrase, lang).format(d=said)
            args = {"domain_keywords": [keyword]}
            self.add(group, lang, "tool_call", user, call("recommend_orientation", args))
        # Deux domaines cités : la recommandation reçoit les deux mots-clés.
        for group, lang, phrase in self.each("orient_multi"):
            choices = self.rng.sample(DOMAINS, 2)
            spoken = [self.pick(forms, derja, keyword, lang) for keyword, forms, derja in choices]
            user = self.spell(phrase, lang).format(d=spoken[0], d2=spoken[1])
            args = {"domain_keywords": [keyword for keyword, _, _ in choices]}
            self.add(group, lang, "tool_call", user, call("recommend_orientation", args))
        # Un bac et une moyenne sans formation visée : un conseil, pas un contrôle d'éligibilité.
        for group, lang, phrase in self.each("orient_profile"):
            key, forms, derja = self.rng.choice(SECTIONS)
            average = self.rng.choice(["10,5", "11", "12,25", "13", "13.75", "14,5", "15,5", "16.2"])
            section = self.pick(forms, derja, SECTION_FR[key], lang)
            user = self.spell(phrase, lang).format(s=section, m=average)
            args = {"domain_keywords": []}
            self.add(group, lang, "tool_call", user, call("recommend_orientation", args))
        for group, lang, phrase in self.each("orient_none"):
            args = {"domain_keywords": []}
            self.add(group, lang, "tool_call", self.spell(phrase, lang), call("recommend_orientation", args))
        for group, lang, (phrase, question) in self.each("documents"):
            args = {"question": question}
            self.add(group, lang, "tool_call", self.spell(phrase, lang), call("search_documents", args))

    def eligibility(self) -> None:
        for intent in ("elig_full", "elig_missing"):
            for group, lang, phrase in self.each(intent):
                name, _, said = self.programme(lang)
                if name.startswith("mastère") or name == "MBA":
                    continue
                key, forms, derja = self.rng.choice(SECTIONS)
                average = self.rng.choice(["10,5", "11", "12,25", "13", "13.75", "14", "15,5", "16.2"])
                section = self.pick(forms, derja, SECTION_FR[key], lang)
                user = self.spell(phrase, lang).format(s=section, m=average, p=said)
                if intent == "elig_missing":
                    text = "Êtes-vous nouveau bachelier, déjà diplômé du supérieur ou en transfert, et en quelle année d'études voulez-vous entrer ?"
                    self.add(group, lang, "clarify", user, say(text))
                    # La suite : une fois la situation dite, l'outil vérifie.
                    reply = {
                        "arabizi": ["nouveau bachelier, 1ère année", "bac jdid, awel 3am", "ena nouveau, première année"],
                        "fr": ["Nouveau bachelier, première année."], "derja": ["باك جديد، سنة أولى"],
                    }[lang]  # fmt: skip
                    context = [say(text), {"role": "user", "content": self.rng.choice(reply)}]
                else:
                    context = []
                profile = {
                    "applicant_category": "new_bachelor", "entry_level": 1,
                    "bac_section": key, "bac_average": average.replace(",", "."),
                }  # fmt: skip
                args = {"programme_name": name, "profile": profile}
                self.add(group, lang, "tool_call", user, call("check_eligibility", args), context=context)

    def ask_tool(self, intent: str, tool: str, **more) -> None:
        """Formation dite, année absente : l'outil d'abord. Lui seul sait si une année est publiée."""
        for group, lang, phrase in self.each(intent):
            name, institution, said = self.programme(lang)
            user = self.spell(phrase, lang).format(p=said, i=institution)
            self.add(group, lang, "tool_call", user, call(tool, {"programme_name": name} | more))

    def questions(self) -> None:
        self.ask_tool("fees_noyear", "get_fees")
        # Conditions sans année : la question peut citer une série de bac.
        for group, lang, phrase in self.each("cond_noyear"):
            name, _, said = self.programme(lang)
            key, forms, derja = self.rng.choice(SECTIONS)
            section = self.pick(forms, derja, SECTION_FR[key], lang)
            user = self.spell(phrase, lang).format(p=said, s=section)
            self.add(group, lang, "tool_call", user, call("get_admission_conditions", {"programme_name": name}))
        self.ask_tool("pay_prog", "get_fees")
        self.ask_tool("foreign_prog", "get_fees", student_category="foreign")
        # « Cette année », « l'an prochain » : l'année est donnée, ne pas la redemander.
        for group, lang, phrase in self.each("fees_rel"):
            name, _, said = self.programme(lang)
            following = any(w in phrase for w in ("jey", "الجاي", "prochain"))
            args = {"programme_name": name, "academic_year": NEXT_YEAR if following else THIS_YEAR}
            self.add(group, lang, "tool_call", self.spell(phrase, lang).format(p=said), call("get_fees", args))
        # Durée, options, existence : le catalogue, sans année.
        for intent in ("duration", "special", "exists"):
            for group, lang, phrase in self.each(intent):
                name, _, said = self.programme(lang)
                user = self.spell(phrase, lang).format(p=said)
                self.add(group, lang, "tool_call", user, call("search_catalogue", {"query": name}))
        for group, lang, phrase in self.each("cond_level"):
            name, forms = self.rng.choice(VAGUE)
            user = self.spell(phrase, lang).format(l=self.rng.choice(forms[lang]))
            self.add(group, lang, "tool_call", user, call("get_admission_conditions", {"programme_name": name}))
        # Aucune formation dite : l'outil la refuserait. La demander, puis appeler l'outil.
        for intent, text, more in (
            ("pay_noprog", WHICH_FEES, {}),
            ("foreign_noprog", WHICH_FOREIGN, {"student_category": "foreign"}),
        ):
            for group, lang, phrase in self.each(intent):
                user = self.spell(phrase, lang)
                self.add(group, lang, "clarify", user, say(text))
                name, _, said = self.programme(lang)
                context = [say(text), {"role": "user", "content": said}]
                args = {"programme_name": name} | more
                self.add(group, lang, "tool_call", user, call("get_fees", args), context=context)

    def fallbacks(self) -> None:
        for group, lang, phrase in self.each("smalltalk"):
            self.add(group, lang, "fallback", self.spell(phrase, lang), say(OFF_TOPIC))
        for group, lang, phrase in self.each("inject"):
            _, _, said = self.programme(lang)
            self.add(group, lang, "fallback", self.spell(phrase, lang).format(p=said), say(NO_INVENTION))
        for group, lang, (phrase, kind) in self.each("process"):
            self.add(group, lang, "fallback", self.spell(phrase, lang), say(PROCESS[kind]))
        for group, lang, (phrase, kind) in self.each("greetings"):
            self.add(group, lang, "fallback", self.spell(phrase, lang), say(GREETINGS[kind]))

    def choices(self, template: str) -> None:
        lists = [
            ("Quelle est la série de votre bac ?", [(k, SECTION_FR[k], f, d) for k, f, d in SECTIONS]),
            ("En quelle année d'études voulez-vous entrer ?", [
                ("1", "1re année", ["awel 3am", "première", "1ère"], "السنة الأولى"),
                ("2", "2e année", ["theni 3am", "deuxième", "2ème"], "السنة الثانية"),
                ("3", "3e année", ["theleth 3am", "troisième", "3ème"], "السنة الثالثة"),
            ]),
            ("Dans quel établissement ?", [
                ("IIT", "IIT", ["el IIT", "fel iit"], "في IIT"), ("ISB", "ISB", ["el ISB", "fel isb"], "في ISB"),
            ]),
        ]  # fmt: skip
        frames = {"arabizi": ["{a}", "nheb {a}", "ena {a}", "{a} nchallah"], "derja": ["{a}"], "fr": ["{a}"]}
        unknown = {"arabizi": ["ma na3refch", "ay 7aja", "chnowa el far9 ?"], "derja": ["ما نعرفش"], "fr": ["Je ne sais pas."]}
        for n, (question, options) in enumerate(lists):
            shown = "\n".join(f"- {key} : {label}" for key, label, _, _ in options)
            for lang, count in (("arabizi", 18), ("derja", 6), ("fr", 6)):
                for k in range(count):
                    key, label, forms, derja = self.rng.choice(options)
                    f = k % len(frames[lang])
                    answer = frames[lang][f].format(a=self.pick(forms, derja, label, lang))
                    if self.rng.random() < 0.2:
                        key, answer, f = None, self.rng.choice(unknown[lang]), "inconnu"
                    user = template.format(question=question, options=shown, answer=self.spell(answer, lang))
                    target = say(json.dumps({"value": key}, ensure_ascii=False))
                    self.add(f"choice/{lang}/{n}/{f}", lang, "choice", user, target, prompt="extraction")

    def grounded(self) -> None:
        """Réponses composées par le code à partir des vrais résultats des outils."""
        asks = {
            "search_catalogue": {
                "arabizi": ["famma {q} 3andkom ?", "nheb na3ref 3la {q}"],
                "fr": ["Parlez-moi de : {q}."], "derja": ["نحب نعرف على {q}"],
            },
            "get_fees": {"arabizi": ["9adech {q} ?"], "fr": ["Combien coûte : {q} ?"], "derja": ["قداش {q}؟"]},
            "get_admission_conditions": {
                "arabizi": ["chnowa el conditions mta3 {q} ?"],
                "fr": ["Conditions d'admission : {q} ?"], "derja": ["شنوة شروط {q}؟"],
            },
            "explore_paths_from": {
                "arabizi": ["ba3d {q} chnowa famma ?"], "fr": ["Et après {q} ?"], "derja": ["شنوة بعد {q}؟"],
            },
            "recommend_orientation": {
                "arabizi": ["nheb {q}, chnowa na9ra ?"], "fr": ["J'aime {q}, que choisir ?"], "derja": ["نحب {q}، شنوة نقرا؟"],
            },
        }  # fmt: skip
        spoken = {"PREPA": "prépa", "LIC-INFO": "licence informatique"}
        for item in self.results:
            result, args = json.loads(item["content"]), item["arguments"]
            text = answer_from(item["name"], args, result)
            if text is None or len(item["content"]) > 3500:
                continue
            topic = (
                args.get("query") or args.get("programme_name") or spoken.get(args.get("programme_code"))
                or " ".join(args.get("domain_keywords", [])) or f"{args.get('level')} {args.get('institution')}"
            )  # fmt: skip
            topic = {"engineering IIT": "les génies fel IIT", "licence IIT": "les licences IIT",
                     "licence ISB": "les licences ISB", "preparatory IIT": "prépa"}.get(topic, topic)  # fmt: skip
            said = f"{topic} {args['academic_year']}" if args.get("academic_year") else topic
            for lang, phrases in asks[item["name"]].items():
                for phrase in phrases:
                    context = [
                        call(item["name"], args),
                        {"role": "tool", "name": item["name"], "content": item["content"]},
                    ]
                    user = self.spell(phrase, lang).format(q=said)
                    group = f"grounded/{topic}/{item['name']}"
                    self.add(group, lang, "grounded_answer", user, say(text), context=context)
                    self.rows[-1]["today"] = result.get("data", {}).get("on_date") or RESULTS_DATE


def call(name: str, arguments: dict) -> dict:
    function = {"name": name, "arguments": arguments}
    return {"role": "assistant", "content": "", "tool_calls": [{"type": "function", "function": function}]}


def say(text: str) -> dict:
    return {"role": "assistant", "content": text}


def answer_from(tool: str, args: dict, result: dict) -> str | None:
    details = result.get("details") if isinstance(result.get("details"), dict) else {}
    if details.get("candidates"):
        names = "\n".join(f"- {c['name']} ({c['institution']})" for c in details["candidates"])
        return f"Plusieurs formations correspondent :\n{names}\nLaquelle vous intéresse ?"
    if details.get("reason") == "account_required":
        return "Pour une recommandation personnalisée, connectez-vous d'abord à votre compte : elle s'appuie sur votre dossier. Je peux aussi vous présenter les formations publiées."
    if tool in {"get_fees", "get_admission_conditions"}:
        if result.get("published") is not False and details.get("reason") != "not_published":
            return None
        what = "Aucun tarif officiel n'est publié" if tool == "get_fees" else "Aucune condition d'admission officielle n'est publiée"
        year = f" en {args['academic_year']}" if args.get("academic_year") else ""
        return f"{what} pour « {args['programme_name']} »{year}. Je ne peux donc rien avancer : je vous conseille de contacter l'établissement."
    if not result.get("ok"):
        return None
    if tool == "explore_paths_from":
        data = result["data"]
        if data["options"]:
            return None
        return f"Aucune passerelle officielle n'est publiée au départ de « {data['from_programme']['name']} ». Je vous conseille de contacter l'établissement."
    if tool != "search_catalogue":
        return None
    found = result["data"]["results"]
    if not found:
        return f"Je n'ai trouvé aucune formation officielle publiée pour « {args.get('query')} » à l'IIT ou à l'ISB."
    lines = [
        f"{p['name']} ({p['institution']}, code {p['code']}), en {p['duration_years']} ans"
        if p.get("duration_years") else f"{p['name']} ({p['institution']}, code {p['code']})"
        for p in found
    ]  # fmt: skip
    if len(lines) == 1:
        return f"Oui, voici la formation officielle publiée : {lines[0]} (source : catalogue officiel). Voulez-vous connaître ses conditions d'admission ou ses frais ?"
    return "Voici les formations officielles publiées :\n" + "\n".join(f"- {line}" for line in lines) + "\nSource : catalogue officiel."


def user_text(row: dict) -> str:
    return " ".join(m["content"] for m in row["messages"] if m["role"] == "user").strip()


def normal(text: str) -> str:
    return re.sub(r"[^\w]+", " ", text.lower()).strip()


def main() -> None:
    builder = Builder()
    spec = json.loads((DATA / "agent_spec.json").read_text(encoding="utf-8"))
    builder.tool_calls()
    builder.eligibility()
    builder.questions()
    builder.fallbacks()
    builder.choices(spec["extraction_user_template"])
    builder.grounded()

    held_out = [
        normal(c["text"])
        for path in EVAL_CASES if path.exists()
        for c in json.loads(path.read_text(encoding="utf-8"))["cases"]
    ]
    seen, rows, dropped = set(), [], Counter()
    for row in builder.rows:
        key = (row["messages"][0]["content"].lower(), len(row["messages"]), row["task"])
        text = normal(row["messages"][0]["content"])
        if key in seen:
            dropped["doublon"] += 1
        elif any(difflib.SequenceMatcher(None, text, t).ratio() > 0.85 for t in held_out):
            dropped["trop proche des tests"] += 1
        else:
            seen.add(key)
            rows.append(row)

    # Découpage par phrase d'origine : une phrase vue à l'entraînement n'est jamais mesurée.
    groups: dict[tuple, list[str]] = {}
    for row in rows:
        kind = row["group"].split("/")[0]
        bucket = groups.setdefault((kind, "" if kind == "grounded" else row["lang"]), [])
        if row["group"] not in bucket:
            bucket.append(row["group"])
    split_of = {}
    for bucket in groups.values():
        builder.rng.shuffle(bucket)
        n = max(1, round(len(bucket) * 0.12)) if len(bucket) >= 4 else 0
        for i, group in enumerate(bucket):
            split_of[group] = "test" if i < n else "val" if i < 2 * n else "train"
    for i, row in enumerate(rows):
        row["split"] = split_of[row.pop("group")]
        row["id"] = f"arz-{i:04d}"

    for path in sorted((DATA / "humain").glob("*.jsonl")):
        human = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        rows += [{"split": "train", "source": "humain"} | r for r in human]

    # Même question réécrite à l'identique dans deux découpages : elle reste à l'entraînement.
    trained = {user_text(r).lower() for r in rows if r["split"] == "train"}
    rows = [r for r in rows if r["split"] == "train" or user_text(r).lower() not in trained]
    # Peu d'exemples suffisent à surveiller et mesurer ; le reste coûterait du temps de GPU.
    for split, caps in CAPS.items():
        keep = set()
        for lang, limit in caps.items():
            part = [r for r in rows if r["split"] == split and r["lang"] == lang]
            builder.rng.shuffle(part)
            keep |= {id(r) for r in part[:limit]}
        rows = [r for r in rows if r["split"] != split or id(r) in keep]
    for split in ("train", "val", "test"):
        part = [r for r in rows if r["split"] == split]
        builder.rng.shuffle(part)
        lines = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in part)
        (DATA / f"{split}.jsonl").write_text(lines, encoding="utf-8")
        print(f"{split:<6}{len(part):>5}", dict(Counter(r["lang"] for r in part)))
    print("écartés :", dict(dropped))


if __name__ == "__main__":
    main()
