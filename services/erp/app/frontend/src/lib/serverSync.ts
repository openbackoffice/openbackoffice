/** Which text fields the composer takes over from the server (BLOG-STREAMLINE
 *  run-through, 2026-11-19).
 *
 *  The composer seeds its fields ONCE per draft (see `seededFor` in
 *  ComposePage: re-seeding on every refetch threw away typing). But some
 *  actions change the stored entry behind the form: Translate writes the
 *  other language, "Add ideas" the notes. the operator pressed "Translate into
 *  English", the excerpts appeared, the English tab stayed empty, and the
 *  next "Save draft" would have written that empty field over the
 *  translation.
 *
 *  The rule, per field: if the server's value moved since we last saw it AND
 *  the form still holds what we last saw (nobody typed there), take the
 *  server's value. If somebody typed, the typing wins; it is saved next.
 */
export type Fields = Record<string, string>;

export function followServer<T extends Fields>(
  local: T,
  seen: T,
  server: T,
): { next: Partial<T>; seen: T } {
  const next: Partial<T> = {};
  const nowSeen = { ...seen };
  for (const key of Object.keys(server) as (keyof T)[]) {
    if (server[key] === seen[key]) continue;
    if (local[key] === seen[key]) next[key] = server[key];
    nowSeen[key] = server[key];
  }
  return { next, seen: nowSeen };
}
