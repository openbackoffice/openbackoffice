/** Display helpers for a user, shared by the shell.
 *
 *  `initials` lived inside `Layout.tsx` until FB6, when the account menu moved
 *  into `HeaderUtilities` and needed the same avatar fallback. Importing it from
 *  Layout would have been a cycle (Layout renders HeaderUtilities), and a second
 *  copy is how two avatars start disagreeing about the same person.
 */
export function initials(name: string): string {
  const parts = name.trim().split(/\s+/);
  const chars =
    parts.length >= 2 ? [parts[0][0], parts[parts.length - 1][0]] : [parts[0]?.[0] ?? "?"];
  return chars.join("").toUpperCase();
}
