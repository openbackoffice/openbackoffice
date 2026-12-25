"""Session MK-1, Teil B — the Brevo import.

The gates this file holds:

  B-0  a dry run changes NOTHING — row counts and per-row status/status_at/updated_at
  B-1  dry run and real run report identical figures over the same file
  B-2  a blocked address lands unsubscribed/bounced, subscription included
  B-3  two runs are idempotent but not blind
  B-4  a missing address column is a 422 that writes nothing; a failure part-way
       through leaves zero rows

Session MK-2, Teil A added two, and the first is the sharpest gate of that
session because it catches the one fault no existing test could see:

  T-A4  `map_language()` and `LANGUAGES` are twins — a second import over an
        unchanged file reports NO difference. Let the parser keep returning 'en'
        while the database holds 'both' and nothing refuses: the import merely
        reports all 91 untouched rows as differing, and the report says the
        opposite of what is true.
  T-A5  the import WRITE path refuses a language outside the value set

**The fixtures are synthetic on purpose.** The real export holds 96 live e-mail
addresses; it does not belong in a git repository, and the target figures are
checked against it by hand instead (report in the PR). What is reproduced here is
its SHAPE, measured on 2026-08-16: semicolon-separated, 19 columns, `EMAIL`,
`SPRACHE` as the list literal `['Deutsch']`, `DD-MM-YYYY` dates,
`_DETECTED_LANGUAGE`/`DOUBLE_OPT-IN`/`NACHNAME` empty throughout, and a trailing
blank line.
"""
import pytest
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.marketing import NewsletterSubscriber, NewsletterSubscription
from app.services.marketing import CHANNEL_DEFINITIONS
from tests.conftest import auth_headers

HEADER = (
    "CONTACT ID;EMAIL;sib_contact_owner;sib_next_task;_DETECTED_LANGUAGE;"
    "DOUBLE_OPT-IN;OPT_IN;CONTACT_TIMEZONE;EXT_ID;LINKEDIN;JOB_TITLE;WHATSAPP;"
    "LANDLINE_NUMBER;SMS;VORNAME;NACHNAME;SPRACHE;ADDED_TIME;MODIFIED_TIME"
)


def contact_row(
    contact_id: int, email: str, first_name: str = "", language: str = "",
    added: str = "17-12-2024",
) -> str:
    """One row in the real column order. Empty cells stay empty, as they are."""
    return (
        f"{contact_id};{email};;;;;;;;;;;;;{first_name};;{language};{added};23-06-2026"
    )


def contacts_csv(rows: list[str]) -> bytes:
    # Trailing blank line like the real export. It must not become a data row and
    # must not become a defect either; `csv.DictReader` drops it before the
    # parser sees it, which is measured rather than assumed (see the test below).
    return ("\n".join([HEADER, *rows]) + "\n\n").encode("utf-8")


def blocklist_csv(rows: list[str]) -> bytes:
    return ("\n".join(["EMAIL;REASON;BLOCKED_AT", *rows]) + "\n").encode("utf-8")


async def do_import(
    client: AsyncClient, headers: dict, contacts: bytes, blocked: bytes,
    dry_run: bool = True,
):
    return await client.post(
        f"/api/v1/marketing/subscribers/import?dry_run={'true' if dry_run else 'false'}",
        headers=headers,
        files={
            "file": ("contacts.csv", contacts, "text/csv"),
            "blocklist": ("blocklist.csv", blocked, "text/csv"),
        },
    )


@pytest.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


async def _snapshot(db: AsyncSession) -> list[tuple]:
    """Everything a dry run must not move.

    Row COUNT alone is not enough and that is the whole point of B-0: category 3
    is an UPDATE, not an INSERT. A dry run that wrote a status would keep the
    count identical and sail through a count-only check.
    """
    rows = (await db.exec(select(NewsletterSubscriber))).all()
    return sorted(
        (r.id, r.email, r.status, r.status_at, r.updated_at, r.language) for r in rows
    )


# ── The route itself ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_import_route_is_not_shadowed(client: AsyncClient, admin_user):
    """`/subscribers/import` must reach the import, not `/subscribers/{id}`.

    The literal path is declared after the dynamic one (see the comment on the
    handler). It resolves today because the dynamic route has no POST; this test
    is what turns a future `POST /subscribers/{id}` above it into a red test
    instead of a puzzling error about a subscriber named "import".
    """
    headers = auth_headers(admin_user)
    r = await do_import(
        client, headers, contacts_csv([contact_row(1, "route@example.com")]),
        blocklist_csv([]),
    )
    assert r.status_code == 200, r.text
    assert "category_total" in r.json()


@pytest.mark.asyncio
async def test_blocklist_is_required(client: AsyncClient, admin_user):
    """Without the second file the request does not happen at all.

    the operator’s decision 2026-08-16, and the reason is measured: the Brevo contact
    export has no blocked column, so an import without the blocklist would create
    three dead addresses and one unsubscribe as `active`.
    """
    headers = auth_headers(admin_user)
    r = await client.post(
        "/api/v1/marketing/subscribers/import",
        headers=headers,
        files={"file": ("contacts.csv", contacts_csv([contact_row(1, "x@example.com")]), "text/csv")},
    )
    assert r.status_code == 422, r.text


# ── TOR B-0 ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_dry_run_changes_nothing(client: AsyncClient, admin_user, db: AsyncSession):
    """⚠️ THE GUARD TEST of this block.

    The file carries all three shapes at once: a new address, an existing one,
    and an existing one that the blocklist now blocks. The last is the dangerous
    case — it is an UPDATE, so a dry run that wrote it would still be row-count
    identical.

    Make `_apply_plan` run unconditionally (drop the `if not dry_run`) and this
    goes red.
    """
    headers = auth_headers(admin_user)
    existing = await client.post(
        "/api/v1/marketing/subscribers", headers=headers,
        json={"email": "b0-existing@example.com"},
    )
    assert existing.status_code == 201, existing.text

    before = await _snapshot(db)
    r = await do_import(
        client, headers,
        contacts_csv([
            contact_row(1, "b0-new@example.com"),
            contact_row(2, "b0-existing@example.com"),
        ]),
        blocklist_csv(["b0-existing@example.com;unsubscribed;08-11-2025"]),
        dry_run=True,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["dry_run"] is True
    assert body["created"] == 1
    assert body["unsubscribe_applied"] == 1

    # The database comparison comes FIRST on purpose. The load-bearing promise is
    # "nothing moved", not "no batch id came back" — and when the guard is
    # removed, this is the assertion that has to be the one to fail.
    db.expire_all()
    assert await _snapshot(db) == before
    assert body["import_batch_id"] is None, "a dry run stamps nothing"


# ── TOR B-1 ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_dry_run_and_real_run_agree(client: AsyncClient, admin_user):
    """Same file, unchanged database: identical figures.

    A test promise, not an operating guarantee — the database can change between
    two calls and the server enforces no coupling. The SHA-256 in the report is a
    receipt that says which file was meant, not a lock.
    """
    headers = auth_headers(admin_user)
    contacts = contacts_csv([
        contact_row(1, "b1-one@example.com", "Anja", "['Deutsch']"),
        contact_row(2, "b1-two@example.com", "Anton Merks"),
    ])
    blocked = blocklist_csv([])

    dry = await do_import(client, headers, contacts, blocked, dry_run=True)
    assert dry.status_code == 200, dry.text
    real = await do_import(client, headers, contacts, blocked, dry_run=False)
    assert real.status_code == 200, real.text

    counted = (
        "data_rows", "created", "created_blocked", "unchanged",
        "unsubscribe_applied", "differing_not_changed", "rejected",
        "duplicate_in_file", "category_total",
    )
    for key in counted:
        assert dry.json()[key] == real.json()[key], key
    for key in ("language_by_value", "language_by_source", "status_after"):
        assert dry.json()[key] == real.json()[key], key

    assert dry.json()["file_sha256"] == real.json()["file_sha256"]
    assert real.json()["import_batch_id"] is not None
    # The list literal must survive the whitelist: `['Deutsch']` is German, and
    # truncating to two characters would have seen `['`.
    assert dry.json()["language_by_value"]["de"] >= 1


@pytest.mark.asyncio
async def test_categories_sum_to_the_data_rows(client: AsyncClient, admin_user):
    """The invariant. What does not add up is a counting bug, not a data problem."""
    headers = auth_headers(admin_user)
    r = await do_import(
        client, auth_headers(admin_user),
        contacts_csv([
            contact_row(1, "b1s-a@example.com"),
            contact_row(2, "b1s-b@example.com"),
            contact_row(3, "not-an-address"),
            contact_row(4, "b1s-dup@example.com"),
            contact_row(5, "b1s-dup@example.com"),
        ]),
        blocklist_csv([]),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["data_rows"] == 5
    assert body["category_total"] == 5
    assert body["rejected"] == 1
    # BOTH copies are refused; neither overwrites the other, because which one is
    # right is exactly what an import cannot know.
    assert body["duplicate_in_file"] == 2
    # The trailing blank line does NOT appear here, and the first version of this
    # test expected that it would. `csv.DictReader` drops genuinely empty lines
    # before the parser sees them, so `data_rows` is exactly the five real rows.
    # The counter is for rows that have structure but no address (`;;;;`).
    assert body["skipped_blank_rows"] == 0


# ── TOR B-2 ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_blocked_rows_land_blocked(client: AsyncClient, admin_user, db: AsyncSession):
    """⚠️ THE SECOND GUARD TEST.

    `hardbounce` and `unsubscribed` are different states and must stay so. Both
    get a subscription — NOT no subscription: the import writes a row for
    everyone, so that "no row" never has to be read as "not asked yet".

    Comment out the blocklist branch in `build_plan` and this goes red: both
    addresses come back `active`.
    """
    headers = auth_headers(admin_user)
    r = await do_import(
        client, headers,
        contacts_csv([
            contact_row(1, "b2-bounce@example.com"),
            contact_row(2, "b2-unsub@example.com"),
            contact_row(3, "b2-fine@example.com"),
        ]),
        blocklist_csv([
            "b2-bounce@example.com;hardbounce;23-06-2026",
            "b2-unsub@example.com;unsubscribed;08-11-2025",
        ]),
        dry_run=False,
    )
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 3
    assert r.json()["created_blocked"] == 2

    for email, expected in (
        ("b2-bounce@example.com", "bounced"),
        ("b2-unsub@example.com", "unsubscribed"),
        ("b2-fine@example.com", "active"),
    ):
        sub = (
            await db.exec(
                select(NewsletterSubscriber).where(NewsletterSubscriber.email == email)
            )
        ).first()
        assert sub is not None, email
        assert sub.status == expected, email
        if expected != "active":
            assert sub.status_source == "brevo_blocklist", email
            assert sub.status_at is not None, email
        subs = (
            await db.exec(
                select(NewsletterSubscription).where(
                    NewsletterSubscription.subscriber_id == sub.id
                )
            )
        ).all()
        # ⚠️ ONE ROW PER CHANNEL since MK-4, where this used to say "exactly
        # one row" full stop. The claim it is making is unchanged and is the
        # one that matters: **no channel is left without a row.** "No row" has
        # to keep meaning "never asked" (models/marketing.py:39-44), so an
        # import that populated only the default channel would leave every
        # imported subscriber looking un-asked about the magazine — and the
        # preference page would then show them an empty box for a channel they
        # are in fact receiving.
        assert len(subs) == len(CHANNEL_DEFINITIONS), (
            f"{email}: every subscriber gets a row on every channel"
        )
        assert subs[0].status == (
            "subscribed" if expected == "active" else "unsubscribed"
        ), email


@pytest.mark.asyncio
async def test_unknown_block_reason_is_reported_not_guessed(
    client: AsyncClient, admin_user, db: AsyncSession
):
    """Brevo has five reasons; this export carries two.

    Inventing a mapping for a third would put a state on a person that nobody
    chose, so the row is reported and skipped and the address keeps what the
    contact file says.
    """
    headers = auth_headers(admin_user)
    r = await do_import(
        client, headers,
        contacts_csv([contact_row(1, "b2-weird@example.com")]),
        blocklist_csv(["b2-weird@example.com;marked_as_spam;23-06-2026"]),
        dry_run=False,
    )
    assert r.status_code == 200, r.text
    assert any("marked_as_spam" in w for w in r.json()["blocklist_warnings"])
    sub = (
        await db.exec(
            select(NewsletterSubscriber).where(
                NewsletterSubscriber.email == "b2-weird@example.com"
            )
        )
    ).first()
    assert sub is not None and sub.status == "active"


# ── TOR B-3 ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_second_run_is_idempotent_but_not_blind(
    client: AsyncClient, admin_user, db: AsyncSession
):
    """Run twice; the second file blocks one of the addresses.

    Zero new rows, and the newly blocked address moves. That combination is the
    whole design: an import that changed nothing would leave the ERP
    systematically stale in the direction that harms people, and an import that
    changed everything would overwrite what a human edited.
    """
    headers = auth_headers(admin_user)
    contacts = contacts_csv([
        contact_row(1, "b3-a@example.com"),
        contact_row(2, "b3-b@example.com"),
    ])

    first = await do_import(client, headers, contacts, blocklist_csv([]), dry_run=False)
    assert first.status_code == 200, first.text
    assert first.json()["created"] == 2

    second = await do_import(
        client, headers, contacts,
        blocklist_csv(["b3-b@example.com;unsubscribed;08-11-2025"]),
        dry_run=False,
    )
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["created"] == 0, "nothing new on the second pass"
    assert body["unsubscribe_applied"] == 1
    assert body["unchanged"] == 1

    blocked_sub = (
        await db.exec(
            select(NewsletterSubscriber).where(
                NewsletterSubscriber.email == "b3-b@example.com"
            )
        )
    ).first()
    assert blocked_sub.status == "unsubscribed"
    assert blocked_sub.status_at is not None
    rows = (
        await db.exec(
            select(NewsletterSubscription).where(
                NewsletterSubscription.subscriber_id == blocked_sub.id
            )
        )
    ).all()
    # Every channel row moves, not only the first. `apply_status_to_subscriptions`
    # is the rule keeping the global axis and the per-channel axis together, and
    # a second channel is exactly where a partial implementation would show.
    assert [r.status for r in rows] == ["unsubscribed"] * len(CHANNEL_DEFINITIONS)


@pytest.mark.asyncio
async def test_an_import_never_moves_unsubscribed_back_to_active(
    client: AsyncClient, admin_user, db: AsyncSession
):
    """The direction that does not exist.

    Somebody unsubscribed in the ERP, and a later contact export still lists
    them (Brevo's contact file has no status at all). If the import treated
    "present in the file" as "active", every run would silently resubscribe
    everyone who ever left.
    """
    headers = auth_headers(admin_user)
    made = await client.post(
        "/api/v1/marketing/subscribers", headers=headers,
        json={"email": "b3-left@example.com"},
    )
    assert made.status_code == 201, made.text
    patched = await client.patch(
        f"/api/v1/marketing/subscribers/{made.json()['id']}",
        headers=headers, json={"status": "unsubscribed"},
    )
    assert patched.status_code == 200, patched.text

    r = await do_import(
        client, headers,
        contacts_csv([contact_row(1, "b3-left@example.com")]),
        blocklist_csv([]),
        dry_run=False,
    )
    assert r.status_code == 200, r.text

    db.expire_all()
    sub = await db.get(NewsletterSubscriber, made.json()["id"])
    assert sub.status == "unsubscribed", "an import must never reactivate"


# ── MK-2 Teil A ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a4_second_import_reports_no_difference(
    client: AsyncClient, admin_user, db: AsyncSession
):
    """⚠️ THE GUARD TEST of MK-2 Teil A.

    `map_language()` and `LANGUAGES` are twins, and the fault of changing one
    without the other is SILENT: `build_plan` compares the stored language
    against the parsed one on every run, so a parser still saying 'en' over a
    database holding 'both' turns every untouched row into a reported
    difference. Nothing is written — category 4 never writes — but the report
    claims 91 changes that do not exist, and a report nobody can trust is worse
    than none.

    Put `return "en", "unknown"` back into `map_language()` and this goes red on
    the last assertion. Nothing else in either suite does.
    """
    headers = auth_headers(admin_user)
    contacts = contacts_csv([contact_row(1, "a4-quiet@example.com")])

    first = await do_import(client, headers, contacts, blocklist_csv([]), dry_run=False)
    assert first.status_code == 200, first.text
    assert first.json()["created"] == 1

    sub = (
        await db.exec(
            select(NewsletterSubscriber).where(
                NewsletterSubscriber.email == "a4-quiet@example.com"
            )
        )
    ).first()
    assert sub is not None
    assert sub.language == "both", "an empty SPRACHE cell is not a choice of English"
    assert sub.language_source == "unknown"

    second = await do_import(client, headers, contacts, blocklist_csv([]), dry_run=False)
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["created"] == 0
    assert body["unchanged"] == 1
    assert body["differing_not_changed"] == 0, "the file did not change; neither did the row"


@pytest.mark.asyncio
async def test_a4_a_hand_added_subscriber_is_unchanged_on_import(
    client: AsyncClient, admin_user
):
    """The bracket between the two write paths, and it was never tested.

    POST without a language and `map_language()` on an empty cell must agree, or
    every hand-added address shows up as differing the next time the export is
    imported.

    ⚠️ `added=""` is load-bearing, not tidiness. `build_plan` compares THREE
    fields — first_name, language and consent_at — and `contact_row()` carries
    `added="17-12-2024"` by default, which becomes a `consent_at` the
    POST-created row does not have. Built with the default, this test lands in
    `differing_not_changed` because of the date and looks like a language fault.
    """
    headers = auth_headers(admin_user)
    made = await client.post(
        "/api/v1/marketing/subscribers",
        headers=headers,
        json={"email": "a4-byhand@example.com"},
    )
    assert made.status_code == 201, made.text
    assert made.json()["language"] == "both"
    assert made.json()["language_source"] == "unknown"

    r = await do_import(
        client,
        headers,
        contacts_csv([contact_row(2, "a4-byhand@example.com", added="")]),
        blocklist_csv([]),
        dry_run=False,
    )
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 0
    assert r.json()["unchanged"] == 1
    assert r.json()["differing_not_changed"] == 0


@pytest.mark.asyncio
async def test_a5_the_write_path_refuses_a_language_outside_the_value_set(
    client: AsyncClient, admin_user, db: AsyncSession, monkeypatch
):
    """A value the parser invents must not reach the database.

    `marketing_import.py` imports nothing from `app.*` — that is what keeps
    `build_plan()` pure and the dry run structurally unable to write — so the
    module producing a language does not know the module defining the permitted
    ones. `_apply_plan` is where the two meet, and it is the only place that can
    say no.

    A 500 rather than a 422 on purpose: nothing a caller sends can reach this, so
    it is a break between parser and value set, not a bad request.

    The fault is injected at `map_language`, i.e. where a real drift would appear.
    """
    import app.services.marketing_import as import_module

    headers = auth_headers(admin_user)
    before = len((await db.exec(select(NewsletterSubscriber))).all())

    monkeypatch.setattr(import_module, "map_language", lambda raw: ("fr", "imported"))

    r = await do_import(
        client,
        headers,
        contacts_csv([contact_row(1, "a5-foreign@example.com")]),
        blocklist_csv([]),
        dry_run=False,
    )
    assert r.status_code == 500, r.text
    assert "fr" in r.json()["detail"]

    db.expire_all()
    after = (await db.exec(select(NewsletterSubscriber))).all()
    assert len(after) == before
    assert not any(s.email == "a5-foreign@example.com" for s in after)


# ── TOR B-4 ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_missing_email_column_is_422_and_writes_nothing(
    client: AsyncClient, admin_user, db: AsyncSession
):
    headers = auth_headers(admin_user)
    before = len((await db.exec(select(NewsletterSubscriber))).all())
    r = await client.post(
        "/api/v1/marketing/subscribers/import?dry_run=false",
        headers=headers,
        files={
            "file": ("contacts.csv", b"CONTACT ID;VORNAME\n1;Anja\n", "text/csv"),
            "blocklist": ("blocklist.csv", blocklist_csv([]), "text/csv"),
        },
    )
    assert r.status_code == 422, r.text
    assert "EMAIL" in r.json()["detail"]
    db.expire_all()
    assert len((await db.exec(select(NewsletterSubscriber))).all()) == before


@pytest.mark.asyncio
async def test_a_failure_part_way_through_leaves_nothing(
    client: AsyncClient, admin_user, db: AsyncSession, monkeypatch
):
    """One transaction: all accepted rows, or none.

    A run that dies at row 50 of 96 would otherwise leave 49 rows that the next
    run skips as "already there" — and the two states are indistinguishable from
    the outside.

    The failure is injected at the flush, i.e. at the place a real database error
    would appear, rather than by mocking the endpoint.
    """
    # ⚠️ Patched on `services.marketing`, NOT on the router, and the difference
    # is the whole trap. The write path moved there in MK-4-B (`_apply_plan` →
    # `apply_plan`), because the Brevo pull needed the same one. Names inside it
    # therefore resolve in the SERVICE module's globals; a patch on
    # `api.v1.marketing.ensure_default_channel` still succeeds, still looks
    # right, and reaches nobody — the import ran to completion and this test
    # failed with "DID NOT RAISE" rather than with anything pointing here.
    #
    # The same rule as `conftest.py:187-189` and `newsletter.py:17-21`, seen
    # from the other side: patch the module the CALLER looks the name up in.
    #
    # ⚠️ AND THE NAME CHANGED IN MK-4: `apply_plan` now calls `ensure_channels`
    # (plural), because a subscriber gets a row on every channel rather than on
    # the default one. Patching `ensure_default_channel` here still succeeded,
    # still looked right, and reached nobody — the identical "DID NOT RAISE",
    # one function along. The lesson the paragraph above records is that a patch
    # aimed at a name nobody calls any more is INVISIBLE; it says nothing about
    # which name that is, so this is worth re-reading on every move of the write
    # path.
    import app.services.marketing as marketing_module

    headers = auth_headers(admin_user)
    before = len((await db.exec(select(NewsletterSubscriber))).all())

    rows = [contact_row(i, f"b4-fail-{i}@example.com") for i in range(1, 11)]
    calls = {"n": 0}
    real_ensure = marketing_module.ensure_channels

    async def explode_after_a_few(session, tenant_id):
        channels = await real_ensure(session, tenant_id)

        original_flush = session.flush

        async def flush_that_fails(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] > 5:
                raise RuntimeError("simulated database failure mid-import")
            return await original_flush(*args, **kwargs)

        session.flush = flush_that_fails
        return channels

    monkeypatch.setattr(marketing_module, "ensure_channels", explode_after_a_few)

    with pytest.raises(RuntimeError):
        await do_import(
            client, headers, contacts_csv(rows), blocklist_csv([]), dry_run=False
        )

    db.expire_all()
    after = (await db.exec(select(NewsletterSubscriber))).all()
    assert len(after) == before
    assert not any(s.email.startswith("b4-fail-") for s in after)
