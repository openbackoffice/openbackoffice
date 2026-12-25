import { useState } from "react";
import { useTenants } from "@/components/TenantBadge";
import { useSelectableUsers } from "@/lib/useSelectableUsers";
import { useProjects } from "@/lib/useProjects";
import ContactPicker from "@/components/tasks/ContactPicker";
import { Button, Card, Field, Input, Select, Textarea } from "@/components/ui";
import {
  RECURRENCE_OPTIONS,
  splitDue,
  withDueDate,
  withDueTime,
  type ContactRef,
  type TaskFormState,
} from "@/lib/taskFormat";

// 14-B: the form runs on the shared field primitives and pairs its inputs two
// per row. "Repeat" used to sit alone in a two-column grid, leaving half a row
// empty; the interval and the explanation now occupy that space instead.
export default function TaskForm({ initial, onSave, onCancel, saving, lockedContact, onDelete }: {
  initial: TaskFormState;
  onSave: (f: TaskFormState) => void;
  onCancel: () => void;
  saving: boolean;
  lockedContact?: ContactRef; // when set, the task is pinned to this contact (created from CRM)
  /** Throw the task away. OPTIONAL, and absent means absent: the create form
   *  has nothing to delete. Passed by the board, which opens this form as its
   *  only way into an existing task — a colleague filed the same card twice and had
   *  no way to remove either (the operator, FB10 Teil 2 durchspiel). The task list
   *  had a Delete on its own card all along; the board simply never rendered
   *  one, and the shared `useTaskActions.remove` was already there unused. */
  onDelete?: () => void;
}) {
  const [form, setForm] = useState<TaskFormState>(initial);
  // Two steps, like every other destructive control in the app: a task can
  // carry a recurrence chain and the delete is not undoable.
  const [confirmDelete, setConfirmDelete] = useState(false);
  const tenants = useTenants();
  const users = useSelectableUsers();
  const projects = useProjects();

  // The company of the chosen project, or `undefined` when there is no project
  // and the task therefore has to answer for itself. `null` is a real value
  // here (a project that belongs to no company), which is why this is a
  // three-way and not a truthiness check.
  const projectTenant: number | null | undefined =
    form.project_id === null
      ? undefined
      : projects.find((p) => p.id === form.project_id)?.tenant_id;

  function set<K extends keyof TaskFormState>(key: K, value: TaskFormState[K]) {
    setForm((f) => ({ ...f, [key]: value }));
  }

  const dueParts = splitDue(form.due_date);
  const recurrenceNeedsDate = form.recurrence !== "" && !form.due_date;
  const canSave = !!form.title.trim() && !recurrenceNeedsDate && !saving;

  function updateLink(i: number, value: string) {
    setForm((f) => ({ ...f, links: f.links.map((l, idx) => (idx === i ? value : l)) }));
  }
  function removeLink(i: number) {
    setForm((f) => ({ ...f, links: f.links.filter((_, idx) => idx !== i) }));
  }
  function addLink() {
    setForm((f) => ({ ...f, links: [...f.links, ""] }));
  }

  return (
    // max-w-3xl keeps a readable line length (D51: lists run full width,
    // forms do not). Inside a task card being edited the cap never binds.
    <Card className="p-4 space-y-4 max-w-3xl">
      <Field label="Title *" htmlFor="task-title">
        <Input
          id="task-title"
          autoFocus
          type="text"
          value={form.title}
          onChange={(e) => set("title", e.target.value)}
        />
      </Field>

      <Field label="Description" htmlFor="task-description">
        <Textarea
          id="task-description"
          value={form.description}
          onChange={(e) => set("description", e.target.value)}
          rows={2}
          className="resize-y"
        />
      </Field>

      <div className="grid sm:grid-cols-2 gap-4">
        {/* Two inputs, not one datetime-local (FB10 Teil 2b). The combined
            control pre-fills the current time and emits more than one change
            event per pick, which is how three tasks ended up due at the minute
            they were created. A `date` input can hold a day with no time, so
            the 09:00 default is applied to STATE instead of racing events. */}
        <Field label="Due" htmlFor="task-due-date">
          {/* `fluid` on both, and that is not decoration: the primitive's own
              comment says a row of unequal fields cannot be built by passing a
              width next to the default, because Tailwind emits `w-full` last
              and the caller silently loses. The first cut did exactly that and
              collapsed the date field to a sliver nobody could type into —
              the operator could not set a due date at all. */}
          <div className="flex gap-2">
            <Input
              id="task-due-date"
              type="date"
              fluid
              className="flex-1 min-w-0"
              value={dueParts.date}
              onChange={(e) => set("due_date", withDueDate(form.due_date, e.target.value))}
            />
            <Input
              id="task-due-time"
              type="time"
              aria-label="Due time"
              fluid
              className="w-28 flex-shrink-0"
              value={dueParts.time}
              disabled={!dueParts.date}
              onChange={(e) => set("due_date", withDueTime(form.due_date, e.target.value))}
            />
          </div>
        </Field>
        <Field label="Visibility" htmlFor="task-visibility">
          <Select
            id="task-visibility"
            value={form.visibility}
            onChange={(e) => set("visibility", e.target.value as "private" | "company")}
          >
            <option value="company">Company (everyone sees it)</option>
            <option value="private">Private (only me)</option>
          </Select>
        </Field>
      </div>

      <div className="grid sm:grid-cols-2 gap-4">
        {/* "No company" is a real choice since the 22-B feedback round (D138,
            the operator: "es soll auch tasks geben wo kein firmenbezug nötig ist,
            oder beide"). And when the task sits in a project, the project has
            already answered the question — so the field disappears rather than
            asking a second time. */}
        {projectTenant === undefined ? (
          <Field label="Company" htmlFor="task-company">
            <Select
              id="task-company"
              value={form.tenant_id ?? ""}
              onChange={(e) => set("tenant_id", e.target.value ? Number(e.target.value) : null)}
            >
              <option value="">No company / both</option>
              {tenants.map((t) => (
                <option key={t.id} value={t.id}>{t.display_name}</option>
              ))}
            </Select>
          </Field>
        ) : (
          <Field label="Company" hint="Taken from the project.">
            <p className="text-sm text-gray-700 h-9 flex items-center">
              {projectTenant === null
                ? "No company / both"
                : tenants.find((t) => t.id === projectTenant)?.display_name ?? "—"}
            </p>
          </Field>
        )}
        <Field label="Assignee" htmlFor="task-assignee">
          <Select
            id="task-assignee"
            value={form.owner_user_id ?? ""}
            onChange={(e) => set("owner_user_id", e.target.value ? Number(e.target.value) : null)}
          >
            {form.owner_user_id == null && <option value="">Me</option>}
            {users.map((u) => (
              <option key={u.id} value={u.id}>{u.name}</option>
            ))}
          </Select>
        </Field>
      </div>

      {/* Session 22-B. The project belongs to the task, so it is editable here
          as well as on the board — a grouping you can only set in one screen is
          a grouping people forget to set. Archived projects are left out: they
          are still valid on tasks that already carry them, but they must not be
          offered as a new home. */}
      <Field label="Project" htmlFor="task-project" hint="Optional grouping on the board.">
        <Select
          id="task-project"
          value={form.project_id ?? ""}
          onChange={(e) => {
            const projectId = e.target.value ? Number(e.target.value) : null;
            const picked = projects.find((p) => p.id === projectId);
            // Filing a task under a project ADOPTS the project's company, so the
            // two can never disagree. Without this the hidden field would keep
            // whatever it held before and quietly save a mismatch.
            setForm((f) => ({
              ...f,
              project_id: projectId,
              tenant_id: picked ? picked.tenant_id : f.tenant_id,
            }));
          }}
        >
          <option value="">No project</option>
          {projects.map((p) => (
            <option key={p.id} value={p.id}>{p.name}</option>
          ))}
        </Select>
      </Field>

      <div className="grid sm:grid-cols-2 gap-4">
        <Field
          label="Repeat"
          htmlFor="task-repeat"
          error={recurrenceNeedsDate ? "Set a due date; a repeating task needs a date to repeat from." : null}
        >
          <Select
            id="task-repeat"
            value={form.recurrence}
            onChange={(e) => set("recurrence", e.target.value as TaskFormState["recurrence"])}
          >
            {RECURRENCE_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>{o.label}</option>
            ))}
          </Select>
        </Field>
        {form.recurrence === "custom" ? (
          <Field label="Every (days)" htmlFor="task-interval">
            <Input
              id="task-interval"
              type="number"
              min={1}
              value={form.recurrence_interval}
              onChange={(e) => set("recurrence_interval", Math.max(1, Number(e.target.value) || 1))}
            />
          </Field>
        ) : form.recurrence !== "" ? (
          <p className="text-xs text-gray-400 self-end pb-2.5">
            The next task is created automatically when you complete this one.
          </p>
        ) : null}
      </div>

      <Field label="Links">
        <div className="space-y-2">
          {form.links.map((link, i) => (
            <div key={i} className="flex gap-2">
              <Input
                type="url"
                placeholder="https://…"
                value={link}
                onChange={(e) => updateLink(i, e.target.value)}
              />
              <Button variant="ghost" size="sm" onClick={() => removeLink(i)} className="flex-shrink-0">
                Remove
              </Button>
            </div>
          ))}
          <Button variant="ghost" size="sm" onClick={addLink}>+ Add link</Button>
        </div>
      </Field>

      {!lockedContact ? (
        <Field label="Link to contact">
          <ContactPicker value={form.contact} onChange={(c) => set("contact", c)} />
        </Field>
      ) : (
        <p className="text-xs text-gray-400">
          Linked to <span className="text-gray-600">{lockedContact.label}</span>
        </p>
      )}

      <div className="flex items-center gap-2 pt-1 flex-wrap">
        {/* Left, away from Save, and behind a confirmation. */}
        {onDelete && (
          confirmDelete ? (
            <>
              <span className="text-sm text-gray-500">Delete this task?</span>
              <Button variant="danger-ghost" size="sm" onClick={onDelete} disabled={saving}>
                Yes, delete
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setConfirmDelete(false)}>
                Keep it
              </Button>
            </>
          ) : (
            <Button variant="danger-ghost" size="sm" onClick={() => setConfirmDelete(true)} disabled={saving}>
              Delete
            </Button>
          )
        )}
        <div className="flex items-center gap-2 ml-auto">
          <Button variant="ghost" onClick={onCancel}>Cancel</Button>
          <Button variant="primary" onClick={() => onSave(form)} disabled={!canSave}>
            {saving ? "Saving…" : "Save"}
          </Button>
        </div>
      </div>
    </Card>
  );
}
