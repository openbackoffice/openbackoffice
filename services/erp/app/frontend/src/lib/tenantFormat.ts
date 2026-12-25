/** How a company's name is written when the full legal one does not fit.
 *
 *  "tenant A (Pty) Ltd" is 22 characters, and the part that identifies the
 *  company is the first 11. 14-B found this in the finance card grid, where the
 *  registered name was longer than the recipient it qualified and truncated
 *  every one of them to "Katja S…"; `TenantBadge` grew a `short` prop and
 *  derived the name inline.
 *
 *  23-B made it the third caller — the finance company switcher rendered all
 *  three options at their legal length and measured 479px inside a 335px phone
 *  screen, which was the single largest overflow on that route. Two copies of a
 *  string rule drift; three is a function.
 *
 *  Always keep the full name in a `title`. The suffix is legally meaningful,
 *  it just is not what tells two companies apart on a screen. */
export function shortCompanyName(displayName: string): string {
  return displayName.split("(")[0].trim() || displayName;
}
