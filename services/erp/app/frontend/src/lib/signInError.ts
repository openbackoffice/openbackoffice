import { isTimeout } from "@/lib/api";

/**
 * What the sign-in screen should say when a request fails.
 *
 * ⚠️ The bug this exists to prevent: both sign-in steps used to answer EVERY
 * failure with one sentence about the credentials. A dead server, a severed
 * connection, a lockout and a deactivated account all read as "you typed your
 * password wrong", which points the person at the one thing that is not broken.
 *
 * That is not hypothetical. On 2026-08-24 the box had been dead since its own
 * 04:30 reboot; the screen said "Invalid email or password" and the operator spent
 * the morning looking for a password he had never changed
 * (`docs/known-context.md`, HOST-24 → the 2026-08-24 incident).
 *
 * **Why passing the server's own text through is safe.** `/auth/login` answers
 * an unknown address and a wrong password IDENTICALLY, by construction: same
 * status, same body, and since SEC-A-04 the same wall-clock cost. So there is
 * nothing in `detail` that could separate the two, and this function cannot
 * leak what the endpoint refuses to say. What the server DOES distinguish, it
 * distinguishes on purpose and with a reason recorded next to it: the lockout
 * names the wait, and the deactivated account names its state because "why
 * can't I log in?" is the one support question a three-person team actually
 * gets.
 *
 * Returns `null` when this screen should stay silent. Today that is exactly one
 * case, and it is not an oversight: see the timeout branch.
 */
export function signInErrorMessage(err: unknown, fallback: string): string | null {
  // Announced centrally, exactly once, by the response interceptor in api.ts.
  // A sentence here would be the same sentence twice. That rule is written
  // down beside `registerToastSink`; this is the caller side of it.
  if (isTimeout(err)) return null;

  const response = (err as { response?: { status?: number; data?: unknown } } | null)
    ?.response;

  // No response at all: the request never reached anything that speaks HTTP.
  // Offline, DNS, a refused connection, a tunnel that is simply not there.
  if (!response) return NETWORK_MESSAGE;

  const status = response.status ?? 0;

  // 5xx is the server or the edge in front of it, never the credentials. This
  // is the branch that would have caught 2026-08-24: a Cloudflare tunnel whose
  // origin is down answers 530 with an HTML body, so there is no useful
  // `detail` to pass through and the status is the only thing that speaks.
  if (status >= 500) return SERVER_MESSAGE;

  // The server's own sentence, when it wrote one. A string check is the whole
  // guard: FastAPI validation errors arrive with `detail` as an ARRAY, and
  // rendering that would put "[object Object]" in front of the user.
  const detail = (response.data as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string" && detail.trim() !== "") return detail;

  return fallback;
}

/** Says "we never got to the server", which is a different fact from "the
 *  server said no" and points at a different thing to check. */
export const NETWORK_MESSAGE =
  "Cannot reach the server. Check your connection, then try again.";

/** ⚠️ Names the negative explicitly ("not about your password"), because the
 *  failure being fixed here is someone reading a server outage as their own
 *  mistake and changing a password that was always correct. */
export const SERVER_MESSAGE =
  "The server is not answering right now, so this is not about your password. Try again in a moment.";
