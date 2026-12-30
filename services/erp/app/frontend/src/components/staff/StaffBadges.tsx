import Icon from "@/components/Icon";
import { Badge } from "@/components/ui";
import type { Employee, LeaveRequestStatus } from "@/lib/types";
import { EMPLOYMENT_TYPE_LABELS, formatDate } from "@/lib/staffFormat";

const LEAVE_STATUS_TONE: Record<LeaveRequestStatus, "neutral" | "warning" | "success" | "danger"> = {
  draft: "neutral",
  submitted: "warning",
  approved: "success",
  rejected: "danger",
  cancelled: "neutral",
};

export function LeaveStatusBadge({ status }: { status: LeaveRequestStatus }) {
  return (
    <Badge tone={LEAVE_STATUS_TONE[status]}>
      {status.charAt(0).toUpperCase() + status.slice(1)}
    </Badge>
  );
}

export function PeakSeasonBadge() {
  return (
    <Badge
      tone="warning"
      title="This request falls into a peak season window; approval is the gate, not a hard block."
    >
      <Icon name="warning" inline /> Peak season
    </Badge>
  );
}

/** Annual leave taken ahead of what has accrued (Session 4d, decision D6).
 *
 * Deliberately advisory, exactly like the peak-season flag: BCEA-literal grants
 * the full 21 days from day 1 of the cycle, so taking them early is allowed —
 * the approver just gets to see how far ahead the request runs. */
export function AccrualShortfallBadge({ days }: { days: string }) {
  return (
    <Badge
      tone="warning"
      title={`${days} of the requested days have not accrued yet (entitlement accrues at ~1.75 days per month). Allowed; this is a heads-up, not a block.`}
    >
      <Icon name="warning" inline /> {days} days ahead of accrual
    </Badge>
  );
}

/** Session 4f: the employee filed this themselves via a magic link — nobody
 * typed it on-behalf, so there is no "created by" user to ask about it.
 *
 * Stays a hand-rolled chip: Badge has no violet tone, and folding this into
 * "info" would make it indistinguishable from HistoricBadge in the same lists.
 * Geometry mirrors Badge exactly. */
export function SelfServiceBadge() {
  return (
    <span
      className="inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-xs font-medium text-violet-800 bg-violet-50 border-violet-200"
      title="Filed by the employee through a self-service link"
    >
      Self-service
    </span>
  );
}

export function HistoricBadge() {
  return (
    <Badge tone="info" title="Backfilled from a pre-system leave sheet">
      Historic
    </Badge>
  );
}

export function EmploymentTypeBadge({ type }: { type: string }) {
  return <Badge tone="neutral">{EMPLOYMENT_TYPE_LABELS[type] ?? type}</Badge>;
}

export function InactiveBadge() {
  return <Badge tone="neutral">Inactive</Badge>;
}

/** Where the record stands: inactive, or active with a recorded end. */
export function EmploymentStatusBadge({ employee }: { employee: Employee }) {
  if (!employee.is_active) return <InactiveBadge />;
  if (!employee.employment_end_date) return null;
  return <Badge tone="warning">Leaves {formatDate(employee.employment_end_date)}</Badge>;
}
