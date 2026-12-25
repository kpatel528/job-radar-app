# Contributing

    python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
    .venv/bin/python -m pytest -q && .venv/bin/ruff check .

Rules the code keeps to:

- **New table with personal rows:** give it a `user_id` column. `app/tenancy.py` then limits every query to the signed-in account.
- **New column or index:** add it to `app/models.py`. The database updates itself at the next start. Changes only ever add.
- **New route that costs money or processor time:** add it to `COSTLY` in `app/security.py`.
- **Fetching a link a person typed:** use `security.fetch_public`, never `httpx` directly.
- **In `web/`:** no inline scripts or `onclick=`. Use `data-do` and the `DO` table in `web/app.js`, and `esc()` around every value.
- **Resumes:** the app may only write facts the person has approved.
- **Job sites:** follow their terms. Nothing here signs in to, scrapes or clicks on a site that forbids it.
- Never commit personal data. `PROFILE.yaml`, `data/`, `documents/`, `content_bank/`, `app/local.json` and `.env*` are ignored by git.
