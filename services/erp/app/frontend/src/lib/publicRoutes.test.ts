import { describe, it, expect } from "vitest";
import { isPublicPath } from "./publicRoutes";

// The list guards one thing: a public page must never be able to redirect its
// visitor to /login. If a route drops out of here, the symptom is not a crash —
// it is a magic link that works for everyone except the people who once signed
// in to the ERP on that browser. That is a hard bug to attribute, which is why
// it is a test and not a comment.

describe("isPublicPath", () => {
  it("covers every route App.tsx renders outside the auth layout", () => {
    for (const path of [
      "/login",
      "/forgot-password",
      "/reset-password",
      "/kiosk/fern42",
      "/self/KPYZhei_G47ELnxrQf2uxWQJjNGIdXJfTsy22W2Y13M",
      "/r/abc123",
      // GS-BTC: the guest's Bitcoin pay page for a stay.
      "/pay/abc123",
      // INV-BTC-1: the same for an outgoing invoice, from the QR on its PDF.
      "/pay/invoice/abc123",
      // T-B2, second half (MK-2 Teil B). The newsletter unsubscribe link, and
      // the entry most likely to be opened by a browser that HAS a dead ERP
      // session: the operator’s own during the visual check, and anyone on the team
      // who is also a subscriber. Missing here, they are bounced to /login
      // while trying to unsubscribe.
      //
      // It is a unit test rather than a click-through on purpose: the click-
      // through belongs to a block that could be dropped when time runs short,
      // and this must not be the thing that falls with it.
      "/unsubscribe/abc123",
      // MK-4. The preference page sits one line ABOVE the unsubscribe link in
      // the same footer, carries the same token, and inherits every word of the
      // paragraph above. It is listed separately rather than assumed, because
      // the failure is invisible to everyone except the one person who will
      // click it before the newsletter goes out.
      "/preferences/abc123",
      // NI-2 b. The first-run wizard: a browser signed in to an earlier
      // installation at the same address would otherwise ping-pong between
      // /login and here.
      "/setup",
    ]) {
      expect(isPublicPath(path), path).toBe(true);
    }
  });

  it("does not treat the app itself as public", () => {
    for (const path of ["/", "/staff", "/staff/12", "/settings", "/finance/invoices"]) {
      expect(isPublicPath(path), path).toBe(false);
    }
  });

  it("matches the exact entries exactly, not as prefixes", () => {
    // "/login-history" would be an app route, not the login page. Prefix
    // matching is only right for the three that carry an opaque token.
    expect(isPublicPath("/login-history")).toBe(false);
    expect(isPublicPath("/reset-password-policy")).toBe(false);
    // ... and the token routes need the slash, so a bare "/self" is not public.
    expect(isPublicPath("/self")).toBe(false);
  });
});
