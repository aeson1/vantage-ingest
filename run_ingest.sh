#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────
# Vantage Ingest — Scheduled Runner
# Runs on Mac Mini via launchd (see com.ade.vantage.ingest.plist)
#
# Usage:
#   ./run_ingest.sh                  # normal run
#   ./run_ingest.sh --dry-run        # discovery only, no writes
#   DRY_RUN=1 ./run_ingest.sh        # same via env var
# ─────────────────────────────────────────────────────────────────

set -euo pipefail

# ── Config ────────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="$SCRIPT_DIR/knowledge-base/logs"
RUN_LOG="$LOG_DIR/runner.log"
LOCK_FILE="/tmp/vantage_ingest.lock"

# ── Supabase credentials (loaded from env or .env file) ───────────
ENV_FILE="$SCRIPT_DIR/.env"
if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

export SUPABASE_URL="${SUPABASE_URL:-https://zwoxtklejvtijjqfteiy.supabase.co}"
export SUPABASE_ANON_KEY="${SUPABASE_ANON_KEY:-}"

# ── Dry run flag ───────────────────────────────────────────────────
DRY_RUN="${DRY_RUN:-0}"
if [[ "${1:-}" == "--dry-run" ]]; then
  DRY_RUN=1
fi

# ── Helpers ───────────────────────────────────────────────────────
log() {
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$RUN_LOG"
}

cleanup() {
  rm -f "$LOCK_FILE"
}
trap cleanup EXIT

# ── Guard: prevent overlapping runs ───────────────────────────────
if [[ -f "$LOCK_FILE" ]]; then
  log "ERROR: Another ingest run is already in progress (lockfile: $LOCK_FILE). Exiting."
  exit 1
fi
touch "$LOCK_FILE"

# ── Start ─────────────────────────────────────────────────────────
log "════════════════════════════════════════"
log "Vantage Ingest starting"
[[ "$DRY_RUN" == "1" ]] && log "Mode: DRY RUN (no writes)"
log "Working dir: $SCRIPT_DIR"

# ── Dependency check ──────────────────────────────────────────────
log "Checking dependencies..."

if ! command -v claude &>/dev/null; then
  log "ERROR: 'claude' CLI not found. Run setup_mac_mini.sh first."
  exit 1
fi

if ! command -v yt-dlp &>/dev/null; then
  log "WARNING: yt-dlp not found — installing..."
  pip3 install yt-dlp --break-system-packages -q
fi

if ! python3 -c "import sentence_transformers" &>/dev/null; then
  log "WARNING: sentence-transformers not found — installing..."
  pip3 install sentence-transformers requests --break-system-packages -q
fi

# ── Key check ─────────────────────────────────────────────────────
if [[ -z "$SUPABASE_ANON_KEY" ]]; then
  log "WARNING: SUPABASE_ANON_KEY not set — Supabase upload will be skipped."
fi

# ── Change to project directory ───────────────────────────────────
cd "$SCRIPT_DIR"

# ── Git pull (pick up any config/skill changes from GitHub) ───────
if git -C "$SCRIPT_DIR" rev-parse --git-dir &>/dev/null; then
  if git -C "$SCRIPT_DIR" remote get-url origin &>/dev/null; then
    log "Pulling latest from GitHub..."
    git -C "$SCRIPT_DIR" pull --rebase --autostash 2>&1 | tee -a "$RUN_LOG" || {
      log "WARNING: git pull failed — continuing with local version."
    }
  fi
fi

# ── Build the prompt ──────────────────────────────────────────────
if [[ "$DRY_RUN" == "1" ]]; then
  PROMPT="Run the ingest skill as defined in SKILL.md. Discovery only — do not write any files or upload to Supabase. Report what you found."
else
  PROMPT="Run the ingest skill as defined in SKILL.md. This is an automated scheduled run — proceed through all steps without asking for confirmation. Working directory is $(pwd)."
fi

# ── Run Claude Code ───────────────────────────────────────────────
log "Launching Claude Code..."

claude \
  --dangerously-skip-permissions \
  --print \
  "$PROMPT" \
  2>&1 | tee -a "$RUN_LOG"

EXIT_CODE=${PIPESTATUS[0]}

# ── Supabase sync (if not dry run and key is set) ─────────────────
if [[ "$DRY_RUN" != "1" ]] && [[ "$EXIT_CODE" -eq 0 ]] && [[ -n "$SUPABASE_ANON_KEY" || -n "${SUPABASE_SERVICE_ROLE_KEY:-}" ]]; then
  log "Syncing new content to Supabase..."
  python3 "$SCRIPT_DIR/scripts/sync_supabase.py" 2>&1 | tee -a "$RUN_LOG"
  SYNC_EXIT=${PIPESTATUS[0]}
  if [[ "$SYNC_EXIT" -ne 0 ]]; then
    log "WARNING: Supabase sync exited with code $SYNC_EXIT — check logs above."
  else
    log "Supabase sync complete."
  fi
elif [[ "$DRY_RUN" != "1" ]] && [[ -z "${SUPABASE_SERVICE_ROLE_KEY:-}" ]]; then
  log "Skipping Supabase sync — SUPABASE_SERVICE_ROLE_KEY not set in .env"
fi

# ── Git commit (if not dry run) ───────────────────────────────────
if [[ "$DRY_RUN" != "1" ]] && [[ "$EXIT_CODE" -eq 0 ]]; then
  if git -C "$SCRIPT_DIR" rev-parse --git-dir &>/dev/null; then
    log "Committing changes to git..."
    git -C "$SCRIPT_DIR" add \
      knowledge-base/transcripts/ \
      knowledge-base/forces/ \
      knowledge-base/index/ \
      knowledge-base/logs/ingestion_errors.log \
      knowledge-base/config/sources.yaml

    TIMESTAMP=$(date '+%Y-%m-%d %H:%M')
    TRANSCRIPT_COUNT=$(git -C "$SCRIPT_DIR" diff --cached --name-only | grep "transcripts/raw" | wc -l | tr -d ' ')

    if git -C "$SCRIPT_DIR" diff --cached --quiet; then
      log "No changes to commit (nothing new ingested)."
    else
      git -C "$SCRIPT_DIR" commit -m "ingest: $TIMESTAMP — $TRANSCRIPT_COUNT new transcript(s)"
      log "Git commit done."

      # Push to GitHub if remote exists
      if git -C "$SCRIPT_DIR" remote get-url origin &>/dev/null; then
        log "Pushing to GitHub..."
        git -C "$SCRIPT_DIR" push 2>&1 | tee -a "$RUN_LOG" || {
          log "WARNING: git push failed — changes committed locally but not pushed."
        }
      fi
    fi
  else
    log "Not a git repo — skipping commit. Run: git init && git add -A && git commit -m 'initial'"
  fi
fi

log "Ingest run finished (exit code: $EXIT_CODE)"
log "════════════════════════════════════════"

exit "$EXIT_CODE"
