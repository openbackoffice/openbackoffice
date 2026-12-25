"""What a recording's consent SAYS, word for word (INTERVIEW-1, Baustein A).

Until INTERVIEW-1 the consent was a checkbox and a time stamp: "All
participants consented to this recording." An interview needs more, because
the operator’s decision of 2026-10-17 is that *consent to the interview is consent to
publication*, with the interviewee reading the draft first. A checkbox that
says "recording" cannot carry that, so the SENTENCE is stored with the moment
it was ticked, and the stored sentence is the one the screen showed.

WHY THE CLIENT SENDS THE TEXT AND THE SERVER CHECKS IT
------------------------------------------------------
The recorder works without a network (MEET-1): the box is ticked in the
browser, the row is created on the server only after the upload, possibly
hours later. So the browser has to keep the sentence it showed, and send it.
The server accepts only a sentence from `KNOWN_TEXTS`: a client cannot store a
consent nobody was shown. A changed wording is a NEW entry here, never an edit
of an old one — a recording still waiting in a browser's IndexedDB carries the
old sentence and must still be accepted with it.

`frontend/src/lib/meetingConsent.ts` holds the same sentences;
`tests/test_interview.py::test_consent_texts_match_the_frontend` reads both.
"""
from __future__ import annotations

#: The ordinary recording, as it read since MEET-1.
RECORDING_V1 = "All participants consented to this recording."

#: An interview (INTERVIEW-1). Read out at the start, so the recording itself
#: begins with what was agreed.
INTERVIEW_V1 = (
    "All participants consented to this recording. The interviewee agreed that it may be "
    "published as an article, after they have read and approved the draft."
)

RECORDING_TEXTS: frozenset[str] = frozenset({RECORDING_V1})
INTERVIEW_TEXTS: frozenset[str] = frozenset({INTERVIEW_V1})
KNOWN_TEXTS: frozenset[str] = RECORDING_TEXTS | INTERVIEW_TEXTS


def check(text: str | None, *, interview: bool) -> str | None:
    """The text to store, or ValueError with the reason.

    An ordinary recording may come without a text (a client from before
    INTERVIEW-1); an interview may not — its consent IS the text.
    """
    if text is None or not text.strip():
        if interview:
            raise ValueError("An interview needs the consent sentence that was shown.")
        return None
    value = text.strip()
    allowed = INTERVIEW_TEXTS if interview else RECORDING_TEXTS
    if value not in allowed:
        raise ValueError("This consent sentence is not one the recorder shows.")
    return value
