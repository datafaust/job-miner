"""Provider configuration and discovery for resume and cover letter generation."""

import os
import re
import time

import requests
from dotenv import load_dotenv

from job_miner.paths import PROJECT_DIR

OPENROUTER_URL = "https://openrouter.ai/api/v1"
OLLAMA_CONTEXT_TOKENS = 16384
OLLAMA_NUM_PREDICT = -1
OLLAMA_TIMEOUT_SECONDS = 1200
_catalog = []
_catalog_expires = 0


def openrouter_key():
    load_dotenv(PROJECT_DIR / ".env", override=False)
    return os.environ.get("OPENROUTER_API_KEY", "").strip()


def is_remote(model):
    return model.startswith("openrouter/")


def generation_config(model):
    if is_remote(model):
        return {"temperature": 0, "timeout_seconds": OLLAMA_TIMEOUT_SECONDS}
    return {"num_ctx": OLLAMA_CONTEXT_TOKENS, "num_predict": OLLAMA_NUM_PREDICT,
            "timeout_seconds": OLLAMA_TIMEOUT_SECONDS, "temperature": 0}


def llm_options(model):
    if is_remote(model):
        key = openrouter_key()
        if not key:
            raise ValueError("Set OPENROUTER_API_KEY in .env and restart the server.")
        return {"model": model, "base_url": OPENROUTER_URL, "api_key": key,
                "temperature": 0, "timeout": OLLAMA_TIMEOUT_SECONDS}
    return {"model": f"ollama/{model}", "base_url": "http://localhost:11434",
            "num_ctx": OLLAMA_CONTEXT_TOKENS, "num_predict": OLLAMA_NUM_PREDICT,
            "temperature": 0, "timeout": OLLAMA_TIMEOUT_SECONDS}


def openrouter_models():
    """Return a five-minute text-model catalog without exposing credentials."""
    global _catalog, _catalog_expires
    key = openrouter_key()
    if not key:
        raise ValueError("Set OPENROUTER_API_KEY in .env and restart the server.")
    if time.monotonic() < _catalog_expires:
        return _catalog
    try:
        response = requests.get(f"{OPENROUTER_URL}/models",
                                headers={"Authorization": f"Bearer {key}"}, timeout=10)
        response.raise_for_status()
        data = response.json()["data"]
        if not isinstance(data, list):
            raise ValueError("Invalid catalog")
        models = []
        for item in data:
            if not isinstance(item, dict):
                continue
            slug = item.get("id", "")
            architecture = item.get("architecture") or {}
            if not isinstance(slug, str) or not re.fullmatch(r"[A-Za-z0-9_.:/+-]+/[A-Za-z0-9_.:/+-]+", slug):
                continue
            if "text" not in architecture.get("input_modalities", []) or "text" not in architecture.get("output_modalities", []):
                continue
            pricing = item.get("pricing") or {}
            models.append({"id": f"openrouter/{slug}", "name": item.get("name") or slug,
                           "context_length": item.get("context_length"),
                           "prompt_price": pricing.get("prompt"),
                           "completion_price": pricing.get("completion"),
                           "structured_outputs": "structured_outputs" in (item.get("supported_parameters") or [])})
        _catalog = sorted(models, key=lambda item: item["name"].casefold())
        _catalog_expires = time.monotonic() + 300
        return _catalog
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("Could not load OpenRouter models. Check the API key and connection, then retry.") from None


def validate_remote_model(model):
    if not any(item["id"] == model for item in openrouter_models()):
        raise ValueError("Choose an available OpenRouter text model.")


def cover_letter_model(explicit=None, source_model=None):
    """User choice > task default > source resume > application default."""
    load_dotenv(PROJECT_DIR / '.env', override=False)
    return next(value.strip() for value in (
        explicit, os.environ.get('COVER_LETTER_MODEL'), source_model,
        os.environ.get('DEFAULT_MODEL'), 'openhermes',
    ) if isinstance(value, str) and value.strip())
