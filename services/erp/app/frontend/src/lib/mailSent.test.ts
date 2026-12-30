import { describe, expect, it } from "vitest";
import type { MailListItem } from "@/lib/types";
import { isAmongSent, type UnansweredMail } from "./mailSent";

const pressed = Date.parse("2026-12-29T10:00:00Z");

const mail: UnansweredMail = {
  to: "Guest@example.com",
  subject: "Fwd: Arrival",
  text: "Dear guest,\n\nwe meet you at the gate.",
  since: pressed,
};

function sent(patch: Partial<MailListItem> = {}): MailListItem {
  return {
    id: 1, tenant_id: 1, account_key: "a", imap_folder: "Sent", subject: "Re: Arrival",
    from_addr: "us@example.com", from_name: null, to_addrs: ["guest@example.com"],
    snippet: "Dear guest, we meet you at the gate. Kind regards",
    thread_id: "t", received_at: "2026-12-29T10:00:04.123456",
    read_at: null, replied_at: null, starred: false, attachment_count: 0,
    ...patch,
  };
}

describe("isAmongSent", () => {
  it("finds the mail whose answer got lost", () => {
    expect(isAmongSent([sent({ id: 2, to_addrs: ["other@example.com"] }), sent()], mail)).toBe(true);
  });

  it("does not take an earlier mail to the same guest for this one", () => {
    expect(isAmongSent([sent({ received_at: "2026-12-29T09:50:00" })], mail)).toBe(false);
  });

  it("does not take another text to the same guest for this one", () => {
    expect(isAmongSent([sent({ snippet: "Thank you, the invoice is attached." })], mail)).toBe(false);
  });

  it("allows for a phone clock that is a few seconds ahead", () => {
    expect(isAmongSent([sent({ received_at: "2026-12-29T09:59:45" })], mail)).toBe(true);
  });

  it("tells a forward without a note by its subject", () => {
    const forward = { ...mail, text: "" };
    expect(isAmongSent([sent({ subject: "Fwd: Arrival", snippet: "> anything" })], forward)).toBe(true);
    expect(isAmongSent([sent()], forward)).toBe(false);
  });
});
