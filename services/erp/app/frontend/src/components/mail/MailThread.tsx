import { useState } from "react";
import type { MailDetail } from "@/lib/types";
import { formatMailDate, formatMailDateTime, senderLabel, visibleAttachments } from "@/lib/mailFormat";
import Icon from "@/components/Icon";
import MailAttachments from "@/components/mail/MailAttachments";
import MailBody from "@/components/mail/MailBody";
import { cx } from "@/components/ui";

/** The other mails of the conversation, one line each, under the one that is open.
 *
 *  They used to replace it: a "Thread (4)" pill swapped the mail for a stack of
 *  cards in which the same mail stood again (2026-12-30). A line opens in place,
 *  so nothing that was being read goes away. */
export default function MailThread({ mails }: { mails: MailDetail[] }) {
  const [open, setOpen] = useState<number | null>(null);
  if (mails.length === 0) return null;
  return (
    <section aria-label="Also in this conversation" className="pt-2">
      <h3 className="pb-1 text-xs font-medium text-gray-500">
        {mails.length === 1 ? "1 more in this conversation" : `${mails.length} more in this conversation`}
      </h3>
      <ul className="divide-y divide-border border-y border-border max-md:-mx-4">
        {mails.map((mail) => {
          const expanded = open === mail.id;
          return (
            <li key={mail.id}>
              <button
                type="button"
                aria-expanded={expanded}
                onClick={() => setOpen(expanded ? null : mail.id)}
                className="flex min-h-[44px] w-full items-center gap-2 text-left text-sm hover:bg-card-raised max-md:px-4 md:rounded-lg md:px-2"
              >
                <span className={cx("max-w-[45%] flex-shrink-0 truncate", expanded ? "font-medium text-gray-900" : "text-gray-800")}>
                  {mail.imap_folder === "Sent" ? `${senderLabel(mail)} (sent)` : senderLabel(mail)}
                </span>
                <span className="min-w-0 flex-1 truncate text-gray-500">{!expanded && mail.snippet}</span>
                <span className="flex-shrink-0 text-xs text-gray-500">
                  {expanded ? formatMailDateTime(mail.received_at) : formatMailDate(mail.received_at)}
                </span>
                <Icon name={expanded ? "up" : "down"} className="h-3.5 w-3.5 text-gray-400" />
              </button>
              {expanded && (
                <div className="space-y-3 pb-4 max-md:px-4 md:px-2">
                  <p className="text-xs text-gray-500 [overflow-wrap:anywhere]">
                    to {mail.to_addrs.join(", ") || "(none)"}
                    {mail.cc_addrs.length > 0 && <>, cc {mail.cc_addrs.join(", ")}</>}
                  </p>
                  <MailAttachments attachments={visibleAttachments(mail.attachments, mail.body_html)} />
                  <MailBody mail={mail} />
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
