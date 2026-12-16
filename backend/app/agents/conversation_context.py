"""Construction du contexte conversationnel envoyé au LLM (SA-37)."""

from collections.abc import Mapping, Sequence

SYSTEM_INSTRUCTION = (
    "Tu es l'assistant d'orientation de SmartCampus AI. Pour les tarifs, les conditions "
    "et les procédures d'admission, signale l'absence de source officielle vérifiée "
    "lorsqu'aucune source de ce type n'est disponible. L'historique sert uniquement "
    "à suivre la conversation et ne constitue pas une source officielle."
)


def build_conversation_context(
    history: Sequence[Mapping[str, str]],
    text: str,
    *,
    max_history_messages: int,
) -> list[dict[str, str]]:
    """Assemble les derniers messages autorisés, du plus ancien au plus récent."""
    if max_history_messages < 0:
        raise ValueError("max_history_messages doit être positif ou nul.")

    recent_messages = history[-max_history_messages:] if max_history_messages else ()
    return [
        {"role": "system", "content": SYSTEM_INSTRUCTION},
        *(dict(message) for message in recent_messages),
        {"role": "user", "content": text},
    ]
