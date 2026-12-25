"""
Skills-check tasks (Session 26, Block B).

WHAT THIS IS, LEGALLY — the short version; the sources are in
`known-context.md` -> "Session-26-Recherche".

Employment Equity Act §8 forbids psychological testing and similar assessments
of employees — and "employee" expressly includes APPLICANTS — unless the
instrument is scientifically valid, reliable, fair and unbiased. The HPCSA
CERTIFICATION requirement fell away on 1 January 2025, but the HPCSA still
CLASSIFIES instruments, and a classified test may only be administered by a
registered psychologist.

So this table holds JOB SAMPLES, not a test: "a guest pays 500 for a 340 bill,
what is the change" is the work, done on paper. It is deliberately not the ready-
made alternative — the one genuinely open, validated item bank is figural
matrices, which is precisely the genre that gets classified.

Two consequences are built into the schema rather than left to discipline:

- `writing` tasks carry NO `correct_answer` and are never scored. A measurement
  claims only what it measures; whether a sentence is good enough for the job is
  a judgement in a conversation, not a number a wizard produced.
- there is no threshold anywhere in this module. The result is one data point for
  the conversation, never an automatic decision.

NO tenant_id, AND THAT IS THE EXCEPTION IT LOOKS LIKE
-----------------------------------------------------
Every domain table in this project carries a company. This one does not: working
out change from a 500 note is the same task at a resort and at a holding company,
and splitting the pool per tenant would mean maintaining two copies of the same
fifteen questions. Recorded as an explicit exception in DataModels.md, because an
unexplained missing `tenant_id` is exactly what a future reader would "fix".
"""
from typing import Final, Optional

from sqlalchemy import Column
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

#: The three sections. `writing` is present and deliberately unscored.
COMPETENCY_SECTIONS: Final[tuple[str, ...]] = ("numeracy", "reading", "writing")

#: Which sections the server scores. Split out as its own constant so that
#: "writing is not scored" is a fact the code reads, not a rule someone has to
#: remember while editing the scoring loop.
SCORED_SECTIONS: Final[tuple[str, ...]] = ("numeracy", "reading")


class CompetencyTask(SQLModel, table=True):
    __tablename__ = "competency_tasks"

    id: Optional[int] = Field(default=None, primary_key=True)
    section: str = Field(index=True)          # see COMPETENCY_SECTIONS
    #: The question, in plain English — the wizard runs on the phone of somebody
    #: whose first language is probably not English.
    prompt: str
    #: Multiple choice options as a list of strings, or NULL for free entry.
    options: Optional[list] = Field(default=None, sa_column=Column(JSONB, nullable=True))
    #: NULL for `writing`, and NULL is also how a free-entry task says "not
    #: scored". Compared case-insensitively and whitespace-stripped at scoring
    #: time: "R160" and "r160 " are the same answer from a phone keyboard.
    correct_answer: Optional[str] = None
    active: bool = Field(default=True)
    sort_order: int = Field(default=0)
