# Vantage Ingest

Automated media ingestion pipeline for the Vantage OS trading intelligence system. Pulls transcripts from macro podcasts, YouTube channels, central bank speeches, conference videos, and M&A news feeds — extracts structured metadata, key claims, structural forces, and deal records — and syncs everything to the Vantage Supabase database with semantic embeddings.

---

## How it works

```
sources.yaml
    ↓
Claude Code (SKILL.md)
    ↓
knowledge-base/ (local SSD)
    ├── transcripts/raw/        ← cleaned .md transcripts
    ├── transcripts/metadata/   ← structured JSON per transcript
    ├── forces/validated/       ← deduplicated structural forces
    ├── ma_events/              ← M&A deal records
    └── index/                  ← processed ID registry
    ↓
sync_supabase.py
    ↓
Supabase (Vantage DB)
    ├── transcripts + key_claims
    ├── forces + force_versions + force_overlay
    ├── ma_events + ma_event_forces
    └── embeddings (384-dim, all-MiniLM-L6-v2)
```

Each run: discovers new content → downloads transcripts → extracts metadata, key claims, forces, and M&A events → syncs to Supabase → generates embeddings. Idempotent — already-processed IDs are never re-ingested.

---

## Setup

### Mac Mini (scheduled runner)

```bash
git clone git@github.com:antonderlandsson/vantage-ingest.git
cd vantage-ingest
bash setup_mac_mini.sh
```

The setup script installs Homebrew, Node, Claude Code CLI, yt-dlp, and sentence-transformers, then registers the launchd schedule (daily at 07:00). After running it, add your credentials:

```bash
# Edit .env — this file is gitignored, never committed
nano .env
```

```env
SUPABASE_URL=https://zwoxtklejvtijjqfteiy.supabase.co
SUPABASE_ANON_KEY=eyJ...
SUPABASE_SERVICE_ROLE_KEY=eyJ...   # required for uploads; get from Supabase dashboard → Project Settings → API
```

Authenticate Claude Code:
```bash
claude auth login
```

Test the setup:
```bash
./run_ingest.sh --dry-run
```

### MacBook Air (manual runs via Cowork)

The folder is already mounted in Cowork. Run `/ingest` from any Cowork session with the folder selected. Make sure `.env` exists with the Supabase service role key if you want uploads to happen during manual runs.

To get the latest sources/skill changes from GitHub:
```bash
cd "/Users/antonerlandsson/Documents/ADE Advisory/Growth Strategy/ingest-skill"
git pull
```

---

## Running ingestion

### Manual (Cowork)

```
/ingest                                    # check high-priority sources, up to 8 sources × 3 items
/ingest --source odd-lots-bloomberg        # one specific source
/ingest --source bundesbank-speeches ecb-press-conferences   # multiple sources
/ingest --all                              # all sources, ignore priority filter
/ingest --dry-run                          # discovery only, no writes
```

### Scheduled (Mac Mini)

Runs automatically at 07:00 daily via launchd.

```bash
# Trigger manually
launchctl start com.ade.vantage.ingest

# Check status
launchctl list | grep vantage

# View live log
tail -f knowledge-base/logs/runner.log
```

### Run script directly

```bash
./run_ingest.sh             # full run
./run_ingest.sh --dry-run   # discovery only
```

The runner: pulls latest from GitHub → runs Claude Code ingest → syncs to Supabase.

---

## Source configuration

All sources are defined in `knowledge-base/config/sources.yaml`. This file **is** tracked in git — changes pushed from the MacBook Air are picked up by the Mac Mini at the start of its next run.

### Source types

| Type | Description |
|---|---|
| `podcast_rss` | Apple Podcasts RSS feed |
| `youtube_channel` | YouTube channel — yt-dlp extracts auto-captions |
| `youtube_playlist` | YouTube playlist (e.g. conference sessions) |
| `webpage` | Scraped article/speech page (e.g. BIS, Bundesbank) |
| `ma_news_rss` | M&A news feed — extracts deal records, not transcripts |
| `ma_news_webpage` | M&A news page — same extraction, scraped rather than RSS |

### Key settings

```yaml
settings:
  max_items_per_run: 3        # new items per source per run
  max_sources_per_run: 8      # sources checked per run (rotates oldest-checked first)
  priority_filter: high       # null = all sources
  market_filter: null         # "us" | "europe" | "uk" | "global" | null
  supabase_sync: true         # run sync after ingest
```

### Source coverage (45 sources)

| Market | Count | Examples |
|---|---|---|
| Europe | 12 | ECB, Bundesbank, Banque de France, FT, Chatham House, Invest Europe, EC Merger Decisions |
| Global | 15 | BIS, OMFIF, IMF, WEF, Capital Allocators, Tangen, Reuters |
| US | 15 | Fed, Goldman, Apollo, Bloomberg, Odd Lots, Milken, Berkshire, DealBook, SEC EDGAR |
| UK | 3 | Bank of England, Merryn/FT, LSE RNS |

### Adding a new source

Add an entry to `sources.yaml`, commit, and push. It will be picked up on the next run.

```yaml
- id: my-new-source
  type: youtube_channel
  url: https://www.youtube.com/@example
  name: "Example Channel"
  speakers: [Speaker Name]
  topics: [macro, markets]
  market: global
  priority: high
  last_checked: null
  notes: "Optional notes for Claude about what to focus on"
```

---

## Supabase schema

### Core tables

| Table | Purpose |
|---|---|
| `transcripts` | Full transcript text + metadata per episode |
| `key_claims` | 2–5 speaker-attributed claims per transcript |
| `forces` | Validated structural market forces |
| `force_versions` | Version history for each force |
| `force_overlay` | Display layer for Vantage OS UI |
| `force_source_references` | Which transcripts support each force |
| `ma_events` | M&A deal records (all stages, all sizes) |
| `ma_event_forces` | Links deals to forces (evidences / accelerates / contradicts) |
| `ma_watchlist` | User-defined monitoring criteria |

All tables have 384-dimensional embeddings via pgvector (`all-MiniLM-L6-v2`).

### Semantic search RPCs

```typescript
// Search across transcripts, claims, and forces
supabase.rpc('match_knowledge', {
  query_embedding: embedding,   // 384-dim vector
  match_threshold: 0.5,
  match_count: 10,
  search_scope: ['transcripts', 'key_claims', 'forces']
})

// Search M&A events
supabase.rpc('match_ma_events', {
  query_embedding: embedding,
  match_threshold: 0.4,
  match_count: 10,
  filter_sector: 'Private Credit',    // optional
  filter_min_value: 1000              // optional, $mn
})
```

### Using embeddings in Vantage OS

The query flow: embed the user's text → call the RPC → surface results. The embedding model must match — `all-MiniLM-L6-v2` (384 dims), available in Python via `sentence-transformers` or in JS via `@xenova/transformers`.

A Supabase Edge Function wrapping this is the cleanest integration — Vantage OS sends plain text, the function embeds and queries internally.

---

## Local knowledge base

The knowledge base lives on disk and in Supabase. It is **not** committed to git.

```
knowledge-base/
  config/
    sources.yaml              ← committed to git
  transcripts/
    raw/{id}.md               ← cleaned transcript text
    metadata/{id}.json        ← structured metadata + key_claims
  forces/
    candidates/{id}_forces.json    ← raw extraction per source
    validated/{slug}.json          ← deduplicated validated forces
  ma_events/
    {event-slug}.json              ← deal records
  index/
    processed.json            ← IDs already ingested (never re-ingest)
    forces_index.json         ← master force registry
    ma_events_index.json      ← master M&A deal registry
  logs/
    ingestion_errors.log      ← failed/skipped items
    runner.log                ← Mac Mini scheduler log
```

---

## Git workflow

The repo tracks **config and code only** — not the knowledge base content.

**What's in git:** `SKILL.md`, `CLAUDE.md`, `sources.yaml`, `run_ingest.sh`, `setup_mac_mini.sh`, `scripts/sync_supabase.py`, `com.ade.vantage.ingest.plist`

**What's not in git:** transcripts, forces, M&A events, indexes, logs, `.env`

### Typical workflow

```bash
# MacBook Air: add a new source or tweak the skill
nano knowledge-base/config/sources.yaml
git add -A && git commit -m "add bundesbank-speeches source"
git push

# Mac Mini picks it up automatically at 07:00 before running
```

---

## Troubleshooting

**Claude Code not found on Mac Mini**
```bash
npm install -g @anthropic-ai/claude-code
claude auth login
```

**Supabase sync failing**
Check that `SUPABASE_SERVICE_ROLE_KEY` is set in `.env`. The anon key alone is not sufficient for writes.

**yt-dlp rate limited (HTTP 429)**
SKILL.md handles this automatically — 30-second retry, then logs as FAILED and moves on. The item will be retried on the next run.

**Source always failing**
After 3+ consecutive failures, add `status: failing` to the source in `sources.yaml` to suppress it until fixed.

**Embeddings missing after sync**
Run the sync script directly in embeddings-only mode:
```bash
python3 scripts/sync_supabase.py --embeddings-only
```
