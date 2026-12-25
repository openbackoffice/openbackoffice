"""
Knowledge-base structure tests (Session 19): topics, company derivation and
wikilink resolution.

CRITICAL invariant, tested here and never to be weakened: the generated topic
index at `wiki/00_Topic_Index.md` sits ABOVE the whitelist and also indexes
private areas. Parsing it must not leak a single private topic name — a topic
only becomes visible through a whitelisted file that carries it.

Session TI-A (2026-08-13): the ERP no longer consumes that index in production
— `KB_TOPIC_INDEX_ENABLED` defaults to False (TOPIC-INDEX.md §9). That would
have quietly turned the CRITICAL test above into a tautology: with no index
there is no private topic name that COULD leak, and the assertion would pass
without testing anything. So the `structured_kb` fixture switches the consumer
ON, and every test that was written about the index keeps testing exactly what
it tested before. The OFF position — the one production runs — has its own
fixture and its own tests further down; both positions are covered.
"""
import pytest

from app.services import kb_structure as structure
from app.services.knowledge import PUBLIC_PREFIXES, KnowledgeService, knowledge_service

PREFIXES = PUBLIC_PREFIXES
#: ID-2: the folder map is built from the companies (as the suite's conftest
#: seeds them), no longer read from a constant.
FOLDERS = structure.tenant_folders([
    ("fern42", "Fern42 (Pty) Ltd", None, None),
    ("umber_works", "Umber Works (Pty) Ltd", None, None),
])


# ── Pure derivations ─────────────────────────────────────────────────────────

def test_tenant_from_company_folder():
    assert structure.derive_tenant("wiki/company/Fern42 Pty Ltd/x/y.md", PREFIXES, FOLDERS) == "fern42"
    assert structure.derive_tenant("wiki/company/Umber Works/SARS/y.md", PREFIXES, FOLDERS) == "umber_works"


def test_tenant_none_for_subject_folders():
    """Most of the corpus is filed by subject and belongs to both companies."""
    assert structure.derive_tenant("wiki/company/Rentals/Bruno/lease.md", PREFIXES, FOLDERS) is None
    assert structure.derive_tenant("wiki/company/loose.md", PREFIXES, FOLDERS) is None


def test_tenant_folder_spelling_variants():
    for folder, expected in [
        ("Fern42", "fern42"),
        ("fern 42", "fern42"),
        ("Umber Works (Pty) Ltd", "umber_works"),
    ]:
        assert structure.derive_tenant(f"wiki/company/{folder}/a/b.md", PREFIXES, FOLDERS) == expected


# ── ID-2: the folder map comes from the companies ────────────────────────────

def test_folder_map_comes_from_slug_display_and_legal_name():
    folders = structure.tenant_folders([
        ("acme", "Acme Lodge", "Acme Holdings (Pty) Ltd", None),
    ])
    for folder in ("acme", "Acme Lodge", "acme-lodge", "Acme Holdings (Pty) Ltd", "ACME HOLDINGS PTY LTD"):
        assert structure.derive_tenant(f"wiki/company/{folder}/a/b.md", PREFIXES, folders) == "acme", folder
    assert structure.derive_tenant("wiki/company/Acme Archive/a/b.md", PREFIXES, folders) is None


def test_a_folder_two_companies_could_claim_belongs_to_neither():
    """A shared spelling must not hand the files to whichever company came
    first: that decides who may READ them (`knowledge._visible`)."""
    folders = structure.tenant_folders([
        ("north", "Ridge", None, None),
        ("south", "South", None, ["Ridge"]),
    ])
    assert structure.derive_tenant("wiki/company/Ridge/a/b.md", PREFIXES, folders) is None
    assert structure.derive_tenant("wiki/company/North/a/b.md", PREFIXES, folders) == "north"
    assert structure.derive_tenant("wiki/company/South/a/b.md", PREFIXES, folders) == "south"


def test_no_company_no_assignment():
    """A fresh installation: nothing is a company folder, everything is shared."""
    assert structure.derive_tenant("wiki/company/Fern42/a/b.md", PREFIXES, {}) is None


#: The alias list that sat in kb_structure until ID-2 comes back as
#: `kb_folder_aliases` from migration e2b7c4d9a1f3. The migration is applied
#: history and does not change, so it is the reference here; this pins that the
#: derived map assigns every one of its spellings, whatever the companies'
#: display and legal names are. Read from the migration, not repeated: the test
#: ships, and the extract rewrites the names in the migration.
def test_instance_a_folders_are_assigned_as_before():
    # By path: `alembic` as a package name is the installed library.
    import importlib.util
    from pathlib import Path

    path = next((Path(__file__).parents[1] / "alembic" / "versions").glob("e2b7c4d9a1f3_*.py"))
    spec = importlib.util.spec_from_file_location("id2_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    folders = structure.tenant_folders([
        (slug, None, None, list(aliases))
        for slug, aliases in migration.KB_FOLDER_ALIASES.items()
    ])
    assert len(migration.KB_FOLDER_ALIASES) == 2
    for slug, aliases in migration.KB_FOLDER_ALIASES.items():
        # Input and expectation share a source, so its shape is pinned here: a
        # list somebody shortened would otherwise pass without a word.
        assert len(aliases) == 4, slug
        assert aliases[2].endswith(" pty ltd") and aliases[3].endswith(" (pty) ltd"), slug
        for alias in aliases:
            for spelling in (alias, alias.title(), alias.upper()):
                got = structure.derive_tenant(f"wiki/company/{spelling}/a/b.md", PREFIXES, folders)
                assert got == slug, spelling


def test_folder_topic_skips_the_company_folder():
    assert structure.derive_folder_topic(
        "wiki/company/Umber Works/Town Planning/minutes.md", PREFIXES, FOLDERS
    ) == "Town Planning"
    assert structure.derive_folder_topic(
        "wiki/company/Umber Works/Accounting/Creditors/x.md", PREFIXES, FOLDERS
    ) == "Accounting"
    assert structure.derive_folder_topic(
        "wiki/company/Rentals/Bruno/lease.md", PREFIXES, FOLDERS
    ) == "Rentals"


def test_folder_topic_uncategorised_for_loose_files():
    assert structure.derive_folder_topic("wiki/company/loose.md", PREFIXES, FOLDERS) == structure.UNCATEGORISED
    assert structure.derive_folder_topic(
        "wiki/company/Umber Works/direct.md", PREFIXES, FOLDERS
    ) == structure.UNCATEGORISED


def test_erp_export_folder_gets_a_readable_topic():
    assert structure.derive_folder_topic(
        "raw/company/erp/erp-person-1-jane-doe.md", PREFIXES, FOLDERS
    ) == structure.ERP_EXPORT_TOPIC


def test_fold_key_treats_separators_as_equal():
    """The index writes `Umber_PreApp_Minutes`, the disk has `Umber PreApp Minutes.md`."""
    assert structure.fold_key("Umber_PreApp_Minutes") == structure.fold_key("Umber PreApp Minutes")
    assert structure.fold_key("Müller-Vertrag") == structure.fold_key("mueller vertrag")


def test_link_stem_drops_area_prefix_and_extension():
    assert structure.link_stem("meta/reconciliation-notes") == "reconciliation-notes"
    assert structure.link_stem("raw/juniper-factsheet.md") == "juniper-factsheet"


def test_extract_wikilinks_deduplicates_and_ignores_labels():
    links = structure.extract_wikilinks("See [[a|Label A]] and [[b]] and [[a]] again.")
    assert links == ["a", "b"]


def test_extract_title_prefers_h1():
    assert structure.extract_title("<!-- generated -->\n\n# Real Title\n\ntext") == "Real Title"
    assert structure.extract_title("no heading here") is None


def test_extract_title_rejects_a_path_shaped_h1():
    """Real corpus: converted PDFs open with their SOURCE PATH as the H1.

    Taking it literally filled the file list with near-identical 90-character
    paths where the filename-derived title read fine.
    """
    assert structure.extract_title(
        "# Company Documents / Umber Works/Accounting/Creditors/x.xlsx\n"
    ) is None
    assert structure.extract_title("# " + "a" * 120) is None


def test_parse_topic_index_reads_headings_and_subheadings():
    parsed = structure.parse_topic_index("\n".join([
        "# Topic Index",
        "",
        "Intro paragraph with a [[stray-link]] that belongs to no topic.",
        "",
        "## 🏠 Property & Real Estate",
        "- [[erf-100|Erf 100]] — Zentrales Grundstück",
        "### Town Planning & Rezoning",
        "- [[preapp|Pre-App Minutes]] — Protokoll",
    ]))
    assert parsed["erf 100"].topic == "Property & Real Estate"
    assert parsed["erf 100"].subtopic is None
    assert parsed["preapp"].topic == "Property & Real Estate"
    assert parsed["preapp"].subtopic == "Town Planning & Rezoning"
    assert parsed["erf 100"].description == "Zentrales Grundstück"
    # The intro paragraph is not a topic entry.
    assert "stray link" not in parsed


# ── Integration against a KB shaped like the real one ────────────────────────

def _write_structured_corpus(tmp_path):
    """A temp KB mirroring the the production box layout: two company folders, subject
    folders beside them, loose files, a private area and a generated index."""
    def write(rel: str, content: str) -> None:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    write("wiki/company/Fern42 Pty Ltd/Accounting/Creditors/booking-invoice.md",
          "# Booking.com invoice\n\nCommission for July.")
    write("wiki/company/Umber Works/Town Planning/preapp-minutes.md",
          "# Pre-application minutes\n\nSee [[bruno-lease]] and [[does-not-exist]].")
    write("wiki/company/Rentals/bruno-lease.md",
          "# Bruno lease\n\nMonthly rental agreement.")
    write("wiki/company/loose-note.md", "A note with no folder and no H1.")
    write("topics/bitcoin/lightning.md", "# Lightning\n\nPrivate notes.")
    write(structure.TOPIC_INDEX_PATH, "\n".join([
        "# Topic Index",
        "",
        "## 🏠 Property & Real Estate",
        "- [[preapp-minutes|Pre-App Minutes]] — Protokoll des Pre-App-Meetings",
        "### Town Planning & Rezoning",
        "- [[bruno-lease|Bruno Lease]] — Mietvertrag",
        "",
        "## ₿ Bitcoin",
        "- [[lightning|Lightning]] — private notes",
    ]))
    return tmp_path


def _point_service_at(monkeypatch, tmp_path, *, index_enabled: bool):
    from app.core import config
    monkeypatch.setattr(config.settings, "knowledge_base_path", str(tmp_path))
    monkeypatch.setattr(config.settings, "kb_topic_index_enabled", index_enabled)
    knowledge_service.apply_overrides({})  # global module state, reset per test
    knowledge_service.apply_tenant_folders(FOLDERS)  # what kb.tenant_context pushes


@pytest.fixture
def structured_kb(monkeypatch, tmp_path):
    """The corpus above WITH the topic index consumed.

    The flag is explicit and True: production has run with it False since
    2026-08-13 (TOPIC-INDEX.md §9), and every test below this fixture is a
    statement about what the index does — including the CRITICAL whitelist one,
    which only tests anything while there is an index to leak from.
    """
    _write_structured_corpus(tmp_path)
    _point_service_at(monkeypatch, tmp_path, index_enabled=True)
    return tmp_path


@pytest.fixture
def structured_kb_index_off(monkeypatch, tmp_path):
    """The same corpus, the same index file on disk — and nobody reading it.

    This is the production shape since 2026-08-13. The index file is written
    deliberately: "the ERP ignores it" has to be tested against a corpus where
    ignoring it is a choice, not the absence of an alternative.
    """
    _write_structured_corpus(tmp_path)
    _point_service_at(monkeypatch, tmp_path, index_enabled=False)
    return tmp_path


def test_topic_from_index_wins_over_folder(structured_kb):
    svc = KnowledgeService()
    files = {f.path: f for f in svc.list_files()}
    bruno = files["wiki/company/Rentals/bruno-lease.md"]
    # Folder would say "Rentals"; the curated index says otherwise.
    assert bruno.topic == "Property & Real Estate"
    assert bruno.subtopic == "Town Planning & Rezoning"


def test_topic_falls_back_to_folder(structured_kb):
    svc = KnowledgeService()
    files = {f.path: f for f in svc.list_files()}
    invoice = files["wiki/company/Fern42 Pty Ltd/Accounting/Creditors/booking-invoice.md"]
    assert invoice.topic == "Accounting"
    assert invoice.tenant == "fern42"
    assert invoice.relation_hint == "supplier"  # unchanged from Session 2.7


def test_private_topic_never_becomes_visible(structured_kb):
    """CRITICAL: the index names a Bitcoin topic; no whitelisted file carries it."""
    svc = KnowledgeService()
    labels = {t.topic for t in svc.topics()}
    assert "Bitcoin" not in labels
    assert not any("bitcoin" in t.slug for t in svc.topics())


def test_topics_carry_counts_and_companies(structured_kb):
    svc = KnowledgeService()
    by_label = {t.topic: t for t in svc.topics()}
    assert by_label["Accounting"].file_count == 1
    assert by_label["Accounting"].tenants == ["fern42"]
    assert by_label["Property & Real Estate"].curated is True
    # The catch-all is pinned last so it never heads the list.
    assert svc.topics()[-1].topic == structure.UNCATEGORISED


def test_title_comes_from_h1_with_path_fallback(structured_kb):
    svc = KnowledgeService()
    files = {f.path: f for f in svc.list_files()}
    assert files["wiki/company/Rentals/bruno-lease.md"].title == "Bruno lease"
    assert files["wiki/company/loose-note.md"].title == "Loose Note"  # no H1


def test_file_detail_resolves_links_and_backlinks(structured_kb):
    svc = KnowledgeService()
    _content, meta, links, backlinks = svc.file_detail(
        "wiki/company/Umber Works/Town Planning/preapp-minutes.md"
    )
    assert meta.tenant == "umber_works"
    resolved = {lnk.target: lnk.path for lnk in links}
    assert resolved["bruno-lease"] == "wiki/company/Rentals/bruno-lease.md"
    assert resolved["does-not-exist"] is None  # an unresolved link is a fact too
    assert backlinks == []

    # ... and the other side sees the backlink.
    _c, _m, _l, back = svc.file_detail("wiki/company/Rentals/bruno-lease.md")
    assert [b.path for b in back] == [
        "wiki/company/Umber Works/Town Planning/preapp-minutes.md"
    ]


def test_filters_by_topic_and_company(structured_kb):
    svc = KnowledgeService()
    paths = [f.path for f in svc.list_files(topic="accounting")]
    assert paths == ["wiki/company/Fern42 Pty Ltd/Accounting/Creditors/booking-invoice.md"]
    assert [f.path for f in svc.list_files(tenant="umber_works")] == [
        "wiki/company/Umber Works/Town Planning/preapp-minutes.md"
    ]


def test_active_company_orders_but_never_hides(structured_kb):
    """D103: the active company ranks first, the other one still shows."""
    svc = KnowledgeService()
    paths = [f.path for f in svc.list_files(active_tenant="fern42")]
    assert paths[0].startswith("wiki/company/Fern42 Pty Ltd/")
    assert any("Umber Works" in p for p in paths)


def test_rights_axis_hides_a_forbidden_company(structured_kb):
    """The OTHER axis: a company the user may not hold at all disappears.

    Untagged, shared files stay — hiding those would empty the KB for a
    single-company user.
    """
    svc = KnowledgeService()
    paths = [f.path for f in svc.list_files(allowed_tenants=frozenset({"fern42"}))]
    assert not any("Umber Works" in p for p in paths)
    assert "wiki/company/Rentals/bruno-lease.md" in paths
    assert not any("Umber" in h.path for h in svc.search("minutes", allowed_tenants=frozenset({"fern42"})))


def test_overrides_beat_both_derivations(structured_kb):
    svc = KnowledgeService()
    path = "wiki/company/Rentals/bruno-lease.md"
    knowledge_service.apply_overrides({path: "Rental Contracts"})
    files = {f.path: f for f in svc.list_files()}
    assert files[path].topic == "Rental Contracts"
    assert files[path].subtopic is None
    knowledge_service.apply_overrides({})
    assert {f.path: f for f in svc.list_files()}[path].topic == "Property & Real Estate"


# ── The switch in its OFF position (Session TI-A, TOPIC-INDEX.md §9) ─────────
#
# Everything above describes the index doing its job. These describe production
# since 2026-08-13: the file is still on disk, the ERP walks past it.

def test_the_index_is_not_read_when_the_consumer_is_off(structured_kb_index_off):
    """The one assertion the decision in §9 actually makes."""
    svc = KnowledgeService()
    files = {f.path: f for f in svc.list_files()}
    bruno = files["wiki/company/Rentals/bruno-lease.md"]
    # With the index: "Property & Real Estate" / "Town Planning & Rezoning".
    assert bruno.topic == "Rentals"      # the folder, and only the folder
    assert bruno.subtopic is None
    assert not any(t.curated for t in svc.topics())
    assert "Property & Real Estate" not in {t.topic for t in svc.topics()}


def test_switching_the_index_off_hides_no_file(monkeypatch, tmp_path):
    """The promise attached to the decision: labels change, reach does not.

    Measured on the box before the change (§8): 2'136 visible files, 47 topics,
    180 of them curated. Afterwards the file count has to be the SAME 2'136 —
    only the etiquette changes. That is this test at fixture scale.
    """
    _write_structured_corpus(tmp_path)

    # warm() forces a rescan: the root is the same in both halves, so the
    # 60-second index TTL would otherwise serve the first result twice and the
    # comparison would prove nothing.
    _point_service_at(monkeypatch, tmp_path, index_enabled=True)
    svc = KnowledgeService()
    svc.warm()
    with_index = {f.path for f in svc.list_files()}
    assert any(f.topic == "Property & Real Estate" for f in svc.list_files())

    _point_service_at(monkeypatch, tmp_path, index_enabled=False)
    svc.warm()
    without_index = {f.path for f in svc.list_files()}

    assert without_index == with_index
    assert len(without_index) == 4  # the private lightning.md is not among them
    # And the private area stays private in BOTH positions, for the record.
    assert not any("bitcoin" in p for p in without_index)


def test_the_index_file_itself_is_never_listed_either_way(structured_kb_index_off):
    """It sits above the whitelist; switching the consumer off cannot change that."""
    svc = KnowledgeService()
    assert structure.TOPIC_INDEX_PATH not in {f.path for f in svc.list_files()}


# ── A file the corpus cannot decode (Session TI-A) ───────────────────────────

def test_an_undecodable_file_does_not_take_the_listing_down(
    monkeypatch, tmp_path, caplog
):
    """One bad byte in one file used to empty the whole knowledge base.

    `_refresh_index` read every corpus file with `read_text(encoding="utf-8")`
    under `except OSError: continue`. UnicodeDecodeError subclasses ValueError,
    not OSError, so it was never caught: it propagated out of _refresh_index and
    every KB listing, search and auto-match raised with it. The likeliest source
    is the most ordinary one — a PDF or spreadsheet conversion written into
    raw/company/ by the nightly compile run.
    """
    _write_structured_corpus(tmp_path)
    _point_service_at(monkeypatch, tmp_path, index_enabled=False)
    baseline = KnowledgeService()
    baseline.warm()
    expected = {f.path for f in baseline.list_files()}

    broken = tmp_path / "raw" / "company" / "scanned-invoice.md"
    broken.parent.mkdir(parents=True, exist_ok=True)
    broken.write_bytes(b"# Invoice\n\nTotal: 1\xff\xfe234 ZAR\n")  # not UTF-8

    with caplog.at_level("WARNING", logger="app.services.knowledge"):
        svc = KnowledgeService()
        svc.warm()
        paths = {f.path for f in svc.list_files()}

    # The listing survives, and every other file is completely there.
    assert paths == expected
    assert "raw/company/scanned-invoice.md" not in paths
    # Skipping is an event, not a normal state — it has to be findable.
    assert any(
        "scanned-invoice.md" in record.getMessage() for record in caplog.records
    ), caplog.text

    # Searching still works, which is the half a bare listing test would miss:
    # search() goes through the same _refresh_index that used to raise.
    assert {h.path for h in svc.search("commission")} == {
        "wiki/company/Fern42 Pty Ltd/Accounting/Creditors/booking-invoice.md"
    }


def test_an_undecodable_topic_index_only_costs_the_topics(monkeypatch, tmp_path):
    """The same too-narrow `except` also guarded the index read.

    Cheap to cover and it costs nothing extra: with the consumer switched ON, a
    corrupt index must degrade to "no curated topics", not to "no knowledge
    base".
    """
    _write_structured_corpus(tmp_path)
    (tmp_path / structure.TOPIC_INDEX_PATH).write_bytes(b"## Topics\n- [[\xff\xfe]]\n")
    _point_service_at(monkeypatch, tmp_path, index_enabled=True)

    svc = KnowledgeService()
    files = {f.path: f for f in svc.list_files()}
    assert len(files) == 4
    assert files["wiki/company/Rentals/bruno-lease.md"].topic == "Rentals"
    assert not any(t.curated for t in svc.topics())


# ── The folder tree (Session KB-N) ───────────────────────────────────────────
#
# Its own corpus, and that is not tidiness. `_write_structured_corpus` above
# writes nothing under `raw/company/`, so the duplication these tests are ABOUT
# cannot be expressed in it — and adding it there would flip
# test_topics_carry_counts_and_companies (file_count 1 -> 2) and
# test_filters_by_topic_and_company (a one-element list becomes two) behind a
# ten-minute run, for a failure that has nothing to do with either test.

def _write_prefix_corpus(tmp_path):
    """A temp KB shaped like the real one where the real one is awkward:

    both whitelist prefixes carrying the same relative file, a sibling folder
    whose name is a prefix of another (`Rentals` / `Rentals Archive`), a sibling
    that sorts between a parent and its child (`Accounting - alt`), a file with
    no folder at all, the ERP export folder at two depths, and one branch deeper
    than the tree is allowed to go.
    """
    def write(rel: str, content: str) -> None:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    # The same document, filed twice — this is the corpus's normal state.
    for prefix in ("raw", "wiki"):
        write(f"{prefix}/company/Umber Works/Accounting/Creditors/inv-1.md",
              "# Invoice 1\n\nOne invoice.")
    write("wiki/company/Umber Works/Accounting/statement.md", "# Statement\n")
    # Sorts BETWEEN "Accounting" and "Accounting/Creditors" as a plain string.
    write("wiki/company/Umber Works/Accounting - alt/old.md", "# Old\n")
    write("wiki/company/Umber Works/erp/note.md", "# Note\n")
    write("wiki/company/Fern42 Pty Ltd/Rentals/lease.md", "# Fern42 lease\n")
    # Shared (no company folder), plus a sibling whose name is a prefix of it.
    write("wiki/company/Rentals/bruno.md", "# Bruno\n")
    write("wiki/company/Rentals Archive/old-lease.md", "# Old lease\n")
    write("wiki/company/loose.md", "A file in no folder at all.")
    write("raw/company/erp/erp-person-1.md", "# Jane Doe\n")
    # Six folder segments: one more than max_depth=4 renders.
    write("wiki/company/Deep/a/b/c/d/e/deep.md", "# Deep\n")
    return tmp_path


@pytest.fixture
def folder_kb(monkeypatch, tmp_path):
    """The corpus above, with the topic index off — the production shape."""
    _write_prefix_corpus(tmp_path)
    _point_service_at(monkeypatch, tmp_path, index_enabled=False)
    return tmp_path


def _tree(svc, **kwargs):
    return {n.path: n for n in svc.folder_tree(**kwargs)}


def test_folder_tree_merges_the_two_whitelist_prefixes(folder_kb):
    """`raw/company/X` and `wiki/company/X` are ONE folder to a reader.

    They are two rows to `folder_branches()`, which has to name a pinnable path
    — 107 folders came out of it 214 times on the production corpus.
    """
    nodes = _tree(KnowledgeService())
    assert nodes["Umber Works/Accounting/Creditors"].file_count == 2
    assert not any(p.startswith("raw/") or p.startswith("wiki/") for p in nodes)


def test_folder_tree_counts_recursively(folder_kb):
    """A file counts for every one of its ancestors — same rule as the picker."""
    nodes = _tree(KnowledgeService())
    # Creditors/inv-1 (x2) + statement, but NOT "Accounting - alt".
    assert nodes["Umber Works/Accounting"].file_count == 3
    assert nodes["Umber Works/Accounting/Creditors"].file_count == 2
    assert nodes["Umber Works/Accounting - alt"].file_count == 1
    # The company root holds everything below it, erp/note.md included.
    assert nodes["Umber Works"].file_count == 5


def test_folder_tree_sorts_children_under_their_own_parent(folder_kb):
    """The one test that fails on a plain string sort.

    "/" is 0x2F and " " is 0x20, so `Accounting - alt` sorts between
    `Accounting` and `Accounting/Creditors` as a string — and a renderer that
    indents by `depth` hangs Creditors under the wrong neighbour.
    """
    order = [n.path for n in KnowledgeService().folder_tree()
             if n.path.startswith("Umber Works/Accounting")]
    assert order == [
        "Umber Works/Accounting",
        "Umber Works/Accounting/Creditors",
        "Umber Works/Accounting - alt",
    ]


def test_folder_tree_respects_the_rights_axis(folder_kb):
    """CRITICAL: a folder whose files all belong to a forbidden company is gone.

    Not merely unclickable — absent. The tree is built from the files that
    survive `_visible`, so there is no node to leak a company folder name from.
    """
    nodes = _tree(KnowledgeService(), allowed_tenants=frozenset({"fern42"}))
    assert not any(p.startswith("Umber Works") for p in nodes)
    assert "Fern42 Pty Ltd/Rentals" in nodes
    # Shared, company-less folders stay — hiding them would empty the tree.
    assert "Rentals" in nodes


def test_folder_tree_company_filter_matches_list_files(folder_kb):
    """?company= drops every file WITHOUT a company folder, so the tree shrinks
    to a single root. Surprising, deliberate, and identical to the list beside
    it — which is the only property that matters here."""
    svc = KnowledgeService()
    nodes = _tree(svc, tenant="umber_works")
    assert [p for p in nodes if "/" not in p] == ["Umber Works"]
    assert "Rentals" not in nodes and "" not in nodes
    assert nodes["Umber Works"].file_count == len(svc.list_files(tenant="umber_works"))


def test_list_files_folder_filter_is_recursive_and_stops_at_the_slash(folder_kb):
    svc = KnowledgeService()
    paths = [f.path for f in svc.list_files(folder="Umber Works/Accounting")]
    assert sorted(paths) == [
        "raw/company/Umber Works/Accounting/Creditors/inv-1.md",
        "wiki/company/Umber Works/Accounting/Creditors/inv-1.md",
        "wiki/company/Umber Works/Accounting/statement.md",
    ]
    # The trailing slash is load-bearing: `Rentals` must not swallow
    # `Rentals Archive`, which shares its first seven characters.
    assert [f.path for f in svc.list_files(folder="Rentals")] == [
        "wiki/company/Rentals/bruno.md"
    ]


def test_list_files_folder_filter_respects_the_rights_axis(folder_kb):
    """CRITICAL: the same boundary as the tree, reached through the filter.

    This is the reason `branch_files()` must never be called from a reader
    endpoint — it is deliberately unfiltered (D148) and would answer here.
    """
    svc = KnowledgeService()
    assert svc.list_files(
        folder="Umber Works", allowed_tenants=frozenset({"fern42"})
    ) == []
    assert len(svc.list_files(folder="Umber Works")) == 5


def test_folder_filter_normalisation(folder_kb):
    """An empty value means NO filter, never "no matches"."""
    svc = KnowledgeService()
    everything = [f.path for f in svc.list_files()]
    for empty in ("", "   ", "/", None, "raw/company/"):
        assert [f.path for f in svc.list_files(folder=empty)] == everything
    expected = [f.path for f in svc.list_files(folder="Rentals")]
    # A leading slash, and the exact spelling that sits in
    # `channel_resources.ref` — that value will be copied into a URL one day.
    for same in ("/Rentals", "Rentals/", "wiki/company/Rentals", "raw/company/Rentals"):
        assert [f.path for f in svc.list_files(folder=same)] == expected


def test_search_takes_the_same_folder_filter(folder_kb):
    svc = KnowledgeService()
    assert {h.path for h in svc.search("invoice")} == {
        "raw/company/Umber Works/Accounting/Creditors/inv-1.md",
        "wiki/company/Umber Works/Accounting/Creditors/inv-1.md",
    }
    assert svc.search("invoice", folder="Rentals") == []
    assert len(svc.search("invoice", folder="Umber Works/Accounting")) == 2


def test_folder_tree_marks_where_it_stops_and_the_filter_goes_further(folder_kb):
    """Below max_depth there is no node — but the files are still reachable.

    Both halves matter. Without `has_more` the last node looks like a leaf, and
    looking like a leaf is a claim that there is nothing further down. Without
    the filter reaching deeper, a `?folder=` from a longer path would be a dead
    link instead of a working one.
    """
    nodes = _tree(KnowledgeService())
    assert "Deep/a/b/c/d" in nodes
    assert "Deep/a/b/c/d/e" not in nodes  # max_depth=4 -> depth 0…4
    assert nodes["Deep/a/b/c/d"].depth == 4
    assert nodes["Deep/a/b/c/d"].has_more is True
    assert nodes["Deep/a/b/c"].has_more is False
    assert [f.path for f in KnowledgeService().list_files(folder="Deep/a/b/c/d/e")] == [
        "wiki/company/Deep/a/b/c/d/e/deep.md"
    ]


def test_a_file_in_no_folder_gets_its_own_node_at_the_end(folder_kb):
    """Otherwise the top-level counts add up to less than the "All files" line."""
    tree = KnowledgeService().folder_tree()
    assert tree[-1].path == ""
    assert tree[-1].label == "Not in a folder"
    assert tree[-1].file_count == 1
    tops = [n for n in tree if n.depth == 0 and n.path]
    assert sum(n.file_count for n in tops) + tree[-1].file_count == len(
        KnowledgeService().list_files()
    )


def test_the_erp_export_folder_is_relabelled_only_at_the_top(folder_kb):
    """`erp` is a three-letter slug; `derive_folder_topic` renames it the same
    way, and only on the first level."""
    nodes = _tree(KnowledgeService())
    assert nodes["erp"].label == structure.ERP_EXPORT_TOPIC
    assert nodes["erp"].path == "erp"  # raw — the filter matches on it
    assert nodes["Umber Works/erp"].label == "erp"


def test_folder_branches_is_untouched_and_still_pins(folder_kb):
    """Regression, and the reason `FolderRef` is not a `BranchRef`.

    `folder_branches().value` carries the whitelist prefix because that is what
    goes into `channel_resources.ref`, and `branch_files()` checks it against
    the whitelist. Hand it a stripped path — a `folder_tree()` path — and it
    returns [] without raising: no exception, no missing row, no clue.
    """
    svc = KnowledgeService()
    # Both prefixes still produce their OWN branch, each with the file count of
    # its own copy. Merging them is the reader's tree, not the picker's list.
    branches = [b for b in svc.folder_branches()
                if b.path == "Umber Works/Accounting/Creditors"]
    assert [b.value for b in branches] == [
        "raw/company/Umber Works/Accounting/Creditors",
        "wiki/company/Umber Works/Accounting/Creditors",
    ]
    for branch in branches:
        assert svc.branch_files("folder", branch.value) != []

    tree_node = _tree(svc)["Umber Works/Accounting/Creditors"]
    assert tree_node.path not in {b.value for b in branches}
    assert tree_node.file_count == 2  # both copies, where each branch sees one
    assert svc.branch_files("folder", tree_node.path) == []  # silent, the point


# ── API ──────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_folders_endpoint(client, admin_user, folder_kb):
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    r = await client.get("/api/v1/kb/folders", headers=headers)
    assert r.status_code == 200
    nodes = {n["path"]: n for n in r.json()}
    assert set(nodes["Umber Works"]) == {
        "path", "label", "depth", "file_count", "has_more"
    }
    assert nodes["Umber Works"]["file_count"] == 5
    assert nodes["erp"]["label"] == structure.ERP_EXPORT_TOPIC

    scoped = await client.get("/api/v1/kb/folders", headers=headers,
                              params={"tenant": "fern42"})
    assert scoped.status_code == 200
    assert [n["path"] for n in scoped.json() if n["depth"] == 0] == ["Fern42 Pty Ltd"]


@pytest.mark.asyncio
async def test_files_endpoint_filters_by_folder(client, admin_user, folder_kb):
    from tests.conftest import auth_headers
    r = await client.get(
        "/api/v1/kb/files", headers=auth_headers(admin_user),
        params={"folder": "Umber Works/Accounting/Creditors"},
    )
    assert r.status_code == 200
    assert sorted(f["path"] for f in r.json()) == [
        "raw/company/Umber Works/Accounting/Creditors/inv-1.md",
        "wiki/company/Umber Works/Accounting/Creditors/inv-1.md",
    ]


@pytest.mark.asyncio
async def test_topics_endpoint(client, admin_user, structured_kb):
    from tests.conftest import auth_headers
    r = await client.get("/api/v1/kb/topics", headers=auth_headers(admin_user))
    assert r.status_code == 200
    labels = {t["topic"] for t in r.json()}
    assert "Accounting" in labels
    assert "Bitcoin" not in labels


@pytest.mark.asyncio
async def test_files_endpoint_filters_by_topic(client, admin_user, structured_kb):
    from tests.conftest import auth_headers
    r = await client.get(
        "/api/v1/kb/files", headers=auth_headers(admin_user), params={"topic": "accounting"}
    )
    assert r.status_code == 200
    assert [f["path"] for f in r.json()] == [
        "wiki/company/Fern42 Pty Ltd/Accounting/Creditors/booking-invoice.md"
    ]


@pytest.mark.asyncio
async def test_search_endpoint_filters_by_company(client, admin_user, structured_kb):
    from tests.conftest import auth_headers
    r = await client.get(
        "/api/v1/kb/search",
        headers=auth_headers(admin_user),
        params={"q": "rental", "tenant": "fern42"},
    )
    assert r.status_code == 200
    assert r.json() == []  # the lease is a shared file, not a Fern42 one


@pytest.mark.asyncio
async def test_file_endpoint_returns_structure(client, admin_user, structured_kb):
    from tests.conftest import auth_headers
    r = await client.get(
        "/api/v1/kb/file",
        headers=auth_headers(admin_user),
        params={"path": "wiki/company/Umber Works/Town Planning/preapp-minutes.md"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["meta"]["tenant"] == "umber_works"
    assert body["meta"]["topic"] == "Property & Real Estate"
    assert any(lnk["path"] and "bruno" in lnk["path"] for lnk in body["links"])
    assert any(lnk["path"] is None for lnk in body["links"])


@pytest.mark.asyncio
async def test_assign_topic_round_trip(client, admin_user, structured_kb):
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    path = "wiki/company/loose-note.md"

    r = await client.put("/api/v1/kb/topics/assign", headers=headers,
                         json={"kb_path": path, "topic": "CRM Data"})
    assert r.status_code == 200
    assert r.json()["topic"] == "CRM Data"

    # A brand-new topic name is how a topic comes into being (D102).
    listed = await client.get("/api/v1/kb/topics", headers=headers)
    assert "CRM Data" in {t["topic"] for t in listed.json()}

    # Clearing it falls back to the derived topic.
    r = await client.put("/api/v1/kb/topics/assign", headers=headers,
                         json={"kb_path": path, "topic": None})
    assert r.status_code == 200
    assert r.json()["topic"] == structure.UNCATEGORISED


@pytest.mark.asyncio
async def test_assign_topic_rejects_private_path(client, admin_user, structured_kb):
    """CRITICAL: the whitelist holds on the write path too."""
    from tests.conftest import auth_headers
    r = await client.put(
        "/api/v1/kb/topics/assign",
        headers=auth_headers(admin_user),
        json={"kb_path": "topics/bitcoin/lightning.md", "topic": "Bitcoin"},
    )
    assert r.status_code == 400
    assert "whitelist" in r.json()["detail"].lower()


@pytest.mark.asyncio
async def test_assign_topic_rejects_unknown_file(client, admin_user, structured_kb):
    from tests.conftest import auth_headers
    r = await client.put(
        "/api/v1/kb/topics/assign",
        headers=auth_headers(admin_user),
        json={"kb_path": "wiki/company/nope.md", "topic": "X"},
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_single_company_user_cannot_read_the_other_company(
    client, admin_user, tenants, structured_kb
):
    """Tenant isolation for the knowledge module (mandatory per CLAUDE.md).

    A user who may hold Fern42 only must not see an Umber-filed document, in the
    listing, in search, or by asking for its path directly.
    """
    from tests.conftest import auth_headers, create_user_via_api
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, admin_headers, fern42.id, "kb_fern42_only@example.com",
        tenant_ids=[fern42.id],
    )
    restricted_headers = {"Authorization": f"Bearer {_token_for(created['id'])}"}

    umber_path = "wiki/company/Umber Works/Town Planning/preapp-minutes.md"
    listing = await client.get("/api/v1/kb/files", headers=restricted_headers)
    assert listing.status_code == 200
    assert umber_path not in [f["path"] for f in listing.json()]

    found = await client.get("/api/v1/kb/search", headers=restricted_headers,
                             params={"q": "minutes"})
    assert umber_path not in [h["path"] for h in found.json()]

    direct = await client.get("/api/v1/kb/file", headers=restricted_headers,
                              params={"path": umber_path})
    assert direct.status_code == 404  # not 403 — no enumeration oracle

    # The shared, unfiled document is still readable.
    shared = await client.get("/api/v1/kb/file", headers=restricted_headers,
                              params={"path": "wiki/company/Rentals/bruno-lease.md"})
    assert shared.status_code == 200


def _token_for(user_id: int) -> str:
    from app.core.security import create_access_token
    return create_access_token(str(user_id))
