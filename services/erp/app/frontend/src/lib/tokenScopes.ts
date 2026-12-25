/** How an `api_tokens.scope` is described on screen.
 *
 *  ⚠️ **Extracted into its own file because the list drifted once, silently, on
 *  the day the third scope shipped.** SO-2 Teil C added `publish` to
 *  `backend/app/models/api_token.py` and to `TOKEN_WRITE_PATHS`, and the issuing
 *  form went on offering two options — so the one scope that writes a domain row
 *  could not be issued from the screen it is issued from. Worse, the list badge
 *  read `scope === "propose" ? "read + propose" : "read only"`, which paints a
 *  `publish` token as **"read only"**: the most reassuring label on the page,
 *  attached to the only credential that can change the catalogue.
 *
 *  Two mirrored lists can always drift. What must not drift is the FAILURE
 *  MODE, and that is what this file fixes: an unrecognised scope now renders as
 *  itself, in a warning tone, and never as "read only". Same rule the content
 *  catalogue's channel badge learned in SO-2 Teil A — an unknown state must not
 *  be able to claim the calmest colour on the screen.
 *
 *  The authority for what may actually be issued stays the backend:
 *  `create_api_token` refuses anything outside `TOKEN_SCOPES` with a 400.
 */
export type ScopeTone = "neutral" | "warning" | "danger";

export interface ScopeOption {
  value: string;
  label: string;
  hint: string;
}

/** The scopes the form offers, in ascending order of what they may do. */
export const SCOPES: ScopeOption[] = [
  {
    value: "read",
    label: "Read only",
    hint: "Reads whatever this person may read. Writes nothing at all.",
  },
  {
    value: "propose",
    label: "Read and propose",
    hint:
      "The same reads, plus filing a suggested CRM note for this person to accept " +
      "in the browser. It cannot accept its own suggestion and cannot write " +
      "anywhere else. Limited to 5 suggestions a day.",
  },
  {
    value: "publish",
    label: "Read and publish scheduled posts",
    hint:
      "The same reads, plus recording that a scheduled post reached a channel " +
      "or failed on it. This is the one scope that changes the content " +
      "catalogue, and the Telegram bot needs it to send anything planned here. " +
      "It cannot create, edit or delete entries, cannot touch a post that has " +
      "already gone out, and cannot write anywhere else in the ERP.",
  },
  {
    value: "whatsapp",
    label: "Deliver WhatsApp notifications only",
    hint:
      "For the forwarding app on a company phone. It can hand over WhatsApp Business " +
      "notifications and nothing else: unlike every other scope it cannot read anything, " +
      "not even the person it is issued for. If the phone is lost, revoke it here.",
  },
];

/** The badge for a scope: its short label and the tone it deserves.
 *
 *  ⚠️ `publish` is `warning`, not `neutral`, and the reason is not decoration:
 *  it is the only scope whose token writes a row the catalogue then presents as
 *  fact. Somebody scanning this list for "what can act on our data" has to see
 *  it without reading.
 */
export function scopeBadge(scope: string): { label: string; tone: ScopeTone } {
  switch (scope) {
    case "read":
      return { label: "read only", tone: "neutral" };
    case "propose":
      return { label: "read + propose", tone: "warning" };
    case "publish":
      return { label: "read + publish", tone: "warning" };
    case "whatsapp":
      // Not neutral: it writes rows (forwarded messages). Not danger either:
      // it is the one scope that reads nothing at all.
      return { label: "deliver WhatsApp only", tone: "warning" };
    case "bot":
      // BOT-1a. Not offered in the form above: only pairing in Settings ->
      // Profile -> Messenger creates one. Read-only like `read`; revoking it
      // here unlinks that messenger account.
      return { label: "messenger, read only", tone: "neutral" };
    default:
      // A scope this build has never heard of. It gets its own name and a
      // warning, because the alternative — falling through to "read only" — is
      // a screen that vouches for a credential it cannot describe.
      return { label: scope || "unknown scope", tone: "danger" };
  }
}
