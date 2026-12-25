import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { AgentSuggestion } from "@/lib/types";
import Markdown from "@/components/Markdown";
import { useToast } from "@/components/Toast";
import { useInstanceBranding } from "@/lib/useInstanceBranding";
import { Button } from "@/components/ui";
import { appLocale } from "@/lib/regional";

/**
 * Suggestions the bot filed for this contact, waiting to be accepted (Session 27).
 *
 * This is where the write actually happens, and that is the whole design: the
 * bot may ASK over the bridge, but the CRM note is created by a browser session
 * clicking Accept. The ERP therefore knows a person agreed from its own
 * credential rather than being told so by the caller that wants the write.
 *
 * Renders nothing at all when the queue for this contact is empty — a permanent
 * empty panel on every contact page would be a card that says "no" all day. The
 * bell is what announces one, this is where it is answered.
 */
export default function SuggestionInbox({
  targetType,
  targetId,
  onAccepted,
}: {
  targetType: "person" | "company";
  targetId: number;
  onAccepted: () => void;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const { assistantName } = useInstanceBranding();
  const [busyId, setBusyId] = useState<number | null>(null);

  const queryKey = ["suggestions", targetType, targetId];
  const { data } = useQuery<AgentSuggestion[]>({
    queryKey,
    queryFn: () =>
      api
        .get("/suggestions", { params: { target_type: targetType, target_id: targetId } })
        .then((r) => r.data),
  });

  const pending = data ?? [];
  if (pending.length === 0) return null;

  async function resolve(id: number, action: "accept" | "dismiss") {
    setBusyId(id);
    try {
      await api.post(`/suggestions/${id}/${action}`);
      qc.invalidateQueries({ queryKey });
      // The bell carries this row too, and accepting writes a note into the
      // history right next to this panel.
      qc.invalidateQueries({ queryKey: ["notifications"] });
      onAccepted();
      toast(action === "accept" ? "Note added." : "Suggestion dismissed.");
    } catch (e: unknown) {
      // 409 is the honest case rather than a failure: somebody (or a second
      // click) already resolved it. Say so instead of "something went wrong".
      const status = (e as { response?: { status?: number } })?.response?.status;
      if (status === 409) {
        toast("This suggestion was already resolved.", "error");
        qc.invalidateQueries({ queryKey });
      } else {
        toast("Could not resolve the suggestion.", "error");
      }
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="space-y-2">
      {pending.map((s) => (
        <div
          key={s.id}
          className="rounded-lg border border-accent-500 bg-card-raised px-3 py-2 text-sm"
        >
          <div className="flex flex-wrap items-center gap-2 text-xs text-gray-400">
            <span className="text-gray-700 font-medium">{assistantName} suggests a note</span>
            <span aria-hidden>·</span>
            <span>{s.origin === "bridge" ? "via Telegram" : "typed here"}</span>
            <span aria-hidden>·</span>
            <span>{new Date(s.created_at).toLocaleDateString(appLocale())}</span>
          </div>
          <div className="mt-1 text-gray-700">
            <Markdown>{s.content}</Markdown>
          </div>
          <div className="mt-2 flex items-center justify-end gap-2">
            <Button
              size="sm"
              variant="ghost"
              disabled={busyId === s.id}
              onClick={() => resolve(s.id, "dismiss")}
            >
              Dismiss
            </Button>
            <Button
              size="sm"
              variant="primary"
              disabled={busyId === s.id}
              onClick={() => resolve(s.id, "accept")}
            >
              {busyId === s.id ? "Saving…" : "Add as note"}
            </Button>
          </div>
        </div>
      ))}
    </div>
  );
}
