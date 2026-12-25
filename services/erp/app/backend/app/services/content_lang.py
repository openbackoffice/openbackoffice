"""Which language a piece of article text is in: English or German (BLOG-STREAMLINE).

the operator’s scope sync 2026-11-19: a blog article is written in either language
and the other one is translated. The composer has two tabs; when German lands
in the English tab (the finding on item 292: "Text" was German and was treated
as the English source), the save moves it to the German side.

⚠️ **A heuristic, on purpose, and a cautious one.** No model call for this:
the save path must stay instant and offline, and the two languages are far
apart in their most frequent words. `detect` answers None whenever the text is
short or the evidence thin, and the caller then leaves everything where it
is. A wrong move would put a text into the wrong tab behind the author's back;
not moving is always safe, because the author can see the tabs.
"""
from __future__ import annotations

import re

from app.services import content_sections

#: Frequent function words that are (almost) exclusive to one of the two.
#: "die", "an", "in", "war" and the like are left out on purpose: they occur in
#: both and would only add noise.
_EN = frozenset(
    "the and of to is are was were with that this for from have has had not but "
    "they we our you your it its at by be been which would there their what when "
    "will can just into about after before because very".split()
)
_DE = frozenset(
    "der die das und ist sind nicht mit ein eine einen einem dem den des auch "
    "sich wir unser unsere ich auf für aus bei nach noch wie wird wurde haben "
    "hat hatte zum zur über schon sehr oder aber dass weil wenn dann doch".split()
)
_WORD = re.compile(r"[A-Za-zÄÖÜäöüß]+")
#: Below this many hits for the winner there is not enough text to judge.
MIN_HITS = 4
#: The winner needs at least this many times the loser's hits.
RATIO = 2.0


def detect(text: str) -> str | None:
    """'en', 'de' or None (too little to say, or a mixed text)."""
    prose = content_sections.strip_markers(text or "")
    words = [w.lower() for w in _WORD.findall(prose)]
    en = sum(1 for w in words if w in _EN)
    de = sum(1 for w in words if w in _DE)
    if any(ch in prose for ch in "äöüÄÖÜß"):
        de += 2
    if max(en, de) < MIN_HITS:
        return None
    if de >= en * RATIO:
        return "de"
    if en >= de * RATIO:
        return "en"
    return None
