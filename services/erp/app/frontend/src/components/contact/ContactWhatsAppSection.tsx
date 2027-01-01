import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { WhatsAppMessage } from "@/lib/types";
import { formatDateTime } from "@/lib/datetime";
import { useAuth } from "@/contexts/AuthContext";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { Badge, Button, Card, CardBody, CardHeader, Modal, ScrollArea, Textarea, ROW_LEAD } from "@/components/ui";

// WA-FWD-1 (2026-10-25), the contact side of the WhatsApp forwarding: what the
// tenant B phone received from this person, next to their mail.
//
// the operator’s scope sync put the messages ONLY here — no inbox of their own. So the
// unassigned ones are reached from the card they belong on: "Link a message"
// lists what nobody is linked to yet. Telegram already told the operator about each
// one, including "not linked to a contact", so nothing is lost by waiting.
//
// Our answers (2026-10-25, the operator: "wenn man auch die antwort reinkopieren
// könnte"): pasted after answering in the WhatsApp Business app, shown nested
// under the message they answer. A record only; nothing here sends anything.
// The API hangs a reply on its message, so it follows every link and unlink.

const MATCH_LABEL: Record<string, string> = {
  phone: "matched by number",
  booking_phone: "matched by booking number",
  name: "matched by name",
};

interface Props {
  personId: number;
  personName: string;
}

function MessageText({ m }: { m: WhatsAppMessage }) {
  return (
    <p className="text-sm text-gray-900 whitespace-pre-wrap break-words">
      {m.body || <span className="text-gray-400">(no text)</span>}
      {m.had_images && <span className="text-gray-400 ml-1" title="The message had a picture, which is not stored"><Icon name="camera" inline /></span>}
    </p>
  );
}

function sender(m: WhatsAppMessage): string {
  // A number title IS the phone; a name title has no number at all.
  return m.sender_phone && m.sender_label.replace(/\D/g, "") !== m.sender_phone
    ? `${m.sender_label} · +${m.sender_phone}`
    : m.sender_label;
}

export default function ContactWhatsAppSection({ personId, personName }: Props) {
  const { can } = useAuth();
  const toast = useToast();
  const queryClient = useQueryClient();
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState<number | null>(null);
  /** The message whose "Add our reply" field is open, on the card or in the dialog. */
  const [replyFor, setReplyFor] = useState<number | null>(null);
  const [replyText, setReplyText] = useState("");
  const mayLink = can("contacts", "manage");

  const { data: messages = [], isLoading } = useQuery({
    queryKey: ["contact-whatsapp", personId],
    queryFn: async () =>
      (await api.get<WhatsAppMessage[]>("/whatsapp/messages", { params: { person_id: personId } })).data,
  });

  const unassigned = useQuery({
    queryKey: ["whatsapp-unassigned"],
    queryFn: async () =>
      (await api.get<WhatsAppMessage[]>("/whatsapp/messages", { params: { unassigned: true } })).data,
    enabled: picking,
  });

  function openReply(id: number | null) {
    setReplyFor(id);
    setReplyText("");
  }

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: ["contact-whatsapp"] });
    await queryClient.invalidateQueries({ queryKey: ["whatsapp-unassigned"] });
  };

  async function saveReply(id: number) {
    setBusy(id);
    try {
      await api.post(`/whatsapp/messages/${id}/replies`, { body: replyText });
      toast("Reply saved on the card. Nothing was sent.");
      openReply(null);
      await refresh();
    } catch {
      toast("Could not save the reply.", "error");
    } finally {
      setBusy(null);
    }
  }

  async function deleteReply(id: number) {
    setBusy(id);
    try {
      await api.delete(`/whatsapp/replies/${id}`);
      toast("Reply removed from the card.");
      await refresh();
    } catch {
      toast("Could not remove the reply.", "error");
    } finally {
      setBusy(null);
    }
  }

  async function change(id: number, link: boolean) {
    setBusy(id);
    try {
      if (link) {
        const reply = replyFor === id ? replyText.trim() : "";
        await api.put(`/whatsapp/messages/${id}/link`, { person_id: personId, reply: reply || null });
        toast(reply ? `Message and reply linked to ${personName}.` : `Message linked to ${personName}.`);
        if (replyFor === id) openReply(null);
      } else {
        await api.delete(`/whatsapp/messages/${id}/link`);
        toast("Message unlinked. It is unassigned again.");
      }
      await queryClient.invalidateQueries({ queryKey: ["contact-whatsapp"] });
      await queryClient.invalidateQueries({ queryKey: ["whatsapp-unassigned"] });
    } catch {
      toast(link ? "Could not link the message." : "Could not unlink the message.", "error");
    } finally {
      setBusy(null);
    }
  }

  // Nothing linked and nothing to link with: the card would only say "empty"
  // on every contact that never wrote. Hidden for viewers in that case; a
  // manager still sees it, because the link button is the way in.
  const incoming = messages.filter((m) => m.message_type !== "reply");
  const repliesOf = (id: number) => messages.filter((m) => m.reply_to_id === id);

  /** The field for our answer, the same on the card and in the dialog. */
  function replyEditor(id: number, onSave?: () => void) {
    return (
      <span className="block mt-1.5 space-y-1.5">
        <Textarea
          rows={3}
          maxLength={4000}
          placeholder="Paste the answer you sent in WhatsApp"
          value={replyText}
          onChange={(e) => setReplyText(e.target.value)}
          aria-label="Our reply"
        />
        <span className="flex gap-2 justify-end">
          <Button size="sm" variant="ghost" onClick={() => openReply(null)}>
            Cancel
          </Button>
          {onSave && (
            <Button size="sm" disabled={busy === id || !replyText.trim()} onClick={onSave}>
              Save reply
            </Button>
          )}
        </span>
      </span>
    );
  }

  if (!isLoading && incoming.length === 0 && !mayLink) return null;

  return (
    <Card>
      <CardHeader
        title="WhatsApp"
        actions={
          mayLink ? (
            <Button size="sm" variant="ghost" onClick={() => { openReply(null); setPicking(true); }}>
              Link a message
            </Button>
          ) : undefined
        }
      />
      <CardBody>
        {isLoading && <p className="text-xs text-gray-400">Loading…</p>}
        {!isLoading && incoming.length === 0 && (
          <p className="text-xs text-gray-400">
            No WhatsApp messages yet. Messages to the company's WhatsApp Business number link
            themselves when the number or the exact name matches this contact.
          </p>
        )}
        {incoming.length > 0 && (
          <ScrollArea max="lg">
            <ul className="space-y-1">
              {incoming.map((m) => (
                <li key={m.id} className="py-1.5 px-2 bg-card-raised rounded-lg">
                  {/* Wraps rather than truncates: the full number was the point
                      (scope sync), and this column is narrow. */}
                  <span className="flex items-start justify-between gap-2">
                    <span className="text-xs text-gray-500 min-w-0 break-words">{sender(m)}</span>
                    <span className="text-xs text-gray-400 flex-shrink-0 tabular-nums">
                      {formatDateTime(m.occurred_at)}
                    </span>
                  </span>
                  <MessageText m={m} />
                  {repliesOf(m.id).map((r) => (
                    <span key={r.id} className="block mt-1.5 ml-3 pl-2 border-l-2 border-accent">
                      <span className="flex items-start justify-between gap-2">
                        <span className="text-xs text-gray-500">Our reply · {r.linked_by_name ?? r.sender_label}</span>
                        <span className="text-xs text-gray-400 flex-shrink-0 tabular-nums">
                          {formatDateTime(r.occurred_at)}
                        </span>
                      </span>
                      <MessageText m={r} />
                      {mayLink && (
                        <span className="flex justify-end">
                          <Button
                            size="sm"
                            variant="danger-ghost"
                            disabled={busy === r.id}
                            onClick={() => deleteReply(r.id)}
                          >
                            Delete reply
                          </Button>
                        </span>
                      )}
                    </span>
                  ))}
                  {/* Wraps: this column is ~280px, and badge + two buttons do
                      not fit side by side (measured: Unlink 22px past the edge). */}
                  <span className="flex flex-wrap items-center justify-between gap-2 mt-1">
                    <Badge tone={m.match_type === "manual" ? "neutral" : "info"}>
                      {m.match_type === "manual"
                        ? `linked by ${m.linked_by_name ?? "hand"}`
                        : MATCH_LABEL[m.match_type ?? ""] ?? "linked"}
                    </Badge>
                    {mayLink && (
                      <span className="flex flex-wrap gap-1 ml-auto">
                        {replyFor !== m.id && (
                          <Button size="sm" variant="ghost" onClick={() => openReply(m.id)}>
                            Add our reply
                          </Button>
                        )}
                        <Button
                          size="sm"
                          variant="danger-ghost"
                          disabled={busy === m.id}
                          onClick={() => change(m.id, false)}
                        >
                          Unlink
                        </Button>
                      </span>
                    )}
                  </span>
                  {replyFor === m.id && !picking && replyEditor(m.id, () => saveReply(m.id))}
                </li>
              ))}
            </ul>
          </ScrollArea>
        )}
      </CardBody>

      {picking && (
        <Modal
          title={`Link a WhatsApp message to ${personName}`}
          onClose={() => { openReply(null); setPicking(false); }}
          footer={
            <Button variant="secondary" onClick={() => { openReply(null); setPicking(false); }}>
              Done
            </Button>
          }
        >
          {unassigned.isLoading && <p className="text-xs text-gray-400">Loading…</p>}
          {unassigned.data && unassigned.data.length === 0 && (
            <p className="text-sm text-gray-500">Every WhatsApp message is linked to a contact.</p>
          )}
          {unassigned.data && unassigned.data.length > 0 && (
            <ScrollArea max="lg">
              <ul className="space-y-1">
                {unassigned.data.map((m) => (
                  <li key={m.id} className="py-1.5 px-2 bg-card-raised rounded-lg">
                    <span className="flex flex-wrap items-start gap-x-3 gap-y-1">
                      <span className={ROW_LEAD}>
                        <span className="block text-xs text-gray-500 truncate">
                          {sender(m)} · {formatDateTime(m.occurred_at)}
                        </span>
                        <MessageText m={m} />
                      </span>
                      <span className="ml-auto flex gap-1">
                        {replyFor !== m.id && (
                          <Button size="sm" variant="ghost" onClick={() => openReply(m.id)}>
                            Add our reply
                          </Button>
                        )}
                        <Button size="sm" disabled={busy === m.id} onClick={() => change(m.id, true)}>
                          Link
                        </Button>
                      </span>
                    </span>
                    {/* In the dialog "Link" saves the reply with the link, so
                        the editor has no save button of its own. */}
                    {replyFor === m.id && replyEditor(m.id)}
                  </li>
                ))}
              </ul>
            </ScrollArea>
          )}
        </Modal>
      )}
    </Card>
  );
}
