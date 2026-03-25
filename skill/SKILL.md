---
name: academic-digest
description: Set up, run, or manage the Academic Email Digest pipeline — fetches research emails from a Gmail label, filters papers by relevance through three rounds of Gemini AI (title filter → abstract scoring → interpretation), and sends a ranked HTML digest to a target inbox. Activate for any of: running the digest, first-time setup, updating research topics or API keys, checking logs, or troubleshooting failures.
origin: custom
---

# Academic Email Digest Skill

Automated daily pipeline: **Gmail label → paper extraction → Gemini AI filtering → HTML digest email**.

Designed for researchers who subscribe to journal alert emails (bioRxiv, Google Scholar, Nature, Cell Press, Science, etc.) and want an AI-curated daily digest focused on their specific research direction.

---

## Detecting Installation State

Before taking any action, determine whether the tool is installed for this user:

1. **Config exists?** Check `~/.config/academic-digest/config.json`
2. **Script location**: Search common paths in order:
   - `~/project/proj_test/academic_digest.py`
   - `~/academic-digest/academic_digest.py`
   - `~/tools/academic-digest/academic_digest.py`
   - Any path stored in config as `script_path` (if present)
3. If neither config nor script exists → **guide new user through full setup**
4. If config exists but script is not at a known path → ask user where they cloned the repo

Store the discovered script directory as `DIGEST_DIR` for all subsequent commands.

---

## First-Time Setup (New User)

When no installation is detected, guide the user step by step:

### Step 1 — Clone the repository
```bash
# Choose a directory, e.g.:
git clone https://github.com/YOUR_USERNAME/academic-digest.git ~/academic-digest
cd ~/academic-digest
```

### Step 2 — Install Python dependencies
```bash
pip install -r requirements.txt
# If on a system-managed Python:
pip install --break-system-packages -r requirements.txt
```

### Step 3 — Run the setup wizard
```bash
python3 setup.py
```

The wizard will interactively collect:
- **Gmail address** and **App Password** (generate at myaccount.google.com → Security → 2-Step → App passwords)
- **Gmail label** to watch (default: `acdemic` — create this label in Gmail and apply it to journal alert filters)
- **Gemini API keys** — three separate keys for three tiers (get free keys at aistudio.google.com):
  - `lite` key → Round 1 title filter (gemini-3.1-flash-lite-preview, cheapest)
  - `flash` key → Round 2 abstract scoring (gemini-3-flash-preview)
  - `pro` key → Round 3 interpretation (gemini-3.1-pro-preview, highest quality)
- **Research topics** — enter primary topics (most important, score 9-10) and secondary topics (related, score 5-7) as free-text phrases
- **Target email** to receive the daily digest

### Step 4 — Verify with a dry run
```bash
python3 $DIGEST_DIR/academic_digest.py --dry-run --verbose
```
This runs the full pipeline but prints the digest to terminal instead of sending email.

### Step 5 — Install daily cron
```bash
bash $DIGEST_DIR/install_cron.sh
```
Sets cron to run at UTC 10:00 (Beijing 18:00). Adjust by editing crontab directly:
```bash
crontab -e
# Change "0 10" to desired UTC hour, e.g. "0 2" for Beijing 10:00
```

### Step 6 — Install this skill (optional, already done if you see this)
```bash
bash $DIGEST_DIR/install_skill.sh
```

---

## Running the Digest

### Normal run (sends email)
```bash
python3 $DIGEST_DIR/academic_digest.py
```

### Dry run (full pipeline, no email sent)
```bash
python3 $DIGEST_DIR/academic_digest.py --dry-run --verbose
```

### Expand time window (e.g. catch up after a holiday)
```bash
python3 $DIGEST_DIR/academic_digest.py --since 72   # last 72 hours
```

### Check recent logs
```bash
tail -50 ~/.local/share/academic-digest/digest.log
```

---

## Updating Configuration

To interactively update any setting (topics, keys, email address, etc.):
```bash
python3 $DIGEST_DIR/setup.py
```

Or edit the config file directly:
```bash
nano ~/.config/academic-digest/config.json
```

Config schema:
```json
{
  "gmail": {
    "address": "your-gmail@gmail.com",
    "app_password": "xxxx xxxx xxxx xxxx",
    "label": "acdemic",
    "lookback_hours": 24
  },
  "gemini": {
    "keys": {
      "lite":  ["key_for_round1"],
      "flash": ["key_for_round2"],
      "pro":   ["key_for_round3"]
    },
    "models": {
      "lite":  "gemini-3.1-flash-lite-preview",
      "flash": "gemini-3-flash-preview",
      "pro":   "gemini-3.1-pro-preview"
    }
  },
  "research_topics": {
    "primary": [
      "your most important research area",
      "specific method or disease you focus on"
    ],
    "secondary": [
      "related broader topics",
      "adjacent techniques you want to track"
    ]
  },
  "output": {
    "recipient_email": "you@institution.edu",
    "sender_name": "Academic Digest",
    "top_n_interpret": 5,
    "min_score": 6
  }
}
```

**Tips for research topics:**
- `primary`: highly specific terms — your core research question (e.g. "COPD alveolar epithelial regeneration", "lineage tracing AT2 cells")
- `secondary`: broader related areas (e.g. "lung epithelial biology", "single-cell RNA-seq methods")
- Round 1 casts wide (any match passes), Round 2 scores by specificity to primary topics

---

## Pipeline Overview

| Stage | What happens | Gemini model |
|-------|-------------|-------------|
| Gmail fetch | IMAP, label filter, last N hours | — |
| Email parsing | Extract papers from 6 source types | — |
| Round 1 | Title-based broad filter (~200→~40 papers) | lite (cheapest) |
| Abstract fetch | bioRxiv API, CrossRef, web scraping (parallel) | — |
| Round 2 | Abstract scoring 0-10 + one-line reason | flash |
| Round 3 | Top-N detailed Chinese interpretation | pro |
| Send email | HTML digest: top-5 with interpretation + full ranked list | — |

**Supported email sources** (auto-detected by From domain):
- bioRxiv (alerts.highwire.org)
- Google Scholar (google.com)
- CellPress / Elsevier (elsevier.com)
- Nature Portfolio (nature.com / springernature.com)
- AAAS / Science (aaas.sciencepubs.org)
- Generic fallback (any DOI link)

---

## Troubleshooting

| Symptom | Diagnosis | Fix |
|---------|-----------|-----|
| "Config not found" | Not set up yet | Run `python3 setup.py` |
| "IMAP login failed" | Wrong app password or Gmail security | Re-generate Gmail App Password; ensure 2FA is enabled |
| "All Gemini keys exhausted" | Quota hit | Add more keys in `setup.py`; or wait for quota reset |
| Round 1 returns 0 papers | Topics too specific or no matching emails | Try `--since 48`; check label exists in Gmail |
| Round 1 passes too many (>100) | Topics too broad | Tighten `primary` topics in config |
| No email received | SMTP or delivery issue | Check spam folder; verify `recipient_email`; re-run with `--dry-run` |
| JSON parse error in Gemini response | Gemini returned malformed JSON | Usually self-recovers; check logs |
| SSL/connection errors | Network issue with Gemini API | Retries automatically; check internet connection |

---

## Adapting for a Different Research Domain

This tool works for **any research field** that receives journal alert emails. To adapt:

1. Run `python3 setup.py` and enter your own Gmail and Gemini keys
2. For `research_topics`, use domain-specific terminology:
   - **Oncology example**: primary = "KRAS-mutant lung adenocarcinoma targeted therapy", secondary = "tumor microenvironment immunotherapy"
   - **Neuroscience example**: primary = "synaptic plasticity LTP hippocampus", secondary = "optogenetics calcium imaging"
   - **Computational biology**: primary = "protein structure prediction AlphaFold2", secondary = "molecular dynamics simulation"
3. Set up Gmail label filters for your journal subscriptions
4. Adjust `min_score` (default 6) and `top_n_interpret` (default 5) based on your email volume

---

## Related Files

| File | Purpose |
|------|---------|
| `academic_digest.py` | Main script — all pipeline logic |
| `setup.py` | Interactive configuration wizard |
| `install_cron.sh` | Install daily cron job |
| `install_skill.sh` | Install this skill into Claude Code |
| `config.template.json` | Config schema reference (safe to commit) |
| `requirements.txt` | Python dependencies |
