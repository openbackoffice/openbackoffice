"""New migrations write no instance values (ID-3, identity pass 5e, finding M-F3).

Until ID-2, a migration that had to give instance A one of its values (a
channel, a prompt, an alias list) gated the write on a slug: `WHERE name =
'<slug>'`, or the marker `EXISTS (SELECT 1 FROM tenants WHERE name = '<slug>')`.
A slug comes from a display name (`services/tenant_admin.py`), so any other
installation with a company of the same name passes the gate and gets instance
A's values (`docs/identity-inventory.md` §5.4, M-F3).

The rule decided in ID-3 (operator, 2026-11-18): **migrations after
`CUTOFF` carry schema and neutral defaults only.** A value that belongs to one
installation is set by its operator (the UI, the API, or a script in that
installation's own host layer, which the shipped extract does not contain).
The migrations up to `CUTOFF` are applied history and stay as they are.

This test does not try to recognise "an instance value" in general; it bans
the two gate shapes that every such write so far has needed. A migration that
looks a tenant up by slug or a user by address is the sign, whatever it writes.
"""
from __future__ import annotations

import re
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND = Path(__file__).resolve().parents[1]

#: The head when the rule was made. Everything up to and including it is
#: history; everything that descends from it is held to the rule.
CUTOFF = "a7f2c9e4b1d6"

#: The gate shapes. Case-insensitive, whitespace-tolerant, so a reformatted
#: string does not slip through.
GATE_SHAPES = {
    "tenant looked up by slug": re.compile(r"\bFROM\s+tenants\s+WHERE\s+name\s*(=|IN\b)", re.I),
    "user looked up by address": re.compile(r"\bFROM\s+users\s+WHERE\s+email\s*(=|IN\b)", re.I),
}


def gate_findings(source: str) -> list[str]:
    """The gate shapes found in one migration's source."""
    # Flattened first: the SQL of a gate is often split over several adjacent
    # string literals and lines ("… FROM tenants "\n"WHERE name = …"), so
    # whitespace is collapsed and literal boundaries (with an f/r/b prefix)
    # are glued together before matching.
    flat = re.sub(r"\s+", " ", source)
    flat = re.sub(r"[\"'] ?[fbrFBR]{0,2}[\"']", "", flat)
    return [shape for shape, rx in GATE_SHAPES.items() if rx.search(flat)]


def _revisions_after_cutoff() -> list:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    assert script.get_revision(CUTOFF) is not None, "CUTOFF is not a revision any more"
    return [
        rev
        for rev in script.walk_revisions(base=CUTOFF, head="heads")
        if rev.revision != CUTOFF
    ]


def test_no_migration_after_the_cutoff_gates_on_a_slug_or_an_address() -> None:
    offenders = []
    for rev in _revisions_after_cutoff():
        source = Path(rev.path).read_text(encoding="utf-8")
        for finding in gate_findings(source):
            offenders.append(f"{Path(rev.path).name}: {finding}")
    assert not offenders, (
        "A migration after the instance-value rule (ID-3) gates on a slug or an "
        "address. Migrations carry schema and neutral defaults only; a value for "
        "one installation is set by its operator. Offenders: " + "; ".join(offenders)
    )


def test_the_check_recognises_both_gate_shapes() -> None:
    """The ban can fail: each shape, as the old migrations wrote it."""
    marker = "op.execute(\"UPDATE x SET y = 1 WHERE EXISTS (SELECT 1 FROM tenants WHERE name = 'abc')\")"
    split = 'sa.text("INSERT INTO t SELECT id FROM tenants "\n    "WHERE name = :slug")'
    by_mail = "op.execute(\"INSERT INTO p SELECT id FROM users WHERE email = 'a@b.example'\")"
    neutral = "op.execute(\"INSERT INTO t SELECT id FROM tenants\")"
    assert gate_findings(marker)
    assert gate_findings(split), "a gate split over two literals must still count"
    assert gate_findings(by_mail)
    assert not gate_findings(neutral)


def test_the_check_recognises_the_gates_history_actually_wrote() -> None:
    """Against real files, not only hand-written samples: the marker migration
    and the two that use its marker are recognised."""
    versions = BACKEND / "alembic" / "versions"
    for rev in ("d1f4a2c7e9b3", "e2b7c4d9a1f3", "f2c7a48b6e15"):
        path = next(versions.glob(f"{rev}_*.py"))
        assert gate_findings(path.read_text(encoding="utf-8")), rev
