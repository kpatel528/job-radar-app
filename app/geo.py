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


_TOWN_RX = re.compile(r"^(?!.*\bor\b.*,)\s*([A-Z][A-Za-zÀ-ÿ.' -]+?)\s*,\s*(" + "|".join(PROVINCES) + r")\b")


def letter_place(loc: str) -> str:
    """The town for a letter's address, or nothing. Employers also list office codes ("YNG, Canada") and street addresses."""
    if m := _TOWN_RX.match(loc or ""):
        return f"{m[1]}, {m[2]}"
    if not is_canada(loc):
        return ""
    towns = {c.removesuffix(", on") for c in [*CITIES, *GTA_60KM]}
    found = [m for c in towns if (m := re.search(rf"\b{re.escape(c)}\b", loc or "", re.I))]
    if not found:
        return ""
    town = min(found, key=lambda m: (m.start(), -len(m[0])))[0]
    one = len({m[0].lower() for m in found}) == 1  # "Toronto or Winnipeg, MB": the province may belong to the other town
    prov = next((k for k, v in PROVINCES.items() if re.search(rf"\b{k}\b", loc) or re.search(rf"\b{v}\b", loc, re.I)), "") if one else ""
    town = town.title() if town.isupper() or town.islower() else town
    return f"{town}, {prov}" if prov else town


def us_only(locs: list[str]) -> bool:
    """Every named place is in the US ("Remote" next to "United States" means remote inside the US)."""
    places = [l for l in locs or [] if l and l.strip().lower() != "remote"]
    return bool(places) and all(_US_RX.search(l) and not is_canada(l) for l in places)


_US_STATES = ("alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|"
              "louisiana|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|"
              "new york|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|south carolina|south dakota|tennessee|texas|utah|"
              "vermont|virginia|washington|west virginia|wisconsin|wyoming")
_US_NAMES = re.compile(rf"\b({_US_STATES}|san francisco|san jose|los angeles|seattle|chicago|boston|austin|atlanta)\b", re.I)
_US_CODE = re.compile(r"\bUS\b")
_QC_RX = re.compile(r"\bQC\b|\b(?i:qu[eé]bec|montr[eé]al|laval|gatineau|longueuil|sherbrooke|brossard|l[eé]vis|trois-rivi[eè]res|saguenay|candiac|"
                    r"varennes|dorval|pointe-claire|mirabel|terrebonne|boucherville|drummondville)\b")
_ROC_RX = re.compile(r"\b(" + "|".join(p for p in PROVINCES if p != "QC") + r")\b|\b(?i:"
                     + "|".join([*(v for k, v in PROVINCES.items() if k != "QC"), *(c for c in CITIES if not _QC_RX.search(c) and c[-1].isalpha())]) + r")\b")


def in_quebec(loc: str) -> bool:
    """Quebec and nowhere else in Canada: "Toronto, ON or Montreal" isn't."""
    return bool(_QC_RX.search(loc or "")) and not _ROC_RX.search(loc or "")


def in_us(loc: str) -> bool:
    return not is_canada(loc) and bool(_US_RX.search(loc or "") or _US_CODE.search(loc or "") or _US_NAMES.search(loc or ""))


_QC_EMPLOYER = re.compile(r"\b(mcgill|concordia university|hec montr[eé]al|polytechnique montr[eé]al|universit[eé] (de montr[eé]al|laval|de sherbrooke))\b", re.I)


def blocked(locs: list[str], places: list[str], company: str = "") -> bool:
    """Every named place is one the person doesn't want ("US", "QC"). A job that is also offered somewhere else stays."""
    if "QC" in (places or []) and _QC_EMPLOYER.search(company or "") and not any(_ROC_RX.search(l or "") for l in locs or []):
        return True  # these list a building ("Bronfman Building"), not a town
    tests = [t for k, t in (("US", in_us), ("QC", in_quebec)) if k in (places or [])]
    named = [l for l in locs or [] if l and l.strip().lower() != "remote"]
    return bool(tests and named) and all(any(t(l) for t in tests) for l in named)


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
