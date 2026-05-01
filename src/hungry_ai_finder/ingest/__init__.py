"""Ingest package."""

from .github import GitHubIngester
from .web_search import WebSearchIngester

__all__ = ["GitHubIngester", "WebSearchIngester"]