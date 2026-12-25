#!/usr/bin/env bash
# Downloads Tectonic 0.17.0 (official GitHub release, checksums pinned) into vendor/tectonic/ and fills its LaTeX cache,
# so the hosted version can compile resumes to PDF without downloading anything at run time.
# Usage: JR_TEMPLATE=~/path/to/your_resume.tex scripts/fetch_tectonic.sh
set -euo pipefail
cd "$(dirname "$0")/.."
BASE="https://github.com/tectonic-typesetting/tectonic/releases/download/tectonic%400.17.0"
fetch() {  # name target-dir sha256
  local tmp; tmp=$(mktemp -d)
  curl -fsSL "$BASE/$1.tar.gz" -o "$tmp/t.tgz"
  echo "$3  $tmp/t.tgz" | shasum -a 256 -c - >/dev/null || { echo "checksum mismatch for $1"; exit 1; }
  mkdir -p "$2" && tar -xzf "$tmp/t.tgz" -C "$2" tectonic && rm -rf "$tmp"
}
fetch tectonic-0.17.0-x86_64-unknown-linux-musl vendor/tectonic/linux-x64 8533d07f9ccbd7a65824b9e0459041bca34af1eb33daba48f59215593753a3b7
fetch tectonic-0.17.0-aarch64-apple-darwin vendor/tectonic/mac a3f1cac7c5678f01661a92212f58480ae3b0634115d880dbc59e2953ded45667
.venv/bin/python - <<'PY'
from pathlib import Path
from app import latex, bank
latex.pdflatex_path = lambda: None  # force Tectonic so its cache gets every file the templates need
bk = bank.load()
doc = {"contact": bk["contact"], "headline_title": "X", "headline_skills": ["A"], "education": bk.get("education", []),
       "skill_lines": [{"label": "L", "items": ["A"]}], "sections": [{"name": "S", "entries": [{"title": "T", "location": "", "org": "", "dates": "", "bullets": ["b"]}]}]}
import os; tpl = os.environ.get("JR_TEMPLATE", "")  # optional: your own .tex template
import tempfile
for t in {"", tpl}:
    for tex in (latex.render_resume(doc, None, t), latex.render_letter(bk["contact"], "Today", ["Team"], ["P"], t)):
        ok, msg = latex.compile_tex(tex, Path(tempfile.mkdtemp()) / "x.pdf")
        print("ok" if ok else msg)
PY
du -sh vendor/tectonic/*
