"""SA-71 et SA-72. Calcul indicatif sans modification du dossier."""

import re
import unicodedata
from math import isfinite


def words(value):
    raw = unicodedata.normalize("NFKD", value.casefold())
    clean = "".join(c for c in raw if not unicodedata.combining(c))
    return set(re.findall(r"[\w+#]+", clean)) - set(
        ["le", "la", "les", "des", "de", "du", "et", "en", "a", "au"]
    )


def pair(src, dst):
    parts = {}
    weights = {}
    for key, weight in (("name", 4), ("content", 3), ("skills", 3)):
        a, b = words(src.get(key) or ""), words(dst.get(key) or "")
        if a and b:
            parts[key] = len(a & b) / len(a | b)
            weights[key] = weight
    if not parts or max(parts.values()) == 0:
        return 0, parts
    for key in ("hours", "credits"):
        a, b = src.get(key), dst.get(key)
        if a is not None and b is not None and b > 0:
            parts[key] = min(float(a) / float(b), 1)
            weights[key] = 1
    score = sum(parts[k] * w for k, w in weights.items()) / sum(weights.values())
    return round(score, 5), parts


def compare(origin, targets):
    if not targets:
        raise ValueError("Cursus vide")
    for rows in (origin, targets):
        if len({r["id"] for r in rows}) != len(rows):
            raise ValueError("Identifiants dupliqués")
        for r in rows:
            if not words(r["name"]):
                raise ValueError("Intitulé vide")
            for key in ("credits", "hours"):
                x = r.get(key)
                if x is not None and (not isfinite(x) or x < 0):
                    raise ValueError("Valeur numérique invalide")
    pairs = []
    for i, src in enumerate(origin):
        for j, dst in enumerate(targets):
            score, parts = pair(src, dst)
            if score >= 0.45:
                pairs.append((-score, i, j, parts))
    used, matched = set(), {}
    for neg, i, j, parts in sorted(pairs):
        if i in used or j in matched:
            continue
        used.add(i)
        matched[j] = dict(
            origin=origin[i]["id"],
            score=-neg,
            criteria=parts,
            verdict="equivalent" if -neg >= 0.8 else "partial",
        )
    lines = [
        dict(
            target=t["id"],
            name=t["name"],
            **matched.get(j, dict(origin=None, score=0, criteria={}, verdict="not_equivalent")),
        )
        for j, t in enumerate(targets)
    ]
    return dict(
        lines=lines,
        missing=[r["name"] for r in lines if r["origin"] is None],
        unused=[r["id"] for i, r in enumerate(origin) if i not in used],
        rate=round(100 * sum(r["score"] for r in lines) / len(lines), 2),
        decision=None,
        review_required=True,
    )
