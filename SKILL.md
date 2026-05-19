---
name: ingest
description: "Pull transcripts and media from configured podcast RSS feeds, YouTube channels, conference videos, and interview pages into a structured local knowledge base. Use this skill whenever the user says /ingest, wants to pull new podcast episodes or YouTube transcripts, wants to update the knowledge base with new media content, mentions 'ingesting' sources, or asks to fetch transcripts from Tangen, Lagarde, WEF, Milken, ECB, or any other configured source. Always use this skill for knowledge base ingestion tasks."
---

# /ingest — Media Transcript Ingestion Skill

Pull new transcripts from configured media sources, extract structured metadata, identify structural force candidates, and write everything to the local knowledge base.

---

## Prerequisites

- **Web search** enabled — for fetching RSS feeds, episode pages, and YouTube transcripts
- **Code execution & file creation** enabled — for reading/writing knowledge base files
- **Working folder** set to the project root (the folder containing `knowledge-base/`)

## Invocation modes

The skill supports optional arguments to narrow scope. Parse them from the user's message:

| Invocation | Behaviour |
|---|---|
| `/ingest` | Check all sources matching `priority_filter`; up to `max_items_per_run` per source; global cap of `max_sources_per_run` sources per run |
| `/ingest --source odd-lots-bloomberg` | Only process items from that source ID |
| `/ingest --source odd-lots-bloomberg ft-youtube` | Only those sources |
| `/ingest --all` | Ignore `priority_filter` — check every source |
| `/ingest --dry-run` | Discovery only — report what's new, write nothing |

If no argument is given, apply the `priority_filter` and `max_sources_per_run` from settings.

---

## Step 0: Initialise

### 0a. Check for sources config

Look for `knowledge-base/config/sources.yaml` in the working folder.

**If found**: read it and proceed to Step 1.

**If not found**: create the directory structure and write the default config:

```
knowledge-base/
  config/
    sources.yaml      ← create from template below
  transcripts/
    raw/
    metadata/
  forces/
    candidates/
    validated/
  index/
    processed.json    ← create as empty { "ingested": [] }
    forces_index.json ← create as { "last_updated": null, "total_forces": 0, "forces": [] }
  digests/
  logs/
```

Default `sources.yaml` template (write this if no config exists):

```yaml
sources:

  - id: in-good-company-nbim
    type: podcast_rss
    url: https://podcasts.apple.com/us/podcast/in-good-company-with-nicolai-tangen/id1603521882
    name: "In Good Company with Nicolai Tangen"
    speakers: [Nicolai Tangen]
    topics: [macro, investing, leadership, geopolitics]
    last_checked: null

  - id: ecb-youtube
    type: youtube_channel
    url: https://www.youtube.com/@EuropeanCentralBank
    name: "European Central Bank"
    speakers: [Christine Lagarde]
    topics: [monetary policy, inflation, ECB, eurozone]
    last_checked: null

  - id: wef-davos
    type: youtube_playlist
    url: https://www.youtube.com/@wef/playlists
    name: "World Economic Forum"
    speakers: []
    topics: [geopolitics, macro, energy transition, AI, trade]
    last_checked: null

settings:
  max_items_per_run: 5
  force_extraction_enabled: true
  output_dir: knowledge-base/
```

Tell the user what was created and confirm they want to proceed (or ask them to edit `sources.yaml` first to add their own sources).

### 0b. Load the processed index

Read `knowledge-base/index/processed.json` to get the list of already-ingested IDs. Keep this in memory — you will check every new item against it before processing.

### 0c. Determine source scope

Apply in this order:
1. **If `--source` argument given**: only process those source IDs. Ignore `priority_filter` and `max_sources_per_run`.
2. **If `--all` argument given**: process all sources, ignore `priority_filter`, respect `max_sources_per_run`.
3. **Otherwise**: filter to sources matching `priority_filter` (e.g. `high`), then select the first `max_sources_per_run` sources ordered by `last_checked` ascending (least recently checked first). Sources with `last_checked: null` come first.

This ensures each run rotates through the source list rather than always hitting the same sources.

---

## Step 1: Discover New Content

For each source in `sources.yaml`, find new items not yet in `processed.json`.

### For `podcast_rss` sources

1. Fetch the Apple Podcasts page or the podcast's own RSS feed URL
2. Extract the list of recent episodes: title, publish date, episode URL, duration
3. For each episode, generate a candidate ID: `{source-id}-{YYYY-MM-DD}` (use publish date; if multiple episodes on the same day append `-2`, `-3`)
4. Filter to items whose ID is **not** in `processed.json`
5. Take the **most recent N** (up to `max_items_per_run` from settings, default 5)

### For `youtube_channel` sources

1. Search the web for: `site:youtube.com "{channel name}" transcript` OR fetch the channel's videos page
2. Extract recent video titles, dates, and video IDs
3. Generate candidate IDs: `{source-id}-{YYYY-MM-DD}`
4. Filter against `processed.json`, take up to N most recent unprocessed

### For `youtube_playlist` sources

Same as `youtube_channel` but scoped to the playlist URL.

### For `webpage` sources

1. Fetch the URL
2. Look for article links, interview links, or paginated content
3. Extract titles and dates, generate IDs, filter against processed index

**After discovery**: report to the user:
```
📡 Discovery complete
  Sources in config:    N total (N high-priority)
  Sources checked:      N (capped at max_sources_per_run; oldest-checked first)
  Sources skipped:      N (will be picked up in future runs)
  New items found:      N across N sources
  Items to process:     N (capped at max_items_per_run per source)
Proceeding with ingestion...
```

---

## Step 2: Extract Transcripts

For each new item, attempt transcript extraction in priority order.

### YouTube videos

> **⚠️ Sandbox note**: `mcp__workspace__web_fetch` saves large responses to a macOS host path (`/var/folders/…`) that is completely inaccessible from the bash sandbox (a separate Linux container). Never attempt to open web_fetch output files from bash — they will always raise `FileNotFoundError`. Use `yt-dlp` as the primary YouTube method; it writes to the bash-accessible workspace path directly.

**Method A — yt-dlp auto-captions** (primary — use for all YouTube sources):

```bash
# Install once per session if needed
pip install yt-dlp --break-system-packages -q

# Download caption track (no video)
yt-dlp --write-auto-sub --write-sub --sub-lang en --skip-download \
  -o "/path/to/output/{id}" "https://www.youtube.com/watch?v={VIDEO_ID}"
```

- Output file will be `{id}.en.vtt`
- Parse the VTT: strip WEBVTT header, NOTE blocks, timestamp lines, sequence numbers, inline HTML tags; deduplicate adjacent identical lines; join with spaces; replace `&gt;&gt;` → `>>`, `&amp;` → `&`, `&#39;` → `'`
- Speaker labels: if `>>` markers appear, split on `>>`, alternate between the two known speakers from `sources.yaml`, label as `[Speaker Name]:`. Set `speaker_labels: inferred` in metadata.
- **Rate limiting (HTTP 429)**: add a 15-second sleep between consecutive yt-dlp downloads. If a 429 error occurs, wait 30 seconds and retry once. If it fails again, log as FAILED and move to the next item — do not halt the run.

**Method B — Third-party transcript** (fallback if yt-dlp produces no output):
- Search: `"{video title}" transcript site:podscribe.ai OR site:otter.ai OR site:rev.com`
- Fetch the first credible result and extract the transcript body

**Method C — Description + chapters** (last resort):
- Fetch the YouTube page
- Extract: video description, chapter markers, auto-generated summary if present
- Note in metadata: `transcript_quality: partial`

### Podcast episodes

**Method A — Transcript link** (try first):
- Fetch the episode page
- Look for a "Transcript" link or tab
- If found, fetch and extract plain text

**Method B — Podscribe / third-party**:
- Search: `"{podcast name}" "{episode title}" transcript site:podscribe.ai OR site:podscripts.co OR site:otter.ai OR site:rev.com`
- Fetch the most credible result
- If the podcast has a YouTube channel equivalent (check `sources.yaml` for a matching `youtube_channel` source), use yt-dlp Method A on the YouTube version — this is often more reliable than audio-only transcript services

**Method C — Episode description**:
- Use episode description and show notes
- Note: `transcript_quality: partial`

### Webpage / interview sources

- Fetch the page URL directly
- Extract the article body (main content, strip nav/ads/footers)
- Identify speaker labels if present (e.g. **Q:**, **A:**, names in bold)

**BIS and central bank speeches** (special handling):
- BIS speech URLs follow the pattern `https://www.bis.org/review/{filename}.htm` or `.pdf`
- **Always try `.htm` first** — construct the `.htm` URL even if the index links to `.pdf`
- If only `.pdf` is available, extract with `pdfplumber`:
  ```python
  import pdfplumber
  with pdfplumber.open(pdf_path) as pdf:
      text = '\n'.join(page.extract_text() or '' for page in pdf.pages)
  ```
- Install if needed: `pip install pdfplumber --break-system-packages -q`
- ECB speech HTML pages can be very large (40,000+ tokens as single-line blobs from web_fetch). If the HTML response is over 20,000 characters, extract only the `<article>` or `<main>` body using Python's `html.parser` rather than reading the raw file from bash.

**If transcript extraction completely fails** for an item:
- Log to `knowledge-base/logs/ingestion_errors.log`: `{timestamp} | FAILED | {id} | {reason}`
- Set `transcript_available: false` in metadata
- Skip to the next item — do not halt the run

---

## Step 3: Clean & Segment

For each successfully extracted transcript:

### Cleaning
- Remove timestamp markers (e.g. `[00:14:32]`, `-->`)
- Remove filler noise (`[Music]`, `[Applause]`, `[inaudible]`)
- Collapse excessive whitespace
- Preserve paragraph breaks between speaker turns

### Speaker labelling
- If speaker labels exist in the source (e.g. **Tangen:**, **Q:**, **A:**), normalise them to `[FirstName LastName]:` format using the `speakers` list from `sources.yaml`
- If no labels exist but the source has two known speakers, do not guess — label turns as `[Speaker 1]:` and `[Speaker 2]:` and note `speaker_labels: inferred` in metadata
- If only one speaker is known (monologue/presentation), label all turns with that speaker

### Segmentation
- Split into logical segments of ~400–600 words, always breaking at speaker-turn boundaries, never mid-sentence
- Each segment retains its speaker label at the start

---

## Step 4: Extract Metadata

For each cleaned transcript, extract and write the metadata JSON:

```json
{
  "id": "tangen-lagarde-2026-04-28",
  "source_id": "in-good-company-nbim",
  "title": "Christine Lagarde: The ECB, AI, and the next crisis",
  "url": "https://podcasts.apple.com/...",
  "published_date": "2026-04-28",
  "speakers": ["Nicolai Tangen", "Christine Lagarde"],
  "duration_minutes": 58,
  "topics": ["monetary policy", "AI", "macro"],
  "transcript_quality": "full | partial | description_only",
  "speaker_labels": "explicit | inferred | single_speaker",
  "summary": "Two to three sentence factual summary of what was discussed. No interpretation — save that for the Synthesis Agent.",
  "key_claims": [
    {
      "speaker": "Christine Lagarde",
      "claim": "Close paraphrase of a significant, specific, forward-looking or data-anchored statement",
      "timestamp_approx": "00:11:20",
      "topic_tag": "inflation"
    }
  ],
  "forces_candidate": true,
  "ingested_at": "2026-04-28T09:00:00Z",
  "transcript_file": "knowledge-base/transcripts/raw/tangen-lagarde-2026-04-28.md"
}
```

**Rules for key_claims:**
- Include 2–5 claims per transcript
- Each claim must be attributable to a **named speaker** — never an unnamed voice
- Claims must be specific: data points, named mechanisms, directional forecasts, named actors
- Do NOT include generic statements ("markets are uncertain", "AI is important")
- Do NOT quote verbatim — close paraphrase only

**Rules for summary:**
- 2–3 sentences maximum
- Factual only — what topics were discussed and what positions were taken
- No interpretation, no editorial language

**Set `forces_candidate: true`** if the transcript contains at least one of:
- A named structural shift in markets, policy, or industry
- A specific quantified claim about an economic or geopolitical trend
- A named mechanism causing value migration across an industry

---

## Step 5: Write Files

For each processed item, write:

### 1. Raw transcript

File: `knowledge-base/transcripts/raw/{id}.md`

```markdown
---
id: {id}
title: {title}
source_id: {source_id}
url: {url}
published_date: {date}
speakers: [{speaker list}]
duration_minutes: {N}
transcript_quality: {quality}
---

[Speaker Name]: First turn of the transcript...

[Speaker Name]: Second turn...

...
```

### 2. Metadata JSON

File: `knowledge-base/transcripts/metadata/{id}.json`

Write the full metadata object from Step 4.

### 3. Update the processed index

Read `knowledge-base/index/processed.json`, append the new ID to the `ingested` array, write back.

**IMPORTANT**: Check the ID is not already in the array before appending — never duplicate.

---

## Step 6: Force Extraction Pass

Run this step only for items where `forces_candidate: true`.

For each qualifying transcript, identify 1–3 structural forces visible in the content:

A **structural force** must have ALL of:
- An ownable, specific name (not generic trend language)
- An anchoring statistic or named event — not vibes
- A "why now" explanation — why is this activating in this period, not earlier
- At least one named actor (institution, company, policymaker)
- A visible impact on a value chain

**Example of a bad force name**: "Deglobalisation"
**Example of a good force name**: "Sovereign capital repatriation from US dollar reserve assets"

Write candidate forces to: `knowledge-base/forces/candidates/{id}_forces.json`

**Force slug generation**: use kebab-case, lowercase, strip non-alphanumeric characters (keep hyphens), truncate to **80 characters** (not 60), strip trailing hyphens. Example Python:
```python
import re
def make_slug(name):
    slug = name.lower()
    slug = re.sub(r"[^a-z0-9\s\-]", "", slug)
    slug = re.sub(r"\s+", "-", slug.strip())
    slug = re.sub(r"-+", "-", slug)[:80].strip("-")
    return slug
```

```json
{
  "source_transcript_id": "{id}",
  "extracted_at": "{ISO timestamp}",
  "candidates": [
    {
      "force_name": "Specific ownable name",
      "anchoring_statistic": "Specific quantified claim — must come from the transcript",
      "why_now": "Explanation of current activation",
      "mechanisms": ["Mechanism 1", "Mechanism 2"],
      "visible_actors": ["Named actor 1", "Named actor 2"],
      "value_chain_impact": "Which part of which value chain and how",
      "source_speaker": "Speaker name",
      "source_claim": "The key claim from the transcript that supports this force",
      "confidence": "high | medium | low"
    }
  ]
}
```

**If the transcript doesn't contain strong force signals**: write an empty `candidates: []` array and note `"reason": "No anchored structural forces identified — descriptive/biographical content"`.

---

## Step 7: Force Deduplication & Promotion

Check `knowledge-base/forces/validated/` for existing validated forces.

For each candidate force:

**If a similar force already exists in validated/**:
- Read the existing validated force file
- Merge: add the new source reference to `source_references`, update `last_updated`, strengthen the anchoring statistic if the new one is more specific
- Write back the updated validated force file

**If the force is genuinely new** (no similar force in validated/):
- Write a new file: `knowledge-base/forces/validated/{force-slug}.json`
- Use kebab-case slug derived from the force name (e.g. `sovereign-usd-diversification`)

Validated force schema:

```json
{
  "force_id": "sovereign-usd-diversification",
  "force_name": "Sovereign capital repatriation from US dollar reserve assets",
  "anchoring_statistic": "Specific quantified claim with source",
  "why_now": "Why this force is activating now",
  "mechanisms": ["Mechanism 1", "Mechanism 2"],
  "visible_actors": ["Actor 1", "Actor 2"],
  "value_chain_impact": "Impact description",
  "source_references": [
    {
      "transcript_id": "tangen-lagarde-2026-04-28",
      "speaker": "Christine Lagarde",
      "claim": "Paraphrased supporting claim"
    }
  ],
  "last_updated": "2026-04-28",
  "confidence": "high | medium | low"
}
```

Update `knowledge-base/index/forces_index.json` with any new or updated force entries.

---

## Step 8: M&A Event Extraction

Run this step for **all** sources — both `ma_news_*` sources (primary) and regular transcripts where M&A deals are discussed (secondary).

### For `ma_news_rss` and `ma_news_webpage` sources

These sources exist solely to feed M&A deal data. For each item:
1. Fetch the article/page
2. Extract all distinct M&A events mentioned — a single article may reference multiple deals
3. Write extracted events to `knowledge-base/ma_events/raw/{source-id}-{YYYY-MM-DD}.json`

### For regular transcript sources

After completing Steps 3–7 for a transcript, scan it for mentions of specific announced, pending, or closed deals. Only extract if:
- A named acquirer AND named target are clearly stated
- A deal status is indicated (rumored / announced / pending / closed)
- Do NOT extract vague references ("M&A activity is picking up") — only named deals

### M&A slug generation

```python
import re
from datetime import datetime

def make_ma_slug(acquirer, target, date_str):
    def slugify(s):
        s = s.lower()
        s = re.sub(r"[^a-z0-9\s]", "", s)
        s = re.sub(r"\s+", "-", s.strip())
        return s[:30].strip("-")
    month = date_str[:7] if date_str else datetime.utcnow().strftime("%Y-%m")
    return f"{slugify(acquirer)}-acquires-{slugify(target)}-{month}"
```

### Extracted event schema

```json
{
  "event_slug": "blackrock-acquires-hps-investment-partners-2024-10",
  "event_type": "acquisition",
  "status": "closed",
  "acquirer": "BlackRock",
  "acquirer_sector": "Asset Management",
  "target": "HPS Investment Partners",
  "target_sector": "Private Credit",
  "deal_value_usd_mn": 12000,
  "deal_value_note": "$12bn all-stock",
  "deal_premium_pct": null,
  "sector": "Financial Services",
  "sub_sector": "Private Credit / Alternative Asset Management",
  "geography": ["US", "Global"],
  "rumor_date": null,
  "announced_date": "2024-10-01",
  "expected_close_date": null,
  "closed_date": "2025-01-15",
  "collapsed_date": null,
  "strategic_rationale": "BlackRock expands private credit AUM to $220bn to compete with Apollo and Ares in the insurance-asset manager convergence wave",
  "key_conditions": [],
  "notable_angles": "Largest private credit M&A transaction to date; accelerates the insurance float monetisation force",
  "sources": [
    {"url": "https://...", "title": "BlackRock to buy HPS", "date": "2024-10-01", "outlet": "Reuters"}
  ],
  "source_transcript_ids": [],
  "related_forces": [
    {
      "force_id": "insurance-float-as-structural-cost-of-capital-moat-in-rising",
      "relationship": "evidences",
      "rationale": "Deal confirms that insurers and alt managers are converging around private credit yield capture",
      "confidence": "high"
    }
  ]
}
```

**Rules for M&A extraction:**
- `event_slug` must be unique — check `knowledge-base/index/ma_events_index.json` before writing
- `deal_value_usd_mn` must come from the source — do not estimate
- `related_forces` — check `knowledge-base/forces/validated/` and link 0–3 forces; only link if the connection is specific and defensible
- If status is `rumored`, set `announced_date: null` and note the rumor date only
- If a deal is mentioned across multiple sources, extend the existing event's `sources` array rather than creating a duplicate

### M&A deduplication

Before writing a new event, check `knowledge-base/index/ma_events_index.json` for an existing event with the same acquirer + target (case-insensitive). If found:
- Update the existing file: add new source to `sources[]`, update `status` if it has progressed, update `closed_date` or `collapsed_date` if newly known
- Do NOT create a second file for the same deal

Write validated events to: `knowledge-base/ma_events/{event-slug}.json`
Update `knowledge-base/index/ma_events_index.json` with any new or updated entries.

---

## Step 9: Run Report

Print a clear summary to the user:

```
✅ Ingestion complete — {date} {time}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Sources checked:        N
New items discovered:   N
Transcripts written:    N
  Full transcripts:     N
  Partial transcripts:  N
  Failed (skipped):     N

Force candidates found: N
  New forces validated: N
  Existing forces updated: N

M&A events extracted:   N
  New events:           N
  Updated events:       N

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
New transcripts this run:
  • {title} ({date}) — {source name}
  • ...

New validated forces:
  • {force name}
  • ...

M&A events this run:
  • {Acquirer} → {Target} ({status}, {sector}) — ${value}bn
  • ...

Top key claims:
  • [{Speaker}]: {claim summary}
  • ...

Errors logged: N
  See: knowledge-base/logs/ingestion_errors.log
```

If there are errors, list them briefly — source name and reason.

---

## Step 10: Supabase Sync

Run this step if `settings.supabase_sync: true` in `sources.yaml` (default: true).

Check whether `scripts/sync_supabase.py` exists in the project root:

```bash
python3 scripts/sync_supabase.py
```

The script reads `.env` for credentials. If `SUPABASE_SERVICE_ROLE_KEY` is not set, it will exit with an error message — log this as a warning and continue. Do not halt the run.

What the script does (automatically, no further action needed):
- Inserts any new transcripts + key claims not yet in Supabase
- Inserts any new forces + versions not yet in Supabase
- Inserts any new M&A events and links them to forces
- Generates and uploads embeddings for all new rows

If the script succeeds, append to the run report:
```
Supabase sync: ✓ (N transcripts, N forces, N M&A events uploaded)
```

If it fails, append:
```
Supabase sync: ⚠ failed — check knowledge-base/logs/runner.log
```

---

## Error Handling Rules

- **Never halt the full run** for a single source failure
- Log all failures to `knowledge-base/logs/ingestion_errors.log` with: `{ISO timestamp} | FAILED | {source_id} | {item_id_if_known} | {reason}`
- If a source has produced 3+ consecutive failures (check the log), add `status: failing` to that source's entry in `sources.yaml`
- If transcript extraction produces no usable text (under 100 words), treat as failed and log it
- If `processed.json` or `forces_index.json` are missing or malformed, recreate them from scratch rather than erroring out

---

## Content Discipline Rules

These rules are non-negotiable and apply throughout the skill:

1. **Never invent transcript content.** If extraction fails, `transcript_available: false`. Move on.
2. **Summaries are factual, not interpretive.** Save interpretation for the Synthesis Agent.
3. **Key claims must have a named speaker.** No anonymous attributions.
4. **Force names must be ownable and specific.** Reject generic trend language.
5. **Anchoring statistics must come from the transcript.** Do not substitute your own knowledge.
6. **Deduplication is strict.** Check `processed.json` before every write. Never create duplicate IDs.
7. **Respect copyright.** Close paraphrase only in key_claims — never verbatim quotation of 15+ words.
