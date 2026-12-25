import type { ComposeKind } from "@/components/mail/ReplyEditor";

/** The mailbox a composer starts on, before the user picks another.
 *
 *  A reply and a forward both start on the mailbox the original arrived in:
 *  that is the hat the conversation is already wearing. A reply keeps that
 *  mailbox even when it cannot send (the server then says why); a forward
 *  falls back to the first mailbox that can.
 *
 *  Bug from production (the operator, 2026-12-07): a forward of a mail to
 *  info@tenant B went out from the tenant A mailbox. The forward used the first
 *  sendable mailbox in the list, whatever the original's was; it looked like
 *  "the active company", but it was only the order of the list.
 */
export function defaultSenderKey(
  kind: ComposeKind,
  parentAccountKey: string | null,
  sendableKeys: string[],
): string | null {
  if (kind === "reply" || kind === "reply-all") return parentAccountKey;
  if (kind === "forward" && parentAccountKey && sendableKeys.includes(parentAccountKey)) {
    return parentAccountKey;
  }
  return sendableKeys[0] ?? null;
}
