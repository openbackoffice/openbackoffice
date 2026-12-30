import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { BalanceReminder, Booking, GuestAutomationPreview, RentalFollowup } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { SectionHeading } from "@/components/DetailPrimitives";
import { Badge, Button, Field, Input, Modal, Textarea } from "@/components/ui";
import { sanitizeMailHtml } from "@/components/mail/sanitize";
import { formatDate } from "@/lib/staffFormat";

/** RENT-FIN-3: the payment reminder, prepared by the ERP, sent by a person.
 *
 *  The ERP cannot make a NightsBridge card link, so it asks (task, mail, bell)
 *  when the link NightsBridge sent ran out unpaid, and a person makes a fresh
 *  one, pastes it here and sends. Bitcoin is off unless ticked (the operator, scope
 *  sync 2026-12-03). One reminder per stay; after it the steps are personal:
 *  contact the guest 4 days later, decide about releasing the unit 7 days
 *  before arrival. Those steps are listed with their tasks. */
const STEP_LABELS: Record<RentalFollowup["kind"], string> = {
  reminder: "Send the payment reminder",
  contact: "Contact the guest personally",
  release: "Release the unit?",
};

function errorText(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}

export default function BalanceReminderCard({ booking }: { booking: Booking }) {
  const qc = useQueryClient();
  const toast = useToast();
  const key = ["balance-reminder", booking.id];
  const { data } = useQuery<BalanceReminder>({
    queryKey: key,
    queryFn: () => api.get(`/bookings/${booking.id}/balance-reminder`).then((r) => r.data),
  });
  const [cardLink, setCardLink] = useState("");
  const [bitcoin, setBitcoin] = useState(false);
  const [preview, setPreview] = useState<GuestAutomationPreview | null>(null);
  const [busy, setBusy] = useState<"preview" | "send" | "mark" | null>(null);
  const [confirmResend, setConfirmResend] = useState(false);

  if (!data) return null;
  const sent = data.sent_at !== null;
  // Nothing to do and nothing happened: one quiet line, not a panel.
  if (!data.applies && !sent && data.followups.length === 0) {
    return (
      <div className="space-y-1">
        <SectionHeading title="Payment reminder" />
        <p className="text-xs text-gray-400">Not needed: {data.reason}.</p>
      </div>
    );
  }

  const linkOk = /^https:\/\/\S+$/.test(cardLink.trim());

  function refresh(next?: BalanceReminder) {
    if (next) qc.setQueryData(key, next);
    else qc.invalidateQueries({ queryKey: key });
    qc.invalidateQueries({ queryKey: ["booking-automation", String(booking.id)] });
  }

  async function openPreview() {
    setBusy("preview");
    try {
      const res = await api.post<GuestAutomationPreview>(
        `/bookings/${booking.id}/balance-reminder/preview`,
        { card_link: cardLink.trim(), include_bitcoin: bitcoin },
      );
      setPreview(res.data);
    } catch (err) {
      toast(errorText(err, "Could not load the preview."), "error");
    } finally {
      setBusy(null);
    }
  }

  async function send(again: boolean) {
    setBusy("send");
    try {
      const res = await api.post<BalanceReminder>(
        `/bookings/${booking.id}/balance-reminder/send`,
        { card_link: cardLink.trim(), include_bitcoin: bitcoin, confirm_resend: again },
      );
      refresh(res.data);
      setPreview(null);
      setConfirmResend(false);
      setCardLink("");
      toast("Payment reminder sent.");
    } catch (err) {
      toast(errorText(err, "Could not send the reminder."), "error");
      refresh();
    } finally {
      setBusy(null);
    }
  }

  async function markSent() {
    setBusy("mark");
    try {
      await api.post(`/bookings/${booking.id}/automation/mark-sent/balance_reminder`);
      refresh();
      setPreview(null);
      toast("Marked as sent.");
    } catch (err) {
      toast(errorText(err, "Could not mark it as sent."), "error");
    } finally {
      setBusy(null);
    }
  }

  async function copyChat() {
    if (!preview) return;
    try {
      await navigator.clipboard.writeText(preview.chat_text);
      toast("Text copied. Paste it into the chat, then mark it as sent.");
    } catch {
      toast("The browser blocked copying. Select the text in the preview instead.", "error");
    }
  }

  return (
    <div className="space-y-3">
      <SectionHeading title="Payment reminder" />

      <div className="text-sm text-gray-700 space-y-1">
        {data.open_amount && <p>Open: <span className="font-medium text-gray-900">{data.open_amount}</span></p>}
        {!data.applies && data.reason && <p className="text-xs text-gray-400">{data.reason}.</p>}
        {data.applies && (
          <p className="text-xs text-gray-500">
            {data.link_sent_on
              ? `NightsBridge sent a card link on ${formatDate(data.link_sent_on)}. `
              : "No NightsBridge card link on record. "}
            {!sent && data.reminder_day && !data.auto_followups_off &&
              `The ERP asks for the reminder on ${formatDate(data.reminder_day)}.`}
          </p>
        )}
        {sent && (
          <p className="flex items-center gap-2 flex-wrap">
            <Badge tone="success">
              <Icon name="check" inline /> {data.sent_channel === "manual" ? "marked as sent" : "sent"} {formatDate(data.sent_at)}
            </Badge>
            <span className="text-xs text-gray-400">One reminder per stay. After it, contact the guest personally.</span>
          </p>
        )}
        {data.last_error && !sent && (
          <p className="text-xs text-red-600">Last attempt failed: {data.last_error}</p>
        )}
      </div>

      {data.followups.length > 0 && (
        <ul className="divide-y divide-gray-100 border border-gray-200 rounded-lg">
          {data.followups.map((f) => (
            <li key={f.kind} className="flex items-center gap-x-3 gap-y-1 px-3 py-2 text-sm flex-wrap">
              <span className="grow basis-48 min-w-0 text-gray-800">
                {STEP_LABELS[f.kind]}
                <span className="text-xs text-gray-400 ml-2">{formatDate(f.due_on)}</span>
              </span>
              {f.closed_at ? (
                <Badge tone="neutral" className="shrink-0">{f.note ?? "done"}</Badge>
              ) : f.task_id ? (
                <Link to={`/board?task=${f.task_id}`} className="text-xs text-accent-500 hover:underline shrink-0">
                  Open task
                </Link>
              ) : (
                <Badge tone="warning" className="shrink-0">open</Badge>
              )}
            </li>
          ))}
        </ul>
      )}

      {data.applies && (
        <div className="space-y-2">
          <Field
            label="Fresh card payment link from NightsBridge"
            hint="Create it in NightsBridge for this booking, then paste it here."
          >
            <Input
              type="url"
              value={cardLink}
              placeholder="https://"
              onChange={(e) => setCardLink(e.target.value)}
            />
          </Field>
          <label className="flex items-center gap-2 text-sm text-gray-700 cursor-pointer select-none">
            <input type="checkbox" checked={bitcoin} onChange={(e) => setBitcoin(e.target.checked)} />
            Also offer a Bitcoin link
          </label>
          <div className="flex items-center justify-end gap-2 flex-wrap">
            <Button size="sm" variant="ghost" onClick={() => void openPreview()} disabled={busy !== null}>
              {busy === "preview" ? "Loading…" : "Preview"}
            </Button>
            {!data.guest_email_valid ? (
              <Button size="sm" variant="secondary" onClick={() => void markSent()} disabled={busy !== null || sent}>
                {busy === "mark" ? "Saving…" : "Mark as sent"}
              </Button>
            ) : sent && !confirmResend ? (
              <Button size="sm" variant="secondary" onClick={() => setConfirmResend(true)} disabled={!linkOk || busy !== null}>
                Send again
              </Button>
            ) : (
              <Button
                size="sm"
                variant="secondary"
                onClick={() => void send(confirmResend)}
                disabled={!linkOk || busy !== null}
              >
                {busy === "send" ? "Sending…" : confirmResend ? "Yes, send again" : "Send reminder"}
              </Button>
            )}
          </div>
          {!data.guest_email_valid && (
            <p className="text-xs text-gray-400">
              No guest email on this booking. Open the preview, copy the text into the chat, then mark it as sent.
            </p>
          )}
        </div>
      )}

      {preview && (
        <Modal title="Preview · Payment reminder" onClose={() => setPreview(null)} wide>
          <div className="space-y-3">
            <div>
              <p className="text-sm font-medium text-gray-900">{preview.subject}</p>
              <p className="text-xs text-gray-500">To: {preview.to_addr ?? "unknown"}</p>
            </div>
            {preview.warnings.length > 0 && (
              <ul className="text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2 space-y-1">
                {preview.warnings.map((w) => <li key={w}>{w}</li>)}
              </ul>
            )}
            {preview.sample_link && (
              <p className="text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
                The Bitcoin link in this preview is a placeholder. The real link is made when the
                reminder is sent.
              </p>
            )}
            <div className="text-sm text-gray-800 border-t border-border pt-3 [&_a]:text-accent-600 [&_a]:underline">
              <div dangerouslySetInnerHTML={{ __html: sanitizeMailHtml(preview.body_html) }} />
              <div dangerouslySetInnerHTML={{ __html: sanitizeMailHtml(preview.signature_html) }} />
            </div>
            {!data.guest_email_valid && (
              <>
                <details className="border-t border-border pt-3">
                  <summary className="text-xs text-gray-500 cursor-pointer">Text for a chat</summary>
                  <Textarea readOnly rows={8} value={preview.chat_text} className="mt-2" />
                </details>
                <div className="flex justify-end">
                  <Button size="sm" onClick={() => void copyChat()} disabled={preview.sample_link || !linkOk}>
                    Copy text
                  </Button>
                </div>
              </>
            )}
          </div>
        </Modal>
      )}
    </div>
  );
}
