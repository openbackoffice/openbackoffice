import { useState } from "react";
import type { MailAccount } from "@/lib/types";
import Icon, { type IconName } from "@/components/Icon";
import { MailboxMark, mailboxName } from "@/components/mail/MailboxBadge";
import { QuietSelect, SHEET_ROW, Segmented, Sheet, cx } from "@/components/ui";

const FOLDERS: { value: string; label: string; icon: IconName }[] = [
  { value: "INBOX", label: "Inbox", icon: "mail" },
  { value: "Sent", label: "Sent", icon: "send" },
  { value: "TRASH", label: "Trash", icon: "trash" },
];

interface Props {
  folder: string;
  onFolder: (folder: string) => void;
  /** null = every mailbox this user may read (D97 default). Never a remembered
   *  choice, so new mail in a second mailbox cannot sit unseen. */
  accountKey: string | null;
  onAccount: (key: string | null) => void;
  accounts: MailAccount[];
}

/** Which pile you are looking at. On a phone that IS the title of the screen, and
 *  a tap on it changes the pile: a row of framed folder tabs and a field with the
 *  mailbox used to stand between the title and the first mail. */
export function MailTitle({
  folder, onFolder, accountKey, onAccount, accounts, onSync, syncing,
}: Props & { onSync: () => void; syncing: boolean }) {
  const [open, setOpen] = useState(false);
  const account = accounts.find((a) => a.account_key === accountKey);
  const pick = (choose: () => void) => () => {
    setOpen(false);
    choose();
  };
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-haspopup="dialog"
        aria-expanded={open}
        className="flex h-11 max-w-full items-center gap-1.5"
      >
        <span className="flex-shrink-0">{FOLDERS.find((f) => f.value === folder)?.label ?? "Mail"}</span>
        {account && (
          <span className="truncate text-sm font-normal text-gray-500">{mailboxName(account, accounts)}</span>
        )}
        <Icon name="down" className="h-4 w-4 text-gray-500" />
      </button>
      {open && (
        <Sheet title="Mail" onClose={() => setOpen(false)} flush>
          <div className="font-normal">
            {FOLDERS.map((f) => (
              <Row key={f.value} icon={f.icon} active={f.value === folder} onClick={pick(() => onFolder(f.value))}>
                {f.label}
              </Row>
            ))}
            {accounts.length > 1 && (
              <div className="mt-2 border-t border-border pt-2">
                <Row active={accountKey === null} onClick={pick(() => onAccount(null))}>
                  All mailboxes
                </Row>
                {accounts.map((a) => (
                  <Row
                    key={a.account_key}
                    active={a.account_key === accountKey}
                    onClick={pick(() => onAccount(a.account_key))}
                    aside={<MailboxMark account={a} all={accounts} />}
                  >
                    {a.address}
                  </Row>
                ))}
              </div>
            )}
            <div className="mt-2 border-t border-border pt-2">
              <button type="button" className={SHEET_ROW} disabled={syncing} onClick={pick(onSync)}>
                <Icon name="refresh" className="h-5 w-5 text-gray-500" />
                <span>
                  {syncing ? "Checking for mail…" : "Check for new mail"}
                  <span className="block text-xs text-gray-500">Or pull the list down. It also checks every 5 minutes.</span>
                </span>
              </button>
            </div>
          </div>
        </Sheet>
      )}
    </>
  );
}

function Row({
  icon,
  active,
  onClick,
  aside,
  children,
}: {
  icon?: IconName;
  active: boolean;
  onClick: () => void;
  aside?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={cx(SHEET_ROW, active && "font-medium text-accent-700")}
    >
      {icon && <Icon name={icon} className={cx("h-5 w-5", !active && "text-gray-500")} />}
      <span className="min-w-0 truncate">{children}</span>
      <span className="ml-auto flex flex-shrink-0 items-center gap-2">
        {aside}
        {active && <Icon name="check" className="h-5 w-5" />}
      </span>
    </button>
  );
}

/** The folder, beside the title of the desktop's page. */
export function MailScope({ folder, onFolder }: Pick<Props, "folder" | "onFolder">) {
  return (
    <Segmented
      value={folder}
      options={FOLDERS.map(({ value, label }) => ({ value, label }))}
      onChange={onFolder}
      ariaLabel="Folder"
    />
  );
}

/** The mailbox, beside the search over the desktop's list: both say which mails
 *  the list holds. In the page's header it pushed everything there onto a second
 *  row on a laptop. Absent while only one mailbox exists: a picker with a single
 *  option is noise (D97). */
export function MailboxSelect({ accountKey, onAccount, accounts }: Pick<Props, "accountKey" | "onAccount" | "accounts">) {
  if (accounts.length < 2) return null;
  return (
    <QuietSelect
      ariaLabel="Mailbox"
      value={accountKey ?? ""}
      onChange={(key) => onAccount(key || null)}
      className="max-w-[45%] flex-shrink-0"
      options={[
        { value: "", label: "All mailboxes" },
        ...accounts.map((a) => ({
          value: a.account_key,
          label: a.scope === "personal" ? `${a.address} (personal)` : a.address,
        })),
      ]}
    />
  );
}
