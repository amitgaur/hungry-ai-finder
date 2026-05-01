"""Pydantic models for the hungry AI-native engineer sourcing domain."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Optional

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Raw profile (from GitHub API)
# ---------------------------------------------------------------------------

class EngineerProfile(BaseModel):
    """A candidate engineer profile — raw from GitHub GraphQL/REST."""
    login: str                      # GitHub handle
    name: Optional[str] = None
    email: Optional[str] = None
    bio: Optional[str] = None
    company: Optional[str] = None
    location: Optional[str] = None
    blog: Optional[str] = None     # personal site
    twitter_username: Optional[str] = None
    github_url: str = ""
    public_repos: int = 0
    followers: int = 0
    following: int = 0
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    # Last active date (from events or recent commits)
    last_active_date: Optional[date] = None
    # Repository names (for AI stack analysis)
    repo_names: list[str] = Field(default_factory=list)
    # Repository topics (from REST API)
    repo_topics: list[str] = Field(default_factory=list)
    # Total stars across all public repos
    total_stars: int = 0
    # Whether the email is public on GitHub
    email_public: bool = False

    @property
    def handle(self) -> str:
        return self.login

    @property
    def personal_site(self) -> Optional[str]:
        return self.blog or None

    @property
    def twitter_handle(self) -> Optional[str]:
        return self.twitter_username

    def to_dict(self) -> dict:
        return self.model_dump()

    def to_json(self) -> str:
        return self.model_dump_json()


# ---------------------------------------------------------------------------
# Scored candidate
# ---------------------------------------------------------------------------

class ScoredEngineer(BaseModel):
    """EngineerProfile with computed signal scores."""
    # Identity
    login: str
    name: Optional[str] = None
    github_url: str = ""
    email: Optional[str] = None
    location: Optional[str] = None
    bio_excerpt: str = ""

    # Individual scores (0-25 each, max 100 total)
    waterloo_score: float = 0.0
    startup_struggle_score: float = 0.0
    ai_native_score: float = 0.0
    hunger_score: float = 0.0
    total: float = 0.0

    # Signal breakdown (stored as JSON in DB)
    signal_breakdown: dict = Field(default_factory=dict)

    # Top signals for display
    top_signals: list[str] = Field(default_factory=list)

    # Activity
    last_active_days_ago: Optional[int] = None

    # Internal: raw profile for enrichment
    _raw_profile: Optional[EngineerProfile] = None

    class Config:
        arbitrary_types_allowed = True

    def to_csv_row(self) -> dict:
        return {
            "name": self.name or "",
            "handle": self.login,
            "github_url": self.github_url,
            "email": self.email or "",
            "location": self.location or "",
            "bio_excerpt": self.bio_excerpt[:200] if self.bio_excerpt else "",
            "total_score": round(self.total, 1),
            "waterloo_score": round(self.waterloo_score, 1),
            "startup_score": round(self.startup_struggle_score, 1),
            "ai_native_score": round(self.ai_native_score, 1),
            "hunger_score": round(self.hunger_score, 1),
            "top_signals": " | ".join(self.top_signals),
            "last_active_days_ago": self.last_active_days_ago or "",
        }

    @classmethod
    def from_profile(cls, profile: EngineerProfile, config: "Config") -> "ScoredEngineer":
        """Compute scores for a raw profile."""
        signals = _compute_signals(profile, config)

        total = (
            signals["waterloo_score"] +
            signals["startup_struggle_score"] +
            signals["ai_native_score"] +
            signals["hunger_score"]
        )

        # Bio excerpt
        bio_excerpt = profile.bio or ""

        # Last active days
        last_active_days = None
        if profile.last_active_date:
            last_active_days = (date.today() - profile.last_active_date).days

        return cls(
            login=profile.login,
            name=profile.name,
            github_url=profile.github_url,
            email=profile.email,
            location=profile.location,
            bio_excerpt=bio_excerpt,
            waterloo_score=signals["waterloo_score"],
            startup_struggle_score=signals["startup_struggle_score"],
            ai_native_score=signals["ai_native_score"],
            hunger_score=signals["hunger_score"],
            total=round(total, 1),
            signal_breakdown=signals["breakdown"],
            top_signals=signals["top_signals"],
            last_active_days_ago=last_active_days,
            _raw_profile=profile,
        )


# ---------------------------------------------------------------------------
# Signal computation
# ---------------------------------------------------------------------------

def _compute_signals(profile: EngineerProfile, config: "Config") -> dict:
    """Compute all four scores for a profile. Returns dict with scores + breakdown."""
    breakdown = {}

    # ── Waterloo Score (0-25) ───────────────────────────────────────────────
    ws = 0.0
    text = f"{profile.bio or ''} {profile.location or ''} {profile.name or ''}".lower()

    waterloo_kw = [k.lower() for k in config.waterloo.keywords]
    if any(kw in text for kw in waterloo_kw):
        ws += 10
        breakdown["waterloo_keyword"] = 1

    degree_kw = [k.lower() for k in config.waterloo.degree_keywords]
    degree_matches = sum(1 for kw in degree_kw if kw in text)
    ws += min(degree_matches * 3, 6)
    if degree_matches:
        breakdown["degree_match"] = degree_matches

    grad_kw = config.waterloo.graduation_patterns
    if profile.bio:
        for gp in grad_kw:
            if gp.lower() in profile.bio.lower():
                ws += 5
                breakdown["graduation_pattern"] = gp
                break

    ws = min(ws, 25.0)

    # ── Startup / Struggle Score (0-25) ───────────────────────────────────
    ss = 0.0
    bio_lower = (profile.bio or "").lower()

    yc_kw = [p.lower() for p in config.startup.yc_patterns]
    yc_matches = sum(1 for kw in yc_kw if kw in bio_lower)
    ss += min(yc_matches * 5, 10)
    if yc_matches:
        breakdown["yc_mentions"] = yc_matches

    ex_founder_kw = [p.lower() for p in config.startup.ex_founder_patterns]
    if any(kw in bio_lower for kw in ex_founder_kw):
        ss += 8
        breakdown["ex_founder"] = 1

    seeking_kw = [p.lower() for p in config.startup.seeking_role_patterns]
    seeking_matches = sum(1 for kw in seeking_kw if kw in bio_lower)
    ss += min(seeking_matches * 4, 7)
    if seeking_matches:
        breakdown["seeking_role"] = seeking_matches

    ss = min(ss, 25.0)

    # ── AI-Native Score (0-25) ────────────────────────────────────────────
    ai = 0.0

    # Check repo names + topics for AI libraries
    all_text = " ".join(profile.repo_names + profile.repo_topics).lower()
    bio_text = (profile.bio or "").lower()

    lib_kw = [l.lower() for l in config.ai_stack.libraries]
    lib_matches = sum(1 for lib in lib_kw if lib in all_text or lib in bio_text)
    ai += min(lib_matches * 3, 15)
    if lib_matches:
        breakdown["ai_libraries"] = lib_matches

    topic_kw = [t.lower() for t in config.ai_stack.topics]
    topic_matches = sum(1 for t in topic_kw if t in all_text)
    ai += min(topic_matches * 2.5, 10)
    if topic_matches:
        breakdown["ai_topics"] = topic_matches

    # Deployment platforms
    deploy_kw = [p.lower() for p in config.ai_stack.deployment_platforms]
    deploy_matches = sum(1 for kw in deploy_kw if kw in all_text)
    ai += min(deploy_matches * 2, 5)
    if deploy_matches:
        breakdown["deployment_platforms"] = deploy_matches

    ai = min(ai, 25.0)

    # ── Hunger Score (0-25) ───────────────────────────────────────────────
    hs = 0.0

    avail_kw = [k.lower() for k in config.hunger.availability_keywords]
    bio_lower = (profile.bio or "").lower()
    avail_matches = sum(1 for kw in avail_kw if kw in bio_lower)
    hs += min(avail_matches * 5, 15)
    if avail_matches:
        breakdown["availability_keywords"] = avail_matches

    # Recent activity (last_active_date within threshold)
    if profile.last_active_date:
        days_ago = (date.today() - profile.last_active_date).days
        if days_ago <= config.hunger.active_threshold_days:
            hs += 10 - (days_ago / config.hunger.active_threshold_days) * 5
            breakdown["recent_activity_days"] = days_ago

    # No company affiliation
    if not profile.company or profile.company.strip() in ("", "@", "null", "none"):
        hs += 5
        breakdown["no_company"] = 1

    # Low followers = undiscovered = hungry
    if profile.followers < 100:
        hs += min(profile.followers / 20, 5)
        breakdown["low_followers"] = profile.followers

    hs = min(hs, 25.0)

    # ── Top signals ─────────────────────────────────────────────────────
    top = []
    if ws >= 10:
        top.append(f"Waterloo CS ({ws:.0f})")
    if ss >= 8:
        top.append(f"Startup/Founder ({ss:.0f})")
    if ai >= 8:
        top.append(f"AI-native stack ({ai:.0f})")
    if hs >= 8:
        top.append(f"Available/Hungry ({hs:.0f})")

    return {
        "waterloo_score": ws,
        "startup_struggle_score": ss,
        "ai_native_score": ai,
        "hunger_score": hs,
        "breakdown": breakdown,
        "top_signals": top[:5],
    }


# ---------------------------------------------------------------------------
# Config (Pydantic model mirroring config.yaml)
# ---------------------------------------------------------------------------

class AILibrariesConfig(BaseModel):
    libraries: list[str] = []
    topics: list[str] = []
    deployment_platforms: list[str] = []


class WaterlooConfig(BaseModel):
    keywords: list[str] = []
    graduation_patterns: list[str] = []
    degree_keywords: list[str] = []


class StartupConfig(BaseModel):
    yc_patterns: list[str] = []
    ex_founder_patterns: list[str] = []
    seeking_role_patterns: list[str] = []


class HungerConfig(BaseModel):
    availability_keywords: list[str] = []
    active_threshold_days: int = 60


class ScoringWeights(BaseModel):
    waterloo_score: int = 25
    startup_struggle_score: int = 25
    ai_native_score: int = 25
    hunger_score: int = 25


class ScoringConfig(BaseModel):
    weights: ScoringWeights = Field(default_factory=ScoringWeights)
    half_life_days: int = 45
    window_days: int = 180
    top_n: int = 500


class GitHubConfig(BaseModel):
    page_size: int = 25
    max_profiles_per_run: int = 200
    rate_limit: dict = Field(default_factory=dict)


class WebConfig(BaseModel):
    queries: list[str] = []
    max_results_per_query: int = 30


class StorageConfig(BaseModel):
    db_path: str = "hungry_ai_finder.db"
    retention_days: int = 90


class OutputConfig(BaseModel):
    csv_columns: list[str] = []


class Config(BaseModel):
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)
    github: GitHubConfig = Field(default_factory=GitHubConfig)
    web: WebConfig = Field(default_factory=WebConfig)
    ai_stack: AILibrariesConfig = Field(default_factory=AILibrariesConfig)
    waterloo: WaterlooConfig = Field(default_factory=WaterlooConfig)
    startup: StartupConfig = Field(default_factory=StartupConfig)
    hunger: HungerConfig = Field(default_factory=HungerConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    output: OutputConfig = Field(default_factory=OutputConfig)