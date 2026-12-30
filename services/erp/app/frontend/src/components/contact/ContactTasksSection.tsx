import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import TaskDialog from "@/components/tasks/TaskDialog";
import TaskRow from "@/components/tasks/TaskRow";
import { useTaskActions } from "@/components/tasks/useTaskActions";
import type { ContactRef } from "@/lib/taskFormat";
import type { Task } from "@/lib/types";
import { Button, Card, CardBody, CardHeader, RowList } from "@/components/ui";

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
  const contactType: "person" | "company" = apiBase === "persons" ? "person" : "company";
  const lockedContact: ContactRef = { id: targetId, type: contactType, label: contactLabel };

  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<Task | null>(null);
  const { toggleComplete, remove } = useTaskActions();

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
          <Button size="sm" icon="plus" onClick={() => setCreating(true)}>
            New task
          </Button>
        }
      />
      <CardBody>
        {isLoading ? (
          <p className="text-sm text-gray-400">Loading…</p>
        ) : openTasks.length === 0 ? (
          <p className="text-sm text-gray-400">
            {doneCount > 0 ? "No open tasks for this contact." : "No tasks linked to this contact yet."}
          </p>
        ) : (
          <RowList>
            {openTasks.map((t) => (
              <li key={t.id}>
                <TaskRow
                  task={t}
                  canEdit={t.owner_user_id === user?.id || user?.role === "admin"}
                  showContact={false}
                  onToggle={() => toggleComplete(t)}
                  onOpen={() => setEditing(t)}
                  onDelete={() => remove(t.id)}
                />
              </li>
            ))}
          </RowList>
        )}
      </CardBody>
      {creating && <TaskDialog contact={lockedContact} onClose={() => setCreating(false)} />}
      {editing && <TaskDialog task={editing} contact={lockedContact} onClose={() => setEditing(null)} />}
    </Card>
  );
}
