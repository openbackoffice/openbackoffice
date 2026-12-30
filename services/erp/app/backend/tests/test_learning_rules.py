"""LEARN-1: recognising a teaching message and finding it again. Pure code, no database."""
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.models.assistant_learning import AssistantLearning
from app.services import kb_passages, question_words
from app.services.bot_assistant import learning, pipeline


def row(kind="fact", text="", questions=(), names=(), id=1, **more) -> AssistantLearning:
    return AssistantLearning(id=id, tenant_id=1, kind=kind, text=text, questions=list(questions),
                             names=list(names), updated_at=datetime(2026, 12, 1), **more)


# ── what is teaching ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("said, kind, body", [
    ("Merk dir: Kehricht ist am Dienstag", "remember", "Kehricht ist am Dienstag"),
    ("merk dir bitte, dass der Gärtner Noah heisst.", "remember", "der Gärtner Noah heisst"),
    ("Bitte merke dir, die Alarmnummer ist 117", "remember", "die Alarmnummer ist 117"),
    ("Remember that the pool closes at 8", "remember", "the pool closes at 8"),
    ("Remember: bins go out on Tuesday", "remember", "bins go out on Tuesday"),
    ("Note that the key hangs on hook 7", "remember", "the key hangs on hook 7"),
    ("Merk dir", "remember", ""),
    ("Das stimmt nicht, richtig ist 45 Tage", "correct", "45 Tage"),
    ("Das ist falsch. Es sind 45 Tage", "correct", "Es sind 45 Tage"),
    ("Falsch", "correct", ""),
    ("Nein, das stimmt nicht!", "correct", ""),
    ("Richtig ist: Noah Fischer", "correct", "Noah Fischer"),
    ("That's wrong, the right answer is 45 days", "correct", "45 days"),
    ("The correct answer is 45 days", "correct", "45 days"),
    ("Das steht im Mietvertrag Cottage 2", "source", "Mietvertrag Cottage 2"),
    ("steht in der Hausordnung.", "source", "Hausordnung"),
    ("Findest du im Dokument Hausordnung", "source", "Hausordnung"),
    ("It's in the house manual", "source", "house manual"),
    ("Quelle: Police Gebäude 2026", "source", "Police Gebäude 2026"),
    ("Das stimmt nicht, steht in der Police Gebäude", "source", "Police Gebäude"),
    ("vergiss das", "forget", ""),
    ("Forget that!", "forget", ""),
    ("2", "choose", ""),
    ("Nummer 3", "choose", ""),
])
def test_a_teaching_message_is_recognised(said, kind, body):
    t = learning.parse(said)
    assert t is not None and (t.kind, t.body) == (kind, body)


@pytest.mark.parametrize("said", [
    "Merkst du dir das?",  # a question never teaches
    "Was steht im Mietvertrag?",
    "Remember to call Anna tomorrow",  # a task for the CRM draft
    "Note from the meeting with Anna: she wants the lease",
    "Falsch geparkt hat Anna Muster, ich rufe sie an",
    "Anna Muster angerufen. Sie sagt, das stimmt nicht.",
    "Habe Anna getroffen, sie schickt den Vertrag",
    "Danke!", "Hallo", "Quellwerk GmbH", "Anna Muster", "2 neue Gäste morgen", "",
])
def test_other_messages_do_not_teach(said):
    assert learning.parse(said) is None


def test_the_word_for_the_place_is_a_hint_not_part_of_the_name():
    assert learning.parse("Steht in der Mail von Tobias Brandauer") == learning.Teach(
        "source", "Tobias Brandauer", hint="mail")
    assert learning.parse("Das steht im Kontakt Mira Holloway") == learning.Teach(
        "source", "Mira Holloway", hint="person")


@pytest.mark.parametrize("said, names", [
    ("Die Holzbude heisst auch Talbach Holz", ["Holzbude", "Talbach Holz"]),
    ("Kehricht ist dasselbe wie Müll", ["Kehricht", "Müll"]),
    ("The shed is also called the barn", ["shed", "barn"]),
    ("Lindenhof = Haus am See", ["Lindenhof", "Haus am See"]),
    ("Miete = 4500", []),  # a number is a fact, not a name
    ("Der Gärtner heisst Noah", []),
])
def test_two_names_for_one_thing(said, names):
    assert learning.alias_names(said) == names


# ── which module a sentence belongs to ───────────────────────────────────────

@pytest.mark.parametrize("text, modules", [
    ("Noah verdient 4500 im Monat", ["staff"]),
    ("Der Lohn kommt am 25.", ["staff"]),
    ("Noah hat Ferien bis Freitag", ["staff"]),
    ("Unsere IBAN endet auf 88", ["finance"]),
    ("Our bank account is with Alpenhort", ["finance"]),
    ("Der Stammgast mag es ruhig, die Gäste reisen mit Hund", ["rentals"]),
    # Words a planner keyword would have caught, and that are nobody's secret.
    ("Leave the key under the mat", []),
    ("Das Ferienhaus hat zwei Bäder", []),
    ("Kehricht ist am Dienstag", []),
])
def test_a_sentence_is_filed_under_the_module_it_is_about(text, modules):
    assert learning.modules_for(text) == modules


def test_readable_needs_company_modules_and_the_personal_mark():
    def perms(user=7, tenants=(1,), modules=("staff", "contacts")):
        return SimpleNamespace(user_id=user, tenant_ids=frozenset(tenants), has=lambda m: m in modules)
    r = row(text="x", modules=["staff", "contacts"], user_id=7)
    assert learning.readable(r, perms())
    assert not learning.readable(r, perms(tenants=(2,)))
    assert not learning.readable(r, perms(modules=("contacts",)))  # ALL of them
    r.personal = True
    assert learning.readable(r, perms())
    assert not learning.readable(r, perms(user=8))


# ── finding it again ─────────────────────────────────────────────────────────

BINS = row(text="Kehricht wird am Dienstag um 7 Uhr abgeholt", id=1)
WLAN3 = row(text="Der WLAN-Code im Cottage 3 ist Sonnenblume", id=2)
VALVE = row("source", "House manual Lindenhof", ["Wo kann ich im Haus das Wasser abstellen?"], id=3,
            target_ref="kb:house/house-manual.md")
SHED = row("alias", "Die Holzbude heisst auch Talbach Holz", names=["Holzbude", "Talbach Holz"], id=4)
GARDENER = row(text="Der Gärtner von Cottage 2 heisst Noah", id=5)
EVERYTHING = [BINS, WLAN3, VALVE, SHED, GARDENER]


@pytest.mark.parametrize("question, ids", [
    ("Wann wird der Kehricht abgeholt?", [1]),
    ("wann kommt der kehrricht", [1]),  # misspelt
    ("Wo stellt man das Wasser im Haus ab?", [3]),  # other words for the same question
    ("Was steht im house manual?", [3]),  # by the place's name
    ("Wie heisst der Gaertner?", [5]),
    ("Was weisst du über die Holzbude?", [4]),
    ("Wie lautet der WLAN-Code im Cottage 3?", [2]),
    ("Wer sind unsere nächsten Gäste?", []),
    ("Danke!", []),
    ("Was ist diese Woche fällig?", []),
])
def test_recall_by_the_words_of_the_question(question, ids):
    got = [r.id for r in learning.recall(question, EVERYTHING)]
    assert got[:len(ids)] == ids and (ids or not got), got


def test_the_code_of_another_cottage_is_never_recalled():
    assert WLAN3 not in learning.recall("Wie lautet der WLAN-Code im Cottage 2?", EVERYTHING)
    assert WLAN3 in learning.recall("Wie lautet der WLAN-Code im Cottage?", EVERYTHING)


def test_a_question_under_the_other_name_finds_what_was_learned_under_the_first():
    fact = row(text="Talbach Holz liefert nur dienstags", id=9)
    assert {r.id for r in learning.recall("Wann liefert die Holzbude?", [SHED, fact])} == {4, 9}
    assert learning.respellings("Holzbude", [SHED]) == ["Talbach Holz"]
    assert learning.respellings("Offerte Talbach Holz", [SHED]) == ["Offerte Holzbude"]
    assert learning.respellings("Quellwerk", [SHED]) == []


def test_the_newer_of_two_equal_facts_comes_first():
    old = row(text="Kehricht ist am Dienstag", id=1)
    new = row(text="Kehricht ist am Mittwoch", id=2)
    new.updated_at = datetime(2026, 12, 20)
    assert [r.id for r in learning.recall("Wann ist Kehricht?", [old, new])] == [2, 1]


# ── passages ─────────────────────────────────────────────────────────────────

class Doc:
    def __init__(self, path, title, content):
        self.path, self.title, self.content = path, title, content
        self.content_folded = question_words.fold(content)


FILLER = "\n\n".join(f"Absatz {n} über den Garten und die Wege, ohne besonderen Inhalt für irgendwen. " * 4 for n in range(12))
LEASE = Doc("raw/company/lease-2.md", "Mietvertrag Cottage 2",
            f"# Mietvertrag Cottage 2\n\n{FILLER}\n\n## Kündigung\n\nDie Kündigungsfrist beträgt drei Monate.\n\n{FILLER}")
OTHER = Doc("raw/company/garden.md", "Gartenplan", f"# Gartenplan\n\n{FILLER}")


def test_the_passage_that_answers_is_found_deep_in_a_document():
    found = kb_passages.rank_passages([OTHER, LEASE], "Mietvertrag", "Wie lange ist die Kündigungsfrist?")
    assert "drei Monate" in found[0].text
    assert "## Kündigung" in found[0].text  # the heading stays with its text
    assert all(len(p.text) <= kb_passages.PASSAGE_CHARS * 1.3 for p in found)


def test_a_misspelt_or_longer_word_still_finds_the_document():
    assert kb_passages.rank_passages([OTHER, LEASE], "Mitvertrag")[0].path == LEASE.path
    assert kb_passages.rank_passages([OTHER, LEASE], "Mietvertragsdauer")[0].path == LEASE.path
    assert kb_passages.rank_passages([OTHER, LEASE], "Steuererklärung") == []


def test_a_document_filed_twice_is_shown_once():
    twin = Doc("wiki/company/lease-2.md", LEASE.title, LEASE.content)
    found = kb_passages.rank_passages([LEASE, twin], "Kündigungsfrist")
    assert len({" ".join(p.text.split()) for p in found}) == len(found) <= kb_passages.PER_DOCUMENT


def test_splitting_loses_no_text():
    body = f"# A\n\nEins.\n\n## B\n\n{'lang ' * 900}\n\n| m | p |\n|---|---|\n" + "\n".join(f"| m{n} | {n} |" for n in range(400))
    text = "\n".join(kb_passages.split_passages(body))
    assert "Eins." in text and "| m399 | 399 |" in text and text.count("lang") >= 900
    assert text.count("| m | p |") > 1  # a table piece keeps its header


# ── after the first run with real models (2026-12-26) ────────────────────────

def test_a_document_in_another_language_is_read_from_its_beginning():
    manual = Doc("house/manual.md", "House manual", f"# House manual\n\nThe main valve is by the garage door.\n\n{FILLER}")
    found = kb_passages.from_document(manual, "Wo stellt man den Hahn ab?")
    assert "garage door" in found[0].text and len(found) <= kb_passages.MAX_PASSAGES
    assert "drei Monate" in kb_passages.from_document(LEASE, "Kündigungsfrist")[0].text


@pytest.mark.parametrize("reply, plan", [
    ('{"steps": []}', {"steps": []}),
    ('Here it is: {"steps": [{"capability": "tasks"}]} Done.', {"steps": [{"capability": "tasks"}]}),
    ('{"steps": [{"capa\n{"steps": [{"capability": "tasks"}]}', {"steps": [{"capability": "tasks"}]}),
    ('{"steps": [', None),
    ("no idea", None),
    ('{"capability": "mail"}]}\n{"steps": [{"capability": "tasks"}]}', {"steps": [{"capability": "tasks"}]}),
])
def test_the_plan_is_found_in_a_reply_with_other_text(reply, plan):
    assert pipeline._json_object(reply) == plan


def test_an_excerpt_keeps_the_lines_that_were_asked_about():
    text = f"{FILLER}\n\nDie Kündigungsfrist beträgt drei Monate. Die Kaution ist zwei Monatsmieten."
    got = kb_passages.excerpt(text, "Wie lange ist die Kündigungsfrist?")
    assert "drei Monate" in got and len(got) <= 400
    assert kb_passages.excerpt("Eins. Zwei.", "nichts davon") == "Eins. Zwei."


@pytest.mark.parametrize("fact, record, same", [
    ("Der Selbstbehalt ist 2'50.000", "Der Selbstbehalt beträgt 2'500 je Fall, bei Sturm 5'000", False),
    ("Der Selbstbehalt ist 2500", "Der Selbstbehalt beträgt 2'500 je Fall", True),
    ("The rent is 14.500", "Monatsmiete 14,500.00", True),
    ("Due on 2 December 2026", "due 02.12.2026", True),
    ("The notice period is 3 months", "a notice period of three months", True),  # small numbers may be words
    ("The rent is 41,500", "Monatsmiete 14,500.00", False),
])
def test_a_misread_amount_is_noticed(fact, record, same):
    assert (pipeline._numbers(fact) <= pipeline._numbers(record)) is same
