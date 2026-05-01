"""Configuration loader — reads config.yaml, env var overrides."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel

from .models import (
    Config,
    AILibrariesConfig,
    WaterlooConfig,
    StartupConfig,
    HungerConfig,
    ScoringConfig,
    GitHubConfig,
    WebConfig,
    StorageConfig,
    OutputConfig,
    ScoringWeights,
)


def load_config(path: str | Path | None = None) -> Config:
    """Load config.yaml, optionally from a specific path."""
    if path is None:
        path = os.environ.get("HUNGRY_AI_FINDER_CONFIG", "config.yaml")
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Config file not found: {p}")
    data = yaml.safe_load(p.read_text())
    return Config.model_validate(data)


# Global singleton — lazily loaded
_config: Config | None = None


def get_config() -> Config:
    global _config
    if _config is None:
        _config = load_config()
    return _config


def reload_config(path: str | Path | None = None) -> Config:
    global _config
    _config = load_config(path)
    return _config