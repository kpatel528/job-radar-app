"""Rebuild app/sources/careers.json (career sites that allow automated readers) and app/sources/directory.json: every employer whose job board one of the public GitHub lists has ever linked to,
kept only if the hiring system's public API still answers for it.

    .venv/bin/python scripts/update_directory.py          # about two minutes; run it every month or two"""
from __future__ import annotations

import asyncio
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.geo import is_canada  # noqa: E402
from app.sources import careers as C  # noqa: E402
from app.sources import directory as D  # noqa: E402

REPOS = ["SimplifyJobs/New-Grad-Positions", "SimplifyJobs/Summer2027-Internships", "vanshb03/New-Grad-2027", "vanshb03/Summer2027-Internships"]


def invites(site) -> bool:
    try:
        with httpx.Client(timeout=12, headers=C.HEADERS) as c:
            return bool(C.sitemap(c, *site)[0])
    except httpx.HTTPError:
        return True  # busy, not gone


async def main() -> None:
    found = {(a, t.lower()): (a, t, n) for a, t, n, _ in D.load()}
    sites = {(k, h, s): n for k, h, s, n in C.load()}
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as c:
        for r in REPOS:
            for x in (await c.get(f"https://raw.githubusercontent.com/{r}/dev/.github/scripts/listings.json")).json():
                site = C.site_in(x.get("url"))
                if site and any(is_canada(p) for p in x.get("locations") or []):
                    sites.setdefault(site, x.get("company_name") or site[1])
                b = D.board_in(x.get("url"))
                if b:
                    found.setdefault((b[0], b[1].lower()), (*b, x.get("company_name") or b[1]))
        gate, kept = {a: asyncio.Semaphore(4) for a in D.API}, []
        p = D._Pass(False, D.timedelta(days=1))

        async def check(ats, token, name):
            async with gate[ats]:
                try:
                    rows = D.parse(ats, await p._get(c, D.API[ats].format(D.quote(token, safe="")), ats))
                    kept.append([ats, token, name, int(any(D.in_reach([x for x in j["locs"] if x], j.get("remote", False)) for j in rows))])
                except httpx.HTTPStatusError as e:
                    if e.response.status_code not in (401, 403, 404, 410):
                        kept.append([ats, token, name, 0])  # busy, not gone
                except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
                    pass
        await asyncio.gather(*[check(*b) for b in found.values()])
    kept.sort(key=lambda b: (b[0], b[1].lower()))
    D.FILE.write_text('{"boards": [\n' + ",\n".join(json.dumps(b, ensure_ascii=False) for b in kept) + "\n]}\n")
    with ThreadPoolExecutor(12) as pool:
        ok = [x for x, yes in zip(sites, pool.map(invites, sites), strict=True) if yes]
    C.FILE.write_text('{"sites": [\n' + ",\n".join(json.dumps([*x, sites[x]], ensure_ascii=False) for x in sorted(ok)) + "\n]}\n")
    print(f"{len(ok)} career sites kept of {len(sites)}")
    print(f"{len(kept)} employers kept of {len(found)}; {sum(b[3] for b in kept)} with jobs in Canada or remote")


if __name__ == "__main__":
    asyncio.run(main())
