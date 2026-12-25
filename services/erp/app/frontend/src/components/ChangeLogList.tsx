import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/datetime";
import { Badge, EmptyState, Skeleton } from "@/components/ui";

/**
 * The change log, rendered the same way in both places it appears: as a card on
 * a personnel file (bank details, ID number, pay, contract terms) and as a list
 * in Settings (module and company grants). One component, because the two views
 * differ only in which endpoint they read and what "nothing yet" means.
 *
 * The one thing worth reading twice: an entry shows only the value BEFORE the
 * change, never the one after. That is not an omission — the value after is on
 * the record itself, and storing it a second time would double the amount of
 * bank and ID data this system keeps. Account-style numbers are shown as their
 * last four digits, which is enough to see that a salary was redirected
 * somewhere new without keeping a second copy of where.
 */

export interface ChangeLogEntry {
  id: number;
  occurred_at: string;
  actor_name: string;
  actor_user_id: number | null;
  entity_type: string;
  entity_id: number;
  employee_id: number | null;
  field: string;
  field_label: string;
  old_value: string | null;
  masked: boolean;
}

export interface ChangeLogPage {
  entries: ChangeLogEntry[];
  total: number;
}

const ENTITY_NOTE: Record<string, string> = {
  employment_contract: "contract",
};

function Row({ entry }: { entry: ChangeLogEntry }) {
  const note = ENTITY_NOTE[entry.entity_type];
  return (
    <li className="py-2.5 border-b border-border last:border-0">
      {/* flex-wrap plus a basis on the text block: at 320px the timestamp is
          shrink-0 and would otherwise squeeze the field name to zero width —
          the compressed-text failure class the audit gained in 23-B. */}
      <div className="flex items-baseline gap-2 flex-wrap">
        <span className="text-sm font-medium text-gray-900 break-words max-md:basis-full">
          {entry.field_label}
          {note && <span className="text-xs text-gray-500 font-normal"> ({note})</span>}
        </span>
        <span className="text-xs text-gray-500 ml-auto flex-shrink-0">
          {formatDateTime(entry.occurred_at)}
        </span>
      </div>
      <div className="flex items-baseline gap-2 flex-wrap mt-0.5">
        <span className="text-xs text-gray-500">
          was{" "}
          {entry.old_value === null ? (
            <em className="text-gray-400 not-italic">empty</em>
          ) : (
            <span className="font-mono text-gray-700">{entry.old_value}</span>
          )}
        </span>
        {entry.masked && (
          <Badge tone="neutral" title="Only the last digits are kept, on purpose">
            masked
          </Badge>
        )}
        <span className="text-xs text-gray-400">·</span>
        <span className="text-xs text-gray-500 break-words">
          changed by {entry.actor_name}
        </span>
      </div>
    </li>
  );
}

export default function ChangeLogList({
  url,
  queryKey,
  emptyTitle,
  emptyHint,
  enabled = true,
  limit = 50,
}: {
  /** Endpoint returning a ChangeLogPage. */
  url: string;
  queryKey: unknown[];
  emptyTitle: string;
  emptyHint: string;
  enabled?: boolean;
  limit?: number;
}) {
  const { data, isLoading, error } = useQuery<ChangeLogPage>({
    queryKey,
    queryFn: () => api.get(`${url}?limit=${limit}`).then((r) => r.data),
    enabled,
  });

  if (!enabled) return null;
  if (isLoading) {
    return (
      <div className="space-y-2">
        <Skeleton className="h-10" />
        <Skeleton className="h-10" />
      </div>
    );
  }
  if (error) {
    return (
      <p className="text-sm text-gray-500">
        The change log could not be loaded.
      </p>
    );
  }
  if (!data || data.entries.length === 0) {
    return <EmptyState compact title={emptyTitle} hint={emptyHint} />;
  }

  return (
    <>
      <ul className="divide-y-0">
        {data.entries.map((e) => (
          <Row key={e.id} entry={e} />
        ))}
      </ul>
      {data.total > data.entries.length && (
        // Never truncate silently (the 23-A rule). A reader who cannot tell a
        // full list from a capped one will read the last entry as the oldest.
        <p className="text-xs text-gray-500 pt-2">
          Showing the {data.entries.length} most recent of {data.total}.
        </p>
      )}
    </>
  );
}
