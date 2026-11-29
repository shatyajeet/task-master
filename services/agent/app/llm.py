"""The chat model: one OpenAI-compatible client for hosted and local models alike."""

from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from app.config import Settings, get_settings


def chat_model(settings: Settings | None = None) -> ChatOpenAI:
    """A client for LLM_BASE_URL. Every call uses temperature 0 and seed 7."""
    settings = settings or get_settings()
    return ChatOpenAI(
        model=settings.llm_model,
        base_url=settings.llm_base_url,
        api_key=SecretStr(settings.llm_api_key),
        temperature=0,
        seed=7,
        timeout=120,
        max_retries=2,
    )
