#!/usr/bin/env python3
"""
Event page monitor.

Fetches each page listed in config.yaml, extracts meaningful text content,
compares it against a stored snapshot, and emails a summary of any changes.
Snapshots are saved to snapshots/ and committed back to the repo by the
GitHub Actions workflow so state persists between runs.

Usage:
    python monitor.py           # normal run
    python monitor.py --dry-run # print diffs, skip email and snapshot updates
"""

import argparse
import difflib
import hashlib
import logging
import os
import smtplib
import sys
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Optional

import requests
import yaml
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SNAPSHOTS_DIR = Path("snapshots")
CONFIG_FILE = Path("config.yaml")
REQUEST_TIMEOUT = 30  # seconds
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 EventMonitor/1.0"
)

# Tags whose subtrees are stripped as navigation/layout boilerplate
BOILERPLATE_TAGS = {"nav", "footer", "header", "aside", "menu"}

# Tags removed unconditionally (non-content)
REMOVE_TAGS = {"script", "style", "noscript", "iframe", "svg"}

# Text fragments that strongly indicate JS-only content
JS_REQUIRED_PHRASES = [
    "you need to enable javascript",
    "please enable javascript",
    "javascript is required",
    "javascript must be enabled",
    "requires javascript",
    "this page requires javascript",
    "enable js to",
]

# Common single-page-application root element signatures
SPA_SIGNATURES = [
    # (tag, attribute, value)  — value=None means attr must merely be present
    ("div", "id", "root"),        # Create React App / Vite
    ("div", "id", "__next"),      # Next.js
    ("div", "id", "app"),         # Vue CLI
    ("div", "id", "gatsby-focus-wrapper"),  # Gatsby
    ("app-root", None, None),     # Angular
    ("div", "data-reactroot", None),
    ("div", "ng-version", None),
]

# If extracted text is shorter than this many characters we suspect JS rendering
MIN_MEANINGFUL_LENGTH = 200


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def url_to_filename(url: str) -> str:
    """Derive a stable, filesystem-safe filename from a URL."""
    digest = hashlib.sha256(url.encode()).hexdigest()[:20]
    return f"{digest}.txt"


def fetch_page(url: str) -> str:
    """GET a URL and return the response body as text. Raises on HTTP errors."""
    headers = {"User-Agent": USER_AGENT}
    resp = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    return resp.text


def _has_spa_root(soup: BeautifulSoup) -> bool:
    for tag, attr, val in SPA_SIGNATURES:
        if attr is None:
            if soup.find(tag):
                return True
        elif val is None:
            if soup.find(tag, attrs={attr: True}):
                return True
        else:
            if soup.find(tag, {attr: val}):
                return True
    return False


def detect_js_required(soup: BeautifulSoup, extracted_text: str) -> bool:
    """
    Return True when the page strongly appears to need JavaScript for content.

    Heuristics (in order):
    1. Page text contains a canonical "enable JS" message.
    2. A <noscript> tag contains a substantial fallback message.
    3. A known SPA root element is present AND the extracted text is sparse
       (the framework shell was served but the app hasn't rendered).
    """
    text_lower = extracted_text.lower()

    for phrase in JS_REQUIRED_PHRASES:
        if phrase in text_lower:
            return True

    for ns in soup.find_all("noscript"):
        ns_text = ns.get_text(strip=True)
        if len(ns_text) > 60:
            return True

    if _has_spa_root(soup) and len(extracted_text) < MIN_MEANINGFUL_LENGTH:
        return True

    return False


def extract_text(html: str) -> tuple[str, bool]:
    """
    Parse *html*, strip boilerplate, and return (clean_text, js_required).

    js_required is True when the page appears to need JavaScript rendering.
    """
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        soup = BeautifulSoup(html, "html.parser")

    # Remove non-content tags first
    for tag in soup.find_all(REMOVE_TAGS):
        tag.decompose()

    # Remove layout boilerplate
    for tag_name in BOILERPLATE_TAGS:
        for tag in soup.find_all(tag_name):
            tag.decompose()

    # Extract from <body> when present, else the whole document
    body = soup.find("body") or soup
    raw_text = body.get_text(separator="\n", strip=True)

    # Collapse whitespace noise: strip each line, drop blanks, rejoin
    lines = [ln.strip() for ln in raw_text.splitlines()]
    lines = [ln for ln in lines if ln]
    text = "\n".join(lines)

    js_required = detect_js_required(soup, text)
    return text, js_required


def load_snapshot(url: str) -> Optional[str]:
    """Return the stored snapshot text for *url*, or None if none exists."""
    path = SNAPSHOTS_DIR / url_to_filename(url)
    if path.exists():
        return path.read_text(encoding="utf-8")
    return None


def save_snapshot(url: str, content: str) -> None:
    """Persist *content* as the current snapshot for *url*."""
    SNAPSHOTS_DIR.mkdir(exist_ok=True)
    path = SNAPSHOTS_DIR / url_to_filename(url)
    path.write_text(content, encoding="utf-8")


def compute_diff(old: str, new: str, label: str) -> str:
    """Return a unified-diff string comparing *old* and *new*."""
    diff = difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"{label} — previous",
        tofile=f"{label} — current",
        lineterm="",
    )
    return "".join(diff)


# ---------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------


def _check_smtp_env() -> None:
    required = ["SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "NOTIFY_EMAIL"]
    missing = [v for v in required if not os.environ.get(v)]
    if missing:
        log.error(
            "Missing required environment variable(s) for email: %s",
            ", ".join(missing),
        )
        sys.exit(1)


def send_email(subject: str, body: str) -> None:
    """Send a plain-text notification email using SMTP credentials from env."""
    _check_smtp_env()

    smtp_host = os.environ["SMTP_HOST"]
    smtp_port = int(os.environ.get("SMTP_PORT", "587"))
    smtp_user = os.environ["SMTP_USER"]
    smtp_password = os.environ["SMTP_PASSWORD"]
    notify_email = os.environ["NOTIFY_EMAIL"]
    sender = os.environ.get("SMTP_FROM", smtp_user)

    msg = MIMEMultipart()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = notify_email
    msg.attach(MIMEText(body, "plain", "utf-8"))

    log.info("Connecting to SMTP %s:%d …", smtp_host, smtp_port)
    with smtplib.SMTP(smtp_host, smtp_port) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(smtp_user, smtp_password)
        server.sendmail(sender, [notify_email], msg.as_string())

    log.info("Email sent → %s", notify_email)


def build_email_body(changes: list[dict]) -> tuple[str, str]:
    """Return (subject, body) for a change-notification email."""
    n = len(changes)
    subject = f"[Event Monitor] {n} page{'s' if n > 1 else ''} changed"

    lines: list[str] = [
        f"{n} monitored page{'s' if n > 1 else ''} changed since the last check:",
        "",
    ]
    for i, ch in enumerate(changes, 1):
        lines.append(f"  {i}. {ch['label']}")
        lines.append(f"     {ch['url']}")
    lines += ["", "─" * 60, ""]

    for ch in changes:
        lines += [
            f"{'=' * 60}",
            f"  {ch['label']}",
            f"  {ch['url']}",
            f"{'=' * 60}",
            ch["diff"] or "(content changed but diff is empty — possible whitespace-only change)",
            "",
        ]

    lines += [
        "─" * 60,
        "Sent by the Event Page Monitor workflow.",
    ]
    return subject, "\n".join(lines)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


def load_config() -> list[dict]:
    """Load and minimally validate config.yaml."""
    if not CONFIG_FILE.exists():
        log.error("Config file not found: %s", CONFIG_FILE)
        sys.exit(1)

    with open(CONFIG_FILE, encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}

    pages = config.get("pages") or []
    if not pages:
        log.warning("No pages configured in %s — nothing to do.", CONFIG_FILE)
    return pages


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Monitor web pages for changes and email a summary.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Print diffs to stdout without sending email or updating snapshots. "
            "Useful for testing your config."
        ),
    )
    args = parser.parse_args()

    if args.dry_run:
        log.info("═══ DRY-RUN MODE — no email sent, snapshots unchanged ═══")

    pages = load_config()
    SNAPSHOTS_DIR.mkdir(exist_ok=True)

    changes: list[dict] = []
    skipped_js: list[str] = []

    for entry in pages:
        url = entry.get("url", "").strip()
        label = entry.get("label") or url

        if not url:
            log.warning("Skipping entry with no URL: %s", entry)
            continue

        log.info("Checking %-50s  [%s]", url, label)

        # --- Fetch ---
        try:
            html = fetch_page(url)
        except requests.HTTPError as exc:
            log.error("HTTP error fetching %s: %s", url, exc)
            continue
        except requests.RequestException as exc:
            log.error("Network error fetching %s: %s", url, exc)
            continue

        # --- Extract ---
        text, js_required = extract_text(html)

        if js_required:
            log.warning(
                "⚠  JavaScript rendering suspected for '%s' (%s). "
                "The snapshot would be incomplete — skipping this page. "
                "See README for how to handle JS-rendered pages.",
                label,
                url,
            )
            skipped_js.append(label)
            continue

        # --- Compare ---
        old_snapshot = load_snapshot(url)

        if old_snapshot is None:
            log.info("No existing snapshot for '%s' — storing initial baseline.", label)
            if not args.dry_run:
                save_snapshot(url, text)
            continue

        if text == old_snapshot:
            log.info("No change: %s", label)
            continue

        diff = compute_diff(old_snapshot, text, label)
        log.info("Change detected: %s", label)

        if args.dry_run:
            separator = "=" * 60
            print(f"\n{separator}")
            print(f"CHANGE: {label}")
            print(f"URL:    {url}")
            print(separator)
            print(diff if diff else "(whitespace-only or invisible change)")
        else:
            save_snapshot(url, text)

        changes.append({"label": label, "url": url, "diff": diff})

    # --- Summary ---
    if skipped_js:
        log.warning(
            "Skipped %d JS-rendered page(s): %s",
            len(skipped_js),
            ", ".join(skipped_js),
        )

    if not changes:
        log.info("No changes detected across all monitored pages.")
        return

    log.info("%d page(s) changed.", len(changes))

    if args.dry_run:
        log.info("Dry-run complete — email not sent.")
        return

    subject, body = build_email_body(changes)
    try:
        send_email(subject, body)
    except smtplib.SMTPException as exc:
        log.error("SMTP error while sending email: %s", exc)
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001
        log.error("Unexpected error sending email: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
