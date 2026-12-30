import { useState, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import Icon from "@/components/Icon";
import { useTenants } from "@/components/TenantBadge";
import { useAuth } from "@/contexts/AuthContext";
import { Button, OverflowMenu, REVEAL_ON_HOVER, cx } from "@/components/ui";
import { parseApi } from "@/lib/datetime";
import { shortCompanyName } from "@/lib/tenantFormat";
import { contactHref, describeRecurrence, formatDue, isInternalLink, linkLabel } from "@/lib/taskFormat";
import type { BoardStage, Task } from "@/lib/types";

const STAGE_LABEL: Record<BoardStage, string> = {
  todo: "To do",
  doing: "In progress",
  blocked: "Blocked",
  done: "Done",
};

export function isOverdue(task: Task): boolean {
  return task.completed_at === null && task.due_date !== null && parseApi(task.due_date).getTime() < Date.now();
}

/** One task, on the board, in the task list and on a contact (MOB-MAIL).
 *
 *  Three lines at most: what it is, the beginning of the description, and when
 *  and for whom. The description is not decoration: two tasks once read "Pumba
 *  renovations", the board showed nothing else about them, and the operator deleted
 *  one as a duplicate that was not one (FB10).
 *
 *  Two things to press, the circle and the task itself. Everything else, moving
 *  it to another lane included, is behind ⋯, which is also the way without a
 *  mouse: native drag and drop has no keyboard equivalent. */
export default function TaskRow({
  task,
  canEdit = true,
  card = false,
  showContact = true,
  showTenant = true,
  onToggle,
  onOpen,
  onMove,
  onDelete,
}: {
  task: Task;
  canEdit?: boolean;
  /** Three lines of description instead of one: a card in a lane has the room. */
  card?: boolean;
  showContact?: boolean;
  showTenant?: boolean;
  onToggle: () => void;
  /** Absent for an account that may move tasks but not edit them (D137). */
  onOpen?: () => void;
  onMove?: (stage: BoardStage) => void;
  onDelete?: () => void;
}) {
  const { user } = useAuth();
  const tenants = useTenants();
  const navigate = useNavigate();
  const [confirming, setConfirming] = useState(false);

  const done = task.completed_at !== null;
  const due = formatDue(task.effective_due_date ?? task.due_date);
  const company = tenants.find((t) => t.id === task.tenant_id);
  const link = task.links.find(isInternalLink);

  const facts: ReactNode[] = [
    due && (
      <span className={cx(isOverdue(task) && "font-medium text-red-600")}>
        {isOverdue(task) ? `Overdue ${due}` : due}
      </span>
    ),
    // Which of OUR companies, by its short name; the contact beside it is the
    // other side. "No company" stood here once and read as "no customer" (FB8).
    showTenant && company && tenants.length > 1 && shortCompanyName(company.display_name),
    showContact && task.contact_id !== null && (task.contact_name ?? "Linked contact"),
    task.project_name,
    task.crm_note_id !== null && "Follow-up",
    describeRecurrence(task.recurrence, task.recurrence_interval),
    task.owner_user_id !== user?.id && task.owner_name,
    task.visibility === "private" && "Private",
  ].filter(Boolean);

  const menu = [
    ...(onMove
      ? (Object.keys(STAGE_LABEL) as BoardStage[])
          .filter((stage) => stage !== task.stage)
          .map((stage) => ({ label: `Move to ${STAGE_LABEL[stage]}`, onSelect: () => onMove(stage) }))
      : []),
    ...(showContact && task.contact_id !== null && task.contact_type !== null
      ? [{
          label: `Open ${task.contact_name ?? "contact"}`,
          onSelect: () => navigate(contactHref(task.contact_type!, task.contact_id!)),
        }]
      : []),
    ...task.links.map((url) => ({
      label: linkLabel(url),
      onSelect: () => {
        if (isInternalLink(url)) navigate(url);
        else window.open(url, "_blank", "noopener,noreferrer");
      },
    })),
    ...(canEdit && onOpen ? [{ label: "Edit", onSelect: onOpen }] : []),
    ...(canEdit && onDelete ? [{ label: "Delete", onSelect: () => setConfirming(true) }] : []),
  ];

  const text = (
    <>
      <span className={cx("block break-words text-base md:text-sm font-medium", done ? "text-gray-500 line-through" : "text-gray-900")}>
        {task.title}
      </span>
      {/* NO `block` alongside `line-clamp-*`: both set `display`, `block` won
          once, and a long description collapsed its own card to 22px wide and
          4880px tall. */}
      {task.description && (
        <span className={cx("break-words text-sm text-gray-500 md:text-xs", card ? "line-clamp-1 md:line-clamp-3" : "line-clamp-1")}>
          {task.description}
        </span>
      )}
      {facts.length > 0 && (
        <span className={cx("block truncate text-sm text-gray-500 md:text-xs", card && "md:whitespace-normal")}>
          {facts.map((fact, i) => (
            <span key={i}>
              {i > 0 && " · "}
              {fact}
            </span>
          ))}
        </span>
      )}
    </>
  );

  if (confirming) {
    return (
      <div role="alertdialog" aria-label={`Delete ${task.title}?`} className="flex min-h-[60px] flex-wrap items-center gap-2 px-4 py-2 md:px-2.5">
        <p className="min-w-0 flex-1 basis-40 break-words text-sm text-gray-900">Delete “{task.title}”?</p>
        <Button size="sm" variant="ghost" onClick={() => setConfirming(false)}>Keep</Button>
        <Button size="sm" variant="danger" onClick={() => { setConfirming(false); onDelete?.(); }}>Delete</Button>
      </div>
    );
  }

  return (
    <div className="group relative flex min-h-[60px] items-start py-1 pr-1 md:min-h-0 md:pr-2.5">
      {/* The mark is 22px, the button around it a thumb's worth. */}
      <button
        type="button"
        onClick={onToggle}
        disabled={!canEdit}
        aria-pressed={done}
        aria-label={`${done ? "Reopen" : "Complete"} ${task.title}`}
        title={canEdit ? undefined : "Only the owner or an admin can change this"}
        className="flex h-11 w-12 flex-shrink-0 items-center justify-center rounded-full disabled:cursor-not-allowed md:h-8 md:w-9 focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent-500"
      >
        <span
          className={cx(
            "flex h-[22px] w-[22px] items-center justify-center rounded-full border-2 transition-colors md:h-[18px] md:w-[18px]",
            done ? "border-gray-400 text-gray-500" : "border-gray-400 group-hover:border-accent-500",
          )}
        >
          {done && <Icon name="check" className="h-3.5 w-3.5" />}
        </span>
      </button>

      <div className="min-w-0 flex-1 py-2 md:py-1.5">
        {onOpen && canEdit ? (
          <button
            type="button"
            onClick={onOpen}
            className="block w-full rounded text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
          >
            {text}
          </button>
        ) : (
          text
        )}
        {/* The document the task is about ("Send invoice 42"), one click away
            where there is a pointer. On a phone it is the first thing in ⋯. */}
        {link && (
          <Link to={link} className="mt-0.5 hidden items-center gap-1 text-xs text-accent-700 hover:underline md:inline-flex">
            <Icon name="link" className="h-3.5 w-3.5" />
            {linkLabel(link)}
          </Link>
        )}
      </div>

      {/* Over the text where a mouse brings it out, so it costs the text no width. */}
      <OverflowMenu
        quiet
        label={`More for ${task.title}`}
        items={menu}
        className={cx(REVEAL_ON_HOVER, "[@media(hover:hover)]:absolute [@media(hover:hover)]:right-1 [@media(hover:hover)]:top-1.5 rounded-full bg-card max-md:bg-transparent")}
      />
    </div>
  );
}
