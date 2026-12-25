from __future__ import annotations

from . import tenancy
from .config import DEFAULT_SETTINGS, NEW_USER_DEFAULTS, merged
from .models import Setting

KEY = "app"


def defaults() -> dict:
    """The owner keeps the original defaults; other accounts start without the owner's personal sources."""
    return DEFAULT_SETTINGS if tenancy.is_owner() else merged(DEFAULT_SETTINGS, NEW_USER_DEFAULTS)


def get_settings(s) -> dict:
    row = s.get(Setting, (tenancy.current(), KEY))
    return merged(defaults(), row.value if row else {})


def update_settings(s, patch: dict) -> dict:
    row = s.get(Setting, (tenancy.current(), KEY))
    current = row.value if row else {}
    new = merged(current, patch)
    if row:
        row.value = new
    else:
        s.add(Setting(user_id=tenancy.current(), key=KEY, value=new))
    return merged(defaults(), new)
