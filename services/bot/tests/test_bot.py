"""Unit tests for the messenger bot. Standard library only:
`python3 -m unittest discover -s services/bot/tests -t services/bot`.

No network: the ERP and the messenger are fakes that record every call, so a
test can say "nothing was sent" and mean it.
"""
from __future__ import annotations

import os
import socket
import sys
import tempfile
import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from bot import capabilities as caps  # noqa: E402
from bot import net, telegram  # noqa: E402
from bot.core import NOT_LINKED, UNLINKED_NOW, Core, Incoming, render_card  # noqa: E402
from bot.erp import Erp, ErpError, Forbidden, Unauthorized, Unreachable  # noqa: E402
from bot.runner import Runner  # noqa: E402
from bot.store import Binding, Store  # noqa: E402

TODAY = date(2026, 11, 23)


class FakeErp:
    """Answers like the ERP. `modules` is the user's module list; `forbid` holds
    path prefixes the ERP refuses with 403 whatever the list says."""

    def __init__(self, modules=None, armed=True):
        self.modules = modules if modules is not None else {"dashboard": "view", "contacts": "view"}
        self.armed = armed
        self.calls: list[tuple] = []
        self.forbid: set[str] = set()
        self.dead_tokens: set[str] = set()
        self.down = False
        self.data: dict[str, object] = {}
        #: What /auth/me says besides the modules (E101: messenger_reminder).
        self.profile: dict = {}
        #: BOT-1b: the asks the ERP is working on, by id; `post_error` refuses the next ask.
        self.asks: dict[int, dict] = {}
        self.post_error: Exception | None = None

    def heartbeat(self, **kw):
        self.calls.append(("heartbeat", kw))
        if self.down:
            raise Unreachable("down")
        return {"armed": self.armed, "timezone": "Africa/Johannesburg"}

    def pair(self, **kw):
        self.calls.append(("pair", kw))
        if kw["code"] == "bad":
            raise ErpError(400, "This link is not valid any more.")
        return {"token": "tok-" + kw["account_id"], "user_name": "Ada", "binding_id": 1}

    def unpair(self, **kw):
        self.calls.append(("unpair", kw))
        return {"revoked": 1}

    def get(self, token, path):
        self.calls.append(("get", token, path))
        if self.down:
            raise Unreachable("down")
        if token in self.dead_tokens:
            raise Unauthorized()
        if path == "/api/v1/auth/me":
            return {"modules": self.modules, **self.profile}
        if path.startswith("/api/v1/bot/ask/"):
            return dict(self.asks[int(path.rsplit("/", 1)[1])])
        if any(path.startswith(p) for p in self.forbid):
            raise Forbidden()
        for prefix, value in self.data.items():
            if path.startswith(prefix):
                return value
        return []

    def post_form(self, token, path, fields):
        """An ERP from before typed drafts: the draft route wants audio (422)."""
        self.calls.append(("post_form", token, path, fields))
        raise ErpError(422, "Field required")

    def post(self, token, path, body):
        self.calls.append(("post", token, path, body))
        if self.down:
            raise Unreachable("down")
        if self.post_error is not None:
            raise self.post_error
        n = len(self.asks) + 1
        self.asks[n] = {"id": n, "status": "queued", "steps": [], "answer": None, "error": None}
        return dict(self.asks[n])

    def gets(self, prefix=""):
        return [c for c in self.calls if c[0] == "get" and c[2].startswith(prefix)]


def msg(text="", button="", account="7", private=True):
    return Incoming(messenger="telegram", account_id=account, chat_id=account, text=text,
                    button=button, display="@ada", private=private)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.dir, "bot.db"))
        self.erp = FakeErp()
        self.core = Core(self.erp, self.store, "telegram", today=lambda: TODAY)

    def link(self, account="7"):
        self.store.put(Binding("telegram", account, account, "tok-" + account, "Ada"))


class Pairing(Base):
    def test_unlinked_gets_instructions_and_no_data_is_read(self):
        out = self.core.handle(msg("/tasks"))
        self.assertEqual(out[0].text, NOT_LINKED)
        self.assertEqual(self.erp.gets(), [])

    def test_start_with_code_pairs_and_shows_only_held_modules(self):
        out = self.core.handle(msg("/start CODE123"))
        self.assertEqual(self.erp.calls[0][0], "pair")
        self.assertEqual(self.store.get("telegram", "7").token, "tok-7")
        labels = [label for row in out[0].buttons for label, _ in row]
        self.assertIn("My tasks", labels)
        self.assertIn("Find a contact", labels)
        self.assertNotIn("Invoices due", labels)
        self.assertNotIn("Next guests", labels)

    def test_refused_code_says_why_and_stores_nothing(self):
        out = self.core.handle(msg("/start bad"))
        self.assertIn("not valid", out[0].text)
        self.assertIsNone(self.store.get("telegram", "7"))

    def test_group_chats_get_no_answer(self):
        self.link()
        self.assertEqual(self.core.handle(msg("/tasks", private=False)), [])
        self.assertEqual(self.erp.gets(), [])

    def test_unlink(self):
        self.link()
        out = self.core.handle(msg("/unlink"))
        self.assertIn("Unlinked", out[0].text)
        self.assertEqual(self.erp.calls[-1][0], "unpair")
        self.assertIsNone(self.store.get("telegram", "7"))


class Rights(Base):
    def test_missing_module_is_refused_before_the_erp_is_asked(self):
        self.link()
        out = self.core.handle(msg(button="cap:invoices"))
        self.assertIn("no access to Finance", out[0].text)
        self.assertEqual(self.erp.gets("/api/v1/invoices"), [])

    def test_a_403_from_the_erp_is_a_refusal_too(self):
        """The ERP is the gate; the menu is only a hint."""
        self.erp.modules["finance"] = "view"
        self.erp.forbid.add("/api/v1/invoices")
        self.link()
        out = self.core.handle(msg("/invoices"))
        self.assertIn("no access to Finance", out[0].text)

    def test_briefing_without_tasks_is_a_refusal_not_an_empty_list(self):
        self.link()
        self.erp.data["/api/v1/bridge/briefing"] = {"tasks_available": False}
        out = self.core.handle(msg("/tasks"))
        self.assertIn("no access to Dashboard", out[0].text)

    def test_a_dead_token_unlinks_the_account(self):
        self.link()
        self.erp.dead_tokens.add("tok-7")
        out = self.core.handle(msg("/tasks"))
        self.assertEqual(out[0].text, UNLINKED_NOW)
        self.assertIsNone(self.store.get("telegram", "7"))

    def test_every_read_uses_the_askers_token(self):
        self.link("7")
        self.link("8")
        self.erp.data["/api/v1/bridge/briefing"] = {"tasks_available": True, "tasks_overdue": [], "tasks_due": []}
        self.core.handle(msg("/tasks", account="8"))
        self.assertTrue(all(c[1] == "tok-8" for c in self.erp.gets()))

    def test_erp_down_says_so(self):
        self.link()
        self.erp.down = True
        out = self.core.handle(msg("/tasks"))
        self.assertIn("did not answer", out[0].text)

    def test_free_text_from_an_erp_before_bot_1b_gets_the_menu_not_a_guess(self):
        self.link()
        for refusal in (ErpError(404, "Not Found"), Forbidden()):
            self.erp.post_error = refusal
            out = self.core.handle(msg("which invoices are due?"))
            self.assertTrue(out[0].buttons)
            self.assertIn("does not answer free questions yet", out[0].text)
        self.assertEqual(self.erp.gets("/api/v1/invoices"), [])

    def test_help_names_only_the_commands_the_account_can_use(self):
        out = self.core.handle(msg("/start CODE123"))
        self.assertIn("/tasks", out[0].text)
        self.assertIn("/find NAME", out[0].text)
        self.assertNotIn("/invoices", out[0].text)
        self.assertNotIn("/guests", out[0].text)
        self.assertIn("/unlink", out[0].text)

    def test_an_answer_carries_the_menu(self):
        self.link()
        self.erp.data["/api/v1/bridge/briefing"] = {"tasks_available": True, "tasks_overdue": [], "tasks_due": []}
        out = self.core.handle(msg("/tasks"))
        self.assertIn("No task of yours", out[0].text)
        labels = [label for row in out[0].buttons for label, _ in row]
        self.assertIn("My tasks", labels)
        self.assertNotIn("Invoices due", labels)

    def test_a_refusal_carries_the_menu_too(self):
        self.link()
        out = self.core.handle(msg("/invoices"))
        self.assertIn("no access to Finance", out[0].text)
        self.assertTrue(out[0].buttons)


class Capabilities(Base):
    def test_find_asks_then_searches_encoded(self):
        self.link()
        out = self.core.handle(msg(button="cap:find"))
        self.assertIn("Send me a name", out[0].text)
        self.erp.data["/api/v1/persons"] = [{"first_name": "Ann", "last_name": "Lee", "phone": "1"}]
        out = self.core.handle(msg("Ann & Co"))
        self.assertIn("Ann Lee: 1", out[0].text)
        self.assertEqual(self.erp.gets("/api/v1/persons")[0][2], "/api/v1/persons?search=Ann%20%26%20Co")

    def test_open_invoices_only_open_due_soon_overdue_first(self):
        rows = [
            {"invoice_number": "A", "recipient_name": "x", "status": "sent", "due_date": "2026-11-30",
             "amount_outstanding": "10", "currency": "ZAR"},
            {"invoice_number": "B", "recipient_name": "x", "status": "paid", "due_date": "2026-11-24",
             "amount_outstanding": "0", "currency": "ZAR"},
            {"invoice_number": "C", "recipient_name": "x", "status": "overdue", "due_date": "2026-11-01",
             "amount_outstanding": "5", "currency": "ZAR"},
            {"invoice_number": "D", "recipient_name": "x", "status": "sent", "due_date": "2027-01-30",
             "amount_outstanding": "5", "currency": "ZAR"},
            {"invoice_number": "E", "recipient_name": "x", "status": "draft", "due_date": "2026-11-24",
             "amount_outstanding": "5", "currency": "ZAR"},
        ]
        self.assertEqual([r["invoice_number"] for r in caps.open_invoices(rows, TODAY)], ["C", "A"])
        text = caps.BY_KEY["invoices"].render(rows, TODAY)
        self.assertIn("overdue since", text)
        self.assertIn("ZAR 10.00", text)

    def test_guests_path_is_the_next_14_days(self):
        path = caps.BY_KEY["guests"].path(TODAY, "")
        self.assertIn("date_from=2026-11-23", path)
        self.assertIn("date_to=2026-12-07", path)

    def test_long_lists_are_capped(self):
        data = {"tasks_available": True, "tasks_overdue": [],
                "tasks_due": [{"title": f"t{i}", "due_on": "2026-11-24"} for i in range(40)]}
        text = caps.BY_KEY["tasks"].render(data, TODAY)
        self.assertIn("more in the ERP", text)


class Reminders(Base):
    def setUp(self):
        super().setUp()
        self.link()
        self.erp.data["/api/v1/bridge/briefing"] = {
            "tasks_available": True, "tasks_overdue": [{"title": "late", "due_on": "2026-11-20"}],
            "tasks_due": [{"title": "now", "due_on": "2026-11-23"}, {"title": "later", "due_on": "2026-11-24"}]}

    def when(self, h, m, day=23):
        return datetime(2026, 11, day, h, m, tzinfo=ZoneInfo("Africa/Johannesburg"))

    def test_not_before_the_time(self):
        self.assertEqual(self.core.reminders(self.when(7, 29), (7, 30)), [])

    def test_once_a_day_and_only_today(self):
        out = self.core.reminders(self.when(7, 30), (7, 30))
        self.assertEqual(len(out), 1)
        self.assertIn("late (overdue)", out[0].text)
        self.assertIn("• now", out[0].text)
        self.assertNotIn("later", out[0].text)
        self.assertEqual(self.core.reminders(self.when(9, 0), (7, 30)), [])

    def test_a_missed_round_is_made_up_the_same_morning(self):
        self.assertEqual(len(self.core.reminders(self.when(11, 30), (7, 30))), 1)

    def test_no_good_morning_in_the_evening(self):
        """Paired at 21:01, the run-through got "Good morning" at once."""
        self.assertEqual(self.core.reminders(self.when(21, 1), (7, 30)), [])
        self.assertEqual(self.core.reminders(self.when(21, 5), (7, 30)), [])  # marked done
        self.erp.data["/api/v1/bridge/briefing"]["tasks_due"] = [{"title": "now", "due_on": "2026-11-24"}]
        self.assertEqual(len(self.core.reminders(self.when(7, 30, day=24), (7, 30))), 1)

    def test_next_day_again(self):
        self.core.reminders(self.when(7, 30), (7, 30))
        self.erp.data["/api/v1/bridge/briefing"]["tasks_due"] = [{"title": "now", "due_on": "2026-11-24"}]
        self.assertEqual(len(self.core.reminders(self.when(7, 30, day=24), (7, 30))), 1)

    def test_erp_down_retries_later(self):
        self.erp.down = True
        self.assertEqual(self.core.reminders(self.when(7, 30), (7, 30)), [])
        self.erp.down = False
        self.assertEqual(len(self.core.reminders(self.when(7, 31), (7, 30))), 1)

    def test_nothing_due_sends_nothing(self):
        self.erp.data["/api/v1/bridge/briefing"] = {"tasks_available": True, "tasks_overdue": [], "tasks_due": []}
        self.assertEqual(self.core.reminders(self.when(7, 30), (7, 30)), [])

    def test_no_dashboard_no_reminder(self):
        self.erp.modules = {"contacts": "view"}
        self.assertEqual(self.core.reminders(self.when(7, 30), (7, 30)), [])
        self.assertEqual(self.erp.gets("/api/v1/bridge"), [])


class Asks(Base):
    """BOT-1b: a free question goes to the ERP; the bot shows its steps and the answer."""

    def setUp(self):
        super().setUp()
        self.t = 0.0
        self.core = Core(self.erp, self.store, "telegram", clock=lambda: self.t, today=lambda: TODAY)
        self.link()

    def ask(self, text="what is due, and who owes us?"):
        out = self.core.handle(msg(text))
        self.assertEqual(len(out), 1)
        self.core.track(out[0].track, "m1")
        return out[0]

    def test_free_text_is_asked_with_the_users_token_not_the_secret(self):
        out = self.ask()
        post = [c for c in self.erp.calls if c[0] == "post"]
        self.assertEqual(post, [("post", "tok-7", "/api/v1/bot/ask", {"question": "what is due, and who owes us?"})])
        self.assertTrue(out.text.startswith("Let me look that up"))
        self.assertEqual(out.track, "ask:7")
        self.assertTrue(self.core.has_pending())

    def test_steps_edit_the_status_message_and_the_answer_comes_with_the_menu(self):
        self.ask()
        self.erp.asks[1].update(status="running", steps=[
            {"key": "plan", "label": "Planning what to look up", "state": "done", "count": 2},
            {"key": "read:tasks", "label": "Reading your tasks (7 days)", "state": "running", "count": None}])
        out = self.core.poll_asks()
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].edit_id, "m1")
        self.assertIn("\u2713 Planning what to look up", out[0].text)
        self.assertIn("\u2026 Reading your tasks (7 days)", out[0].text)
        self.assertEqual(self.core.poll_asks(), [])  # nothing changed, nothing sent
        self.erp.asks[1].update(status="done", answer="Two tasks [1].\n\nSources:\n[1] Task: A")
        self.erp.asks[1]["steps"][1].update(state="done", count=2)
        out = self.core.poll_asks()
        self.assertEqual([o.edit_id for o in out], ["m1", ""])
        self.assertIn("Reading your tasks (7 days): 2 found", out[0].text)
        self.assertTrue(out[0].text.startswith("Done."))
        self.assertEqual(out[1].text, "Two tasks [1].\n\nSources:\n[1] Task: A")
        self.assertTrue(out[1].buttons)
        self.assertFalse(self.core.has_pending())

    def test_a_refusal_from_the_erp_is_said_not_hidden(self):
        self.ask()
        self.erp.asks[1].update(status="failed", error="Answering that would need open invoices, and your "
                                                       "ERP account has no access to it.")
        out = self.core.poll_asks()
        self.assertIn("no access", out[-1].text)
        self.assertFalse(self.core.has_pending())

    def test_one_question_at_a_time_and_the_next_one_waits(self):
        """Run-through 2026-11-25: questions typed meanwhile got "still working"
        and were lost. Now they wait, in order, and start by themselves."""
        self.ask()
        out = self.core.handle(msg("and another"))
        self.assertTrue(out[0].text.startswith("Got it."))
        self.assertEqual(len([c for c in self.erp.calls if c[0] == "post"]), 1)  # not asked yet
        self.erp.asks[1].update(status="done", answer="First answer.")
        out = self.core.poll_asks()
        posts = [c for c in self.erp.calls if c[0] == "post"]
        self.assertEqual(posts[-1][3], {"question": "and another"})
        self.assertEqual(out[-2].text, "First answer.")
        self.assertEqual(out[-1].track, "ask:7")  # the next status message, tracked like the first
        self.assertTrue(self.core.has_pending())

    def test_the_waiting_list_has_an_end(self):
        self.ask()
        for i in range(3):
            self.assertTrue(self.core.handle(msg(f"question {i}"))[0].text.startswith("Got it."))
        self.assertIn("already have a few questions waiting", self.core.handle(msg("one more"))[0].text)

    def test_a_busy_erp_says_so(self):
        self.erp.post_error = ErpError(409, "busy")
        out = self.core.handle(msg("what is due?"))
        self.assertEqual(out[0].text, "I am still working on your last question.")

    def test_thanks_and_greetings_are_answered_at_once_without_the_erp(self):
        """Run-through 2026-11-25: "Danke" took two minutes and came back as
        "I have received your answer"."""
        for text, reply in (("Danke", "You're welcome."), ("danke!", "You're welcome."), ("Merci", "You're welcome."),
                            ("Hallo", "Hello. Ask me in your own words, or tap a button.")):
            out = self.core.handle(msg(text))
            self.assertEqual(out[0].text, reply, text)
            self.assertTrue(out[0].buttons)
        self.assertEqual([c for c in self.erp.calls if c[0] == "post"], [])

    def test_thanks_while_a_question_runs_is_not_queued(self):
        self.ask()
        self.assertEqual(self.core.handle(msg("danke"))[0].text, "You're welcome.")
        self.erp.asks[1].update(status="done", answer="A.")
        self.core.poll_asks()
        self.assertEqual(len([c for c in self.erp.calls if c[0] == "post"]), 1)

    def test_thanks_inside_a_question_is_a_question(self):
        self.core.handle(msg("danke, und was ist morgen fällig?"))
        self.assertEqual(len([c for c in self.erp.calls if c[0] == "post"]), 1)

    def test_one_contact_found_by_the_button_shows_the_card(self):
        """Run-through 2026-11-25: name and e-mail only, while the card held a
        note, a company and an invoice."""
        self.erp.modules = {"contacts": "view", "finance": "view"}
        self.erp.data["/api/v1/persons/5/history"] = {"entries": [
            {"content": "Wants a quote", "created_at": "2026-11-20T10:00:00"}]}
        self.erp.data["/api/v1/persons/5/invoices"] = [
            {"invoice_number": "INVM1", "status": "overdue", "amount_outstanding": "4800", "currency": "CHF",
             "due_date": "2026-11-01"},
            {"invoice_number": "INVM0", "status": "paid", "amount_outstanding": "0", "currency": "CHF"}]
        self.erp.data["/api/v1/persons?"] = [{"id": 5, "first_name": "Barbara", "last_name": "Example",
                                              "profession": "Architect", "notes": "Morning calls",
                                              "companies": [{"name": "Example Studio", "role": "Partner"}]}]
        out = self.core.handle(msg("/find Barbara"))
        text = out[0].text
        for part in ("Barbara Example", "Partner at Example Studio", "Architect", "Notes: Morning calls",
                     "Wants a quote", "INVM1: CHF 4,800.00"):
            self.assertIn(part, text)
        self.assertNotIn("INVM0", text)  # paid: not open

    def test_one_contact_without_finance_shows_no_invoices_and_asks_none(self):
        self.erp.modules = {"contacts": "view"}
        self.erp.data["/api/v1/persons/5/history"] = {"entries": []}
        self.erp.data["/api/v1/persons?"] = [{"id": 5, "first_name": "Barbara", "last_name": "Example"}]
        self.core.handle(msg("/find Barbara"))
        self.assertEqual(self.erp.gets("/api/v1/persons/5/invoices"), [])

    def test_unlinked_while_asking(self):
        self.ask()
        self.erp.dead_tokens.add("tok-7")
        out = self.core.poll_asks()
        self.assertEqual(out[0].text, UNLINKED_NOW)
        self.assertIsNone(self.store.get("telegram", "7"))

    def test_an_erp_that_stops_answering_is_given_up_on(self):
        self.ask()
        self.erp.down = True
        self.assertEqual(self.core.poll_asks(), [])
        self.t += 31 * 60
        out = self.core.poll_asks()
        self.assertIn("lost track", out[0].text)
        self.assertFalse(self.core.has_pending())

    def test_a_question_that_runs_forever_is_given_up_on(self):
        self.ask()
        self.erp.asks[1].update(status="running")
        self.t += 29 * 60
        self.assertEqual([o.text for o in self.core.poll_asks() if not o.edit_id], [])
        self.t += 2 * 60
        out = self.core.poll_asks()
        self.assertIn("lost track", out[-1].text)
        self.assertFalse(self.core.has_pending())

    def test_commands_and_buttons_still_work_while_a_question_is_open(self):
        self.erp.data["/api/v1/bridge/briefing"] = {"tasks_available": True, "tasks_overdue": [],
                                                  "tasks_due": [{"title": "a", "due_on": "2026-11-23"}]}
        self.ask()
        out = self.core.handle(msg("/tasks"))
        self.assertIn("Your tasks", out[0].text)
        self.assertEqual(self.erp.gets("/api/v1/bridge/briefing")[0][1], "tok-7")


class ReminderTime(Base):
    """E101: the time of the morning list is the user's setting in the ERP."""

    def setUp(self):
        super().setUp()
        self.link()
        self.erp.data["/api/v1/bridge/briefing"] = {
            "tasks_available": True, "tasks_overdue": [], "tasks_due": [{"title": "now", "due_on": "2026-11-23"}]}

    def when(self, h, m):
        return datetime(2026, 11, 23, h, m, tzinfo=ZoneInfo("Africa/Johannesburg"))

    def test_the_users_time_not_the_default(self):
        self.erp.profile = {"messenger_reminder": "06:15"}
        self.assertEqual(self.core.reminders(self.when(6, 14)), [])
        self.assertEqual(len(self.core.reminders(self.when(6, 15))), 1)

    def test_off_sends_nothing_and_reads_nothing(self):
        self.erp.profile = {"messenger_reminder": "off"}
        self.assertEqual(self.core.reminders(self.when(9, 0)), [])
        self.assertEqual(self.erp.gets("/api/v1/bridge"), [])

    def test_an_erp_without_the_setting_keeps_07_30(self):
        self.assertEqual(self.core.reminders(self.when(7, 29)), [])
        self.assertEqual(len(self.core.reminders(self.when(7, 30))), 1)

    def test_a_late_time_is_made_up_for_one_hour(self):
        self.erp.profile = {"messenger_reminder": "14:00"}
        self.assertEqual(len(self.core.reminders(self.when(14, 59))), 1)

    def test_a_late_time_missed_by_more_than_an_hour_is_skipped(self):
        self.erp.profile = {"messenger_reminder": "14:00"}
        self.assertEqual(self.core.reminders(self.when(15, 0)), [])
        self.assertEqual(self.core.reminders(self.when(15, 30)), [])  # marked done for today


class FakeTelegram:
    def __init__(self, updates=None):
        self.calls: list[str] = []
        self.sent: list = []
        self.updates = updates or []

    def get_me(self):
        self.calls.append("getMe")
        return "probe_bot"

    def get_updates(self, offset, timeout=25):
        self.calls.append("getUpdates")
        self.timeouts = getattr(self, "timeouts", []) + [timeout]
        out, self.updates = self.updates, []
        return out

    def send(self, out):
        self.calls.append("editMessageText" if out.edit_id else "sendMessage")
        self.sent.append(out)
        return out.edit_id or f"m{len(self.sent)}"

    def answer_button(self, _id):
        self.calls.append("answerCallbackQuery")


class Loop(Base):
    def runner(self, tg, clock=None):
        t = self.t = [0.0]

        def tick_clock():
            return t[0]

        def sleep(s):
            t[0] += s

        r = Runner(self.erp, self.store, tg, (7, 30), clock=clock or tick_clock, sleep=sleep,
                   now=lambda tz: datetime(2026, 11, 23, 6, 0, tzinfo=tz))
        return r

    def test_unarmed_never_touches_the_messenger(self):
        self.erp.armed = False
        self.link()
        tg = FakeTelegram([{"update_id": 1, "message": {"text": "/tasks", "chat": {"id": 7, "type": "private"},
                                                         "from": {"id": 7}}}])
        r = self.runner(tg)
        for _ in range(5):
            r.tick()
        self.assertEqual(tg.calls, [])
        self.assertEqual(self.erp.gets(), [])

    def test_erp_unreachable_counts_as_unarmed(self):
        self.erp.down = True
        tg = FakeTelegram()
        r = self.runner(tg)
        r.tick()
        r.tick()
        self.assertEqual(tg.calls, [])

    def test_armed_connects_then_answers(self):
        tg = FakeTelegram([{"update_id": 5, "message": {"text": "hello", "chat": {"id": 9, "type": "private"},
                                                         "from": {"id": 9}}}])
        r = self.runner(tg)
        r.tick()
        self.assertEqual(tg.calls[:2], ["getMe", "getUpdates"])
        self.assertEqual(tg.sent[0].text, NOT_LINKED)
        self.assertEqual(self.store.meta_get("telegram_offset"), "6")
        hb = [c for c in self.erp.calls if c[0] == "heartbeat"]
        self.assertTrue(hb[-1][1]["connected"])
        self.assertEqual(hb[-1][1]["username"], "probe_bot")

    def test_disarming_stops_the_messenger(self):
        tg = FakeTelegram()
        r = self.runner(tg)
        r.tick()
        n = len(tg.calls)
        self.erp.armed = False
        self.t[0] += 30  # the next heartbeat is due; a long poll takes up to 25 s of it
        for _ in range(3):
            r.tick()
        self.assertEqual(len(tg.calls), n)
        self.assertFalse(r.state.connected)

    def test_a_message_from_while_the_bot_was_off_is_dropped(self):
        now = 1_800_000_000
        tg = FakeTelegram([
            {"update_id": 1, "message": {"text": "/tasks", "date": now - 601,
                                         "chat": {"id": 9, "type": "private"}, "from": {"id": 9}}},
            {"update_id": 2, "message": {"text": "hello", "date": now - 60,
                                         "chat": {"id": 9, "type": "private"}, "from": {"id": 9}}},
        ])
        r = self.runner(tg)
        r.wall = lambda: now
        r.tick()
        self.assertEqual(len(tg.sent), 1)  # only the recent one is answered
        self.assertEqual(tg.sent[0].text, NOT_LINKED)
        self.assertEqual(self.store.meta_get("telegram_offset"), "3")  # both consumed

    def test_a_refused_token_is_not_retried_every_tick(self):
        class Refusing(FakeTelegram):
            def get_me(self):
                self.calls.append("getMe")
                raise telegram.TelegramError(401, "Telegram refused the bot token")
        tg = Refusing()
        r = self.runner(tg)
        r.tick()
        self.assertEqual(tg.calls, ["getMe"])
        beats = len([c for c in self.erp.calls if c[0] == "heartbeat"])
        for _ in range(10):  # 10 ticks of 30 s: within the wait
            r.tick()
        self.assertEqual(tg.calls, ["getMe"])
        self.assertGreater(len([c for c in self.erp.calls if c[0] == "heartbeat"]), beats)
        self.assertEqual(r.state.last_error, "Telegram refused the bot token")
        self.t[0] += 600
        r.tick()
        self.assertEqual(tg.calls, ["getMe", "getMe"])

    def test_an_open_question_is_followed_with_a_short_poll_and_edits(self):
        self.link("9")
        tg = FakeTelegram([{"update_id": 1, "message": {"text": "what is due?", "chat": {"id": 9, "type": "private"},
                                                         "from": {"id": 9}}}])
        r = self.runner(tg)
        r.tick()
        self.assertEqual(tg.sent[0].track, "ask:9")
        self.assertEqual(tg.timeouts, [25])
        self.erp.asks[1].update(status="running", steps=[{"key": "plan", "label": "Planning", "state": "running"}])
        r.tick()
        self.assertEqual(tg.timeouts[-1], 4)  # short while a question is open
        self.assertEqual(tg.sent[-1].edit_id, "m1")  # the status message, edited in place
        self.erp.asks[1].update(status="done", answer="All done.")
        r.tick()
        self.assertEqual(tg.sent[-1].text, "All done.")
        r.tick()
        self.assertEqual(tg.timeouts[-1], 25)

    def test_without_token_the_bot_stays_silent_and_says_so(self):
        r = self.runner(None)
        r.tick()
        hb = [c for c in self.erp.calls if c[0] == "heartbeat"]
        self.assertFalse(hb[-1][1]["token_present"])


class TelegramAdapter(unittest.TestCase):
    def test_errors_never_carry_the_token(self):
        def transport(method, url, **kw):
            raise net.HttpError(401, "Unauthorized")
        tg = telegram.Telegram("123:SECRET", transport=transport)
        with self.assertRaises(telegram.TelegramError) as ctx:
            tg.get_me()
        self.assertNotIn("SECRET", str(ctx.exception))
        self.assertIn("refused the bot token", str(ctx.exception))

    def test_parse_button_and_message(self):
        inc, cb = telegram.parse({"update_id": 1, "callback_query": {
            "id": "c1", "data": "cap:tasks", "from": {"id": 5, "username": "ann"},
            "message": {"chat": {"id": 5, "type": "private"}}}})
        self.assertEqual((inc.button, inc.account_id, inc.display, cb), ("cap:tasks", "5", "@ann", "c1"))
        inc, cb = telegram.parse({"update_id": 2, "message": {"text": "x", "chat": {"id": -3, "type": "group"},
                                                              "from": {"id": 5}}})
        self.assertFalse(inc.private)
        self.assertEqual(telegram.parse({"update_id": 3, "message": {"photo": []}}), (None, ""))

    def test_buttons_become_an_inline_keyboard(self):
        seen = {}

        def transport(method, url, body=None, **kw):
            seen.update(body)
            return {"ok": True, "result": {}}
        from bot.core import Outgoing
        telegram.Telegram("t", transport=transport).send(Outgoing("5", "hi", [[("A", "cap:a")]]))
        self.assertEqual(seen["reply_markup"]["inline_keyboard"][0][0], {"text": "A", "callback_data": "cap:a"})

    def test_send_returns_the_message_id_and_an_edit_replaces_the_text(self):
        seen = []

        def transport(method, url, body=None, **kw):
            seen.append((url.rsplit("/", 1)[1], body))
            if url.endswith("editMessageText") and body["text"] == "same":
                raise net.HttpError(400, "message is not modified")
            return {"ok": True, "result": {"message_id": 41}}
        from bot.core import Outgoing
        tg = telegram.Telegram("t", transport=transport)
        self.assertEqual(tg.send(Outgoing("5", "status")), "41")
        self.assertEqual(tg.send(Outgoing("5", "status 2", edit_id="41")), "41")
        self.assertEqual(seen[-1], ("editMessageText", {"chat_id": "5", "text": "status 2", "message_id": 41}))
        self.assertEqual(tg.send(Outgoing("5", "same", edit_id="41")), "41")  # 400 on an edit is not an error


class Net(unittest.TestCase):
    def test_ipv4_addresses_come_first(self):
        real = socket.getaddrinfo
        socket.getaddrinfo = lambda host, port, **kw: [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", port, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
        ]
        try:
            self.assertEqual(net._addresses("x", 1)[0][0], socket.AF_INET)
        finally:
            socket.getaddrinfo = real

    def test_erp_maps_status_codes(self):
        def t(status):
            def transport(*a, **kw):
                raise net.HttpError(status, "d")
            return Erp("http://e", "s" * 40, transport=transport)
        with self.assertRaises(Unauthorized):
            t(401).get("x", "/p")
        with self.assertRaises(Forbidden):
            t(403).get("x", "/p")
        with self.assertRaises(ErpError):
            t(409).pair(messenger="telegram", code="c", account_id="1", chat_id="1", display="")


class StoreFile(unittest.TestCase):
    def test_state_file_is_600(self):
        d = tempfile.mkdtemp()
        Store(os.path.join(d, "bot.db"))
        self.assertEqual(os.stat(os.path.join(d, "bot.db")).st_mode & 0o777, 0o600)


class DraftErp(FakeErp):
    """FakeErp plus the ERP's voice-draft routes (BOT-1c)."""

    def __init__(self, modules=None):
        super().__init__(modules)
        self.drafts: dict[int, dict] = {}
        self.files: list[dict] = []
        self.decide_error: Exception | None = None

    def post_file(self, token, path, **kw):
        self.calls.append(("post_file", token, path, kw["fields"]))
        self.files.append({"token": token, "path": path, **kw})
        n = len(self.drafts) + 1
        self.drafts[n] = {"id": n, "status": "transcribing", "steps": [
            {"key": "transcribe", "label": "Transcribing your voice message (on this machine)", "state": "running"}]}
        return dict(self.drafts[n])

    def post_form(self, token, path, fields):
        """Typed drafts (second run-through): `form_error` refuses the next one."""
        self.calls.append(("post_form", token, path, fields))
        if getattr(self, "form_error", None) is not None:
            raise self.form_error
        n = len(self.drafts) + 1
        self.drafts[n] = {"id": n, "status": "drafting", "source": "text", "steps": [
            {"key": "draft", "label": "Writing the draft", "state": "running"}]}
        return dict(self.drafts[n])

    def get(self, token, path):
        if path.startswith("/api/v1/bot/drafts/"):
            self.calls.append(("get", token, path))
            return dict(self.drafts[int(path.rsplit("/", 1)[1])])
        return super().get(token, path)

    def post(self, token, path, body):
        if path.startswith("/api/v1/bot/drafts/"):
            self.calls.append(("post", token, path, body))
            if path.endswith("/decision") and self.decide_error is not None:
                raise self.decide_error
            d = self.drafts[int(path.split("/")[5])]
            if path.endswith("/decision"):
                d.update({"status": "saved" if body["action"] == "save" else "discarded",
                          "note_ids": [11, 12], "task_ids": [21],
                          "person_url": "https://erp.example/contacts/persons/3"})
            return dict(d)
        return super().post(token, path, body)


READY = {"status": "ready", "nonce": "N0nce16charsXYZa", "contact": "Anna Muster",
         "note": "Met Anna about the offer.", "heard": "Ich habe Anna Muster getroffen.",
         "tasks": [{"title": "Send Anna the price list", "due": "2026-11-27", "said": "Freitag"},
                   {"title": "Think it over", "due": None, "said": "irgendwann"}],
         "steps": [{"key": "transcribe", "label": "Transcribing", "state": "done"},
                   {"key": "draft", "label": "Writing the draft", "state": "done"}]}


def voice_msg(account="7", private=True, seconds=12):
    return Incoming(messenger="telegram", account_id=account, chat_id=account, private=private,
                    voice="file-1", voice_seconds=seconds, voice_type="audio/ogg", message_id="500")


def tap(data, account="7", message_id="900"):
    return Incoming(messenger="telegram", account_id=account, chat_id=account, button=data,
                    display="@ada", message_id=message_id)


class VoiceDrafts(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.dir, "bot.db"))
        self.erp = DraftErp()
        self.fetched: list[str] = []
        self.core = Core(self.erp, self.store, "telegram", today=lambda: TODAY)
        self.core.fetch_voice = lambda ref: self.fetched.append(ref) or b"OggS-voice"
        self.store.put(Binding("telegram", "7", "7", "tok-7", "Ada"))

    def ready(self, **over):
        self.core.handle(voice_msg())
        self.core.track("draft:7", "300")
        self.erp.drafts[1].update({**READY, **over})
        return self.core.poll_drafts()

    def test_a_voice_message_is_uploaded_with_the_users_token_and_shows_its_steps(self):
        out = self.core.handle(voice_msg())
        self.assertEqual(self.fetched, ["file-1"])
        f = self.erp.files[0]
        self.assertEqual((f["token"], f["path"], f["data"], f["fields"]),
                         ("tok-7", "/api/v1/bot/drafts", b"OggS-voice", {"seconds": "12"}))
        self.assertIn("Transcribing your voice message", out[0].text)
        self.assertEqual(out[0].track, "draft:7")
        self.assertTrue(self.core.has_pending())

    def test_without_contacts_nothing_is_fetched_or_sent(self):
        self.erp.modules = {"dashboard": "view"}
        out = self.core.handle(voice_msg())
        self.assertIn("no access to Contacts", out[0].text)
        self.assertEqual((self.fetched, self.erp.files), ([], []))

    def test_an_unlinked_account_or_a_group_gets_nothing_fetched(self):
        self.assertEqual(self.core.handle(voice_msg(account="8"))[0].text, NOT_LINKED)
        self.assertEqual(self.core.handle(voice_msg(private=False)), [])
        self.assertEqual((self.fetched, self.erp.files), ([], []))

    def test_a_too_long_message_is_refused_before_the_download(self):
        out = self.core.handle(voice_msg(seconds=16 * 60))
        self.assertIn("longer than 15 minutes", out[0].text)
        self.assertEqual(self.fetched, [])

    def test_a_ready_draft_becomes_a_card_bound_to_its_message(self):
        out = self.ready(candidates=[{"id": 3, "name": "Anna Muster", "company": "Muster AG"}])
        card = out[-1]
        self.assertIn("Draft for the CRM, not saved yet.", card.text)
        self.assertIn("Contact: Anna Muster (Muster AG)", card.text)
        self.assertIn("Send Anna the price list, due Fri 27 Nov", card.text)
        self.assertIn('Think it over, no date (you said "irgendwann")', card.text)
        self.assertIn("Nothing is saved until you tap Save.", card.text)
        self.assertEqual(card.buttons, [[("Save", "dr:1:s0:N0nce16charsXYZa"), ("Discard", "dr:1:d:N0nce16charsXYZa")]])
        self.assertTrue(all(len(d) <= 64 for row in card.buttons for _, d in row))
        self.assertFalse(self.core.has_pending())
        # Nothing was decided: no decision call at all.
        self.assertFalse([c for c in self.erp.calls if c[0] == "post" and c[2].endswith("/decision")])
        self.core.track(card.track, "901")
        shown = [c for c in self.erp.calls if c[0] == "post" and c[2].endswith("/shown")]
        self.assertEqual(shown, [("post", "tok-7", "/api/v1/bot/drafts/1/shown", {"chat_id": "7", "message_id": "901"})])

    def test_save_sends_where_the_tap_came_from_and_takes_the_buttons_off(self):
        card = self.ready(candidates=[{"id": 3, "name": "Anna Muster", "company": "Muster AG"}])[-1]
        out = self.core.handle(tap(card.buttons[0][0][1], message_id="901"))
        decision = [c for c in self.erp.calls if c[0] == "post" and c[2].endswith("/decision")]
        self.assertEqual(decision[0][3], {"action": "save", "choice": 0, "nonce": "N0nce16charsXYZa",
                                          "chat_id": "7", "account_id": "7", "message_id": "901"})
        self.assertEqual((out[0].edit_id, out[0].drop_buttons), ("901", True))
        self.assertIn("Draft for the CRM", out[0].text)  # the card stays readable above the result
        self.assertIn("✓ Saved to the CRM: 2 notes (the contact and the company) and 1 task.", out[0].text)
        self.assertIn("https://erp.example/contacts/persons/3", out[0].text)

    def test_discard_says_nothing_was_saved(self):
        card = self.ready(candidates=[{"id": 3, "name": "Anna Muster", "company": None}])[-1]
        out = self.core.handle(tap(card.buttons[0][1][1], message_id="901"))
        decision = [c for c in self.erp.calls if c[0] == "post" and c[2].endswith("/decision")]
        self.assertEqual(decision[0][3]["action"], "discard")
        self.assertIn("Discarded. Nothing was saved.", out[0].text)

    def test_several_contacts_are_a_question_with_one_button_each(self):
        cands = [{"id": 3, "name": "Anna Muster", "company": "Muster AG"},
                 {"id": 4, "name": "Anna Musterli", "company": None}]
        card = self.ready(candidates=cands)[-1]
        self.assertIn("Which Anna Muster? Tap the right one below:", card.text)
        self.assertEqual([row[0][1] for row in card.buttons],
                         ["dr:1:s0:N0nce16charsXYZa", "dr:1:s1:N0nce16charsXYZa", "dr:1:d:N0nce16charsXYZa"])
        self.assertEqual(card.buttons[1][0][0], "Save to Anna Musterli")
        self.core.handle(tap(card.buttons[1][0][1], message_id="901"))
        decision = [c for c in self.erp.calls if c[0] == "post" and c[2].endswith("/decision")]
        self.assertEqual(decision[0][3]["choice"], 1)

    def test_no_contact_found_offers_only_discard(self):
        card = self.ready(candidates=[], contact="Nobody Here")[-1]
        self.assertIn('I found no contact named "Nobody Here".', card.text)
        self.assertEqual(card.buttons, [[("Discard", "dr:1:d:N0nce16charsXYZa")]])

    def test_a_note_naming_only_a_company_shows_the_company(self):
        """Run-through BOT-1e: a note about a firm, no person named. The ERP
        offers the company; the card says where the note goes, Save saves it."""
        card = self.ready(candidates=[{"id": 9, "name": "Moorfeld AG", "company": None, "kind": "company"}],
                          contact="")[-1]
        self.assertIn("Company: Moorfeld AG (no person named; the note goes on the company)", card.text)
        self.assertNotIn("I heard no contact's name", card.text)
        self.assertEqual(card.buttons[0][0][0], "Save")
        two = render_card({"candidates": [{"id": 9, "name": "Moorfeld AG", "kind": "company"},
                                          {"id": 8, "name": "Moorfeld Tec AG", "kind": "company"}]})
        self.assertIn("No person named. Which company? Tap the right one below:", two)

    def test_a_typed_note_without_contact_says_send_it_again(self):
        typed = render_card({"candidates": [], "contact": "", "source": "text", "heard": "x"})
        self.assertIn("Add the contact in the ERP, then send it again.", typed)
        self.assertNotIn("voice", typed)
        spoken = render_card({"candidates": [], "contact": "", "source": "voice", "heard": "x"})
        self.assertIn("then send the voice message again.", spoken)

    def test_a_refused_tap_says_why_and_changes_nothing(self):
        card = self.ready(candidates=[{"id": 3, "name": "Anna Muster", "company": None}])[-1]
        self.erp.decide_error = Forbidden("This button does not belong to this draft.")
        out = self.core.handle(tap(card.buttons[0][0][1], message_id="999"))
        self.assertEqual(out[0].text, "This button does not belong to this draft.")
        self.assertEqual(out[0].edit_id, "")
        self.erp.decide_error = ErpError(410, "This draft has expired, so nothing was saved.")
        out = self.core.handle(tap(card.buttons[0][0][1], message_id="901"))
        self.assertIn("expired", out[0].text)

    def test_a_malformed_button_is_refused_without_calling_the_erp(self):
        out = self.core.handle(tap("dr:x"))
        self.assertEqual(out[0].text, "That button does not belong to a draft I know, so nothing was saved.")
        self.assertFalse([c for c in self.erp.calls if c[0] == "post"])

    def test_a_failed_draft_says_the_erps_sentence(self):
        self.core.handle(voice_msg())
        self.erp.drafts[1].update({"status": "failed", "error": "I could not hear any words in that voice message."})
        out = self.core.poll_drafts()
        self.assertEqual(out[-1].text, "I could not hear any words in that voice message.")
        self.assertFalse(self.core.has_pending())

    def test_a_question_by_voice_is_asked_as_if_typed(self):
        """Run-through 5b: two of four voice messages were questions and became
        CRM notes. The ERP now answers `question` with what it heard, and the
        bot asks that through /bot/ask: no card, no buttons, nothing to save."""
        self.core.handle(voice_msg())
        self.core.track("draft:7", "300")
        self.erp.drafts[1].update({"status": "question", "heard": "Wer sind unsere  nächsten Gäste?",
                                   "steps": [{"key": "transcribe", "label": "Transcribing", "state": "done"},
                                             {"key": "question", "label": "Asking it as a question",
                                              "state": "done"}]})
        out = self.core.poll_drafts()
        asks = [c for c in self.erp.calls if c[0] == "post" and c[2] == "/api/v1/bot/ask"]
        self.assertEqual(asks, [("post", "tok-7", "/api/v1/bot/ask", {"question": "Wer sind unsere nächsten Gäste?"})])
        self.assertIn('Heard: "Wer sind unsere nächsten Gäste?"', [o.text for o in out])
        self.assertTrue(out[0].text.startswith("Done."))  # the status message, edited
        self.assertFalse([o for o in out if o.buttons])
        self.assertEqual(out[-1].track, "ask:7")
        self.assertTrue(self.core.has_pending())  # the question is open now, the draft is not
        self.assertFalse(self.core._drafts)

    def test_a_question_whose_words_are_gone_is_not_asked(self):
        self.core.handle(voice_msg())
        self.erp.drafts[1].update({"status": "question", "heard": None})
        out = self.core.poll_drafts()
        self.assertEqual(out[-1].text, "I lost track of that voice message. Please send it again.")
        self.assertFalse([c for c in self.erp.calls if c[0] == "post" and c[2] == "/api/v1/bot/ask"])

    # second run-through: typed notes, and the card that offers to ask instead
    def asks(self):
        return [c for c in self.erp.calls if c[0] == "post" and c[2] == "/api/v1/bot/ask"]

    def test_a_typed_note_is_drafted_and_a_typed_question_is_asked(self):
        """A meeting note typed into the chat was asked as a question and read
        leave days. Without "?" it is drafted now; with "?" it is asked."""
        out = self.core.handle(msg("Habe heute Anna Muster getroffen, ich schicke ihr die Preise."))
        forms = [c for c in self.erp.calls if c[0] == "post_form"]
        self.assertEqual(forms, [("post_form", "tok-7", "/api/v1/bot/drafts",
                                  {"text": "Habe heute Anna Muster getroffen, ich schicke ihr die Preise."})])
        self.assertEqual(out[0].track, "draft:7")
        # Run-through 5b-ter: a typed note is not called a voice message.
        self.assertTrue(out[0].text.startswith("Working on your note…"), out[0].text)
        self.assertNotIn("voice", out[0].text)
        self.assertEqual(self.asks(), [])
        # While that draft runs, a typed question is still answered.
        self.core.handle(msg("Was ist diese Woche offen"))
        self.assertEqual(len(self.asks()), 1)
        self.assertEqual(len([c for c in self.erp.calls if c[0] == "post_form"]), 1)

    def test_a_typed_question_mark_skips_the_draft(self):
        self.core.handle(msg("Was ist diese Woche offen?"))
        self.assertFalse([c for c in self.erp.calls if c[0] == "post_form"])
        self.assertEqual(len(self.asks()), 1)

    def test_typed_text_is_asked_when_the_erp_takes_no_draft(self):
        """View-only Contacts (403) or an ERP from before typed drafts (422): asked as before."""
        for err in (Forbidden("no"), ErpError(422, "Field required")):
            self.erp.form_error = err
            self.core.handle(msg("Anna Muster getroffen"))
        self.assertEqual(len(self.asks()), 1)  # the first is asked, the second waits behind it
        self.assertEqual(len(self.core._queued["7"]), 1)
        self.assertFalse(self.core._drafts)

    def test_without_contacts_typed_text_is_never_drafted(self):
        self.erp.modules = {"dashboard": "view"}
        self.core.handle(msg("Anna Muster getroffen"))
        self.assertFalse([c for c in self.erp.calls if c[0] == "post_form"])
        self.assertEqual(len(self.asks()), 1)

    def test_a_card_without_contact_or_task_offers_to_ask_it(self):
        """"Wer sind unsere nächsten Gäste?" heard as "Wir sind …" became a
        draft with no contact. The card offers to ask it; the ERP only ever
        gets a discard, and the words go to /bot/ask."""
        card = self.ready(candidates=[], tasks=[], contact="", heard="Wir sind unsere nächsten Gäste.")[-1]
        self.assertEqual(card.buttons, [[("Ask as a question", "dr:1:q:N0nce16charsXYZa")],
                                        [("Discard", "dr:1:d:N0nce16charsXYZa")]])
        out = self.core.handle(tap(card.buttons[0][0][1], message_id="901"))
        decision = [c for c in self.erp.calls if c[0] == "post" and c[2].endswith("/decision")]
        self.assertEqual(decision[0][3]["action"], "discard")
        self.assertEqual((out[0].edit_id, out[0].drop_buttons), ("901", True))
        self.assertIn("Asked as a question instead. Nothing was saved.", out[0].text)
        self.assertEqual([c[3] for c in self.asks()], [{"question": "Wir sind unsere nächsten Gäste."}])
        self.assertEqual(out[1].track, "ask:7")

    def test_a_card_with_a_contact_or_a_task_offers_no_question(self):
        card = self.ready(candidates=[])[-1]  # READY has tasks
        self.assertNotIn("Ask as a question", [t for row in card.buttons for t, _ in row])
        self.core.handle(voice_msg(account="7"))  # a second draft
        self.core.track("draft:7", "301")
        self.erp.drafts[2].update({**READY, "tasks": [], "candidates": [{"id": 3, "name": "Anna Muster",
                                                                          "company": None}]})
        card = self.core.poll_drafts()[-1]
        self.assertNotIn("Ask as a question", [t for row in card.buttons for t, _ in row])

    def test_a_typed_draft_says_you_wrote_and_a_typed_question_shows_no_heard(self):
        card = self.ready(source="text", candidates=[{"id": 3, "name": "Anna Muster", "company": None}])[-1]
        self.assertIn('You wrote: "Ich habe Anna Muster getroffen."', card.text)
        self.assertNotIn("Heard:", card.text)
        self.core.handle(msg("Wer kommt morgen"))
        self.core.track("draft:7", "302")
        n = max(self.erp.drafts)
        self.erp.drafts[n].update({"status": "question", "source": "text", "heard": "Wer kommt morgen"})
        out = self.core.poll_drafts()
        self.assertFalse([o for o in out if o.text.startswith("Heard:")])
        self.assertEqual(self.asks()[-1][3], {"question": "Wer kommt morgen"})

    def test_an_erp_from_before_voice_drafts_says_so(self):
        self.erp.post_file = lambda *a, **k: (_ for _ in ()).throw(ErpError(404, "Not Found"))
        out = self.core.handle(voice_msg())
        self.assertIn("does not make CRM entries from voice messages yet", out[0].text)

    def test_the_help_mentions_voice_messages_only_with_contacts(self):
        self.assertIn("send me a voice message", self.core._help({"contacts": "view"}))
        self.assertNotIn("voice message", self.core._help({"dashboard": "view"}))


class VoiceTelegram(unittest.TestCase):
    def test_parse_a_voice_message_and_the_message_of_a_tapped_button(self):
        inc, cb = telegram.parse({"update_id": 4, "message": {
            "message_id": 77, "date": 1, "chat": {"id": 5, "type": "private"}, "from": {"id": 5},
            "voice": {"file_id": "F1", "duration": 9, "mime_type": "audio/ogg"}}})
        self.assertEqual((inc.voice, inc.voice_seconds, inc.voice_type, inc.message_id, cb),
                         ("F1", 9, "audio/ogg", "77", ""))
        inc, cb = telegram.parse({"update_id": 5, "callback_query": {
            "id": "c2", "data": "dr:1:s0:n", "from": {"id": 5},
            "message": {"message_id": 901, "chat": {"id": 5, "type": "private"}}}})
        self.assertEqual((inc.button, inc.message_id), ("dr:1:s0:n", "901"))

    def test_download_refuses_a_large_file_before_fetching_it(self):
        calls = []

        def transport(method, url, **kw):
            calls.append((method, url.rsplit("/", 1)[-1]))
            return {"ok": True, "result": {"file_path": "voice/f.oga", "file_size": 30 * 1024 * 1024}}
        with self.assertRaises(telegram.TelegramError) as ctx:
            telegram.Telegram("123:SECRET", transport=transport).download("F1")
        self.assertEqual(calls, [("POST", "getFile")])
        self.assertNotIn("SECRET", str(ctx.exception))

    def test_download_fetches_the_bytes(self):
        def transport(method, url, **kw):
            if url.endswith("/getFile"):
                return {"ok": True, "result": {"file_path": "voice/f.oga", "file_size": 10}}
            assert method == "GET" and url.endswith("/voice/f.oga") and kw.get("binary") is True
            return b"OggS12345"
        self.assertEqual(telegram.Telegram("t", transport=transport).download("F1"), b"OggS12345")

    def test_a_decided_card_loses_its_buttons_and_a_status_edit_does_not_touch_them(self):
        seen = []

        def transport(method, url, body=None, **kw):
            seen.append(body)
            return {"ok": True, "result": {}}
        from bot.core import Outgoing
        tg = telegram.Telegram("t", transport=transport)
        tg.send(Outgoing("5", "Saved", edit_id="9", drop_buttons=True))
        tg.send(Outgoing("5", "step 2", edit_id="9"))
        self.assertEqual(seen[0]["reply_markup"], {"inline_keyboard": []})
        self.assertNotIn("reply_markup", seen[1])


class VoiceUpload(unittest.TestCase):
    def test_post_file_sends_multipart_with_the_users_token(self):
        seen = {}

        def transport(method, url, **kw):
            seen.update(kw, method=method, url=url)
            return {"id": 1, "status": "queued", "steps": []}
        Erp("http://e", "s" * 40, transport=transport).post_file(
            "tok", "/api/v1/bot/drafts", field="audio", filename="voice.ogg", data=b"\x00OggS\xff",
            content_type="audio/ogg", fields={"seconds": "12"})
        self.assertEqual((seen["method"], seen["url"]), ("POST", "http://e/api/v1/bot/drafts"))
        self.assertEqual(seen["headers"], {"Authorization": "Bearer tok"})
        self.assertTrue(seen["content_type"].startswith("multipart/form-data; boundary="))
        boundary = seen["content_type"].split("boundary=")[1].encode()
        raw = seen["raw"]
        self.assertIn(b'name="seconds"\r\n\r\n12\r\n', raw)
        self.assertIn(b'name="audio"; filename="voice.ogg"\r\nContent-Type: audio/ogg\r\n\r\n\x00OggS\xff\r\n', raw)
        self.assertTrue(raw.endswith(b"--" + boundary + b"--\r\n"))


if __name__ == "__main__":
    unittest.main()
