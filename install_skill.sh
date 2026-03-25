#!/usr/bin/env bash
# Install the Academic Digest skill into Claude Code

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$SCRIPT_DIR/skill"

# Detect Claude Code skills directory
if [ -d "$HOME/.claude/plugins/marketplaces/everything-claude-code/.agents/skills" ]; then
    SKILLS_DIR="$HOME/.claude/plugins/marketplaces/everything-claude-code/.agents/skills"
elif [ -d "$HOME/.claude/commands" ]; then
    SKILLS_DIR="$HOME/.claude/commands"
else
    echo "Could not find Claude Code skills directory."
    echo "Manually copy: $SRC → ~/.claude/plugins/marketplaces/everything-claude-code/.agents/skills/academic-digest/"
    exit 1
fi

DEST="$SKILLS_DIR/academic-digest"
mkdir -p "$DEST/agents"
cp "$SRC/SKILL.md" "$DEST/SKILL.md"
cp "$SRC/agents/openai.yaml" "$DEST/agents/openai.yaml"

echo "✓ Skill installed to: $DEST"
echo "  Restart Claude Code to activate."
echo "  Trigger with: 'run academic digest' or 'check research papers'"
