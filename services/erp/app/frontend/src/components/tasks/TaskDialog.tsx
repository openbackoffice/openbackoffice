import { useState } from "react";
import TaskForm from "@/components/tasks/TaskForm";
import { useTaskActions } from "@/components/tasks/useTaskActions";
import { useTenants } from "@/components/TenantBadge";
import { Modal } from "@/components/ui";
import { useAuth } from "@/contexts/AuthContext";
import { emptyTaskForm, taskToForm, type ContactRef } from "@/lib/taskFormat";
import type { BoardStage, Task } from "@/lib/types";

/** Writing a task or changing one, the same dialog from the board, the task list
 *  and a contact (MOB-MAIL). The task list used to open the form inside the
 *  list, where on a phone it pushed the other tasks a screen and a half down. */
export default function TaskDialog({
  task,
  stage,
  projectId = null,
  contact,
  onClose,
}: {
  /** Absent: a new task. */
  task?: Task;
  /** The lane a new task goes to. */
  stage?: BoardStage;
  projectId?: number | null;
  /** Pins the task to this contact. */
  contact?: ContactRef;
  onClose: () => void;
}) {
  const { user } = useAuth();
  const tenants = useTenants();
  const [error, setError] = useState<string | null>(null);
  const { saving, create, save, remove } = useTaskActions(setError);

  return (
    // A click beside it does not close it: somebody has typed in here.
    <Modal title={task ? "Task" : "New task"} onClose={onClose} wide dismissOnBackdrop={false}>
      {error && <p className="mb-3 text-sm text-red-600">{error}</p>}
      <TaskForm
        initial={
          task
            ? taskToForm(task)
            : {
                ...emptyTaskForm(user?.default_tenant_id ?? tenants[0]?.id ?? null, contact ?? null, user?.id ?? null),
                project_id: projectId,
              }
        }
        saving={saving}
        lockedContact={contact}
        onCancel={onClose}
        onSave={async (form) => {
          if (task ? await save(task.id, form) : await create(form, stage)) onClose();
        }}
        onDelete={
          task &&
          (async () => {
            await remove(task.id);
            onClose();
          })
        }
      />
    </Modal>
  );
}
