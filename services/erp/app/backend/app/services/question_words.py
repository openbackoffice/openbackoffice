"""The words of a question that carry its subject, and its language.

Shared by the messenger assistant (planner checks, what the team taught it) and
the knowledge base's passage search, so that "which words matter" has one
answer. Moved out of `bot_assistant/pipeline.py` with LEARN-1; the lists were
measured there on the eval set (BOT-1e).

German and English only: every other language works with fewer dropped words,
never with wrong ones.
"""
from __future__ import annotations

import re
from typing import Optional

_WORD = re.compile(r"[\w-]+", re.UNICODE)

#: Words that only say WHEN, never WHAT or WHO (de/en), plus fillers that go
#: with them. A `text` made of these alone narrows nothing.
TIME_WORDS = frozenset("""
    and und or oder the a an der die das den dem in im am an on at for für
    of von vom zum zur bis until from ab this these diese dieser diesen dieses
    next nächste nächsten nächster nächstes kommende kommenden kommender coming
    last letzte letzten letzter past vergangene vergangenen previous vorige
    today heute tomorrow morgen übermorgen yesterday gestern now jetzt tonight
    day days tag tage tagen week weeks woche wochen weekend wochenende month
    months monat monate monaten year years jahr jahre jahren quarter quartal
    monday tuesday wednesday thursday friday saturday sunday montag dienstag
    mittwoch donnerstag freitag samstag sonntag morning afternoon evening
    vormittag nachmittag abend
""".split())

DE = frozenset("""
    wer was wie wann wo welche welcher welches wieviel wieviele warum sind ist hat haben gibt es
    unsere unser uns mir mich ich du und der die das den dem im über noch schon diese dieser
    nächste nächsten kommt kommen schuldet steht stehen muss erledigen danke hallo bitte nicht
    keine kein mit für vom zum heute morgen woche jahr geschrieben weisst weißt
""".split())
EN = frozenset("""
    who what how when where which why are is has have there any our us me i you and the of
    this next arrives arrive owes owe due write wrote did does do today tomorrow week year
    thanks thank hello please not with for about lately
""".split())

#: Words that never name a subject, beyond the lists above. Only for picking
#: what to look for; the language guess does not use them.
_FILLERS = frozenset("""
    ein eine einen einem einer eines des er sie wir ihr sein seine ihre mein meine dein deine man
    auf bei aus nach zu zur bis als auch nur mehr dass ob wenn weil denn da dort hier so sehr viel
    viele hoch gross groß lang lange kann können könnte wird werden wurde wurden war waren sei
    soll sollte darf heisst heißt lautet laut sagt sagen finde finden findet such suche zeig zeige
    welchem welchen wem wen wessen etwas alles alle kannst du denn doch mal eigentlich genau
    a an be been was were will would can could should may might it its he she they we his her their
    my your to by as at from up so than then that those these some all much many long high does say
    says tell show find know whats s t please of in on or if also just more most
""".split())

_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def fold(text: str) -> str:
    """Lower case, umlauts spelt out: "Müller" and "Mueller" are one word."""
    return (text or "").lower().translate(_UMLAUTS)


_STOP = frozenset(fold(w) for w in TIME_WORDS | DE | EN | _FILLERS)


def words(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text or "")]


def content_words(text: str) -> list[str]:
    """The folded words that name what a text is about, in order, once each.
    Numbers count ("Cottage 2"); single letters do not."""
    out: list[str] = []
    for w in re.findall(r"[^\W_]+", fold(text)):
        if w in _STOP or (len(w) < 2 and not w.isdigit()) or w in out:
            continue
        out.append(w)
    return out


def question_language(question: str) -> Optional[str]:
    """"de", "en", or None when the words do not say."""
    ws = words(question)
    de = sum(w in DE for w in ws) + sum(any(ch in w for ch in "äöüß") for w in ws)
    en = sum(w in EN for w in ws)
    if de > en:
        return "de"
    return "en" if en > de else None
