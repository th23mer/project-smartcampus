"""Consultation du catalogue officiel pour le profil connecté."""

from app.services.preregistrations import bac_profile
from app.tools.catalogue_tools import CheckEligibilityInput
from app.tools.orientation_config import TOOLS
from app.tools.search_catalogue import SearchCatalogueInput


async def discover(session, profile):
    queries = list(dict.fromkeys(s.strip()[:200] for s in profile.interests if s.strip()))[:8]
    if profile.goals:
        queries.extend(w[:200] for w in profile.goals.split() if len(w) > 3 and w not in queries)
    found = {}
    for term in queries[:10]:
        hits = await TOOLS["search_catalogue"](session, SearchCatalogueInput(query=term))
        for hit in hits.results:
            found.setdefault(hit.programme_id, (hit, set()))[1].add(term)
    return sorted(found.values(), key=lambda x: (-len(x[1]), x[0].code))[:5]


async def assess(session, profile, hit, year):
    return await TOOLS["check_eligibility"](
        session,
        CheckEligibilityInput(
            programme_id=hit.programme_id, academic_year=year, profile=bac_profile(profile, 1)
        ),
    )
