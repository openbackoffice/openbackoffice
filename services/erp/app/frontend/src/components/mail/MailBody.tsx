import type { MailDetail } from "@/lib/types";
import { isForward, splitQuotedText, textParts } from "@/lib/quotedText";
import MailHtml from "@/components/mail/MailHtml";

/** 14px beside a list on a desktop, 16px on a phone: there the mail IS the
 *  screen. */
const TEXT = "text-sm max-md:text-base text-gray-800";

function PlainText({ text }: { text: string }) {
  return (
    <div className={`${TEXT} whitespace-pre-wrap leading-relaxed [overflow-wrap:anywhere]`}>
      {textParts(text).map((part, i) =>
        part.href ? (
          <a
            key={i}
            href={part.href}
            target="_blank"
            rel="noopener noreferrer"
            className="text-accent-700 underline underline-offset-2"
          >
            {part.text}
          </a>
        ) : (
          part.text
        ),
      )}
    </div>
  );
}

/** What somebody wrote. The conversation under it is there, folded. */
export default function MailBody({ mail }: { mail: MailDetail }) {
  const forward = isForward(mail.subject);
  if (mail.body_html) {
    return <MailHtml html={mail.body_html} attachments={mail.attachments} fold={!forward} className={TEXT} />;
  }
  const text = mail.body_text ?? "";
  if (!text.trim()) return <p className="text-sm text-gray-500">This mail has no text.</p>;
  const { own, quoted } = forward ? { own: text, quoted: "" } : splitQuotedText(text);
  return (
    <div>
      <PlainText text={own} />
      {quoted && (
        <details className="group/quote mt-3">
          <summary className="inline-flex h-8 cursor-pointer list-none items-center rounded-full border border-border px-3 text-xs text-gray-500 hover:text-gray-900">
            <span className="group-open/quote:hidden">Show earlier mails</span>
            <span className="hidden group-open/quote:inline">Hide earlier mails</span>
          </summary>
          <div className="mt-2 border-l-2 border-border pl-3">
            <PlainText text={quoted} />
          </div>
        </details>
      )}
    </div>
  );
}
