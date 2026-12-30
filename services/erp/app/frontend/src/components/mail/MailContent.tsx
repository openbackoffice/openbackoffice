import { useEffect, useRef, useState, type ReactNode } from "react";
import type { MailAccount, MailDetail } from "@/lib/types";
import { formatMailDate, formatMailDateTime, senderLabel, visibleAttachments } from "@/lib/mailFormat";
import { formatDayShort } from "@/lib/datetime";
import { holdKeyboard } from "@/lib/holdKeyboard";
import { useIsMobile } from "@/lib/useIsMobile";
import Icon, { type IconName } from "@/components/Icon";
import MailAttachments from "@/components/mail/MailAttachments";
import MailBody from "@/components/mail/MailBody";
import MailThread from "@/components/mail/MailThread";
import MailboxBadge from "@/components/mail/MailboxBadge";
import ContactLinks from "@/components/mail/ContactLinks";
import BlockSenderDialog from "@/components/mail/BlockSenderDialog";
import type { useMailActions } from "@/components/mail/useMailActions";
import { useOpenMail } from "@/components/mail/useOpenMail";
import { Button, ICON_BUTTON, OverflowMenu, Skeleton, cx } from "@/components/ui";

export type AnswerKind = "reply" | "reply-all" | "forward";

interface Props {
  mailId: number;
  accounts: MailAccount[];
  actions: ReturnType<typeof useMailActions>;
  onAnswer: (mail: MailDetail, kind: AnswerKind) => void;
  /** An answer whose first draft the AI writes, in one step. */
  onAnswerWithAi: (mail: MailDetail) => void;
  onTrash: (mail: MailDetail) => void;
  /** The mail is no longer here (blocked, restored), or somebody wants out. */
  onLeave: () => void;
  /** What a kept draft for this mail begins with. */
  draftText: string;
  /** The composer, once somebody answers. On a phone it takes the place of the
   *  answer row, so that the mail stays readable above it. */
  composer: ReactNode;
  /** An answer to this mail is being written. */
  answering: boolean;
}

const NOTHING_YET = (
  <div role="status" aria-label="Loading" className="space-y-3 pt-1">
    <Skeleton className="h-3 w-11/12" />
    <Skeleton className="h-3 w-4/5" />
    <Skeleton className="h-3 w-2/3" />
  </div>
);

/** One open mail.
 *
 *  What belongs on it, by weight (2026-12-30): the subject and the text are the
 *  screen. Answering is the one thing to do. Everything else is an icon, and what
 *  is rare is behind the dots. Before, thirteen controls of the same size stood
 *  between the subject and the first word, which on the operator’s phone began at 342 of
 *  664 pixels. */
export default function MailContent({
  mailId, accounts, actions, onAnswer, onAnswerWithAi, onTrash, onLeave, draftText, composer, answering,
}: Props) {
  const isMobile = useIsMobile();
  const { mail, head, failed, retry, others } = useOpenMail(mailId, actions);
  const [showDetails, setShowDetails] = useState(false);
  const [blocking, setBlocking] = useState(false);
  const scroll = useRef<HTMLDivElement | null>(null);

  // The component stays while the mails change, so the next one has to begin at
  // its own top.
  useEffect(() => {
    setShowDetails(false);
    setBlocking(false);
    scroll.current?.scrollTo({ top: 0 });
  }, [mailId]);

  // Which mailbox this mail belongs to — worth saying out loud once more than
  // one exists (Session 18): a reply always goes back out through THIS mailbox,
  // never through whichever one the composer last used.
  const account = accounts.length > 1 ? accounts.find((a) => a.account_key === head?.account_key) : undefined;
  const inInbox = head?.imap_folder === "INBOX";

  const blockDialog = blocking && mail && (
    <BlockSenderDialog
      mailId={mail.id}
      onClose={() => setBlocking(false)}
      onBlocked={() => {
        setBlocking(false);
        onLeave();
      }}
    />
  );
  const block = { label: "Block sender", onSelect: () => setBlocking(true) };
  const replied = mail?.replied_at && (
    <span
      className="inline-flex items-center gap-1 whitespace-nowrap text-emerald-700"
      title={`Answered ${formatMailDateTime(mail.replied_at)}. Everybody with this mailbox sees that.`}
    >
      <Icon name="reply" className="h-3.5 w-3.5" />
      Replied {formatDayShort(mail.replied_at)}
    </span>
  );
  // Everybody but us and the one who gets a plain reply anyway.
  const own = new Set(accounts.map((a) => a.address.toLowerCase()));
  const alsoTo = mail
    ? [...mail.to_addrs, ...mail.cc_addrs].filter((a) => a !== mail.from_addr && !own.has(a.toLowerCase()))
    : [];

  const text = failed ? (
    <div className="space-y-3 py-8 text-center text-sm text-gray-500">
      <p>This mail could not be loaded.</p>
      <Button onClick={retry}>Try again</Button>
    </div>
  ) : !mail ? (
    NOTHING_YET
  ) : (
    <>
      <MailAttachments attachments={visibleAttachments(mail.attachments, mail.body_html)} />
      <MailBody mail={mail} />
      <MailThread key={mail.id} mails={others} />
    </>
  );

  if (isMobile) {
    return (
      <div className="relative flex h-full min-h-0 flex-col">
        {blockDialog}
        <div data-chrome="toolbar" className="flex h-12 flex-shrink-0 items-center border-b border-border pr-1">
          <button type="button" onClick={onLeave} aria-label="Back to the list" className={ICON_BUTTON}>
            <Icon name="back" className="h-5 w-5" />
          </button>
          <span className="flex-1" />
          {mail && (
            <>
              {mail.soft_deleted ? (
                <BarIcon
                  label="Restore"
                  icon="undo"
                  onClick={() => {
                    void actions.restore(mail);
                    onLeave();
                  }}
                />
              ) : (
                <BarIcon label="Move to Trash" icon="trash" onClick={() => onTrash(mail)} />
              )}
              {inInbox && (
                <BarIcon
                  label="Mark unread"
                  icon="mail"
                  onClick={() => {
                    void actions.setRead(mail, false);
                    onLeave();
                  }}
                />
              )}
              <BarIcon
                label={mail.starred ? "Remove star" : "Star"}
                icon="star"
                filled={mail.starred}
                onClick={() => void actions.setStarred(mail, !mail.starred)}
              />
              {inInbox && <OverflowMenu quiet items={[block]} />}
            </>
          )}
        </div>

        <div ref={scroll} className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 pb-6 pt-3">
          {head && (
            <div>
              <h1 className="text-lg font-semibold leading-snug text-gray-900 [overflow-wrap:anywhere]">
                {head.subject || "(no subject)"}
              </h1>
              <button
                type="button"
                onClick={() => setShowDetails((v) => !v)}
                aria-expanded={showDetails}
                className="flex min-h-[44px] w-full items-center gap-2 text-left text-sm"
              >
                <span className="min-w-0 flex-1 truncate font-medium text-gray-800">{senderLabel(head)}</span>
                <span className="flex flex-shrink-0 items-center gap-1.5 text-xs text-gray-500">
                  {replied || formatMailDate(head.received_at)}
                  <Icon name={showDetails ? "up" : "down"} className="h-3.5 w-3.5" />
                </span>
              </button>
              {showDetails && mail && (
                <div className="space-y-1.5 pb-2 text-sm text-gray-500 [overflow-wrap:anywhere]">
                  <p>from {mail.from_addr}</p>
                  <p>to {mail.to_addrs.join(", ") || "(none)"}</p>
                  {mail.cc_addrs.length > 0 && <p>cc {mail.cc_addrs.join(", ")}</p>}
                  <p>{formatMailDateTime(mail.received_at)}</p>
                  <MailboxBadge account={account} />
                  <ContactLinks mail={mail} />
                </div>
              )}
            </div>
          )}
          {text}
        </div>

        {composer ||
          (mail && (
            <div
              data-chrome="toolbar"
              className="flex flex-shrink-0 items-center gap-0.5 border-t border-border py-1.5 pl-3 pr-1 pb-[max(0.375rem,var(--safe-b))]"
            >
              {/* Looks like the field it turns into. The keyboard is opened here,
                  inside the tap; the field itself exists a moment later. */}
              <button
                type="button"
                onClick={() => {
                  holdKeyboard();
                  onAnswer(mail, "reply");
                }}
                className="flex h-10 min-w-0 flex-1 items-center gap-2 rounded-full border border-border-strong bg-card-raised px-4 text-left text-sm text-gray-500"
              >
                <Icon name="reply" className="h-4 w-4 text-accent-700" />
                <span className="truncate">
                  {draftText ? (
                    <>
                      <span className="font-medium text-accent-700">Draft</span> {draftText}
                    </>
                  ) : (
                    `Reply to ${senderLabel(mail)}`
                  )}
                </span>
              </button>
              {alsoTo.length > 0 && (
                <BarIcon
                  label="Reply all"
                  icon="replyAll"
                  onClick={() => {
                    holdKeyboard();
                    onAnswer(mail, "reply-all");
                  }}
                />
              )}
              <BarIcon label="Forward" icon="forward" onClick={() => onAnswer(mail, "forward")} />
              <BarIcon label="Let AI write the reply" icon="sparkles" onClick={() => onAnswerWithAi(mail)} />
            </div>
          ))}
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      {blockDialog}
      <div className="border-b border-border pb-3">
        <div className="flex items-start gap-3">
          <h2 className="min-w-0 flex-1 pt-1 text-lg font-semibold leading-snug text-gray-900 [overflow-wrap:anywhere]">
            {head?.subject || (head ? "(no subject)" : "")}
          </h2>
          {mail && (
            <div className="flex flex-shrink-0 items-center">
              <BarIcon
                label={mail.starred ? "Remove star (s)" : "Star (s)"}
                icon="star"
                filled={mail.starred}
                onClick={() => void actions.setStarred(mail, !mail.starred)}
              />
              {inInbox && (
                <BarIcon
                  label={mail.read_at ? "Mark unread (u)" : "Mark read (u)"}
                  icon={mail.read_at ? "mail" : "mailOpen"}
                  onClick={() => void actions.setRead(mail, !mail.read_at)}
                />
              )}
              {mail.soft_deleted ? (
                <BarIcon
                  label="Restore"
                  icon="undo"
                  onClick={() => {
                    void actions.restore(mail);
                    onLeave();
                  }}
                />
              ) : (
                <BarIcon
                  label={
                    accounts.find((a) => a.account_key === mail.account_key)?.scope === "personal"
                      ? "Move to Trash (#)"
                      : "Move to Trash, for everyone on this mailbox (#)"
                  }
                  icon="trash"
                  onClick={() => onTrash(mail)}
                />
              )}
              {inInbox && <OverflowMenu quiet items={[block]} />}
            </div>
          )}
        </div>
        {head && (
          <div className="mt-1 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-gray-500">
            <span className="text-sm font-medium text-gray-800">{senderLabel(head)}</span>
            {head.from_name && <span>{head.from_addr}</span>}
            <span>{formatMailDateTime(head.received_at)}</span>
            {replied}
            {mail && (
              <span className="basis-full [overflow-wrap:anywhere]">
                to {mail.to_addrs.join(", ") || "(none)"}
                {mail.cc_addrs.length > 0 && <>, cc {mail.cc_addrs.join(", ")}</>}
              </span>
            )}
          </div>
        )}
        {/* Gone while somebody answers: the composer under the mail has taken over,
            and on a laptop the row cost the mail a third of what was left. */}
        {mail && !answering && (
          <div className="mt-2 flex flex-wrap items-start gap-2">
            <Button size="sm" icon="reply" title="Reply (r)" onClick={() => onAnswer(mail, "reply")}>
              {draftText ? "Continue draft" : "Reply"}
            </Button>
            {alsoTo.length > 0 && (
              <Button size="sm" icon="replyAll" title="Reply all (a)" onClick={() => onAnswer(mail, "reply-all")}>
                Reply all
              </Button>
            )}
            <Button size="sm" icon="forward" title="Forward (f)" onClick={() => onAnswer(mail, "forward")}>
              Forward
            </Button>
            <Button size="sm" variant="ghost" icon="sparkles" onClick={() => onAnswerWithAi(mail)}>
              AI reply
            </Button>
            {/* D95: the CRM links became editable in Session 18 — attach, detach,
                and create the sender as a contact. Until then they were read-only
                output of the auto-matcher, with no way to correct a wrong guess. */}
            <div className="ml-auto flex min-h-7 flex-wrap items-center gap-2">
              <MailboxBadge account={account} />
              <ContactLinks mail={mail} />
            </div>
          </div>
        )}
      </div>
      <div ref={scroll} className="min-h-0 flex-1 space-y-4 overflow-y-auto py-4 pr-1">
        {text}
      </div>
    </div>
  );
}

function BarIcon({
  label,
  icon,
  filled,
  onClick,
}: {
  label: string;
  icon: IconName;
  filled?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={label.replace(/ \(.\)$/, "")}
      title={label}
      className={cx(ICON_BUTTON, filled && "!text-amber-400")}
    >
      <Icon name={icon} filled={filled} className="h-5 w-5" />
    </button>
  );
}
