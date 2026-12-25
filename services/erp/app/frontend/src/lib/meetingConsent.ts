/**
 * The consent sentences the recorder shows, word for word (INTERVIEW-1).
 *
 * The SENTENCE is stored with the moment the box was ticked, not just the
 * tick: an interview's consent covers publication, and a checkbox that said
 * "recording" cannot carry that (the operator, 2026-10-17).
 *
 * ⚠️ The server accepts only these exact strings
 * (`backend/app/services/meeting_consent.py`), and
 * `tests/test_interview.py::test_consent_texts_match_the_frontend` reads both
 * files. A changed wording is a NEW constant here and a new entry there; an
 * old recording still waiting in IndexedDB carries the old sentence.
 */
export const RECORDING_CONSENT_V1 = "All participants consented to this recording.";

export const INTERVIEW_CONSENT_V1 =
  "All participants consented to this recording. The interviewee agreed that it may be published as an article, after they have read and approved the draft.";

export function consentTextFor(interview: boolean): string {
  return interview ? INTERVIEW_CONSENT_V1 : RECORDING_CONSENT_V1;
}
