"""Read-only public Google Sheets (other people's job trackers). Their personal columns are ignored. Never written to.

Unlike the other sources these are copied whole, not only the last 24 hours: every row Job Radar doesn't have yet,
as it is. No filter applies to them, and all of them are shown."""
from __future__ import annotations

import csv
import io
import re
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from xml.etree import ElementTree

import httpx

from ..normalize import norm_url
from .base import RawJob, SourceAdapter, SourceError

# One entry per known sheet layout: the exact header expected, and which column holds what. Columns not named here
# (status, date applied, notes, fit) are another person's own data and are never read.
LAYOUTS = {
    "tracker": {"tab": "Tracker", "link": "Link",
                "header": ["Date Found", "Company", "Role", "Track", "Location", "Type", "Posted", "Deadline", "Link", "Status",
                           "Date Applied", "Notes", "Job ID", "Source"],
                "cols": {"company": "Company", "title": "Role", "url": "Link", "location": "Location", "type": "Type", "posted": "Posted",
                         "deadline": "Deadline", "id": "Job ID", "source": "Source"}},
    "gta": {"tab": "Jobs", "link": "Apply link",
            "header": ["I am", "Company", "Role", "Apply link", "Deadline", "Fit", "Why it fits / flags", "Location / mode", "Term", "Posted",
                       "Found", "Legit check", "Source", "Apply URL"],
            "cols": {"company": "Company", "title": "Role", "url": "Apply URL", "location": "Location / mode", "type": "Term", "posted": "Posted",
                     "deadline": "Deadline", "term": "Term", "source": "Source"}},
}


# These sheets put the employer's job number after the title: "Data Intern (R-0000195589)", "Intern (Req 1591)".
_NUMBER = re.compile(r"\s*\((?:(?:req|job id)\.?\s*#?\s*)?(?:JR|R)?[-_ ]?\d{4,}\)\s*$", re.I)


def _date(s: str):
    try:
        return datetime.strptime(s.strip()[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_RID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_FORMULA = re.compile(r'HYPERLINK\(\s*"(https?://[^"]+)"', re.I)
_MAX_XML = 40_000_000


def hidden_links(xlsx: bytes, tab: str, name_cols: list[str], link_col: str) -> dict[tuple, list[str]]:
    """The links behind words like "Apply", which a sheet's CSV leaves out: {the row's own words: [link, one per such row]}."""
    with zipfile.ZipFile(io.BytesIO(xlsx)) as z:
        def xml(name):
            if z.getinfo(name).file_size > _MAX_XML:
                raise ValueError("sheet too large")
            data = z.read(name)
            if b"<!DOCTYPE" in data or b"<!ENTITY" in data:  # never in a real export, and the only way such a file can do harm
                raise ValueError("unexpected content")
            return ElementTree.fromstring(data)  # noqa: S314  # nosec B314

        def targets(name):
            return {r.get("Id"): r.get("Target") for r in xml(name)} if name in z.namelist() else {}
        rid = next(x.get(_RID) for x in xml("xl/workbook.xml").iterfind(".//m:sheet", _NS) if x.get("name") == tab)
        file = targets("xl/_rels/workbook.xml.rels")[rid].removeprefix("/xl/").split("/")[-1]
        page, rels = xml(f"xl/worksheets/{file}"), targets(f"xl/worksheets/_rels/{file}.rels")
        words = ["".join(t.text or "" for t in x.iterfind(".//m:t", _NS)) for x in xml("xl/sharedStrings.xml")] if "xl/sharedStrings.xml" in z.namelist() else []
    behind = {x.get("ref"): rels.get(x.get(_RID)) or "" for x in page.iterfind(".//m:hyperlink", _NS)}
    cols, out = {}, defaultdict(list)
    for row in page.iterfind(".//m:row", _NS):
        text, link = {}, {}
        for c in row.iterfind("m:c", _NS):
            col, v = re.sub(r"\d", "", c.get("r")), c.findtext("m:v", "", _NS)
            text[col] = (words[int(v)] if c.get("t") == "s" and v else v or "".join(t.text or "" for t in c.iterfind(".//m:t", _NS))).strip()
            f = _FORMULA.search(c.findtext("m:f", "", _NS))
            link[col] = f[1] if f else behind.get(c.get("r"), "")
        if not cols:
            cols = {v: k for k, v in text.items()}
            continue
        url = link.get(cols[link_col], "")
        out[tuple(text.get(cols[n], "") for n in name_cols)].append(url if re.match(r"https?://", url) else "")
    return out


class PublicSheet(SourceAdapter):
    kind = "public_sheet"

    def __init__(self, sheet_id: str, layout: str = "tracker"):
        self.sheet_id, self.layout = sheet_id, LAYOUTS[layout]
        self.key = f"sheet:{sheet_id}"

    def fetch(self, since, settings):
        url = f"https://docs.google.com/spreadsheets/d/{self.sheet_id}/gviz/tq"
        try:
            r = httpx.get(url, params={"tqx": "out:csv", "sheet": self.layout["tab"], "headers": "1"}, timeout=60, follow_redirects=True)
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise SourceError(f"sheet fetch failed: {e}") from e
        self.note = ""
        if not self._unlinked(r.text):
            return self.parse(r.text)
        c = self.layout["cols"]
        try:
            x = httpx.get(f"https://docs.google.com/spreadsheets/d/{self.sheet_id}/export", params={"format": "xlsx"}, timeout=60, follow_redirects=True)
            x.raise_for_status()
            links = hidden_links(x.content, self.layout["tab"], [c["company"], c["title"]], self.layout["link"])
        except (httpx.HTTPError, zipfile.BadZipFile, ElementTree.ParseError, KeyError, ValueError, IndexError, StopIteration):
            # Without its link a row can't be told from one already copied, so those wait for the next sync.
            self.note = "Some rows' links couldn't be read. They'll be added at the next sync."
            return [j for j in self.parse(r.text) if j.url]
        return self.parse(r.text, links)

    def _unlinked(self, text: str) -> bool:
        return any(not j.url for j in self.parse(text))

    def parse(self, text: str, links: dict | None = None) -> list[RawJob]:
        rows, want, cols = list(csv.reader(io.StringIO(text))), self.layout["header"], self.layout["cols"]
        if not rows:
            raise SourceError("sheet empty")
        header = [h.strip() for h in rows[0]]
        if header[: len(want)] != want:
            raise SourceError(f"sheet header changed: {header[:14]} — refusing to import")
        idx = {h: i for i, h in enumerate(header)}
        out, ids, left = [], set(), {k: list(v) for k, v in (links or {}).items()}
        for row in rows[1:]:
            def g(k, row=row):
                i = idx.get(cols.get(k, ""), 10**6)
                return row[i].strip() if i < len(row) else ""
            company, title, link = g("company"), g("title"), g("url")
            if not company or not title:
                continue
            behind = left.get((company, title))
            behind = behind.pop(0) if behind else ""
            link = link if re.match(r"https?://", link) else behind
            row_id = (g("id") or f"{company}|{title}|{g('location')}")[:400]
            rid = (g("id") or norm_url(link) or row_id)[:400]
            if rid in ids:  # two rows with one link (a search page's, say) are still two rows
                rid = f"{rid[:250]}|{company}|{title}"[:400]
            ids.add(rid)
            closes = re.search(r"\d{4}-\d{2}-\d{2}", g("deadline"))
            about = f"{g('type')} {title}"
            intern = re.search(r"intern|co-?op|summer|student", about, re.I) or (
                re.search(r"\bmonth|\bmo\b", about, re.I) and not re.search(r"contract", about, re.I))
            out.append(RawJob(
                source_key=self.key, source_job_id=rid, row_id=row_id,
                company=company, title=_NUMBER.sub("", title) or title, url=link or None,
                locations=[g("location")] if g("location") else [], posted_at=_date(g("posted")),
                employment_type="internship" if intern else "fulltime", deadline=closes[0] if closes else None, term=g("term") or None,
                verified_source=bool(re.search(r"workday|greenhouse|company site", g("source"), re.I)),
            ))
        return out
