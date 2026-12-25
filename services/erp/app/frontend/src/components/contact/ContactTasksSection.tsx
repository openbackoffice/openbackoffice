import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { useTenants } from "@/components/TenantBadge";
import TaskForm from "@/components/tasks/TaskForm";
import TaskCard from "@/components/tasks/TaskCard";
import { useTaskActions } from "@/components/tasks/useTaskActions";
import { emptyTaskForm, type ContactRef, type TaskFormState } from "@/lib/taskFormat";
import type { Task } from "@/lib/types";
import { Button, Card, CardBody, CardHeader, ScrollArea } from "@/components/ui";

// Tasks linked to this contact (Test-Protokoll 2026-07-14, Zeile 1/6): the
// contact detail page both shows its tasks and lets you create one pre-linked
// to it, without leaving the CRM.
export default function ContactTasksSection({
  apiBase,
  targetId,
  contactLabel,
}: {
  apiBase: "persons" | "companies";
  targetId: number;
  contactLabel: string;
}) {
  const { user } = useAuth();
  const tenants = useTenants();
  const contactType: "person" | "company" = apiBase === "persons" ? "person" : "company";
  const lockedContact: ContactRef = { id: targetId, type: contactType, label: contactLabel };

  const [creating, setCreating] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const { saving, create, save, toggleComplete, remove } = useTaskActions(setError);

  const { data: tasks = [], isLoading } = useQuery<Task[]>({
    // "tasks" prefix so useTaskActions' invalidation refreshes this list too.
    queryKey: ["tasks", "contact", apiBase, targetId],
    queryFn: () =>
      api
        .get("/tasks", { params: { contact_id: targetId, contact_type: contactType } })
        .then((r) => r.data),
  });

  const openTasks = tasks.filter((t) => !t.completed_at);
  const doneCount = tasks.length - openTasks.length;

  async function createTask(f: TaskFormState) {
    if (await create(f)) setCreating(false);
  }
  async function saveEdit(id: number, f: TaskFormState) {
    if (await save(id, f)) setEditingId(null);
  }

  return (
    <Card>
      <CardHeader
        title="Tasks"
        subtitle={
          openTasks.length > 0
            ? `${openTasks.length} open${doneCount > 0 ? `, ${doneCount} completed` : ""}`
            : doneCount > 0
              ? `${doneCount} completed`
              : undefined
        }
        actions={
          !creating && (
            <Button size="sm" onClick={() => setCreating(true)}>
              New task
            </Button>
          )
        }
      />
      <CardBody className="space-y-3">
        {error && (
          <p className="text-xs text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</p>
        )}

        {creating && (
          <TaskForm
            initial={emptyTaskForm(
              user?.default_tenant_id ?? tenants[0]?.id ?? null,
              lockedContact,
              user?.id ?? null,
            )}
            onSave={createTask}
            onCancel={() => setCreating(false)}
            saving={saving}
            lockedContact={lockedContact}
          />
        )}

        {isLoading ? (
          <p className="text-sm text-gray-400">Loading…</p>
        ) : openTasks.length === 0 && !creating ? (
          <p className="text-sm text-gray-400">
            {doneCount > 0 ? "No open tasks for this contact." : "No tasks linked to this contact yet."}
          </p>
        ) : (
          <ScrollArea max="lg" className="space-y-2 -mr-1 pr-1">
            {openTasks.map((t) => (
              <TaskCard
                key={t.id}
                task={t}
                editing={editingId === t.id}
                canEdit={t.owner_user_id === user?.id || user?.role === "admin"}
                onEdit={() => setEditingId(t.id)}
                onCancelEdit={() => setEditingId(null)}
                onSave={(f) => saveEdit(t.id, f)}
                onToggleComplete={() => toggleComplete(t)}
                onDelete={() => remove(t.id)}
                saving={saving}
                showContact={false}
                lockedContact={lockedContact}
              />
            ))}
          </ScrollArea>
        )}
      </CardBody>
    </Card>
  );
}
