"""The bell's sources, backend and frontend, held equal.

From 2026-11-01 (UPD-1, the admin-only `updates` source) to 2026-11-23 the
backend sent a source the frontend's hint table did not know, and the lookup
had no fallback: Settings -> Profile crashed for every admin ("Something went
wrong on this page"). Found when the BOT-1a run-through opened that page. No
test could see it, because the two lists live in two languages. This one reads
the frontend's files as text, the way `test_messenger.py` holds the arming
script's channel list.
"""
import re

from app.services.notifications_feed import SOURCES
from tests.repo_root import REPO

# `parents[2]` is `/` in the dev container, where only the backend is mounted:
# the two tests below then failed on a missing file and read as environment
# noise, which is exactly what `repo_root` exists to stop (found 2026-12-11,
# three such failures in one full run).
FRONTEND = REPO / "frontend" / "src"


def _type_keys() -> set[str]:
    text = (FRONTEND / "lib" / "types.ts").read_text(encoding="utf-8")
    block = re.search(r"export type NotificationSourceKey =(.*?);", text, re.S)
    assert block, "NotificationSourceKey not found in frontend/src/lib/types.ts"
    return set(re.findall(r'"([a-z_]+)"', block.group(1)))


def _hint_keys() -> set[str]:
    text = (FRONTEND / "components" / "settings" / "NotificationSection.tsx").read_text(encoding="utf-8")
    block = re.search(r"const SOURCE_HINTS[^=]*=\s*\{(.*?)\n\};", text, re.S)
    assert block, "SOURCE_HINTS not found in NotificationSection.tsx"
    return set(re.findall(r"^\s*([a-z_]+):", block.group(1), re.M))


def test_frontend_type_lists_every_backend_source():
    assert _type_keys() == set(SOURCES)


def test_every_source_has_a_hint_in_the_profile_page():
    assert _hint_keys() == set(SOURCES)
