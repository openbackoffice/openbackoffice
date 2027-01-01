import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import { formatMailDateTime } from "@/lib/mailFormat";
import TenantBadge from "@/components/TenantBadge";
import { Badge, Button, Card, CardBody, CardHeader, EmptyState, PageState, ROW_LEAD, cx } from "@/components/ui";

interface TrashItem {
  id: number;
  table_name: string;
  label: string;
  original_id: number;
  tenant_id: number | null;
  deleted_by_user_id: number | null;
  deleted_by_name: string | null;
  deleted_at: string;
  restorable: boolean;
  preview: string | null;
}

const KIND_LABEL: Record<string, string> = { tasks: "Task" };

/**
 * Recently deleted, and the way back (FB10).
 *
 * The case that produced it, in the operator’s words: two board cards read "Pumba
 * renovations", their DESCRIPTIONS differed, the board shows no descriptions,
 * so he deleted one as a duplicate. It was not one.
 *
 * Which is why the description is the thing this list leads with. A trash that
 * only showed titles would have been no help at all in the situation that
 * created it — both entries would have read "Pumba renovations" here too.
 */
export default function TrashPage() {
  const toast = useToast();
  const qc = useQueryClient();
  const [confirmForget, setConfirmForget] = useState<number | null>(null);

  const { data: items = [], isLoading, isError } = useQuery<TrashItem[]>({
    queryKey: ["trash"],
    queryFn: () => api.get("/trash").then((r) => r.data),
  });

  const restore = useMutation({
    mutationFn: (id: number) =>
      api.post<{ restored_id: number; notes: string[] }>(`/trash/${id}/restore`).then((r) => r.data),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: ["trash"] });
      // Everything that shows tasks — the same set the task actions invalidate.
      for (const key of ["tasks", "board", "calendar", "cockpit", "projects"]) {
        qc.invalidateQueries({ queryKey: [key] });
      }
      toast(
        data.notes.length > 0 ? `Restored, but ${data.notes.join("; ")}.` : "Restored.",
      );
    },
    onError: () => toast("Could not restore that.", "error"),
  });

  const forget = useMutation({
    mutationFn: (id: number) => api.delete(`/trash/${id}`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["trash"] });
      setConfirmForget(null);
      toast("Removed for good.");
    },
    onError: () => toast("Could not remove that.", "error"),
  });

  if (isLoading) return <PageState title="Trash" state="loading" />;
  if (isError) return <PageState title="Trash" state="error" />;

  return (
    <Card>
      <CardHeader
        title="Recently deleted"
        subtitle="Deleted tasks stay here for 30 days, then go for good. You see what you deleted."
      />
      <CardBody className="space-y-3">
        {/* Said plainly rather than implied. A screen called "Trash" that holds
            one kind of row would otherwise read as a promise about all of them. */}
        <p className="text-sm text-gray-500">
          Tasks only, for now. Deleting an invoice, a contact or a document does
          not put it here — those have their own rules, and an invoice past
          draft cannot be deleted at all.
        </p>

        {items.length === 0 ? (
          <EmptyState title="Nothing deleted" hint="Anything you delete shows up here first." />
        ) : (
          <ul className="divide-y divide-border">
            {items.map((item) => (
              <li key={item.id} className="py-3 flex items-start gap-3 flex-wrap">
                <div className={cx(ROW_LEAD, "space-y-1")}>
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="text-sm font-medium text-gray-900">{item.label}</span>
                    <Badge>{KIND_LABEL[item.table_name] ?? item.table_name}</Badge>
                    {item.tenant_id !== null && <TenantBadge tenantId={item.tenant_id} short />}
                  </div>
                  {/* The field whose absence caused the mistake. */}
                  {item.preview && (
                    <p className="text-sm text-gray-600 whitespace-pre-wrap break-words">
                      {item.preview}
                    </p>
                  )}
                  <p className="text-xs text-gray-400">
                    Deleted {formatMailDateTime(item.deleted_at)}
                    {item.deleted_by_name && ` by ${item.deleted_by_name}`}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {item.restorable ? (
                    <Button
                      size="sm"
                      onClick={() => restore.mutate(item.id)}
                      disabled={restore.isPending}
                    >
                      Restore
                    </Button>
                  ) : (
                    <span className="text-xs text-gray-400">Cannot be restored automatically</span>
                  )}
                  {confirmForget === item.id ? (
                    <>
                      <Button
                        size="sm"
                        variant="danger-ghost"
                        onClick={() => forget.mutate(item.id)}
                        disabled={forget.isPending}
                      >
                        Yes, for good
                      </Button>
                      <Button size="sm" variant="ghost" onClick={() => setConfirmForget(null)}>
                        Keep
                      </Button>
                    </>
                  ) : (
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => setConfirmForget(item.id)}
                    >
                      Remove now
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </CardBody>
    </Card>
  );
}
