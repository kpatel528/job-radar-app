"""Rebuild app/sources/directory.json: every employer whose job board one of the public GitHub lists has ever linked to,
kept only if the hiring system's public API still answers for it.

    .venv/bin/python scripts/update_directory.py          # about two minutes; run it every month or two"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.sources import directory as D  # noqa: E402

REPOS = ["SimplifyJobs/New-Grad-Positions", "SimplifyJobs/Summer2027-Internships", "vanshb03/New-Grad-2027", "vanshb03/Summer2027-Internships"]


async def main() -> None:
    found = {(a, t.lower()): (a, t, n) for a, t, n, _ in D.load()}
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as c:
        for r in REPOS:
            for x in (await c.get(f"https://raw.githubusercontent.com/{r}/dev/.github/scripts/listings.json")).json():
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
    print(f"{len(kept)} employers kept of {len(found)}; {sum(b[3] for b in kept)} with jobs in Canada or remote")


if __name__ == "__main__":
    asyncio.run(main())
