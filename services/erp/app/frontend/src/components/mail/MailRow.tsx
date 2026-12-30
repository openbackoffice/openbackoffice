import { memo } from "react";
import type { MailAccount, MailListItem } from "@/lib/types";
import { formatMailDate, rowLabel } from "@/lib/mailFormat";
import Icon, { type IconName } from "@/components/Icon";
import { MailboxMark } from "@/components/mail/MailboxBadge";
import { ROW, cx } from "@/components/ui";

export const isUnread = (mail: MailListItem) => mail.read_at === null && mail.imap_folder === "INBOX";

interface Props {
  mail: MailListItem;
  /** Which mailbox it belongs to. Left out while there is only one. */
  account?: MailAccount;
  accounts: MailAccount[];
  onOpen: (mail: MailListItem) => void;
  /** A finger or a mouse is on its way to this row. */
  onSoon: (id: number) => void;
}

/** The small print of a row: only what is true of THIS mail. A grey star on every
 *  line says nothing about any of them. */
function Marks({ mail }: { mail: MailListItem }) {
  return (
    <>
      {/* Shared-inbox semantics (D29): once ANY of the three users replies,
          everyone sees it here. */}
      {mail.replied_at && <Icon name="reply" label="Replied" className="h-3.5 w-3.5 text-emerald-600" />}
      {mail.attachment_count > 0 && <Icon name="paperclip" label="Has attachments" className="h-3.5 w-3.5" />}
      {mail.starred && <Icon name="star" filled label="Starred" className="h-3.5 w-3.5 text-amber-400" />}
    </>
  );
}

function UnreadDot({ className }: { className: string }) {
  return (
    <span className={cx("absolute h-2 w-2 rounded-full bg-accent-fill text-accent-fg", className)}>
      <span className="sr-only">Unread. </span>
    </span>
  );
}

/** Two lines from edge to edge: who and when, then what. 60px, against 82 for the
 *  card it replaces, which showed six mails on the operator’s phone where this shows
 *  nine. */
export const PhoneMailRow = memo(function PhoneMailRow({ mail, account, accounts, onOpen, onSoon }: Props) {
  const unread = isUnread(mail);
  return (
    <button
      type="button"
      data-mail={mail.id}
      onPointerDown={() => onSoon(mail.id)}
      onClick={() => onOpen(mail)}
      className={cx(ROW, "relative")}
    >
      {unread && <UnreadDot className="left-1 top-4" />}
      <span className="min-w-0 flex-1">
        <span className="flex items-baseline gap-2">
          <span
            className={cx(
              "min-w-0 flex-1 truncate text-base",
              unread ? "font-semibold text-gray-900" : "text-gray-800",
            )}
          >
            {rowLabel(mail)}
          </span>
          <span className="flex flex-shrink-0 items-center gap-1.5 text-xs text-gray-500">
            <Marks mail={mail} />
            <span className={cx("tabular-nums", unread && "text-accent-700")}>{formatMailDate(mail.received_at)}</span>
          </span>
        </span>
        <span className="flex items-center gap-3 text-sm">
          <span className="min-w-0 flex-1 truncate text-gray-500">
            <span className={unread ? "font-medium text-gray-900" : "text-gray-700"}>
              {mail.subject || "(no subject)"}
            </span>
            {mail.snippet && <> {mail.snippet}</>}
          </span>
          {account && <MailboxMark account={account} all={accounts} />}
        </span>
      </span>
    </button>
  );
});

/** The same mail in the column beside the open one: narrower, so subject and
 *  preview get a line each. What a finger does by swiping, the mouse finds as
 *  three icons where the time was. */
export const DesktopMailRow = memo(function DesktopMailRow({
  mail,
  account,
  accounts,
  onOpen,
  onSoon,
  selected,
  tools,
}: Props & {
  selected: boolean;
  tools: { label: string; icon: IconName; filled?: boolean; onClick: () => void }[];
}) {
  const unread = isUnread(mail);
  return (
    <div className="group relative" data-mail={mail.id}>
      <button
        type="button"
        aria-current={selected || undefined}
        onMouseEnter={() => onSoon(mail.id)}
        onClick={() => onOpen(mail)}
        className={cx(
          "relative block w-full py-2 pl-4 pr-3 text-left transition-colors",
          "focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent-500",
          selected ? "bg-accent-50" : "hover:bg-card-raised",
        )}
      >
        {unread && <UnreadDot className="left-1 top-4" />}
        <span className="flex items-baseline gap-2">
          <span
            className={cx(
              "min-w-0 flex-1 truncate text-sm",
              unread ? "font-semibold text-gray-900" : "text-gray-800",
            )}
          >
            {rowLabel(mail)}
          </span>
          <span className="flex flex-shrink-0 items-center gap-1.5 text-xs text-gray-500 [@media(hover:hover)]:group-hover:invisible">
            <Marks mail={mail} />
            <span className={cx("tabular-nums", unread && "text-accent-700")}>{formatMailDate(mail.received_at)}</span>
          </span>
        </span>
        <span className={cx("block truncate text-xs", unread ? "font-medium text-gray-900" : "text-gray-700")}>
          {mail.subject || "(no subject)"}
        </span>
        <span className="flex items-center gap-3">
          <span className="min-w-0 flex-1 truncate text-xs text-gray-500">{mail.snippet}</span>
          {account && <MailboxMark account={account} all={accounts} />}
        </span>
      </button>
      <span className="absolute right-1.5 top-1 hidden items-center rounded-lg bg-card-raised [@media(hover:hover)]:group-focus-within:flex [@media(hover:hover)]:group-hover:flex">
        {tools.map((tool) => (
          <button
            key={tool.label}
            type="button"
            title={tool.label}
            aria-label={tool.label}
            tabIndex={-1}
            onClick={tool.onClick}
            className="flex h-7 w-7 items-center justify-center rounded-md text-gray-500 hover:bg-gray-100 hover:text-gray-900"
          >
            <Icon name={tool.icon} filled={tool.filled} className={cx("h-4 w-4", tool.filled && "text-amber-400")} />
          </button>
        ))}
      </span>
    </div>
  );
});
