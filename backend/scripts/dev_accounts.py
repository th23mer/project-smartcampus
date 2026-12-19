"""Rôles, comptes staff de développement et identifiants fixes.

Ces comptes servent à l'authentification simulée (`X-Dev-User-Id`, `X-Dev-Institution-Id`),
réservée à `APP_ENV=dev|test`. Les UUID sont FIXES : les en-têtes documentés dans le README
restent valables après une remise à zéro de la base.

Aucune connexion possible : `password_hash` contient un marqueur qui n'est pas un hash Argon2id.
Un vrai compte staff se crée avec `scripts/create_staff.py`.
"""

from __future__ import annotations

import uuid

#: Marqueur non vérifiable : aucune connexion par mot de passe possible avec ces comptes.
NO_LOGIN_HASH = "!seed-sa18-pas-de-connexion"


def seed_uuid(n: int) -> uuid.UUID:
    """UUID fixe et lisible : 5eed0000-0000-4000-8000-<n sur 12 chiffres>."""
    return uuid.UUID(f"5eed0000-0000-4000-8000-{n:012d}")


# --- Institutions (identifiants fixes pour X-Dev-Institution-Id) --------------------------------
IIT_ID = seed_uuid(1001)
ISB_ID = seed_uuid(1002)

# --- Rôles (SA-3 staff_role + candidate ; périmètre institutionnel SA-13 D20) -------------------
ROLES: list[dict] = [
    {"code": "candidate", "label": "Candidat", "is_staff": False, "institution": None},
    {
        "code": "iit_academic_lead",
        "label": "Responsable académique IIT",
        "is_staff": True,
        "institution": "IIT",
    },
    {
        "code": "isb_academic_lead",
        "label": "Responsable académique ISB",
        "is_staff": True,
        "institution": "ISB",
    },
    {
        "code": "interview_lead",
        "label": "Responsable des entretiens",
        "is_staff": True,
        "institution": None,
    },
    {"code": "direction", "label": "Direction", "is_staff": True, "institution": None},
    {
        "code": "platform_admin",
        "label": "Administrateur de la plateforme",
        "is_staff": True,
        "institution": None,
    },
]

# --- Comptes staff fictifs ----------------------------------------------------------------------
# Clé = alias interne des scripts (auteur / publieur des lignes du catalogue).
STAFF: dict[str, dict] = {
    "iit_a": {
        "id": seed_uuid(1),
        "email": "resp.iit.a@example.tn",
        "full_name": "Responsable IIT A (compte fictif)",
        "roles": ["iit_academic_lead"],
        "institution": "IIT",
        "usage": "Rédige et publie le catalogue IIT (rédacteur et publieur).",
    },
    "isb": {
        "id": seed_uuid(3),
        "email": "resp.isb@example.tn",
        "full_name": "Responsable ISB (compte fictif)",
        "roles": ["isb_academic_lead"],
        "institution": "ISB",
        "usage": "Rédige et publie le catalogue ISB.",
    },
    "interview": {
        "id": seed_uuid(4),
        "email": "resp.entretiens@example.tn",
        "full_name": "Responsable des entretiens (compte fictif)",
        "roles": ["interview_lead"],
        "institution": None,
        "usage": "Créneaux, entretiens, banque de questions QCM.",
    },
    "direction": {
        "id": seed_uuid(5),
        "email": "direction@example.tn",
        "full_name": "Direction (compte fictif)",
        "roles": ["direction"],
        "institution": None,
        "usage": "Publie le catalogue ISB et les institutions ; décisions officielles.",
    },
    "admin": {
        "id": seed_uuid(6),
        "email": "admin.plateforme@example.tn",
        "full_name": "Administrateur plateforme (compte fictif)",
        "roles": ["platform_admin"],
        "institution": None,
        "usage": "Comptes, documents RAG (dépôt), supervision ; ne publie jamais (D-H).",
    },
}

#: Qui rédige et publie, par institution (publication directe par une seule personne,
#: décision du 2026-11-29).
AUTHORS: dict[str, str] = {
    "IIT": "iit_a",
    "ISB": "isb",
}
