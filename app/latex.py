"""Resume/cover-letter LaTeX rendering (a compact one-page layout), pdfLaTeX compile, and page checks."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

PREAMBLE = r"""\documentclass[10pt,letterpaper]{article}
\usepackage[margin=0.40in,top=0.30in,bottom=0.30in]{geometry}
\usepackage[T1]{fontenc}
\usepackage{lmodern}
\usepackage{enumitem}
\usepackage{titlesec}
\usepackage{tabularx}
\usepackage[colorlinks=true,urlcolor=blue,linkcolor=blue,citecolor=blue,pdftitle={%(name)s - %(doc)s},pdfauthor={%(name)s}]{hyperref}
\input{glyphtounicode}
\pdfgentounicode=1
\pagestyle{empty}
\setlength{\parindent}{0pt}
\setlength{\tabcolsep}{0pt}
\renewcommand{\labelitemi}{\textbullet}
\newcommand{\itemgap}{%(itemgap)s}
\newcommand{\secbefore}{%(secbefore)s}
\newcommand{\secafter}{2.5pt}
\newcommand{\subgap}{-4.5pt}
\titleformat{\section}{\small\bfseries\uppercase}{}{0em}{}[\vspace{1pt}\titlerule]
\titlespacing*{\section}{0pt}{\secbefore}{\secafter}
\newcommand{\resumeItem}[1]{\item \footnotesize{#1}}
\newcommand{\resumeSubheading}[4]{\vspace{-1pt}\begin{tabularx}{\textwidth}{@{}X r@{}}\textbf{\footnotesize #1} & \textbf{\footnotesize #2} \\ \textit{\footnotesize #3} & \textit{\footnotesize #4} \\ \end{tabularx}\vspace{\subgap}}
\newenvironment{bullets}{\begin{itemize}[leftmargin=0.15in, itemsep=\itemgap, topsep=1pt]}{\end{itemize}}
"""

SPECIALS = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}",
            "~": r"\textasciitilde{}", "^": r"\textasciicircum{}", "—": "---", "–": "--", "|": r"\textbar{}"}


# Characters models like to emit that the resume fonts don't have (they silently vanish from the PDF otherwise).
UNICODE_FIX = {"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2212": "-", "\u00ad": "", "\u00a0": " ", "\u202f": " ",
               "\u2009": " ", "\u200b": "", "\u200c": "", "\u200d": "", "\ufeff": "", "\u2082": "2", "\u00b2": "2",
               "\u2248": "~", "\u2265": ">=", "\u2264": "<=", "\u2192": "to", "\u2022": "-", "\u2026": "...",
               "\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'"}


def plain(s: str) -> str:
    """Replace look-alike Unicode punctuation with plain characters (keeps em/en dashes, which the fonts have)."""
    return "".join(UNICODE_FIX.get(ch, ch) for ch in str(s or ""))


_GREEK = {c: rf"\ensuremath{{\{n}}}" for c, n in zip(
    "αβγδεζηθικλμνξπρστυφχψωΓΔΘΛΞΠΣΦΨΩ",
    ("alpha beta gamma delta varepsilon zeta eta theta iota kappa lambda mu nu xi pi rho sigma tau upsilon varphi chi psi omega "
     "Gamma Delta Theta Lambda Xi Pi Sigma Phi Psi Omega").split(), strict=True)}


def _printable(ch: str) -> str:
    """One character as the resume fonts can print it. A character they don't have stops the whole PDF, so it is written another
    way (Greek letters, "ﬁ" as "fi") or, when there is no other way, left out (an emoji)."""
    if ch in SPECIALS or ch in _GREEK:
        return SPECIALS.get(ch) or _GREEK[ch]
    if ord(ch) < 0x180:  # Latin letters with their accents
        return ch
    return "".join(SPECIALS.get(c) or _GREEK.get(c) or (c if ord(c) < 0x180 else "") for c in unicodedata.normalize("NFKD", ch))


def esc(s: str) -> str:
    s = "".join(_printable(ch) for ch in plain(s))
    return s.replace("CO2", r"CO\textsubscript{2}")


def header(c: dict, headline: str) -> str:
    links = [esc(c[k]) for k in ("location", "phone") if c.get(k)]
    if c.get("email"):
        links.append(rf"\href{{mailto:{c['email']}}}{{{esc(c['email'])}}}")
    for k, label in (("linkedin", "LinkedIn"), ("github", "GitHub"), ("website", "Portfolio")):
        if c.get(k):  # short clickable label instead of the raw address
            url = c[k] if c[k].startswith("http") else f"https://{'www.' if k == 'linkedin' and not c[k].startswith('www.') else ''}{c[k]}"
            links.append(rf"\href{{{url}}}{{{label}}}")
    hl = f"    \\small{{{headline}}} \\\\[1.5pt]\n" if headline else ""
    return ("%----------HEADER----------\n\\hypersetup{hidelinks}\n\\begin{center}\n"
            f"    {{\\Large \\textbf{{{esc(c.get('name', ''))}}}}} \\\\[2pt]\n" + hl +
            "    \\footnotesize{" + " \\enspace|\\enspace\n    ".join(links) + "}\n\\end{center}\n\\vspace{-8pt}\n")


def resolve_file(path: str | None) -> Path | None:
    """A file named in Settings: on disk if it exists, else (cloud/shared) the copy uploaded as blob file:<name>."""
    if not path:
        return None
    from . import runtime, tenancy
    p = Path(path).expanduser()
    if not runtime.CLOUD and tenancy.is_owner() and p.is_file():  # a path in Settings only means a real path on your own Mac
        return p
    if runtime.db_storage():
        from . import storage
        raw = storage.get("file:" + p.name)
        if raw is not None:
            t = Path(tempfile.mkdtemp()) / p.name
            t.write_bytes(raw)
            return t
    return None


def owner_preamble(template_path: str, knobs: dict, doc_title: str = "Resume") -> str | None:
    """Use the owner's own template verbatim (everything before \begin{document}), only swapping the fill knobs."""
    tp = resolve_file(template_path)
    if not tp:
        return None
    pre = tp.read_text().split(r"\begin{document}")[0]
    for k in ("itemgap", "secbefore"):
        if k in knobs:
            val = knobs[k]
            pre = re.sub(r"(\\newcommand\{\\" + k + r"\}\{)[^}]*(\})", lambda m, v=val: m.group(1) + v + m.group(2), pre)
    return pre.replace("- Resume}", f"- {doc_title}}}")


def _sub(a, b, c, d) -> str:
    return f"\\resumeSubheading\n  {{{esc(a)}}}{{{esc(b)}}}\n  {{{esc(c)}}}{{{esc(d)}}}\n"


def _plain_item(text_tex: str) -> str:
    return f"    \\footnotesize{{\\item{{\n    {text_tex}\n    }}}}"


def render_resume(doc: dict, knobs: dict | None = None, template_path: str = "") -> str:
    """Mirrors the owner's .tex line-for-line (whitespace matters to LaTeX spacing).
    doc: {contact, headline_title, headline_skills[], education[], skill_lines[{label,items}], sections:[{name, entries:[...]}]}"""
    k = {"itemgap": "3.8pt", "secbefore": "6pt", **(knobs or {})}
    c = doc["contact"]
    pre = owner_preamble(template_path, k) or PREAMBLE % {"name": esc(c.get("name", "")), "doc": "Resume", **k}
    hl = rf"\textbf{{{esc(doc['headline_title'])}}}"
    if doc.get("headline_skills"):
        hl += r" \enspace|\enspace " + esc(", ".join(doc["headline_skills"]))
    out = [pre.rstrip() + "\n", "\\begin{document}\n", header(c, hl), "%----------EDUCATION----------\n\\section{Education}\n"]
    for e in doc["education"]:
        out.append(_sub(e["school"], e.get("location", ""), e["degree"], e.get("dates", "")))
        if e.get("coursework"):
            out.append("\\begin{itemize}[leftmargin=0.15in, label={}, itemsep=0pt, topsep=1pt]\n" +
                       _plain_item(rf"\textbf{{Relevant Coursework:}} {esc(', '.join(e['coursework']))}") + "\n\\end{itemize}\n\\vspace{-4pt}\n")
    if doc.get("skill_lines"):
        out.append("%----------TECHNICAL SKILLS----------\n\\section{Technical Skills}\n")
        out.append("\\begin{itemize}[leftmargin=0.15in, label={}, itemsep=\\itemgap, topsep=1pt]\n" +
                   "\n".join(_plain_item(rf"\textbf{{{esc(sl['label'])}:}} {esc(', '.join(sl['items']))}") for sl in doc["skill_lines"]) +
                   "\n\\end{itemize}\n\\vspace{-4pt}\n")
    for sec in doc["sections"]:
        if not sec["entries"]:
            continue
        blocks = [f"\\section{{{esc(sec['name'])}}}\n"]
        for e in sec["entries"]:
            blocks.append(_sub(e["title"], e.get("location", ""), e.get("org", ""), e.get("dates", "")) + "\n" +
                          "\\begin{bullets}\n" + "\n".join(f"    \\resumeItem{{{esc(b)}}}" for b in e["bullets"]) + "\n\\end{bullets}\n")
        blocks[-1] += "\\vspace{-4pt}\n"
        out.append("\n".join(blocks))
    out.append("\\end{document}\n")
    return "\n".join(out)


def render_letter(contact: dict, date_str: str, recipient_lines: list[str], paragraphs: list[str], template_path: str = "") -> str:
    pre = owner_preamble(template_path, {}, "Cover Letter") or PREAMBLE % {"name": esc(contact.get("name", "")), "doc": "Cover Letter", "itemgap": "3pt", "secbefore": "6pt"}
    out = [pre,
           r"\begin{document}", header(contact, ""), r"\vspace{14pt}", r"\small", esc(date_str) + r"\\[10pt]"]
    out += [esc(l) + r"\\" for l in recipient_lines]
    out.append(r"\vspace{8pt}")
    out.append("Dear Hiring Team,\\\\[6pt]")
    out += [esc(p) + "\n\n" + r"\vspace{6pt}" for p in paragraphs]
    out.append("Sincerely,\\\\[4pt]" + esc(contact.get("name", "")))
    out.append(r"\end{document}")
    return "\n".join(out) + "\n"


VENDOR = Path(__file__).resolve().parent.parent / "vendor" / "tectonic"


def pdflatex_path() -> str | None:
    for p in (shutil.which("pdflatex"), "/Library/TeX/texbin/pdflatex"):
        if p and Path(p).exists():
            return p
    return None


def _clean_env() -> dict:
    """The compiler gets no keys: only what it needs to find its files. openin_any=p keeps pdfLaTeX inside its own folders."""
    import os
    keep = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "XDG_CACHE_HOME", "FONTCONFIG_PATH", "FONTCONFIG_FILE", "SSL_CERT_FILE", "SSL_CERT_DIR")
    return {**{k: os.environ[k] for k in keep if k in os.environ}, "openin_any": "p", "openout_any": "p"}


def _tectonic() -> tuple[str, dict] | None:
    """Tectonic (bundled for the hosted version): returns (binary, env). The bundled cache holds every LaTeX file the
    resume and cover-letter templates use, so it compiles without downloading; anything missing is fetched on demand."""
    import os
    import platform
    sysname = {"Linux": "linux-x64", "Darwin": "mac"}.get(platform.system(), "")
    src = VENDOR / sysname / "tectonic"
    exe = shutil.which("tectonic") or (str(src) if src.exists() else None)
    if not exe:
        return None
    cache = VENDOR / "cache"
    tmp = Path(tempfile.gettempdir()) / "jr-tectonic"
    if not os.access(VENDOR, os.W_OK) or not os.access(exe, os.X_OK):  # read-only deploy (Vercel): work from /tmp
        if not (tmp / "ready").exists():
            tmp.mkdir(parents=True, exist_ok=True)
            if cache.exists():
                shutil.copytree(cache, tmp / "cache", dirs_exist_ok=True)
            if exe == str(src):
                shutil.copy(src, tmp / "tectonic")
                (tmp / "tectonic").chmod(0o755)
            (tmp / "ready").write_text("1")
        if exe == str(src):
            exe = str(tmp / "tectonic")
        cache = tmp / "cache"
    return exe, {**_clean_env(), "TECTONIC_CACHE_DIR": str(cache)}


def compiler_name() -> str | None:
    return "pdflatex" if pdflatex_path() else ("tectonic" if _tectonic() else None)


_PDFTEX_ONLY = re.compile(r"^(\\input\{glyphtounicode\}|\\pdfgentounicode=1)", re.M)


def compile_tex(tex: str, out_pdf: Path) -> tuple[bool, str]:
    """pdfLaTeX when installed (your Mac), else the bundled Tectonic (XeTeX engine; the two pdfTeX-only lines of the
    template are skipped there, the output is otherwise the same)."""
    from . import tenancy, texguard
    trusted = tenancy.is_owner()
    if not trusted and (bad := texguard.problem(tex)):
        return False, f"On the shared site a resume can't use {bad}. Remove it and compile again."
    exe, tect = pdflatex_path(), None
    if not exe:
        tect = _tectonic()
        if not tect:
            return False, "No LaTeX compiler found (install BasicTeX or MacTeX). The .tex is saved; you can compile it in Overleaf."
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "doc.tex"
        if tect:
            src.write_text(_PDFTEX_ONLY.sub(lambda m: r"\ifdefined\pdfgentounicode" + m.group(1) + r"\fi", tex))
            r = subprocess.run([tect[0], "-X", "compile", "--untrusted", "doc.tex"], cwd=td, env=tect[1], capture_output=True, text=True, timeout=240 if trusted else 60)  # noqa: S603 - fixed args, our own binary
            out = r.stdout + r.stderr
        else:
            src.write_text(tex)
            r = subprocess.run([exe, "-interaction=nonstopmode", "-halt-on-error", "-no-shell-escape", "doc.tex"], cwd=td, env=_clean_env(), capture_output=True, text=True, timeout=120)  # noqa: S603 - fixed args, pdflatex found on PATH
            out = r.stdout
        pdf = Path(td) / "doc.pdf"
        if r.returncode != 0 or not pdf.exists():
            err = "\n".join(l for l in out.splitlines() if l.startswith("!") or "rror" in l)[:800]
            return False, err or "LaTeX compile failed"
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(pdf, out_pdf)
    return True, "ok"


def check_pdf(pdf: Path, expect_name: str = "", owner_script: str = "") -> dict:
    """Built-in checks: 1 page, page fill 97–100%, clean text layer. Plus the owner's check_resume.py if configured."""
    from pypdf import PdfReader

    rd = PdfReader(str(pdf))
    res = {"pages": len(rd.pages), "issues": []}
    if len(rd.pages) != 1:
        res["issues"].append(f"{len(rd.pages)} pages (must be 1)")
    page = rd.pages[0]
    ys = []

    def visit(text, cm, tm, font, size):
        if text and text.strip():
            ys.append(tm[5] * cm[3] + cm[5] if cm else tm[5])

    txt = page.extract_text(visitor_text=visit) or ""
    h = float(page.mediabox.height)
    top_margin, bottom_margin = 0.30 * 72, 0.30 * 72
    if ys:
        lowest = min(y for y in ys if y > 0) if any(y > 0 for y in ys) else 0
        fill = (h - top_margin - lowest) / (h - top_margin - bottom_margin)
        res["fill_pct"] = round(100 * min(fill, 1.2), 1)
        if len(rd.pages) == 1 and fill < 0.965:  # built-in estimate reads ~0.3% low; owner script is authoritative
            res["issues"].append(f"page only {res['fill_pct']}% full (target 97–100%)")
    if "(cid:" in txt or "�" in txt:
        res["issues"].append("text layer has unmapped glyphs")
    if expect_name and expect_name.split()[0] not in txt:
        res["issues"].append("name not found in text layer")
    res["text_chars"] = len(txt)
    from . import runtime, tenancy
    if owner_script and not runtime.CLOUD and tenancy.is_owner() and Path(owner_script).is_file():  # runs a program: your own Mac only
        r = subprocess.run([sys.executable, owner_script, str(pdf)], capture_output=True, text=True, timeout=120)  # noqa: S603 - your own checker script from Settings
        res["owner_check"] = {"exit": r.returncode, "output": (r.stdout + r.stderr)[-1500:]}
        if r.returncode != 0:
            res["issues"].append("check_resume.py reported problems")
    res["ok"] = not res["issues"]
    return res


def short_last_lines(bullets: list[str], chars_per_line: int = 118, min_tail: int = 14) -> list[str]:
    """Estimate bullets whose final wrapped line is only a word or two (widows)."""
    bad = []
    for b in bullets:
        n = len(b)
        if n > chars_per_line and 0 < (n % chars_per_line) < min_tail:
            bad.append(b)
    return bad
