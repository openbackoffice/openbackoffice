"""Reading the Brevo export (Session MK-1, Teil B).

Everything in this module was measured against the real files on 2026-08-16, not
assumed from the Brevo documentation. The three findings that shaped it:

  1. **The contact export has no blocked/bounced column at all.** Not an empty
     one — none. The four blocked addresses sit unmarked between the other 92.
     Importing the contact file alone would create three dead addresses and one
     unsubscribe as `active`, which is exactly the harm the rule was written
     against. The reasons live in a SECOND export, and this import REQUIRES it
     (the operator’s decision, 2026-08-16: without it the request is a 422).

     Worth keeping as a lesson: the session prompt said `bounced` would have no
     producer "because Brevo does not distinguish an unsubscribe from a bounce".
     Brevo distinguishes five reasons. The export simply carries none of them.
     **A field the export omits is not a distinction the source system lacks.**

  2. **The separator is a semicolon**, not the `csv.DictReader` default.
     `bank_csv._decode` handles BOM and Latin-1 and would have handled this file
     (it is plain ASCII with LF endings) — but the delimiter it does not handle,
     and a comma reader would have produced one column per row and a report full
     of rows "without an e-mail address".

  3. **`SPRACHE` arrives as a list literal**, `['Deutsch']`, not `Deutsch`. The
     whitelist from the prompt is what saves this: truncating to the first two
     characters would have seen `['` and matched nothing, silently. Five rows
     carry it, ninety-one are empty.

Dates are `DD-MM-YYYY`, not ISO. `_DETECTED_LANGUAGE` (leading underscore) and
`DOUBLE_OPT-IN` are empty in all 96 rows, so the language fallback exists in the
code below and never fires on this file, and `DOUBLE_OPT-IN` is not read at all.
`ADDED_TIME` is the only usable time on consent and is populated in all 96 rows.
"""
import csv
import io
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

#: The Brevo export is semicolon-separated. Stated as a constant rather than
#: sniffed: `csv.Sniffer` guesses, and a guess that goes wrong here produces a
#: plausible-looking report of 96 rejected rows rather than an error.
DELIMITER = ";"

#: `DD-MM-YYYY`. Both files use it — ADDED_TIME, MODIFIED_TIME and BLOCKED_AT.
DATE_FORMAT = "%d-%m-%Y"

EMAIL_COLUMN = "EMAIL"
BLOCKLIST_EMAIL_COLUMN = "EMAIL"
BLOCKLIST_REASON_COLUMN = "REASON"
BLOCKLIST_BLOCKED_AT_COLUMN = "BLOCKED_AT"

#: Language whitelist. NOT a two-character truncation: `denmark`, `dental` and
#: `default` would all become `de` with source 'imported', and one of the two
#: jobs of `language_source` is to know which rows a human still has to look at.
#:
#: ⚠️ That job got smaller in MK-2 Teil A and this comment used to overstate it.
#: A row without a language no longer WAITS for anything: it is 'both', it gets
#: the bilingual mail, and nobody has to act. What the source still buys is the
#: difference between "never asked" and "chose both" — worth knowing, but not a
#: pending task. What this whitelist protects is unchanged and still the point:
#: a wrong 'imported' would claim a choice nobody made.
_DE = re.compile(r"^(de|deu|deutsch|german|de[-_].*)$")
_EN = re.compile(r"^(en|eng|english|en[-_].*)$")

#: `['Deutsch']` → `Deutsch`. Brackets and quotes only; the value itself is left
#: alone so an unexpected one still reaches the report verbatim.
_LIST_LITERAL = str.maketrans("", "", "[]'\"")

#: What the blocklist REASON maps to. Brevo has five reasons; the export we get
#: carries these two. An unknown reason is NOT guessed — see `parse_blocklist`.
BLOCK_REASONS = {
    "hardbounce": "bounced",
    "unsubscribed": "unsubscribed",
}


@dataclass
class ParsedRow:
    """One data row of the contact export, already mapped."""

    line_number: int
    email: str
    first_name: Optional[str]
    language: str
    language_source: str
    raw_language: str
    consent_at: Optional[datetime]
    error: Optional[str] = None
    #: Set by a producer that knows something the CSV cannot say. Left None by
    #: `parse_contacts`, in which case `apply_plan` derives the source from
    #: whether a date arrived — the behaviour every row had before MK-4-B.
    #: The Brevo pull sets 'website_form' here, for contacts that carry SPRACHE.
    consent_source: Optional[str] = None


@dataclass
class BlockedAddress:
    line_number: int
    email: str
    status: str
    status_at: Optional[datetime]
    raw_reason: str


@dataclass
class ParsedFile:
    rows: list[ParsedRow] = field(default_factory=list)
    #: Rows that HAVE structure but no address (`;;;;`). Skipped, not rejected:
    #: reporting one as a defect would put an error in the report that is not one.
    #:
    #: Measured, because the obvious assumption was wrong: the export's trailing
    #: blank line never reaches this counter. `csv.DictReader` drops genuinely
    #: empty lines itself, so on the real file this is 0 and `data_rows` is 96.
    #: (`awk` counts that line, which is why a shell measurement of the same file
    #: says "1 row without EMAIL" and this says none. Both are right about
    #: different questions.)
    skipped_blank: int = 0


def _decode(raw_bytes: bytes) -> str:
    """UTF-8 with BOM tolerance, Latin-1 as the fallback.

    Same shape as `bank_csv._decode`. The measured file is plain ASCII, so none
    of this fires today — it is here because the next export need not be.
    """
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _parse_date(value: str) -> Optional[datetime]:
    value = (value or "").strip()
    if not value:
        return None
    try:
        return datetime.strptime(value, DATE_FORMAT)
    except ValueError:
        return None


def map_language(raw: str) -> tuple[str, str]:
    """(language, language_source) for one raw cell.

    Returns source 'imported' on a whitelist hit and 'unknown' otherwise —
    including for an empty cell, which is the case for 91 of the 96 rows.

    **No stated language means the language is NOT CHOSEN, and the value for
    that is 'both'** (the operator’s decision 2026-08-16, MK-2 Teil A). This used to
    return 'en' here, i.e. it assumed English for everyone who never said
    anything — and 91 of 96 rows carried that assumption as if it were a
    statement.

    **An unknown language is never a rejection.** A rejection is for addresses;
    a missing language is a data gap, not a reason to drop somebody from a
    consent list. The row lands in the report's "check the language" list with
    its line number and its raw value instead.

    ⚠️ TWIN of `LANGUAGES` in services/marketing.py. If this returns a value the
    tuple does not know, `_apply_plan` refuses the run with a 500; if it returns
    a DIFFERENT known value from the one stored, nothing refuses at all — the
    import merely reports every untouched row as differing. That is the quieter
    of the two faults and the one the gate is written for.
    """
    cleaned = (raw or "").translate(_LIST_LITERAL).strip().lower()
    if _DE.match(cleaned):
        return "de", "imported"
    if _EN.match(cleaned):
        return "en", "imported"
    return "both", "unknown"


def parse_contacts(raw_bytes: bytes) -> ParsedFile:
    """The contact export. Raises ValueError if the address column is missing."""
    reader = csv.DictReader(io.StringIO(_decode(raw_bytes)), delimiter=DELIMITER)
    if reader.fieldnames is None or EMAIL_COLUMN not in reader.fieldnames:
        raise ValueError(
            f"Column '{EMAIL_COLUMN}' not found. "
            f"Columns present: {', '.join(reader.fieldnames or []) or '(none)'}"
        )

    parsed = ParsedFile()
    # Line 1 is the header, so a data row's file line is its index + 2. The
    # number goes into the report because "row 50 was rejected" is only useful
    # if it names the line a human can open.
    for index, raw_row in enumerate(reader):
        line_number = index + 2
        email = (raw_row.get(EMAIL_COLUMN) or "").strip()
        if not email:
            parsed.skipped_blank += 1
            continue

        raw_language = (raw_row.get("SPRACHE") or "").strip()
        language, language_source = map_language(raw_language)
        if language_source == "unknown":
            # The fallback the prompt asked for. It never fires on the measured
            # file (`_DETECTED_LANGUAGE` is empty in all 96 rows), and it is here
            # because the column exists and the next export may fill it.
            detected = (raw_row.get("_DETECTED_LANGUAGE") or "").strip()
            if detected:
                # All three assignments sit INSIDE the `imported` branch, and
                # that is a change from MK-1, where only the source and the raw
                # value were guarded while `language` was overwritten
                # unconditionally. It was harmless while the fallback could only
                # return the same value the outer call already had; with three
                # values it is a trap waiting for the fourth. Closed before it
                # costs anything rather than after.
                detected_language, detected_source = map_language(detected)
                if detected_source == "imported":
                    language = detected_language
                    language_source = "detected"
                    raw_language = detected

        # VORNAME goes across UNSPLIT and last_name stays NULL. 12 of the 39
        # filled cells hold two or more words ("Petra the operator-Maiolino",
        # "The Raph"). A splitter turns the operator-Maiolino into a surname and The
        # into a first name, and nobody notices, because both look plausible.
        first_name = (raw_row.get("VORNAME") or "").strip() or None

        parsed.rows.append(
            ParsedRow(
                line_number=line_number,
                email=email,
                first_name=first_name,
                language=language,
                language_source=language_source,
                raw_language=raw_language,
                # ADDED_TIME, not DOUBLE_OPT-IN. The latter is a yes/no field and
                # empty in all 96 rows; the former is the sign-up date and the
                # only usable time on consent this export has (the operator’s
                # decision, 2026-08-16). It carries its own consent_source so a
                # later session can tell a sign-up from a confirmed opt-in.
                consent_at=_parse_date(raw_row.get("ADDED_TIME") or ""),
            )
        )
    return parsed


#: Deliberately permissive, and deliberately not `EmailStr`. This runs over rows
#: of a file rather than over a request body: the job is to catch garbage, not to
#: adjudicate RFC 5322. A stricter rule here would REJECT people off a consent
#: list on a technicality, which is the expensive direction to err in.
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass
class PlannedCreate:
    row: ParsedRow
    status: str
    status_source: Optional[str]
    status_at: Optional[datetime]


@dataclass
class PlannedStatusChange:
    subscriber_id: int
    email: str
    status: str
    status_at: Optional[datetime]


@dataclass
class RowNote:
    line_number: int
    email: str
    detail: str


@dataclass
class ImportPlan:
    """What the run WOULD do. Computed without touching the database.

    The dry run and the real run produce this same object; the only difference
    is whether anything is applied afterwards. That is the property TOR B-1 rests
    on, and it is structural rather than promised: there is no second code path
    that could drift from the first.
    """

    creates: list[PlannedCreate] = field(default_factory=list)
    status_changes: list[PlannedStatusChange] = field(default_factory=list)

    # The six categories of B.3, in the order the prompt fixed. Every data row
    # falls into exactly one; the invariant is asserted by a test.
    created: int = 0
    created_blocked: int = 0  # subcount of `created`
    unchanged: int = 0
    unsubscribe_applied: int = 0
    differing_not_changed: int = 0
    rejected: int = 0
    duplicate_in_file: int = 0

    rejected_rows: list[RowNote] = field(default_factory=list)
    differing_rows: list[RowNote] = field(default_factory=list)
    duplicate_rows: list[RowNote] = field(default_factory=list)
    language_to_check: list[RowNote] = field(default_factory=list)
    blocklist_not_in_file: list[str] = field(default_factory=list)

    def category_total(self) -> int:
        return (
            self.created
            + self.unchanged
            + self.unsubscribe_applied
            + self.differing_not_changed
            + self.rejected
            + self.duplicate_in_file
        )


def build_plan(
    parsed: ParsedFile,
    blocked: list[BlockedAddress],
    existing: dict[str, "object"],
    normalize,
) -> ImportPlan:
    """Decide what happens to every row, without a database in sight.

    `existing` maps normalised address -> the current NewsletterSubscriber. It is
    passed in rather than queried here so this function stays pure and the dry
    run cannot write by accident.

    PRECEDENCE, and it matters: duplicate-in-file → invalid → existing-and-blocked
    → existing-and-identical → existing-and-differing → new. The first match wins
    and each row is counted once.
    """
    plan = ImportPlan()
    blocked_by_email = {normalize(b.email): b for b in blocked}

    # Addresses that appear more than once in the FILE. Both copies are refused,
    # neither overwrites the other: which of the two is right is precisely what
    # an import cannot know.
    seen: dict[str, int] = {}
    for row in parsed.rows:
        seen[normalize(row.email)] = seen.get(normalize(row.email), 0) + 1

    for row in parsed.rows:
        email = normalize(row.email)

        if seen[email] > 1:
            plan.duplicate_in_file += 1
            plan.duplicate_rows.append(
                RowNote(row.line_number, email, "address appears more than once in the file")
            )
            continue

        if not _EMAIL.match(email):
            plan.rejected += 1
            plan.rejected_rows.append(
                RowNote(row.line_number, row.email, "not a usable e-mail address")
            )
            continue

        block = blocked_by_email.get(email)
        current = existing.get(email)

        if current is not None:
            if block is not None and current.status != block.status:
                # Category 3, and the ONLY change an import makes to an existing
                # row. Without it the ERP would be systematically out of date
                # after the second run, in the direction that harms people.
                plan.unsubscribe_applied += 1
                plan.status_changes.append(
                    PlannedStatusChange(
                        subscriber_id=current.id,
                        email=email,
                        status=block.status,
                        status_at=block.status_at,
                    )
                )
                continue

            differences = []
            if (current.first_name or None) != row.first_name:
                differences.append("first_name")
            if current.language != row.language:
                differences.append("language")
            if (current.consent_at or None) != row.consent_at:
                differences.append("consent_at")
            if differences:
                # Category 4: reported, never written. An import must not quietly
                # overwrite something a human edited in the ERP.
                plan.differing_not_changed += 1
                plan.differing_rows.append(
                    RowNote(row.line_number, email, ", ".join(differences))
                )
            else:
                plan.unchanged += 1
            continue

        status = "active"
        status_source = None
        status_at = None
        if block is not None:
            status = block.status
            status_source = "brevo_blocklist"
            status_at = block.status_at
            plan.created_blocked += 1
        plan.created += 1
        plan.creates.append(PlannedCreate(row, status, status_source, status_at))

    for row in parsed.rows:
        if row.language_source == "unknown":
            plan.language_to_check.append(
                RowNote(
                    row.line_number,
                    normalize(row.email),
                    f"raw value: '{row.raw_language}'" if row.raw_language else "no value",
                )
            )

    file_emails = {normalize(r.email) for r in parsed.rows}
    for entry in blocked:
        if normalize(entry.email) not in file_emails:
            # A report line, not an error: a blocked address that left the
            # contact list is a normal state, and refusing the import over it
            # would be refusing to record the other 95.
            plan.blocklist_not_in_file.append(normalize(entry.email))

    return plan


def parse_blocklist(raw_bytes: bytes) -> tuple[list[BlockedAddress], list[str]]:
    """The blocklist export. Returns (addresses, warnings).

    An UNKNOWN reason is not guessed into a status. Brevo has five reasons and
    this export carries two of them; inventing a mapping for a third would put a
    state on a person that nobody chose. Such a row is reported and skipped, and
    the address then keeps whatever the contact file says.
    """
    reader = csv.DictReader(io.StringIO(_decode(raw_bytes)), delimiter=DELIMITER)
    if reader.fieldnames is None or BLOCKLIST_EMAIL_COLUMN not in reader.fieldnames:
        raise ValueError(
            f"Blocklist: column '{BLOCKLIST_EMAIL_COLUMN}' not found. "
            f"Columns present: {', '.join(reader.fieldnames or []) or '(none)'}"
        )

    addresses: list[BlockedAddress] = []
    warnings: list[str] = []
    for index, raw_row in enumerate(reader):
        line_number = index + 2
        email = (raw_row.get(BLOCKLIST_EMAIL_COLUMN) or "").strip()
        if not email:
            continue
        raw_reason = (raw_row.get(BLOCKLIST_REASON_COLUMN) or "").strip()
        status = BLOCK_REASONS.get(raw_reason.lower())
        if status is None:
            warnings.append(
                f"Blocklist line {line_number}: unknown reason "
                f"'{raw_reason or '(empty)'}' for {email}, row skipped"
            )
            continue
        addresses.append(
            BlockedAddress(
                line_number=line_number,
                email=email,
                status=status,
                status_at=_parse_date(
                    raw_row.get(BLOCKLIST_BLOCKED_AT_COLUMN) or ""
                ),
                raw_reason=raw_reason,
            )
        )
    return addresses, warnings
