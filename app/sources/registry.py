from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .careers import Careers
from .directory import Directory
from .employer_boards import EmployerBoard
from .jobright_github import LISTS as JOBRIGHT_LISTS
from .jobright_github import JobrightList
from .lists import TABLES, Coawp, TableList, TorontoRadar
from .open_boards import OPEN_BOARDS
from .public_sheet import LAYOUTS, PublicSheet
from .simplify_json import SimplifyListings
from .theirstack import TheirStack, TheirStackLinkedIn

LOCAL = Path(__file__).resolve().parent.parent / "local.json"


# Synced on their own schedule (settings: sheet_sync), not with the main searches.
def _sheets() -> list[tuple[str, str]]:
    """[[sheet id, layout], ...] from JR_SHEETS (JSON) or app/local.json, which is never in git: the sheets belong to other people."""
    raw = os.environ.get("JR_SHEETS")
    try:
        found = json.loads(raw) if raw else json.loads(LOCAL.read_text())["sheets"]
        return [(i, k) for i, k in found if re.fullmatch(r"[\w-]{20,80}", i) and k in LAYOUTS]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def sheet_adapters(settings: dict) -> list[PublicSheet]:
    return [PublicSheet(*x) for x in _sheets()] if settings.get("public_sheet", True) else []


def build_adapters(settings: dict | None = None):
    if settings is None:
        from ..db import session_scope
        from ..settings_store import get_settings
        with session_scope() as s:
            settings = get_settings(s)
    boards = [EmployerBoard(b["ats"], b["token"], b["company"]) for b in settings.get("employer_boards", [])]
    return boards + [
        SimplifyListings("SimplifyJobs/New-Grad-Positions", "dev", "fulltime"),
        SimplifyListings("SimplifyJobs/Summer2027-Internships", "dev", "internship"),
        SimplifyListings("vanshb03/New-Grad-2027", "dev", "fulltime"),
        SimplifyListings("vanshb03/Summer2027-Internships", "dev", "internship"),
        Coawp(), TorontoRadar(), *[TableList(*x) for x in TABLES], *[b() for b in OPEN_BOARDS], Directory(), Careers(),
    ] + ([JobrightList(*x) for x in JOBRIGHT_LISTS] if settings.get("jobright_lists", True) else []) + [TheirStackLinkedIn(), TheirStack()]
