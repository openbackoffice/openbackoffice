"""The conversation in which the team teaches the assistant (LEARN-1, D201).

    "Remember: the bins go out on Tuesday"      a fact
    "That's wrong, the right answer is 45 days" a correction of the last answer
    "It's in the house manual"                  the place of the last answer; the
                                                question is then answered from it
    "2"                                         which of several places was meant
    "Forget that"                               the last thing this user taught

It comes through `POST /bot/ask` like any question: that is the one path a
messenger token may write to, and nothing here widens it. What a messenger may
write THROUGH it is a sentence its own user typed, stamped with their name, and
never anything a mail or a document said: no model output reaches the store.

A place is stored as a pointer. Its content is read again at every question,
through the ERP's routes, with the token of whoever asks (`fetch`).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import quote

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.permissions import MODULES, Permissions, tenant_scope
from app.models.assistant_learning import MAX_TEXT, AssistantLearning
from app.models.bot_ask import BotAsk
from app.models.tenant import Tenant
from app.services.bot_assistant import capabilities as caps
from app.services.bot_assistant import learning
from app.services.kb_passages import split_passages
from app.services.question_words import content_words, fold, question_language

logger = logging.getLogger(__name__)

#: How long the last question can still be corrected or told its place. Longer
#: than a follow-up (30 min): somebody looks it up and comes back.
TEACH_HOURS = 12
FORGET_HOURS = 24
CHOICE_MINUTES = 30
MAX_CHOICES = 5
#: Share of the said words a document's name must cover to be offered.
NAME_MIN = 0.6

#: The read step for what was taught. Not in `CAPABILITIES`: the planner never
#: chooses it, the code does.
TAUGHT = caps.Capability("taught", caps.ANY_MODULE, "what the team taught me", "")

TEACH_KIND = "teach"
#: What the trace keeps of a teaching message. The sentence itself lives in the
#: learning, where it can be edited and deleted; a copy here would outlive that.
TAUGHT_QUESTION = "(taught the assistant)"


@dataclass(frozen=True)
class Found:
    ref: str
    label: str
    #: The company the thing belongs to; None = the teacher's active company.
    tenant_id: Optional[int] = None
    personal: bool = False


@dataclass(frozen=True)
class Resume:
    """Answer this question again, now from the place just taught."""

    question: str
    source: AssistantLearning
    said: str


# ── the store ──────────────────────────────────────────────────────────────

async def readable_learnings(session: AsyncSession, perms: Permissions) -> list[AssistantLearning]:
    rows = (await session.exec(select(AssistantLearning).where(tenant_scope(AssistantLearning, perms)))).all()
    return [r for r in rows if learning.readable(r, perms)]


def own_company(default_tenant_id: Optional[int], perms: Permissions) -> Optional[int]:
    if perms.may_use_tenant(default_tenant_id):
        return default_tenant_id
    return min(perms.tenant_ids) if perms.tenant_ids else None


async def close_gap(session: AsyncSession, ask: BotAsk, *, everyones: bool = False) -> int:
    """Take a question off the list of gaps, with every time it was asked in the
    same words: by the same user, or by anyone when an admin does it."""
    query = select(BotAsk).where(BotAsk.gap.isnot(None))  # type: ignore[union-attr]
    if not everyones:
        query = query.where(BotAsk.user_id == ask.user_id)
    closed = 0
    for row in (await session.exec(query)).all():
        if fold(row.question) == fold(ask.question):
            row.gap = None
            session.add(row)
            closed += 1
    return closed


async def store(session: AsyncSession, perms: Permissions, *, tenant_id: int, kind: str, text: str,
                modules: list[str], question: Optional[BotAsk] = None, target_ref: Optional[str] = None,
                personal: bool = False, replaces: Optional[int] = None) -> AssistantLearning:
    """One learning, or one more wording on the row that says the same.

    Same place, same company, same readers: the new question is added to it,
    and that is how one place comes to answer several wordings. A correction of
    an earlier fact replaces it. Both only on the user's OWN rows: somebody
    else's is never changed by a message, both stay, and the newer date wins."""
    asked = question.question if question is not None else ""
    now = datetime.utcnow()
    mine = (await session.exec(select(AssistantLearning).where(
        AssistantLearning.user_id == perms.user_id,
        AssistantLearning.tenant_id == tenant_id, AssistantLearning.kind == kind))).all()
    row = None
    for r in mine:
        if r.personal != personal:
            continue
        if kind == "source" and r.target_ref == target_ref and sorted(r.modules) == sorted(modules):
            row = r
        elif kind != "source" and (r.id == replaces or fold(r.text) == fold(text)
                                   or (asked and any(fold(q) == fold(asked) for q in r.questions))):
            row = r
    if row is None:
        row = AssistantLearning(tenant_id=tenant_id, user_id=perms.user_id, kind=kind, text=text[:MAX_TEXT])
    row.text = text[:MAX_TEXT]
    row.names = learning.alias_names(text) if kind == "alias" else []
    row.target_ref = target_ref
    # Widened never, narrowed yes: a second wording about pay closes the row.
    row.modules = sorted({*modules, *(row.modules or [])})
    row.personal = personal
    if asked:  # the newest wording stands last, also when it was there before
        row.questions = [*(q for q in row.questions if fold(q) != fold(asked)), asked][-learning.MAX_QUESTIONS:]
    row.updated_at = now
    session.add(row)
    if question is not None and question.id:
        await close_gap(session, question)
    await session.commit()
    await session.refresh(row)
    logger.info("assistant learning %s (%s) stored by user %s", row.id, kind, perms.user_id)
    return row


async def mark_used(session: AsyncSession, ids: set[int]) -> None:
    for row in (await session.exec(select(AssistantLearning).where(
            AssistantLearning.id.in_(ids or {-1})))).all():  # type: ignore[union-attr]
        row.used_count += 1
        row.last_used_at = datetime.utcnow()
        session.add(row)


async def last_question(session: AsyncSession, user_id: int) -> Optional[BotAsk]:
    """The question a correction or a place refers to."""
    return (await session.exec(
        select(BotAsk).where(BotAsk.user_id == user_id, BotAsk.kind == "question", BotAsk.status == "done",
                             BotAsk.finished_at >= datetime.utcnow() - timedelta(hours=TEACH_HOURS))
        .order_by(BotAsk.finished_at.desc())  # type: ignore[union-attr]
    )).first()


async def open_choice(session: AsyncSession, user_id: int) -> Optional[BotAsk]:
    """The list a bare number answers: only if it was the LAST thing said."""
    row = (await session.exec(
        select(BotAsk).where(BotAsk.user_id == user_id, BotAsk.status == "done",
                             BotAsk.finished_at >= datetime.utcnow() - timedelta(minutes=CHOICE_MINUTES))
        .order_by(BotAsk.finished_at.desc())  # type: ignore[union-attr]
    )).first()
    return row if row is not None and row.pending else None


async def purge(session: AsyncSession) -> None:
    """A personal row whose user is gone can be read by nobody."""
    for row in (await session.exec(select(AssistantLearning).where(
            AssistantLearning.personal == True,  # noqa: E712 - SQL
            AssistantLearning.user_id.is_(None)))).all():  # type: ignore[union-attr]
        await session.delete(row)


# ── finding the place the user names ───────────────────────────────────────

def _covers(said: list[str], name: str) -> float:
    known = content_words(name)
    return sum(1 for w in said if any(learning._same(w, k) for k in known)) / len(said) if said else 0.0


async def _documents(ctx: caps.Ctx, said: list[str], tenants: dict[str, int]) -> list[tuple[float, Found]]:
    best: dict[tuple, tuple[float, str, Found]] = {}
    for f in await ctx.get("/api/v1/kb/files"):
        share = max(_covers(said, f["title"]), _covers(said, f"{f['title']} {f['path']}") - 0.01)
        if share < NAME_MIN:
            continue
        # Every document is filed twice (raw/ and wiki/) under one title; the
        # original (raw/) holds all of its text.
        key = (fold(f["title"]), f.get("tenant"))
        found = Found(f"kb:{f['path']}", caps.clip(f["title"], 120), tenants.get(f.get("tenant") or ""))
        rank = (share, f["path"])
        if key not in best or (-share, f["path"]) < (-best[key][0], best[key][1]):
            best[key] = (*rank, found)
    return [(share, found) for share, _path, found in best.values()]


async def _people(ctx: caps.Ctx, name: str, said: list[str]) -> list[tuple[float, Found]]:
    return [(_covers(said, caps._name(p)), Found(f"person:{p['id']}", caps.clip(caps._name(p), 120), p.get("tenant_id")))
            for p in await caps._people(ctx, name)]


async def _firms(ctx: caps.Ctx, name: str, said: list[str]) -> list[tuple[float, Found]]:
    rows = await ctx.get(f"/api/v1/companies?search={quote(name)}")
    rows = rows or caps.sounds_like(name, await ctx.get("/api/v1/companies"), lambda c: str(c.get("name") or ""))
    return [(_covers(said, str(c.get("name"))), Found(f"company:{c['id']}", caps.clip(c.get("name"), 120), c.get("tenant_id")))
            for c in rows[:MAX_CHOICES]]


async def _mails(ctx: caps.Ctx, name: str, said: list[str]) -> list[tuple[float, Found]]:
    data = await ctx.get(f"/api/v1/mail/inbox?search={quote(name)}&limit={MAX_CHOICES}")
    accounts = {a["account_key"]: a for a in await ctx.get("/api/v1/mail/accounts")}
    out = []
    for m in data.get("items") or []:
        who = m.get("from_name") or m.get("from_addr")
        # A mailbox this list does not know counts as personal: the closed side.
        personal = (accounts.get(m.get("account_key")) or {}).get("scope") != "company"
        out.append((1.0, Found(
            f"mail:{m['id']}", caps.clip(f"Mail from {who}, {str(m.get('received_at'))[:10]}: {m.get('subject')}", 160),
            m.get("tenant_id"), personal)))
    return out


async def find_place(ctx: caps.Ctx, name: str, hint: str, tenants: dict[str, int]) -> list[Found]:
    """What the user may have meant, best first. Reads with THEIR token, so a
    place they cannot open is a place they cannot name."""
    said = content_words(name) or [w for w in re.findall(r"[^\W_]+", fold(name)) if len(w) > 1]
    if not said:
        return []
    searches = {"kb": lambda: _documents(ctx, said, tenants), "person": lambda: _people(ctx, name, said),
                "company": lambda: _firms(ctx, name, said), "mail": lambda: _mails(ctx, name, said)}
    # Mail last: its search looks into the text, so nearly any word finds one.
    order = [hint] if hint else ["kb", "person", "company", "mail"]
    found: list[tuple[float, Found]] = []
    for key in order:
        if key == "mail" and found:
            break
        try:
            found += await searches[key]()
        except (caps.Refused, caps.ReadFailed) as exc:
            logger.info("assistant: no look at %s for a named place (%s)", key, type(exc).__name__)
    if not found and hint:
        return await find_place(ctx, name, "", tenants)
    found.sort(key=lambda sf: -sf[0])
    # A clear hit is not put up for a vote against worse ones.
    top = found[0][0] if found else 0
    return [f for share, f in found if share >= top - 0.02][:MAX_CHOICES]


# ── reading what was taught ────────────────────────────────────────────────

async def fetch(ctx: caps.Ctx, row: AssistantLearning, question: str) -> list[caps.Evidence]:
    """One learning as evidence for the asking user."""
    if row.kind != "source":
        when = row.updated_at.date().isoformat()
        about = f" (asked: \"{caps.clip(row.questions[-1], 200)}\")" if row.questions else ""
        return [caps.Evidence(f"learning:{row.id}", f"Taught {when}: {caps.clip(row.text, 50)}",
                              f"Taught by the team on {when}{about}: \"{caps.clip(row.text, MAX_TEXT)}\"",
                              learning=row.id)]
    kind, _, target = (row.target_ref or "").partition(":")
    if kind == "kb":
        rows = await ctx.get(f"/api/v1/kb/passages?q={quote(question)}&path={quote(target)}")
        out = [caps.passage(r) for r in rows]
    elif kind == "person":
        p = await ctx.get(f"/api/v1/persons/{int(target)}")
        out = [caps.Evidence(f"person:{p['id']}", f"Contact {caps.clip(caps._name(p), 40)}", caps._person_line(p)),
               *await caps._history(ctx, p, 10), *await caps._person_invoices(ctx, p)]
    elif kind == "company":
        out = [caps.company_evidence(await ctx.get(f"/api/v1/companies/{int(target)}"))]
    elif kind == "mail":
        m = await ctx.get(f"/api/v1/mail/{int(target)}")
        who = m.get("from_name") or m.get("from_addr")
        head = f"Mail from {caps.clip(who, 60)} on {str(m.get('received_at'))[:10]}, subject \"{caps.clip(m.get('subject'), 120)}\""
        out = [caps.Evidence(f"mail:{m['id']}", f"Mail from {caps.clip(who, 30)} {str(m.get('received_at'))[:10]}",
                             f"{head}: {part}", long=True)
               for part in split_passages(m.get("body_text") or m.get("snippet") or "")[:MAX_CHOICES]]
    else:
        out = []
    return [replace(e, learning=row.id) for e in out]


async def gather(ctx: caps.Ctx, rows: list[AssistantLearning], question: str) -> list[caps.Evidence]:
    """The evidence of every recalled row. A place this user may not open, or
    that is gone, is left out: the rest of the answer does not depend on it."""
    out: list[caps.Evidence] = []
    for row in rows:
        try:
            out += await fetch(ctx, row, question)
        except (caps.Refused, caps.ReadFailed, KeyError, TypeError, ValueError) as exc:
            logger.info("assistant learning %s could not be read (%s)", row.id, type(exc).__name__)
    return out


# ── the sentences ──────────────────────────────────────────────────────────

def _say(lang: Optional[str], de: str, en: str) -> str:
    return de if lang == "de" else en


def who_sees(row: AssistantLearning, company: str, lang: Optional[str]) -> str:
    if row.personal:
        return _say(lang, "nur für dich", "only for you")
    names = ", ".join(MODULES.get(m, m) for m in row.modules)
    if names:
        return _say(lang, f"für alle bei {company}, die im ERP Zugriff auf {names} haben",
                    f"for everyone at {company} who has access to {names} in the ERP")
    return _say(lang, f"für alle bei {company}", f"for everyone at {company}")


def undo_line(lang: Optional[str]) -> str:
    return _say(lang, "Falls das falsch war: schreib \"vergiss das\", oder ändere es im ERP unter Knowledge, Learned.",
                "If that was wrong: write \"forget that\", or change it in the ERP under Knowledge, Learned.")


def gap_hint(lang: Optional[str]) -> str:
    """Said under an answer that found nothing, so the user knows the words."""
    return _say(
        lang,
        "Weisst du, wo es steht? Schreib zum Beispiel \"steht im Mietvertrag\" (Dokument, Kontakt, Firma oder Mail) "
        "oder \"richtig ist: ...\". Beim nächsten Mal weiss ich es.",
        "Do you know where it is? Write for example \"it's in the lease\" (a document, contact, company or mail) "
        "or \"the right answer is: ...\". Next time I will know.")


# ── the conversation ───────────────────────────────────────────────────────

async def _companies(session: AsyncSession) -> tuple[dict[str, int], dict[int, str]]:
    rows = (await session.exec(select(Tenant))).all()
    return {t.name: t.id for t in rows}, {t.id: t.display_name for t in rows}


async def is_teaching(session: AsyncSession, user_id: int, text: str) -> bool:
    """For the typed-message route, which otherwise drafts a CRM entry: a
    correction only counts as one while there is a question to correct."""
    said = learning.parse(text)
    if said is None:
        return False
    if said.kind in ("remember", "forget"):
        return True
    if said.kind == "choose":
        return await open_choice(session, user_id) is not None
    return await last_question(session, user_id) is not None


async def handle(job, ctx: caps.Ctx) -> Optional[Resume | bool]:
    """True: it was teaching, the reply is written. A Resume: answer that
    question from the place just taught. None: not teaching, answer it."""
    ask: BotAsk = job.ask
    said = learning.parse(ask.question)
    if said is None:
        return None
    session = job.session
    choice = await open_choice(session, ask.user_id) if said.kind == "choose" else None
    if said.kind == "choose" and choice is None:
        return None
    user, perms = await job.holder()
    last = await last_question(session, ask.user_id)
    lang = question_language(ask.question) or (question_language(last.question) if last is not None else None)
    ask.kind = TEACH_KIND
    ask.question = TAUGHT_QUESTION
    ask.plan = [{"capability": TAUGHT.key, "taught": said.kind}]
    ask.sources = []

    def reply(de: str, en: str) -> bool:
        ask.answer = _say(lang, de, en)
        return True

    if perms.is_service:
        return reply("Dieses Konto darf nur lesen, deshalb merke ich mir hier nichts.",
                     "This account may only read, so I take no notes from it.")
    company = own_company(user.default_tenant_id, perms)
    if company is None:
        return reply("Dein ERP-Konto gehört zu keiner Firma, deshalb kann ich es nirgends ablegen.",
                     "Your ERP account belongs to no company, so I have nowhere to keep it.")
    by_name, display = await _companies(session)

    if said.kind == "forget":
        return await _forget(session, perms, reply)

    if said.kind == "remember":
        if not content_words(said.body):
            return reply("Was soll ich mir merken? Schreib zum Beispiel \"merk dir: Kehricht ist am Dienstag\".",
                         "What should I remember? Write for example \"remember: the bins go out on Tuesday\".")
        i = await job.step("learn", "Taking a note")
        kind = "alias" if learning.alias_names(said.body) else "fact"
        row = await store(session, perms, tenant_id=company, kind=kind, text=said.body,
                          modules=learning.modules_for(said.body))
        await job.done(i)
        ask.answer = _noted(row, display.get(row.tenant_id, ""), lang)
        return True

    if said.kind == "choose":
        pending = choice.pending or {}
        places = pending.get("places") or []
        if not 1 <= said.number <= len(places):
            # The list stays open: the reply carries it on.
            ask.pending = pending
            return reply(f"Bitte eine Zahl von 1 bis {len(places)}.", f"Please pick a number from 1 to {len(places)}.")
        asked = await session.get(BotAsk, pending.get("ask_id") or 0)
        if asked is None or asked.user_id != ask.user_id:
            return reply("Ich weiss nicht mehr, zu welcher Frage das gehört. Bitte stell sie nochmals.",
                         "I no longer know which question that was for. Please ask it again.")
        return await _learn_place(job, perms, asked, Found(**places[said.number - 1]), company, display, lang)

    if last is None:
        return reply("Ich weiss nicht, zu welcher Frage das gehört. Stell sie bitte nochmals, dann sag es mir.",
                     "I do not know which question that is about. Please ask it again, then tell me.")

    if said.kind == "correct":
        if not said.body:
            last.gap = "wrong"
            session.add(last)
            return reply("Danke, ich habe es als falsch vermerkt. Was ist richtig? Schreib \"richtig ist: ...\", "
                         "oder wo es steht, zum Beispiel \"steht im Mietvertrag\".",
                         "Thank you, I marked it as wrong. What is right? Write \"the right answer is: ...\", "
                         "or where it is, for example \"it's in the lease\".")
        i = await job.step("learn", "Taking a note")
        replaces = next((int(s.split(":")[1]) for s in last.sources or [] if s.startswith("learning:")), None)
        row = await store(session, perms, tenant_id=company, kind="fact", text=said.body, question=last,
                          modules=sorted({*learning.plan_modules(last.plan),
                                          *learning.modules_for(f"{last.question} {said.body}")}),
                          replaces=replaces)
        await job.done(i)
        ask.answer = _noted(row, display.get(row.tenant_id, ""), lang)
        return True

    # a place
    i = await job.step("place", f"Looking for \"{caps.clip(said.body, 60)}\"")
    places = await find_place(ctx, said.body, said.hint, by_name)
    await job.done(i, count=len(places))
    if not places:
        return reply(f"Ich finde nichts, das \"{caps.clip(said.body, 80)}\" heisst: kein Dokument, keinen Kontakt, keine "
                     "Firma und keine Mail, die du öffnen darfst. Ist das schon die Antwort? Dann schreib \"richtig ist: ...\".",
                     f"I find nothing called \"{caps.clip(said.body, 80)}\": no document, contact, company or mail you may "
                     "open. If that is the answer itself, write \"the right answer is: ...\".")
    if len(places) > 1:
        ask.pending = {"ask_id": last.id, "places": [vars(p) for p in places]}
        lines = "\n".join(f"{n}. {p.label}" for n, p in enumerate(places, 1))
        return reply(f"Welches meinst du? Antworte mit der Zahl.\n{lines}", f"Which one? Reply with the number.\n{lines}")
    return await _learn_place(job, perms, last, places[0], company, display, lang)


def _noted(row: AssistantLearning, company: str, lang: Optional[str]) -> str:
    about = ""
    if row.questions:
        about = _say(lang, f"\nZur Frage: {row.questions[-1]}", f"\nFor the question: {row.questions[-1]}")
    return (_say(lang, f"Gemerkt: \"{row.text}\"", f"Noted: \"{row.text}\"") + about
            + _say(lang, f"\nGilt ab sofort {who_sees(row, company, lang)}.", f"\nIt counts from now on {who_sees(row, company, lang)}.")
            + "\n" + undo_line(lang))


async def _learn_place(job, perms: Permissions, asked: BotAsk, place: Found, company: int,
                       display: dict[int, str], lang: Optional[str]) -> Resume:
    tenant_id = place.tenant_id if perms.may_use_tenant(place.tenant_id) else company
    row = await store(
        job.session, perms, tenant_id=tenant_id, kind="source", text=place.label, question=asked,
        target_ref=place.ref, personal=place.personal,
        modules=sorted({learning.TARGET_MODULES[place.ref.split(":", 1)[0]], *learning.modules_for(asked.question)}))
    return Resume(asked.question, row, _say(
        lang, f"Gemerkt: das steht in \"{place.label}\" (gilt {who_sees(row, display.get(tenant_id, ''), lang)}).",
        f"Noted: that is in \"{place.label}\" ({who_sees(row, display.get(tenant_id, ''), lang)})."))


async def _forget(session: AsyncSession, perms: Permissions, reply) -> bool:
    row = (await session.exec(
        select(AssistantLearning).where(AssistantLearning.user_id == perms.user_id,
                                        AssistantLearning.updated_at >= datetime.utcnow() - timedelta(hours=FORGET_HOURS))
        .order_by(AssistantLearning.updated_at.desc())  # type: ignore[attr-defined]
    )).first()
    if row is None:
        return reply("Du hast mir in den letzten 24 Stunden nichts beigebracht. Älteres löschst du im ERP unter Knowledge, Learned.",
                     "You taught me nothing in the last 24 hours. Older entries are deleted in the ERP under Knowledge, Learned.")
    text = row.text
    if row.kind == "source" and len(row.questions) > 1:
        # Only the wording just taught goes; the place still answers the others.
        text = f"{row.questions[-1]} ({row.text})"
        row.questions = row.questions[:-1]
        session.add(row)
    else:
        await session.delete(row)
    return reply(f"Vergessen: \"{text}\".", f"Forgotten: \"{text}\".")
