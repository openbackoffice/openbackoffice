import { api } from "@/lib/api";
import { parseApi } from "@/lib/datetime";
import type { InboxResponse, MailListItem } from "@/lib/types";

/** What is known about a mail whose answer from the server never came. */
export interface UnansweredMail {
  to: string;
  subject: string;
  /** What the user wrote; empty for a forward without a note. */
  text: string;
  /** When Send was pressed, in ms. */
  since: number;
  account_key?: string;
}

/** Phone and server do not agree on the second. */
const CLOCK_SLACK_MS = 60_000;

const flat = (text: string) => text.replace(/\s+/g, " ").trim().toLowerCase();

/** Is it among these? Only a certain yes counts, because a yes throws the draft
 *  away: same recipient, sent since the button was pressed, same first words. */
export function isAmongSent(items: MailListItem[], mail: UnansweredMail): boolean {
  const to = mail.to.trim().toLowerCase();
  const start = flat(mail.text).slice(0, 60);
  return items.some(
    (m) =>
      m.to_addrs.some((a) => a.toLowerCase() === to) &&
      parseApi(m.received_at).getTime() >= mail.since - CLOCK_SLACK_MS &&
      (start !== "" ? flat(m.snippet ?? "").startsWith(start) : flat(m.subject ?? "") === flat(mail.subject)),
  );
}

/** Did it go out anyway?
 *
 *  "No answer" is not "not sent". A phone that is locked or changes from wifi to
 *  mobile data in that moment loses the ANSWER; the mail is with the server and
 *  leaves. "Sending failed" was then an invitation to write to a guest twice.
 *
 *  Looks more than once, because the server may still be at it. Null when the
 *  Sent folder could not be read either. */
export async function wasSentAnyway(mail: UnansweredMail): Promise<boolean | null> {
  let read = false;
  for (const wait of [0, 2_000, 4_000]) {
    await new Promise((resolve) => setTimeout(resolve, wait));
    try {
      const { data } = await api.get<InboxResponse>("/mail/inbox", {
        params: { folder: "Sent", limit: 10, account_key: mail.account_key },
        quietTimeout: true,
      });
      read = true;
      if (isAmongSent(data.items, mail)) return true;
    } catch {
      // Still no connection. The next round may have one.
    }
  }
  return read ? false : null;
}
