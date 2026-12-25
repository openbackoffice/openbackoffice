import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import type { BlockPreview, BlockResult } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { Button, Modal, cx } from "@/components/ui";

/** Block a sender who ignores the unsubscribe click (MAIL-BLOCK).
 *  Shows what each choice would silence BEFORE the click: a shop's receipts and
 *  its advertising often share everything but one part of the address. */
export default function BlockSenderDialog({
  mailId,
  onClose,
  onBlocked,
}: {
  mailId: number;
  onClose: () => void;
  onBlocked: () => void;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [picked, setPicked] = useState<"address" | "domain" | null>(null);

  const { data, isError } = useQuery<BlockPreview>({
    queryKey: ["mail-block-preview", mailId],
    queryFn: () =>
      api.get("/mail/blocked-senders/preview", { params: { mail_id: mailId } }).then((r) => r.data),
  });
  const kind = picked ?? data?.options.find((o) => !o.refusal)?.kind ?? null;
  const option = data?.options.find((o) => o.kind === kind);

  const block = useMutation({
    // One login per mailbox at the mail server, so this may take a while.
    mutationFn: () =>
      api.post<BlockResult>("/mail/blocked-senders", { mail_id: mailId, kind }, { timeout: 120_000 })
        .then((r) => r.data),
    onSuccess: (result) => {
      for (const key of ["mail-inbox", "mail-unread-badge", "mail-blocked-senders"]) {
        queryClient.invalidateQueries({ queryKey: [key] });
      }
      const failed = result.blocks.filter((b) => b.server_state !== "active");
      toast(
        failed.length === 0
          ? `Blocked, also on the mail server. ${result.hidden_count} moved to Trash.`
          : `Hidden here, but the mail server did not take the rule for ${failed.map((b) => b.mailbox).join(", ")}. See Blocked senders in your profile.`,
        failed.length === 0 ? undefined : "error",
      );
      onBlocked();
    },
    onError: (err) => {
      const detail = axios.isAxiosError(err) ? err.response?.data?.detail : null;
      toast(typeof detail === "string" ? detail : "Could not block this sender.", "error");
      queryClient.invalidateQueries({ queryKey: ["mail-blocked-senders"] });
    },
  });

  return (
    <Modal
      title="Block sender"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={() => block.mutate()} disabled={!option || block.isPending}>
            {block.isPending ? "Blocking…" : "Block"}
          </Button>
        </>
      }
    >
      {isError && <p className="text-sm text-red-600">Could not load this sender.</p>}
      {!data && !isError && <p className="text-sm text-gray-400">Loading…</p>}
      {data && (
        <div className="space-y-4">
          <fieldset className="space-y-2">
            <legend className="sr-only">What to block</legend>
            {data.options.map((o) => (
              <label
                key={o.kind}
                className={cx(
                  "flex items-start gap-3 rounded-lg border p-3",
                  kind === o.kind ? "border-accent-500 bg-card-raised" : "border-border",
                  o.refusal ? "cursor-not-allowed" : "cursor-pointer",
                )}
              >
                <input
                  type="radio"
                  name="block-kind"
                  className="mt-1"
                  checked={kind === o.kind}
                  disabled={!!o.refusal}
                  onChange={() => setPicked(o.kind)}
                />
                <span className="min-w-0">
                  <span className="block text-xs text-gray-500">
                    {o.kind === "address" ? "Only this address" : "Every address at this domain"}
                  </span>
                  <span className="block text-sm text-gray-900 break-all">{o.value || "Unknown"}</span>
                  <span className="block text-xs text-gray-500">
                    {o.refusal ?? `${o.mail_count} received so far`}
                  </span>
                </span>
              </label>
            ))}
          </fieldset>

          {option && (
            <div className="text-xs text-gray-500 space-y-2">
              {option.senders.length > 1 && (
                <p className="text-amber-700 break-words">
                  This also stops: {option.senders.join(", ")}
                </p>
              )}
              {option.subjects.length > 0 && (
                <div>
                  <p>Latest subjects from there:</p>
                  <ul className="list-disc pl-4 text-gray-700">
                    {option.subjects.map((s) => <li key={s} className="break-words">{s}</li>)}
                  </ul>
                </div>
              )}
              <p className="break-words">
                Applies to {data.mailboxes.join(", ")}. On a shared mailbox it applies to everyone.
              </p>
              <p>
                Mail already received moves to Trash. New mail goes to the spam folder on the mail
                server, so Outlook and phones stay clear too. You can undo this in your profile.
              </p>
            </div>
          )}
        </div>
      )}
    </Modal>
  );
}
