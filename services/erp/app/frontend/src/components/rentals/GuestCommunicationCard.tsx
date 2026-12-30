import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, isTimeout, TIMEOUT_MESSAGE } from "@/lib/api";
import { describeAfterSendTimeout } from "@/lib/guestSendTimeout";
import type {
  AutomationMode,
  Booking,
  GuestAutomationPreview,
  GuestAutomationStatus,
  GuestTouchpoint,
  GuestTouchpointStatus,
} from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { SectionHeading } from "@/components/DetailPrimitives";
import { Badge, Button, Modal, Textarea, TOUCH_TARGET } from "@/components/ui";
import { sanitizeMailHtml } from "@/components/mail/sanitize";
import { formatDate } from "@/lib/staffFormat";
import { AUTOMATION_MODE_LABELS, TOUCHPOINT_LABELS } from "@/lib/rentalsFormat";

/** Per-booking guest-email series (Session 9, D30–D33). NEVER on by default —
 *  the mode toggle is the deliberate opt-in the operator asked for ("individuell,
 *  als ganze Serie, oder gar nicht"). High-touch guests = leave it off. */
export default function GuestCommunicationCard({ booking }: { booking: Booking }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [saving, setSaving] = useState(false);
  const [preview, setPreview] = useState<GuestAutomationPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState<GuestTouchpoint | null>(null);
  const [sending, setSending] = useState<GuestTouchpoint | null>(null);
  // Which manual touchpoint is asking "really send this again?". A guest getting
  // the same booklet mail twice is a small embarrassment, and a two-step button
  // is the cheapest way to make it a decision rather than a mis-click.
  const [confirming, setConfirming] = useState<GuestTouchpoint | null>(null);
  const [copying, setCopying] = useState<GuestTouchpoint | null>(null);
  const [marking, setMarking] = useState<GuestTouchpoint | null>(null);
  // The preview opens on the chat text when it stands in for a blocked clipboard.
  const [chatOpen, setChatOpen] = useState(false);

  const { data: status } = useQuery<GuestAutomationStatus>({
    queryKey: ["booking-automation", String(booking.id)],
    queryFn: () => api.get(`/bookings/${booking.id}/automation`).then((r) => r.data),
  });

  async function patch(body: { mode: AutomationMode; touchpoints?: GuestTouchpoint[] }) {
    setSaving(true);
    try {
      const { data } = await api.patch<GuestAutomationStatus>(
        `/bookings/${booking.id}/automation`, body,
      );
      qc.setQueryData(["booking-automation", String(booking.id)], data);
      qc.invalidateQueries({ queryKey: ["booking", String(booking.id)] });
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not update the automation.", "error");
    } finally {
      setSaving(false);
    }
  }

  function setMode(mode: AutomationMode) {
    if (!status || mode === status.mode) return;
    if (mode === "custom") {
      // Manual touchpoints are excluded: the series is the scheduled set, and
      // the backend refuses a selection naming one rather than dropping it
      // silently.
      const preset = status.touchpoints_selected.length
        ? status.touchpoints_selected
        : status.touchpoints
            .filter((t) => t.applicable && !t.manual)
            .map((t) => t.touchpoint);
      patch({ mode, touchpoints: preset });
    } else {
      patch({ mode });
    }
  }

  function toggleTouchpoint(tp: GuestTouchpoint) {
    if (!status) return;
    const current = new Set(status.touchpoints_selected);
    if (current.has(tp)) {
      if (current.size === 1) {
        toast("At least one touchpoint stays selected; switch the series Off instead.", "error");
        return;
      }
      current.delete(tp);
    } else {
      current.add(tp);
    }
    patch({ mode: "custom", touchpoints: Array.from(current) as GuestTouchpoint[] });
  }

  async function openPreview(tp: GuestTouchpoint) {
    setPreviewLoading(tp);
    try {
      const { data } = await api.get<GuestAutomationPreview>(
        `/bookings/${booking.id}/automation/preview/${tp}`,
      );
      setChatOpen(false);
      setPreview(data);
    } catch {
      toast("No template configured for this touchpoint yet.", "error");
    } finally {
      setPreviewLoading(null);
    }
  }

  /** GUEST-COMM-2: Airbnb passes no guest email on, so the message goes into
   *  the Airbnb chat or WhatsApp by hand. The server renders exactly what the
   *  mail would say, as plain text with the links spelled out. A POST, not the
   *  preview: this text reaches the guest, so a Bitcoin link in it is made
   *  now (the preview only shows a sample, BTC-PHANTOM-1). */
  async function copyText(tp: GuestTouchpoint) {
    setCopying(tp);
    let data: GuestAutomationPreview;
    try {
      ({ data } = await api.post<GuestAutomationPreview>(
        `/bookings/${booking.id}/automation/chat-text/${tp}`,
      ));
    } catch {
      toast("No template configured for this message yet.", "error");
      setCopying(null);
      return;
    }
    try {
      await navigator.clipboard.writeText(data.chat_text);
      toast("Copied. Paste it into the guest's chat, then mark it as sent.");
    } catch {
      // The clipboard needs a secure page and focus; when the browser says no,
      // the text is still one selection away in the preview.
      setChatOpen(true);
      setPreview(data);
      toast("The browser blocked copying. Select the text in the preview instead.", "error");
    } finally {
      setCopying(null);
    }
  }

  async function setMarked(tp: GuestTouchpoint, marked: boolean) {
    setMarking(tp);
    try {
      const url = `/bookings/${booking.id}/automation/mark-sent/${tp}`;
      const { data } = marked
        ? await api.post<GuestAutomationStatus>(url)
        : await api.delete<GuestAutomationStatus>(url);
      qc.setQueryData(["booking-automation", String(booking.id)], data);
      toast(marked ? "Marked as sent." : "Mark removed.");
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not update the message.", "error");
    } finally {
      setMarking(null);
    }
  }

  async function sendManually(tp: GuestTouchpoint, confirmResend: boolean) {
    setSending(tp);
    const before = status?.touchpoints.find((t) => t.touchpoint === tp);
    try {
      const { data } = await api.post<GuestAutomationStatus>(
        `/bookings/${booking.id}/automation/send/${tp}`,
        { confirm_resend: confirmResend },
        { quietTimeout: true },
      );
      qc.setQueryData(["booking-automation", String(booking.id)], data);
      qc.invalidateQueries({ queryKey: ["mails"] });
      toast("Sent.");
      setConfirming(null);
    } catch (err) {
      if (isTimeout(err)) {
        // We stopped waiting; the server may well have sent (GS-2, Ali). Ask it
        // instead of guessing, and never resend on our own.
        setConfirming(null);
        try {
          const { data } = await api.get<GuestAutomationStatus>(`/bookings/${booking.id}/automation`);
          qc.setQueryData(["booking-automation", String(booking.id)], data);
          qc.invalidateQueries({ queryKey: ["mails"] });
          const r = describeAfterSendTimeout(before, data.touchpoints.find((t) => t.touchpoint === tp));
          toast(r.message, r.kind);
        } catch (reloadErr) {
          if (!isTimeout(reloadErr)) toast(TIMEOUT_MESSAGE, "error");
        }
        return;
      }
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not send the email.", "error");
    } finally {
      setSending(null);
    }
  }

  if (!status) return null;
  const { prerequisites: pre } = status;
  // GL-1b: a stored address that is not one counts as none here.
  const canEmail = pre.guest_email_valid;
  const activatable = canEmail && pre.guest_name && pre.status_ok;
  const isCustom = status.mode === "custom";
  const manual = status.touchpoints.filter((t) => t.manual);
  const scheduled = status.touchpoints.filter((t) => !t.manual);
  // Copy and mark are the way when there is no address (GUEST-COMM-2: Airbnb
  // passes none on), and an extra option when there is one.
  const chat = (t: GuestTouchpointStatus) => ({
    copyPrimary: !canEmail,
    copying: copying === t.touchpoint,
    marking: marking === t.touchpoint,
    onCopy: () => copyText(t.touchpoint),
    onMark: () => setMarked(t.touchpoint, true),
    onUnmark: () => setMarked(t.touchpoint, false),
  });

  return (
    <div className="space-y-3">
      <SectionHeading title="Guest communication" />

      {pre.status_ok && !canEmail && (
        <p className="text-xs text-gray-500 bg-gray-50 border border-gray-200 rounded-lg px-3 py-2">
          {pre.guest_email
            ? "The guest email on this booking is not an address, so nothing can be emailed. "
            : "No guest email on this booking (Airbnb passes none on). "}
          Copy each message into the guest's chat, then mark it as sent.
        </p>
      )}

      {/* The manual messages are independent of the series: they work on a
          booking whose automation is Off and need no guest NAME (the template
          falls back to a nameless greeting). */}
      {manual.length > 0 && pre.status_ok && (
        <ul className="divide-y divide-gray-100 border border-gray-200 rounded-lg">
          {manual.map((t) => (
            <ManualRow
              key={t.touchpoint}
              t={t}
              canEmail={canEmail}
              busy={sending === t.touchpoint}
              confirming={confirming === t.touchpoint}
              onAskConfirm={() => setConfirming(t.touchpoint)}
              onCancelConfirm={() => setConfirming(null)}
              onSend={(confirmResend) => sendManually(t.touchpoint, confirmResend)}
              onPreview={() => openPreview(t.touchpoint)}
              previewLoading={previewLoading === t.touchpoint}
              chat={chat(t)}
            />
          ))}
        </ul>
      )}

      {!pre.status_ok ? (
        <p className="text-xs text-gray-500 bg-gray-50 border border-gray-200 rounded-lg px-3 py-2">
          Guest messages are only available on confirmed or completed stays.
        </p>
      ) : !activatable ? (
        <>
          {/* No series without an address, but its texts are still the right
              words on the right day: listed with their dates to copy. */}
          <ul className="divide-y divide-gray-100 border border-gray-200 rounded-lg">
            {scheduled.map((t) => (
              <TouchpointRow
                key={t.touchpoint}
                t={t}
                mode="off"
                isCustom={false}
                saving={saving}
                onToggle={() => undefined}
                onPreview={() => openPreview(t.touchpoint)}
                previewLoading={previewLoading === t.touchpoint}
                chat={chat(t)}
              />
            ))}
          </ul>
          <p className="text-xs text-gray-400">
            {canEmail
              ? "Add the guest's name above to enable the automated email series."
              : "The automated series needs a guest email. Without one, copy each message on its day."}{" "}
            <Link to="/rentals/guest-templates" className="text-accent-500 hover:underline">
              Edit templates
            </Link>
          </p>
        </>
      ) : (
        <>
          <div className="flex items-center gap-3 flex-wrap">
            {/* Segmented look, hand-rolled: the Segmented primitive has no
                disabled state, and this switch must lock while a PATCH is in
                flight. Active carries the company accent (was a hardcoded
                tenant B orange before 14-C, against D54). */}
            <div className="inline-flex items-center gap-0.5 rounded-full bg-card-raised border border-border p-0.5 self-start">
              {(["off", "full_series", "custom"] as AutomationMode[]).map((m) => (
                <button
                  key={m}
                  onClick={() => setMode(m)}
                  disabled={saving}
                  className={`h-6 px-2.5 text-xs rounded-full font-medium whitespace-nowrap transition-colors disabled:opacity-50 inline-flex items-center justify-center ${TOUCH_TARGET} focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 ${
                    status.mode === m ? "bg-accent-50 text-accent-700" : "text-gray-500 hover:text-gray-900"
                  }`}
                >
                  {AUTOMATION_MODE_LABELS[m]}
                </button>
              ))}
            </div>
            <p className="text-xs text-gray-400">
              Off by default. Activate deliberately per booking; for high-touch guests, leave it off.
            </p>
          </div>

          {!pre.account_configured && status.mode !== "off" && (
            <p className="text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
              No mail account with SMTP is configured for this property's company; sends will
              fail (and retry) until the account is set up in the backend .env.
            </p>
          )}

          <ul className="divide-y divide-gray-100 border border-gray-200 rounded-lg">
            {scheduled.map((t) => (
              <TouchpointRow
                key={t.touchpoint}
                t={t}
                mode={status.mode}
                isCustom={isCustom}
                saving={saving}
                onToggle={() => toggleTouchpoint(t.touchpoint)}
                onPreview={() => openPreview(t.touchpoint)}
                previewLoading={previewLoading === t.touchpoint}
                chat={chat(t)}
              />
            ))}
          </ul>
          <p className="text-xs text-gray-400">
            A message marked as sent by hand is not emailed again. Mails send from 09:00 on their day, from the shared mailbox with the team signature.
            Touchpoints whose window already passed are skipped, never sent late.{" "}
            <Link to="/rentals/guest-templates" className="text-accent-500 hover:underline">
              Edit templates
            </Link>
          </p>
        </>
      )}

      {preview && (
        <Modal
          title={`Preview · ${TOUCHPOINT_LABELS[preview.touchpoint]}`}
          onClose={() => setPreview(null)}
          wide
        >
          <div className="space-y-3">
            <div>
              <p className="text-xs text-gray-400">
                {preview.template_source === "property" ? "Property template" : "Default template"}
              </p>
              <p className="text-sm font-medium text-gray-900 mt-0.5">{preview.subject}</p>
              <p className="text-xs text-gray-500">To: {preview.to_addr ?? "unknown"}</p>
            </div>
            {/* BTC-PHANTOM-1: a preview makes no Bitcoin link, so the link text
                below points at a placeholder. Said here, because the address
                itself hides behind the link text. */}
            {preview.sample_link && (
              <p className="text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
                The Bitcoin link in this preview is a placeholder. The real link is made when the
                message is sent, or copied with Copy text below.
              </p>
            )}
            {/* The mail carries inline spacing and link styles (GS-1); the
                sanitizer drops colours for the dark theme, so links get the
                accent here to stay visibly links. */}
            <div className="text-sm text-gray-800 border-t border-border pt-3 [&_a]:text-accent-600 [&_a]:underline">
              {/* Own templates, not foreign mail — sanitized anyway for consistency. */}
              <div dangerouslySetInnerHTML={{ __html: sanitizeMailHtml(preview.body_html) }} />
              <div dangerouslySetInnerHTML={{ __html: sanitizeMailHtml(preview.signature_html) }} />
            </div>
            {/* GUEST-COMM-2: the chat version, selectable by hand when the
                browser refuses the clipboard. */}
            <details className="border-t border-border pt-3" open={chatOpen}>
              <summary className="text-xs text-gray-500 cursor-pointer">Text for a chat</summary>
              <Textarea readOnly rows={8} value={preview.chat_text} className="mt-2" />
            </details>
            <div className="flex justify-end">
              <Button size="sm" onClick={() => copyText(preview.touchpoint)} disabled={copying !== null}>
                {copying ? "Copying…" : "Copy text"}
              </Button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}

/** Copy and mark, shared by every row (GUEST-COMM-2). Airbnb passes no guest
 *  email on, so the text goes into a chat by hand; marking it records that the
 *  guest has it, and the series then never emails it again. Without an address
  *  copying is THE way, so it is a button; with one, a quiet link. Neither is
 *  the accent fill: seven filled buttons in one card would each claim to be
 *  the screen's one primary action. */
interface ChatProps {
  copyPrimary: boolean;
  copying: boolean;
  marking: boolean;
  onCopy: () => void;
  onMark: () => void;
  onUnmark: () => void;
}

function ChatActions({ t, chat }: { t: GuestTouchpointStatus; chat: ChatProps }) {
  if (t.template_source === null) return null;
  const sent = t.state === "sent";
  return (
    <>
      {chat.copyPrimary ? (
        <Button size="sm" variant="secondary" onClick={chat.onCopy} disabled={chat.copying} className="shrink-0">
          {chat.copying ? "Copying…" : "Copy text"}
        </Button>
      ) : (
        <button
          onClick={chat.onCopy}
          disabled={chat.copying}
          className="text-xs text-accent-500 hover:underline shrink-0 disabled:opacity-40"
        >
          {chat.copying ? "…" : "copy text"}
        </button>
      )}
      {!sent && (
        <Button size="sm" variant="ghost" onClick={chat.onMark} disabled={chat.marking} className="shrink-0">
          {chat.marking ? "…" : "Mark as sent"}
        </Button>
      )}
      {sent && t.sent_via === "manual" && (
        <button
          onClick={chat.onUnmark}
          disabled={chat.marking}
          className="text-xs text-gray-500 hover:text-gray-900 shrink-0 disabled:opacity-40"
          title="Take the mark back; the message counts as not sent again"
        >
          {chat.marking ? "…" : "undo"}
        </button>
      )}
    </>
  );
}

/** "sent 14 Oct 2026" or "sent by hand 14 Oct 2026 (the operator)" — a manual mark
 *  has no Sent mail behind it, so who said so is the whole record. */
function sentLabel(t: GuestTouchpointStatus): string {
  const when = t.sent_at ? ` ${formatDate(t.sent_at)}` : "";
  if (t.sent_via === "manual") {
    return `sent by hand${when}${t.marked_by_name ? ` (${t.marked_by_name})` : ""}`;
  }
  return `sent${when}`;
}

/** A touchpoint the runner never sends (D127). No schedule, no checkbox — a
 *  button, and a record of whether it already went out. */
function ManualRow({
  t, canEmail, busy, confirming, onAskConfirm, onCancelConfirm, onSend, onPreview, previewLoading, chat,
}: {
  t: GuestTouchpointStatus;
  canEmail: boolean;
  busy: boolean;
  confirming: boolean;
  onAskConfirm: () => void;
  onCancelConfirm: () => void;
  onSend: (confirmResend: boolean) => void;
  onPreview: () => void;
  previewLoading: boolean;
  chat: ChatProps;
}) {
  const sent = t.state === "sent";
  const noTemplate = t.template_source === null;

  return (
    <li className="flex items-center gap-x-3 gap-y-2 px-3 py-2 text-sm flex-wrap">
      {/* basis-48: on a phone the label keeps 12rem and the actions wrap
          below it, instead of squeezing it to one word per line. */}
      <div className="grow basis-48 min-w-0">
        <span className="text-gray-800">{TOUCHPOINT_LABELS[t.touchpoint]}</span>
        {sent && <span className="text-xs text-gray-400 ml-2">{sentLabel(t)}</span>}
        {t.state === "failed" && t.error && (
          <p className="text-xs text-red-600 truncate" title={t.error}>{t.error}</p>
        )}
        <EmptyPlaceholderHint t={t} />
      </div>

      {noTemplate ? (
        <Link
          to="/rentals/guest-templates"
          className="text-xs text-amber-700 hover:underline shrink-0"
          title="Without a template there is nothing to send"
        >
          no template
        </Link>
      ) : (
        <>
          <button
            onClick={onPreview}
            disabled={previewLoading}
            className="text-xs text-accent-500 hover:underline shrink-0 disabled:opacity-40"
          >
            {previewLoading ? "…" : "preview"}
          </button>
          <ChatActions t={t} chat={chat} />
          {canEmail && (confirming ? (
            <span className="inline-flex items-center gap-2 shrink-0">
              <span className="text-xs text-gray-500">Send again?</span>
              <Button size="sm" variant="primary" onClick={() => onSend(true)} disabled={busy}>
                {busy ? "Sending…" : "Yes, send"}
              </Button>
              <button
                onClick={onCancelConfirm}
                disabled={busy}
                className="text-xs text-gray-500 hover:text-gray-900 disabled:opacity-50"
              >
                Cancel
              </button>
            </span>
          ) : (
            <Button
              size="sm"
              variant="secondary"
              onClick={() => (sent ? onAskConfirm() : onSend(false))}
              disabled={busy}
              className="shrink-0"
            >
              {busy ? "Sending…" : sent ? "Email again" : "Send email"}
            </Button>
          ))}
        </>
      )}

      {sent && <Badge tone="success" className="shrink-0"><Icon name="check" inline /> sent</Badge>}
      {t.state === "failed" && (
        <Badge tone="danger" className="shrink-0" title={t.error ?? undefined}>failed</Badge>
      )}
    </li>
  );
}

function TouchpointRow({ t, mode, isCustom, saving, onToggle, onPreview, previewLoading, chat }: {
  t: GuestTouchpointStatus;
  mode: AutomationMode;
  isCustom: boolean;
  saving: boolean;
  onToggle: () => void;
  onPreview: () => void;
  previewLoading: boolean;
  chat: ChatProps;
}) {
  const label = TOUCHPOINT_LABELS[t.touchpoint];

  return (
    <li className={"flex items-center gap-x-3 gap-y-2 px-3 py-2 text-sm flex-wrap"}>
      {/* RENT-FIN-3: the bed-question mail is not part of the series; its
          off switch is "Automatic follow-ups" on the booking. */}
      {isCustom && !t.automatic && (
        <input
          type="checkbox"
          checked={t.enabled}
          disabled={!t.applicable || saving || t.state === "sent"}
          onChange={onToggle}
          className="accent-accent-500"
        />
      )}
      {/* basis-48: on a phone the label keeps 12rem and the actions wrap
          below it, instead of squeezing it to one word per line. */}
      <div className="grow basis-48 min-w-0">
        <span className="text-gray-800">{label}</span>
        {!t.applicable ? (
          <span className="text-xs text-gray-400 ml-2">not for stays under 3 nights</span>
        ) : (
          t.due_date && <span className="text-xs text-gray-400 ml-2">{formatDate(t.due_date)}</span>
        )}
        {t.state === "failed" && t.error && (
          <p className="text-xs text-red-600 truncate" title={t.error}>{t.error}</p>
        )}
        <EmptyPlaceholderHint t={t} />
      </div>
      {t.applicable && t.template_source === null && (
        <Link
          to="/rentals/guest-templates"
          className="text-xs text-amber-700 hover:underline shrink-0"
          title="Without a template this touchpoint fails at send time"
        >
          no template
        </Link>
      )}
      {t.applicable && t.template_source !== null && (
        <>
          <button
            onClick={onPreview}
            disabled={previewLoading}
            className="text-xs text-accent-500 hover:underline shrink-0 disabled:opacity-40"
          >
            {previewLoading ? "…" : "preview"}
          </button>
          <ChatActions t={t} chat={chat} />
        </>
      )}
      <StateBadge t={t} mode={mode} />
    </li>
  );
}

/** A template can be perfectly valid and still incomplete for one booking: the
 *  booking-confirmation text says "our guest booklet has everything: " and then
 *  stops, because this property has no booklet link. Save-time validation cannot
 *  see that — only the booking can — so the warning lives here, where the mail is
 *  about to go out. Nothing is blocked: a missing guests count is cosmetic, and
 *  the person pressing Send is the one who can judge. */
function EmptyPlaceholderHint({ t }: { t: GuestTouchpointStatus }) {
  if (t.state === "sent" || t.empty_placeholders.length === 0) return null;
  return (
    <p className="text-xs text-amber-700">
      Renders empty: {t.empty_placeholders.map((p) => `{{${p}}}`).join(", ")}
    </p>
  );
}

function StateBadge({ t, mode }: { t: GuestTouchpointStatus; mode: AutomationMode }) {
  if (!t.applicable) return null;
  switch (t.state) {
    case "sent":
      return (
        <Badge tone="success" className="shrink-0">
          <Icon name="check" inline /> {sentLabel(t)}
        </Badge>
      );
    case "failed":
      return (
        <Badge tone="danger" className="shrink-0" title={t.error ?? undefined}>
          failed, retrying hourly
        </Badge>
      );
    case "skipped":
      return <Badge tone="neutral" className="shrink-0">skipped</Badge>;
    case "window_missed":
      return (
        <Badge
          tone="neutral"
          className="shrink-0"
          title="The send window passed before activation; this mail will not be sent late"
        >
          window missed
        </Badge>
      );
    case "due":
      return <Badge tone="warning" className="shrink-0">sending soon</Badge>;
    case "scheduled":
      return <Badge tone="info" className="shrink-0">scheduled</Badge>;
    default:
      return mode === "off"
        ? null
        : <Badge tone="neutral" className="shrink-0">off</Badge>;
  }
}
