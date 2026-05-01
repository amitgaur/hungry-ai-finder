"""Web search ingester — finds Waterloo AI engineers via Brave web search.

Uses the web_search tool (Brave Search API) to find GitHub profiles matching
our target signals, then parses results into EngineerProfile objects.

Note: web_search is called directly from ingest_all() via subprocess + httpx
since it's not a Python module. We use the BRAVE_SEARCH_API_KEY env var.
"""

from __future__ import annotations

import os
import re
from typing import Iterator, Optional

import httpx

from ..config import get_config
from ..models import EngineerProfile


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_GITHUB_URL_RE = re.compile(r"github\.com/([a-zA-Z0-9][a-zA-Z0-9_-]{0,38})", re.IGNORECASE)


def extract_github_handle(url: str) -> Optional[str]:
    """Extract GitHub handle from a URL."""
    m = _GITHUB_URL_RE.search(url)
    return m.group(1) if m else None


def _parse_bio_from_snippet(snippet: str, title: str) -> str:
    """Try to extract a bio from search snippet/title."""
    bio = snippet or title or ""
    bio = re.sub(r"^GitHub\s*", "", bio, flags=re.IGNORECASE)
    for delim in [" — ", " - ", " | ", "::"]:
        if delim in bio:
            bio = bio.split(delim)[0]
    return bio.strip()[:300]


# ---------------------------------------------------------------------------
# Brave Search API caller
# ---------------------------------------------------------------------------

def _brave_search(query: str, count: int = 30) -> list[dict]:
    """
    Run a Brave Search API call.
    Returns list of {url, title, snippet} dicts.
    """
    api_key = os.environ.get("BRAVE_SEARCH_API_KEY") or os.environ.get("BRAVE_API_KEY")
    if not api_key:
        return []

    try:
        client = httpx.Client(timeout=15)
        resp = client.get(
            "https://api.search.brave.com/res/v1/web/search",
            headers={"Accept": "application/json", "X-Subscription-Token": api_key},
            params={"q": query, "count": min(count, 20)},
        )
        client.close()

        if resp.status_code == 200:
            data = resp.json()
            web_results = data.get("web", {}).get("results", [])
            return [
                {
                    "url": r.get("url", ""),
                    "title": r.get("title", ""),
                    "snippet": r.get("description", ""),
                }
                for r in web_results
            ]
    except Exception:
        pass

    return []


# ---------------------------------------------------------------------------
# Ingester
# ---------------------------------------------------------------------------

class WebSearchIngester:
    """Find Waterloo AI engineers via Brave web search."""

    def __init__(self, dry_run: bool = False):
        self.cfg = get_config()
        self.dry_run = dry_run
        self._seen = set()
        self._count = 0

    def ingest_all(self) -> Iterator[tuple[str, EngineerProfile]]:
        """
        Run web search queries from config.
        Yields (source_query, EngineerProfile) tuples.
        """
        for query in self.cfg.web.queries:
            yield from self._search(query)

    def _search(self, query: str) -> Iterator[tuple[str, EngineerProfile]]:
        """
        Run a single web search, parse results, yield (query, profile).
        """
        results = _brave_search(query, self.cfg.web.max_results_per_query)

        for result in results:
            url = result.get("url", "")
            handle = extract_github_handle(url)
            if not handle or handle in self._seen:
                continue

            self._seen.add(handle)
            profile = self._minimal_profile(handle, result)
            self._count += 1

            if not self.dry_run:
                yield (query, profile)
            else:
                yield (query, profile)

    def _minimal_profile(self, handle: str, result: dict) -> EngineerProfile:
        """Create a minimal EngineerProfile from a search result."""
        url = result.get("url", f"https://github.com/{handle}")
        snippet = result.get("snippet", "")
        title = result.get("title", "")
        bio = _parse_bio_from_snippet(snippet, title)

        return EngineerProfile(
            login=handle,
            name=handle,
            bio=bio,
            github_url=url,
        )


# ---------------------------------------------------------------------------
# Utility
# ---------------------------------------------------------------------------

def search_query_handles(query: str, max_results: int = 30) -> list[str]:
    """Run web search and extract GitHub handles."""
    results = _brave_search(query, max_results)
    handles = []
    for r in results:
        h = extract_github_handle(r.get("url", ""))
        if h:
            handles.append(h)
    return handles