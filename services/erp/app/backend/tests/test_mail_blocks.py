"""MAIL-BLOCK: blocking a sender, in the ERP and at the mail host.

The mail host is a fake cPanel behind the one factory that may dial it, so the
real client code (parameters, read-back, error reading) runs in every test.
"""
from contextlib import contextmanager
from urllib.parse import parse_qs

import httpx
import pytest
from sqlmodel import select

from tests.conftest import auth_headers, create_user_via_api
from tests.test_mail import _attachments_tmp, db, make_raw  # noqa: F401
from app.core.config import settings
from app.core.secrets import encrypt_secret
from app.models.mail import Mail
from app.models.mail_account import MailAccountConfig
from app.models.mail_block import BlockedSender
from app.services import mail_blocks, mail_filter_host as host, mail_health, mail_transport
from app.services.mail_accounts import get_account
from app.services.mail_imap import ingest_message

URL = "/api/v1/mail/blocked-senders"
_uid = iter(range(910_000, 999_999))


class FakeHost:
    def __init__(self):
        self.rules: dict[tuple[str, str], dict] = {}
        self.calls: list[str] = []
        self.status = 200
        self.html = False
        self.prefix = "/home/x/mail/y"
        self.folders = [b'(\\HasNoChildren) "." INBOX', b'(\\HasNoChildren \\Junk) "." INBOX.Junk']

    def answer(self, request: httpx.Request) -> httpx.Response:
        function = request.url.path.rsplit("/", 1)[1]
        self.calls.append(function)
        if self.status != 200:
            return httpx.Response(self.status, text="Access denied")
        if self.html:
            return httpx.Response(200, text="<html>Webmail login</html>")
        q = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        key = (q["account"], q.get("filtername", ""))
        data = None
        if function == "store_filter":
            self.rules[key] = q
        elif function == "get_filter":
            data = {"actions": [{"action": "save", "dest": self.prefix + self.rules[key]["dest1"]}]}
        elif function == "list_filters":
            data = [{"filtername": n} for a, n in self.rules if a == q["account"]]
        elif function == "delete_filter":
            del self.rules[key]
        return httpx.Response(200, json={"status": 1, "errors": None, "data": data})


@pytest.fixture
def mail_host(monkeypatch):
    fake = FakeHost()

    @contextmanager
    def _webmail(host_name, *, timeout):  # noqa: ARG001
        with httpx.Client(base_url="https://x", transport=httpx.MockTransport(fake.answer)) as c:
            yield c

    class _Imap:
        def login(self, *a): ...
        def list(self):
            return "OK", fake.folders

    @contextmanager
    def _imap(host_name, port, *, timeout):  # noqa: ARG001
        yield _Imap()

    monkeypatch.setattr(host, "webmail_client", _webmail)
    monkeypatch.setattr(host, "imap_connection", _imap)
    return fake


@pytest.fixture
async def boxes(db, tenants, fern42_user):  # noqa: F811
    """A shared mailbox per company, and one personal one."""
    umber, fern42 = tenants
    rows = {}
    for key, tenant, owner in (
        ("blk-umber", umber, None), ("blk-farm", fern42, None), ("blk-own", fern42, fern42_user.id),
    ):
        rows[key] = MailAccountConfig(
            key=key, scope="personal" if owner else "company", tenant_id=tenant.id,
            owner_user_id=owner, address=f"{key}@own.example", display_name=key,
            imap_host="h", imap_user=key, imap_password_enc=encrypt_secret("p"),
        )
        db.add(rows[key])
    await db.commit()
    ids = {k: r.id for k, r in rows.items()}
    yield ids
    await db.rollback()
    for m in (await db.exec(select(Mail).where(Mail.account_key.in_(list(ids))))).all():
        await db.delete(m)
    for b in (await db.exec(
        select(BlockedSender).where(BlockedSender.mail_account_id.in_(list(ids.values())))
    )).all():
        await db.delete(b)
    await db.commit()
    for i in ids.values():
        row = await db.get(MailAccountConfig, i)
        if row:
            await db.delete(row)
    await db.commit()


async def receive(db, key, from_addr, subject="Offer") -> Mail:  # noqa: F811
    account = await get_account(db, key)
    mail = await ingest_message(
        db, account, account.tenant_id, "INBOX", next(_uid),
        make_raw(subject=subject, from_addr=from_addr),
    )
    await db.commit()
    return mail


async def deleted(db, mail) -> bool:  # noqa: F811
    return (await db.exec(
        select(Mail.soft_deleted).where(Mail.id == mail.id)
    )).one()


# ── The rule itself ──────────────────────────────────────────────


def _hits(kind, value, header):
    ops = {"contains": lambda t: t in header, "is": lambda t: t == header,
           "ends": lambda t: header.endswith(t)}
    return any(ops[op](text) for op, text in host.rule_conditions(kind, value))


@pytest.mark.parametrize("header, hit", [
    ("Shop <news@shop.example>", True),
    ("news@shop.example", True),
    ("Shop <news@shop.example.org>", False),
    ("news@shop.example.org", False),
    ("Shop <news@mail.shop.example>", False),
])
def test_domain_rule_stops_at_the_exact_domain(header, hit):
    assert _hits("domain", "shop.example", header) is hit


def test_address_rule_does_not_catch_a_longer_address():
    assert _hits("address", "news@shop.example", "Shop <news@shop.example>")
    assert not _hits("address", "news@shop.example", "Shop <old-news@shop.example>")


@pytest.mark.parametrize("lines, path", [
    ([b'(\\HasNoChildren) "." INBOX.spam', b'(\\Junk) "." INBOX.Junk'], "/.Junk"),
    ([b'(\\HasNoChildren) "." INBOX.spam'], "/.spam"),
    ([b'(\\HasNoChildren) "/" "Junk E-mail"'], "/.Junk E-mail"),
    ([b'(\\HasNoChildren) "." INBOX.Sent'], None),
])
def test_spam_folder_is_the_servers_own_mark_first(lines, path):
    assert host.spam_folder_path(lines) == path


def test_a_sender_the_filter_syntax_would_expand_is_refused():
    assert mail_blocks.split_sender("a${run{x}}@shop.example") == ("", "")
    assert mail_blocks.split_sender("News@Shop.Example") == ("news@shop.example", "shop.example")


def test_the_webmail_door_has_the_same_guard_as_imap(monkeypatch):
    monkeypatch.setattr(settings, "mail_outbound_enabled", False)
    with pytest.raises(mail_transport.MailOutboundDisabled):
        with mail_transport.webmail_client("mail.invalid", timeout=1):
            raise AssertionError("connected")


# ── Blocking ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_block_hides_old_and_new_mail_and_writes_one_rule_per_mailbox(
    client, admin_user, boxes, db, mail_host,  # noqa: F811
):
    old = await receive(db, "blk-farm", "news@ads.shop.example")
    receipt = await receive(db, "blk-farm", "till@shop.example", "Receipt")
    r = await client.post(URL, headers=auth_headers(admin_user),
                          json={"mail_id": old.id, "kind": "domain"})
    assert r.status_code == 201, r.text
    body = r.json()
    ours = [b for b in body["blocks"] if b["mailbox"].startswith("blk-")]
    assert {b["mailbox"] for b in ours} == {"blk-umber@own.example", "blk-farm@own.example"}
    assert {b["server_state"] for b in ours} == {"active"}
    assert body["hidden_count"] == 1

    rule = mail_host.rules[("blk-farm@own.example", "ERP block ads.shop.example")]
    assert (rule["action1"], rule["dest1"]) == ("save", "/.Junk")
    assert await deleted(db, old) and not await deleted(db, receipt)
    # Without the host's help, e.g. a mail that was already on its way.
    assert await deleted(db, await receive(db, "blk-umber", "other@ads.shop.example"))
    assert not await deleted(db, await receive(db, "blk-farm", "till@shop.example"))


@pytest.mark.asyncio
async def test_personal_mailbox_is_only_covered_by_its_owner(
    client, admin_user, fern42_user, boxes, db, mail_host,  # noqa: F811
):
    shared = await receive(db, "blk-farm", "news@ads.example")
    private = await receive(db, "blk-own", "news@ads.example")
    admin, owner = auth_headers(admin_user), auth_headers(fern42_user)

    assert (await client.get(URL + "/preview", headers=admin,
                             params={"mail_id": private.id})).status_code == 404
    preview = (await client.get(URL + "/preview", headers=admin,
                                params={"mail_id": shared.id})).json()
    assert preview["options"][0]["mail_count"] == 1
    assert "blk-own@own.example" not in preview["mailboxes"]
    await client.post(URL, headers=admin, json={"mail_id": shared.id, "kind": "address"})
    assert not await deleted(db, private)

    r = await client.post(URL, headers=owner, json={"mail_id": private.id, "kind": "address"})
    assert r.status_code == 201, r.text
    assert await deleted(db, private)
    own = next(b for b in r.json()["blocks"] if b["mailbox"] == "blk-own@own.example")
    listed = (await client.get(URL, headers=admin)).json()
    assert own["id"] not in [b["id"] for b in listed]
    assert (await client.delete(f"{URL}/{own['id']}", headers=admin)).status_code == 404
    assert (await client.post(f"{URL}/{own['id']}/retry", headers=admin)).status_code == 404


@pytest.mark.asyncio
async def test_a_user_of_one_company_never_touches_the_others_mailbox(
    client, admin_user, tenants, boxes, db, mail_host,  # noqa: F811
):
    """Tenant isolation."""
    fern42 = tenants[1]
    await create_user_via_api(client, auth_headers(admin_user), fern42.id,
                              "blk-farm-only@example.com", tenant_ids=[fern42.id])
    login = await client.post("/api/v1/auth/login", data={
        "username": "blk-farm-only@example.com", "password": "TestPass123"})
    assert login.status_code == 200, login.text
    farm = {"Authorization": f"Bearer {login.json()['access_token']}"}
    umber_mail = await receive(db, "blk-umber", "news@ads.example")
    farm_mail = await receive(db, "blk-farm", "news@ads.example")
    assert (await client.post(URL, headers=farm, json={
        "mail_id": umber_mail.id, "kind": "address"})).status_code == 404
    await client.post(URL, headers=farm, json={"mail_id": farm_mail.id, "kind": "address"})
    assert await deleted(db, farm_mail) and not await deleted(db, umber_mail)
    assert ("blk-umber@own.example", "ERP block news@ads.example") not in mail_host.rules

    await client.post(URL, headers=auth_headers(admin_user),
                      json={"mail_id": umber_mail.id, "kind": "address"})
    listed = (await client.get(URL, headers=farm)).json()
    assert "blk-umber@own.example" not in [b["mailbox"] for b in listed]


@pytest.mark.asyncio
@pytest.mark.parametrize("sender, kind, word", [
    ("x@own.example", "address", "own mail domains"),
    ("bookings@nb.example", "address", "Bookings and payments"),
    ("payout@mail.airbnb.com", "domain", "Bookings and payments"),
    ("mailer-daemon@relay.example", "address", "Delivery failure"),
    ("spammer@gmail.com", "domain", "public mail provider"),
])
async def test_senders_the_system_needs_cannot_be_blocked(
    client, admin_user, boxes, db, mail_host, monkeypatch, sender, kind, word,  # noqa: F811
):
    monkeypatch.setattr(settings, "nightsbridge_senders", "bookings@nb.example")
    mail = await receive(db, "blk-farm", sender)
    r = await client.post(URL, headers=auth_headers(admin_user),
                          json={"mail_id": mail.id, "kind": kind})
    assert r.status_code == 422 and word in r.json()["detail"]
    assert mail_host.calls == [] and not await deleted(db, mail)


# ── When the mail host does not play along ───────────────────────


async def _block_farm(client, user, db, mail_host):  # noqa: F811
    mail = await receive(db, "blk-farm", "news@ads.example")
    r = await client.post(URL, headers=auth_headers(user),
                          json={"mail_id": mail.id, "kind": "address"})
    assert r.status_code == 201, r.text
    assert await deleted(db, mail)
    return next(b for b in r.json()["blocks"] if b["mailbox"] == "blk-farm@own.example")


@pytest.mark.asyncio
async def test_refused_password_is_one_attempt_and_counts(
    client, admin_user, boxes, db, mail_host,  # noqa: F811
):
    mail_host.status = 401
    block = await _block_farm(client, admin_user, db, mail_host)
    assert block["server_state"] == "failed" and "password" in block["server_error"]
    row = (await db.exec(select(
        MailAccountConfig.consecutive_auth_failures, MailAccountConfig.active,
    ).where(MailAccountConfig.id == boxes["blk-farm"]))).one()
    assert tuple(row) == (1, True)
    assert mail_health.is_auth_error(host.FilterHostAuthError("x"))


@pytest.mark.asyncio
async def test_host_without_filters_keeps_the_block_here_and_unblock_works(
    client, admin_user, boxes, db, mail_host,  # noqa: F811
):
    mail_host.html = True
    block = await _block_farm(client, admin_user, db, mail_host)
    assert block["server_state"] == "failed"
    assert (await db.exec(select(MailAccountConfig.consecutive_auth_failures).where(
        MailAccountConfig.id == boxes["blk-farm"]))).one() == 0

    headers = auth_headers(admin_user)
    mail_host.html = False
    r = await client.post(f"{URL}/{block['id']}/retry", headers=headers)
    assert r.json()["server_state"] == "active" and r.json()["server_error"] is None

    # An active rule that cannot be removed keeps its row.
    mail_host.html = True
    assert (await client.delete(f"{URL}/{block['id']}", headers=headers)).status_code == 502
    mail_host.html = False
    assert (await client.delete(f"{URL}/{block['id']}", headers=headers)).status_code == 204
    assert ("blk-farm@own.example", "ERP block news@ads.example") not in mail_host.rules
    assert not await deleted(db, await receive(db, "blk-farm", "news@ads.example"))


@pytest.mark.asyncio
async def test_a_rule_with_the_wrong_folder_is_taken_out_again(
    client, admin_user, boxes, db, mail_host,  # noqa: F811
):
    mail_host.prefix = "/home/x/mail/y/.Junk"
    block = await _block_farm(client, admin_user, db, mail_host)
    assert block["server_state"] == "failed" and "wrong folder" in block["server_error"]
    assert mail_host.rules == {}
