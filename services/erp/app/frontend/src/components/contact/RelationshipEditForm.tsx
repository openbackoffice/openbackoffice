import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import { formatDate } from "@/lib/datetime";
import { Button, Field, Input } from "@/components/ui";

// Shared edit form for a relationship's details (role, start/end date, note).
// Backend supported these fields since Session 1-C; the UI never exposed them
// (Test-Protokoll 2026-07-10, E8). Roles come from the backend suggestions
// endpoint instead of a duplicated frontend list (E3 — stays free text).

export function useSuggestedRoles(): string[] {
  const { data = [] } = useQuery<string[]>({
    queryKey: ["relationship-roles"],
    queryFn: () => api.get("/persons/relationship-roles").then((r) => r.data),
    staleTime: 60 * 60_000,
  });
  return data;
}

export interface RelationshipFormValues {
  role: string;
  start_date: string;
  end_date: string;
  notes: string;
}

export default function RelationshipEditForm({
  initial,
  onSave,
  onCancel,
  saveLabel = "Save",
}: {
  initial: RelationshipFormValues;
  onSave: (values: {
    role: string | null;
    start_date: string | null;
    end_date: string | null;
    notes: string | null;
  }) => Promise<void>;
  onCancel: () => void;
  saveLabel?: string;
}) {
  const roles = useSuggestedRoles();
  const [values, setValues] = useState<RelationshipFormValues>(initial);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  function set(field: keyof RelationshipFormValues, v: string) {
    setValues((prev) => ({ ...prev, [field]: v }));
  }

  async function save() {
    setSaving(true);
    setError(null);
    try {
      await onSave({
        role: values.role.trim() || null,
        start_date: values.start_date || null,
        end_date: values.end_date || null,
        notes: values.notes.trim() || null,
      });
    } catch (err) {
      setError(
        axios.isAxiosError(err) && err.response?.status === 409
          ? "This person already has this role at this company."
          : "Could not save the affiliation.",
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <Field label="Role" className="sm:col-span-3">
          <Input
            list="roles-list"
            placeholder="Optional, for example Director"
            value={values.role}
            onChange={(e) => set("role", e.target.value)}
          />
          <datalist id="roles-list">
            {roles.map((r) => (
              <option key={r} value={r} />
            ))}
          </datalist>
        </Field>
        <Field label="From">
          <Input type="date" value={values.start_date} onChange={(e) => set("start_date", e.target.value)} />
        </Field>
        <Field label="Until">
          <Input type="date" value={values.end_date} onChange={(e) => set("end_date", e.target.value)} />
        </Field>
        <Field label="Note">
          <Input
            type="text"
            placeholder="Optional"
            value={values.notes}
            onChange={(e) => set("notes", e.target.value)}
          />
        </Field>
      </div>
      {error && (
        <p className="text-xs text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</p>
      )}
      <div className="flex items-center justify-end gap-2">
        <Button variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
        <Button variant="primary" onClick={save} disabled={saving}>
          {saving ? "Saving…" : saveLabel}
        </Button>
      </div>
    </div>
  );
}

export function formatRelSpan(start: string | null, end: string | null): string | null {
  if (start && end) return `${formatDate(start)} to ${formatDate(end)}`;
  if (start) return `since ${formatDate(start)}`;
  if (end) return `until ${formatDate(end)}`;
  return null;
}
