/**
 * Something that keeps the session alive on its own, without anyone touching
 * the screen (MEET-1).
 *
 * The case it exists for: a meeting is being recorded. The phone lies on the
 * table, nobody types, and after 20 minutes the keep-alive would stop renewing
 * the token — and with auto-logout on, after 15/30/60 minutes the session would
 * END, which hard-navigates to /login and takes the running MediaRecorder with
 * it. the operator’s rule from the scope sync: during an active recording there is no
 * logout; the recording counts as activity.
 *
 * A hold is a counter, not a flag, so two holders cannot release each other's
 * hold. Module state rather than React context because the two readers are not
 * components: `useSessionKeepAlive`'s tick and `api.ts`'s `endSession`.
 */
const holders = new Map<number, string>();
let nextId = 1;

/** Take a hold. Returns the release function; calling it twice is harmless. */
export function holdSessionActive(reason: string): () => void {
  const id = nextId++;
  holders.set(id, reason);
  return () => {
    holders.delete(id);
  };
}

/** Is anything holding the session open right now? */
export function sessionHeld(): boolean {
  return holders.size > 0;
}

/** For the tests: forget every hold. */
export function resetSessionHolds(): void {
  holders.clear();
}
