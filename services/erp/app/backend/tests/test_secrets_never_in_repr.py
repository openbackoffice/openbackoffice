"""A secret must not be printable by accident.

The incident, 2026-09-10: `captured_mail` in `test_login_hardening.py` failed
its `assert env_config().configured`, because `SMTP_HOST` had been emptied by
hand while the mail incident was being contained. pytest explains a failed
assertion by printing the object it was called on — so the live password of
`erp@umberworks.example`, the account the invoices go out on, stood in plain text
in the pytest output five times in one run, and therefore in the terminal
scrollback and in the saved log of that run.

**Nobody logged it.** There is no `logger.info(config)` anywhere, and adding a
rule that says "never log a credential" would not have helped: pytest prints the
repr of every test argument and of both sides of a failed assertion, and a
traceback prints locals. The printing is done by frameworks, on paths nobody
writes. The only defence that holds is that the value is not in the repr.

Two kinds of test below, and the second is the one with a future:

* the **direct** ones prove the four carriers measured on the day are clean;
* the **inventory** ones fail when a NEW secret field arrives without a mask.
  A comment asking the next person to remember is not a mechanism.
"""
import re

import pytest

SENTINEL = "SENTINEL-VALUE-THAT-MUST-NOT-BE-PRINTED"

#: What counts as a secret by its NAME. Deliberately generous: a false positive
#: costs one entry in the allowlist below, a false negative costs what 10.09.
#: cost. `token`/`hash` are in here because `password_reset_token_hash` and
#: `service_token_hash` are credentials in every sense that matters — anyone
#: holding one can act as that user.
SECRET_NAME_RE = re.compile(
    r"password|secret|api_key|token|credential|_enc$|_pass$", re.IGNORECASE
)

#: Names that MATCH the pattern above but hold no secret. Every entry is a
#: deliberate decision, not a convenience — read the reason before adding one.
NOT_ACTUALLY_SECRET = {
    # Durations, not credentials.
    "access_token_expire_minutes",
    "refresh_token_expire_days",
    # A timestamp that says when a reset token dies. Knowing the expiry of a
    # token you do not have is worth nothing.
    "password_reset_expires_at",
    # Whether TLS is used, and when 2FA was switched on. Both are settings a
    # user can see about themselves anyway.
    "smtp_use_tls",
    "totp_enabled_at",
    "totp_last_counter",
    # Booleans ABOUT a credential rather than the credential. Both are worth
    # keeping in the repr for the reason the whole exercise exists: "the
    # password could not be decrypted" and "the password came from the database
    # rather than the environment" are exactly the facts somebody is trying to
    # establish when they print one of these objects at all. Hiding them would
    # push the next debugger towards an f-string that hides nothing.
    "credentials_readable",
    "password_from_settings",
}


# ── The four carriers measured on 2026-09-10 ────────────────────────────────


def test_the_system_email_password_is_not_in_the_repr():
    """THE one that leaked. `erp@umberworks.example`, five times in one run."""
    from app.services.system_email import SystemEmailConfig

    config = SystemEmailConfig(
        host="smtp.test", port=587, user="erp@test", password=SENTINEL,
        from_email="erp@test", from_name="ERP", use_tls=True,
    )
    assert SENTINEL not in repr(config)
    assert SENTINEL not in str(config)
    # The object must stay useful for debugging — a repr that hides everything
    # is a repr people replace with an f-string that hides nothing.
    assert "smtp.test" in repr(config)


def test_neither_mailbox_password_is_in_the_repr():
    """`MailAccount` travels the whole mail path, so it is a local in every
    traceback along it and an argument in every mail test."""
    from app.services.mail_accounts import MailAccount

    account = MailAccount(
        key="k", tenant_name="t", address="a@b.test", display_name="d",
        imap_host="imap.test", imap_port=993, imap_user="u",
        imap_password=SENTINEL + "-IMAP",
        smtp_host="smtp.test", smtp_port=465, smtp_user="u",
        smtp_password=SENTINEL + "-SMTP",
    )
    assert SENTINEL not in repr(account)
    assert "a@b.test" in repr(account), "the account must still identify itself"


def test_the_application_secret_is_not_in_the_repr(monkeypatch):
    """The worst of the four, and the one nobody would have gone looking for.

    `core/secrets.py` derives the Fernet key for EVERY stored mailbox password
    and EVERY TOTP secret from `secret_key` via HKDF. This single value leaking
    is worth more than all the other secrets in the class together, because it
    unlocks them.
    """
    from app.core import config

    monkeypatch.setattr(config.settings, "secret_key", SENTINEL)
    monkeypatch.setattr(config.settings, "mail_ai_api_key", SENTINEL + "-AI")
    monkeypatch.setattr(config.settings, "smtp_password", SENTINEL + "-SMTP")

    assert SENTINEL not in repr(config.settings)


@pytest.mark.parametrize("missing", ["DATABASE_URL", "SECRET_KEY"])
def test_a_missing_required_setting_names_the_field_and_prints_no_value(monkeypatch, missing):
    """ID-3: neither has a default any more, so a missing one stops the process.

    The error must say which field is missing, and nothing else: pydantic's
    default message carries `input_value`, a cut-off print of every OTHER
    field, which put the first characters of SECRET_KEY into the error when
    DATABASE_URL was unset (measured). `hide_input_in_errors` removes it.
    """
    from pydantic import ValidationError

    from app.core.config import Settings

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:" + SENTINEL + "@h/d")
    monkeypatch.setenv("SECRET_KEY", SENTINEL + "-KEY")
    monkeypatch.delenv(missing)
    with pytest.raises(ValidationError) as caught:
        Settings(_env_file=None)
    text = str(caught.value)
    assert missing.lower() in text
    assert SENTINEL[:6] not in text


def test_the_user_model_prints_no_credential():
    """`admin_user` is an argument to a few hundred tests here, and pytest
    prints the repr of every test argument — so this object appears at the top
    of every failure report the suite produces."""
    from app.models.user import User

    user = User(
        email="probe@example.com", name="Probe",
        password_hash=SENTINEL + "-BCRYPT",
        refresh_token_hash=SENTINEL + "-REFRESH",
        service_token_hash=SENTINEL + "-SERVICE",
        password_reset_token_hash=SENTINEL + "-RESET",
        totp_secret_enc=SENTINEL + "-TOTP",
        totp_pending_token_hash=SENTINEL + "-PENDING",
    )
    assert SENTINEL not in repr(user)
    assert "probe@example.com" in repr(user), "a User must still say who it is"


# ── The inventory: a new secret field cannot arrive unmasked ─────────────────


def _unmasked(model) -> list[str]:
    return [
        name for name, info in model.model_fields.items()
        if SECRET_NAME_RE.search(name)
        and name not in NOT_ACTUALLY_SECRET
        and info.repr
    ]


def test_no_settings_field_that_looks_like_a_secret_is_printable():
    """The mechanism, not the memory.

    Adding `stripe_api_key` to `Settings` without `repr=False` fails here, on
    the day it is added, rather than the day a test breaks in front of somebody
    who then pastes the output into a chat.
    """
    from app.core.config import Settings

    leaking = _unmasked(Settings)
    assert leaking == [], (
        f"These Settings fields look like secrets and are still in the repr: "
        f"{leaking}. Give each `Field(default=..., repr=False)`, or — if it is "
        f"genuinely not a secret — add it to NOT_ACTUALLY_SECRET with a reason."
    )


def test_no_user_column_that_looks_like_a_secret_is_printable():
    from app.models.user import User

    leaking = _unmasked(User)
    assert leaking == [], (
        f"These User columns look like credentials and are still in the repr: "
        f"{leaking}. Give each `Field(default=None, repr=False)`."
    )


@pytest.mark.parametrize(
    "module_path,class_name",
    [
        ("app.services.mail_accounts", "MailAccount"),
        ("app.services.system_email", "SystemEmailConfig"),
        ("app.services.connection_settings", "BtcpayConfig"),
        ("app.services.connection_settings", "SocialConfig"),
    ],
)
def test_no_dataclass_secret_field_is_printable(module_path, class_name):
    """Same inventory for the dataclasses — they are not pydantic models,
    so `model_fields` does not reach them and they need their own pass."""
    import dataclasses
    import importlib

    klass = getattr(importlib.import_module(module_path), class_name)
    leaking = [
        f.name for f in dataclasses.fields(klass)
        if SECRET_NAME_RE.search(f.name)
        and f.name not in NOT_ACTUALLY_SECRET
        and f.repr
    ]
    assert leaking == [], (
        f"{class_name} still prints: {leaking}. Give each "
        f"`= field(repr=False)`."
    )
