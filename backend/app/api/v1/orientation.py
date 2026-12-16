from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUserDep
from app.schemas.catalogue_common import AcademicYear
from app.services import candidate_profile
from app.tools.orientation import assess, discover

router = APIRouter(prefix="/orientation", tags=["Orientation"])


@router.get("/recommendations")
async def recommendations(
    academic_year: AcademicYear,
    user: CurrentUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """Parcours indicatif pour une entrée en première année. Aucun effet sur l'admission."""
    candidate_profile.ensure_candidate(user)
    profile = await candidate_profile.load(session, user.id)
    if profile is None:
        raise AppError(ErrorCode.NOT_FOUND, details={"reason": "profile_missing"})
    items = []
    for hit, terms in await discover(session, profile):
        eligibility = await assess(session, profile, hit, academic_year)
        items.append(dict(programme=hit, matched_terms=sorted(terms), eligibility=eligibility))
    return dict(
        indicative=True,
        items=items,
        next_step="Consulter les critères et les sources."
        if items
        else "Précisez vos centres d’intérêt ou votre objectif de formation.",
    )
