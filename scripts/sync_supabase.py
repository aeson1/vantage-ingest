#!/usr/bin/env python3
"""
Vantage Supabase Sync
─────────────────────────────────────────────────────────────────
Reads the local knowledge base and syncs any new content to the
Vantage Supabase project. Idempotent — safe to run multiple times.

What it syncs:
  • transcripts  → transcripts table + key_claims table
  • forces       → forces + force_versions + force_overlay tables
  • embeddings   → vector columns on all three tables (384-dim)

Usage:
  python3 sync_supabase.py                  # full sync
  python3 sync_supabase.py --report-only    # print what would sync, no writes
  python3 sync_supabase.py --embeddings-only # re-run embeddings only

Requires env vars (load from ../.env):
  SUPABASE_URL              https://zwoxtklejvtijjqfteiy.supabase.co
  SUPABASE_SERVICE_ROLE_KEY <service role key from Supabase dashboard>
"""

import os
import sys
import json
import argparse
import datetime
import datetime as dt
from pathlib import Path

# ── Load .env ────────────────────────────────────────────────────
SCRIPT_DIR = Path(__file__).parent
PROJECT_DIR = SCRIPT_DIR.parent
ENV_FILE = PROJECT_DIR / ".env"

if ENV_FILE.exists():
    for line in ENV_FILE.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            os.environ.setdefault(k.strip(), v.strip())

SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://zwoxtklejvtijjqfteiy.supabase.co")
SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")

if not SERVICE_ROLE_KEY:
    print("ERROR: SUPABASE_SERVICE_ROLE_KEY not set.")
    print("  Get it from: Supabase Dashboard → Project Settings → API → service_role key")
    print("  Add to: .env as SUPABASE_SERVICE_ROLE_KEY=eyJ...")
    sys.exit(1)

# ── Imports (installed by setup_mac_mini.sh) ─────────────────────
try:
    import requests
except ImportError:
    print("ERROR: requests not installed. Run: pip3 install requests --break-system-packages")
    sys.exit(1)

try:
    from sentence_transformers import SentenceTransformer
    EMBEDDINGS_AVAILABLE = True
except ImportError:
    print("WARNING: sentence-transformers not installed — embeddings will be skipped.")
    EMBEDDINGS_AVAILABLE = False

# ── HTTP helpers ──────────────────────────────────────────────────
HEADERS = {
    "apikey": SERVICE_ROLE_KEY,
    "Authorization": f"Bearer {SERVICE_ROLE_KEY}",
    "Content-Type": "application/json",
    "Prefer": "return=minimal",
}

def rest(method, path, **kwargs):
    url = f"{SUPABASE_URL}/rest/v1/{path}"
    r = requests.request(method, url, headers=HEADERS, timeout=30, **kwargs)
    if r.status_code not in (200, 201, 204):
        raise RuntimeError(f"Supabase {method} {path} → {r.status_code}: {r.text[:300]}")
    return r.json() if r.text else None

def rpc(fn, payload):
    r = requests.post(
        f"{SUPABASE_URL}/rest/v1/rpc/{fn}",
        headers=HEADERS,
        json=payload,
        timeout=30,
    )
    if r.status_code not in (200, 204):
        raise RuntimeError(f"RPC {fn} → {r.status_code}: {r.text[:300]}")

# ── Fetch existing IDs from Supabase ─────────────────────────────
def get_existing_transcript_ids():
    rows = rest("GET", "transcripts?select=id")
    return {r["id"] for r in (rows or [])}

def get_existing_force_ids():
    rows = rest("GET", "forces?select=force_id")
    return {r["force_id"] for r in (rows or [])}

def get_null_embedding_claim_ids():
    rows = rest("GET", "key_claims?select=id&embedding=is.null")
    return [r["id"] for r in (rows or [])]

def get_null_embedding_transcript_ids():
    rows = rest("GET", "transcripts?select=id&embedding=is.null")
    return [r["id"] for r in (rows or [])]

def get_null_embedding_force_ids():
    rows = rest("GET", "forces?select=force_id&embedding=is.null")
    return [r["force_id"] for r in (rows or [])]

# ── Transcript sync ───────────────────────────────────────────────
def sync_transcripts(existing_ids, report_only=False):
    metadata_dir = PROJECT_DIR / "knowledge-base" / "transcripts" / "metadata"
    raw_dir = PROJECT_DIR / "knowledge-base" / "transcripts" / "raw"

    new_count = 0
    claim_count = 0

    for meta_file in sorted(metadata_dir.glob("*.json")):
        meta = json.loads(meta_file.read_text())
        tid = meta["id"]

        if tid in existing_ids:
            continue

        transcript_text = ""
        raw_md = raw_dir / f"{tid}.md"
        if raw_md.exists():
            transcript_text = raw_md.read_text()

        if report_only:
            print(f"  [NEW transcript] {tid}")
            new_count += 1
            continue

        # Insert transcript (current_version = NULL satisfies deferred FK)
        row = {
            "id": tid,
            "source_id": meta.get("source_id", ""),
            "title": meta.get("title", ""),
            "url": meta.get("url", ""),
            "published_date": meta.get("published_date"),
            "speakers": meta.get("speakers", []),
            "duration_minutes": meta.get("duration_minutes"),
            "topics": meta.get("topics", []),
            "transcript_quality": meta.get("transcript_quality", "full"),
            "speaker_labels": meta.get("speaker_labels", "inferred"),
            "summary": meta.get("summary", ""),
            "transcript_text": transcript_text,
            "ingested_at": meta.get("ingested_at", datetime.datetime.utcnow().isoformat() + "Z"),
        }
        rest("POST", "transcripts", json=row)
        new_count += 1

        # Insert key claims
        for claim in meta.get("key_claims", []):
            claim_row = {
                "transcript_id": tid,
                "speaker": claim.get("speaker", ""),
                "claim": claim.get("claim", ""),
                "timestamp_approx": claim.get("timestamp_approx"),
                "topic_tag": claim.get("topic_tag", ""),
            }
            try:
                rest("POST", "key_claims", json=claim_row)
                claim_count += 1
            except RuntimeError as e:
                print(f"    WARNING: claim insert failed for {tid}: {e}")

        print(f"  ✓ transcript: {tid} ({len(meta.get('key_claims', []))} claims)")

    return new_count, claim_count

# ── Force sync ────────────────────────────────────────────────────
def sync_forces(existing_ids, report_only=False):
    forces_dir = PROJECT_DIR / "knowledge-base" / "forces" / "validated"
    new_count = 0

    for force_file in sorted(forces_dir.glob("*.json")):
        force = json.loads(force_file.read_text())
        fid = force["force_id"]

        if fid in existing_ids:
            # Could check for version bump here — skipping for now
            continue

        if report_only:
            print(f"  [NEW force] {fid}")
            new_count += 1
            continue

        # Step 1: insert force with current_version = NULL
        # (forces_current_version_fk is INITIALLY DEFERRED — NULL satisfies it)
        force_row = {
            "force_id": fid,
            "force_name": force.get("force_name", ""),
            "anchoring_statistic": force.get("anchoring_statistic", ""),
            "why_now": force.get("why_now", ""),
            "mechanisms": force.get("mechanisms", []),
            "visible_actors": force.get("visible_actors", []),
            "value_chain_impact": force.get("value_chain_impact", ""),
            "confidence": force.get("confidence", "medium"),
            "last_updated": force.get("last_updated"),
            "current_version": None,
        }
        try:
            rest("POST", "forces", json=force_row)
        except RuntimeError as e:
            print(f"    WARNING: force insert failed for {fid}: {e}")
            continue

        # Step 2: insert force_version
        version_row = {
            "force_id": fid,
            "version_number": 1,
            "snapshot": force,
            "changed_by": "ingest-auto",
            "change_summary": "Initial ingestion",
        }
        version_id = None
        try:
            r = requests.post(
                f"{SUPABASE_URL}/rest/v1/force_versions",
                headers={**HEADERS, "Prefer": "return=representation"},
                json=version_row,
                timeout=30,
            )
            if r.status_code in (200, 201):
                version_id = r.json()[0]["id"] if r.json() else None
        except Exception as e:
            print(f"    WARNING: force_version insert failed for {fid}: {e}")

        # Step 3: update forces.current_version
        if version_id:
            try:
                rest("PATCH", f"forces?force_id=eq.{fid}", json={"current_version": version_id})
            except RuntimeError as e:
                print(f"    WARNING: could not set current_version for {fid}: {e}")

        # Step 4: insert force_overlay
        overlay_row = {
            "force_id": fid,
            "display_name": force.get("force_name", ""),
            "display_confidence": force.get("confidence", "medium"),
            "display_statistic": force.get("anchoring_statistic", ""),
            "display_why_now": force.get("why_now", ""),
            "is_pinned": False,
            "is_hidden": False,
        }
        try:
            rest("POST", "force_overlay", json=overlay_row)
        except RuntimeError as e:
            print(f"    WARNING: force_overlay insert failed for {fid}: {e}")

        # Step 5: insert source references
        for ref in force.get("source_references", []):
            ref_row = {
                "force_id": fid,
                "transcript_id": ref.get("transcript_id"),
                "speaker": ref.get("speaker", ""),
                "supporting_claim": ref.get("claim", ""),
            }
            try:
                rest("POST", "force_source_references", json=ref_row)
            except RuntimeError:
                pass  # non-critical

        new_count += 1
        print(f"  ✓ force: {fid}")

    return new_count

# ── M&A event sync ───────────────────────────────────────────────
def get_existing_ma_slugs():
    rows = rest("GET", "ma_events?select=event_slug")
    return {r["event_slug"] for r in (rows or [])}

def get_null_embedding_ma_ids():
    rows = rest("GET", "ma_events?select=id&embedding=is.null")
    return [r["id"] for r in (rows or [])]

def sync_ma_events(existing_slugs, report_only=False):
    ma_dir = PROJECT_DIR / "knowledge-base" / "ma_events"
    if not ma_dir.exists():
        print("  No ma_events directory yet — skipping.")
        return 0

    new_count = 0
    updated_count = 0

    for event_file in sorted(ma_dir.glob("*.json")):
        if event_file.name.startswith("_"):
            continue
        event = json.loads(event_file.read_text())
        slug = event.get("event_slug")
        if not slug:
            continue

        if slug in existing_slugs:
            # Could check for status updates here — skipping for now
            continue

        if report_only:
            print(f"  [NEW deal] {slug}")
            new_count += 1
            continue

        related_forces = event.pop("related_forces", [])

        row = {
            "event_slug":          slug,
            "event_type":          event.get("event_type", "acquisition"),
            "status":              event.get("status", "announced"),
            "acquirer":            event.get("acquirer"),
            "acquirer_sector":     event.get("acquirer_sector"),
            "target":              event.get("target"),
            "target_sector":       event.get("target_sector"),
            "deal_value_usd_mn":   event.get("deal_value_usd_mn"),
            "deal_value_note":     event.get("deal_value_note"),
            "deal_premium_pct":    event.get("deal_premium_pct"),
            "sector":              event.get("sector", "Financial Services"),
            "sub_sector":          event.get("sub_sector"),
            "geography":           event.get("geography", []),
            "rumor_date":          event.get("rumor_date"),
            "announced_date":      event.get("announced_date"),
            "expected_close_date": event.get("expected_close_date"),
            "closed_date":         event.get("closed_date"),
            "collapsed_date":      event.get("collapsed_date"),
            "last_updated":        event.get("last_updated", str(dt.date.today())),
            "strategic_rationale": event.get("strategic_rationale"),
            "key_conditions":      event.get("key_conditions", []),
            "notable_angles":      event.get("notable_angles"),
            "sources":             event.get("sources", []),
            "source_transcript_ids": event.get("source_transcript_ids", []),
        }

        try:
            r = requests.post(
                f"{SUPABASE_URL}/rest/v1/ma_events",
                headers={**HEADERS, "Prefer": "return=representation"},
                json=row,
                timeout=30,
            )
            if r.status_code not in (200, 201):
                raise RuntimeError(f"{r.status_code}: {r.text[:200]}")
            event_id = r.json()[0]["id"] if r.json() else None
        except RuntimeError as e:
            print(f"    WARNING: ma_event insert failed for {slug}: {e}")
            continue

        # Link to forces
        if event_id and related_forces:
            for link in related_forces:
                fid = link.get("force_id", "")
                if not fid:
                    continue
                link_row = {
                    "ma_event_id":  event_id,
                    "force_id":     fid,
                    "relationship": link.get("relationship", "evidences"),
                    "rationale":    link.get("rationale"),
                    "confidence":   link.get("confidence", "medium"),
                }
                try:
                    rest("POST", "ma_event_forces", json=link_row)
                except RuntimeError:
                    pass  # non-critical

        new_count += 1
        val = f"${row['deal_value_usd_mn']:,}mn" if row.get("deal_value_usd_mn") else "undisclosed"
        print(f"  ✓ deal: {row.get('acquirer','?')} → {row.get('target','?')} ({val})")

    return new_count, updated_count

# ── Embedding sync ────────────────────────────────────────────────
def sync_embeddings():
    if not EMBEDDINGS_AVAILABLE:
        print("  Skipping — sentence-transformers not available.")
        return

    print("  Loading all-MiniLM-L6-v2...")
    model = SentenceTransformer("all-MiniLM-L6-v2")

    # Transcripts with missing embeddings
    missing_transcript_ids = get_null_embedding_transcript_ids()
    if missing_transcript_ids:
        print(f"  Embedding {len(missing_transcript_ids)} transcript(s)...")
        for tid in missing_transcript_ids:
            raw_md = PROJECT_DIR / "knowledge-base" / "transcripts" / "raw" / f"{tid}.md"
            text = raw_md.read_text() if raw_md.exists() else tid
            emb = model.encode(text[:10000]).tolist()  # cap at 10k chars
            try:
                rpc("upsert_transcript_embedding", {"p_id": tid, "p_embedding": emb})
                print(f"    ✓ transcript embedding: {tid}")
            except RuntimeError as e:
                print(f"    WARNING: {e}")

    # Key claims with missing embeddings
    missing_claim_ids = get_null_embedding_claim_ids()
    if missing_claim_ids:
        print(f"  Embedding {len(missing_claim_ids)} key claim(s)...")
        # Fetch actual claim text by ID
        ids_str = ",".join(str(i) for i in missing_claim_ids)
        rows = rest("GET", f"key_claims?select=id,claim&id=in.({ids_str})")
        for row in (rows or []):
            emb = model.encode(row["claim"]).tolist()
            try:
                rpc("upsert_claim_embedding_by_id", {"p_id": row["id"], "p_embedding": emb})
            except RuntimeError as e:
                print(f"    WARNING: claim {row['id']}: {e}")
        print(f"    ✓ {len(rows or [])} claim embeddings done")

    # Forces with missing embeddings
    missing_force_ids = get_null_embedding_force_ids()
    if missing_force_ids:
        print(f"  Embedding {len(missing_force_ids)} force(s)...")
        for fid in missing_force_ids:
            force_file = PROJECT_DIR / "knowledge-base" / "forces" / "validated" / f"{fid}.json"
            if force_file.exists():
                force = json.loads(force_file.read_text())
                text = f"{force.get('force_name', '')}. {force.get('anchoring_statistic', '')}. {force.get('why_now', '')}"
            else:
                text = fid
            emb = model.encode(text).tolist()
            try:
                rpc("upsert_force_embedding", {"p_id": fid, "p_embedding": emb})
                print(f"    ✓ force embedding: {fid}")
            except RuntimeError as e:
                print(f"    WARNING: {e}")

    # M&A events with missing embeddings
    missing_ma_ids = get_null_embedding_ma_ids()
    if missing_ma_ids:
        print(f"  Embedding {len(missing_ma_ids)} M&A event(s)...")
        ids_str = ",".join(str(i) for i in missing_ma_ids)
        rows = rest("GET", f"ma_events?select=id,event_slug,acquirer,target,sector,strategic_rationale&id=in.({ids_str})")
        for row in (rows or []):
            text = " ".join(filter(None, [
                row.get("acquirer"), "acquires", row.get("target"),
                f"({row.get('sector', '')})",
                row.get("strategic_rationale", ""),
            ]))
            emb = model.encode(text).tolist()
            try:
                rpc("upsert_ma_event_embedding", {"p_id": row["id"], "p_embedding": emb})
                print(f"    ✓ M&A embedding: {row['event_slug']}")
            except RuntimeError as e:
                print(f"    WARNING: {e}")

# ── Main ──────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Sync knowledge base to Supabase")
    parser.add_argument("--report-only", action="store_true", help="Show what would sync, no writes")
    parser.add_argument("--embeddings-only", action="store_true", help="Only sync missing embeddings")
    args = parser.parse_args()

    print("")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print("  Vantage Supabase Sync")
    if args.report_only:
        print("  Mode: REPORT ONLY (no writes)")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")

    if args.embeddings_only:
        print("\n[Embeddings]")
        sync_embeddings()
        print("\nDone.")
        return

    # Transcripts
    print("\n[Transcripts]")
    existing_transcripts = get_existing_transcript_ids()
    print(f"  Already in DB: {len(existing_transcripts)}")
    new_t, new_c = sync_transcripts(existing_transcripts, report_only=args.report_only)
    if not args.report_only:
        print(f"  Inserted: {new_t} transcript(s), {new_c} claim(s)")

    # Forces
    print("\n[Forces]")
    existing_forces = get_existing_force_ids()
    print(f"  Already in DB: {len(existing_forces)}")
    new_f = sync_forces(existing_forces, report_only=args.report_only)
    if not args.report_only:
        print(f"  Inserted: {new_f} force(s)")

    # M&A events
    print("\n[M&A Events]")
    existing_ma = get_existing_ma_slugs()
    print(f"  Already in DB: {len(existing_ma)}")
    result = sync_ma_events(existing_ma, report_only=args.report_only)
    new_ma, updated_ma = result if isinstance(result, tuple) else (result, 0)
    if not args.report_only:
        print(f"  Inserted: {new_ma} deal(s), updated: {updated_ma}")

    # Embeddings
    if not args.report_only:
        print("\n[Embeddings]")
        sync_embeddings()

    print("\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    if args.report_only:
        print(f"  Would sync: {new_t} transcript(s), {new_f} force(s), {new_ma} M&A deal(s)")
    else:
        print(f"  Sync complete: {new_t} transcript(s), {new_f} force(s), {new_ma} M&A deal(s)")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print("")

if __name__ == "__main__":
    main()
