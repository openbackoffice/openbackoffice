"""Click tracking (MK-6): the link table, the rewrite, and the honest verdict.

the operator chose "two numbers, honestly separated" on 2026-09-10 after being shown
that a click route cannot tell a reader from a scanner — `newsletter_public.py`
documents the mechanism for the unsubscribe GET and it applies here unchanged.
So the gates below are as much about what must NOT be counted as about what
must.
"""
from datetime import datetime, timedelta

from app.services import newsletter
from app.services.newsletter import Fetch


BASE = datetime(2026, 9, 10, 12, 0, 0)


# ── extraction ───────────────────────────────────────────────────────────────

def test_only_http_destinations_are_extracted():
    """`mailto:` is the second unsubscribe route and must stay literal."""
    body = (
        '<a href="https://a.test/x">a</a>'
        '<a href="http://b.test/">b</a>'
        '<a href="mailto:x@y.example">m</a>'
        '<a href="#top">t</a>'
    )
    assert newsletter.extract_links(body) == ["https://a.test/x", "http://b.test/"]


def test_the_same_url_escaped_and_unescaped_is_one_link():
    """`&amp;` in markup and `&` in the database have to be ONE row.

    Two rows would split one destination's count in half and neither number
    would be the truth.
    """
    en = '<a href="https://a.test/x?a=1&amp;b=2">en</a>'
    de = '<a href="https://a.test/x?a=1&b=2">de</a>'
    assert newsletter.extract_links(en, de) == ["https://a.test/x?a=1&b=2"]


# ── the open-redirect guard ──────────────────────────────────────────────────

def test_the_click_url_never_carries_its_destination():
    """The whole reason `newsletter_campaign_links` exists.

    If the target rode in a query parameter, anybody could aim the ERP at any
    site on the domain the recipients were told to trust.
    """
    url = newsletter.click_url("TOKEN", 7)
    assert url.endswith("/api/v1/marketing/c/TOKEN/7")
    assert "?" not in url and "http" not in url.split("/c/")[1]


# ── rewriting ────────────────────────────────────────────────────────────────

def test_an_unknown_destination_is_left_working():
    """The safe direction. An uncounted link still works; a link rewritten to
    an id that does not exist is dead in a mail already delivered."""
    body = '<a href="https://known.test/">k</a><a href="https://other.test/">o</a>'
    out = newsletter.rewrite_links(body, "TOK", {"https://known.test/": 3})
    assert 'href="https://other.test/"' in out
    assert "/c/TOK/3" in out


def test_rewriting_survives_an_escaped_ampersand():
    body = '<a href="https://a.test/x?a=1&amp;b=2">x</a>'
    out = newsletter.rewrite_links(body, "TOK", {"https://a.test/x?a=1&b=2": 9})
    assert "/c/TOK/9" in out
    assert "a.test" not in out


# ── the verdict ──────────────────────────────────────────────────────────────

def test_a_fetch_on_delivery_is_a_machine():
    fetches = [Fetch(1, 1, BASE + timedelta(seconds=2), "Mozilla/5.0", BASE)]
    assert newsletter.classify_fetches(fetches) == [True]


def test_a_fetch_an_hour_later_is_a_person():
    """The gate that keeps the feature honest in the other direction: if this
    ever goes True, every real click is being thrown away."""
    fetches = [Fetch(1, 1, BASE + timedelta(hours=1), "Mozilla/5.0", BASE)]
    assert newsletter.classify_fetches(fetches) == [False]


def test_one_recipient_walking_three_links_is_a_scanner():
    late = BASE + timedelta(hours=2)
    fetches = [
        Fetch(1, 1, late, "Mozilla/5.0", BASE),
        Fetch(1, 2, late + timedelta(seconds=1), "Mozilla/5.0", BASE),
        Fetch(1, 3, late + timedelta(seconds=2), "Mozilla/5.0", BASE),
    ]
    assert newsletter.classify_fetches(fetches) == [True, True, True]


def test_the_same_link_three_times_is_NOT_a_burst():
    """A person with a slow connection presses twice. The burst rule counts
    DISTINCT links for exactly this reason."""
    late = BASE + timedelta(hours=2)
    fetches = [
        Fetch(1, 5, late, "Mozilla/5.0", BASE),
        Fetch(1, 5, late + timedelta(seconds=1), "Mozilla/5.0", BASE),
        Fetch(1, 5, late + timedelta(seconds=2), "Mozilla/5.0", BASE),
    ]
    assert newsletter.classify_fetches(fetches) == [False, False, False]


def test_three_DIFFERENT_people_are_not_a_burst():
    """The burst is per recipient. Three readers opening the same mailing in
    the same second is a mailing that arrived, not a scanner."""
    late = BASE + timedelta(hours=2)
    fetches = [
        Fetch(1, 1, late, "Mozilla/5.0", BASE),
        Fetch(2, 2, late, "Mozilla/5.0", BASE),
        Fetch(3, 3, late, "Mozilla/5.0", BASE),
    ]
    assert newsletter.classify_fetches(fetches) == [False, False, False]


def test_a_declared_bot_is_caught_whenever_it_arrives():
    fetches = [Fetch(1, 1, BASE + timedelta(days=3), "Mozilla/5.0 SafeLinks", BASE)]
    assert newsletter.classify_fetches(fetches) == [True]


def test_no_send_time_means_the_age_rule_is_skipped_not_guessed():
    fetches = [Fetch(1, 1, BASE, "Mozilla/5.0", None)]
    assert newsletter.classify_fetches(fetches) == [False]


# ── the summary ──────────────────────────────────────────────────────────────

def test_the_summary_reports_both_numbers():
    late = BASE + timedelta(hours=2)
    fetches = [
        Fetch(1, 1, BASE + timedelta(seconds=1), "Mozilla/5.0", BASE),  # scanner
        Fetch(2, 1, late, "Mozilla/5.0", BASE),                          # person
        Fetch(2, 1, late + timedelta(minutes=5), "Mozilla/5.0", BASE),   # again
    ]
    assert newsletter.click_summary(fetches) == {
        "fetches": 3,
        "people": 2,
        "human_fetches": 2,
        "human_people": 1,
    }
