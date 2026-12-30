import type { MailAccount } from "@/lib/types";
import Icon from "@/components/Icon";
import { NEUTRAL_BADGE_STYLE, TENANT_BADGE_STYLE, useTenants } from "@/components/TenantBadge";
import { shortCompanyName } from "@/lib/tenantFormat";
import { cx } from "@/components/ui";

// Which mailbox a mail belongs to (the operator’s hands-on, 2026-07-29: "wenn ich 'all
// mailboxes' angewählt habe, und beide mails anklicke, sehe ich gar keinen
// unterschied").
//
// The first attempt was a grey line of text under the snippet. It was there,
// and he still did not see it — which is the answer: in a list where every row
// already ends in grey text, one more grey line is not a distinction. So this
// carries the COMPANY colour, the same one the TenantBadge uses, and a personal
// mailbox overrides it with a neutral colour and a lock. Colour separates the
// companies; the lock separates shared from private.
//
// Literally the style TenantBadge exports, not an equivalent one: the company
// tint is a role, and two badges for the same company must not differ by a
// shade. Since NI-2 the colour comes from the company row (data-tenant +
// `tenant-*`), not from a map of two slugs.

function useMailbox(account: MailAccount | undefined) {
  const tenants = useTenants();
  const tenant = tenants.find((t) => t.name === account?.tenant_name);
  const personal = account?.scope === "personal";
  return {
    personal,
    slug: !personal && tenant?.accent_color ? tenant.name : undefined,
    title: !account
      ? undefined
      : personal
        ? `${account.address}: your personal mailbox, only you can see this mail`
        : `${account.address}: shared mailbox of ${account.tenant_display_name ?? "this company"}, everyone with access sees it`,
  };
}

/** The address in a box, for the head of an open mail. */
export default function MailboxBadge({ account }: { account: MailAccount | undefined }) {
  const { personal, slug, title } = useMailbox(account);
  if (!account) return null;
  return (
    <span
      data-tenant={slug}
      title={title}
      className={cx(
        "inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-xs font-medium",
        slug ? TENANT_BADGE_STYLE : NEUTRAL_BADGE_STYLE,
      )}
    >
      {personal && <Icon name="lock" className="h-3 w-3" />}
      {account.address}
    </span>
  );
}

/** What to call a mailbox in a list: the company, as long as that is enough to
 *  tell it from the others; else the part of the address before the @. */
export function mailboxName(account: MailAccount, all: MailAccount[]): string {
  const alone =
    account.scope === "company" &&
    all.filter((a) => a.scope === "company" && a.tenant_name === account.tenant_name).length === 1;
  return alone && account.tenant_display_name
    ? shortCompanyName(account.tenant_display_name)
    : account.address.split("@")[0];
}

/** One word in the company's colour, at the end of a row (2026-12-30). The boxed
 *  address had a line of its own in every row of the list. */
export function MailboxMark({ account, all }: { account: MailAccount; all: MailAccount[] }) {
  const { personal, slug, title } = useMailbox(account);
  return (
    <span
      data-tenant={slug}
      title={title}
      className={cx(
        "inline-flex max-w-28 flex-shrink-0 items-center gap-1 text-xs font-medium",
        slug ? "text-tenant-700" : "text-gray-600",
      )}
    >
      {personal && <Icon name="lock" className="h-3 w-3 flex-shrink-0" label="Personal" />}
      <span className="truncate">{mailboxName(account, all)}</span>
    </span>
  );
}
