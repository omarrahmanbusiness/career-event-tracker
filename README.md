# Event Page Monitor

A GitHub Actions workflow that checks a configurable list of web pages for
changes every two hours and emails you a summary when something is different —
new events listed, ticket availability opening, content updated, etc.

## How it works

1. `monitor.py` fetches each URL in `config.yaml`.
2. It strips navigation, headers, footers, and scripts, keeping the meaningful
   page content.
3. It compares the extracted text against the snapshot stored in `snapshots/`.
4. If any page changed, it sends one email listing all changed pages and a
   unified diff of what changed.
5. Updated snapshots are committed back to the repo so the next run has a fresh
   baseline. The commit message contains `[skip ci]` so it does not trigger
   another workflow run.

---

## Setup

### 1. Fork or clone this repository

```bash
git clone https://github.com/your-username/career-event-tracker.git
cd career-event-tracker
```

### 2. Add GitHub Actions secrets

Go to **Settings → Secrets and variables → Actions → New repository secret**
and create each of the following:

| Secret name    | Description                                              | Example value         |
|----------------|----------------------------------------------------------|-----------------------|
| `SMTP_HOST`    | Outgoing mail server hostname                            | `smtp.gmail.com`      |
| `SMTP_PORT`    | SMTP port (usually 587 for STARTTLS)                     | `587`                 |
| `SMTP_USER`    | SMTP login username (typically your email address)       | `user@example.com`    |
| `SMTP_PASSWORD`| SMTP password or app password                            | `••••••••`            |
| `NOTIFY_EMAIL` | Address that should receive change alerts                | `user@example.com`    |

> **Gmail tip:** If you use Gmail, generate an
> [App Password](https://support.google.com/accounts/answer/185833) rather than
> your main account password. Two-factor authentication must be enabled.

Optional secret:

| Secret name | Description                          | Default         |
|-------------|--------------------------------------|-----------------|
| `SMTP_FROM` | Sender address shown in the From header | Same as `SMTP_USER` |

### 3. Add URLs to monitor

Edit `config.yaml`. Each entry needs a `url` and a human-readable `label`:

```yaml
pages:
  - url: https://example.com/events
    label: "Example Events Page"

  - url: https://example.com/tickets
    label: "Example Ticket Availability"
    notes: "Watch for 'available' status"  # optional annotation
```

That's the only file you ever need to touch to add or remove pages.

### 4. First run (baseline snapshots)

On the first run for any new URL, the script stores an initial snapshot and
does **not** send an email — there is no previous state to diff against. The
second run onward will detect changes.

To capture baselines immediately without waiting for the schedule, trigger the
workflow manually:

> **Actions → Event Page Monitor → Run workflow**

Or run locally (see below).

---

## Running locally

Install dependencies:

```bash
pip install -r requirements.txt
```

**Dry-run mode** — prints diffs to stdout, sends no email, updates no snapshots:

```bash
python monitor.py --dry-run
```

**Normal run** — requires SMTP env vars to be set:

```bash
export SMTP_HOST=smtp.gmail.com
export SMTP_PORT=587
export SMTP_USER=user@example.com
export SMTP_PASSWORD=your-app-password
export NOTIFY_EMAIL=user@example.com

python monitor.py
```

---

## Schedule

The workflow runs every two hours (`0 */2 * * *`). To change the frequency,
edit the `cron` value in `.github/workflows/monitor.yml`.

You can always trigger a run manually from the **Actions** tab using
**Run workflow**.

---

## JavaScript-rendered pages

Some pages load their content via JavaScript after the initial HTML is served.
`requests` + `BeautifulSoup` fetch only the raw HTML and cannot execute JS.

When the monitor detects a likely JS-rendered page (thin content, SPA root
elements, or an explicit "enable JavaScript" message), it logs a warning and
**skips that page** rather than silently saving a useless snapshot:

```
⚠  JavaScript rendering suspected for 'My JS Page' (https://…).
   The snapshot would be incomplete — skipping this page.
```

Options for JS pages:
- Use a service like [Browserless](https://www.browserless.io/) or
  [Playwright](https://playwright.dev/) to pre-render and cache the HTML, then
  point `config.yaml` at the cached version.
- Run `playwright` or `selenium` in a separate step before `monitor.py` and
  save the rendered HTML somewhere the script can read it.

---

## Repository layout

```
.
├── config.yaml                   # ← edit this to add/remove URLs
├── monitor.py                    # main script
├── requirements.txt
├── snapshots/                    # auto-managed; committed by the workflow
│   └── <url-hash>.txt
└── .github/
    └── workflows/
        └── monitor.yml           # GitHub Actions workflow
```

---

## Secrets reference (quick copy)

```
SMTP_HOST      smtp.gmail.com
SMTP_PORT      587
SMTP_USER      user@example.com
SMTP_PASSWORD  <app-password>
NOTIFY_EMAIL   user@example.com
```
