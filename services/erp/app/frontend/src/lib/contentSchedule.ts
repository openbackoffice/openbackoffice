import { parseApi } from "@/lib/datetime";

/** How late a scheduled draft may be and still go out by itself.
 *
 *  ⚠️ **This number is a MIRROR of `OVERDUE_GRACE` in
 *  `backend/app/api/v1/content.py`, and the backend is the one that decides.**
 *  Nothing in the browser holds anything back — the bot asks the ERP what is
 *  due, and the ERP applies this window. What the number does here is let the
 *  screen say the same thing the queue is doing, so a draft the bot will never
 *  pick up does not sit there looking merely late.
 *
 *  Two mirrored constants can drift, which is why the reason lives on both
 *  sides rather than only here: 24 hours covers a night, a restart and a working
 *  day on a box that is switched off between 22:00 and 08:00, and stops well
 *  short of a week. A post three weeks late is worse than no post (scope sync,
 *  2026-08-22).
 */
export const SEND_GRACE_HOURS = 24;

export type SendState = "unscheduled" | "waiting" | "overdue" | "too_old";

/** Where a draft stands relative to its plan time.
 *
 *  Three states rather than the two SO-2 Teil A had, and the third is the whole
 *  point of the split: `overdue` means "the bot has not got to it yet", while
 *  `too_old` means "the bot will not take it at all". Painting both as "Overdue"
 *  would leave a person waiting for something that is never going to happen.
 */
export function sendState(scheduledAt: string | null, now: Date = new Date()): SendState {
  if (!scheduledAt) return "unscheduled";
  const due = parseApi(scheduledAt);
  if (due > now) return "waiting";
  const hoursLate = (now.getTime() - due.getTime()) / 3_600_000;
  return hoursLate > SEND_GRACE_HOURS ? "too_old" : "overdue";
}
