"""Rules the pages keep so they stay usable: readable colours, clear questions, named fields."""
import re

import pytest

from app.config import WEB_DIR

JS = {f: (WEB_DIR / f).read_text() for f in ("app.js", "studio.js")}
CSS = (WEB_DIR / "style.css").read_text()


def _contrast(a: str, b: str) -> float:
    def lum(h):
        v = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = [x / 12.92 if x <= .03928 else ((x + .055) / 1.055) ** 2.4 for x in v]
        return .2126 * r + .7152 * g + .0722 * b
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + .05) / (lo + .05)


@pytest.mark.parametrize("theme", [":root {", ':root[data-theme="dark"] {'])
def test_text_is_readable_in_both_themes(theme):
    block = CSS[CSS.index(theme):]
    c = dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6})", block[:block.index("}")]))
    pairs = [("ink", "bg"), ("muted", "bg"), ("muted", "surface"), ("muted", "surface-2"), ("acc", "surface"), ("acc", "acc-soft"), ("acc-ink", "acc"),
             ("on-tone", "bad"), ("on-tone", "ok"), ("ok", "ok-soft"), ("warn", "warn-soft"), ("bad", "bad-soft"), ("violet", "violet-soft")]
    assert not [(a, b, round(_contrast(c[a], c[b]), 2)) for a, b in pairs if _contrast(c[a], c[b]) < 4.5]


def test_no_browser_popups_whose_buttons_only_say_ok_and_cancel():
    for name, js in JS.items():
        assert not re.findall(r"(?<![\w.])(?:confirm|prompt)\(", js), name


def test_fields_have_names_a_placeholder_is_not_enough():
    bad = []
    for name, js in JS.items():
        for m in re.finditer(r"<(?:input|select|textarea)\b[^>]*", js):
            tag, before = m[0], js[max(0, m.start() - 400):m.start()]
            inside = before.rfind("<label") > before.rfind("</label>")
            named = re.search(r'id="(\w+)"', tag)
            if named and f'for="{named[1]}"' in js:
                continue
            if not inside and "aria-label" not in tag and 'type="hidden"' not in tag:
                bad.append((name, tag[:90]))
    assert not bad, bad
