import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { CommunicationLogEntry } from "@/lib/types";
import { Badge, Button, EmptyState, Eyebrow, Select, Textarea } from "@/components/ui";
import { useToast } from "@/components/Toast";
import { LOG_TYPES, LOG_TYPE_LABELS, formatDateTime } from "@/lib/staffFormat";
import { useSelectableUsers } from "@/lib/useSelectableUsers";

// Tone per log type on the shared Badge primitive. performance_review keeps its
// violet as a hand-rolled chip in LogTypeBadge — Badge has no violet tone, and
// folding it into "info" would make it indistinguishable from meeting.
const LOG_TYPE_TONE: Record<string, "neutral" | "warning" | "success" | "info" | "danger"> = {
  note: "neutral",
  warning: "warning",
  praise: "success",
  meeting: "info",
  incident: "danger",
  disciplinary: "danger",
  resignation: "neutral",
  promotion: "success",
};

function LogTypeBadge({ type }: { type: string }) {
  const label = LOG_TYPE_LABELS[type] ?? type;
  if (type === "performance_review") {
    return (
      <span className="inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-xs font-medium text-violet-800 bg-violet-50 border-violet-200">
        {label}
      </span>
    );
  }
  return <Badge tone={LOG_TYPE_TONE[type] ?? "neutral"}>{label}</Badge>;
}

export default function CommunicationTab({ employeeId }: { employeeId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const users = useSelectableUsers();
  const [logType, setLogType] = useState("note");
  const [body, setBody] = useState("");
  const [saving, setSaving] = useState(false);

  const logsKey = ["employee-communications", employeeId];
  const { data: logs = [], isLoading } = useQuery<CommunicationLogEntry[]>({
    queryKey: logsKey,
    queryFn: () => api.get(`/staff/employees/${employeeId}/communications`).then((r) => r.data),
  });

  async function addEntry() {
    if (!body.trim()) return;
    setSaving(true);
    try {
      await api.post(`/staff/employees/${employeeId}/communications`, { log_type: logType, body });
      qc.invalidateQueries({ queryKey: logsKey });
      setBody("");
      toast("Entry added.");
    } catch {
      toast("Could not add the entry.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-4">
      {/* New entry form on top */}
      <div className="border border-gray-200 rounded-lg p-4 space-y-2 bg-gray-50">
        <div className="flex items-center gap-3">
          <Eyebrow>New entry</Eyebrow>
          <Select dense value={logType} onChange={(e) => setLogType(e.target.value)}>
            {LOG_TYPES.map((t) => <option key={t} value={t}>{LOG_TYPE_LABELS[t]}</option>)}
          </Select>
        </div>
        <Textarea
          value={body}
          onChange={(e) => setBody(e.target.value)}
          rows={3}
          placeholder="What happened? Entries are append-only; corrections are new entries, never edits."
        />
        <div className="flex justify-end">
          <Button variant="primary" onClick={addEntry} disabled={saving || !body.trim()}>
            {saving ? "Saving…" : "Add entry"}
          </Button>
        </div>
      </div>

      {/* Timeline */}
      {isLoading ? (
        <EmptyState title="Loading…" />
      ) : logs.length === 0 ? (
        <EmptyState title="No communication entries yet." />
      ) : (
        <ul className="space-y-3">
          {logs.map((l) => (
            <li key={l.id} className="border border-gray-200 rounded-lg bg-card px-4 py-3">
              <div className="flex items-center gap-2 flex-wrap">
                <LogTypeBadge type={l.log_type} />
                <span className="text-xs text-gray-400">
                  {users.find((u) => u.id === l.author_user_id)?.name ?? "Unknown"} · {formatDateTime(l.created_at)}
                </span>
              </div>
              <p className="text-sm text-gray-800 mt-1.5 whitespace-pre-wrap">{l.body}</p>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
