"""The quote check (INTERVIEW-1, Baustein D): the CODE checks, not the model.

WHY THIS EXISTS
---------------
A quote in an interview article stands under a real name on a public page. A
smoothed or invented one is the most expensive mistake this feature can make,
and "copy the quotes exactly" in a prompt is a request, not a control
(`docs/ai-routing.md` §4b). So the model is asked for a list of the quotes it
used, and this module checks every quote IN THE ARTICLE against the transcript —
including the ones the model did not list and the ones the operator typed or edited
afterwards.

WHAT COUNTS AS A QUOTE
----------------------
Found in the article text by the code, never taken from the model's list:

  * a span in double quotation marks (“…”, „…“, "…", «…», »…«) of at least
    `MIN_QUOTE_WORDS` words. Shorter spans are names of things ("the “Map of
    Africa”", three words, measured on the magazine pages), not speech. Single
    quotes are not searched: they are apostrophes far more often than quotation
    marks. A shorter quote that IS speech ("“Never,” he said") goes unchecked;
    the floor is the price of not turning every place name red.
  * in the Q&A form, every answer paragraph — one that starts with the
    interviewee's name in bold (`**Name:**`). An answer is the person's words
    whether or not anyone typed quotation marks around them.

WHAT IS CHECKED, AND AGAINST WHAT
---------------------------------
  * English interview → the article wording itself. It is what will be
    published, so it is the text that has to have been said.
  * German interview, English article → the ORIGINAL wording from the quote
    list (what the model says was said). The article wording is a translation;
    the editor shows both, and the translation is a person's judgement.

Checked against the transcript as tokens with a speaker and a time each, with
the off-the-record stretches still IN the stream but flagged. That is what lets
the check say "this was said, but off the record" — a quote from there is red
and cannot be confirmed away, because a confirmation means "I listened, this was
said", and here being said is exactly the problem.

THE TOLERANCE IS ZERO WORDS, AND THAT IS THE REASONED CHOICE
-------------------------------------------------------------
Normalised away: case, punctuation, quotation marks and dashes, runs of
whitespace, and filler sounds (`FILLER_WORDS`) — whisper writes "äh" and a quote
leaves it out, and that difference carries no meaning. An omission marked "…"
and an editorial insertion in square brackets are honoured: the quote is split
there, and each fragment has to be found, in order, close together
(`MAX_FRAGMENT_GAP` tokens).

NOT normalised away: any word. The failure this feature exists against is
mostly ONE word — a dropped "nicht", a "never" for "rarely" — so any word
tolerance admits exactly the edit that turns a quote into its opposite. The
price is that a quote the model tidied (a whisper typo corrected, a word
swapped) comes back red, and clearing it costs one listen and one click. That is
cheap against a misquotation under a real name.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable, Optional

#: Fewer words than this in quotation marks is a name, not speech. Four,
#: because three-word names are common here ("Map of Africa", "Garden Route
#: Trail") and a quote that matters is rarely shorter than four words.
MIN_QUOTE_WORDS = 4

#: Sounds whisper transcribes and a quote leaves out. ⚠️ Not "er": in German it
#: is the pronoun "he", and removing it would make "er hat es nie gesagt" match
#: "hat es nie gesagt".
FILLER_WORDS: frozenset[str] = frozenset(
    {"äh", "ähm", "öh", "öhm", "eh", "ehm", "hm", "hmm", "mhm", "uh", "uhm", "um", "umm", "erm"}
)

#: How far apart (in tokens) two fragments of one quote may be, after an
#: omission "…". About forty seconds of speech: an omission shortens a
#: sentence, it does not join two answers given ten minutes apart.
MAX_FRAGMENT_GAP = 120

#: The status of one quote. `REDS` blocks the reading copy, the export and the
#: push; of those, `UNCONFIRMABLE` cannot be cleared by a person.
VERIFIED = "verified"
CONFIRMED = "confirmed"
NOT_FOUND = "not_found"
OTHER_SPEAKER = "other_speaker"
OFF_RECORD = "off_record"
NO_ORIGINAL = "no_original"
NO_TRANSCRIPT = "no_transcript"
REDS: frozenset[str] = frozenset({NOT_FOUND, OTHER_SPEAKER, OFF_RECORD, NO_ORIGINAL, NO_TRANSCRIPT})
UNCONFIRMABLE: frozenset[str] = frozenset({OFF_RECORD})

_QUOTE_SPANS = re.compile(
    r"“([^“”\n]+)”"        # “English”
    r"|„([^„“”\n]+)[“”]"   # „Deutsch“
    r"|\"([^\"\n]+)\""     # "straight"
    r"|«([^«»\n]+)»"       # «guillemets»
    r"|»([^«»\n]+)«"       # »German guillemets«
)
_ELLIPSIS_OR_BRACKETS = re.compile(r"…|\.\.\.|\[[^\]]*\]")
_NON_WORD = re.compile(r"[^\w\s]", re.UNICODE)


# ── Normalisation ────────────────────────────────────────────────────────────

def words(text: str) -> list[str]:
    """The comparable words of a text: lowercase, no punctuation, no fillers.

    Apostrophes go too ("don't" → "dont"), on both sides alike, so "dont" in
    the transcript and "don't" in the article are one word.
    """
    flat = unicodedata.normalize("NFKC", text or "").lower().replace("’", "'")
    # Swiss and German spelling are one word ("Füsse" / "Füße"): orthography,
    # not wording, so it may not turn a quote red.
    flat = flat.replace("ß", "ss")
    flat = flat.replace("'", "")
    flat = _NON_WORD.sub(" ", flat)
    return [w for w in flat.split() if w not in FILLER_WORDS]


def normalise(text: str) -> str:
    return " ".join(words(text))


def article_key(text: str) -> str:
    """The identity of a quote's ARTICLE wording. Edited wording → new key."""
    return hashlib.sha256(normalise(text).encode("utf-8")).hexdigest()


def confirmation_hash(article_text: str, original_text: str) -> str:
    """What a confirmation was given for: both wordings, normalised."""
    payload = normalise(article_text) + "\x00" + normalise(original_text)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def fragments(text: str) -> list[list[str]]:
    """A quote cut at its omissions ("…") and editorial insertions ("[…]")."""
    parts = _ELLIPSIS_OR_BRACKETS.split(text or "")
    return [w for w in (words(p) for p in parts) if w]


# ── The quotes in the article ────────────────────────────────────────────────

@dataclass(frozen=True)
class QuoteUnit:
    """One quote as it stands in the article."""

    text: str
    #: "quoted" (in quotation marks) or "answer" (a Q&A answer paragraph).
    kind: str
    #: Character offset in the body — the order the composer lists them in.
    offset: int


#: A paragraph that starts with a bold label: "**a colleague:** …" or
#: "**a colleague**: …".
_BOLD_LABEL = re.compile(r"^\*\*\s*([^*\n:]{1,80}?)\s*(?::\*\*|\*\*\s*:)\s*")


def _is_interviewee_label(label: str, name: str) -> bool:
    """Is this bold label the interviewee, however the model shortened it?

    ⚠️ **Matching the exact name was a hole** (found reading the code, before a
    real Q&A ran): the prompt asks for `**a colleague:**`, and a model that
    writes `**a colleague:**` instead would have made every answer an unchecked
    paragraph — silently, because an answer that is not recognised is not red,
    it is simply not a quote. So any shared name word counts. The price is in
    the safe direction: an interviewer who shares a family name with the
    interviewee has their questions checked as answers, and those come back red.
    """
    label_words = set(words(label))
    name_words = set(words(name))
    return bool(label_words & name_words)


def _answer_text(paragraph: str, name: str) -> Optional[str]:
    match = _BOLD_LABEL.match(paragraph)
    if not match or not _is_interviewee_label(match.group(1), name):
        return None
    return paragraph[match.end():].strip()


def quotes_in_body(body: str, *, form: str, interviewee_name: str) -> list[QuoteUnit]:
    """Every quote in the article, in order, found by the code.

    ⚠️ Found in the TEXT, not taken from the model's list. A quote the model
    forgot to list, or one the operator typed in afterwards, is still a quote on the
    page — and is checked like the others.
    """
    body = body or ""
    units: list[QuoteUnit] = []
    answer_spans: list[tuple[int, int]] = []

    if form == "qa" and interviewee_name.strip():
        offset = 0
        for paragraph in re.split(r"(\n\s*\n)", body):
            stripped = paragraph.strip()
            answer = _answer_text(stripped, interviewee_name)
            if answer is not None:
                if answer:
                    start = offset + paragraph.find(stripped)
                    units.append(QuoteUnit(text=answer, kind="answer", offset=start))
                    answer_spans.append((offset, offset + len(paragraph)))
            offset += len(paragraph)

    for match in _QUOTE_SPANS.finditer(body):
        inner = next(g for g in match.groups() if g is not None).strip()
        if len(words(inner)) < MIN_QUOTE_WORDS:
            continue
        # Inside an answer the whole answer is already the quote.
        if any(start <= match.start() < end for start, end in answer_spans):
            continue
        units.append(QuoteUnit(text=inner, kind="quoted", offset=match.start()))

    units.sort(key=lambda u: u.offset)
    return units


# ── The transcript as a searchable stream ────────────────────────────────────

@dataclass(frozen=True)
class Token:
    word: str
    seconds: int
    speaker: Optional[int]
    off_record: bool
    #: Index of the segment the word came from, for the context line.
    segment: int = 0
    #: That segment's text as transcribed.
    segment_text: str = ""


@dataclass(frozen=True)
class OffRecordRange:
    start_seconds: int
    end_seconds: int


def parse_off_record(raw: str) -> list[OffRecordRange]:
    """The stored ranges, tolerant of a malformed column (it reads as none)."""
    try:
        items = json.loads(raw or "[]")
    except ValueError:
        return []
    ranges: list[OffRecordRange] = []
    for item in items if isinstance(items, list) else []:
        try:
            start, end = int(item["start_seconds"]), int(item["end_seconds"])
        except (KeyError, TypeError, ValueError):
            continue
        if end > start >= 0:
            ranges.append(OffRecordRange(start, end))
    return sorted(ranges, key=lambda r: r.start_seconds)


def off_record_signature(ranges: Iterable[OffRecordRange]) -> str:
    """What the off-the-record marking looked like, as one comparable value."""
    payload = ";".join(f"{r.start_seconds}-{r.end_seconds}" for r in sorted(
        ranges, key=lambda r: (r.start_seconds, r.end_seconds)))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def segment_is_off_record(segment: dict, ranges: list[OffRecordRange]) -> bool:
    """A segment touching a range at all is off the record.

    ⚠️ Overlap, not "starts inside": a whisper line is ~5 seconds, and a range
    drawn from 12:03 must also take the line that started at 12:01 and ran into
    it. Leaving out two seconds too much costs a sentence of article; leaving
    them in costs the thing the person asked not to be written.
    """
    start = int(segment["start"])
    end = max(int(segment.get("end", start)), start + 1)
    return any(start < r.end_seconds and end > r.start_seconds for r in ranges)


def token_stream(segments: list[dict], ranges: list[OffRecordRange]) -> list[Token]:
    stream: list[Token] = []
    for index, segment in enumerate(segments):
        off = segment_is_off_record(segment, ranges)
        text = segment.get("text", "")
        for word in words(text):
            stream.append(Token(word, int(segment["start"]), segment.get("speaker"), off,
                                index, text))
    return stream


def context_of(match: "Match", stream: list[Token]) -> str:
    """What was said around the quote: its segments, and the one before.

    ⚠️ **The check cannot see a quote taken out of context**, and this is the
    honest half of that. "I don't think we will close the farm" contains "we
    will close the farm" word for word; a substring check verifies it. The
    composer shows this line beside every quote, so the person reading the
    list sees the sentence the words came from without first having to listen.
    """
    first, last = stream[match.start].segment, stream[match.end - 1].segment
    texts: dict[int, str] = {}
    for token in stream:
        if first - 1 <= token.segment <= last and not token.off_record:
            texts.setdefault(token.segment, token.segment_text)
    return " ".join(texts[i] for i in sorted(texts)).strip()


def on_record_segments(segments: list[dict], ranges: list[OffRecordRange]) -> list[list[dict]]:
    """The segments the article may be written from, as contiguous runs.

    Runs rather than one list so the prompt can say "a part was left out here"
    at each cut: two answers glued together across a removed stretch would read
    to the model as one thought.
    """
    runs: list[list[dict]] = []
    current: list[dict] = []
    for segment in segments:
        if segment_is_off_record(segment, ranges):
            if current:
                runs.append(current)
                current = []
            continue
        current.append(segment)
    if current:
        runs.append(current)
    return runs


# ── Finding a quote ──────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Match:
    start: int
    end: int  # exclusive, token index

    def tokens(self, stream: list[Token]) -> list[Token]:
        return stream[self.start:self.end]


def _find_all(needle: list[str], hay: list[str], start: int = 0, stop: Optional[int] = None) -> list[int]:
    """Every index where `needle` occurs in `hay[start:stop]`, as a token run."""
    stop = len(hay) if stop is None else min(stop, len(hay))
    n = len(needle)
    if n == 0:
        return []
    first = needle[0]
    hits: list[int] = []
    i = start
    while i <= stop - n:
        try:
            i = hay.index(first, i, stop - n + 1)
        except ValueError:
            break
        if hay[i:i + n] == needle:
            hits.append(i)
        i += 1
    return hits


def find_matches(quote: str, stream: list[Token]) -> list[Match]:
    """Every place the quote was said, fragment by fragment, in order."""
    parts = fragments(quote)
    if not parts:
        return []
    hay = [t.word for t in stream]
    matches: list[Match] = []
    for begin in _find_all(parts[0], hay):
        end = begin + len(parts[0])
        ok = True
        for part in parts[1:]:
            nxt = _find_all(part, hay, end, end + MAX_FRAGMENT_GAP + len(part))
            if not nxt:
                ok = False
                break
            end = nxt[0] + len(part)
        if ok:
            matches.append(Match(begin, end))
    return matches


@dataclass
class QuoteCheck:
    status: str
    #: Where it was said (or, when not found, where the model said to listen).
    at_seconds: Optional[int] = None
    #: A sentence for the composer, in the case the status alone does not say.
    detail: str = ""
    speakers: list[int] = field(default_factory=list)
    #: The transcript around the match (`context_of`). Empty when not found —
    #: and never text from off the record.
    context: str = ""


def check_text(
    text: str,
    stream: list[Token],
    *,
    interviewee_speaker: int,
    hint_seconds: Optional[int] = None,
) -> QuoteCheck:
    """Was this said, by the interviewee, on the record?"""
    if not stream:
        return QuoteCheck(NO_TRANSCRIPT, hint_seconds, "There is no transcript to check against.")
    matches = find_matches(text, stream)
    if not matches:
        return QuoteCheck(
            NOT_FOUND, hint_seconds,
            "These words are not in the transcript. Listen at the time given and confirm, or "
            "correct the quote.",
        )

    def grade(m: Match) -> tuple[int, int]:
        toks = m.tokens(stream)
        off = any(t.off_record for t in toks)
        other = any(t.speaker != interviewee_speaker for t in toks)
        # Clean first, then said by someone else on the record, then off the
        # record. Among equals, the one nearest the model's time hint.
        rank = 0 if not off and not other else (1 if not off else 2)
        distance = abs(toks[0].seconds - hint_seconds) if hint_seconds is not None else 0
        return rank, distance

    best = min(matches, key=grade)
    toks = best.tokens(stream)
    at = toks[0].seconds
    speakers = sorted({t.speaker for t in toks if t.speaker is not None})
    if any(t.off_record for t in toks):
        return QuoteCheck(
            OFF_RECORD, at,
            "This was said off the record. It cannot be published; take it out of the article.",
            speakers,
        )
    context = context_of(best, stream)
    if any(t.speaker != interviewee_speaker for t in toks):
        return QuoteCheck(
            OTHER_SPEAKER, at,
            "Found in the transcript, but the voice separation gives it (partly) to another "
            "speaker. Listen and confirm if it was the interviewee.",
            speakers, context,
        )
    return QuoteCheck(VERIFIED, at, "", speakers, context)


# ── One quote in the article, with everything a person needs ─────────────────

@dataclass
class QuoteRow:
    """The stored half: what the model or a person said about one quote."""

    article_text: str
    original_text: str = ""
    hint_seconds: Optional[int] = None
    confirmed_kind: Optional[str] = None
    confirmed_hash: Optional[str] = None
    confirmed_by_user_id: Optional[int] = None
    confirmed_at: Optional[object] = None


@dataclass
class QuoteReport:
    unit: QuoteUnit
    article_key: str
    original_text: str
    checked_text: str
    check: QuoteCheck
    #: The check's own verdict, before any confirmation is applied.
    raw_status: str
    status: str
    confirmed_kind: Optional[str] = None
    confirmed_by_user_id: Optional[int] = None
    confirmed_at: Optional[object] = None

    @property
    def red(self) -> bool:
        return self.status in REDS


def report(
    body: str,
    *,
    form: str,
    interviewee_name: str,
    interviewee_speaker: int,
    spoken_language: str,
    stream: list[Token],
    rows: dict[str, QuoteRow],
) -> list[QuoteReport]:
    """The state of every quote in the article, recomputed now.

    ⚠️ **Nothing here is cached and nothing is stored.** A quote's check is a
    function of the CURRENT article text, the current transcript and the current
    off-the-record marking, so an edit to any of the three re-checks it. A
    stored "verified" flag would be the column that looks trustworthy after the
    thing it described has changed.
    """
    reports: list[QuoteReport] = []
    for unit in quotes_in_body(body, form=form, interviewee_name=interviewee_name):
        key = article_key(unit.text)
        row = rows.get(key)
        original = (row.original_text if row else "") or ""
        hint = row.hint_seconds if row else None
        if spoken_language == "de":
            checked = original
            if not checked.strip():
                check = QuoteCheck(
                    NO_ORIGINAL, hint,
                    "This is a German interview: the quote needs its German original to be "
                    "checked. Add it, or listen and confirm.",
                )
            else:
                check = check_text(checked, stream, interviewee_speaker=interviewee_speaker,
                                   hint_seconds=hint)
        else:
            checked = unit.text
            check = check_text(checked, stream, interviewee_speaker=interviewee_speaker,
                               hint_seconds=hint)

        status = check.status
        confirmed = (
            row is not None
            and row.confirmed_kind is not None
            and row.confirmed_hash == confirmation_hash(unit.text, original)
        )
        if confirmed and status in REDS and status not in UNCONFIRMABLE:
            status = CONFIRMED
        reports.append(QuoteReport(
            unit=unit,
            article_key=key,
            original_text=original,
            checked_text=checked,
            check=check,
            raw_status=check.status,
            status=status,
            confirmed_kind=row.confirmed_kind if confirmed else None,
            confirmed_by_user_id=row.confirmed_by_user_id if confirmed else None,
            confirmed_at=row.confirmed_at if confirmed else None,
        ))
    return reports
