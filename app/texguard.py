"""What other people's LaTeX may contain on the shared site.

TeX is a programming language: \\input{/any/path} puts a server file into the PDF, and the compiler's own "untrusted" mode
doesn't stop that (tested, see tests/test_security.py). So a document from anyone but the owner may only use commands from a
list of formatting commands, checked right before every compile. The owner's own files aren't limited.
"""
from __future__ import annotations

import re

_WORDS = """
documentclass usepackage begin end newcommand renewcommand newenvironment item par section subsection subsubsection
textbf textit textsc texttt textrm textsf textnormal emph underline uppercase lowercase MakeUppercase MakeLowercase bfseries itshape scshape
mdseries upshape rmfamily sffamily ttfamily normalfont normalsize tiny scriptsize footnotesize small large Large LARGE huge Huge bf it sc rm sf tt em
textbullet textbar textbackslash textasciitilde textasciicircum textsubscript textsuperscript textendash textemdash textquotesingle textperiodcentered
bullet cdot circ vert mid sim times enspace quad qquad hspace vspace hfill vfill fill smallskip medskip bigskip noindent indent newline linebreak
pagebreak newpage clearpage raggedright raggedbottom centering center strut phantom hphantom vphantom mbox makebox hbox vbox vcenter raisebox parbox rule hrule
href url urlstyle hypersetup color textcolor definecolor
labelitemi labelitemii labelitemiii labelenumi labelsep leftmargin itemindent itemsep topsep parsep parskip parindent partopsep baselinestretch linespread
selectfont fontsize setlength addtolength setlist setstretch tabcolsep arraystretch extracolsep arraybackslash textwidth linewidth columnwidth textheight
oddsidemargin evensidemargin topmargin headheight headsep footskip headrulewidth footrulewidth baselineskip
pagestyle thispagestyle fancyhf fancyhead fancyfoot fancypagestyle geometry newgeometry
titleformat titlespacing titlerule titleline thesection hline cline toprule midrule bottomrule multicolumn tabularnewline
faPhone faEnvelope faLinkedin faGithub faGlobe faMapMarker pdfgentounicode today LaTeX TeX ldots dots
itemgap secbefore secafter subgap resumeItem resumeSubheading
""".split()
ALLOWED = frozenset(_WORDS)
ENVS = frozenset("document itemize enumerate description center flushleft flushright tabular tabular* tabularx minipage bullets quote multicols".split())
PACKAGES = frozenset("""geometry fontenc inputenc lmodern enumitem titlesec tabularx hyperref fullpage latexsym marvosym color xcolor verbatim fancyhdr babel
array booktabs ragged2e setspace microtype parskip multicol textcomp charter helvet times mathptmx fontawesome fontawesome5 amsmath amssymb calc cmap""".split())
# Names nobody may (re)define: a definition inside a comment or an unused macro would otherwise make the real command look like the user's own.
RESERVED = re.compile(r"input|include|import|read|write|open|close|file|csname|catcode|code$|scan|special|pic|graphic|movie|font|primitive|expl|direct|lua|shell|"
                      r"immediate|expand|afterassign|aftergroup|token|let|def$|def[^a]|begin|end|use|require|load|class|listing|verbatim|every|output|show|mark|name|cs$|"
                      r"nameuse|string|meaning|detokenize|jobname|usebox|loop|repeat|uccode|lccode|char", re.I)
# Every repeat has an upper limit, so a crafted file can't make the check slow.
_PKG = re.compile(r"\\usepackage\s{0,9}(?:\[[^\]\\]{0,300}\]\s{0,9})?\{([A-Za-z0-9,\-\s]{1,300})\}")
_CLASS = re.compile(r"\\documentclass\s{0,9}(?:\[[^\]\\]{0,300}\]\s{0,9})?\{\s{0,9}(article|extarticle)\s{0,9}\}")
_TOKEN = re.compile(r"\\(?:([A-Za-z@]+)|(.))", re.S)


def problem(tex: str) -> str | None:
    """The first thing in tex that isn't allowed, in words, or None."""
    if len(tex) > 400_000:
        return "the file is too long"
    if "^^" in tex:
        return "^^ codes"
    tex = tex.replace("\\input{glyphtounicode}", " ")
    for word, ok in (("usepackage", _PKG), ("documentclass", _CLASS)):
        if len(re.findall(r"\\" + word + r"(?![A-Za-z@])", tex)) != len(ok.findall(tex)):
            return f"this use of \\{word}"
    for group in _PKG.findall(tex):
        for p in group.split(","):
            if p.strip() and p.strip() not in PACKAGES:
                return f"the package {p.strip()}"
    commands = {n for n in re.findall(r"\\newcommand\*?\s{0,9}(?:\{\s{0,9})?\\([A-Za-z]+)", tex) if not RESERVED.search(n)}
    envs = {n for n in re.findall(r"\\newenvironment\s{0,9}\{([A-Za-z]+)\}", tex) if not RESERVED.search(n)}
    for n in re.findall(r"\\(?:begin|end)(?![A-Za-z@])(?:\s{0,9}\{([A-Za-z]+\*?)\})?", tex):
        if n not in ENVS and n not in envs:
            return f"\\begin{{{n}}}" if n else "this use of \\begin"
    for word, _ in _TOKEN.findall(tex):
        if word and word not in ALLOWED and word not in commands:
            return f"\\{word}"
    return None
