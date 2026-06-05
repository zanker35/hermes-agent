"""Gemini Grounding web search plugin - bundled, auto-loaded."""

from __future__ import annotations

from plugins.web.gemini_grounding.provider import GeminiGroundingWebSearchProvider


def register(ctx) -> None:
    """Register the Gemini Grounding provider with the plugin context."""
    ctx.register_web_search_provider(GeminiGroundingWebSearchProvider())
