import os
from pathlib import Path
from collections.abc import Mapping


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
DATA_DIRECTORY = REPOSITORY_ROOT / "data"
DATABASE_PATH = DATA_DIRECTORY / "app.db"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
LLM_LOG_PATH = DATA_DIRECTORY / "logs" / "llm_calls.jsonl"

MODEL_PRICES_USD_PER_MILLION: dict[str, tuple[float, float]] = {}

PROVIDER_KEYS = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}
PROVIDER_MODELS = {
    "mock": ("mock", "mock"),
    "openai": ("gpt-4o-mini", "gpt-4o-mini"),
    "anthropic": ("claude-sonnet-4-5", "claude-haiku-4-5"),
    "gemini": ("gemini-2.5-pro", "gemini-2.5-flash"),
}


def default_provider(environment: Mapping[str, str] | None = None) -> str:
    environment = os.environ if environment is None else environment
    return next(
        (provider for provider, key in PROVIDER_KEYS.items() if environment.get(key, "").strip()),
        "mock",
    )


def default_settings(provider: str) -> dict[str, str]:
    strong_model, fast_model = PROVIDER_MODELS[provider]
    return {
        "llm_provider": provider,
        "llm_model": strong_model,
        "llm_model_fast": fast_model,
        "top_k": "8",
        "graph_hops": "2",
        "use_wikidata": "true",
        "use_reranker": "true",
    }