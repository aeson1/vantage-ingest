#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────
# Vantage Ingest — Mac Mini First-Time Setup
# Run this once on the Mac Mini before activating the schedule.
# ─────────────────────────────────────────────────────────────────

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo ""
echo "╔══════════════════════════════════════════════╗"
echo "║   Vantage Ingest — Mac Mini Setup            ║"
echo "╚══════════════════════════════════════════════╝"
echo ""

# ── 1. Homebrew ───────────────────────────────────────────────────
echo "▶ Checking Homebrew..."
if ! command -v brew &>/dev/null; then
  echo "  Installing Homebrew..."
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
else
  echo "  Homebrew already installed."
fi

# ── 2. Node.js (required for Claude Code) ─────────────────────────
echo "▶ Checking Node.js..."
if ! command -v node &>/dev/null; then
  echo "  Installing Node.js via Homebrew..."
  brew install node
else
  echo "  Node.js $(node --version) already installed."
fi

# ── 3. Claude Code CLI ────────────────────────────────────────────
echo "▶ Checking Claude Code..."
if ! command -v claude &>/dev/null; then
  echo "  Installing Claude Code..."
  npm install -g @anthropic-ai/claude-code
else
  echo "  Claude Code $(claude --version 2>/dev/null || echo 'installed') already installed."
fi

# ── 4. Python dependencies ────────────────────────────────────────
echo "▶ Installing Python dependencies..."
pip3 install yt-dlp sentence-transformers requests --break-system-packages -q
echo "  Done."

# ── 5. Make runner executable ─────────────────────────────────────
echo "▶ Setting permissions..."
chmod +x "$PROJECT_DIR/run_ingest.sh"

# ── 6. Git ───────────────────────────────────────────────────────
# The repo is cloned from GitHub — knowledge base content lives on
# this SSD and in Supabase, not in git.
echo "▶ Checking git remote..."
if git -C "$PROJECT_DIR" remote get-url origin &>/dev/null; then
  echo "  Remote: $(git -C "$PROJECT_DIR" remote get-url origin)"
  echo "  Pulling latest..."
  git -C "$PROJECT_DIR" pull --rebase
else
  echo "  No remote set. If you haven't cloned yet, run:"
  echo "    git clone git@github.com:antonderlandsson/vantage-ingest.git"
fi

# ── 7. Create .env for secrets ────────────────────────────────────
ENV_FILE="$PROJECT_DIR/.env"
if [[ ! -f "$ENV_FILE" ]]; then
  echo ""
  echo "▶ Creating .env file for secrets..."
  cat > "$ENV_FILE" << 'EOF'
# Vantage Ingest — Environment Variables
# This file is gitignored. Never commit it.

SUPABASE_URL=https://zwoxtklejvtijjqfteiy.supabase.co

# Supabase anon key (public, read-only via RLS)
# Get it from: Supabase Dashboard → Project Settings → API → anon key
SUPABASE_ANON_KEY=

# Supabase service role key (bypasses RLS — keep this secret)
# Get it from: Supabase Dashboard → Project Settings → API → service_role key
# Required for the sync_supabase.py upload script
SUPABASE_SERVICE_ROLE_KEY=
EOF
  echo "  Created .env — open it and paste your SUPABASE_ANON_KEY."
else
  echo "▶ .env already exists — skipping."
fi

# ── 8. Install launchd plist ──────────────────────────────────────
PLIST_SRC="$PROJECT_DIR/com.ade.vantage.ingest.plist"
PLIST_DEST="$HOME/Library/LaunchAgents/com.ade.vantage.ingest.plist"

echo ""
echo "▶ Installing launchd schedule (daily at 07:00)..."

if [[ -f "$PLIST_DEST" ]]; then
  echo "  Unloading existing plist..."
  launchctl unload "$PLIST_DEST" 2>/dev/null || true
fi

cp "$PLIST_SRC" "$PLIST_DEST"
launchctl load "$PLIST_DEST"
echo "  Installed and loaded."

# ── 9. Authenticate Claude Code ───────────────────────────────────
echo ""
echo "▶ Claude Code authentication..."
if claude --print "echo ok" &>/dev/null 2>&1; then
  echo "  Claude Code already authenticated."
else
  echo ""
  echo "  ⚠️  Claude Code needs authentication."
  echo "  Run the following to log in:"
  echo ""
  echo "    claude auth login"
  echo ""
  echo "  Then re-run this script to complete setup, or manually test with:"
  echo "    cd '$PROJECT_DIR' && ./run_ingest.sh --dry-run"
fi

# ── 10. Summary ───────────────────────────────────────────────────
echo ""
echo "╔══════════════════════════════════════════════╗"
echo "║   Setup complete                             ║"
echo "╚══════════════════════════════════════════════╝"
echo ""
echo "  Schedule:  Daily at 07:00"
echo "  Logs:      knowledge-base/logs/runner.log"
echo "  Test run:  ./run_ingest.sh --dry-run"
echo "  Manual:    launchctl start com.ade.vantage.ingest"
echo "  Status:    launchctl list | grep vantage"
echo ""
echo "  Next step: open .env and paste your SUPABASE_ANON_KEY"
echo ""
