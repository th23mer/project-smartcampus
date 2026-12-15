"""Route de test du LLM (SA-36)."""

from typing import Annotated

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, StringConstraints

from app.agents.llm import generate_reply
from app.core.config import Settings, get_settings
from app.schemas.common import ErrorResponse

router = APIRouter(prefix="/llm", tags=["Système"])


class LlmProbeRequest(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class LlmProbeResponse(BaseModel):
    text: str


@router.post(
    "/probe",
    response_model=LlmProbeResponse,
    summary="Tester la génération d'une réponse du LLM",
    operation_id="probe_llm",
    responses={
        503: {"model": ErrorResponse, "description": "LLM_UNAVAILABLE"},
        504: {"model": ErrorResponse, "description": "LLM_TIMEOUT"},
    },
)
async def probe_llm(
    payload: LlmProbeRequest,
    settings: Annotated[Settings, Depends(get_settings)],
) -> LlmProbeResponse:
    async with httpx.AsyncClient() as client:
        text = await generate_reply(settings, [{"role": "user", "content": payload.text}], client)
    return LlmProbeResponse(text=text)
