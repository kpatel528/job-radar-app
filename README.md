# Job Radar

Your private job-search workspace. It runs two ways, from the same code:

| | On your Mac | Hosted on Vercel |
|---|---|---|
| Address | http://127.0.0.1:8765 (this Mac only) | https://job-radar-….vercel.app (password login) |
| Database | SQLite file in `data/` | Postgres (Neon free plan) |
| API keys | macOS Keychain | database, encrypted with `JR_MASTER_KEY` |
| Schedule | built-in, while the Mac is awake | Vercel Cron (checks every hour; runs searches at 11:00 and 18:00 Toronto) |
| Discord button clicks | gateway connection (no public URL needed) | Interactions Endpoint URL |
| Resume PDFs | pdfLaTeX | bundled Tectonic (`vendor/tectonic/`, re-create with `scripts/fetch_tectonic.sh`; check with `GET /api/cron/latex-check` + cron secret) |

```mermaid
flowchart LR
  L[GitHub job lists] --> P
  B[Employer boards] --> P
  T[TheirStack API] --> P
  S[Shared sheets] --> P
  P[Dedupe, check fit, score] --> D[(SQLite or Postgres)]
  D --> W[Web app]
  D --> N[Discord alerts]
  D --> R[Resume Studio]
  R --> X[Browser extension]
  W --> X
```

The browser extension that fills the forms is [job-form-filler](https://github.com/kpatel528/job-form-filler). Security: [SECURITY.md](SECURITY.md).
Working on the code: [CONTRIBUTING.md](CONTRIBUTING.md). Running it in production: [docs/OPERATIONS.md](docs/OPERATIONS.md).

You supply your own `PROFILE.yaml` (education, skills, projects, work authorization). It is never committed.

## Start on the Mac
    python3 -m venv .venv && .venv/bin/pip install -r requirements-mac.txt   # first time only
    ./run.sh                              # start now
    scripts/install_login_item.sh         # start automatically at login (undo: --remove)
    .venv/bin/python scripts/menubar.py   # optional menu-bar icon: last run · Run now · Open

## Put it on Vercel
    scripts/deploy_vercel.sh
The script runs in six steps: it signs you in to Vercel, links the project, adds a free Neon Postgres database (you accept Neon's terms
yourself), and stores `JR_MASTER_KEY`, `CRON_SECRET` and your website password as sensitive Vercel env vars. It can then copy your Mac
data into the cloud database (your transcript and API keys are not copied), and finally deploys. `.env.cloud` holds the master key:
keep it safe. Without it, the encrypted data can't be read. Personal files (`PROFILE.yaml`, `data/`, `documents/`, `content_bank/`) are
excluded from the deployment bundle by `.vercelignore`.

**Use both at once:** start the Mac app with the same `DATABASE_URL` and `JR_MASTER_KEY` (from `.env.cloud`), and resumes compiled with
pdfLaTeX on the Mac show up on the website.

## API keys: Settings → API keys
Paste each key into its box. It is stored (Keychain or encrypted database), never shown again, and only sent to its own provider. The
**Test** button makes free checks only. Keys: Anthropic (AI features), OpenAI / Gemini (bake-off only), TheirStack, GitHub (optional),
Discord bot token and public key, and Discord webhooks (a fallback without buttons). `scripts/set_secret.py` still works on the Mac.

## Discord bot: Settings → Discord bot
Five guided steps: create the bot, invite it, pick channels (**Find my channels** matches them by name), send a test message and click
**I'm the owner**, then receive clicks. Alerts get **Save / Already applied / Dismiss** buttons, and each top-picks message gets
**Save jobs… / Dismiss jobs…** pick-lists. Reminders get **Done / Snooze 1 day / Close it…**; closing always asks a second time. Only the
owner's Discord account can use the buttons, and every click is in the audit log.

## Features
- **Jobs**: GitHub lists, shared Google Sheets (list yours in `app/local.json` or `JR_SHEETS`), TheirStack, public employer boards (Wealthsimple, Cohere, KOHO, Questrade; add more
  in Settings), CSV import and quick add. A baseline is taken first, then only new jobs show. Jobs are deduplicated and checked for
  eligibility, then scored into Top picks, which are sent to Discord. Keyboard shortcuts: `j`/`k` move, `s` save, `d` dismiss,
  `o` open, `/` search, `⌘K` command palette.
- **Pipeline**: board (drag cards between stages), table, calendar, by company and by status views. The application detail has interviews,
  assessments, encrypted contact, notes, timeline, documents and reminders. Closing an application always needs your confirmation.
- **Resume Studio**: a content bank set up from your finished .tex (upload it). Older resumes become candidates that you approve or
  reject. Tailoring uses approved bullets only. AI rewrites must pass a claim checker and your approval. The output uses your own LaTeX
  template and is checked: one page, fill, text layer and your check_resume.py. Then you review a diff, and the version is frozen.
- **Prep**, **Insights**, **Documents**, **Export / Delete everything**, **Data inventory**. The UI has light and dark modes and works on a phone.

## Growing past one person
- Each account has its own jobs, keys, resumes and settings. Sign-up is by invite code until the owner opens it (Settings → Accounts).
- The web app is written to run as several copies against one Postgres. Rate limits are counted in the database.
- A new version updates the tables once, under a database lock. Later starts skip that work.
- The job list is indexed by account and sent in pages.

## Tests
    .venv/bin/python -m pytest -q                                            # SQLite
    TEST_DATABASE_URL=postgresql+psycopg://… .venv/bin/python -m pytest -q   # Postgres

## Licence
[MIT](LICENSE)
