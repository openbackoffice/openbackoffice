import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Employee, LeaveRequest, StaffInboxItem, TimeOffCreditList } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { StaffShell } from "@/components/staff/StaffNav";
import { HistoricBadge, PeakSeasonBadge, SelfServiceBadge } from "@/components/staff/StaffBadges";
import { Badge, Button, Card, CardBody, CardHeader, Input, Segmented, Select, cx } from "@/components/ui";
import { formatDate, formatDateTime } from "@/lib/staffFormat";

// THE staff inbox: everything that waits for a human, on one page (the operator’s
// feedback 2026-07-19 — the separate Approvals page is merged in here).
// Card 1: submitted leave requests (decision buttons admin-only).
// Card 2: kiosk QR submissions to triage.
// The red badge in StaffNav / on the dashboard counts both. 14-C put the two
// side by side on wide screens (D51 — the page used to cap at max-w-3xl with
// the right half of the screen empty).

const KIND_LABELS: Record<string, string> = {
  leave: "Leave request",
  sick: "Sick day",
  document: "Document",
  other: "Other",
};

const STATUS_TONE: Record<string, "warning" | "info" | "success" | "neutral"> = {
  new: "warning",
  in_progress: "info",
  done: "success",
  dismissed: "neutral",
};

const STATUS_TABS = ["new", "in_progress", "done", "dismissed"] as const;
type KioskStatus = (typeof STATUS_TABS)[number];
const STATUS_LABEL: Record<KioskStatus, string> = {
  new: "New",
  in_progress: "In progress",
  done: "Done",
  dismissed: "Dismissed",
};

// ── Card 1: leave approvals ───────────────────────────────────────

/** 4h: a time-off-in-lieu request spends earned credits — show the approver the
 * cover as of today. Approval re-checks server-side either way (nothing is
 * reserved at submit), this is the early warning. */
function CreditCoverNote({ req }: { req: LeaveRequest }) {
  const { data } = useQuery<TimeOffCreditList>({
    queryKey: ["time-off-credits", req.employee_id],
    queryFn: () => api.get("/leave/credits", { params: { employee_id: req.employee_id } }).then((r) => r.data),
  });
  if (!data) return null;
  const open = Number(data.summary.open);
  const needed = Number(req.workdays_count);
  const covered = open >= needed;
  return (
    <p className={`text-xs ${covered ? "text-emerald-700" : "text-red-600"}`}>
      {covered
        ? <>Covered by open time-off credits ({data.summary.open} open today).</>
        : <><Icon name="warning" inline /> Open credits ({data.summary.open} today) no longer cover this request. Approval will be rejected.</>}
    </p>
  );
}

function ApprovalRow({ req, canDecide, onDecided }: { req: LeaveRequest; canDecide: boolean; onDecided: () => void }) {
  const toast = useToast();
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  async function decide(decision: "approve" | "reject") {
    setBusy(true);
    try {
      await api.post(`/leave/requests/${req.id}/decide`, { decision, note: note || null });
      setDone(true);
      toast(decision === "approve" ? "Request approved." : "Request rejected.");
      setTimeout(onDecided, 400); // let the fade play before refetch
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail ?? "Could not record the decision.", "error");
      setBusy(false);
    }
  }

  return (
    <li className={cx(
      "border border-border rounded-lg bg-card-raised px-4 py-3 space-y-2 transition-opacity duration-300",
      done && "opacity-30",
    )}>
      <div className="flex items-center gap-2 flex-wrap">
        <Link to={`/staff/${req.employee_id}?tab=leave`} className="text-sm font-medium text-accent-500 hover:underline">
          {req.employee_name}
        </Link>
        <span className="text-sm text-gray-700">{req.leave_type_name}</span>
        <span className="text-sm text-gray-500">
          {req.half_day
            ? <>{formatDate(req.start_date)} · half day</>
            : <>{formatDate(req.start_date)} → {formatDate(req.end_date)} · {req.workdays_count} workday{Number(req.workdays_count) !== 1 ? "s" : ""}</>}
        </span>
        {req.peak_season_conflict && <PeakSeasonBadge />}
        {req.is_historic && <HistoricBadge />}
        {req.self_service_token_id !== null && <SelfServiceBadge />}
        <span className="text-xs text-gray-400 ml-auto">submitted {formatDate(req.submitted_at)}</span>
      </div>
      {req.leave_type_code === "time_off_in_lieu" && <CreditCoverNote req={req} />}
      {req.reason && <p className="text-xs text-gray-500">{req.reason}</p>}
      {canDecide ? (
        <div className="flex items-center gap-2 flex-wrap">
          <Input
            dense
            fluid
            type="text"
            placeholder="Decision note (optional)"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            className="flex-1 min-w-40"
            disabled={busy}
          />
          <Button variant="primary" size="sm" onClick={() => decide("approve")} disabled={busy}>
            Approve
          </Button>
          <Button variant="danger-ghost" size="sm" onClick={() => decide("reject")} disabled={busy}>
            Reject
          </Button>
        </div>
      ) : (
        <p className="text-xs text-gray-400">Read-only access — someone with full Staff access decides.</p>
      )}
    </li>
  );
}

function ApprovalsCard() {
  const { can } = useAuth();
  const qc = useQueryClient();
  // `staff: manage`, NOT `role === "admin"`. It was the latter until the
  // 2026-09-18 permission round, which is what left a colleague — a full-access
  // user — with an approvals list he could read and not act on.
  const canDecide = can("staff", "manage");

  const { data: requests = [], isLoading, isError } = useQuery<LeaveRequest[]>({
    queryKey: ["leave-requests", "submitted"],
    queryFn: () => api.get("/leave/requests", { params: { status: "submitted" } }).then((r) => r.data),
  });

  function refresh() {
    qc.invalidateQueries({ queryKey: ["leave-requests"] });
    qc.invalidateQueries({ queryKey: ["leave-balance"] });
    qc.invalidateQueries({ queryKey: ["absences"] });
    qc.invalidateQueries({ queryKey: ["staff-inbox-summary"] });
  }

  // Oldest submitted first (FIFO queue).
  const sorted = [...requests].sort((a, b) => (a.submitted_at ?? "").localeCompare(b.submitted_at ?? ""));

  return (
    <Card as="section">
      <CardHeader title="Leave approvals" subtitle="Submitted requests waiting for a decision, oldest first." />
      <CardBody>
        {isLoading ? (
          <p className="py-6 text-center text-sm text-gray-400">Loading…</p>
        ) : isError ? (
          <p className="py-6 text-center text-sm text-red-500">Could not load pending approvals.</p>
        ) : sorted.length === 0 ? (
          <p className="py-6 text-center text-sm text-gray-400">No pending approvals.</p>
        ) : (
          <ul className="space-y-2">
            {sorted.map((r) => <ApprovalRow key={r.id} req={r} canDecide={canDecide} onDecided={refresh} />)}
          </ul>
        )}
      </CardBody>
    </Card>
  );
}

// ── Card 2: kiosk messages ────────────────────────────────────────

function InboxRow({ item, employees }: { item: StaffInboxItem; employees: Employee[] }) {
  const qc = useQueryClient();
  const toast = useToast();
  const navigate = useNavigate();
  const [matchId, setMatchId] = useState<number | "">(item.matched_employee_id ?? "");

  function refresh() {
    qc.invalidateQueries({ queryKey: ["staff-inbox"] });
    qc.invalidateQueries({ queryKey: ["staff-inbox-summary"] });
  }

  async function patch(body: Record<string, unknown>, msg: string) {
    try {
      await api.patch(`/staff/inbox/${item.id}`, body);
      refresh();
      toast(msg);
    } catch {
      toast("Could not update the inbox item.", "error");
    }
  }

  async function assign(id: number | "") {
    setMatchId(id);
    if (id !== "") await patch({ matched_employee_id: id }, "Employee linked.");
  }

  function createRequest() {
    const target = matchId || item.matched_employee_id;
    if (!target) {
      toast("Link an employee first.", "error");
      return;
    }
    // Mark in-progress, then jump to the on-behalf request form.
    patch({ status: "in_progress" }, "Moved to in progress.");
    navigate(`/staff/${target}/leave-request`);
  }

  return (
    <li className="border border-border rounded-lg bg-card-raised px-4 py-3 space-y-2">
      <div className="flex items-center gap-2 flex-wrap">
        <span className="text-sm font-medium text-gray-900">{item.submitted_name}</span>
        <span className="text-xs text-gray-500">{KIND_LABELS[item.request_kind] ?? item.request_kind}</span>
        <Badge tone={STATUS_TONE[item.status] ?? "neutral"} className="capitalize">
          {item.status.replace("_", " ")}
        </Badge>
        <span className="text-xs text-gray-400 ml-auto">{formatDateTime(item.created_at)}</span>
      </div>
      {item.note && <p className="text-xs text-gray-600 whitespace-pre-wrap">{item.note}</p>}

      <div className="flex items-center gap-2 flex-wrap pt-1">
        <label className="text-xs text-gray-500">Link to:</label>
        <Select
          dense
          value={matchId}
          onChange={(e) => assign(e.target.value ? Number(e.target.value) : "")}
        >
          <option value="">(unassigned)</option>
          {employees.map((e) => (
            <option key={e.id} value={e.id}>{e.first_name} {e.last_name}</option>
          ))}
        </Select>
        {item.matched_employee_name && matchId === (item.matched_employee_id ?? "") && (
          <span className="text-xs text-gray-400">(suggested: {item.matched_employee_name})</span>
        )}

        <div className="flex items-center gap-3 ml-auto">
          {(item.status === "new" || item.status === "in_progress") && (
            <button onClick={createRequest} className="text-xs text-accent-500 font-medium hover:underline">
              Create leave request
            </button>
          )}
          {item.status !== "done" && (
            <button onClick={() => patch({ status: "done" }, "Marked done.")} className="text-xs text-emerald-700 hover:underline">
              Done
            </button>
          )}
          {item.status !== "dismissed" && (
            <button onClick={() => patch({ status: "dismissed" }, "Dismissed.")} className="text-xs text-gray-400 hover:text-gray-600">
              Dismiss
            </button>
          )}
          {(item.status === "done" || item.status === "dismissed") && (
            <button onClick={() => patch({ status: "new" }, "Reopened.")} className="text-xs text-gray-400 hover:text-gray-600">
              Reopen
            </button>
          )}
        </div>
      </div>
    </li>
  );
}

function KioskCard() {
  const [params, setParams] = useSearchParams();
  const status = (params.get("status") as KioskStatus) ?? "new";

  const { data: items = [], isLoading, isError } = useQuery<StaffInboxItem[]>({
    queryKey: ["staff-inbox", status],
    queryFn: () => api.get("/staff/inbox", { params: { status } }).then((r) => r.data),
  });

  const { data: employees = [] } = useQuery<Employee[]>({
    queryKey: ["employees", "", "", true],
    queryFn: () => api.get("/staff/employees", { params: { is_active: true } }).then((r) => r.data),
  });

  return (
    <Card as="section">
      <CardHeader
        title="Kiosk messages"
        subtitle="Submitted via the coffee-room QR code. A name match is only a suggestion, so confirm the person before acting on their behalf."
        actions={
          <Segmented
            value={status}
            options={STATUS_TABS.map((s) => ({ value: s, label: STATUS_LABEL[s] }))}
            onChange={(s) => setParams((p) => { p.set("status", s); return p; })}
            size="sm"
            ariaLabel="Kiosk message status"
          />
        }
      />
      <CardBody>
        {isLoading ? (
          <p className="py-6 text-center text-sm text-gray-400">Loading…</p>
        ) : isError ? (
          <p className="py-6 text-center text-sm text-red-500">Could not load the inbox.</p>
        ) : items.length === 0 ? (
          <p className="py-6 text-center text-sm text-gray-400">
            Nothing {status === "new" ? "new" : `in "${status.replace("_", " ")}"`}.
          </p>
        ) : (
          <ul className="space-y-2">
            {items.map((i) => <InboxRow key={i.id} item={i} employees={employees} />)}
          </ul>
        )}
      </CardBody>
    </Card>
  );
}

export default function InboxPage() {
  return (
    <StaffShell>
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4 items-start">
        <ApprovalsCard />
        <KioskCard />
      </div>
    </StaffShell>
  );
}
