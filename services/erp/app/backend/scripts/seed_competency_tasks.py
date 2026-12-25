"""
Session 26 Block B — seed the skills-check task pool with PLACEHOLDERS.

⚠️ THE WORDING HERE IS A PLACEHOLDER, NOT THE CHECK. The operator of each
installation writes the real tasks (F2, 2026-08-12); this file exists so the
wizard has something to render on a dev box and so the shape of a good task is
written down somewhere. Replace the text, keep the shape, re-run — it is
idempotent by prompt.

WHAT MAKES A GOOD TASK HERE (the shape, which is the part worth keeping):

- It is the JOB, not a puzzle. "A guest pays R500 for a R340 bill" is something
  that happens at the till every day; a figural matrix is not. That distinction
  is the legal one as well as the useful one — see competency_task.py and
  known-context.md -> "Session-26-Recherche".
- It is answerable in one line, in plain English, on a phone.
- Numeracy and reading have ONE unambiguous correct answer, written the way a
  person would type it (the comparison strips whitespace and ignores case).
- Writing tasks have NO correct answer and are never scored. They exist so a
  human can read a sentence the person wrote.

Run:
  docker compose exec backend python -m scripts.seed_competency_tasks
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import asyncio

from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.models.competency_task import CompetencyTask

engine = create_async_engine(settings.database_url)
AsyncSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


# (section, prompt, options, correct_answer, sort_order)
TASKS: list[tuple[str, str, list[str] | None, str | None, int]] = [
    # ── Numeracy: money at the till and on a worksheet ────────────
    ("numeracy", "A guest's bill is R340. They pay with a R500 note. How much change do you give them?", None, "160", 10),
    ("numeracy", "Three guests share a bill of R450 equally. How much does each one pay?", None, "150", 20),
    ("numeracy", "You sell 4 bottles at R35 each. What is the total?", None, "140", 30),
    ("numeracy", "A room costs R1,200 per night. What do 3 nights cost?", None, "3600", 40),
    ("numeracy", "You start a shift with 24 clean towels and use 9. How many are left?", None, "15", 50),
    ("numeracy", "A R200 item has 10% off. What does the guest pay?", ["R180", "R190", "R210", "R220"], "R180", 60),

    # ── Reading: following a written instruction ──────────────────
    ("reading", "A note says: 'Check in the guests in cottage 3 first, then cottage 1.' Which cottage do you go to first?", ["Cottage 1", "Cottage 3", "Either one"], "Cottage 3", 110),
    ("reading", "A label says: 'Store below 5 degrees. Use within 2 days of opening.' You opened it on Monday. What is the last day you may use it?", ["Monday", "Tuesday", "Wednesday", "Friday"], "Wednesday", 120),
    ("reading", "A message says: 'The guest arrives late, please leave the key in the office and switch the outside light on.' What are the two things to do?", ["Leave the key and switch the light on", "Wait for the guest and switch the light on", "Leave the key and lock the office"], "Leave the key and switch the light on", 130),
    ("reading", "A sign says: 'No entry between 14:00 and 16:00.' May you enter at 15:00?", ["Yes", "No"], "No", 140),
    ("reading", "A booking note says: 'Two adults, one child, arriving Friday, leaving Sunday.' How many nights is that?", ["1", "2", "3"], "2", 150),

    # ── Writing: read by a human, NEVER scored ────────────────────
    ("writing", "In two or three sentences: a guest tells you the hot water in their cottage is not working. Write the message you would send to your supervisor.", None, None, 210),
    ("writing", "In two or three sentences: tell us about a job you have done before and what you were responsible for.", None, None, 220),
]


async def seed() -> None:
    async with AsyncSessionLocal() as session:
        created = 0
        for section, prompt, options, correct, order in TASKS:
            existing = (await session.exec(
                select(CompetencyTask).where(CompetencyTask.prompt == prompt)
            )).first()
            if existing:
                continue
            session.add(CompetencyTask(
                section=section,
                prompt=prompt,
                options=options,
                correct_answer=correct,
                sort_order=order,
            ))
            created += 1
        await session.commit()
        print(f"Seeded {created} competency task(s); {len(TASKS) - created} already present.")
        print("Reminder: these are PLACEHOLDERS. Replace the wording with your own.")


if __name__ == "__main__":
    asyncio.run(seed())
