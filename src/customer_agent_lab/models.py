"""Bedrock models for the Customer Agent, the browser operator, and the Judge.

Every agent resends its whole conversation on each model call, so without prompt caching
the input cost grows with the square of the turn count. Caching puts a cache point after
the tool definitions, after the system prompt, and near the end of the conversation, so
each call reads the earlier prefix from the cache. Strands skips cache points for models
that do not take them.
"""

from __future__ import annotations

from typing import Any

from strands import models
from strands.models import CacheConfig

PROMPT_CACHE = CacheConfig(strategy="auto", tools_ttl=True, system_prompt_ttl=True)


def bedrock_model(model_id: str, **kwargs: Any) -> models.BedrockModel:
    """A Bedrock (Converse) model with prompt caching on. ``kwargs`` go to BedrockModel."""
    # Looked up at call time so tests can substitute the class.
    return models.BedrockModel(model_id=model_id, cache_config=PROMPT_CACHE, **kwargs)
