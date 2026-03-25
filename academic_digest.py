#!/usr/bin/env python3
"""Academic Email Digest - Daily research paper filter and digest sender.

Usage:
  python3 academic_digest.py             # normal run
  python3 academic_digest.py --dry-run   # full pipeline, no email sent
  python3 academic_digest.py --since 48  # override lookback hours
  python3 academic_digest.py --verbose   # debug logging
"""

import argparse
import imaplib
import email
import email.header
import json
import logging
import os
import re
import smtplib
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import requests
from bs4 import BeautifulSoup


# ─────────────────────────────────────────────────────────────────────
# Config
# ─────────────────────────────────────────────────────────────────────

CONFIG_PATH = Path.home() / ".config" / "academic-digest" / "config.json"


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        print(f"Config not found at {CONFIG_PATH}")
        print("Run: python3 setup.py")
        sys.exit(1)
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


# ─────────────────────────────────────────────────────────────────────
# Data
# ─────────────────────────────────────────────────────────────────────

@dataclass
class Paper:
    title: str
    authors: list = field(default_factory=list)
    source: str = "generic"
    journal: str = ""
    doi: str = None
    url: str = ""
    abstract: str = None
    relevance_score: float = 0.0
    relevance_reason: str = ""
    interpretation: str = None


# ─────────────────────────────────────────────────────────────────────
# Gemini Client
# ─────────────────────────────────────────────────────────────────────

class GeminiClient:
    """Gemini REST API client with per-tier dedicated key pools.

    Config supports two formats:
      - Legacy: {"api_keys": [...], "models": {...}}
        All keys shared across all tiers in round-robin.
      - Per-tier: {"keys": {"lite": [...], "flash": [...], "pro": [...]}, "models": {...}}
        Each tier has its own key pool (round-robin within that pool).
    """

    _GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, gemini_cfg: dict):
        self._models = gemini_cfg.get("models", {})
        self._log = logging.getLogger("GeminiClient")

        # Build per-tier key pools
        if "keys" in gemini_cfg:
            # Per-tier format: {"lite": [...], "flash": [...], "pro": [...]}
            raw_keys = gemini_cfg["keys"]
            self._tier_keys = {}
            for tier in ("lite", "flash", "pro"):
                pool = raw_keys.get(tier, [])
                if isinstance(pool, str):
                    pool = [pool]
                self._tier_keys[tier] = pool if pool else []
        else:
            # Legacy format: shared key pool for all tiers
            pool = gemini_cfg.get("api_keys", [])
            self._tier_keys = {"lite": pool, "flash": pool, "pro": pool}

        self._tier_index = {"lite": 0, "flash": 0, "pro": 0}

        # Validate
        all_keys = [k for pool in self._tier_keys.values() for k in pool]
        if not all_keys:
            raise ValueError("No Gemini API keys configured.")

    def _next_key(self, tier: str) -> str:
        pool = self._tier_keys.get(tier) or self._tier_keys.get("lite", [])
        if not pool:
            # Fallback: try any available pool
            for t in ("lite", "flash", "pro"):
                if self._tier_keys.get(t):
                    pool = self._tier_keys[t]
                    break
        idx = self._tier_index.get(tier, 0)
        key = pool[idx % len(pool)]
        self._tier_index[tier] = idx + 1
        return key

    def generate(self, prompt: str, tier: str = "lite") -> str:
        """Generate text via Gemini REST API. tier: 'lite' | 'flash' | 'pro'"""
        model_name = self._models.get(tier, self._models.get("lite"))
        pool = self._tier_keys.get(tier) or []
        attempts = max(len(pool) * 2, 3)
        last_err = None

        for attempt in range(attempts):
            key = self._next_key(tier)
            try:
                url = self._GEMINI_URL.format(model=model_name)
                payload = {"contents": [{"parts": [{"text": prompt}]}]}
                r = requests.post(url, params={"key": key}, json=payload, timeout=120)
                if r.status_code in (429, 503):
                    self._log.warning(f"[{tier}] Rate limit (attempt {attempt+1}): HTTP {r.status_code}")
                    last_err = f"HTTP {r.status_code}"
                    time.sleep(3)
                    continue
                r.raise_for_status()
                return r.json()["candidates"][0]["content"]["parts"][0]["text"]
            except requests.HTTPError as e:
                raise
            except Exception as e:
                err_str = str(e).lower()
                if any(x in err_str for x in ["quota", "429", "rate", "limit", "timeout", "ssl", "eof"]):
                    self._log.warning(f"[{tier}] Transient error (attempt {attempt+1}/{attempts}): {e}")
                    last_err = e
                    time.sleep(2)
                    continue
                raise

        raise RuntimeError(f"[{tier}] All keys exhausted after {attempts} attempts. Last: {last_err}")

    def parse_json(self, text: str):
        """Extract JSON from response, handling markdown fences."""
        text = text.strip()
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.MULTILINE)
        text = re.sub(r"```\s*$", "", text, flags=re.MULTILINE)
        text = text.strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            m = re.search(r"(\[.*\]|\{.*\})", text, re.DOTALL)
            if m:
                return json.loads(m.group(1))
            raise


# ─────────────────────────────────────────────────────────────────────
# Gmail Fetcher
# ─────────────────────────────────────────────────────────────────────

class GmailFetcher:
    IMAP_HOST = "imap.gmail.com"

    def __init__(self, address: str, app_password: str, label: str, lookback_hours: int):
        self.address = address
        self.app_password = app_password
        self.label = label
        self.lookback_hours = lookback_hours
        self._log = logging.getLogger("GmailFetcher")

    def fetch(self) -> list:
        conn = imaplib.IMAP4_SSL(self.IMAP_HOST)
        try:
            conn.login(self.address, self.app_password)
        except imaplib.IMAP4.error as e:
            self._log.error(f"IMAP login failed: {e}")
            print("ERROR: Gmail login failed. Check email/app_password in config.")
            sys.exit(1)

        # Try label as-is, then quoted
        for selector in [f'"{self.label}"', self.label]:
            status, _ = conn.select(selector, readonly=True)
            if status == "OK":
                break
        else:
            self._log.warning(f"Label '{self.label}' not found; falling back to INBOX")
            conn.select("INBOX", readonly=True)

        since = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=self.lookback_hours)).strftime("%d-%b-%Y")
        _, uid_data = conn.search(None, f'SINCE {since}')
        uids = uid_data[0].split()
        self._log.info(f"Found {len(uids)} emails since {since} in '{self.label}'")

        messages = []
        for uid in uids:
            try:
                _, msg_data = conn.fetch(uid, "(RFC822)")
                messages.append(email.message_from_bytes(msg_data[0][1]))
            except Exception as e:
                self._log.warning(f"Skipping email {uid}: {e}")

        conn.logout()
        return messages


# ─────────────────────────────────────────────────────────────────────
# Email Parser
# ─────────────────────────────────────────────────────────────────────

def _decode_header(value: str) -> str:
    if not value:
        return ""
    parts = email.header.decode_header(value)
    result = []
    for part, charset in parts:
        if isinstance(part, bytes):
            result.append(part.decode(charset or "utf-8", errors="replace"))
        else:
            result.append(part)
    return " ".join(result)


def _get_html(msg) -> str:
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            charset = part.get_content_charset() or "utf-8"
            return payload.decode(charset, errors="replace")
    return ""


class EmailParser:
    def __init__(self):
        self._log = logging.getLogger("EmailParser")

    def parse_all(self, messages: list) -> list:
        papers = []
        counts = {}
        for msg in messages:
            try:
                batch = self._dispatch(msg)
                papers.extend(batch)
                if batch:
                    s = batch[0].source
                    counts[s] = counts.get(s, 0) + len(batch)
            except Exception as e:
                frm = _decode_header(msg.get("From", ""))
                self._log.warning(f"Parse error ({frm[:40]}): {e}")
        self._log.info(f"Parsed {len(papers)} papers: {counts}")
        return papers

    def _dispatch(self, msg) -> list:
        frm = _decode_header(msg.get("From", "")).lower()
        subj = _decode_header(msg.get("Subject", ""))
        html = _get_html(msg)
        soup = BeautifulSoup(html, "lxml") if html else None

        if "highwire.org" in frm or "biorxiv" in frm:
            return self._biorxiv(soup)
        if "google.com" in frm:
            return self._scholar(soup)
        if "elsevier.com" in frm or "cellpress" in frm:
            return self._cellpress(soup, subj)
        if "nature.com" in frm or "springernature" in frm:
            return self._nature(soup, subj)
        if "aaas.sciencepubs.org" in frm or "sciencepubs" in frm:
            return self._aaas(soup, subj)
        return self._generic(soup, frm, subj)

    # ── bioRxiv ──────────────────────────────────────────────────────
    def _biorxiv(self, soup) -> list:
        if not soup:
            return []
        papers = []
        # Each paper: <a href="/cgi/content/abstract/DOI">[Abstract]</a>
        # grandparent div text: "Title|Authors|posted date doi:...|[Abstract]"
        for a in soup.find_all("a", href=True):
            href = a.get("href", "")
            if "/cgi/content/abstract/" not in href:
                continue
            try:
                grandp = a.parent.parent if a.parent else None
                if not grandp:
                    continue
                parts = [p.strip() for p in grandp.get_text("|", strip=True).split("|")
                         if p.strip() not in ("[Abstract]", "[Full Text]", "[PDF]", "")]
                if len(parts) < 2:
                    continue

                title = parts[0]
                authors = [x.strip() for x in parts[1].split(",") if x.strip()]

                # DOI from URL: /abstract/2026.02.18.706570v1
                m = re.search(r"/abstract/(\d{4}\.\d{2}\.\d{2}\.\d+)", href)
                if m:
                    doi_suffix = m.group(1)
                    doi = f"10.1101/{doi_suffix}"
                    url = f"https://www.biorxiv.org/content/10.1101/{doi_suffix}"
                else:
                    doi = None
                    url = f"https://www.biorxiv.org{href}" if href.startswith("/") else href

                papers.append(Paper(title=title, authors=authors, source="biorxiv",
                                    journal="bioRxiv", doi=doi, url=url))
            except Exception:
                continue
        return papers

    # ── Google Scholar ────────────────────────────────────────────────
    def _scholar(self, soup) -> list:
        if not soup or not soup.body:
            return []
        papers = []
        children = [c for c in soup.body.children
                    if hasattr(c, "name") and c.name in ("h3", "div", "p")]
        i = 0
        while i < len(children):
            node = children[i]
            if node.name != "h3":
                i += 1
                continue
            title_a = node.find("a", class_="gse_alrt_title")
            if not title_a:
                i += 1
                continue

            title = re.sub(r"^\[(?:PDF|HTML|BOOK)\]\s*", "", title_a.get_text(strip=True))
            # Extract actual URL from tracking URL
            tracking = title_a.get("href", "")
            parsed = urllib.parse.urlparse(tracking)
            params = urllib.parse.parse_qs(parsed.query)
            url = params.get("url", [tracking])[0]

            authors, journal = [], ""
            if i + 1 < len(children) and children[i + 1].name == "div":
                meta = children[i + 1].get_text(strip=True)
                if " - " in meta:
                    ap, jp = meta.rsplit(" - ", 1)
                    authors = [x.strip() for x in ap.split(",")
                               if x.strip() and len(x.strip()) < 60]
                    journal = jp.strip()

            snippet = ""
            if i + 2 < len(children):
                sn = children[i + 2]
                if "gse_alrt_sni" in " ".join(sn.get("class", [])):
                    snippet = sn.get_text(strip=True)

            papers.append(Paper(title=title, authors=authors, source="scholar",
                                journal=journal, url=url,
                                abstract=snippet or None))
            i += 1
        return papers

    # ── CellPress ─────────────────────────────────────────────────────
    @staticmethod
    def _decode_cellpress_url(href: str) -> str:
        if "/CL0/" in href:
            after = href.split("/CL0/", 1)[1]
            actual = urllib.parse.unquote(after)
            # Remove trailing tracking segments like /0/1/...
            actual = re.sub(r"/\d+(?:/\d+)?/[A-Za-z0-9+/=]{20,}.*$", "", actual)
            actual = re.sub(r"/\d+/\d+$", "", actual)
            return actual
        return href

    def _cellpress(self, soup, subject: str) -> list:
        if not soup:
            return []
        journal = re.sub(r"\s+(Online Now.*|E-mail Alert.*|Contents:.*)", "",
                         subject, flags=re.I).strip()
        skip = {"update your profile", "unsubscribe", "manage alerts",
                "view online", "follow this link", "click here"}
        article_markers = ["fulltext", "/article/", "/content/", "linkinghub",
                           "doi.org", "sciencedirect.com/science/article"]
        papers = []
        seen = set()
        for a in soup.find_all("a", href=True):
            text = a.get_text(strip=True)
            href = a.get("href", "")
            if not text or len(text) < 15:
                continue
            if any(s in text.lower() for s in skip):
                continue
            if "footer-hyperlink" in " ".join(a.get("class", [])):
                continue
            actual = self._decode_cellpress_url(href)
            if not any(x in actual for x in article_markers):
                continue
            if text in seen:
                continue
            seen.add(text)
            papers.append(Paper(title=text, source="cellpress",
                                journal=journal, url=actual))
        return papers

    # ── Nature ────────────────────────────────────────────────────────
    def _nature(self, soup, subject: str) -> list:
        if not soup:
            return []
        journal = re.sub(r"\s+(Contents:.*|alert.*|Issue.*)", "", subject, flags=re.I).strip()
        skip = {"amendment", "correction", "subscribe", "unsubscribe",
                "manage", "view online", "advertisement", "follow"}
        papers = []
        seen = set()
        for a in soup.find_all("a", href=True):
            href = a.get("href", "")
            text = a.get_text(strip=True)
            if not text or len(text) < 15:
                continue
            if href.startswith("#"):
                continue
            if any(s in text.lower() for s in skip):
                continue
            if not any(x in href for x in ["springernature.com", "nature.com"]):
                continue
            if text in seen:
                continue
            seen.add(text)
            papers.append(Paper(title=text, source="nature",
                                journal=journal, url=href))
        return papers

    # ── AAAS / Science ────────────────────────────────────────────────
    def _aaas(self, soup, subject: str) -> list:
        if not soup:
            return []
        subj_lower = subject.lower()
        if "advances" in subj_lower:
            journal = "Science Advances"
        elif "in science" in subj_lower:
            journal = "In Science Journals"
        else:
            journal = "Science"
        skip = {"subscribe", "unsubscribe", "manage", "follow", "view",
                "contact", "about", "privacy", "terms", "advertise"}
        papers = []
        seen = set()
        for a in soup.find_all("a", href=True):
            href = a.get("href", "")
            text = a.get_text(strip=True)
            if not text or len(text) < 15:
                continue
            if any(s in text.lower() for s in skip):
                continue
            if "click.aaas.sciencepubs.org" not in href:
                continue
            if text in seen:
                continue
            seen.add(text)
            papers.append(Paper(title=text, source="aaas",
                                journal=journal, url=href))
        return papers

    # ── Generic fallback ─────────────────────────────────────────────
    def _generic(self, soup, from_header: str, subject: str) -> list:
        if not soup:
            return []
        m = re.search(r"[\w.]+\.([\w]+\.[\w]+)", from_header)
        journal = m.group(1) if m else from_header[:40]
        papers = []
        seen = set()
        for a in soup.find_all("a", href=True):
            href = a.get("href", "")
            text = a.get_text(strip=True)
            if not text or len(text) < 20:
                continue
            if href.startswith("#") or href == "/":
                continue
            if any(x in href for x in ["doi.org", "article", "abstract", "content", "paper"]):
                if text not in seen:
                    seen.add(text)
                    papers.append(Paper(title=text, source="generic",
                                        journal=journal, url=href))
        return papers


# ─────────────────────────────────────────────────────────────────────
# Abstract Fetcher
# ─────────────────────────────────────────────────────────────────────

_HEADERS = {"User-Agent": "AcademicDigestBot/1.0 (research-assistant)"}
_TIMEOUT = 15


class AbstractFetcher:
    def __init__(self):
        self._log = logging.getLogger("AbstractFetcher")

    def fetch_all(self, papers: list, max_workers: int = 10) -> list:
        to_fetch = [p for p in papers if not p.abstract]
        if not to_fetch:
            return papers

        self._log.info(f"Fetching abstracts for {len(to_fetch)} papers...")
        success = 0

        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futures = {ex.submit(self._fetch_one, p): p for p in to_fetch}
            for fut in as_completed(futures):
                p = futures[fut]
                try:
                    abstract = fut.result()
                    if abstract:
                        p.abstract = abstract
                        success += 1
                except Exception as e:
                    self._log.debug(f"Abstract fetch error '{p.title[:40]}': {e}")

        self._log.info(f"Abstracts fetched: {success}/{len(to_fetch)}")
        return papers

    def _fetch_one(self, paper: Paper) -> str:
        if paper.source == "biorxiv" and paper.doi:
            return self._biorxiv_api(paper.doi)
        # scholar already has snippet
        if paper.source == "scholar":
            return None
        return self._generic_fetch(paper.url)

    def _biorxiv_api(self, doi: str) -> str:
        suffix = doi.replace("10.1101/", "")
        try:
            r = requests.get(f"https://api.biorxiv.org/details/biorxiv/{suffix}",
                             timeout=_TIMEOUT, headers=_HEADERS)
            col = r.json().get("collection", [])
            if col:
                return col[-1].get("abstract", "")
        except Exception:
            pass
        return None

    def _generic_fetch(self, url: str) -> str:
        if not url:
            return None
        try:
            r = requests.get(url, timeout=_TIMEOUT, headers=_HEADERS,
                             allow_redirects=True)
            final_url = r.url

            # Try CrossRef if DOI extractable
            doi = self._extract_doi(final_url, r.text)
            if doi:
                abstract = self._crossref(doi)
                if abstract:
                    return abstract

            soup = BeautifulSoup(r.text, "lxml")
            return self._scrape_abstract(soup)
        except Exception:
            return None

    @staticmethod
    def _extract_doi(url: str, html: str) -> str:
        m = re.search(r"doi\.org/(10\.\d{4,}/\S+)", url)
        if m:
            return m.group(1).rstrip("/")
        soup = BeautifulSoup(html, "lxml")
        for meta in soup.find_all("meta", attrs={"name": re.compile(r"citation_doi", re.I)}):
            c = meta.get("content", "")
            if c.startswith("10."):
                return c
        return None

    @staticmethod
    def _crossref(doi: str) -> str:
        try:
            r = requests.get(f"https://api.crossref.org/works/{urllib.parse.quote(doi, safe='/')}",
                             timeout=_TIMEOUT, headers=_HEADERS)
            abstract = r.json().get("message", {}).get("abstract", "")
            if abstract:
                abstract = re.sub(r"<[^>]+>", " ", abstract)
                return re.sub(r"\s+", " ", abstract).strip()
        except Exception:
            pass
        return None

    @staticmethod
    def _scrape_abstract(soup: BeautifulSoup) -> str:
        for attr, val in [("name", "citation_abstract"), ("name", "description"),
                          ("property", "og:description"), ("name", "DC.Description")]:
            tag = soup.find("meta", attrs={attr: val})
            if tag and tag.get("content") and len(tag["content"]) > 80:
                return tag["content"][:3000]
        for sel in ["[class*='abstract']", "#abstract", "section.abstract",
                    "div.abstract", ".abstract-content"]:
            try:
                tag = soup.select_one(sel)
                if tag:
                    text = tag.get_text(strip=True)
                    if len(text) > 80:
                        return text[:3000]
            except Exception:
                continue
        return None


# ─────────────────────────────────────────────────────────────────────
# Ranker
# ─────────────────────────────────────────────────────────────────────

class Ranker:
    """Three-round relevance filter.

    topics config can be:
      - list[str]: flat list, used for all rounds
      - dict with 'primary' and 'secondary' keys: structured priority topics
    """

    def __init__(self, gemini: GeminiClient, topics, min_score: int = 6):
        self.gemini = gemini
        self.min_score = min_score
        self._log = logging.getLogger("Ranker")

        # Parse structured or flat topics
        if isinstance(topics, dict):
            self._primary = topics.get("primary", [])
            self._secondary = topics.get("secondary", [])
        else:
            # flat list: treat all as primary
            self._primary = list(topics)
            self._secondary = []

        # Combined flat list for display
        self._all_topics = self._primary + self._secondary

        # Build formatted blocks
        self._primary_block = "\n".join(f"  - {t}" for t in self._primary)
        self._secondary_block = "\n".join(f"  - {t}" for t in self._secondary)
        self._full_block = (
            "【重点关注】\n" + self._primary_block +
            ("\n\n【广泛关注】\n" + self._secondary_block if self._secondary else "")
        )

    # ── Round 1: broad title filter (lite model) ─────────────────────

    def round1_title_filter(self, papers: list) -> list:
        if not papers:
            return []
        self._log.info(f"Round 1: title-filtering {len(papers)} papers...")

        lines = "\n".join(f"{i}. {p.title}" for i, p in enumerate(papers))

        # Round 1 uses a broad, inclusive filter covering all areas
        broad_areas = "\n".join(f"  - {t}" for t in (self._primary + self._secondary))
        prompt = f"""You are a first-pass research paper filter. Your goal is BROAD and INCLUSIVE selection.

The researcher studies:
{broad_areas}

TASK: From the paper titles below, include ANY paper that might be relevant to ANY of the above areas.
Cast a wide net — prefer false positives over false negatives.
Include papers about: lung, airway, alveolar, epithelial cells, COPD, smoking, cigarette, pulmonary,
single-cell, scRNA-seq, lineage tracing, cell fate, trajectory, multi-omics, organoid, stem cell
differentiation, cell proliferation, chromatin, ATAC, spatial transcriptomics, or related topics.
Exclude only papers that are clearly unrelated (e.g., pure astronomy, pure chemistry with no biology,
non-biological engineering).

Return ONLY a JSON integer array of included indices, e.g.: [0, 3, 7, 12]
If nothing matches, return: []

PAPERS:
{lines}"""

        try:
            resp = self.gemini.generate(prompt, tier="lite")
            indices = self.gemini.parse_json(resp)
            if not isinstance(indices, list):
                return papers
            candidates = [papers[i] for i in indices if isinstance(i, int) and 0 <= i < len(papers)]
            self._log.info(f"Round 1: {len(papers)} → {len(candidates)} candidates")
            return candidates
        except Exception as e:
            self._log.error(f"Round 1 failed ({e}), keeping all papers")
            return papers

    # ── Round 2: priority-weighted abstract scoring (flash model) ─────

    def round2_score(self, papers: list) -> list:
        if not papers:
            return []
        self._log.info(f"Round 2: scoring {len(papers)} papers...")

        all_scored = []
        for start in range(0, len(papers), 20):
            batch = papers[start:start + 20]
            try:
                self._score_batch(batch)
            except Exception as e:
                self._log.warning(f"Batch {start} failed ({e}), retrying in sub-batches of 5...")
                for sub in range(0, len(batch), 5):
                    try:
                        self._score_batch(batch[sub:sub + 5])
                    except Exception as e2:
                        self._log.error(f"Sub-batch {start+sub} failed: {e2}")
            all_scored.extend(batch)

        all_scored.sort(key=lambda p: p.relevance_score, reverse=True)
        high = [p for p in all_scored if p.relevance_score >= self.min_score]
        self._log.info(f"Round 2: {len(all_scored)} scored, {len(high)} high-relevance (≥{self.min_score})")
        return all_scored

    def _score_batch(self, papers: list):
        parts = []
        for i, p in enumerate(papers):
            abstract = p.abstract or "(no abstract available)"
            parts.append(f"[{i}] TITLE: {p.title}\nABSTRACT: {abstract[:800]}")

        prompt = f"""你是一位专业的科研相关性评估专家。

研究者的关注领域（分优先级）：

{self._full_block}

请对每篇论文与研究者兴趣的相关性评分（0-10），并用中文给出一句评分理由。

评分标准：
- 9-10分：直接研究【重点关注】方向（如：COPD/香烟暴露下肺泡上皮动态，或细胞谱系关系解析+多组学联合）
- 7-8分：与【重点关注】方向密切相关（同一系统或机制，但非完全聚焦）
- 5-6分：属于【广泛关注】方向（肺上皮增殖分化一般性研究，或单细胞技术方法开发）
- 3-4分：有交叉但相关性较弱
- 0-2分：基本无关

仅返回 JSON 数组，不含其他文字：
[{{"index": 0, "score": 9, "reason": "直接研究香烟暴露下AT2细胞的谱系命运转变"}}, ...]

论文：
{chr(10).join(parts)}"""

        resp = self.gemini.generate(prompt, tier="flash")
        results = self.gemini.parse_json(resp)

        if isinstance(results, list):
            for item in results:
                idx = item.get("index")
                if idx is not None and 0 <= idx < len(papers):
                    papers[idx].relevance_score = float(item.get("score", 0))
                    papers[idx].relevance_reason = item.get("reason", "")

    # ── Round 3: deep interpretation of top N (pro model) ─────────────

    def round3_interpret(self, top_papers: list) -> list:
        if not top_papers:
            return []
        self._log.info(f"Round 3: interpreting top {len(top_papers)} papers...")

        parts = []
        for i, p in enumerate(top_papers):
            abstract = p.abstract or "(no abstract)"
            parts.append(
                f"[{i}] TITLE: {p.title}\n"
                f"    JOURNAL: {p.journal}\n"
                f"    SCORE: {p.relevance_score}/10  REASON: {p.relevance_reason}\n"
                f"    ABSTRACT: {abstract[:2000]}"
            )

        prompt = f"""你是帮助研究者深度解读论文的专家科学顾问。

研究者的核心关注方向：
{self._full_block}

请对以下每篇论文（已通过两轮筛选，均与研究者方向相关）进行详细中文解读，每篇4-5句，涵盖：
1. 研究背景与核心科学问题
2. 主要研究方法（尤其关注是否使用谱系示踪、单细胞多组学等技术）
3. 最重要的发现及其生物学意义
4. 与研究者【重点关注】方向的具体关联点
5. 研究的创新性或潜在局限性

仅返回 JSON 数组，不含其他文字：
[{{"index": 0, "interpretation": "..."}}, ...]

论文：
{chr(10).join(parts)}"""

        try:
            resp = self.gemini.generate(prompt, tier="pro")
            results = self.gemini.parse_json(resp)
            if isinstance(results, list):
                for item in results:
                    idx = item.get("index")
                    if idx is not None and 0 <= idx < len(top_papers):
                        top_papers[idx].interpretation = item.get("interpretation", "")
        except Exception as e:
            self._log.error(f"Round 3 failed: {e}")
            for p in top_papers:
                if not p.interpretation:
                    p.interpretation = "(解读生成失败)"

        return top_papers


# ─────────────────────────────────────────────────────────────────────
# Digest Builder
# ─────────────────────────────────────────────────────────────────────

class DigestBuilder:
    def build(self, top5: list, ranked: list, run_date: datetime) -> str:
        date_str = run_date.strftime("%Y年%m月%d日")

        def score_badge(score):
            color = "#27ae60" if score >= 8 else "#f39c12" if score >= 6 else "#95a5a6"
            return f'<span style="background:{color};color:#fff;font-size:11px;font-weight:700;padding:2px 7px;border-radius:10px;">{score:.1f}</span>'

        def score_bar_color(score):
            return "#27ae60" if score >= 8 else "#f39c12" if score >= 6 else "#95a5a6"

        top5_html = ""
        for i, p in enumerate(top5):
            bar = score_bar_color(p.relevance_score)
            authors_text = (" · " + ", ".join(p.authors[:3])) if p.authors else ""
            interp = p.interpretation or ""
            top5_html += f"""
      <div style="border-left:4px solid {bar};padding:12px 16px;margin-bottom:14px;background:#fff;border-radius:0 6px 6px 0;box-shadow:0 1px 3px rgba(0,0,0,.06);">
        <p style="margin:0 0 5px;">{score_badge(p.relevance_score)}&nbsp;
          <a href="{p.url}" style="color:#1a3a5c;font-size:14px;font-weight:600;text-decoration:none;">#{i+1}. {p.title}</a>
        </p>
        <p style="margin:0 0 7px;color:#777;font-size:12px;">{p.journal}{authors_text}</p>
        <p style="margin:0;color:#333;font-size:13px;line-height:1.65;background:#f7f9fb;padding:8px 10px;border-radius:4px;">{interp}</p>
      </div>"""

        rows_html = ""
        for i, p in enumerate(ranked):
            bg = "#fff" if i % 2 == 0 else "#f8fafb"
            reason_html = f'<br><span style="color:#999;font-size:11px;">{p.relevance_reason}</span>' if p.relevance_reason else ""
            rows_html += f"""
        <tr style="background:{bg};">
          <td style="padding:7px 10px;font-size:12px;color:#888;white-space:nowrap;">#{i+1}</td>
          <td style="padding:7px 10px;">
            <a href="{p.url}" style="color:#1a3a5c;font-size:13px;font-weight:600;text-decoration:none;">{p.title}</a>{reason_html}
          </td>
          <td style="padding:7px 10px;font-size:12px;color:#666;white-space:nowrap;">{p.journal}</td>
          <td style="padding:7px 10px;white-space:nowrap;">{score_badge(p.relevance_score)}</td>
        </tr>"""

        return f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"></head>
<body style="margin:0;padding:0;background:#f0f2f5;font-family:Arial,Helvetica,sans-serif;">

<table width="100%" cellpadding="0" cellspacing="0" style="background:#1a3a5c;">
  <tr><td style="padding:22px 32px;">
    <h1 style="margin:0;color:#fff;font-size:20px;font-weight:700;">📚 学术日报</h1>
    <p style="margin:5px 0 0;color:#9ec5e0;font-size:13px;">{date_str} &nbsp;|&nbsp; 共 {len(ranked)} 篇相关研究</p>
  </td></tr>
</table>

<table width="100%" cellpadding="0" cellspacing="0"><tr><td style="padding:20px 16px;max-width:720px;margin:0 auto;display:block;">

  <div style="background:#fffbee;border:2px solid #f5a623;border-radius:8px;padding:20px;margin-bottom:22px;">
    <h2 style="margin:0 0 14px;color:#b8741d;font-size:16px;font-weight:700;">⭐ 精选 {len(top5)} 篇 — 深度解读</h2>
    {top5_html}
  </div>

  <div style="background:#fff;border-radius:8px;padding:20px;box-shadow:0 1px 4px rgba(0,0,0,.08);">
    <h2 style="margin:0 0 14px;color:#1a3a5c;font-size:16px;font-weight:700;border-bottom:2px solid #e6eaf0;padding-bottom:10px;">
      📋 高相关研究完整列表（{len(ranked)} 篇）
    </h2>
    <table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">
      <tr style="background:#edf1f7;">
        <td style="padding:7px 10px;font-size:11px;color:#555;font-weight:700;width:40px;">排名</td>
        <td style="padding:7px 10px;font-size:11px;color:#555;font-weight:700;">标题</td>
        <td style="padding:7px 10px;font-size:11px;color:#555;font-weight:700;width:110px;">来源</td>
        <td style="padding:7px 10px;font-size:11px;color:#555;font-weight:700;width:50px;">分数</td>
      </tr>
      {rows_html}
    </table>
  </div>

</td></tr></table>

<table width="100%" cellpadding="0" cellspacing="0" style="background:#dde1e8;margin-top:16px;">
  <tr><td style="padding:10px 32px;text-align:center;color:#888;font-size:11px;">
    Academic Digest · 自动生成于 {run_date.strftime("%Y-%m-%d %H:%M")} UTC
  </td></tr>
</table>

</body></html>"""


# ─────────────────────────────────────────────────────────────────────
# Mailer
# ─────────────────────────────────────────────────────────────────────

class Mailer:
    def __init__(self, address: str, app_password: str, sender_name: str):
        self.address = address
        self.password = app_password
        self.sender_name = sender_name
        self._log = logging.getLogger("Mailer")

    def send(self, html: str, recipient: str, subject: str) -> bool:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = f"{self.sender_name} <{self.address}>"
        msg["To"] = recipient
        msg.attach(MIMEText(html, "html", "utf-8"))
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
                s.login(self.address, self.password)
                s.send_message(msg)
            self._log.info(f"Digest sent to {recipient}")
            return True
        except Exception as e:
            self._log.error(f"SMTP error: {e}")
            return False


# ─────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(description="Academic Email Digest")
    ap.add_argument("--dry-run", action="store_true", help="No email sent")
    ap.add_argument("--since", type=int, help="Override lookback hours")
    ap.add_argument("--verbose", action="store_true", help="Debug logging")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    log = logging.getLogger("main")

    cfg = load_config()
    if args.since:
        cfg["gmail"]["lookback_hours"] = args.since

    topics = cfg.get("research_topics", [])
    if not topics:
        log.warning("No research topics configured. Edit your config.")
    # Log topic summary
    if isinstance(topics, dict):
        log.info(f"Topics: {len(topics.get('primary',[]))} primary + {len(topics.get('secondary',[]))} secondary")
    else:
        log.info(f"Topics: {len(topics)} items")

    run_date = datetime.now(timezone.utc).replace(tzinfo=None)

    # 1. Fetch emails
    fetcher = GmailFetcher(
        address=cfg["gmail"]["address"],
        app_password=cfg["gmail"]["app_password"],
        label=cfg["gmail"]["label"],
        lookback_hours=cfg["gmail"]["lookback_hours"],
    )
    messages = fetcher.fetch()
    if not messages:
        log.info("No emails found. Exiting.")
        return

    # 2. Parse
    parser = EmailParser()
    all_papers = parser.parse_all(messages)
    if not all_papers:
        log.warning("No papers parsed from emails.")
        return

    # Deduplicate by normalised title
    seen, unique = set(), []
    for p in all_papers:
        key = re.sub(r"\s+", " ", p.title.lower().strip())
        if key not in seen:
            seen.add(key)
            unique.append(p)
    log.info(f"Total unique papers: {len(unique)}")

    # 3. Gemini
    gemini = GeminiClient(cfg["gemini"])
    ranker = Ranker(gemini, topics, min_score=cfg["output"]["min_score"])

    # 4. Round 1: title filter
    candidates = ranker.round1_title_filter(unique)
    if not candidates:
        log.warning("No candidates after Round 1.")
        return

    # 5. Fetch abstracts
    abstract_fetcher = AbstractFetcher()
    candidates = abstract_fetcher.fetch_all(candidates)

    # 6. Round 2: score
    all_scored = ranker.round2_score(candidates)
    high = [p for p in all_scored if p.relevance_score >= cfg["output"]["min_score"]]
    if not high:
        log.warning("No high-relevance papers; using top-10 fallback.")
        high = all_scored[:10]

    # 7. Round 3: interpret top N
    top_n = cfg["output"]["top_n_interpret"]
    top5 = ranker.round3_interpret(high[:top_n])

    # 8. Build HTML
    builder = DigestBuilder()
    html = builder.build(top5, high, run_date)
    subject = f"学术日报 {run_date.strftime('%Y-%m-%d')} | {len(high)} 篇相关研究"

    if args.dry_run:
        print("\n" + "=" * 60)
        print(f"DRY RUN — recipient: {cfg['output']['recipient_email']}")
        print(f"Subject: {subject}")
        print(f"\nTop {len(top5)}:")
        for i, p in enumerate(top5):
            print(f"  #{i+1} [{p.relevance_score:.1f}] {p.title[:70]}")
        print(f"\nHigh-relevance list: {len(high)} papers")
        preview = Path("/tmp/digest_preview.html")
        preview.write_text(html, encoding="utf-8")
        print(f"HTML preview → {preview}")
        return

    # 9. Send
    mailer = Mailer(
        address=cfg["gmail"]["address"],
        app_password=cfg["gmail"]["app_password"],
        sender_name=cfg["output"]["sender_name"],
    )
    if not mailer.send(html, cfg["output"]["recipient_email"], subject):
        log.error("Email send failed. Printing fallback:")
        for i, p in enumerate(top5):
            print(f"#{i+1} [{p.relevance_score:.1f}] {p.title}\n   {p.url}\n")


if __name__ == "__main__":
    main()
