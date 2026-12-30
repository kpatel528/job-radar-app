"""Paths, profile loading and default settings (editable at runtime via the settings table)."""
from __future__ import annotations

import copy
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "jobradar.db"
PROFILE_PATH = ROOT / "PROFILE.yaml"
WEB_DIR = ROOT / "web"
TZ = ZoneInfo("America/Toronto")

DEFAULT_SETTINGS: dict = {
    "weights": {"skills": 35, "role_fit": 20, "experience": 15, "education": 10, "company": 10, "track_boost": 10},
    "track_boost": {"A": 10, "B": 5, "C": 0},
    "cutoffs": {"tab_A": 40, "tab_B": 40, "tab_C": 70, "top_picks": 65, "urgent": 80},
    "top_picks_quota": {"A": 5, "B": 10, "C": 3},
    "top_picks_max": 20,
    "schedule": {"main_runs": ["11:00", "18:00"], "international_run": "07:30", "skip_if_manual_within_min": 60},
    "sheet_sync": {"times": ["12:03", "18:00"]},  # copy new rows from the shared job sheets (Toronto time)
    "advance": {"on": True, "most": 40},  # resumes made ahead of time for jobs posted in the last 24 hours; most: per day
    "email_sync": {"times": ["07:00"], "since": ""},  # read job emails from Gmail (Toronto time); since: first day to import, YYYY-MM-DD
    "freshness": {"first_run_hours": 24, "overlap_hours": 2, "max_age_hours": 24},  # jobs posted longer ago are never kept
    "network": {"address": "", "feeds": []},  # mailing address for the end of networking emails; Luma groups you follow
    "blocked_places": [],  # "US" and/or "QC": jobs offered only there are never kept
    "entry_level_only": True,  # only internships / co-ops / new-grad roles are eligible
    "tailor_model": "openai:gpt-6.2-sol",  # Resume Studio's default model (pick another in the Tailor tab)
    "tailor_fast": False,  # OpenAI Fast mode for resumes you wait for: sooner, at twice the price. Never used for those made in advance
    # Resumes and cover letters on your own ChatGPT plan (app/chatgpt.py). fallback: may use the paid key when the plan can't be
    # used. seen: when the Mac last said it was on. backup: the site makes advance resumes with the OpenAI key while the Mac is
    # away, for at most backup_daily dollars of paid AI a day.
    "chatgpt": {"on": False, "fallback": False, "seen": None, "backup": False, "backup_daily": 1.0},
    "budget": {"total_monthly": 40.0, "data_monthly": 19.0, "ai_monthly": 21.0, "daily": 3.0, "confirm_single_request_over": 0.75},
    # The owner's terms for people who use the owner's keys (app/shared.py). credit_price: USD for one TheirStack credit
    # ($19 for 1,500, theirstack.com/pricing, December 2026). left: what deleted accounts still owed.
    "share": {"theirstack": False, "credit_price": 0.0127, "pay_note": "", "left": []},
    "quiet_hours": {"start": "23:00", "end": "08:00"},
    "part_time": {"center_lat": 43.6453, "center_lon": -79.3806, "radius_km": 60},  # Union Station (assumption)
    "ai": {"extraction_model": "claude-haiku-5-5", "explanation_model": "claude-haiku-5-5", "explanations_per_run": 20},
    "theirstack": {"enabled": True, "linkedin_max_per_run": 20, "max_jobs_per_run": 12},
    "discord": {"channels": ["top-picks", "urgent", "reminders", "weekly-digest", "system"],
                "channel_ids": {"top-picks": "", "urgent": "", "reminders": "", "weekly-digest": "", "system": ""},
                "owner_user_id": "", "application_id": "", "gateway_on_mac": True, "claim": {}},
    "public_url": "",  # e.g. https://job-radar-you.vercel.app — used for "Open in Job Radar" buttons
    "reminders": {  # hours unless stated; all editable
        "deadline_days_before": [3, 1], "assessment_days_before": [2, 0], "interview_hours_before": [24, 2],
        "interview_prep_days_before": 3, "follow_up_days_after_applied": 7, "no_response_days": 30,
        "stalled_preparing_days": 5, "thank_you_hour": 18, "snooze_hours": 24,
    },
    "liveness": {"active_stages_every_hours": 24, "applied_every_days": 7, "stale_after_days": 30},
    "writing": {  # bake-off decides the default; model IDs must be verified against provider docs
        "provider": "anthropic", "model": "claude-opus-5-5",
        "candidates": [
            {"provider": "anthropic", "model": "claude-opus-5-5"},
            {"provider": "openai", "model": "gpt-6.2-sol"},
            {"provider": "gemini", "model": "gemini-4-neon"},
        ],
        "max_rewrites_per_resume": 6,
    },
    "digest": {"day": "sun", "time": "19:00"},
    "export": {"monthly_reminder": True},
    "employer_boards": [  # verified public boards (2026-12-15); add more in Settings
        {"ats": "ashby", "token": "wealthsimple", "company": "Wealthsimple"},
        {"ats": "ashby", "token": "cohere", "company": "Cohere"},
        {"ats": "ashby", "token": "koho", "company": "KOHO"},
        {"ats": "greenhouse", "token": "questrade", "company": "Questrade"},
    ],
    "latex": {"template_tex": "", "check_script": "", "base_resume_tex": ""},
}


# Accounts other than the owner start from these (merged over DEFAULT_SETTINGS).
NEW_USER_DEFAULTS: dict = {
    "employer_boards": [],          # the owner's hand-picked company boards
    "advance": {"on": False, "most": 10},  # spends their own AI money, so they switch it on
    "public_sheet": False,          # shared job sheets (app/sources/registry.py)
}


def load_profile(path: Path | None = None) -> dict:
    """PROFILE.yaml from disk; in cloud/shared mode from the database (uploaded by scripts/migrate_to_cloud.py)."""
    from . import runtime
    path = path or PROFILE_PATH  # looked up at call time, so tests can point it elsewhere
    if path == PROFILE_PATH and runtime.db_storage():
        try:
            from . import storage
            raw = storage.get("PROFILE.yaml")
            if raw:
                return yaml.safe_load(raw.decode()) or {}
        except Exception:  # noqa: BLE001, S110 - fall back to the profile file on disk
            pass
        from . import tenancy
        if not tenancy.is_owner():  # the file on disk is the owner's own profile
            from . import storage
            bank = yaml.safe_load((storage.get("bank.yaml") or b"").decode()) or {}
            return {"skills": bank.get("skills") or {}}  # the skills typed under Your details, so jobs are matched to them
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def merged(defaults: dict, overrides: dict) -> dict:
    out = copy.deepcopy(defaults)
    for k, v in (overrides or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merged(out[k], v)
        else:
            out[k] = v
    return out
