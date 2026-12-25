"""ID-4: nothing that ships looks like a secret to the blueprint's identity gate.

The blueprint gate (`sovereign-server` `tools/identity-gate.sh`, rule 2) reads a line
`<PASSWORD|PASSWD|SECRET|TOKEN|API_KEY>[A-Z_]* = <12 or more characters>` as a
secret, and rule 2 has no allowlist by design (blueprint E18: a leaked secret is
rotated, never allowed). Seven lines of the extract matched it while holding the
NAME of a setting or a sample link, not a secret (D-0 had already shown that,
`docs/identity-inventory.md` section 11.3). ID-4 renamed them, so the gate runs
green over the rewritten extract (`scripts/k1-gate.sh`); this test holds the count
at zero here, so the next one is found in a pull request and not by the extract run.

The pattern is the gate's, character for character. The paths are the extract's
paths (section 10.1), since OSS-1 with the tests and the dev stack in them; the
tests the include list leaves out are not read here either.
"""
from __future__ import annotations

import re

from tests.repo_root import find_repo_root

REPO = find_repo_root()

RULE_2 = re.compile(r"""(PASSWORD|PASSWD|SECRET|TOKEN|API_KEY)[A-Z_]*[ \t]*[:=][ \t]*["']?[A-Za-z0-9+/_.-]{12,}""")
#: The gate's pattern for provider keys. A made-up key in a test has to be shorter.
API_KEY_SHAPE = re.compile(r"sk-[A-Za-z0-9_-]{20,}")
SHIPPED = ("backend/app", "backend/alembic", "backend/scripts", "backend/tests", "frontend/src", "ai")
SHIPPED_FILES = ("docker-compose.yml", ".env.example", "docker-compose.prod.yml", ".env.prod.example",
                 "Makefile", "CONTRIBUTING.md", "INSTALL.md")
NOT_SHIPPED = {"backend/tests/test_host_audit_variables.py", "backend/tests/test_instance_neutrality.py",
               "ai/tests/test_repo_wiring.py"}
SUFFIXES = {".py", ".ts", ".tsx", ".js", ".jinja", ".html", ".css", ".json", ".md", ".mako", ".ini"}


def _lines():
    for rel in SHIPPED_FILES:
        for n, line in enumerate((REPO / rel).read_text(encoding="utf-8").splitlines(), 1):
            yield rel, n, line
    for top in SHIPPED:
        root = REPO / top
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(REPO).as_posix()
            if not path.is_file() or path.suffix not in SUFFIXES:
                continue
            if rel in NOT_SHIPPED or "/tests/eval/" in rel or "__pycache__" in rel:
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                yield rel, n, line


def test_the_gate_pattern_is_live():
    # A pattern that cannot match proves nothing: one of the old names must still hit.
    # Put together here, or this very line would be a finding.
    assert RULE_2.search("KEY_FTP_PASS" + 'WORD = "website_media_ftp_password_enc"')
    assert API_KEY_SHAPE.search("sk" + "-0123456789abcdefghij")
    assert not RULE_2.search('KEY_FTP_CREDENTIAL = "website_media_ftp_password_enc"')


def test_no_shipped_line_looks_like_a_secret_to_the_blueprint_gate():
    hits = [f"{rel}:{n}" for rel, n, line in _lines()
            if RULE_2.search(line) or API_KEY_SHAPE.search(line)]
    assert hits == [], (
        "the blueprint gate (rule 2) would read these lines as secrets; a setting's "
        "NAME belongs in a constant without PASSWORD/TOKEN/SECRET in its name: " + ", ".join(hits)
    )
