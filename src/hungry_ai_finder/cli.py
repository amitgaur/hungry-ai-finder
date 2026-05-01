"""Typer CLI — hungry-ai-finder ingest / score / export."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn

from .config import get_config, load_config
from .db import init_db, get_profile_store, get_candidate_store
from .models import ScoredEngineer
from .ingest.github import GitHubIngester

app = typer.Typer(name="hungry-ai-finder", help="Hungry AI-native engineer sourcing pipeline")
console = Console()


def _db_path() -> Path:
    return Path(get_config().storage.db_path)


def _ensure_db():
    p = _db_path()
    if not p.exists():
        init_db(p)


# ---------------------------------------------------------------------------
# ingest
# ---------------------------------------------------------------------------

@app.command("ingest")
def ingest(
    source: str = typer.Option(
        "all",
        "--source", "-s",
        help="Source to ingest: github, web, or all",
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print profiles without persisting"),
    config_path: Optional[str] = None,
):
    """
    Run ingestion from GitHub and/or web search.
    """
    if config_path:
        load_config(config_path)

    _ensure_db()
    cfg = get_config()
    profile_store = get_profile_store()

    total_new = 0
    total_seen = 0

    # ── GitHub ───────────────────────────────────────────────────────────
    if source in ("all", "github"):
        with Progress(SpinnerColumn(), TextColumn("{task.description}"), console=console) as p:
            task = p.add_task("Ingesting from GitHub...", total=None)
            try:
                ingester = GitHubIngester(dry_run=dry_run)
                new_count = 0
                seen = set()

                for profile in ingester.ingest_all():
                    if profile.login in seen:
                        continue
                    seen.add(profile.login)

                    if not dry_run:
                        profile_store.upsert_profile(profile)

                    # Also fetch recent events to get last_active_date
                    if not dry_run and profile.last_active_date is None:
                        last_active = ingester.fetch_recent_events(profile.login)
                        if last_active:
                            profile.last_active_date = last_active
                            profile_store.upsert_profile(profile)

                    new_count += 1

                p.update(task, description=f"GitHub: {new_count} profiles", completed=True)
                total_new += new_count
                ingester.close()
            except Exception as e:
                console.print(f"[red]GitHub ingest error: {e}[/red]")
                import traceback; traceback.print_exc()

    # ── Web Search ───────────────────────────────────────────────────────
    if source in ("all", "web"):
        with Progress(SpinnerColumn(), TextColumn("{task.description}"), console=console) as p:
            task = p.add_task("Ingesting from web search...", total=None)
            try:
                from .ingest.web_search import WebSearchIngester
                ingester = WebSearchIngester(dry_run=dry_run)

                new_count = 0
                for query, profile in ingester.ingest_all():
                    if not dry_run:
                        profile_store.upsert_profile(profile)
                    new_count += 1

                p.update(task, description=f"Web: {new_count} profiles", completed=True)
                total_new += new_count
            except Exception as e:
                console.print(f"[red]Web ingest error: {e}[/red]")
                import traceback; traceback.print_exc()

    if dry_run:
        console.print("\n[yellow]--dry-run: no data was persisted.[/yellow]")
    else:
        console.print(
            f"\n[green]Ingest complete. {total_new} profiles stored in {_db_path()}[/green]"
        )


# ---------------------------------------------------------------------------
# score
# ---------------------------------------------------------------------------

@app.command("score")
def score(
    top_n: int = typer.Option(500, "--top-n", help="Keep top-N candidates after scoring"),
    config_path: Optional[str] = None,
):
    """
    Score all profiles in the DB, keep top-N.
    """
    if config_path:
        load_config(config_path)

    _ensure_db()
    profile_store = get_profile_store()
    candidate_store = get_candidate_store()
    cfg = get_config()

    logins = profile_store.get_all_logins()
    console.print(f"[cyan]Scoring {len(logins)} profiles...[/cyan]")

    scored = 0
    for login in logins:
        profile = profile_store.get_profile(login)
        if not profile:
            continue

        try:
            scored_cand = ScoredEngineer.from_profile(profile, cfg)

            # Fetch email via REST if missing
            if not scored_cand.email and profile.public_repos > 0:
                ingester = GitHubIngester()
                email = ingester.fetch_email_via_rest(login)
                ingester.close()
                if email:
                    scored_cand.email = email

            candidate_store.upsert_candidate(scored_cand)
            scored += 1

            if scored % 50 == 0:
                console.print(f"  Scored {scored}/{len(logins)}...")
        except Exception as e:
            console.print(f"[red]Error scoring {login}: {e}[/red]")

    console.print(f"[green]Scored {scored} candidates[/green]")


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------

@app.command("export")
def export(
    output: str = typer.Option("-", "--output", "-o", help="Output CSV path (default: stdout)"),
    top_n: int = typer.Option(500, "--top-n", help="Export top-N candidates"),
    min_score: Optional[float] = typer.Option(None, "--min-score", help="Minimum total score"),
    config_path: Optional[str] = None,
):
    """
    Export scored candidates to CSV.
    """
    if config_path:
        load_config(config_path)

    candidate_store = get_candidate_store()

    all_cands = list(candidate_store.get_all())

    # Filter by min_score
    if min_score is not None:
        all_cands = [c for c in all_cands if c.get("total_score", 0) >= min_score]

    # Sort by total_score desc
    all_cands.sort(key=lambda c: c.get("total_score", 0), reverse=True)
    all_cands = all_cands[:top_n]

    fieldnames = [
        "name", "handle", "github_url", "email", "location",
        "bio_excerpt", "total_score",
        "waterloo_score", "startup_score", "ai_native_score", "hunger_score",
        "top_signals", "last_active_days_ago",
    ]

    rows_out = []
    for c in all_cands:
        top_sigs = json.loads(c.get("top_signals", "[]")) if isinstance(c.get("top_signals"), str) else c.get("top_signals", [])
        rows_out.append({
            "name": c.get("name", "") or "",
            "handle": c.get("login", "") or c.get("handle", ""),
            "github_url": c.get("github_url", "") or f"https://github.com/{c.get('login', '')}",
            "email": c.get("email", "") or "",
            "location": c.get("location", "") or "",
            "bio_excerpt": (c.get("bio_excerpt", "") or "")[:300],
            "total_score": round(c.get("total_score", 0), 1),
            "waterloo_score": round(c.get("waterloo_score", 0), 1),
            "startup_score": round(c.get("startup_score", 0), 1),
            "ai_native_score": round(c.get("ai_native_score", 0), 1),
            "hunger_score": round(c.get("hunger_score", 0), 1),
            "top_signals": " | ".join(top_sigs),
            "last_active_days_ago": c.get("last_active_days_ago", "") or "",
        })

    if output == "-" or output == "":
        writer = csv.DictWriter(sys.stdout, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows_out:
            writer.writerow(row)
    else:
        p = Path(output)
        with p.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for row in rows_out:
                writer.writerow(row)
        console.print(f"[green]Exported {len(rows_out)} candidates to {p}[/green]")


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------

@app.command("status")
def status(config_path: Optional[str] = None):
    """
    Print current state of the pipeline DB.
    """
    if config_path:
        load_config(config_path)

    _ensure_db()
    profile_store = get_profile_store()
    candidate_store = get_candidate_store()

    console.print(f"DB: {_db_path()}")
    console.print(f"  Raw profiles:    {profile_store.count()}")
    console.print(f"  Scored candidates: {candidate_store.count_all()}")

    top5 = candidate_store.get_top(5)
    if top5:
        console.print("\nTop 5 candidates:")
        for c in top5:
            login = c.get("login", "?")
            name = c.get("name") or login
            score = c.get("total_score", 0)
            top_sigs_raw = c.get("top_signals", "[]")
            try:
                top_sigs = json.loads(top_sigs_raw) if isinstance(top_sigs_raw, str) else top_sigs_raw
                sigs_str = " | ".join(top_sigs[:3])
            except Exception:
                sigs_str = ""
            console.print(f"  [{score:.1f}] {name} ({login}) — {sigs_str}")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    app()