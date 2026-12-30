import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

/**
 * FB1 — the refresh must be single-flight.
 *
 * `/auth/refresh` rotates: the token it consumes is invalidated on the spot.
 * A contact detail page fires several queries at once, so when the access token
 * lapses they all 401 in the same tick. Before this, each one posted the same
 * stored refresh token; one won and the rest got "Refresh token reuse detected"
 * — which the old handler read as "session over" and turned into a hard
 * navigation to /login, taking the half-typed form with it.
 *
 * That is a CONCURRENCY property, so it is asserted by concurrency: N callers,
 * exactly one request. A test that calls it twice in sequence would pass
 * against the broken version.
 */

const post = vi.fn();
vi.mock("axios", () => {
  const instance = {
    interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
  };
  return { default: { create: () => instance, post: (...a: unknown[]) => post(...a) } };
});

function stubStorage() {
  const store = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v),
    removeItem: (k: string) => void store.delete(k),
    key: (i: number) => [...store.keys()][i] ?? null,
    get length() {
      return store.size;
    },
  });
  return store;
}

/** A JWT whose payload expires `secondsFromNow` from now. Signature is irrelevant
 *  here — the client only ever reads `exp`, and the server remains the authority. */
function tokenExpiringIn(secondsFromNow: number) {
  const payload = { sub: "1", exp: Math.floor(Date.now() / 1000) + secondsFromNow };
  return `header.${btoa(JSON.stringify(payload))}.signature`;
}

let store: Map<string, string>;

beforeEach(() => {
  vi.resetModules();
  post.mockReset();
  store = stubStorage();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("refreshAccessToken", () => {
  it("sends ONE request when several callers race, and gives them all the new token", async () => {
    store.set("refresh_token", "old-refresh");
    let resolve!: (v: unknown) => void;
    post.mockReturnValue(new Promise((r) => (resolve = r)));

    const { refreshAccessToken } = await import("./api");
    const calls = [refreshAccessToken(), refreshAccessToken(), refreshAccessToken()];
    // All three are queued against the same in-flight promise before it settles.
    expect(post).toHaveBeenCalledTimes(1);

    resolve({ data: { access_token: "new-access", refresh_token: "new-refresh" } });
    expect(await Promise.all(calls)).toEqual(["new-access", "new-access", "new-access"]);
    // Both halves of the rotation are stored, or the NEXT refresh replays a
    // token the server has already burned.
    expect(store.get("access_token")).toBe("new-access");
    expect(store.get("refresh_token")).toBe("new-refresh");
  });

  it("starts a fresh request once the previous one has settled", async () => {
    store.set("refresh_token", "old-refresh");
    post.mockResolvedValue({ data: { access_token: "a", refresh_token: "b" } });

    const { refreshAccessToken } = await import("./api");
    await refreshAccessToken();
    await refreshAccessToken();
    // Single-flight must not become "only ever once" — a session that lives for
    // hours refreshes many times.
    expect(post).toHaveBeenCalledTimes(2);
  });
});

/**
 * Session HRT, block B — how long the app is willing to wait.
 *
 * The point of these is the NEGATIVE case, and it is the one a hand-check
 * misses: a 30-second blanket timeout would have looked correct in review and
 * quietly guillotined the document scan, which the backend is allowed to spend
 * 85 seconds on. So every assertion below that a route is slow is worth more
 * than the assertion that the default is 30 s.
 */
describe("timeoutForRequest", () => {
  it("gives an ordinary route the short default", async () => {
    const { timeoutForRequest, DEFAULT_TIMEOUT_MS } = await import("./api");
    for (const url of ["/contacts", "/invoices/12", "/tasks?page=2", undefined]) {
      expect(timeoutForRequest(url, false)).toBe(DEFAULT_TIMEOUT_MS);
    }
  });

  it("lets every AI-backed route outlive the server's own cap", async () => {
    const { timeoutForRequest, AI_TIMEOUT_MS } = await import("./api");
    // ⚠️ **This list said "every" and named four of five until 2026-09-05.**
    // `/content/items/{id}/suggest` was added by BLOG-2 and never entered the
    // table, so the longest call in the app ran under the 30 s default. It was
    // not caught here because the test enumerated the routes it already knew
    // rather than the routes that exist — a green test whose name was a wider
    // claim than its body.
    //
    // The list to check against is the backend: every router that reaches
    // `ai_client.call_chat`, today via `mail_ai`, `document_scanner`,
    // `identity_scanner` and `content_ai`. Adding an AI route means adding a
    // line to SLOW_ROUTES and a line here.
    const aiRoutes = [
      "/mail/attachments/44/read-as-invoice",
      "/mail/attachments/44/read-as-contact",
      "/mail/9/ai-draft",
      "/channels/3/assistant",
      "/content/items/110/suggest",
      // INTERVIEW-1: missing at first, found on the first real run.
      "/content/items/63/interview/generate",
    ];
    for (const url of aiRoutes) expect(timeoutForRequest(url, false)).toBe(AI_TIMEOUT_MS);
    // The whole reason for the table: the backend gives up at 85 s (doc_ai) and
    // 90 s (mail_ai and content_draft, measured on the box), and the client must
    // still be listening when it does, or the user gets a blank stop instead of
    // the real reason.
    expect(AI_TIMEOUT_MS).toBeGreaterThan(90_000);
  });

  it("gives the article draft more than a measured run needs", async () => {
    const { timeoutForRequest, DEFAULT_TIMEOUT_MS } = await import("./api");
    // The three runs that were thrown away on 2026-09-05: 35.0 s, 37.2 s and
    // 30.4 s, measured on the box between the style-corpus read and
    // "article draft via claude-sonnet-5". Pinned as a NUMBER rather than as a
    // sentence, so the next person to shorten this cap has to argue with the
    // measurement instead of with a comment.
    const SLOWEST_MEASURED_MS = 37_200;
    expect(timeoutForRequest("/content/items/110/suggest", false)).toBeGreaterThan(
      SLOWEST_MEASURED_MS,
    );
    expect(DEFAULT_TIMEOUT_MS).toBeLessThan(SLOWEST_MEASURED_MS);
  });

  it("gives the folder scans minutes, because they are N scans behind one button", async () => {
    const { timeoutForRequest, BATCH_TIMEOUT_MS, AI_TIMEOUT_MS } = await import("./api");
    expect(timeoutForRequest("/document-intake/scan", false)).toBe(BATCH_TIMEOUT_MS);
    expect(timeoutForRequest("/document-intake/folders/2/initial-scan", false)).toBe(
      BATCH_TIMEOUT_MS,
    );
    // The website publish (FERN42-WEB-1) belongs to this tier: one GitHub call
    // per file of the post behind one button.
    expect(timeoutForRequest("/content/items/110/website/publish", false)).toBe(BATCH_TIMEOUT_MS);
    expect(timeoutForRequest("/content/items/110/website/translate", false)).toBe(AI_TIMEOUT_MS);
    expect(BATCH_TIMEOUT_MS).toBeGreaterThan(AI_TIMEOUT_MS);
  });

  it("gives anything carrying a file the wire time as well", async () => {
    const { timeoutForRequest, UPLOAD_TIMEOUT_MS, BATCH_TIMEOUT_MS } = await import("./api");
    expect(timeoutForRequest("/staff/7/documents", true)).toBe(UPLOAD_TIMEOUT_MS);
    // The two rules COMPOSE by taking the longer one. /incoming-invoices/scan is
    // both an upload and a vision call; picking either rule alone under-serves
    // it, and picking the shorter one would be the bug in miniature.
    expect(timeoutForRequest("/incoming-invoices/scan", true)).toBe(
      Math.max(UPLOAD_TIMEOUT_MS, 100_000),
    );
    // An upload must never SHORTEN a batch route.
    expect(timeoutForRequest("/document-intake/scan", true)).toBe(BATCH_TIMEOUT_MS);
  });

  it("gives the hand-sent guest mail the SMTP tier (GS-2)", async () => {
    const { timeoutForRequest, MAIL_SEND_TIMEOUT_MS, DEFAULT_TIMEOUT_MS } = await import("./api");
    expect(timeoutForRequest("/bookings/48/automation/send/confirmation", false)).toBe(MAIL_SEND_TIMEOUT_MS);
    expect(timeoutForRequest("/bookings/48/automation/send/bitcoin_payment", false)).toBe(MAIL_SEND_TIMEOUT_MS);
    expect(MAIL_SEND_TIMEOUT_MS).toBeGreaterThan(DEFAULT_TIMEOUT_MS);
    // The status read and the preview stay quick.
    expect(timeoutForRequest("/bookings/48/automation", false)).toBe(DEFAULT_TIMEOUT_MS);
    expect(timeoutForRequest("/bookings/48/automation/preview/confirmation", false)).toBe(DEFAULT_TIMEOUT_MS);
  });

  it("gives a mail attachment the time of the wire, in both directions", async () => {
    const { timeoutForRequest, UPLOAD_TIMEOUT_MS } = await import("./api");
    expect(timeoutForRequest("/mail/attachments/44/download", false)).toBe(UPLOAD_TIMEOUT_MS);
    expect(timeoutForRequest("/mail/383/reply", true)).toBe(UPLOAD_TIMEOUT_MS);
  });

  it("does not match a slow route by accident", async () => {
    const { timeoutForRequest, DEFAULT_TIMEOUT_MS } = await import("./api");
    // Anchored patterns: a lookalike prefix or suffix must not buy 100 seconds.
    for (const url of [
      "/mail/attachments/44/read-as-invoice/extra",
      "/x/mail/9/ai-draft",
      "/channels/abc/assistant",
      "/document-intake/scans",
      // `/campaign` is the sibling that stays on the default, and deliberately:
      // it copies an already-written text into a campaign row, with no model
      // and no outbound network. A pattern loose enough to sweep it up would
      // hide a genuinely hanging write behind 100 seconds of spinner.
      "/content/items/110/campaign",
      "/content/items/110/suggestions",
      "/content/items/abc/suggest",
    ]) {
      expect(timeoutForRequest(url, false)).toBe(DEFAULT_TIMEOUT_MS);
    }
  });
});

describe("isTimeout", () => {
  it("recognises both axios spellings and nothing else", async () => {
    const { isTimeout } = await import("./api");
    // ECONNABORTED is the default; ETIMEDOUT appears with clarifyTimeoutError.
    // Accepting both means a future axios config change cannot silently turn a
    // timeout back into an "unknown error" — which is the state B.3 fixes.
    expect(isTimeout({ code: "ECONNABORTED" })).toBe(true);
    expect(isTimeout({ code: "ETIMEDOUT" })).toBe(true);
    expect(isTimeout({ response: { status: 502 } })).toBe(false);
    expect(isTimeout({ code: "ERR_BAD_REQUEST" })).toBe(false);
    expect(isTimeout(null)).toBe(false);
    expect(isTimeout(undefined)).toBe(false);
  });
});

describe("TIMEOUT_MESSAGE", () => {
  it("stops at what is known and does not promise that nothing happened", async () => {
    const { TIMEOUT_MESSAGE } = await import("./api");
    // A POST that timed out on this side may have succeeded on the server. The
    // sentence must not claim otherwise, or someone creates the invoice twice.
    expect(TIMEOUT_MESSAGE).toMatch(/may still have gone through/i);
    expect(TIMEOUT_MESSAGE).not.toMatch(/nothing was saved|was not saved|failed/i);
    // House rule: no em-dashes in user-facing strings.
    expect(TIMEOUT_MESSAGE).not.toContain("—");
  });
});

describe("accessTokenSecondsLeft", () => {
  it("reads the expiry out of the stored token", async () => {
    store.set("access_token", tokenExpiringIn(600));
    const { accessTokenSecondsLeft } = await import("./api");
    expect(accessTokenSecondsLeft()).toBeGreaterThan(590);
    expect(accessTokenSecondsLeft()).toBeLessThanOrEqual(600);
  });

  it("returns 0 for an expired token rather than a negative number", async () => {
    store.set("access_token", tokenExpiringIn(-60));
    const { accessTokenSecondsLeft } = await import("./api");
    // The keep-alive tick treats 0 as "not my problem, let the 401 path handle
    // it". A negative value would sail past its `left > 0` guard and have it
    // refresh on every tick of an already-dead session.
    expect(accessTokenSecondsLeft()).toBe(0);
  });

  it("returns 0 instead of throwing on a token it cannot read", async () => {
    const { accessTokenSecondsLeft } = await import("./api");
    expect(accessTokenSecondsLeft()).toBe(0); // nothing stored
    store.set("access_token", "not-a-jwt");
    expect(accessTokenSecondsLeft()).toBe(0);
    store.set("access_token", "a.!!!not-base64!!!.c");
    expect(accessTokenSecondsLeft()).toBe(0);
  });
});
