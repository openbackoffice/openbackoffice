import { describe, expect, it } from "vitest";
import { defaultSenderKey } from "./mailSender";

// Bug from production (the operator, 2026-12-07): a forward of a mail to info@fern42
// went out from the Umber mailbox, the first one in the list.
const sendable = ["umber", "fern42"];

describe("defaultSenderKey", () => {
  it("forwards from the mailbox the original arrived in, not the first in the list", () => {
    expect(defaultSenderKey("forward", "fern42", sendable)).toBe("fern42");
    expect(defaultSenderKey("forward", "umber", sendable)).toBe("umber");
  });

  it("falls back to the first sendable mailbox when the original's cannot send", () => {
    expect(defaultSenderKey("forward", "readonly-box", sendable)).toBe("umber");
    expect(defaultSenderKey("forward", null, sendable)).toBe("umber");
  });

  it("replies from the original's mailbox, as before", () => {
    expect(defaultSenderKey("reply", "fern42", sendable)).toBe("fern42");
    expect(defaultSenderKey("reply-all", "fern42", sendable)).toBe("fern42");
  });

  it("a new mail starts on the first sendable mailbox", () => {
    expect(defaultSenderKey("new", null, sendable)).toBe("umber");
    expect(defaultSenderKey("new", null, [])).toBeNull();
  });
});
