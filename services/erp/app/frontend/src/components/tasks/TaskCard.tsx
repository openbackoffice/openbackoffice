import { Link } from "react-router-dom";
import TenantBadge from "@/components/TenantBadge";
import TaskForm from "@/components/tasks/TaskForm";
import { useAuth } from "@/contexts/AuthContext";
import { Badge, Card, TOUCH_TARGET, cx } from "@/components/ui";
import type { Task } from "@/lib/types";
import {
  contactHref, describeRecurrence, formatDue, isInternalLink, linkLabel, taskToForm,
  type ContactRef, type TaskFormState,
} from "@/lib/taskFormat";

// Kachel-style task card (Optimierungsrunde 2026-07-14): denser than the old
// row layout — surfaces due date, company badge, recurrence, linked contact and
// attached links at a glance.
//
// 14-B: the meta chips run through the shared Badge, the card fills the height
// of its grid row so neighbours line up, and the edit/delete pair reveals on
// keyboard focus as well as on hover (it used to be mouse-only).
export default function TaskCard({
  task, editing, canEdit, onEdit, onCancelEdit, onSave, onToggleComplete, onDelete, saving,
  showContact = true, showTenant = true, lockedContact,
}: {
  task: Task;
  editing: boolean;
  canEdit: boolean;
  onEdit: () => void;
  onCancelEdit: () => void;
  onSave: (f: TaskFormState) => void;
  onToggleComplete: () => void;
  onDelete: () => void;
  saving: boolean;
  showContact?: boolean;
  showTenant?: boolean;
  lockedContact?: ContactRef;
}) {
  const { user } = useAuth();
  if (editing) {
    return <TaskForm initial={taskToForm(task)} onSave={onSave} onCancel={onCancelEdit} saving={saving} lockedContact={lockedContact} />;
  }

  const isDone = !!task.completed_at;
  const recurrenceLabel = describeRecurrence(task.recurrence, task.recurrence_interval);
  const assignedToOther = task.owner_user_id !== user?.id;

  return (
    <Card className={"flex items-start gap-3 p-3.5 h-full group max-md:flex-wrap"}>
      {/* Trap 9 read the other way round: the picture and the target are
          allowed to differ, as long as the TARGET is the larger. The circle
          stays 20px — it is a mark, and a 44px one would shout — while the
          button around it grows to a thumb's worth on a phone. Marking a task
          done is the most-used control on this card and was a 25px dot.
          The tap area is padding on a real element rather than a negative-inset
          pseudo-element, which was the first attempt: a pseudo-element hanging
          outside its parent still counts towards that parent's scroll width, so
          it reported a 36px overflow inside a 21px button — and it cannot be
          exempted the way trap 3 exempts a deliberate bleed, because a pseudo
          element is not in the DOM to be found. */}
      <button
        onClick={onToggleComplete}
        disabled={!canEdit}
        className={cx(
          "flex-shrink-0 flex items-center justify-center transition-colors rounded-full",
          "focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-500",
          "max-md:-m-3 max-md:p-3",
          "disabled:cursor-not-allowed",
        )}
        title={canEdit ? (isDone ? "Mark as open" : "Mark as complete") : "Only the owner or an admin can change this"}
      >
        <span
          className={cx(
            "mt-0.5 w-5 h-5 rounded-full border-2 flex items-center justify-center transition-colors",
            isDone ? "bg-accent-fill border-accent-fill text-accent-fg" : "border-gray-300 group-hover:border-accent-500",
          )}
        >
          {isDone && "✓"}
        </span>
      </button>

      <div className="min-w-0 flex-1">
        <p className={cx("text-sm font-medium text-gray-900 break-words", isDone && "line-through")}>
          {task.crm_note_id != null && (
            <span className="mr-1" title="Follow-up from a CRM note" aria-hidden>📌</span>
          )}
          {task.title}
        </p>
        {task.description && (
          <p className="text-xs text-gray-500 mt-0.5 whitespace-pre-wrap break-words">{task.description}</p>
        )}

        <div className="flex items-center gap-1.5 mt-2 flex-wrap">
          {task.due_date && <span className="text-xs text-gray-500">{formatDue(task.due_date)}</span>}
          {/* `short` for the same reason the finance grid uses it (14-B): the
              badge carries `whitespace-nowrap`, so at its legal length it sets
              a 177px min-content floor on a meta row that has 104px on a phone
              — the badge stops being a hint and starts sizing the card. */}
          {showTenant && <TenantBadge tenantId={task.tenant_id} short />}
          {recurrenceLabel && (
            <Badge tone="info" title="Repeats; the next task is created when this one is completed">
              ↻ {recurrenceLabel}
            </Badge>
          )}
          {task.visibility === "private" && <Badge tone="neutral">Private</Badge>}
          {assignedToOther && task.owner_name && (
            <Badge tone="neutral" title="Assigned to">👤 {task.owner_name}</Badge>
          )}
          {showContact && task.contact_id && task.contact_type && (
            <Link
              to={contactHref(task.contact_type, task.contact_id)}
              className="text-xs text-accent-600 hover:underline truncate max-w-full"
            >
              {task.contact_name ?? "Linked contact"}
            </Link>
          )}
        </div>

        {/* FB8: an internal path now travels through the router instead of
            through a full page load. Both branches keep the same chip styling
            — the difference is behaviour, not decoration, so making them look
            unlike each other would be a puzzle rather than a hint. */}
        {task.links.length > 0 && (
          <div className="flex items-center gap-1.5 mt-1.5 flex-wrap">
            {task.links.map((url, i) => {
              const chip =
                "text-xs text-accent-700 hover:underline bg-card-raised border border-border " +
                "px-1.5 py-0.5 rounded max-w-full truncate";
              return isInternalLink(url) ? (
                <Link key={i} to={url} className={chip} title={url}>
                  🔗 {linkLabel(url)}
                </Link>
              ) : (
                <a
                  key={i}
                  href={url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className={chip}
                  title={url}
                >
                  🔗 {linkLabel(url)}
                </a>
              );
            })}
          </div>
        )}
      </div>

      {canEdit && (
        // A phone has no hover, so these two were unreachable there while still
        // reserving 87px of a 283px card — a third of the width spent on
        // controls a thumb could never reveal, which is what squeezed the meta
        // row to 104px. Below md they are simply visible, and they wrap under
        // the content instead of standing beside it.
        <div
          className="flex items-center gap-3 flex-shrink-0 transition-opacity
                     max-md:w-full max-md:justify-end max-md:order-last
                     md:opacity-0 md:group-hover:opacity-100 md:focus-within:opacity-100"
        >
          <button onClick={onEdit} className={cx("text-xs text-gray-400 hover:text-accent-600", TOUCH_TARGET)}>Edit</button>
          <button onClick={onDelete} className={cx("text-xs text-gray-400 hover:text-red-500", TOUCH_TARGET)}>Delete</button>
        </div>
      )}
    </Card>
  );
}
