"""Forbindelsen til sprogmodellen, som går gennem OpenRouter.

OpenRouter tager imod samme slags kald som Claudes eget API. Derfor kan vi
bruge Anthropics SDK og skifte model ved at rette navnet i ``.env``.
"""

from __future__ import annotations

import os

import anthropic

BASE_URL = "https://openrouter.ai/api"
DEFAULT_MODEL = "anthropic/claude-haiku-5.5"


def make_client(max_retries: int = 2) -> anthropic.AsyncAnthropic | None:
    """Klient til OpenRouter, eller None, hvis nøglen mangler."""
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        return None
    # Når auth_token er sat, læser SDK'et ikke en ANTHROPIC_API_KEY fra miljøet.
    return anthropic.AsyncAnthropic(auth_token=key, base_url=BASE_URL, max_retries=max_retries)
