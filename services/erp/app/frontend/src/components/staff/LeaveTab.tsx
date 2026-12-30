import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { BalanceItem, EmployeeDocument, LeaveBalance, LeaveRequest } from "@/lib/types";
import Icon from "@/components/Icon";
import OneDriveLinkField from "@/components/OneDriveLinkField";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import { AccrualShortfallBadge, HistoricBadge, LeaveStatusBadge, PeakSeasonBadge, SelfServiceBadge } from "@/components/staff/StaffBadges";
import SelfServiceLinks from "@/components/staff/SelfServiceLinks";
import TimeOffCredits from "@/components/staff/TimeOffCredits";
import { Badge, Button, Eyebrow, Input } from "@/components/ui";
import { formatDate, leaveTypeColor } from "@/lib/staffFormat";
import { PrintPdfButton } from "@/components/PrintPdfButton";

/** The derivation of one balance, in plain sentences.
 *
 * the operator’s requirement for this tab: it must be visible HOW the remaining days
 * were arrived at, not just what they are. The parts come from the API
 * (cycle_start/end, accrual_basis, accrual_cap, days_worked) — this only puts
 * them into words.
 */
function BalanceDerivation({ item }: { item: BalanceItem }) {
  const lines: string[] = [];

  if (item.cycle_start && item.cycle_end) {
    lines.push(`Cycle ${formatDate(item.cycle_start)} → ${formatDate(item.cycle_end)}, counted from the hire date`);
  }
  lines.push(`Entitlement ${item.entitled_days} days${item.accrual_mode === "cycle_36_months" ? " over 36 months" : " for this cycle"}`);
  if (Number(item.carry_over) > 0) {
    lines.push(`Carried over from the previous cycle: ${item.carry_over} (granted at the annual review)`);
  }
  lines.push(`Taken so far: ${item.used_days}`);

  if (item.accrual_basis === "sick_accrual_cap") {
    lines.push(
      `First 6 months of employment: entitlement accrues at 1 day per 26 days worked. ` +
      `${item.days_worked} days worked so far → ${item.accrual_cap} day(s) accrued.`,
    );
    lines.push("From month 7 the full entitlement opens up, minus whatever was already taken.");
  }
  if (item.accrual_basis === "family_qualifying" && item.available_from) {
    lines.push(`Not available yet — family responsibility leave starts after 4 months of employment, from ${formatDate(item.available_from)}.`);
  }

  return (
    <div className="mt-2 pt-2 border-t border-gray-100 space-y-1">
      {lines.map((line, i) => (
        <p key={i} className="text-xs leading-relaxed text-gray-500">{line}</p>
      ))}
      <p className="text-xs font-medium text-gray-700 pt-0.5">
        Remaining: {item.remaining_days ?? "—"} days
      </p>
    </div>
  );
}

/** credit_based (4h): the derivation is a ledger, not a cycle — earned by
 * working holidays/Sundays, spent through requests, forfeited at expiry. */
function CreditDerivation({ item }: { item: BalanceItem }) {
  const lines: string[] = [
    `Earned ${item.entitled_days} day(s) by working public holidays/Sundays (${item.credit_count ?? 0} credit(s))`,
    `Taken so far: ${item.used_days}`,
  ];
  if (Number(item.credit_expired_days ?? 0) > 0) {
    lines.push(`Expired unused: ${item.credit_expired_days} — credits lapse twelve months after the day worked (contract clause 4.1)`);
  }
  if (item.next_credit_expiry) {
    lines.push(`Next expiry: ${formatDate(item.next_credit_expiry)}`);
  }
  lines.push("Details and capture: the Time-off credits section below.");

  return (
    <div className="mt-2 pt-2 border-t border-gray-100 space-y-1">
      {lines.map((line, i) => (
        <p key={i} className="text-xs leading-relaxed text-gray-500">{line}</p>
      ))}
      <p className="text-xs font-medium text-gray-700 pt-0.5">
        Remaining: {item.remaining_days ?? "—"} days
      </p>
    </div>
  );
}

function BalanceTile({ item }: { item: BalanceItem }) {
  const [open, setOpen] = useState(false);
  const pot = Number(item.entitled_days) + Number(item.carry_over);
  const used = Number(item.used_days);
  const pct = pot > 0 ? Math.min(100, (used / pot) * 100) : 0;
  const untracked = item.accrual_mode === "untracked";
  const creditBased = item.accrual_mode === "credit_based";

  if (creditBased) {
    return (
      <div className="border border-gray-200 rounded-lg p-3 bg-card">
        <p className="text-sm font-medium text-gray-900 flex items-center gap-1.5">
          <span className="w-2 h-2 rounded-full inline-block" style={{ backgroundColor: leaveTypeColor(item.code) }} />
          {item.name_display}
        </p>
        {item.accrual_basis === "quota_exempt" || item.remaining_days === null ? (
          <p className="text-xs text-gray-400 mt-1.5">Not applicable — holiday/Sunday work is priced into the rate</p>
        ) : (
          <>
            <p className="text-xs text-gray-500 mt-1.5">
              <span className="font-medium text-gray-800">{item.remaining_days}</span> day(s) open
              {" · "}earned {item.entitled_days} · taken {item.used_days}
              {item.next_credit_expiry && <> · next expiry {formatDate(item.next_credit_expiry)}</>}
            </p>
            <button
              onClick={() => setOpen((o) => !o)}
              className="text-xs text-accent-600 hover:underline mt-1"
              aria-expanded={open}
            >
              {open ? "Hide calculation" : "How is this calculated?"}
            </button>
            {open && <CreditDerivation item={item} />}
          </>
        )}
      </div>
    );
  }

  return (
    <div className="border border-gray-200 rounded-lg p-3 bg-card">
      <div className="flex items-center justify-between gap-2">
        <p className="text-sm font-medium text-gray-900 flex items-center gap-1.5">
          <span className="w-2 h-2 rounded-full inline-block" style={{ backgroundColor: leaveTypeColor(item.code) }} />
          {item.name_display}
        </p>
        {item.low_balance_warning && <Badge tone="warning">Low</Badge>}
      </div>

      {untracked ? (
        <p className="text-xs text-gray-400 mt-1.5">No quota by definition — {item.used_days} days recorded</p>
      ) : (
        <>
          <div className="h-1.5 bg-gray-100 rounded-full overflow-hidden mt-1.5">
            <div className="h-full rounded-full" style={{ width: `${pct}%`, backgroundColor: leaveTypeColor(item.code) }} />
          </div>
          <p className="text-xs text-gray-500 mt-1.5">
            {item.remaining_days ?? "0"} of {pot} days remaining
            {Number(item.carry_over) > 0 && <> (incl. {item.carry_over} carried over)</>}
            {" · "}{item.used_days} used
          </p>
          <button
            onClick={() => setOpen((o) => !o)}
            className="text-xs text-accent-600 hover:underline mt-1"
            aria-expanded={open}
          >
            {open ? "Hide calculation" : "How is this calculated?"}
          </button>
          {open && <BalanceDerivation item={item} />}
        </>
      )}
    </div>
  );
}

function BalanceWidget({ employeeId }: { employeeId: number }) {
  const { data: balance, isLoading } = useQuery<LeaveBalance>({
    queryKey: ["leave-balance", employeeId],
    queryFn: () => api.get(`/leave/employees/${employeeId}/balance`).then((r) => r.data),
  });

  return (
    <div className="space-y-3">
      <div className="flex items-baseline justify-between gap-2">
        <Eyebrow>Balance</Eyebrow>
        {balance?.hire_date && (
          <p className="text-xs text-gray-400">
            Leave cycles counted from {formatDate(balance.hire_date)}
          </p>
        )}
      </div>
      {isLoading || !balance ? (
        <div className="py-4 text-center text-sm text-gray-400">Loading…</div>
      ) : balance.quota_exempt ? (
        <p className="text-xs text-gray-500 bg-gray-50 border border-gray-200 rounded-lg px-3 py-2">
          This employee is quota-exempt (casual/contractor) — absences are recorded for documentation, no quotas apply.
        </p>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          {balance.items.map((item) => <BalanceTile key={item.leave_type_id} item={item} />)}
          {balance.items.length === 0 && (
            <p className="text-xs text-gray-400 col-span-2">
              No leave types configured for this company yet — seed them under Settings → Company.
            </p>
          )}
        </div>
      )}
    </div>
  );
}

/** The signed sheet for one request — shown, and attachable right here
 *  (2026-08-19).
 *
 *  the operator had two signed leave sheets and nowhere to put them: the link field
 *  existed only behind the "Historic backfill" checkbox WHILE creating a
 *  request, so an approved one could never gain a copy. That is why Chantel's
 *  annual leave had a document and her sick leave did not.
 *
 *  It reads the personnel file's DOCUMENTS rather than a field on the request,
 *  and it uses the same query key as the Documents tab — one request, both
 *  surfaces, and attaching here makes the document appear over there without
 *  anything being copied. That was the operator’s own framing of what he wanted.
 */
function SignedDocuments({ employeeId, request }: { employeeId: number; request: LeaveRequest }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [attaching, setAttaching] = useState(false);
  const [busy, setBusy] = useState(false);

  const { data: documents = [] } = useQuery<EmployeeDocument[]>({
    queryKey: ["employee-documents", employeeId],
    queryFn: () => api.get(`/staff/employees/${employeeId}/documents`).then((r) => r.data),
  });
  const mine = documents.filter((d) => d.leave_request_id === request.id);

  async function attach(url: string) {
    setBusy(true);
    try {
      await api.post(`/staff/employees/${employeeId}/documents/link`, {
        doc_type: "leave_request",
        external_url: url,
        // Built rather than asked for: the picked file's own name is whatever
        // OneDrive holds, and this list needs a label that says which request it
        // belongs to at a glance.
        filename: `Signed ${request.leave_type_name} ${request.start_date}.pdf`,
        leave_request_id: request.id,
      });
      toast("Attached. It is in the Documents tab too.");
      setAttaching(false);
      qc.invalidateQueries({ queryKey: ["employee-documents", employeeId] });
    } catch {
      toast("Could not attach that document.", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-1">
      {mine.map((d) => (
        <div key={d.id} className="flex items-center gap-2 flex-wrap">
          {d.external_url ? (
            <a href={d.external_url} target="_blank" rel="noreferrer" className="text-xs text-accent-500 hover:underline">
              Signed document <Icon name="external" inline />
            </a>
          ) : (
            <span className="text-xs text-gray-500">{d.filename} (uploaded)</span>
          )}
        </div>
      ))}
      {attaching ? (
        <div className="max-w-md space-y-1.5 pt-1">
          <OneDriveLinkField
            placeholder="Link to the signed sheet (OneDrive)"
            value=""
            onChange={(v) => { if (v) void attach(v); }}
          />
          <button
            onClick={() => setAttaching(false)}
            disabled={busy}
            className="text-xs text-gray-400 hover:text-gray-600"
          >
            Cancel
          </button>
        </div>
      ) : (
        // Drafts excluded on purpose: there is nothing signed yet, and offering
        // it would invite attaching the blank form.
        request.status !== "draft" && (
          <button
            onClick={() => setAttaching(true)}
            className="text-xs text-accent-500 hover:underline"
          >
            {mine.length > 0 ? "Attach another signed document…" : "Attach signed document…"}
          </button>
        )
      )}
    </div>
  );
}


export default function LeaveTab({ employeeId, employeeActive }: { employeeId: number; employeeActive: boolean }) {
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  // Deciding is `staff: manage`, not admin — see InboxPage (2026-09-18 round).
  const canDecide = can("staff", "manage");
  const [decisionNoteFor, setDecisionNoteFor] = useState<number | null>(null);
  const [decisionNote, setDecisionNote] = useState("");

  const requestsKey = ["leave-requests", employeeId];
  const { data: requests = [], isLoading } = useQuery<LeaveRequest[]>({
    queryKey: requestsKey,
    queryFn: () => api.get("/leave/requests", { params: { employee_id: employeeId } }).then((r) => r.data),
  });

  function refresh() {
    qc.invalidateQueries({ queryKey: requestsKey });
    qc.invalidateQueries({ queryKey: ["leave-balance", employeeId] });
    qc.invalidateQueries({ queryKey: ["time-off-credits", employeeId] });  // 4h: approvals redeem credits
    qc.invalidateQueries({ queryKey: ["absences"] });
    qc.invalidateQueries({ queryKey: ["staff-inbox-summary"] });  // nav/dashboard badge
  }

  async function act(fn: () => Promise<unknown>, success: string) {
    try {
      await fn();
      refresh();
      toast(success);
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail ?? "Action failed.", "error");
    }
  }

  const submit = (id: number) => act(() => api.post(`/leave/requests/${id}/submit`), "Request submitted.");
  const cancel = (id: number) => act(() => api.post(`/leave/requests/${id}/cancel`), "Request cancelled.");
  const removeDraft = (id: number) => act(() => api.delete(`/leave/requests/${id}`), "Draft deleted.");
  const decide = (id: number, decision: "approve" | "reject") =>
    act(
      () => api.post(`/leave/requests/${id}/decide`, { decision, note: decisionNote || null }),
      decision === "approve" ? "Request approved." : "Request rejected.",
    ).then(() => { setDecisionNoteFor(null); setDecisionNote(""); });

  return (
    <div className="space-y-5">
      <BalanceWidget employeeId={employeeId} />

      <TimeOffCredits employeeId={employeeId} employeeActive={employeeActive} />

      <SelfServiceLinks employeeId={employeeId} purpose="leave_request" disabled={!employeeActive} />

      <div className="space-y-2">
        <div className="flex items-center justify-between">
          <Eyebrow>Requests</Eyebrow>
          {employeeActive ? (
            <Link to={`/staff/${employeeId}/leave-request`}>
              <Button icon="plus" variant="primary" size="sm">New request</Button>
            </Link>
          ) : (
            <span className="text-xs text-gray-400">Employee is inactive, so no new requests</span>
          )}
        </div>

        {isLoading ? (
          <div className="py-8 text-center text-sm text-gray-400">Loading…</div>
        ) : requests.length === 0 ? (
          <div className="py-8 text-center text-sm text-gray-400">No leave requests.</div>
        ) : (
          <ul className="space-y-2">
            {requests.map((r) => (
              <li key={r.id} className="border border-gray-200 rounded-lg bg-card px-4 py-3 space-y-1.5">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="w-2 h-2 rounded-full inline-block" style={{ backgroundColor: leaveTypeColor(r.leave_type_code) }} />
                  <span className="text-sm font-medium text-gray-900">{r.leave_type_name}</span>
                  <span className="text-sm text-gray-500">
                    {r.half_day
                      ? <>{formatDate(r.start_date)} · half day</>
                      : <>{formatDate(r.start_date)} → {formatDate(r.end_date)} · {r.workdays_count} workday{Number(r.workdays_count) !== 1 ? "s" : ""}</>}
                  </span>
                  <LeaveStatusBadge status={r.status} />
                  {r.peak_season_conflict && <PeakSeasonBadge />}
                  {r.accrual_shortfall_days && <AccrualShortfallBadge days={r.accrual_shortfall_days} />}
                  {r.is_historic && <HistoricBadge />}
                  {r.self_service_token_id !== null && <SelfServiceBadge />}
                </div>
                {r.reason && <p className="text-xs text-gray-500">{r.reason}</p>}
                {r.decision_note && (
                  <p className="text-xs text-gray-500">Decision note: {r.decision_note}</p>
                )}
                <SignedDocuments employeeId={employeeId} request={r} />

                <div className="flex items-center gap-3 pt-1">
                  {r.status === "draft" && (
                    <>
                      <button onClick={() => submit(r.id)} className="text-xs text-accent-600 font-medium hover:underline">Submit</button>
                      <button onClick={() => removeDraft(r.id)} className="text-xs text-gray-400 hover:text-red-500">Delete draft</button>
                    </>
                  )}
                  {r.status === "submitted" && canDecide && (
                    decisionNoteFor === r.id ? (
                      <span className="flex items-center gap-2 flex-wrap">
                        <Input
                          dense
                          fluid
                          type="text"
                          placeholder="Note (optional)"
                          value={decisionNote}
                          onChange={(e) => setDecisionNote(e.target.value)}
                          className="w-48"
                          autoFocus
                        />
                        <button onClick={() => decide(r.id, "approve")} className="text-xs text-emerald-700 font-medium hover:underline">Approve</button>
                        <button onClick={() => decide(r.id, "reject")} className="text-xs text-red-600 font-medium hover:underline">Reject</button>
                        <button onClick={() => { setDecisionNoteFor(null); setDecisionNote(""); }} className="text-xs text-gray-400">Cancel</button>
                      </span>
                    ) : (
                      <button onClick={() => setDecisionNoteFor(r.id)} className="text-xs text-emerald-700 font-medium hover:underline">
                        Approve / Reject
                      </button>
                    )
                  )}
                  {(r.status === "submitted" || r.status === "approved") && (
                    <button onClick={() => cancel(r.id)} className="text-xs text-gray-400 hover:text-gray-600">
                      {r.status === "approved" ? "Cancel (credit days back)" : "Withdraw"}
                    </button>
                  )}
                  <PrintPdfButton url={`/leave/requests/${r.id}/pdf`} label="Print form" className="ml-auto" />
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
