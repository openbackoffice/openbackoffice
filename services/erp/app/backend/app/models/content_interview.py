"""An article written from a recorded interview (INTERVIEW-1).

the operator, 2026-10-17: *"interviews mit spannenden personen recorden, ein paar
bilder oder videos hinzufügen, dann in einen artikel verwandeln und als
blogbeitrag auf tenant B blog oder ecoresort-the town magazin veröffentlichen."*

The article itself is an ordinary `content_items` row of `kind='interview'`:
the composer edits it, the catalogue lists it, a WordPress push records it
exactly like a blog post. What an interview adds is what this module holds,
and every piece of it exists because quotes appear under a real name on a
public page:

  * **`content_interviews`** — one per article: which recording it was written
    from, who the interviewee is, the form (portrait or Q&A), the target (blog
    or magazine), and the two stamps of the review by the interviewee ("Sent to
    interviewee", "Approved"). The approval carries a hash of the text, so a
    change after it voids it visibly instead of silently.
  * **`content_interview_quotes`** — what the code needs to check a quote and
    what a person decided about one. The CHECK itself is not stored: it is
    recomputed against the transcript every time the article is read
    (`services/interview_quotes.py`), so an edited quote loses its check by
    construction rather than by somebody remembering to clear a flag.

TENANT
------
tenant B, always (scope sync: both targets are tenant B's), whichever company the
recording ran under. `tenant_id` is carried and filtered like on every domain
table; the bridge writes the catalogue company, never the recording's.

NO FOREIGN KEY TO THE RECORDING, ON PURPOSE
-------------------------------------------
`recording_id` is a plain integer, the same shape as
`ContentItem.merged_into_item_id`. A recording is a CRM row a person may
delete — its audio, transcript and minutes in one press — and a cascade from
there must not delete an article the operator has worked on, nor may a foreign key
make that delete fail. Without the recording the quotes can no longer be
checked; `interview_quotes` then says so, it does not pretend.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

#: Portrait = flowing text with quotes; Q&A = the questions and the answers.
#: the operator, scope sync 2026-10-17: chosen per draft.
INTERVIEW_FORMS: tuple[str, ...] = ("portrait", "qa")

#: Where the article goes. Both are tenant B's (scope sync 2026-10-17).
#:   blog      — the WordPress push of BLOG-3, German reading copy by mail (MK-6)
#:   magazine  — a Grav export (zip) the operator uploads by hand; no write to cPanel
INTERVIEW_TARGETS: tuple[str, ...] = ("blog", "magazine")

#: How a red quote can be cleared by a person. Recorded with who and when.
#:   listened    — "I listened to the recording, this is what was said"
#:   not_spoken  — "this is not a quote from the interview" (a saying, a name
#:                 of a thing in quotation marks): it needs no check
QUOTE_CONFIRM_KINDS: tuple[str, ...] = ("listened", "not_spoken")


class ContentInterview(SQLModel, table=True):
    __tablename__ = "content_interviews"
    __table_args__ = (UniqueConstraint("item_id", name="uq_content_interview_item"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    item_id: int = Field(foreign_key="content_items.id", index=True)
    #: No foreign key — see the module docstring.
    recording_id: int = Field(index=True)

    form: str = Field(default="portrait", max_length=16)
    target: str = Field(default="blog", max_length=16)

    #: The speaker number in the transcript (MEET-2) and the name given to it.
    #: The name is copied rather than looked up, so renaming a speaker in the
    #: transcript later does not rename the person an approved article quotes.
    interviewee_speaker: int
    interviewee_name: str = Field(max_length=60)
    #: the operator’s own notes for the article — background, spellings, what to
    #: lead with. Typed by him, so it goes into the prompt OUTSIDE the
    #: transcript fence, labelled as notes. Its own column because the item's
    #: `body` is the article, which a generation replaces.
    notes: str = Field(default="", sa_column=Column(Text, nullable=False, server_default=""))

    # ── Generation ──────────────────────────────────────────────────────
    generated_at: Optional[datetime] = None
    generated_by_user_id: Optional[int] = None
    generated_model: Optional[str] = Field(default=None, max_length=200)
    #: sha256 over the off-the-record ranges as they stood when the text was
    #: written. When the ranges change afterwards the article may contain words
    #: that are now off the record, so export and push are blocked until it is
    #: written again (Baustein B).
    off_record_signature: Optional[str] = Field(default=None, max_length=64)

    # ── Review by the interviewee (Baustein H) ─────────────────────────
    sent_at: Optional[datetime] = None
    sent_by_user_id: Optional[int] = None
    approved_at: Optional[datetime] = None
    approved_by_user_id: Optional[int] = None
    #: sha256 of the published text at the moment of "Approved". The approval
    #: holds only while the current text hashes to the same value.
    approved_hash: Optional[str] = Field(default=None, max_length=64)

    # ── Magazine (Baustein F) ───────────────────────────────────────────
    #: {"slug", "folder_number", "category", "dek", "meta", "hero_credit"}.
    #: JSON rather than six columns: these are the Grav front matter fields
    #: and nothing queries them.
    magazine_json: str = Field(default="{}", sa_column=Column(Text, nullable=False, server_default="{}"))
    #: The German version for the magazine, cached against the English text it
    #: was translated from: {"source_hash", "title", "dek", "meta", "body"}.
    #: Re-exporting an unchanged article must not pay for a second translation.
    german_json: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class ContentInterviewQuote(SQLModel, table=True):
    """What the model said about one quote, and what a person decided about it.

    Keyed by the NORMALISED wording in the article (`article_key`). A quote whose
    wording is edited in the composer is therefore a different key: it no longer
    matches its old row and is checked from scratch — that is the "an edited
    quote loses its check" rule, made structural.
    """

    __tablename__ = "content_interview_quotes"
    __table_args__ = (
        UniqueConstraint("interview_id", "article_key", name="uq_content_interview_quote_key"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    interview_id: int = Field(foreign_key="content_interviews.id", index=True)
    #: sha256 of the normalised article wording (`interview_quotes.normalise`).
    article_key: str = Field(max_length=64)
    article_text: str = Field(sa_column=Column(Text, nullable=False))
    #: What was said, in the language it was said in. For a German interview
    #: with an English article this is the German the code checks; for an
    #: English interview the article wording is checked and this is a copy.
    original_text: str = Field(default="", sa_column=Column(Text, nullable=False, server_default=""))
    #: The model's time hint, seconds into the recording. Only used to pick
    #: between two places the same words were said, and as the place to
    #: listen when the code finds nothing.
    hint_seconds: Optional[int] = None

    confirmed_kind: Optional[str] = Field(default=None, max_length=16)
    confirmed_by_user_id: Optional[int] = None
    confirmed_at: Optional[datetime] = None
    #: sha256 of (article wording, original wording) at the confirmation. A
    #: changed original voids it even though the key (article wording) is the same.
    confirmed_hash: Optional[str] = Field(default=None, max_length=64)

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
