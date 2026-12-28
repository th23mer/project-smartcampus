"""Routeur racine `/api/v1` : chaque domaine y ajoute son routeur.

Pour ajouter un domaine (ex. catalogue, SA-20/21) : créer `app/api/v1/<domaine>.py`
avec `router = APIRouter(prefix="/<chemin>", tags=["<Tag SA-5>"])`, puis l'inclure ici.
"""

from fastapi import APIRouter

from app.api.v1 import (  # SA-20 : catalogue  # SA-21 : frais et conditions
    agent_config,
    appointments,
    auth,
    candidate_profile,
    candidate_tracking,
    catalogue_admission,
    catalogue_curricula,
    catalogue_fees,
    catalogue_programmes,
    consents,
    conversations,
    document_changes,
    documents,
    equivalences,
    health,
    message_feedback,
    orientation,
    preregistrations,
    qcm,
    qcm_attempts,
    qcm_reports,
    visitor_sessions,
)
from app.schemas.common import ErrorResponse

#: Réponses d'erreur documentées pour toutes les routes (format SA-5 §1.4).
COMMON_ERROR_RESPONSES: dict[int | str, dict] = {
    422: {"model": ErrorResponse, "description": "Données invalides (VALIDATION_ERROR)."},
    500: {"model": ErrorResponse, "description": "Erreur interne (INTERNAL_ERROR)."},
}

api_router = APIRouter(responses=COMMON_ERROR_RESPONSES)
api_router.include_router(health.router)
api_router.include_router(auth.router)  # SA-28, SA-29
api_router.include_router(visitor_sessions.router)  # SA-25
api_router.include_router(conversations.router)  # SA-26
api_router.include_router(catalogue_programmes.router)  # SA-20
api_router.include_router(catalogue_curricula.router)  # SA-20
api_router.include_router(catalogue_fees.router)  # SA-21
api_router.include_router(catalogue_admission.router)  # SA-21
api_router.include_router(document_changes.router)  # SA-48
api_router.include_router(documents.router)  # SA-41
api_router.include_router(candidate_profile.router)  # SA-74
api_router.include_router(preregistrations.router)  # SA-74
api_router.include_router(equivalences.router)  # SA-70 à SA-72
api_router.include_router(message_feedback.router)  # ADR-07 §6 : retours 👍/👎
api_router.include_router(orientation.router)  # SA-66
api_router.include_router(agent_config.router)  # SA-67
api_router.include_router(consents.router)  # consentements (dont model_improvement)
api_router.include_router(appointments.slots_router)  # SA-75
api_router.include_router(appointments.router)  # SA-75
api_router.include_router(appointments.notifications_router)  # SA-75
api_router.include_router(qcm.questions_router)  # SA-78
api_router.include_router(qcm.criteria_router)  # SA-78
api_router.include_router(qcm_attempts.router)  # SA-79
api_router.include_router(qcm_reports.router)  # SA-80
api_router.include_router(candidate_tracking.router)  # SA-97
