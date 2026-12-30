import { useState, FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { RecurrenceUnit, Task } from "@/lib/types";
import Icon from "@/components/Icon";
import { StaffShell } from "@/components/staff/StaffNav";
import TenantBadge from "@/components/TenantBadge";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/contexts/AuthContext";
import {
  Button, Card, CardBody, CardHeader, Field, Input, REVEAL_ON_HOVER, Select, TOUCH_TARGET, cx,
} from "@/components/ui";
import { formatDate } from "@/lib/staffFormat";

// Recurring staff reminders (2026-07-25, D50). the operator’s example: payroll,
// due on the 24th of each month, shown on the Friday before if the 24th is a
// weekend.
//
// These are ordinary tasks (`tasks.module = 'staff'`), not a second task
// system — which is what lets them appear in the dashboard calendar, the task
// feed and the absence calendar without any of those learning a new concept.
// The form here is deliberately narrower than the general task form: a
// reminder needs a name, a day, a rhythm and the weekend rule, and nothing on
// this screen should invite attaching a contact or a link.

const RECURRENCE_LABELS: Record<RecurrenceUnit, string> = {
  monthly: "Every month",
  quarterly: "Every quarter",
  yearly: "Every year",
  custom: "Every N days",
};

/** Reminders are created for the ACTIVE company, like everything else in Staff.
 *  Payroll is per company — each pays its own people — so one reminder per
 *  company is the correct shape, created by switching the company above. */
function NewReminderForm({ onCreated }: { onCreated: () => void }) {
  const toast = useToast();
  const [title, setTitle] = useState("");
  const [dueDate, setDueDate] = useState("");
  const [recurrence, setRecurrence] = useState<RecurrenceUnit>("monthly");
  const [interval, setInterval] = useState(1);
  const [shift, setShift] = useState(true);
  const [description, setDescription] = useState("");
  const [saving, setSaving] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setSaving(true);
    try {
      await api.post("/tasks", {
        title: title.trim(),
        description: description.trim() || null,
        // Midday, not midnight: a reminder due "on the 24th" that renders as
        // 00:00 reads as the night before in the calendar's time views.
        due_date: `${dueDate}T12:00:00`,
        recurrence,
        recurrence_interval: recurrence === "custom" ? Math.max(1, interval) : 1,
        shift_weekend_to_friday: shift,
        module: "staff",
        visibility: "company",
      });
      toast("Reminder created.");
      setTitle("");
      setDueDate("");
      setDescription("");
      onCreated();
    } catch {
      toast("Could not create the reminder.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card as="section">
      <CardHeader title="New reminder" />
      <CardBody>
        <form onSubmit={submit} className="space-y-3">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <Field label="Title" className="sm:col-span-2">
              <Input
                type="text"
                required
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="e.g. Payroll, pay salaries"
              />
            </Field>
            <Field label="First due on">
              <Input
                type="date"
                required
                value={dueDate}
                onChange={(e) => setDueDate(e.target.value)}
              />
            </Field>
            <Field label="Repeats">
              <div className="flex gap-2">
                <Select
                  fluid
                  className="flex-1"
                  value={recurrence}
                  onChange={(e) => setRecurrence(e.target.value as RecurrenceUnit)}
                >
                  {(Object.keys(RECURRENCE_LABELS) as RecurrenceUnit[]).map((r) => (
                    <option key={r} value={r}>{RECURRENCE_LABELS[r]}</option>
                  ))}
                </Select>
                {recurrence === "custom" && (
                  <Input
                    fluid
                    className="w-20"
                    type="number"
                    min={1}
                    value={interval}
                    onChange={(e) => setInterval(Number(e.target.value))}
                  />
                )}
              </div>
            </Field>
            <Field label="Note (optional)" className="sm:col-span-2">
              <Input
                type="text"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </Field>
          </div>
          <label className="flex items-start gap-2 text-xs text-gray-600 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={shift}
              onChange={(e) => setShift(e.target.checked)}
              className="mt-0.5"
            />
            <span>
              Show on the Friday before if the due date falls on a weekend
              <span className="block text-gray-400">
                For anything that needs a bank transfer, since the money cannot move on a Saturday. The due
                date itself does not change, only where the reminder appears.
              </span>
            </span>
          </label>
          <div className="flex justify-end">
            <Button type="submit" variant="primary" disabled={saving || !title.trim() || !dueDate}>
              {saving ? "Saving…" : "Create reminder"}
            </Button>
          </div>
        </form>
      </CardBody>
    </Card>
  );
}

export default function RemindersPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const { user } = useAuth();
  const [confirmDelete, setConfirmDelete] = useState<number | null>(null);

  const { data: reminders = [], isLoading, isError } = useQuery<Task[]>({
    queryKey: ["staff-reminders"],
    queryFn: () => api.get("/tasks", { params: { module: "staff" } }).then((r) => r.data),
  });

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["staff-reminders"] });
    qc.invalidateQueries({ queryKey: ["tasks"] });
    qc.invalidateQueries({ queryKey: ["calendar"] });
    qc.invalidateQueries({ queryKey: ["cockpit"] });
  }

  async function complete(t: Task) {
    try {
      await api.put(`/tasks/${t.id}`, { completed_at: new Date().toISOString() });
      // Completing is what spawns the next occurrence — say so, otherwise
      // ticking a monthly reminder looks like it deleted itself.
      toast(t.recurrence ? "Done. The next one is scheduled." : "Done.");
      invalidate();
    } catch {
      toast("Only the owner or an admin can complete this reminder.", "error");
    }
  }

  async function remove(id: number) {
    try {
      await api.delete(`/tasks/${id}`);
      toast("Reminder removed. It will not come back.");
      setConfirmDelete(null);
      invalidate();
    } catch {
      toast("Only the owner or an admin can delete this reminder.", "error");
    }
  }

  const mine = reminders.filter((t) => t.tenant_id === user?.default_tenant_id);
  const other = reminders.filter((t) => t.tenant_id !== user?.default_tenant_id);

  function ReminderRow({ t }: { t: Task }) {
    const due = t.effective_due_date ?? t.due_date;
    const moved = Boolean(t.due_date && t.effective_due_date && t.effective_due_date !== t.due_date);
    return (
      <div className="flex items-start justify-between gap-3 py-2.5 px-3 bg-card-raised border border-border rounded-lg group">
        <div className="min-w-0">
          <p className="text-sm font-medium text-gray-900">{t.title}</p>
          <p className="text-xs text-gray-500">
            {due ? formatDate(due.slice(0, 10)) : "No date"}
            {t.recurrence && <> · {RECURRENCE_LABELS[t.recurrence].toLowerCase()}</>}
            {t.recurrence === "custom" && <> ({t.recurrence_interval} days)</>}
            <> · </>
            <TenantBadge tenantId={t.tenant_id} short />
          </p>
          {moved && (
            <p className="text-xs text-violet-600">
              Moved off the weekend. Nominally due {formatDate(t.due_date!.slice(0, 10))}
            </p>
          )}
          {t.description && <p className="text-xs text-gray-400 mt-0.5">{t.description}</p>}
        </div>
        <div className="flex items-center gap-3 flex-shrink-0">
          <button onClick={() => complete(t)} className="text-xs text-accent-500 hover:underline">
            Done
          </button>
          {confirmDelete === t.id ? (
            <span className="text-xs">
              <span className="text-gray-500">Stop this reminder?</span>{" "}
              <button onClick={() => remove(t.id)} className="text-red-500 hover:underline">Yes</button>
              {" · "}
              <button onClick={() => setConfirmDelete(null)} className="text-gray-400 hover:underline">No</button>
            </span>
          ) : (
            <button
              onClick={() => setConfirmDelete(t.id)}
              aria-label={`Stop reminder ${t.title}`}
              className={cx("text-xs text-gray-400 hover:text-red-400", TOUCH_TARGET, REVEAL_ON_HOVER)}
            >
              <Icon name="close" inline />
            </button>
          )}
        </div>
      </div>
    );
  }

  return (
    <StaffShell>
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 items-start">
        <Card as="section">
          <CardHeader title="Open reminders" />
          <CardBody className="space-y-2">
            {isLoading ? (
              <p className="text-sm text-gray-400">Loading…</p>
            ) : isError ? (
              <p className="text-sm text-red-500">Could not load reminders.</p>
            ) : reminders.length === 0 ? (
              <p className="text-sm text-gray-400">
                No reminders yet. Payroll is the usual first one.
              </p>
            ) : (
              <>
                {mine.map((t) => <ReminderRow key={t.id} t={t} />)}
                {other.length > 0 && (
                  <>
                    <p className="text-xs text-gray-400 pt-2">
                      Other company. Reminders are shown across both, like tasks everywhere else.
                    </p>
                    {other.map((t) => <ReminderRow key={t.id} t={t} />)}
                  </>
                )}
              </>
            )}
          </CardBody>
        </Card>

        <NewReminderForm onCreated={invalidate} />
      </div>
    </StaffShell>
  );
}
