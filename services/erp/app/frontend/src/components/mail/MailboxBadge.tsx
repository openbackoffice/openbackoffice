import type { MailAccount } from "@/lib/types";
import { cx } from "@/components/ui";
import { NEUTRAL_BADGE_STYLE, TENANT_BADGE_STYLE, useTenants } from "@/components/TenantBadge";

// Which mailbox a mail belongs to, as a badge (the operator’s hands-on, 2026-07-29:
// "wenn ich 'all mailboxes' angewählt habe, und beide mails anklicke, sehe ich
// gar keinen unterschied").
//
// The first attempt was a grey line of text under the snippet. It was there,
// and he still did not see it — which is the answer: in a list where every row
// already ends in grey text, one more grey line is not a distinction. So this
// carries the COMPANY colour, the same one the TenantBadge uses, and a personal
// mailbox overrides it with a neutral chip and a lock. Colour separates the
// companies; the lock separates shared from private.
//
// Literally the style TenantBadge exports, not an equivalent one: the company
// tint is a role, and two badges for the same company must not differ by a
// shade. Since NI-2 the colour comes from the company row (data-tenant +
// `tenant-*`), not from a map of two slugs.

export default function MailboxBadge({
  account,
  size = "sm",
}: {
  account: MailAccount | undefined;
  /** `xs` for a list row, `sm` for the reading pane header. */
  size?: "xs" | "sm";
}) {
  const tenants = useTenants();
  if (!account) return null;
  const personal = account.scope === "personal";
  const tenant = tenants.find((t) => t.name === account.tenant_name);
  const coloured = !personal && Boolean(tenant?.accent_color);
  const style = coloured ? TENANT_BADGE_STYLE : NEUTRAL_BADGE_STYLE;
  return (
    <span
      data-tenant={coloured ? tenant?.name : undefined}
      className={cx(
        "inline-flex items-center gap-1 rounded-full border font-medium whitespace-nowrap",
        size === "xs" ? "text-xs px-1.5 py-0.5" : "text-xs px-2 py-0.5",
        style,
      )}
      title={
        personal
          ? "Your personal mailbox, only you can see this mail"
          : `Shared mailbox of ${account.tenant_display_name ?? "this company"}, everyone with access sees it`
      }
    >
      <span aria-hidden>{personal ? "🔒" : "✉"}</span>
      {account.address}
    </span>
  );
}
