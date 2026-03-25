#!/usr/bin/env bash
# Install daily cron job for Academic Email Digest
# Runs at Beijing 18:00 = UTC 10:00

set -e

PYTHON=$(which python3)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$SCRIPT_DIR/academic_digest.py"
LOG_DIR="$HOME/.local/share/academic-digest"
LOG="$LOG_DIR/digest.log"
CRON_ENTRY="0 10 * * * $PYTHON $SCRIPT >> $LOG 2>&1"
MARKER="academic_digest.py"

# Create log dir
mkdir -p "$LOG_DIR"

# Remove old entry if any, then add new
(crontab -l 2>/dev/null | grep -v "$MARKER"; echo "$CRON_ENTRY") | crontab -

echo "✓ Cron job installed."
echo "  Schedule: every day at UTC 10:00 (Beijing 18:00)"
echo "  Command:  $PYTHON $SCRIPT"
echo "  Log:      $LOG"
echo ""
echo "Verify with: crontab -l | grep academic"
echo "View logs:   tail -f $LOG"
