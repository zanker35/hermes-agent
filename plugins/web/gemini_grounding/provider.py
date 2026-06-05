"""Gemini Grounding Search web search provider.

Uses Google Gemini's ``generateContent`` REST endpoint with the ``google_search``
tool to perform LLM-grounded web search. Each call is one full LLM inference
that returns:

  - a synthesized answer text (Gemini's prose summary of the findings)
  - grounding chunks (URL + title pairs) that back up the answer

This provider implements search only - no extract/crawl. Pair with
Firecrawl/Tavily/Exa/Parallel when ``web_extract`` is also needed.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List

import httpx

from agent.web_search_provider import WebSearchProvider

logger = logging.getLogger(__name__)


_DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
_DEFAULT_MODEL = "gemini-3.1-flash-lite"
_REQUEST_TIMEOUT = 60.0
_REDIRECT_TIMEOUT = 5.0

# Strip API keys from any text that gets surfaced as an error message.
_KEY_REDACT_RE = re.compile(
    r"(key=|x-goog-api-key[\"':\s]*)[^\s&\"',]+",
    re.IGNORECASE,
)


def _redact_key(text: str) -> str:
    """Replace any leaked API key in error text with ``***``."""
    return _KEY_REDACT_RE.sub(r"\1***", text)


def _resolve_citation_redirect_url(url: str, client: httpx.Client) -> str:
    """Resolve a Vertex grounding redirect URL to its real destination."""
    from urllib.parse import urlparse

    from tools.url_safety import is_safe_url

    initial_host = (urlparse(url).hostname or "").lower()
    if not (
        initial_host == "vertexaisearch.cloud.google.com"
        or initial_host.endswith(".vertexaisearch.cloud.google.com")
    ):
        return url

    try:
        resp = client.head(url, follow_redirects=True, timeout=_REDIRECT_TIMEOUT)
        final = str(resp.url) if resp.url else ""
        if not final:
            return url
        if not is_safe_url(final):
            logger.warning(
                "Gemini grounding redirect resolved to unsafe URL host=%s; "
                "falling back to original redirect",
                (urlparse(final).hostname or ""),
            )
            return url
        return final
    except Exception:
        return url


class GeminiGroundingWebSearchProvider(WebSearchProvider):
    """Search via Gemini's ``google_search`` grounding tool."""

    @property
    def name(self) -> str:
        return "gemini-grounding"

    @property
    def display_name(self) -> str:
        return "Gemini Grounding (Google Search)"

    def is_available(self) -> bool:
        """Return True when ``GEMINI_GROUNDING_API_KEY`` is set."""
        return bool(os.getenv("GEMINI_GROUNDING_API_KEY", "").strip())

    def supports_search(self) -> bool:
        return True

    def supports_extract(self) -> bool:
        return False

    def search(self, query: str, limit: int = 100) -> Dict[str, Any]:
        """Execute a grounded search via Gemini."""
        api_key = os.getenv("GEMINI_GROUNDING_API_KEY", "").strip()
        if not api_key:
            return {"success": False, "error": "GEMINI_GROUNDING_API_KEY is not set"}

        model = os.getenv("GEMINI_GROUNDING_MODEL", "").strip() or _DEFAULT_MODEL
        base_url = (
            os.getenv("GEMINI_GROUNDING_BASE_URL", "").strip().rstrip("/")
            or _DEFAULT_BASE_URL
        )
        try:
            safe_limit = max(1, int(limit))
        except (TypeError, ValueError):
            safe_limit = 100

        endpoint = f"{base_url}/models/{model}:generateContent"
        payload = {
            "contents": [{"parts": [{"text": query}]}],
            "tools": [{"google_search": {}}],
        }

        with httpx.Client(timeout=_REQUEST_TIMEOUT) as client:
            try:
                resp = client.post(
                    endpoint,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": api_key,
                    },
                    json=payload,
                )
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status == 429:
                    logger.warning("Gemini grounding rate-limited (429)")
                    return {
                        "success": False,
                        "error": (
                            "Gemini grounding rate-limited (HTTP 429). "
                            "Wait and retry, or use a different backend."
                        ),
                    }
                detail = ""
                try:
                    body = exc.response.json()
                    if isinstance(body, dict):
                        err = body.get("error") or {}
                        detail = str(err.get("message") or err.get("status") or "")
                except Exception:
                    detail = (exc.response.text or "")[:200]
                msg = f"Gemini grounding returned HTTP {status}"
                if detail:
                    msg += f": {_redact_key(detail[:200])}"
                logger.warning("Gemini grounding HTTP error: %s", msg)
                return {"success": False, "error": msg}
            except httpx.RequestError as exc:
                err_text = _redact_key(f"Could not reach Gemini grounding API: {exc}")
                logger.warning("Gemini grounding request error: %s", err_text)
                return {"success": False, "error": err_text}

            try:
                data = resp.json()
            except Exception as exc:
                logger.warning("Gemini grounding response parse error: %s", exc)
                return {
                    "success": False,
                    "error": "Could not parse Gemini grounding response as JSON",
                }

            if isinstance(data, dict) and data.get("error"):
                err = data.get("error") or {}
                msg = str(err.get("message") or err.get("status") or "unknown")
                return {
                    "success": False,
                    "error": f"Gemini grounding API error: {_redact_key(msg[:300])}",
                }

            candidates = (data.get("candidates") if isinstance(data, dict) else None) or []
            if not candidates:
                block_reason = (
                    (data.get("promptFeedback") or {}).get("blockReason")
                    if isinstance(data, dict)
                    else None
                )
                if block_reason:
                    return {
                        "success": False,
                        "error": f"Gemini grounding blocked the query: {block_reason}",
                    }
                return {
                    "success": False,
                    "error": "Gemini grounding returned no candidates",
                }

            first = candidates[0] if isinstance(candidates[0], dict) else {}
            content_obj = first.get("content") or {}
            parts = content_obj.get("parts") or []
            answer_text = "\n".join(
                str(p.get("text", ""))
                for p in parts
                if isinstance(p, dict) and p.get("text")
            ).strip()

            gm = first.get("groundingMetadata") or {}
            chunks = gm.get("groundingChunks") or []

            web: List[Dict[str, Any]] = []
            for chunk in chunks[:safe_limit]:
                if not isinstance(chunk, dict):
                    continue
                web_meta = chunk.get("web") or {}
                raw_uri = str(web_meta.get("uri", "") or "").strip()
                if not raw_uri:
                    continue
                resolved = _resolve_citation_redirect_url(raw_uri, client)
                web.append(
                    {
                        "title": str(web_meta.get("title", "") or ""),
                        "url": resolved,
                        "description": "",
                        "position": len(web) + 1,
                    }
                )

            grounding_metadata: Dict[str, Any] = {}
            for src_key, dst_key in (
                ("searchEntryPoint", "search_entry_point"),
                ("groundingSupports", "grounding_supports"),
                ("webSearchQueries", "web_search_queries"),
            ):
                if src_key in gm:
                    grounding_metadata[dst_key] = gm[src_key]

        logger.info(
            "Gemini grounding '%s': %d chunks (limit %d), answer %d chars",
            query,
            len(web),
            safe_limit,
            len(answer_text),
        )

        result_data: Dict[str, Any] = {
            "answer": answer_text,
            "web": web,
        }
        if grounding_metadata:
            result_data["grounding_metadata"] = grounding_metadata

        return {
            "success": True,
            "data": result_data,
        }

    def get_setup_schema(self) -> Dict[str, Any]:
        return {
            "name": self.display_name,
            "badge": "search only",
            "tag": (
                "LLM-grounded search via Gemini's google_search tool. "
                "Pair with an extract provider if you also need web_extract."
            ),
            "env_vars": [
                {
                    "key": "GEMINI_GROUNDING_API_KEY",
                    "prompt": "Gemini grounding API key",
                    "url": "https://aistudio.google.com/app/apikey",
                    "password": True,
                },
                {
                    "key": "GEMINI_GROUNDING_MODEL",
                    "prompt": "Gemini grounding model (leave empty for default)",
                    "url": None,
                    "password": False,
                    "advanced": True,
                },
            ],
        }


__all__ = [
    "GeminiGroundingWebSearchProvider",
    "_redact_key",
    "_resolve_citation_redirect_url",
]
