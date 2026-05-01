"""SQLite persistence — engineer profiles, scored candidates."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterator, Optional

import sqlite_utils

from .config import get_config
from .models import EngineerProfile, ScoredEngineer


def _now() -> str:
    return datetime.utcnow().isoformat()


# ---------------------------------------------------------------------------
# Connection helpers
# ---------------------------------------------------------------------------


def _conn(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(db_path: str | Path) -> None:
    """Create tables if they don't exist."""
    conn = _conn(db_path)
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS profiles (
                login           TEXT NOT NULL,
                _raw            TEXT NOT NULL,
                fetched_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL,
                PRIMARY KEY (login)
            );

            CREATE TABLE IF NOT EXISTS candidates (
                login               TEXT PRIMARY KEY,
                name                TEXT,
                github_url          TEXT,
                email               TEXT,
                location            TEXT,
                bio_excerpt         TEXT,
                total_score         REAL DEFAULT 0,
                waterloo_score      REAL DEFAULT 0,
                startup_score       REAL DEFAULT 0,
                ai_native_score     REAL DEFAULT 0,
                hunger_score        REAL DEFAULT 0,
                signal_breakdown    TEXT DEFAULT '{}',
                top_signals         TEXT DEFAULT '[]',
                last_active_days_ago INTEGER,
                scored_at           TEXT,
                created_at          TEXT NOT NULL,
                updated_at          TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS ingest_state (
                source    TEXT PRIMARY KEY,
                state     TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
        """)
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Profile store
# ---------------------------------------------------------------------------


class ProfileStore:
    """CRUD for raw EngineerProfile records."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db = sqlite_utils.Database(str(self.db_path))

    def upsert_profile(self, profile: EngineerProfile) -> bool:
        """Insert or update a profile. Returns True if new."""
        now = _now()
        existing = list(self.db.execute_returning_dicts(
            "SELECT login FROM profiles WHERE login = ?", [profile.login]
        ))
        is_new = len(existing) == 0

        self.db["profiles"].insert({
            "login": profile.login,
            "_raw": profile.to_json(),
            "fetched_at": now,
            "updated_at": now,
        }, replace=True)

        return is_new

    def get_profile(self, login: str) -> Optional[EngineerProfile]:
        rows = list(self.db.execute_returning_dicts(
            "SELECT _raw FROM profiles WHERE login = ?", [login]
        ))
        if not rows:
            return None
        return EngineerProfile.model_validate_json(rows[0]["_raw"])

    def get_all_logins(self) -> list[str]:
        return [r["login"] for r in self.db.execute_returning_dicts(
            "SELECT login FROM profiles"
        )]

    def count(self) -> int:
        row = self.db.execute("SELECT COUNT(*) FROM profiles").fetchone()
        return row[0] if row else 0

    def last_fetched(self, source: str = "github") -> Optional[str]:
        rows = list(self.db.execute_returning_dicts(
            "SELECT fetched_at FROM profiles ORDER BY fetched_at DESC LIMIT 1"
        ))
        return rows[0]["fetched_at"] if rows else None


# ---------------------------------------------------------------------------
# Candidate store
# ---------------------------------------------------------------------------


class CandidateStore:
    """CRUD for scored ScoredEngineer records."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db = sqlite_utils.Database(str(self.db_path))

    def upsert_candidate(self, cand: ScoredEngineer) -> bool:
        """Insert or update a scored candidate. Returns True if new."""
        now = _now()
        existing = list(self.db.execute_returning_dicts(
            "SELECT login FROM candidates WHERE login = ?", [cand.login]
        ))
        is_new = len(existing) == 0

        row = {
            "login": cand.login,
            "name": cand.name,
            "github_url": cand.github_url,
            "email": cand.email,
            "location": cand.location,
            "bio_excerpt": cand.bio_excerpt[:500] if cand.bio_excerpt else "",
            "total_score": cand.total,
            "waterloo_score": cand.waterloo_score,
            "startup_score": cand.startup_struggle_score,
            "ai_native_score": cand.ai_native_score,
            "hunger_score": cand.hunger_score,
            "signal_breakdown": json.dumps(cand.signal_breakdown),
            "top_signals": json.dumps(cand.top_signals),
            "last_active_days_ago": cand.last_active_days_ago,
            "scored_at": now,
            "updated_at": now,
        }
        if is_new:
            row["created_at"] = now
            self.db["candidates"].insert(row)
        else:
            row["created_at"] = existing[0].get("created_at", now)
            self.db["candidates"].update([cand.login], row)

        return is_new

    def get_candidate(self, login: str) -> Optional[dict]:
        rows = list(self.db.execute_returning_dicts(
            "SELECT * FROM candidates WHERE login = ?", [login]
        ))
        return rows[0] if rows else None

    def get_all(self) -> list[dict]:
        return list(self.db.execute_returning_dicts(
            "SELECT * FROM candidates ORDER BY total_score DESC"
        ))

    def get_top(self, limit: int = 500) -> list[dict]:
        return list(self.db.execute_returning_dicts(
            "SELECT * FROM candidates ORDER BY total_score DESC LIMIT ?", [limit]
        ))

    def count_all(self) -> int:
        row = self.db.execute("SELECT COUNT(*) FROM candidates").fetchone()
        return row[0] if row else 0

    def get_all_for_export(self) -> Iterator[dict]:
        for row in self.db.execute_returning_dicts(
            "SELECT * FROM candidates ORDER BY total_score DESC"
        ):
            row["signal_breakdown"] = json.loads(row["signal_breakdown"] or "{}")
            row["top_signals"] = json.loads(row["top_signals"] or "[]")
            yield row

    def set_state(self, source: str, state: str) -> None:
        now = _now()
        self.db["ingest_state"].insert({
            "source": source,
            "state": state,
            "updated_at": now,
        }, replace=True)

    def get_state(self, source: str) -> Optional[str]:
        rows = list(self.db.execute_returning_dicts(
            "SELECT state FROM ingest_state WHERE source = ?", [source]
        ))
        return rows[0]["state"] if rows else None

    def purge_old(self, retention_days: int) -> int:
        cutoff = datetime.utcnow() - timedelta(days=retention_days)
        cutoff_str = cutoff.isoformat()
        try:
            rows = list(self.db.execute_returning_dicts(
                "SELECT login FROM candidates WHERE updated_at < ?", [cutoff_str]
            ))
            deleted = [r["login"] for r in rows]
            if deleted:
                self.db["candidates"].delete(deleted)
                return len(deleted)
        except Exception:
            pass
        return 0


# ---------------------------------------------------------------------------
# Global singletons
# ---------------------------------------------------------------------------

_profile_store: Optional[ProfileStore] = None
_candidate_store: Optional[CandidateStore] = None


def get_profile_store(db_path: str | Path | None = None) -> ProfileStore:
    global _profile_store
    if db_path:
        path = Path(db_path)
    else:
        path = Path(get_config().storage.db_path)
    if _profile_store is None or _profile_store.db_path != path:
        init_db(path)
        _profile_store = ProfileStore(path)
    return _profile_store


def get_candidate_store(db_path: str | Path | None = None) -> CandidateStore:
    global _candidate_store
    if db_path:
        path = Path(db_path)
    else:
        path = Path(get_config().storage.db_path)
    if _candidate_store is None or _candidate_store.db_path != path:
        init_db(path)
        _candidate_store = CandidateStore(path)
    return _candidate_store