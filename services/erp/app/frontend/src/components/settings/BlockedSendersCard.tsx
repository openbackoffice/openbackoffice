import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import type { BlockedSender } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import { Badge, Button, Card } from "@/components/ui";

/** Every block this user can see, one line per mailbox (MAIL-BLOCK). It sits in
 *  the profile because everybody with Mail may block, not only admins. */
export default function BlockedSendersCard() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const { can } = useAuth();
  const allowed = can("mail");

  const { data: blocks, isError } = useQuery<BlockedSender[]>({
    queryKey: ["mail-blocked-senders"],
    queryFn: () => api.get("/mail/blocked-senders").then((r) => r.data),
    enabled: allowed,
  });

  function failed(err: unknown) {
    const detail = axios.isAxiosError(err) ? err.response?.data?.detail : null;
    toast(typeof detail === "string" ? detail : "That did not work.", "error");
  }
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["mail-blocked-senders"] });

  const unblock = useMutation({
    mutationFn: (b: BlockedSender) => api.delete(`/mail/blocked-senders/${b.id}`, { timeout: 60_000 }),
    onSuccess: () => toast("Unblocked. Earlier mail stays in Trash."),
    onError: failed,
    onSettled: refresh,
  });
  const retry = useMutation({
    mutationFn: (b: BlockedSender) =>
      api.post<BlockedSender>(`/mail/blocked-senders/${b.id}/retry`, null, { timeout: 60_000 })
        .then((r) => r.data),
    onSuccess: (b) =>
      b.server_state === "active"
        ? toast("Now blocked on the mail server too.")
        : toast(b.server_error ?? "The mail server did not take the rule.", "error"),
    onError: failed,
    onSettled: refresh,
  });
  const busy = unblock.isPending || retry.isPending;

  if (!allowed) return null;
  return (
    <Card className="p-4 md:p-6">
      <h3 className="text-base font-medium text-gray-900">Blocked senders</h3>
      <p className="text-xs text-gray-500 mt-1">
        Their mail goes to Trash here and to the spam folder on the mail server. To add one, open a
        mail and choose Block sender.
      </p>
      {isError && <p className="text-sm text-red-600 mt-3">Could not load the list.</p>}
      {blocks?.length === 0 && <p className="text-sm text-gray-400 mt-3">Nobody is blocked.</p>}
      {!!blocks?.length && (
        <ul className="mt-3 divide-y divide-border">
          {blocks.map((b) => (
            <li key={b.id} className="py-2 flex flex-wrap items-center gap-2">
              <div className="min-w-0 flex-1 basis-48">
                <p className="text-sm text-gray-900 break-all">
                  {b.kind === "domain" ? `Everyone at ${b.value}` : b.value}
                </p>
                <p className="text-xs text-gray-500 break-all">in {b.mailbox}</p>
                {b.server_error && <p className="text-xs text-red-600">{b.server_error}</p>}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone={b.server_state === "active" ? "success" : "warning"}>
                  {b.server_state === "active" ? "Mail server too" : "Only in this app"}
                </Badge>
                {b.server_state !== "active" && (
                  <Button size="sm" onClick={() => retry.mutate(b)} disabled={busy}>Try again</Button>
                )}
                <Button size="sm" onClick={() => unblock.mutate(b)} disabled={busy}>Unblock</Button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
