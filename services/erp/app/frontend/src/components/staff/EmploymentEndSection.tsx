import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Employee, EmployeeDocument, FinalLeave } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { Field as ViewField, SectionHeading } from "@/components/DetailPrimitives";
import OneDriveLinkField from "@/components/OneDriveLinkField";
import { Button, Field, Input, Modal, Select } from "@/components/ui";
import { formatDate, TERMINATION_REASONS, TERMINATION_REASON_LABELS } from "@/lib/staffFormat";

// END-EMP-1. Two dates, because somebody can be released from work today and
// stay employed, and paid, until the end of next month. Pay in Profit and loss,
// the certificate of service and the leave balance all follow the second one.

function errorText(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}

function days(value: string | null): string {
  return String(Number(value ?? 0));
}

function FinalLeaveNote({ employeeId, endDate }: { employeeId: number; endDate: string }) {
  const { data, isError } = useQuery<FinalLeave>({
    queryKey: ["final-leave", employeeId, endDate],
    queryFn: () =>
      api.get(`/staff/employees/${employeeId}/final-leave`, { params: { end_date: endDate } }).then((r) => r.data),
    enabled: Boolean(endDate),
  });
  if (isError) return <p className="text-xs text-red-700">Could not work out the remaining leave.</p>;
  if (!data) return null;
  if (!data.applies) {
    return <p className="text-xs text-gray-500">No annual leave quota applies to this employee.</p>;
  }
  const left = Number(data.outstanding_days);
  return (
    <div className="border border-border rounded-lg p-3 bg-card-raised space-y-1">
      <p className="text-sm font-medium text-gray-800">
        {left < 0
          ? `${days(String(-left))} days of annual leave taken beyond what was earned`
          : `${days(data.outstanding_days)} days of annual leave left on the last day`}
      </p>
      <p className="text-xs text-gray-500">
        Earned {days(data.earned_days)} of {days(data.entitled_days)} days since {formatDate(data.cycle_start)}
        {Number(data.carry_over_days) !== 0 && `, plus ${days(data.carry_over_days)} carried over`}
        , minus {days(data.used_days)} taken. Unused days from earlier leave years are not included.
        Confirm the payout with your accountant.
      </p>
      {data.approved_after_end > 0 && (
        <p className="text-xs text-amber-700">
          {data.approved_after_end === 1 ? "One approved leave request reaches" : `${data.approved_after_end} approved leave requests reach`}
          {" "}past the end of employment and counts as taken here. Cancel on the Leave tab what will not be taken.
        </p>
      )}
    </div>
  );
}

function EndEmploymentDialog({ employee, onClose }: { employee: Employee; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [lastDay, setLastDay] = useState(employee.last_working_day ?? "");
  const [endDate, setEndDate] = useState(employee.employment_end_date ?? "");
  const [reason, setReason] = useState<string>(employee.termination_reason ?? "");
  const [documentUrl, setDocumentUrl] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const wrongOrder = Boolean(lastDay && endDate && lastDay > endDate);

  async function save() {
    setSaving(true);
    setError(null);
    try {
      const { data } = await api.put<Employee>(`/staff/employees/${employee.id}/employment-end`, {
        last_working_day: lastDay,
        employment_end_date: endDate,
        reason,
        document_url: documentUrl || null,
      });
      refreshEmployee(qc, employee.id);
      toast(data.is_active
        ? `Saved. The record turns inactive after ${formatDate(endDate)}.`
        : "Saved. The record is inactive.");
      onClose();
    } catch (err) {
      setError(errorText(err, "Could not save. Check the dates and try again."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      title="End employment"
      onClose={onClose}
      dismissOnBackdrop={false}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={save} disabled={saving || !lastDay || !endDate || !reason || wrongOrder}>
            {saving ? "Saving…" : "Save"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <Field label="Last working day *">
            <Input type="date" value={lastDay} onChange={(e) => setLastDay(e.target.value)} />
          </Field>
          <Field label="Employment ends *">
            <Input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} />
          </Field>
        </div>
        <p className="text-xs text-gray-500">
          Pay runs up to and including the day the employment ends. That date also goes on the
          certificate of service.
        </p>
        {wrongOrder && (
          <p className="text-xs text-red-700">The last working day cannot be after the end of employment.</p>
        )}
        <Field label="Reason *">
          <Select value={reason} onChange={(e) => setReason(e.target.value)}>
            <option value="">Choose a reason</option>
            {TERMINATION_REASONS.map((r) => (
              <option key={r} value={r}>{TERMINATION_REASON_LABELS[r]}</option>
            ))}
          </Select>
        </Field>
        <Field label="Signed agreement or letter (optional, OneDrive)">
          <OneDriveLinkField value={documentUrl} onChange={setDocumentUrl} />
        </Field>
        {endDate && !wrongOrder && <FinalLeaveNote employeeId={employee.id} endDate={endDate} />}
        {error && <p className="text-sm text-red-700">{error}</p>}
      </div>
    </Modal>
  );
}

function refreshEmployee(qc: ReturnType<typeof useQueryClient>, id: number) {
  // The detail page keys by the URL parameter (a string), the rest by number.
  qc.invalidateQueries({ queryKey: ["employee", String(id)] });
  qc.invalidateQueries({ queryKey: ["employees"] });
  qc.invalidateQueries({ queryKey: ["employee-documents", id] });
  qc.invalidateQueries({ queryKey: ["powc-prefill", id] });
}

/** The recorded end on the Master Data tab. Renders nothing while there is none. */
export function EmploymentEndCard({ employee }: { employee: Employee }) {
  const { can } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const [confirmUndo, setConfirmUndo] = useState(false);
  const { data: documents = [] } = useQuery<EmployeeDocument[]>({
    queryKey: ["employee-documents", employee.id],
    queryFn: () => api.get(`/staff/employees/${employee.id}/documents`).then((r) => r.data),
    enabled: Boolean(employee.employment_end_date),
  });
  if (!employee.employment_end_date) return null;
  const papers = documents.filter((d) => d.doc_type === "termination" && d.external_url);

  async function undo() {
    try {
      await api.delete(`/staff/employees/${employee.id}/employment-end`);
      refreshEmployee(qc, employee.id);
      toast("End of employment removed. The record is active.");
    } catch (err) {
      toast(errorText(err, "Could not undo this."), "error");
    } finally {
      setConfirmUndo(false);
    }
  }

  return (
    <div className="space-y-3">
      <SectionHeading title="End of employment" />
      <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
        <ViewField label="Last working day" value={formatDate(employee.last_working_day)} />
        <ViewField label="Employment ends" value={formatDate(employee.employment_end_date)} />
        <ViewField
          label="Reason"
          value={employee.termination_reason
            ? TERMINATION_REASON_LABELS[employee.termination_reason] ?? employee.termination_reason
            : null}
        />
        {papers.length > 0 && (
          <div>
            <dt className="text-xs text-gray-400 uppercase tracking-wide">Agreement or letter</dt>
            {papers.map((d) => (
              <dd key={d.id}>
                <a href={d.external_url ?? undefined} target="_blank" rel="noreferrer" className="text-sm text-accent-500 hover:underline">
                  {d.filename} <Icon name="external" inline />
                </a>
              </dd>
            ))}
          </div>
        )}
      </dl>
      <FinalLeaveNote employeeId={employee.id} endDate={employee.employment_end_date} />
      {employee.user_account_id !== null && (
        <p className="text-xs text-amber-700">
          This person has a login. It stays active until an admin deactivates it under Settings, Users.
        </p>
      )}
      {can("staff", "manage") && (
        <div className="flex items-center gap-2 flex-wrap">
          <Button size="sm" onClick={() => setEditing(true)}>Change</Button>
          {confirmUndo ? (
            <>
              <span className="text-xs text-gray-500">Remove the dates and set the record active?</span>
              <Button size="sm" onClick={undo}>Confirm</Button>
              <Button variant="ghost" size="sm" onClick={() => setConfirmUndo(false)}>Cancel</Button>
            </>
          ) : (
            <Button variant="ghost" size="sm" onClick={() => setConfirmUndo(true)}>Undo…</Button>
          )}
        </div>
      )}
      {editing && <EndEmploymentDialog employee={employee} onClose={() => setEditing(false)} />}
    </div>
  );
}

/** The way in, from "Other actions" at the foot of the page. */
export function EndEmploymentButton({ employee }: { employee: Employee }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button size="sm" onClick={() => setOpen(true)}>End employment…</Button>
      {open && <EndEmploymentDialog employee={employee} onClose={() => setOpen(false)} />}
    </>
  );
}
