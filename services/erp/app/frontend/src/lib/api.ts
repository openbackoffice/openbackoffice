import { sessionHeld } from "@/lib/sessionActivity";
import axios from "axios";

export const api = axios.create({
  baseURL: "/api/v1",
  withCredentials: true,
  // NO `timeout` here on purpose — it is set per request below. See the block
  // above the interceptor for why the difference matters.
});

/**
 * HOW LONG THE APP IS WILLING TO WAIT (Session HRT, block B).
 *
 * Until now there was no timeout at all: the axios instance waited for ever,
 * the browser eventually gave up on its own, and the app was never told. What
 * the user saw was a button that went into its loading state and stayed there.
 * A failure nobody is told about is indistinguishable from one that is still
 * working, which is how the Cloudflare 520 of 2026-08-12 read as "it hangs".
 *
 * ⚠️ ONE GLOBAL SMALL VALUE WOULD HAVE BEEN THE WRONG FIX, and it is the
 * obvious one. A document scan is ALLOWED to take 85 seconds
 * (`doc_ai_timeout_seconds`, measured in Session RS: the slowest successful OCR
 * run in 30 was 25.7 s, and the cap is 3.3x that). A 30-second blanket cap
 * would cut off precisely the feature this whole chain exists for. So there are
 * four tiers, and which tier a request lands in is a statement about it.
 *
 * ⚠️ THE REFRESH DELIBERATELY HAS NONE. `refreshAccessToken` below uses bare
 * axios, so nothing here reaches it, and that is on purpose rather than by
 * omission: a timeout on the refresh ends in `endSession()`, which is a hard
 * navigation to /login taking the half-typed form with it. FB1 exists because
 * that happened.
 */

/** Everything that is a database read or a small write. Nothing here has any
 *  business taking half a minute; if it does, that is an outage and saying so
 *  quickly is better than spinning. */
export const DEFAULT_TIMEOUT_MS = 30_000;

/** ONE model call behind a button. Deliberately ABOVE the server's own caps
 *  (doc_ai 85 s, mail_ai 90 s) so that when the provider hangs, the answer the
 *  user gets is the backend's real error rather than a client-side guillotine.
 *  Below Cloudflare's ~100 s window is not achievable here and does not need to
 *  be: the backend gives up first, which is exactly what the 85 s cap is for. */
export const AI_TIMEOUT_MS = 100_000;

/** N model calls behind ONE button. The intake scan waits up to 90 s for the
 *  host to run rclone and THEN OCRs every new file it found, so its honest
 *  worst case is minutes. Cutting it at 100 s would break a working feature;
 *  leaving it uncapped would rebuild the bug this file is fixing. */
export const BATCH_TIMEOUT_MS = 600_000;

/** Anything carrying a file. The deadline has to cover the wire, not the
 *  server: a staff document or a channel screenshot over the tunnel from a
 *  phone is minutes of uplink before the backend has seen a single byte, and
 *  30 s would fail it with a message about the server that names the wrong
 *  party. Recognised from the BODY rather than the URL, because that is the one
 *  property an upload cannot hide — there are eight upload call sites today and
 *  a ninth would otherwise have to remember a list. */
export const UPLOAD_TIMEOUT_MS = 120_000;

/** ONE mail handed to an SMTP server behind a button. The server's socket
 *  timeout is 30 s per step (`mail_smtp._deliver`: connect, login, send), so a
 *  slow relay is entitled to more than the default, and the default is exactly
 *  what cut the confirmation to Ali on 2026-10-09 (GS-2): the POST answered
 *  200 on the box, the mail went out once, and the screen said "Could not
 *  send" because the hotspot made the round trip longer than 30 s. */
export const MAIL_SEND_TIMEOUT_MS = 90_000;

declare module "axios" {
  interface AxiosRequestConfig {
    /** The caller handles a timeout itself (it reloads and says what it found),
     *  so the central "did not answer in time" toast would be a second,
     *  less precise sentence about the same event. */
    quietTimeout?: boolean;
  }
}

/**
 * Routes that are allowed to be slow, and why. Matched against the request URL
 * (relative to baseURL, so no `/api/v1` prefix).
 *
 * A LIST RATHER THAN A FLAG AT EACH CALL SITE, deliberately: a per-call option
 * is forgettable one call at a time and the failure is silent (a new AI route
 * simply gets guillotined at 30 s and reads as a flaky model). This way there
 * is exactly one place to read, and one place a reviewer can notice is missing
 * an entry. A caller can still override by passing `timeout` explicitly.
 *
 * ⚠️ ADDING AN AI ROUTE MEANS ADDING A LINE HERE. If you skipped it, the
 * symptom is a scan that "randomly fails after 30 seconds".
 */
export const SLOW_ROUTES: ReadonlyArray<{ pattern: RegExp; ms: number }> = [
  // A single vision call on an attachment or an uploaded document.
  { pattern: /^\/mail\/attachments\/\d+\/read-as-(invoice|contact)$/, ms: AI_TIMEOUT_MS },
  { pattern: /^\/incoming-invoices\/scan$/, ms: AI_TIMEOUT_MS },
  // A single chat call: mail draft and the in-channel assistant.
  { pattern: /^\/mail\/\d+\/ai-draft$/, ms: AI_TIMEOUT_MS },
  { pattern: /^\/channels\/\d+\/assistant$/, ms: AI_TIMEOUT_MS },
  // A single chat call, and the LONGEST one there is: a blog article or a
  // newsletter written against the style corpus (BLOG-2/BLOG-3).
  //
  // ⚠️ **This line was missing from BLOG-2 until 2026-09-05, and the warning
  // above predicted the symptom exactly.** Measured on the box while the operator
  // was trying to write a real article, three consecutive runs: **35.0 s,
  // 37.2 s and 30.4 s** from the style-corpus read to `article draft via
  // claude-sonnet-5`. All three finished, all three answered `200 OK`, and all
  // three were thrown away here at 30 s — so the feature was not flaky, it was
  // unreachable at this corpus size, and every attempt was paid for.
  //
  // It is the slowest single call in the app by design: `content_draft` asks
  // for up to 3,000 completion tokens (`content_ai.ARTICLE_MAX_OUTPUT_TOKENS`)
  // against six style anchors of 2,500 characters each, where a mail draft asks
  // for a few hundred. The server's own cap for this task is **90 s**, measured
  // through `ai_provider.resolve` on the box, so `AI_TIMEOUT_MS` (100 s) keeps
  // the ordering this file is built on: the backend gives up first and the user
  // gets its real sentence instead of a blank stop.
  { pattern: /^\/content\/items\/\d+\/suggest$/, ms: AI_TIMEOUT_MS },
  // INTERVIEW-1: the interview article, written from a whole transcript.
  //
  // ⚠️ **Missing from INTERVIEW-1 until the first real run (2026-10-18), and the
  // warning at the top of this table predicted it word for word.** the operator’s
  // first article came back from the model and was stored — the quotes
  // appeared — while this side had already given up at 30 s, so the text never
  // reached the field and the next "Save draft" wrote the old field over the
  // new article. Same server cap as `/suggest` (`mail_ai_timeout_seconds`, 90 s).
  { pattern: /^\/content\/items\/\d+\/interview\/generate$/, ms: AI_TIMEOUT_MS },
  // Batch: the website publish (tenant B-WEB-1, was the WordPress push of BLOG-3)
  // makes one GitHub call per file of the post (a blob per picture, then tree,
  // commit, branch, pull request), at up to 60 s each server-side
  // (`company_website.TIMEOUT_SECONDS`). N network calls behind one button, the
  // folder-scan tier. Reasoned from the server's constants, not a stopwatch.
  { pattern: /^\/content\/items\/\d+\/website\/publish$/, ms: BATCH_TIMEOUT_MS },
  // AI: one model answer the length of the article (German version + excerpts).
  { pattern: /^\/content\/items\/\d+\/website\/translate$/, ms: AI_TIMEOUT_MS },
  // Batch: rclone wait plus one vision call per new file.
  { pattern: /^\/document-intake\/scan$/, ms: BATCH_TIMEOUT_MS },
  { pattern: /^\/document-intake\/folders\/\d+\/initial-scan$/, ms: BATCH_TIMEOUT_MS },
  // A file coming DOWN is the same wire as one going up. 20 MB, the most a mail
  // may carry, is over the default on anything below 6 Mbit/s, and a phone is
  // where an attachment gets opened (MOB-MAIL).
  { pattern: /^\/mail\/attachments\/\d+\/download$/, ms: UPLOAD_TIMEOUT_MS },
  // One guest mail sent by hand from the booking (GS-2). See MAIL_SEND_TIMEOUT_MS.
  { pattern: /^\/bookings\/\d+\/automation\/send\/[a-z_]+$/, ms: MAIL_SEND_TIMEOUT_MS },
];

/** The wait this request is entitled to. Exported so a test can assert the
 *  table rather than trusting that the regexes say what they look like.
 *
 *  The two rules COMPOSE by taking the longer one, they do not override each
 *  other. `/incoming-invoices/scan` is both: it uploads a file and then makes a
 *  vision call, so it needs the wire time AND the model time, and picking
 *  either rule alone would under-serve it. */
export function timeoutForRequest(url: string | undefined, isUpload: boolean): number {
  const hit = SLOW_ROUTES.find((r) => r.pattern.test(url ?? ""));
  const base = hit ? hit.ms : DEFAULT_TIMEOUT_MS;
  return isUpload ? Math.max(base, UPLOAD_TIMEOUT_MS) : base;
}

/** True when the request ran out of patience rather than getting an answer.
 *  axios reports this as ECONNABORTED by default and as ETIMEDOUT when
 *  `clarifyTimeoutError` is on; both are accepted so a future config change
 *  cannot silently turn a timeout back into an "unknown error". */
export function isTimeout(e: unknown): boolean {
  const code = (e as { code?: string } | null)?.code;
  return code === "ECONNABORTED" || code === "ETIMEDOUT";
}

/**
 * ⚠️ Says "we stopped waiting", NOT "nothing happened".
 *
 * A POST that timed out on this side may well have succeeded on the server: the
 * request was sent, and all we know is that no answer came back in time.
 * Telling someone their invoice was not created, when it was, is a worse
 * failure than the timeout — they create it twice. So the sentence stops at
 * what is actually known and hands the check back to the human.
 */
export const TIMEOUT_MESSAGE =
  "The server did not answer in time, so the request was stopped here. It may still have gone through, so check before trying again.";

/**
 * The toast function, reachable from module scope.
 *
 * `useToast` is a React context and an axios interceptor is not a component, so
 * the provider hands its emitter in here on mount. The timeout message is
 * announced CENTRALLY and exactly once, which is what makes it reliable: a
 * caller with an empty `catch` (there are several) would otherwise still show
 * nothing, and that is the exact failure being fixed.
 *
 * The other side of that rule: a caller must NOT toast a timeout itself, or the
 * user reads the same sentence twice. Callers that show their own error message
 * check `isTimeout` first.
 */
type ToastFn = (message: string, kind?: "success" | "error") => void;
let toastSink: ToastFn | null = null;
export function registerToastSink(fn: ToastFn | null): void {
  toastSink = fn;
}

/** Decide the deadline before the token goes on, so a slow route is slow even
 *  on the retry after a refresh.
 *
 *  Only fills in when the caller left it blank. axios treats 0/undefined as "no
 *  timeout", so a falsy value here means "nobody asked for anything specific" —
 *  the one thing this cannot express is a deliberate "wait for ever", which is
 *  the state we are leaving behind on purpose. */
api.interceptors.request.use((config) => {
  if (!config.timeout) {
    const isUpload =
      typeof FormData !== "undefined" && config.data instanceof FormData;
    config.timeout = timeoutForRequest(config.url, isUpload);
  }
  return config;
});

// Attach access token from localStorage on each request
api.interceptors.request.use((config) => {
  const token = localStorage.getItem("access_token");
  if (token) config.headers.Authorization = `Bearer ${token}`;
  return config;
});

/**
 * THE REFRESH IS SINGLE-FLIGHT, AND THAT IS THE WHOLE POINT (FB1).
 *
 * `/auth/refresh` ROTATES: it hands back a new refresh token and invalidates the
 * one it was given ("Refresh token reuse detected"). That is correct security
 * and it is also why the naive version logged people out mid-sentence.
 *
 * A contact detail page fires several queries at once — history, financial info,
 * relationships, staff records, tasks. Once the 15-minute access token lapses,
 * they all 401 within the same tick and each one independently posts the SAME
 * stored refresh token. Exactly one wins. Every other reply is a 401 on the
 * refresh itself, and the old catch-all treated that as "the session is over":
 * clear storage, hard-navigate to /login. The half-filled form went with it.
 *
 * So all callers share one in-flight promise. The losers never send a second
 * request; they wait for the winner and retry with its token.
 */
let refreshInFlight: Promise<string> | null = null;

function endSession(): never {
  localStorage.removeItem("access_token");
  localStorage.removeItem("refresh_token");
  // MEET-1: a hard navigation would kill a running MediaRecorder. While a
  // recording holds the session, the tokens go but the page stays; the
  // recorder keeps writing to IndexedDB and asks for a sign-in only when it
  // needs the server (the upload). The event lets it say so.
  if (sessionHeld()) {
    window.dispatchEvent(new CustomEvent("bf2:session-ended-while-held"));
    throw new Error("session ended");
  }
  window.location.href = "/login";
  throw new Error("session ended");
}

/** Resolves to a fresh access token, or ends the session. Safe to call concurrently. */
export function refreshAccessToken(): Promise<string> {
  if (refreshInFlight) return refreshInFlight;
  const stored = localStorage.getItem("refresh_token");
  if (!stored) return Promise.resolve(endSession());

  refreshInFlight = axios
    // Bare axios, not `api`: going through the instance would re-enter this
    // interceptor on a 401 and refresh the refresh.
    .post("/api/v1/auth/refresh", { refresh_token: stored })
    .then(({ data }) => {
      localStorage.setItem("access_token", data.access_token);
      localStorage.setItem("refresh_token", data.refresh_token);
      return data.access_token as string;
    })
    .catch(() => endSession())
    .finally(() => {
      refreshInFlight = null;
    });
  return refreshInFlight;
}

/** Seconds until the stored access token expires; 0 if there is none or it is unreadable. */
export function accessTokenSecondsLeft(): number {
  const token = localStorage.getItem("access_token");
  if (!token) return 0;
  try {
    // The payload is the middle segment of a JWT. Read-only and advisory — the
    // server is still the authority; this only decides WHEN to ask it.
    const payload = JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")));
    return Math.max(0, Math.floor(payload.exp - Date.now() / 1000));
  } catch {
    return 0;
  }
}

/**
 * Routes where a 401 means "those credentials are wrong", not "your session
 * lapsed" (found while verifying SEC-2FA in the browser).
 *
 * Without this the interceptor treats a mistyped code the way it treats an
 * expired access token: try to refresh, find no refresh token because nobody is
 * signed in yet, and `endSession()` — which hard-navigates to /login. The
 * observable effect was a full page reload that wiped the code field and threw
 * the person back to the password step, while the caller's `catch` never ran,
 * so the message explaining what went wrong was never shown.
 *
 * It predates 2FA (a wrong password did the same), but it was survivable when
 * the only thing you could mistype was the password you know by heart. A
 * six-digit code copied off a phone is mistyped often, and "the page reloads and
 * says nothing" is exactly how a second factor gets a reputation for being
 * broken.
 */
const CREDENTIAL_ROUTES = ["/auth/login", "/auth/login/totp"];

// On 401: attempt refresh, then retry once
api.interceptors.response.use(
  (r) => r,
  async (error) => {
    // A timeout comes back with no `error.response` at all, so it would fall
    // straight past the 401 branch and out to the caller as a nameless
    // rejection. Announce it here, once, and let it reject on: the caller still
    // gets its `finally` and its button still stops spinning.
    //
    // Explicitly BEFORE the 401 branch. Not because the order changes anything
    // today (a timeout has no status), but because a reader checking "what
    // happens on a timeout" should not have to prove that to themselves.
    if (isTimeout(error)) {
      if (!error.config?.quietTimeout) toastSink?.(TIMEOUT_MESSAGE, "error");
      return Promise.reject(error);
    }
    const original = error.config;
    const isCredentialCheck = CREDENTIAL_ROUTES.some(
      (route) => original?.url === route,
    );
    if (error.response?.status === 401 && !original._retry && !isCredentialCheck) {
      original._retry = true;
      try {
        const token = await refreshAccessToken();
        original.headers.Authorization = `Bearer ${token}`;
        return api(original);
      } catch {
        // MEET-1: while a recording holds the session there was no redirect,
        // so a promise that never settles would hang its caller for good.
        // Reject with the 401 instead; the caller sees "signed out".
        if (sessionHeld()) return Promise.reject(error);
        // endSession already navigated; swallow so no error toast races the redirect.
        return new Promise(() => {});
      }
    }
    return Promise.reject(error);
  }
);
