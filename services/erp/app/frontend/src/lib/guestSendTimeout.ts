import type { GuestTouchpointStatus } from "@/lib/types";

/**
 * What to tell someone whose "Send" ran out of time (GS-2, 2026-10-09).
 *
 * A timeout says "we stopped waiting", not "nothing happened": the POST to Ali
 * answered 200 on the box and the mail went out once, while the screen said
 * "Could not send". So the card reloads the status and reports what the server
 * now says, by comparing the row before and after. `sent_at` is the witness, not
 * `state`: on a resend the row was already "sent" before the click.
 *
 * Deliberately NO retry. A guest mail sent twice is worse than a sentence that
 * asks the human to look.
 */
export function describeAfterSendTimeout(
  before: GuestTouchpointStatus | undefined,
  after: GuestTouchpointStatus | undefined,
): { message: string; kind: "success" | "error" } {
  const lead = "Sending took long. Status reloaded:";
  if (after && after.state === "sent" && after.sent_at && after.sent_at !== before?.sent_at) {
    return { message: `${lead} sent.`, kind: "success" };
  }
  if (after && after.state === "failed") {
    return { message: `${lead} failed${after.error ? `: ${after.error}` : "."}`, kind: "error" };
  }
  return {
    message: `${lead} not sent yet. The server may still be sending, so reload in a minute before trying again.`,
    kind: "error",
  };
}
