# Vantage Knowledge Base — Ingest Project

## What this is

This is an automated media ingestion pipeline for the Vantage OS trading intelligence system. It pulls transcripts from macro podcasts, YouTube channels, and conference videos, extracts structured metadata and key claims, identifies structural market forces, and uploads everything to the Vantage Supabase database with semantic embeddings.

## How to run the ingest

When asked to run ingest (or when invoked non-interactively), read and follow **SKILL.md** in this directory exactly. That file contains the full step-by-step protocol.

The short version:
1. Read `knowledge-base/config/sources.yaml` for configured sources
2. Check `knowledge-base/index/processed.json` for already-processed IDs
3. Discover new content, download transcripts via yt-dlp or RSS
4. Extract metadata, key claims, and force candidates
5. Deduplicate and promote validated forces
6. Upload new content to Supabase (see below)
7. Print the run report

## Key paths

```
knowledge-base/
  config/sources.yaml          ← source configuration
  transcripts/raw/             ← cleaned .md transcripts
  transcripts/metadata/        ← structured JSON metadata per transcript
  forces/candidates/           ← raw force candidates per source
  forces/validated/            ← deduplicated validated forces
  index/processed.json         ← IDs already ingested (never re-ingest)
  index/forces_index.json      ← master force registry
  logs/ingestion_errors.log    ← failure log
```

## Supabase upload

After ingestion, upload new transcripts, key claims, and forces to the Vantage Supabase project using the Python script at `scripts/upload_to_supabase.py`. Credentials are loaded from environment variables — never hardcoded.

Required env vars:
- `SUPABASE_URL` — `https://zwoxtklejvtijjqfteiy.supabase.co`
- `SUPABASE_ANON_KEY` — current anon key from Supabase dashboard

After uploading, generate sentence-transformer embeddings (model: `all-MiniLM-L6-v2`, 384 dims) for any new rows via the `upsert_transcript_embedding`, `upsert_claim_embedding_by_id`, and `upsert_force_embedding` RPC functions.

## Important rules

- **Never re-ingest** an ID already in `processed.json`
- **Never invent transcript content** — if extraction fails, log it and move on
- **Never commit secrets** — keys go in environment variables only
- **Force names must be ownable and specific** — no generic trend language
- **Anchoring statistics must come from the transcript** — not prior knowledge

## Permissions needed

This project requires:
- Network access (yt-dlp downloads, RSS fetching, Supabase REST API)
- File read/write in this directory
- Python execution (sentence-transformers, yt-dlp, requests)
