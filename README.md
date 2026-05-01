# Hungry AI Finder

Finds "hungry AI-native engineers" — Waterloo/CS grads, YC rejects, and unfunded founders who built AI projects in public and are now looking for work.

## Signals We Look For

### 🏳 Waterloo / CS Grad Signals
- Bio or location mentions "Waterloo", "UWaterloo", "University of Waterloo"
- Graduation year pattern in bio (e.g., `'26`, `2026`, `graduating`)
- Bio mentions "CS", "Computer Science", "SE" (Software Engineering)

### 🚀 Startup / Funding Struggle Signals
- YC application/reject pattern: `YC W24 applicant`, `YC reject`, `Y Combinator`
- Ex-founder patterns: `ex-founder`, `previously founded`, `former founder`
- Seeking first role: `looking for first engineering role`, `seeking opportunities`

### 🤖 AI-Native Signals
- Repo uses: LangChain, LlamaIndex, vLLM, Ollama, AutoGen, crewai, semantic-kernel
- Repo topics: `llm`, `rag`, `fine-tuning`, `vector-db`, `ai-agent`, `autogen`, `ollama`
- Deployed on Replit, Railway, Render, Vercel, Gradio Spaces

### 🔥 Hunger / Availability Signals
- Last commit within 30-60 days (via GitHub Events API)
- No company link in bio
- Bio keywords: `open to work`, `seeking`, `looking for`, `available`

## Scoring (0-100)

| Score | Max | Description |
|-------|-----|-------------|
| `waterloo_score` | 25 | Waterloo grad + CS degree signals |
| `startup_struggle_score` | 25 | YC reject + ex-founder + seeking work |
| `ai_native_score` | 25 | AI library diversity + deployed projects |
| `hunger_score` | 25 | Recent activity + availability + low followers |
| **total** | **100** | Sum of all four |

## Data Sources (All Free)

1. **GitHub GraphQL API** — search for Waterloo users, enrich with full profiles, repo topics, and stars
2. **GitHub REST API** — fetch public emails, recent events for last_active_date
3. **Brave Search API** — run Waterloo + YC queries to find GitHub profiles

## Architecture

```
hungry-ai-finder/
├── config.yaml              # All tunable parameters (no hardcoding)
├── pyproject.toml           # hatchling build
├── src/hungry_ai_finder/
│   ├── __init__.py
│   ├── models.py            # EngineerProfile, ScoredEngineer Pydantic models
│   ├── config.py            # config.yaml loader with Pydantic validation
│   ├── db.py                # SQLite via sqlite-utils (profiles + candidates tables)
│   ├── cli.py               # Typer CLI: ingest / score / export / status
│   └── ingest/
│       ├── __init__.py
│       ├── github.py        # GitHub GraphQL + REST ingester
│       └── web_search.py   # Brave Search ingester
└── hungry_ai_finder.db      # SQLite database (auto-created)
```

## Setup

```bash
cd ~/projects/hungry-ai-finder
pip install -e ".[dev]" --break-system-packages
```

**Required env vars:**
- `GITHUB_TOKEN` — GitHub Fine-Grained PAT (or run `gh auth token`)
- `BRAVE_SEARCH_API_KEY` — Brave Search API key (for web search ingest)

## CLI Commands

```bash
# Ingest from all sources (GitHub GraphQL + Brave Search)
hungry-ai-finder ingest --source all

# Ingest from GitHub only
hungry-ai-finder ingest --source github

# Ingest from Brave web search only
hungry-ai-finder ingest --source web

# Score all candidates in the DB
hungry-ai-finder score

# Export top 100 candidates to CSV
hungry-ai-finder export --top-n 100

# Export with minimum score filter
hungry-ai-finder export --top-n 50 --min-score 40

# Show DB status
hungry-ai-finder status

# Dry run (no data persisted)
hungry-ai-finder ingest --source all --dry-run
```

## CSV Export Format

| Column | Description |
|--------|-------------|
| `name` | Full name from GitHub |
| `handle` | GitHub login |
| `github_url` | `https://github.com/{handle}` |
| `email` | Public email from GitHub REST |
| `location` | Location field |
| `bio_excerpt` | First 300 chars of bio |
| `total_score` | Overall score (0-100) |
| `waterloo_score` | Waterloo/CS grad signals (0-25) |
| `startup_score` | YC reject + ex-founder signals (0-25) |
| `ai_native_score` | AI stack diversity (0-25) |
| `hunger_score` | Availability + recency (0-25) |
| `top_signals` | Pipe-separated top signal labels |
| `last_active_days_ago` | Days since last GitHub event |

## Signal Breakdown (Stored as JSON in DB)

The `signal_breakdown` column stores why each score was computed:

```json
{
  "waterloo_keyword": 1,
  "degree_match": 2,
  "yc_mentions": 2,
  "ex_founder": 1,
  "ai_libraries": 4,
  "ai_topics": 3,
  "availability_keywords": 2,
  "no_company": 1,
  "low_followers": 45
}
```

## Configuration (config.yaml)

All parameters are tunable via `config.yaml`:

```yaml
scoring:
  weights:
    waterloo_score: 25
    startup_struggle_score: 25
    ai_native_score: 25
    hunger_score: 25

github:
  page_size: 25
  max_profiles_per_run: 200

web:
  queries:
    - 'site:github.com "University of Waterloo" "open to work"'
    - 'site:github.com "UWaterloo" "looking for"'
    # ... add your own
  max_results_per_query: 30

ai_stack:
  libraries:
    - "langchain"
    - "llama_index"
    # ...
  topics:
    - "llm"
    - "rag"
    # ...

waterloo:
  keywords:
    - "University of Waterloo"
    - "UWaterloo"
  graduation_patterns:
    - "'26"
    - "'27"
  degree_keywords:
    - "cs"
    - "computer science"
```

## Design Notes

- **No hardcoding** — every threshold, query, and weight is in `config.yaml`
- **Rate-limit aware** — GitHub client backs off on 403/429
- **Incremental** — `upsert_profile` + `upsert_candidate` are idempotent
- **GraphQL for richness, REST for emails** — GraphQL gives full bio/topics; REST gives public email
- **Web search first, then enrich** — web search finds handles; GraphQL enriches with full profiles