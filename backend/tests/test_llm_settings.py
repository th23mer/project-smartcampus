"""Réglages du LLM (SA-36) : variables vides venant de Docker Compose et consigne versionnée."""

from app.agents.conversation_context import SYSTEM_INSTRUCTION
from app.core.config import Settings
from app.services.chat import GraphResponder, get_chat_responder


def test_variables_llm_vides_equivalent_a_absentes() -> None:
    # Compose transmet `LLM_BASE_URL=""` quand le LLM n'est pas configuré : l'appli démarre
    # quand même ; le graphe (ADR-07) sert les chemins sans LLM et applique le secours
    # déterministe pour le texte libre.
    settings = Settings(llm_base_url="", llm_model="", llm_api_key="")
    assert settings.llm_base_url is None
    assert settings.llm_model is None
    assert settings.llm_api_key is None
    assert isinstance(get_chat_responder(settings), GraphResponder)


def test_llm_configure_donne_le_repondeur_du_graphe() -> None:
    settings = Settings(llm_base_url="http://llm.example:8080/v1", llm_model="qwen3")
    assert isinstance(get_chat_responder(settings), GraphResponder)


def test_consigne_systeme_lue_depuis_prompts() -> None:
    assert "source officielle" in SYSTEM_INSTRUCTION
