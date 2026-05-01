"""GitHub ingester — find and enrich Waterloo AI engineers via web search + GraphQL."""

from __future__ import annotations

import re
import time
from datetime import date, datetime, timedelta
from typing import Iterator, Optional

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from ..config import get_config
from ..models import EngineerProfile


# ---------------------------------------------------------------------------
# HTTP client with rate limit backoff
# ---------------------------------------------------------------------------

class RateLimitedClient:
    """httpx client with GitHub token auth and rate-limit handling."""

    def __init__(self, token: Optional[str] = None, rate_limit: Optional[dict] = None):
        self._token = token or _get_github_token()
        self._rl = rate_limit or {}
        self._requests_made = 0
        self._reset_time: Optional[datetime] = None

        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"

        self._http = httpx.Client(
            headers=headers,
            timeout=30,
            limits=httpx.Limits(max_keepalive_connections=10, max_connections=20),
        )

    def get(self, url: str, **kwargs) -> httpx.Response:
        self._requests_made += 1
        resp = self._http.get(url, **kwargs)
        self._handle_rate_limit(resp)
        return resp

    def post(self, url: str, **kwargs) -> httpx.Response:
        self._requests_made += 1
        resp = self._http.post(url, **kwargs)
        self._handle_rate_limit(resp)
        return resp

    def _handle_rate_limit(self, resp: httpx.Response) -> None:
        if resp.status_code == 403:
            rl_header = resp.headers.get("X-RateLimit-Remaining")
            reset_header = resp.headers.get("X-RateLimit-Reset")
            if reset_header:
                self._reset_time = datetime.fromtimestamp(int(reset_header))
            if rl_header == "0":
                # Wait until reset
                if self._reset_time:
                    wait_seconds = (self._reset_time - datetime.utcnow()).total_seconds()
                    if wait_seconds > 0:
                        time.sleep(min(wait_seconds + 1, 60))
        elif resp.status_code == 429:
            time.sleep(2)

    def close(self) -> None:
        self._http.close()

    @property
    def requests_made(self) -> int:
        return self._requests_made


def _get_github_token() -> Optional[str]:
    import os
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        return token
    # Try gh auth
    try:
        import subprocess
        result = subprocess.run(
            ["gh", "auth", "token"], capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# GraphQL queries
# ---------------------------------------------------------------------------

_USER_FRAGMENT = """
  login
  name
  email
  bio
  company
  location
  websiteUrl
  twitterUsername
  avatarUrl
  url
  createdAt
  updatedAt
  isHireable
  publicRepos: repositories(first: 100, orderBy: {field: UPDATED_AT, direction: DESC}) {
    totalCount
    nodes {
      name
      isPrivate
      isFork
      stargazerCount
      primaryLanguage { name }
      topics: repositoryTopics(first: 10) {
        nodes { topic { name } }
      }
    }
  }
  followers { totalCount }
  following { totalCount }
  contributionsCollection {
    totalCommitContributions
    contributionCalendar { totalContributions }
  }
  repositoriesContributedTo(first: 100) {
    totalCount
  }
"""


def _search_users_query(page_size: int = 25) -> tuple[str, dict]:
    """Return (query_string, variables_dict) for user search."""
    query = f"""
    query SearchUsers($query: String!, $after: String) {{
      search(query: $query, type: USER, first: {page_size}, after: $after) {{
        userCount
        pageInfo {{ hasNextPage endCursor }}
        nodes {{
          ... on User {{ {_USER_FRAGMENT} }}
        }}
      }}
    }}
    """
    return query, {}


# ---------------------------------------------------------------------------
# Ingester
# ---------------------------------------------------------------------------

class GitHubIngester:
    """Ingest Waterloo AI engineers via GitHub GraphQL search."""

    GRAPHQL_URL = "https://api.github.com/graphql"

    # Pre-built search queries targeting our ideal candidate
    BASE_QUERIES = [
        # Waterloo + available
        'location:Waterloo is:available',
        'location:Canada "University of Waterloo"',
        '"University of Waterloo" "open to work"',
        '"UWaterloo" "looking for opportunities"',
        '"UWaterloo" "CS" "2025"',
        '"UWaterloo" "software engineer" "available"',
        # YC + Waterloo
        '"YC" "UWaterloo"',
        '"YC W24" "Waterloo"',
        '"Y Combinator" "Waterloo"',
        # AI-native with Waterloo connection
        '"University of Waterloo" langchain',
        '"University of Waterloo" llm',
        '"UWaterloo" "ai-agent"',
        # CS students looking for first role
        '"looking for first engineering role"',
        '"seeking opportunities" "CS"',
        '"CS" "graduating" "2025"',
    ]

    def __init__(self, http: Optional[RateLimitedClient] = None, dry_run: bool = False):
        self.cfg = get_config()
        self.http = http or RateLimitedClient(rate_limit=self.cfg.github.rate_limit)
        self.dry_run = dry_run
        self._count = 0

    def ingest_all(self) -> Iterator[EngineerProfile]:
        """Run all base queries, yield profiles."""
        seen = set()

        for query in self.BASE_QUERIES:
            for profile in self._search(query):
                if profile.login not in seen:
                    seen.add(profile.login)
                    self._count += 1
                    if not self.dry_run:
                        yield profile
                    else:
                        yield profile

    def _search(self, query: str) -> Iterator[EngineerProfile]:
        """Execute a GraphQL search and yield profiles."""
        gql_query, vars = _search_users_query(self.cfg.github.page_size)
        vars["query"] = query

        after = None
        page_count = 0
        max_pages = 5  # safety cap

        while page_count < max_pages:
            if after:
                vars["after"] = after

            resp = self.http.post(self.GRAPHQL_URL, json={"query": gql_query, "variables": vars})

            if resp.status_code != 200:
                break

            data = resp.json()
            if "errors" in data:
                break

            search_data = data.get("data", {}).get("search", {})
            nodes = search_data.get("nodes", [])
            page_info = search_data.get("pageInfo", {})

            for node in nodes:
                profile = self._parse_user_node(node)
                if profile:
                    yield profile

            if not page_info.get("hasNextPage"):
                break

            after = page_info.get("endCursor")
            page_count += 1
            time.sleep(0.5)  # be gentle

    def _parse_user_node(self, node: dict) -> Optional[EngineerProfile]:
        """Parse a GraphQL user node into an EngineerProfile."""
        if not node or node.get("login") is None:
            return None

        login = node.get("login", "")

        # Skip bots and very old accounts (likely not active candidates)
        if login.endswith("[bot]"):
            return None

        # Parse repo data
        public_repos = node.get("publicRepos", {}).get("totalCount", 0)
        repos_nodes = node.get("publicRepos", {}).get("nodes", [])

        repo_names = []
        repo_topics = []
        total_stars = 0

        for repo in repos_nodes:
            if repo.get("isPrivate"):
                continue
            repo_names.append(repo.get("name", ""))
            total_stars += repo.get("stargazerCount", 0)
            for rt in (repo.get("topics", {}) or {}).get("nodes", []):
                if rt.get("topic"):
                    repo_topics.append(rt["topic"].get("name", ""))

        # Last active: use most recent repo update (proxy via contributions)
        last_active_date = None
        contributions = (node.get("contributionsCollection", {}) or {}).get("contributionCalendar", {})
        # Fall back to repo activity as proxy
        if repos_nodes:
            # Use repo updatedAt as proxy - not directly available, skip
            pass

        profile = EngineerProfile(
            login=login,
            name=node.get("name"),
            email=node.get("email"),
            bio=node.get("bio"),
            company=node.get("company"),
            location=node.get("location"),
            blog=node.get("websiteUrl"),
            twitter_username=node.get("twitterUsername"),
            github_url=f"https://github.com/{login}",
            public_repos=public_repos,
            followers=node.get("followers", {}).get("totalCount", 0),
            following=node.get("following", {}).get("totalCount", 0),
            created_at=node.get("createdAt"),
            updated_at=node.get("updatedAt"),
            repo_names=repo_names,
            repo_topics=repo_topics,
            total_stars=total_stars,
            last_active_date=last_active_date,
        )

        return profile

    def fetch_email_via_rest(self, login: str) -> Optional[str]:
        """Fetch public email via GitHub REST API."""
        resp = self.http.get(f"https://api.github.com/users/{login}")
        if resp.status_code == 200:
            data = resp.json()
            email = data.get("email")
            if email:
                return email
        return None

    def fetch_recent_events(self, login: str, days: int = 90) -> Optional[date]:
        """Fetch recent events to determine last active date."""
        since = datetime.utcnow() - timedelta(days=days)
        url = f"https://api.github.com/users/{login}/events?since={since.isoformat()}"
        resp = self.http.get(url)
        if resp.status_code == 200:
            events = resp.json()
            if events:
                # Get the most recent event date
                first_event = events[0]
                created_str = first_event.get("created_at", "")
                if created_str:
                    try:
                        return datetime.fromisoformat(created_str.replace("Z", "+00:00")).date()
                    except Exception:
                        pass
        return None

    def close(self) -> None:
        if self.http:
            self.http.close()