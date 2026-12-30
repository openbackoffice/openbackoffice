"""What the team teaches the assistant: recognising it, and finding it again (LEARN-1, D201).

Everything here is CODE over text; no model takes part. That is deliberate
twice over. A sentence that will be told to the whole team is stored as typed,
never as a model understood it. And whether a stored sentence belongs to a
question is a comparison of words, which can be tested, not a judgement.

    parse       is this message teaching, and what kind?
    readable    may this user see that row? (company, modules, personal)
    recall      which rows belong to a question
    respellings the other names of a thing, from the alias rows

`teaching.py` holds the conversation and the database half.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable, Optional

from app.core.permissions import Permissions
from app.models.assistant_learning import AssistantLearning
from app.services.bot_assistant import capabilities as caps
from app.services.question_words import content_words, fold

MAX_FACTS = 5
MAX_SOURCES = 2
MAX_QUESTIONS = 20


# ── recognising ────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Teach:
    #: remember | correct | source | choose | forget
    kind: str
    body: str = ""
    #: What the user called the place ("mail", "person", "company", "kb"), or "".
    hint: str = ""
    number: int = 0


_POLITE = r"^(?:(?:bitte|please|ok|okay|und|and)[\s,:]+)*"
_REMEMBER = re.compile(
    _POLITE + r"(?:merke?\s+dir|merke(?=\s*[:,])|remember(?=\s+that\b|\s*[:,])|note(?=\s+that\b)|"
    r"(?:fürs|für\s+das)\s+nächste\s+mal(?=\s*[:,])|for\s+next\s+time(?=\s*[:,]))"
    r"[\s,:]*(?:bitte[\s,:]+)?(?:(?:dass|that)\s+)?(?P<body>.*)$", re.I | re.S)
_WRONG = re.compile(
    _POLITE + r"(?:(?:nein|no)[\s,.:!]+)?"
    r"(?:(?:das|es|this|that|it)\s+(?:stimmt\s+(?:so\s+)?nicht|(?:ist|war)\s+(?:falsch|nicht\s+(?:richtig|korrekt|wahr))|"
    r"(?:is|was)\s+(?:wrong|not\s+(?:right|correct|true)|incorrect))|that'?s\s+(?:wrong|not\s+(?:right|correct|true)|incorrect)|"
    r"stimmt\s+(?:so\s+)?nicht|falsch(?=\s*(?:[.,:;!]|$))|wrong(?=\s*(?:[.,:;!]|$)))"
    r"(?=[\s.,:;!]|$)[\s.,:;!]*(?P<body>.*)$", re.I | re.S)
_RIGHT = re.compile(
    _POLITE + r"(?:(?:richtig|korrekt)\s+(?:ist|wäre)|(?:die\s+)?richtige\s+antwort(?:\s+ist)?|"
    r"(?:the\s+)?(?:right|correct)\s+(?:answer\s+)?is|(?:the\s+)?(?:right|correct)\s+answer(?=\s*:)|sondern)"
    r"[\s,:]+(?P<body>.+)$", re.I | re.S)
_SOURCE = re.compile(
    _POLITE + r"(?:(?:quelle|source)\s*:|siehe\b|"
    r"(?:(?:das|es|die\s+(?:info|information|antwort))\s+)?(?:steht|stünde|findest\s+du(?:\s+(?:das|es))?|"
    r"findet\s+(?:man|sich)(?:\s+(?:das|es))?)(?=\s+(?:doch\s+)?(?:in|im|unter|bei|beim|auf)\b)|"
    r"(?:schau|guck)e?(?:\s+(?:mal|bitte|doch|nach))*(?=\s+(?:in|im|unter|bei|beim|auf)\b)|"
    r"(?:it|that|this)(?:'s|\s+is|\s+stands)(?:\s+written)?(?=\s+in\b)|(?:it|that)\s+says\s+so(?=\s+in\b)|"
    r"(?:you(?:'ll|\s+will|\s+can)?\s+)?find\s+(?:it|that)(?=\s+(?:in|under)\b)|look(?=\s+(?:in|under)\b))"
    r"\s*(?P<body>.+)$", re.I | re.S)
_FORGET = re.compile(
    _POLITE + r"(?:vergiss|forget)\s+(?:das|es|dies|that|it|this)(?:\s+(?:wieder|bitte|again|please))*\s*[.!]*$", re.I)
_CHOOSE = re.compile(r"^(?:nr\.?|nummer|number|no\.?|#)?\s*(\d{1,2})\s*[.)!]?$", re.I)

#: What the user calls the place. The word is dropped from the name.
_PLACES = (
    ("mail", r"(?:e-?mails?|mail|nachricht|message)"),
    ("person", r"(?:kontakt(?:karte|eintrag)?|contact|person)"),
    ("company", r"(?:firma|firmeneintrag|company)"),
    ("kb", r"(?:dokument|datei|document|file|ordner|folder|pdf|knowledge\s+base|wissensdatenbank)"),
)
_LEADING = r"^(?:doch\s+|mal\s+)?(?:(?:in|im|unter|bei|beim|auf|under|at)\s+)?(?:(?:der|die|das|dem|den|the|a|an|einem|einer)\s+)?"


def _tidy(text: str) -> str:
    return " ".join((text or "").split()).strip(" \t.,;:!-–\"'„“”«»")


def parse(text: str) -> Optional[Teach]:
    """What the message teaches, or None. A question never teaches."""
    said = " ".join((text or "").split())
    if not said or said.endswith("?"):
        return None
    if _FORGET.match(said):
        return Teach("forget")
    m = _CHOOSE.match(said)
    if m:
        return Teach("choose", number=int(m.group(1)))
    m = _REMEMBER.match(said)
    if m:
        return Teach("remember", _tidy(m.group("body")))
    m = _WRONG.match(said)
    if m:
        rest = m.group("body").strip()
        # "Wrong, it's in the lease" names the place, not the answer.
        source = _SOURCE.match(rest)
        if source:
            return _source(source.group("body"))
        right = _RIGHT.match(rest)
        return Teach("correct", _tidy(right.group("body") if right else rest))
    m = _RIGHT.match(said)
    if m:
        return Teach("correct", _tidy(m.group("body")))
    m = _SOURCE.match(said)
    return _source(m.group("body")) if m else None


def _source(body: str) -> Teach:
    name = _tidy(re.sub(_LEADING, "", _tidy(body), flags=re.I))
    for hint, word in _PLACES:
        # "in the mail from Tobias", "im Dokument Hausordnung", "Kontakt Mira"
        m = re.match(rf"^{word}\b[\s:]*(?:(?:von|vom|from|namens|called|zu|zum|about|über|mit)\s+)?(.+)$", name, re.I)
        if m:
            return Teach("source", _tidy(m.group(1)), hint=hint)
    return Teach("source", name)


_ALIASES = tuple(re.compile(p, re.I) for p in (
    r"^(.+?)\s+(?:heißt|heisst|nennen\s+wir|nennt\s+man)\s+(?:(?:bei\s+uns|hier)\s+)?auch\s+(.+)$",
    r"^(.+?),?\s+(?:wird\s+)?auch\s+(.+?)\s+genannt(?:\s+wird)?$",
    r"^(.+?)\s+(?:ist|sind)\s+(?:dasselbe|das\s+gleiche|das\s+selbe|derselbe|dieselbe)\s+wie\s+(.+)$",
    r"^(.+?)\s+(?:und|and)\s+(.+?)\s+(?:sind|are)\s+(?:dasselbe|das\s+gleiche|the\s+same(?:\s+thing)?)$",
    r"^(.+?)\s+(?:is|are)\s+(?:also\s+(?:called|known\s+as)|the\s+same\s+as)\s+(.+)$",
    r"^(.+?)\s+=\s+(.+)$",
))


def alias_names(text: str) -> list[str]:
    """Two names for one thing, or []. "Rent = 4500" is a fact, not a name."""
    for rx in _ALIASES:
        m = rx.match(_tidy(text))
        if not m:
            continue
        names = [_tidy(re.sub(r"^(?:der|die|das|dem|den|the|unser|unsere|our)\s+", "", _tidy(n), flags=re.I))
                 for n in m.groups()]
        if all(1 <= len(n.split()) <= 5 and re.search(r"[^\W\d_]{2,}", n) and content_words(n) for n in names) \
                and fold(names[0]) != fold(names[1]):
            return names
    return []


# ── who may see it ─────────────────────────────────────────────────────────

#: Words by which a sentence belongs to a module that not everybody holds: word
#: beginnings, and whole phrases where there is a space. Pay and bank details
#: are what hurts in front of the wrong reader, so the lists err on the closed
#: side: too narrow is one edit on the Knowledge page, too wide is a leak. NOT
#: the capabilities' keywords, which are made for questions: "leave" and
#: "ferien" there would file "leave the key" and "Ferienhaus" under Staff.
_MODULE_WORDS = {
    "staff": ("lohn", "löhn", "gehalt", "gehält", "verdien", "salar", "payslip", "wage", "earns", "earning",
              "krank", "sick", "urlaub", "abwesen", "absence", "kündig", "gekündigt", "dismiss", "arztzeugnis",
              "13th cheque", "disziplin", "disciplin", "abmahn", "annual leave"),
    "finance": ("rechnung", "invoice", "iban", "bankkonto", "kontonummer", "kontostand", "bank account",
                "account number", "umsatz", "gewinn", "revenue", "profit", "kredit", "darlehen", "loan",
                "schuld", "owes", "outstanding"),
    "rentals": ("gast", "gäst", "guest", "buchung", "booking", "anreise", "belegung"),
}
#: Whole words only: "Ferien" is an absence, "Ferienhaus" a building.
_MODULE_EXACT = {"staff": frozenset(("ferien",))}


def modules_for(text: str) -> list[str]:
    """The guarded modules a sentence belongs to, by its words."""
    low = " ".join((text or "").lower().split())
    said = re.findall(r"[\w-]+", low)
    return sorted(m for m, stems in _MODULE_WORDS.items()
                  if any(s in low if " " in s else any(w.startswith(s) for w in said) for s in stems)
                  or _MODULE_EXACT.get(m, frozenset()) & set(said))


def plan_modules(plan: Optional[list]) -> list[str]:
    """The modules an answered question was read from: a correction of it is
    about the same data. The code's own fallback search says nothing about the
    subject, so it does not count."""
    out = set()
    for s in plan or []:
        cap = caps.BY_KEY.get(s.get("capability") or "")
        if cap is not None and cap.module != caps.ANY_MODULE and not s.get("fallback"):
            out.add(cap.module)
    return sorted(out)


TARGET_MODULES = {"kb": "knowledge", "person": "contacts", "company": "contacts", "mail": "mail"}


def readable(row: AssistantLearning, perms: Permissions) -> bool:
    """Both axes and the personal mark. Every reader goes through here."""
    if row.tenant_id not in perms.tenant_ids:
        return False
    if row.personal and row.user_id != perms.user_id:
        return False
    return all(perms.has(m) for m in row.modules or [])


# ── finding it again ───────────────────────────────────────────────────────

@lru_cache(maxsize=50_000)
def _same(a: str, b: str) -> bool:
    """One word meant by both: equal, one inside a longer one ("Vertrag" in
    "Mietvertrag"), or spelt differently ("Brandaur", "Brandauer")."""
    if a == b:
        return True
    if a.isdigit() or b.isdigit() or min(len(a), len(b)) < 4:
        return False
    short, long = sorted((a, b), key=len)
    if len(short) >= 5 and short in long:
        return True
    return caps.alike(a, b) >= caps.FUZZY_MIN


def _numbered(text: str) -> dict[str, set[str]]:
    """"Cottage 2" as {"cottage": {"2"}}: things that differ by a number only."""
    out: dict[str, set[str]] = {}
    for word, n in re.findall(r"([^\W\d_]{3,})\s*(?:nr\.?\s*|no\.?\s*)?(\d{1,3}[a-z]?)\b", fold(text)):
        if content_words(word):
            out.setdefault(word, set()).add(n)
    return out


def _another_one(question: str, learned: str) -> bool:
    """The question is about Cottage 2 and the sentence about Cottage 3 only."""
    asked, known = _numbered(question), _numbered(learned)
    return any(_same(w, k) and not (asked[w] & known[k]) for w in asked for k in known)


def _coverage(asked: list[str], known: list[str]) -> tuple[int, float, float]:
    """(words of the question that hit, their share, share of the known side)."""
    hits = [a for a in asked if any(_same(a, k) for k in known)]
    if not any(not h.isdigit() for h in hits):
        return 0, 0.0, 0.0
    back = sum(1 for k in known if any(_same(a, k) for a in asked))
    return len(hits), len(hits) / max(1, len(asked)), back / max(1, len(known))


def _fact_score(asked: list[str], row: AssistantLearning) -> float:
    known = content_words(" ".join([row.text, *map(str, row.questions or [])]))
    hits, share, back = _coverage(asked, known)
    # Generous: a sentence too many costs a line in the prompt, one too few
    # costs the user the thing they taught.
    return share + 0.3 * back if hits and share >= 1 / 3 else 0.0


def _source_score(asked: list[str], row: AssistantLearning) -> float:
    """Stricter than a fact: it sends the assistant to read a whole document."""
    best = 0.0
    for wording in [row.text, *map(str, row.questions or [])]:
        hits, share, back = _coverage(asked, content_words(wording))
        if hits and (share == 1 or back == 1 or (hits >= 2 and max(share, back) >= 0.6)):
            best = max(best, share + 0.3 * back)
    return best


def respellings(text: str, rows: Iterable[AssistantLearning]) -> list[str]:
    """The text with a known name replaced by its other names."""
    out: list[str] = []
    said = content_words(text)
    for row in rows:
        if row.kind != "alias":
            continue
        for name in row.names or []:
            parts = content_words(name)
            if not parts or not all(any(p == w or (not p.isdigit() and caps.alike(p, w) >= caps.FUZZY_MIN)
                                        for w in said) for p in parts):
                continue
            rest = [w for w in re.findall(r"[\w&.-]+", text)
                    if not any(fold(w) == p or caps.alike(p, w) >= caps.FUZZY_MIN for p in parts)]
            for other in row.names:
                if other != name:
                    new = " ".join([*rest, other])
                    if new not in out and fold(new) != fold(text):
                        out.append(new)
    return out[:3]


def recall(question: str, rows: Iterable[AssistantLearning]) -> list[AssistantLearning]:
    """The rows that belong to a question, best first: facts, names, places."""
    rows = list(rows)
    wordings = [question, *respellings(question, rows)]
    scored: list[tuple[float, AssistantLearning]] = []
    for row in rows:
        learned = " ".join([row.text, *map(str, row.questions or [])])
        best = 0.0
        for w in wordings:
            asked = content_words(w)
            if not asked or (row.kind != "alias" and _another_one(w, learned)):
                continue
            best = max(best, _source_score(asked, row) if row.kind == "source" else _fact_score(asked, row))
        if best:
            scored.append((best, row))
    scored.sort(key=lambda sr: (-round(sr[0], 2), -(sr[1].updated_at.timestamp() if sr[1].updated_at else 0)))
    facts = [r for _, r in scored if r.kind != "source"][:MAX_FACTS]
    return facts + [r for _, r in scored if r.kind == "source"][:MAX_SOURCES]
