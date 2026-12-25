from __future__ import annotations

import re

PROVINCES = {"ON": "ontario", "BC": "british columbia", "AB": "alberta", "QC": "quebec", "MB": "manitoba", "SK": "saskatchewan",
             "NS": "nova scotia", "NB": "new brunswick", "NL": "newfoundland", "PE": "prince edward island",
             "YT": "yukon", "NT": "northwest territories", "NU": "nunavut"}
CITIES = ["toronto", "vancouver", "montreal", "montréal", "ottawa", "calgary", "edmonton", "waterloo", "kitchener", "mississauga",
          "markham", "winnipeg", "halifax", "quebec city", "victoria", "hamilton", "london, on", "burnaby", "oakville", "vaughan",
          "brampton", "richmond hill", "regina", "saskatoon", "guelph", "laval", "gatineau", "fredericton", "st. john's", "moncton"]
GTA_60KM = ["toronto", "mississauga", "markham", "vaughan", "brampton", "richmond hill", "oakville", "pickering", "ajax",
            "scarborough", "north york", "etobicoke", "thornhill", "milton", "burlington", "whitby", "newmarket", "aurora", "concord"]
_US_RX = re.compile(r"\b(United States|USA|U\.S\.A?\.?)\b|,\s*(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|"
                    r"MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b")
_PROV_RX = re.compile(r",\s*(" + "|".join(PROVINCES) + r")\b")
# "Toronto, Ontario, CA": here CA is Canada. It takes a town before the province, because Ontario, CA is a city in California.
_CA_RX = re.compile(r",\s*(" + "|".join([*PROVINCES, *PROVINCES.values(), "québec"]) + r")\s*,\s*CA\b", re.I)


def is_canada(loc: str) -> bool:
    l = (loc or "").lower()
    if "canada" in l or re.search(r"\bcan\b", l):
        return True
    if _PROV_RX.search(loc or "") or _CA_RX.search(loc or ""):
        return True
    if _US_RX.search(loc or ""):  # Hamilton, NJ and Vancouver, WA share a name with a Canadian city
        return False
    return any(c in l for c in CITIES) or any(p in l for p in PROVINCES.values())


def us_only(locs: list[str]) -> bool:
    """Every named place is in the US ("Remote" next to "United States" means remote inside the US)."""
    places = [l for l in locs or [] if l and l.strip().lower() != "remote"]
    return bool(places) and all(_US_RX.search(l) and not is_canada(l) for l in places)


def remote_scope(locs: list[str], text: str = "") -> str | None:
    """Return 'canada', 'north_america', 'worldwide', 'us_only', 'other_only', 'unclear' or None (not remote)."""
    blob = (" ".join(locs) + " " + (text or "")[:4000]).lower()
    if "remote" not in blob and "work from home" not in blob:
        return None
    if re.search(r"remote[^.\n]{0,40}(canada|canadian)|(canada|canadian)[^.\n]{0,30}remote", blob):
        return "canada"
    m = re.search(r"remote(?: in|,| -| –)\s*([a-z .]+)", blob)
    if m:
        place = m.group(1).strip()
        if re.match(r"(us|u\.s\.|usa|united states|[a-z ]+, [a-z]{2}\b)", place) and not any(p in place for p in ("canada",)):
            return "us_only"
        if not any(w in place for w in ("canada", "north america", "anywhere", "worldwide", "global", "americas")):
            return "other_only"
    # "a global company" with the word "remote" somewhere else says nothing about where you can work from
    wide = r"(anywhere|worldwide|global(ly)?)\b"
    if re.search(wide, " ".join(locs).lower()) or re.search(rf"(remote|work from)[^.\n]{{0,30}}\b{wide}|\b{wide}[^.\n]{{0,15}}\bremote", blob):
        return "worldwide"
    if "north america" in blob:
        return "north_america"
    if re.search(r"remote[^.\n]{0,25}(us|u\.s\.|usa|united states)\b|(us|u\.s\.|usa|united states)[ -]only|must (reside|live) in the (us|united states)", blob):
        return "us_only"
    return "unclear"


def in_gta(locs: list[str]) -> bool:
    return any(any(c in (l or "").lower() for c in GTA_60KM) for l in locs)
