"""The web tools' calls to Tavily: `/search` for `web_search` and `/extract` for `fetch_url`.

The agent never connects to a web page itself; Tavily does. Each call is a JSON POST with
`Authorization: Bearer <TAVILY_API_KEY>`, as Tavily's API reference describes:

- `POST /search` with `{"query", "max_results"}` answers `{"results": [{title, url, content}]}`.
- `POST /extract` with `{"urls": [url]}` answers `{"results": [{url, raw_content}],
  "failed_results": [{url, error}]}`.

A network error, a timeout, a non-2xx answer or an unreadable body becomes `WebUnavailable`.
"""

from typing import Any

import httpx

from app.config import Settings

MAX_SEARCH_RESULTS = 5


class WebUnavailable(Exception):
    """Tavily could not be reached, or did not answer as expected. The message is the detail."""


async def _post(
    settings: Settings,
    path: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(
            base_url=settings.tavily_base_url,
            timeout=settings.web_timeout_seconds,
        ) as client:
            response = await client.post(
                path, json=body, headers={"Authorization": f"Bearer {settings.tavily_api_key}"}
            )
    except httpx.TimeoutException:
        seconds = settings.web_timeout_seconds
        raise WebUnavailable(f"Tavily did not answer within {seconds:g} s") from None
    except httpx.HTTPError as error:
        raise WebUnavailable(f"Tavily could not be reached: {type(error).__name__}") from None
    if not response.is_success:
        raise WebUnavailable(f"Tavily answered HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        raise WebUnavailable("Tavily's answer was not JSON") from None
    if not isinstance(data, dict):
        raise WebUnavailable("Tavily's answer was not a JSON object")
    return data


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


async def search(settings: Settings, query: str) -> list[dict[str, str]]:
    """Up to 5 results, each `{title, url, content}`, in Tavily's order."""
    data = await _post(settings, "/search", {"query": query, "max_results": MAX_SEARCH_RESULTS})
    results = data.get("results")
    if not isinstance(results, list):
        raise WebUnavailable("Tavily's answer had no results list")
    return [
        {
            "title": _text(item.get("title")),
            "url": _text(item.get("url")),
            "content": _text(item.get("content")),
        }
        for item in results
        if isinstance(item, dict) and _text(item.get("url"))
    ][:MAX_SEARCH_RESULTS]


async def extract(settings: Settings, url: str) -> str | None:
    """The page's main text, or `None` if Tavily could not extract it."""
    data = await _post(settings, "/extract", {"urls": [url]})
    results = data.get("results")
    if not isinstance(results, list):
        return None
    pages = [item for item in results if isinstance(item, dict)]
    # Output order is not guaranteed; with one URL asked for, prefer the exact match.
    for item in sorted(pages, key=lambda item: item.get("url") != url):
        content = item.get("raw_content")
        if isinstance(content, str):
            return content
    return None
