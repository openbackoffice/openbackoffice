"""
The skills check inside the onboarding wizard (Session 26, Block B) —
UNAUTHENTICATED routes.

Only reachable when HR ticked the box while minting the link. The legal framing
and why these are job samples rather than a test lives on the model
(`competency_task.py`); this module is the mechanics, and it has exactly two
promises to keep:

1. **`correct_answer` never leaves the server.** The task list route builds its
   own output objects field by field rather than serialising rows — a response
   model with the answer omitted would be one careless `model_dump` away from
   handing a new hire the key while they sit the check.
2. **The client never scores anything.** Answers are stored raw as they arrive;
   the sections are counted server-side at submit, from the same rows the
   questions came from. A score computed in a browser is a score the browser can
   choose.

`writing` is collected and NEVER scored. The prompt for it produces prose, and a
number attached to prose would claim something this system cannot measure. HR
reads it as text, next to the sentence "One data point for the conversation —
not a decision."
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1 import self_common
from app.api.v1.self_onboarding import open_submission_for, rate_limit
from app.core.database import get_session
from app.models.competency_task import SCORED_SECTIONS, CompetencyTask
from app.models.onboarding_submission import OnboardingSubmission

router = APIRouter(prefix="/self", tags=["self-service-onboarding"])

#: One answer per task, and a wizard has fifteen-ish tasks. The cap is a sanity
#: bound on a public route, not a rule about the check.
MAX_ANSWERS = 60


class CompetencyTaskOut(BaseModel):
    """What a candidate is allowed to see. Note what is NOT here."""
    model_config = ConfigDict(extra="forbid")
    id: int
    section: str
    prompt: str
    options: Optional[list] = None


class CompetencyTasksOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tasks: list[CompetencyTaskOut]


class CompetencyAnswerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: int
    answer: str = PydField(max_length=4000)


class CompetencyAnswersIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answers: list[CompetencyAnswerIn] = PydField(max_length=MAX_ANSWERS)


class CompetencyReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    saved: int


async def _require_check_enabled(
    session: AsyncSession, raw_token: str
) -> tuple[OnboardingSubmission, None]:
    """Same gate order as the other onboarding writes, plus the flag.

    A link minted WITHOUT a skills check 404s here rather than 403: the routes do
    not exist for that link, which is also true of a leave link pointed at them.
    """
    token, employee, _ = await self_common.require_active_token(
        session, raw_token, "onboarding"
    )
    if not token.include_competency_check:
        raise HTTPException(404, "This link is not valid")
    submission = await open_submission_for(session, employee.id)
    if submission is None:
        raise HTTPException(410, "This link is no longer active — please ask the office for a new one")
    if submission.status != "draft":
        raise HTTPException(409, "This has already been submitted — the office is reviewing it")
    return submission, None


@router.get("/{raw_token}/onboarding/competency", response_model=CompetencyTasksOut, dependencies=[Depends(rate_limit)])
async def list_competency_tasks(
    raw_token: str,
    session: AsyncSession = Depends(get_session),
):
    await _require_check_enabled(session, raw_token)
    rows = (await session.exec(
        select(CompetencyTask)
        .where(CompetencyTask.active == True)  # noqa: E712 — SQL, not Python truthiness
        .order_by(CompetencyTask.sort_order, CompetencyTask.id)
    )).all()
    # Built field by field on purpose — see promise 1 in the module docstring.
    return CompetencyTasksOut(
        tasks=[
            CompetencyTaskOut(id=t.id, section=t.section, prompt=t.prompt, options=t.options)
            for t in rows
        ]
    )


@router.post("/{raw_token}/onboarding/competency/answers", response_model=CompetencyReceipt, dependencies=[Depends(rate_limit)])
async def save_competency_answers(
    raw_token: str,
    body: CompetencyAnswersIn,
    session: AsyncSession = Depends(get_session),
):
    """Store the raw answers. Does NOT consume the token and does NOT score.

    Saved as they arrive so an interrupted check resumes where it stopped —
    a phone that runs out of battery halfway is a normal event, not an incident.
    """
    submission, _ = await _require_check_enabled(session, raw_token)
    result = dict(submission.competency_result or {})
    stored = {a["task_id"]: a for a in result.get("answers", []) if isinstance(a, dict)}
    now = datetime.utcnow().isoformat()
    for answer in body.answers:
        stored[answer.task_id] = {
            "task_id": answer.task_id,
            "answer": answer.answer,
            # Recorded as context, never shown as a timer. A visible clock turns
            # a work sample into pressure, which is not what is being measured.
            "answered_at": now,
        }
    result["answers"] = list(stored.values())
    submission.competency_result = result
    submission.updated_at = datetime.utcnow()
    session.add(submission)
    await session.commit()
    return CompetencyReceipt(saved=len(body.answers))


async def score_submission(
    session: AsyncSession, submission: OnboardingSubmission
) -> dict:
    """Count the scored sections. Called from the submit route, server-side only.

    Returns the stored result with a `sections` block added NEXT TO the answers,
    never replacing them: HR reads the raw answer when a score looks surprising,
    and a score without its answers is a number nobody can check.
    """
    result = dict(submission.competency_result or {})
    answers = {
        a["task_id"]: a.get("answer")
        for a in result.get("answers", [])
        if isinstance(a, dict) and "task_id" in a
    }
    rows = (await session.exec(
        select(CompetencyTask).where(CompetencyTask.active == True)  # noqa: E712
    )).all()

    sections: dict[str, dict[str, int]] = {}
    writing: list[dict] = []
    for task in rows:
        if task.section not in SCORED_SECTIONS or not task.correct_answer:
            # Unscored. Writing tasks are carried across WITH THEIR PROMPT: an
            # answer without its question is a paragraph HR cannot read, and the
            # prompt pool is editable, so the wording at the time of answering is
            # the only wording that explains the answer.
            given = answers.get(task.id)
            if task.section == "writing" and isinstance(given, str) and given.strip():
                writing.append({"task_id": task.id, "prompt": task.prompt, "answer": given})
            continue
        bucket = sections.setdefault(task.section, {"correct": 0, "total": 0})
        bucket["total"] += 1
        given = answers.get(task.id)
        if isinstance(given, str) and given.strip().lower() == task.correct_answer.strip().lower():
            bucket["correct"] += 1
    result["sections"] = sections
    result["writing"] = writing
    return result
