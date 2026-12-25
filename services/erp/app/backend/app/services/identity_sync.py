"""One human, one value — the contact fields shared by a login, a contact card
and a personnel file (2026-08-07 scope-sync).

Three records have described the same person since 4g, each with its own copy of
the same handful of facts:

    users  ──person_id──▶  persons  ◀──crm_person_id──  employees
      └──────────────── user_account_id ─────────────────┘

Until now only ONE of those three edges kept its copies together: `user_profile`
(D52) syncs a login to its contact card on every save, because there is exactly
one owner — the user themself. The employee edge was a CREATE-ONLY copy (4g),
and the reasoning at the time was sound as far as it went: two records, two
owners, and a two-way sync needs a conflict story nobody had asked for.

**the operator asked for it on 2026-08-07**, and the reason is not tidiness: *"wenn
jemand seine adresse, bank, kontaktdaten oder andere payroll-relevante sachen
ändert, muss dies konsequent durchgezogen werden"*. The employment contract, the
employee information form and the certificate of service all render their
address out of the PERSONNEL FILE. A colleague who moves house and updates their
profile therefore changed nothing that reaches a document — and nobody finds out
until a contract prints an address the person left two years ago.

## What this module does, and the one thing it deliberately does not

**Write-through, both directions** (the operator’s choice over the stricter "the
contact card owns it, the file mirrors read-only"): address, phone and birthday
stay editable on the contact card, in the profile, in the self-service page and
in the personnel file, and every save writes ALL the rows that hold them. There
is no state in which two of them disagree, so there is no conflict to resolve.
Two people editing the same field at the same second is last-writer-wins, which
is what this application does everywhere else (24-ONB observation list).

Clearing propagates too. A shared value that can be emptied on one screen and
survives on another is exactly the drift this module exists to remove, so an
address deleted on the contact card is deleted in the file. It is visible on
both screens either way.

**E-mail is NOT written through, on purpose.** It is the one contact field that
is also a KEY: `users.email` is the login credential, `employees.email` is
unique per company, and `persons.primary_email` is what both the 4g employee
match and the mail module's CRM auto-link resolve against. A write-through would
turn "fix a typo in a contact card" into "change somebody's login", silently.
Divergent addresses are reported by `compare()` instead and resolved by a human
who can see what they are choosing between.

**Bank details are not written through either, and for the opposite reason.**
the operator’s call: the personnel file wins and the contact card points at it. The
salary account is class-4 data in a tenant-bound module; the CRM is cross-tenant
and readable by anyone holding `contacts:view`. Mirroring it onto the card would
publish every colleague's account number to every CRM reader — see
`api/v1/persons.py`, which refuses the write, and `compare()`, which offers to
move a legacy copy into the file and clear the card.

## Who may trigger a mirrored write

Anyone who may edit either side. That looks like a permission hole and is not:
the fields are contact-level data that the CRM already shows to everyone with
`contacts:view`, the mirror can only ever carry those three fields, and it grants
no READ access to the personnel file it writes into. The same reasoning let
`tenant_crm.ensure_employee_membership` write a relationship row from inside the
staff module (D169).
"""
import logging
from typing import Any, Iterable, Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.employee import Employee
from app.models.person import Person
from app.models.user import User

logger = logging.getLogger(__name__)

#: The shared contact fields, as (person column, employee column). Small on
#: purpose: every pair here has to mean the SAME fact on both sides. `phone` does
#: (one mobile number), `address` does (where the person lives, which is what
#: prints on the contract), `birthday`/`date_of_birth` does. `phone_secondary`
#: has no counterpart, `position`/`profession` are different questions ("what
#: they do here" vs "what they do"), and email and bank are excluded for the two
#: reasons in the module docstring.
SHARED_FIELDS: tuple[tuple[str, str], ...] = (
    ("address", "address"),
    ("phone", "phone"),
    ("birthday", "date_of_birth"),
)

PERSON_TO_EMPLOYEE: dict[str, str] = {p: e for p, e in SHARED_FIELDS}
EMPLOYEE_TO_PERSON: dict[str, str] = {e: p for p, e in SHARED_FIELDS}

#: Bank columns, as (person column, employee column). Never mirrored — this pair
#: list exists so `compare()` can report a legacy copy on the card and offer to
#: move it into the file. `bank_swift_bic` has no employee counterpart (a local
#: salary account does not need one) and is therefore not comparable.
BANK_FIELDS: tuple[tuple[str, str], ...] = (
    ("bank_name", "bank_name"),
    ("bank_account_holder", "bank_account_holder"),
    ("bank_account_number", "bank_account_number"),
    ("bank_branch_code", "bank_branch_code"),
)

#: Every bank column on a person, including the one with no employee counterpart.
#: `PUT /persons/{id}` refuses all of them for someone who has a personnel file —
#: leaving `bank_swift_bic` editable there would be a hole in a rule that only
#: makes sense whole.
PERSON_BANK_FIELDS: frozenset[str] = frozenset(
    {p for p, _ in BANK_FIELDS} | {"bank_swift_bic"}
)


def _norm(value: Any) -> Any:
    """Empty string and NULL are the same absence.

    A form posts `""` for a field the user cleared and the column stores NULL,
    so without this every save would look like a change and every comparison
    like a difference.
    """
    if isinstance(value, str):
        return value.strip() or None
    return value


def values_differ(a: Any, b: Any) -> bool:
    """Do these two hold a different fact? (`""`, `"  "` and NULL do not.)"""
    return _norm(a) != _norm(b)


#: Internal alias, kept because the module reads better with the short name.
_differ = values_differ


async def linked_employees(session: AsyncSession, person_id: int) -> list[Employee]:
    """Every personnel file pointing at this contact card.

    Plural, and not by accident: the same human can be recorded at both
    companies (`employees` is tenant-bound, `persons` is not), and a mirror that
    silently updated the first row found would leave the second one stale — the
    exact failure this module removes.
    """
    result = await session.exec(
        select(Employee).where(Employee.crm_person_id == person_id).order_by(Employee.id)
    )
    return list(result.all())


async def _sync_login_columns(session: AsyncSession, person: Person) -> None:
    """The fourth copy: `users.phone`.

    It exists because the mail signature renders from the login row rather than
    from the contact card (`services/mail_smtp.render_signature`), which is a
    reasonable place for it to read and a fourth place for the number to go
    stale. Only `phone` — `users` has no address and no birthday, and its `name`
    and `email` are keys that `user_profile` already owns in the other direction.
    """
    if person.id is None:
        return
    accounts = (await session.exec(select(User).where(User.person_id == person.id))).all()
    for account in accounts:
        if _differ(account.phone, person.phone):
            account.phone = _norm(person.phone)
            session.add(account)


async def push_from_person(
    session: AsyncSession,
    person: Person,
    changed_fields: Optional[Iterable[str]] = None,
) -> list[Employee]:
    """Carry the shared fields from a contact card into every linked file.

    `changed_fields` is the PATCH's key set (`exclude_unset`), so a screen that
    never sends `address` cannot blank one. Passing None means "push all shared
    fields", which is what the reconcile path wants. Adds to the session; the
    caller commits.
    """
    if person.id is None:
        return []
    fields = (
        set(PERSON_TO_EMPLOYEE)
        if changed_fields is None
        else set(changed_fields) & set(PERSON_TO_EMPLOYEE)
    )
    if not fields:
        return []
    await _sync_login_columns(session, person)

    touched: list[Employee] = []
    for emp in await linked_employees(session, person.id):
        changed = False
        for person_field in fields:
            emp_field = PERSON_TO_EMPLOYEE[person_field]
            value = _norm(getattr(person, person_field))
            if _differ(getattr(emp, emp_field), value):
                setattr(emp, emp_field, value)
                changed = True
        if changed:
            session.add(emp)
            touched.append(emp)
    if touched:
        logger.info(
            "identity_sync: person %s -> employees %s (%s)",
            person.id, [e.id for e in touched], sorted(fields),
        )
    return touched


async def push_from_employee(
    session: AsyncSession,
    emp: Employee,
    changed_fields: Optional[Iterable[str]] = None,
) -> Optional[Person]:
    """The same, from the personnel file back to the contact card.

    Returns the person when something changed, None otherwise. Adds to the
    session; the caller commits.
    """
    if emp.crm_person_id is None:
        return None
    fields = (
        set(EMPLOYEE_TO_PERSON)
        if changed_fields is None
        else set(changed_fields) & set(EMPLOYEE_TO_PERSON)
    )
    if not fields:
        return None
    person = await session.get(Person, emp.crm_person_id)
    if person is None:
        # Hard-deleted since. Drop the dangling link rather than failing a save,
        # the same recovery `user_profile.sync_user_to_crm` does.
        logger.warning("employee %s points at missing person %s", emp.id, emp.crm_person_id)
        emp.crm_person_id = None
        session.add(emp)
        return None

    changed = False
    for emp_field in fields:
        person_field = EMPLOYEE_TO_PERSON[emp_field]
        value = _norm(getattr(emp, emp_field))
        if _differ(getattr(person, person_field), value):
            setattr(person, person_field, value)
            changed = True
    if not changed:
        return None
    session.add(person)
    await _sync_login_columns(session, person)
    logger.info("identity_sync: employee %s -> person %s (%s)", emp.id, person.id, sorted(fields))
    # A push into a person that ALSO backs other files (the same human at the
    # other company) has to reach those too, or the two files drift through the
    # card they share.
    for other in await linked_employees(session, person.id):
        if other.id == emp.id:
            continue
        for emp_field in fields:
            value = _norm(getattr(emp, emp_field))
            if _differ(getattr(other, emp_field), value):
                setattr(other, emp_field, value)
                session.add(other)
    return person


# ── Reconciling what already drifted ─────────────────────────────

#: How a difference can be settled. "file" keeps the personnel file's value and
#: writes it to the card, "card" the other way round. Bank rows accept only
#: "file" (keep the file's numbers) or "card" (move the card's numbers INTO the
#: file) — either way the card ends up without a copy.
RESOLUTIONS = ("file", "card")

FIELD_LABELS: dict[str, str] = {
    "address": "Address",
    "phone": "Phone",
    "date_of_birth": "Date of birth",
    "email": "Email",
    "bank_name": "Bank",
    "bank_account_holder": "Account holder",
    "bank_account_number": "Account number",
    "bank_branch_code": "Branch code",
}


def _text(value: Any) -> Optional[str]:
    value = _norm(value)
    return None if value is None else str(value)


def compare(person: Optional[Person], emp: Employee) -> list[dict]:
    """Where this file and its contact card disagree today.

    The records created before this session were never kept together, so seven
    of them can hold two versions of an address. Rather than picking a winner in
    a migration — which would throw away whichever value the script happened not
    to favour — the difference is shown and a human decides once, per field.
    After that the write-through above keeps them equal without asking.

    Each row: `{field, label, kind, file_value, card_value, resolvable, note}`.
    `kind` is "shared" (write-through applies), "email" (reported only) or
    "bank" (moves into the file).
    """
    if person is None:
        return []
    rows: list[dict] = []

    for person_field, emp_field in SHARED_FIELDS:
        if _differ(getattr(emp, emp_field), getattr(person, person_field)):
            rows.append({
                "field": emp_field,
                "label": FIELD_LABELS.get(emp_field, emp_field.replace("_", " ").capitalize()),
                "kind": "shared",
                "file_value": _text(getattr(emp, emp_field)),
                "card_value": _text(getattr(person, person_field)),
                "resolvable": True,
                "note": None,
            })

    if _differ(emp.email, person.primary_email):
        rows.append({
            "field": "email",
            "label": FIELD_LABELS["email"],
            "kind": "email",
            "file_value": _text(emp.email),
            "card_value": _text(person.primary_email),
            "resolvable": True,
            # Said before the choice, not after: `user_profile.sync_user_to_crm`
            # writes the login address onto the card on every profile save, so
            # picking the file's address here would be reverted the next time
            # that person opens their profile. The honest fix is to change the
            # login address in Settings -> Users.
            "note": (
                "This person has a login. Its address is written onto the contact "
                "card on every profile save, so change it in Settings → Users if "
                "the login is the one that is wrong."
            ) if emp.user_account_id is not None else None,
        })

    for person_field, emp_field in BANK_FIELDS:
        card_value = _norm(getattr(person, person_field))
        if card_value is None:
            continue  # nothing on the card to move or clear
        if _differ(getattr(emp, emp_field), card_value):
            rows.append({
                "field": emp_field,
                "label": FIELD_LABELS.get(emp_field, emp_field.replace("_", " ").capitalize()),
                "kind": "bank",
                "file_value": _text(getattr(emp, emp_field)),
                "card_value": _text(card_value),
                "resolvable": True,
                "note": (
                    "Salary details belong in the personnel file. Either choice "
                    "clears the copy on the contact card."
                ),
            })
    return rows


async def resolve(
    session: AsyncSession,
    emp: Employee,
    person: Person,
    choices: dict[str, str],
) -> list[str]:
    """Apply one decision per field. Returns the fields actually written.

    Adds to the session; the caller commits. Unknown fields and unknown
    resolutions are rejected by the endpoint, not silently skipped — a
    reconcile screen that ignores half its own form is worse than one that
    fails.
    """
    written: list[str] = []
    bank_by_emp_field = {e: p for p, e in BANK_FIELDS}

    for emp_field, choice in choices.items():
        if emp_field == "email":
            if choice == "file":
                # Refused rather than done: a personnel record with no email is
                # an ordinary state (two of the operator’s seven), and "the record's
                # value wins" would then EMPTY the card's address — which is the
                # 4g match key, the mail module's auto-link key, and the way
                # colleagues reach this person. Clearing it is a decision, not a
                # side effect of tidying up a difference.
                if _norm(emp.email) is None and _norm(person.primary_email) is not None:
                    raise ValueError(
                        "The personnel record has no email address, so choosing it "
                        "would remove the one on the contact card — which is how "
                        "mail and the CRM find this person. Put the address on the "
                        "personnel record instead, or keep the card's."
                    )
                person.primary_email = _norm(emp.email)
            else:
                emp.email = _norm(person.primary_email)
            written.append(emp_field)
            continue

        if emp_field in bank_by_emp_field:
            person_field = bank_by_emp_field[emp_field]
            if choice == "card":
                setattr(emp, emp_field, _norm(getattr(person, person_field)))
            # Either way the card loses its copy — that is the whole point of
            # "the file wins and the card points at it".
            setattr(person, person_field, None)
            written.append(emp_field)
            continue

        person_field = EMPLOYEE_TO_PERSON[emp_field]
        if choice == "file":
            setattr(person, person_field, _norm(getattr(emp, emp_field)))
        else:
            setattr(emp, emp_field, _norm(getattr(person, person_field)))
        written.append(emp_field)

    session.add(emp)
    session.add(person)
    # A second file on the same card (the other company) has to follow the
    # shared fields, or resolving here would create the next difference there.
    await push_from_employee(session, emp, [f for f in written if f in EMPLOYEE_TO_PERSON])
    # …and the login's own `phone` column, which `push_from_employee` would skip:
    # it returns early when nothing changed, and by this point nothing HAS —
    # the loop above already wrote both sides. The fourth copy would have been
    # the one left behind, which is exactly the shape of bug this module exists
    # to remove.
    await _sync_login_columns(session, person)
    return written
