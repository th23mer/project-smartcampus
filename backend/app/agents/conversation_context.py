"""Construction du contexte conversationnel envoyé au LLM (SA-37)."""

from collections.abc import Mapping, Sequence

from app.core.config import BACKEND_DIR, REPO_DIR

#: Consigne système versionnée dans `prompts/` (jamais en ligne dans le code).
SYSTEM_PROMPT_FILE = "chat_system_fr.txt"
_PROMPT_DIRS = (REPO_DIR / "prompts", BACKEND_DIR / "prompts")


def _load_system_instruction() -> str:
    for folder in _PROMPT_DIRS:
        path = folder / SYSTEM_PROMPT_FILE
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    raise FileNotFoundError(f"Consigne système introuvable : {SYSTEM_PROMPT_FILE}")


SYSTEM_INSTRUCTION = _load_system_instruction()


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
