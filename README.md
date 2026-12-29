# Job Radar

Your private job-search workspace. It runs two ways, from the same code:

| | On your Mac | Hosted on Vercel |
|---|---|---|
| Address | http://127.0.0.1:8765 (this Mac only) | https://job-radar-….vercel.app (password login) |
| Database | SQLite file in `data/` | Postgres (Neon free plan) |
| API keys | macOS Keychain | database, encrypted with `JR_MASTER_KEY` |
| Schedule | built-in, while the Mac is awake | Vercel Cron (checks every hour; runs searches at 11:00 and 18:00 Toronto, then uses the time left to make resumes in advance, `app/advance.py`) |
| Job emails | 7:00 | between 7:00 and 8:00 Toronto |
| Discord button clicks | gateway connection (no public URL needed) | Interactions Endpoint URL |
| Resume PDFs | pdfLaTeX | bundled Tectonic (`vendor/tectonic/`, re-create with `scripts/fetch_tectonic.sh`; check with `GET /api/cron/latex-check` + cron secret) |

```mermaid
flowchart LR
  L[GitHub job lists] --> P
  B[Employer boards] --> P
  T[TheirStack API] --> P
  S[Shared sheets] --> P
  P[Dedupe, check fit, score] --> D[(SQLite or Postgres)]
  G[Gmail] --> D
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
pdfLaTeX on the Mac show up on the website. `./run.sh --live` does this, reading `DATABASE_URL` from `.env.local` and `JR_MASTER_KEY`
from `.env.cloud`. Only this Mac can open it, and it runs no searches, sheets or emails: the website keeps doing those.

## Your ChatGPT plan
Job Radar's AI can use what's included in your ChatGPT plan instead of paid API keys, through OpenAI's
[Sign in with ChatGPT](https://developers.openai.com/siwc). OpenAI allows this for open-source apps on your own computer, so it works in
the Job Radar on your Mac and not on the hosted site.
1. Run `./run.sh --live` and open http://127.0.0.1:8765.
2. Settings → ChatGPT plan → **Continue with ChatGPT**, and allow it on OpenAI's page.
3. In the extension's My details, change the Job Radar address to `http://127.0.0.1:8765`. The key stays the same.

`scripts/install_login_item.sh --live` starts it every time you log in. While the Mac is on, at 12 minutes past each hour
it matches the new jobs (GPT-6 Luna) and makes the waiting resumes (your chosen OpenAI model). When the Mac is off or you reach your
limit, work waits. Your paid AI keys can't be used at all unless you tick that box. The sign-in
is kept in `~/.config/job-radar/chatgpt.json`, readable by you only.

## API keys: Settings → API keys
Paste each key into its box. It is stored (Keychain or encrypted database), never shown again, and only sent to its own provider. The
**Test** button makes free checks only. Keys: Anthropic (AI features), OpenAI / Gemini (bake-off only), TheirStack, GitHub (optional),
Discord bot token and public key, and Discord webhooks (a fallback without buttons). `scripts/set_secret.py` still works on the Mac.

## Gmail: Settings → API keys → Email
1. Turn on 2-Step Verification for your Google account, then create an app password at [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords).
2. Paste your Gmail address and the 16 letters into the two boxes, then press **Test**.
3. Open **Emails** and press **Read emails now**, or wait for the next morning.

An app password can open the whole mailbox. Job Radar opens the mailbox read-only, so reading can't change or delete anything, and sends only a networking letter when you press **Send**. It stores only the sender, subject, date,
deadline and the one sentence that decided the category, never the full email or its links. Delete the app password at Google to cut the access.

## Discord bot: Settings → Discord bot
Five guided steps: create the bot, invite it, pick channels (**Find my channels** matches them by name), send a test message and click
**I'm the owner**, then receive clicks. Alerts get **Save / Already applied / Dismiss** buttons, and each top-picks message gets
**Save jobs… / Dismiss jobs…** pick-lists. Reminders get **Done / Snooze 1 day / Close it…**; closing always asks a second time. Only the
owner's Discord account can use the buttons, and every click is in the audit log.

## Features
- **Jobs**: every search checks about 40 free sources side by side, then TheirStack if you have a key (see [Where the jobs come from](#where-the-jobs-come-from)).
  Add your own shared Google Sheets in `app/local.json` or `JR_SHEETS`, employer boards in Settings, a CSV, or one job at a time. A baseline is taken first, then only new jobs show. Jobs are deduplicated and checked for
  eligibility, then scored into Top picks, which are sent to Discord. Keyboard shortcuts: `j`/`k` move, `s` save, `d` dismiss,
  `o` open, `/` search, `⌘K` command palette.
- **Pipeline**: find any job by title or company and change its stage from its menu, with undo. List, board (drag cards) and calendar views; due dates and
  what an email changed show on the job. The application detail has interviews,
  assessments, encrypted contact, notes, timeline, documents and reminders. Closing an application always needs your confirmation.
- **Emails**: every morning the job emails in your Gmail are sorted into to do, interviews and tests, rejections, and confirmations, and linked to the
  job they are about. A confirmation marks the job Applied, an invitation moves it forward and adds its deadline, and a rejection waits for you to close it.
  Sorted by fixed rules, not AI. See [Gmail](#gmail-settings--api-keys--email).
- **Network**: people worth writing to, each with a short draft. **Near me** aims at a coffee and showing something you already built, **Remote** at one question.
  Search a company to see who its website names, the likeliest to answer first (team leads, engineers and recruiters; a CEO or owner is never picked for you), or
  add someone you found by name and position. The letter is written for that position.
  Send a letter from your own Gmail with one click, or copy it. Nothing leaves without that click, and LinkedIn is only a link you open. Job Radar picks
  at most 10 new people a day and sends at most 10 first letters a day; people you add or choose yourself are never refused.
  Once you write to someone, nobody else at that company is suggested. Every hour Job Radar looks in Gmail for replies and letters that didn't arrive (it keeps that there is one, not what it says), and reminds you
  to follow up after 5 days and once more 7 days later. A reply stops the reminders; a no is final.
  **Events** lists tech and career events around Toronto from calendars published for subscribing ([Luma](https://help.luma.com/p/ical-syncing) feeds, plus any group
  you follow) and the Toronto Public Library's open data. You register yourself; Job Radar reminds you the day before and, the day after, to write to the people you
  met. **Results** shows which messages get replies, and says so when there are too few to tell.
  Company websites are read only where their robots.txt allows it, the page that shows an address is saved with it, sites that refuse unsolicited messages get
  no email draft, and names and addresses are encrypted and never go to the AI. With your own [Hunter](https://hunter.io)
  key, a person or a company you look up is matched with work emails that are published on the web (never guessed ones). Without a key, look the person up by hand on
  [Mailmeteor](https://mailmeteor.com/tools/linkedin-email-finder) and paste the address in. Emails copy as a formatted letter.
  Company lists: [Mississauga](https://data.mississauga.ca) and [Brampton](https://geohub.brampton.ca) open data, York Region ("Contains public sector information
  made available under The Regional Municipality of York's Open Data Licence"), [Durham Region](https://opendata.durham.ca) open data, the University of Toronto's
  [venture directory](https://entrepreneurs.utoronto.ca/our-startups/startups-directory/), Y Combinator's directory ([open copy](https://github.com/yc-oss/api)), Wikidata (CC0),
  © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright) (ODbL), Hacker News "Who is hiring?", and events licensed under the Open Government Licence – Toronto.
- **Resume Studio**: a content bank set up from your finished .tex (upload it). Older resumes become candidates that you approve or
  reject. Tailoring uses approved bullets only. AI rewrites must pass a claim checker and your approval. The output uses your own LaTeX
  template and is checked: one page, fill, text layer and your check_resume.py. Then you review a diff, and the version is frozen.
- **Prep**, **Insights**, **Documents**, **Export / Delete everything**, **Data inventory**. The UI has light and dark modes and works on a phone.

## Where the jobs come from
Only public APIs, feeds and openly published lists. Nothing is read from behind a login or a bot check.

| Source | What it adds |
|---|---|
| Employer directory | About 2,300 employers' own boards on Greenhouse, Lever, Ashby, SmartRecruiters, Workable and Recruitee. Canadian ones are checked first, the rest take turns, and employers found in new job links are added. `python scripts/update_directory.py` refreshes it |
| Employer career sites | About 330 Canadian-hiring employers on Workday and SuccessFactors whose robots.txt allows automated readers: the sitemap they publish, then the page's own job data. Sites that refuse are left alone |
| Job lists on GitHub | [Simplify](https://github.com/SimplifyJobs), [vanshb03](https://github.com/vanshb03), [Jobright](https://github.com/jobright-ai), [Zapply](https://github.com/zapplyjobs), [speedyapply](https://github.com/speedyapply), [negarprh](https://github.com/negarprh/Canadian-Tech-Internships-2027), [Bobwillrule](https://github.com/Bobwillrule/Canadian-Internship-List), [Toronto internship radar](https://github.com/krishi-shah/Toronto-AI-ML-internship-radar) |
| [Job Bank](https://www.jobbank.gc.ca) | Government of Canada postings |
| [coawp.com](https://coawp.com) | Canadian internships, used under CC BY 4.0 |
| [Himalayas](https://himalayas.app), [Jobicy](https://jobicy.com), [Remote OK](https://remoteok.com) | Remote roles open to people in Canada |
| [Adzuna](https://developer.adzuna.com) | Off until you add your own free keys in Settings |
| TheirStack | Paid per job, off until you add a key. Includes jobs posted on LinkedIn |

**Not covered:** career sites that refuse automated readers (RBC, for one), and employers on Oracle, iCIMS, ADP and UKG, which have no open jobs API. Their
roles appear only when a list, Adzuna or TheirStack carries them. LinkedIn and Indeed ban automated reading.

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
