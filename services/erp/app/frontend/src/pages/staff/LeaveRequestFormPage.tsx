import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Employee, LeaveBalance, LeaveRequest, LeaveType, PeakSeason } from "@/lib/types";
import Icon from "@/components/Icon";
import { Button, Card, FLAT_ON_PHONE, Field, Input, PageHeader, Select, Textarea, cx } from "@/components/ui";
import { useToast } from "@/components/Toast";
import { formatDate } from "@/lib/staffFormat";
import OneDriveLinkField from "@/components/OneDriveLinkField";

// Client-side workday ESTIMATE for the live preview: weekend days are excluded
// (Mon–Fri assumption), public holidays and per-tenant weekend config are NOT —
// the server computes the authoritative count on save (utils/workdays.py).
function estimateWorkdays(startIso: string, endIso: string): number | null {
  if (!startIso || !endIso) return null;
  const start = new Date(startIso);
  const end = new Date(endIso);
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime()) || end < start) return null;
  let count = 0;
  const d = new Date(start);
  let guard = 0;
  while (d <= end && guard < 400) {
    const dow = d.getDay(); // 0=Sun .. 6=Sat
    if (dow !== 0 && dow !== 6) count++;
    d.setDate(d.getDate() + 1);
    guard++;
  }
  return count;
}

// Does any day of [start, end] fall into the (possibly year-wrapping) month/day
// window of a peak season?
function rangeHitsSeason(startIso: string, endIso: string, s: PeakSeason): boolean {
  const start = new Date(startIso);
  const end = new Date(endIso);
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime()) || end < start) return false;
  const from = s.start_month * 100 + s.start_day;
  const to = s.end_month * 100 + s.end_day;
  const d = new Date(start);
  let guard = 0;
  while (d <= end && guard < 400) {
    const md = (d.getMonth() + 1) * 100 + d.getDate();
    const inside = from <= to ? md >= from && md <= to : md >= from || md <= to;
    if (inside) return true;
    d.setDate(d.getDate() + 1);
    guard++;
  }
  return false;
}

export default function LeaveRequestFormPage() {
  const { id } = useParams<{ id: string }>();
  const employeeId = Number(id);
  const navigate = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();

  const [leaveTypeId, setLeaveTypeId] = useState<number | null>(null);
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [halfDay, setHalfDay] = useState(false);
  const [reason, setReason] = useState("");
  const [historic, setHistoric] = useState(false);
  const [documentUrl, setDocumentUrl] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const { data: employee } = useQuery<Employee>({
    queryKey: ["employee", id],
    queryFn: () => api.get(`/staff/employees/${employeeId}`).then((r) => r.data),
  });

  const { data: types = [] } = useQuery<LeaveType[]>({
    queryKey: ["leave-types"],
    queryFn: () => api.get("/leave/types").then((r) => r.data),
  });

  // Ask for the balance AS OF the first day of the request, not for a year:
  // which cycle applies depends on the date, and so do the BCEA gates (sick's
  // 1/26 cap, family's 4-month wait). This is what the backend will check
  // against on submit, so the preview matches the decision.
  const balanceAsOf = startDate || new Date().toISOString().slice(0, 10);
  const { data: balance } = useQuery<LeaveBalance>({
    queryKey: ["leave-balance", employeeId, balanceAsOf],
    queryFn: () => api.get(`/leave/employees/${employeeId}/balance`, { params: { as_of: balanceAsOf } }).then((r) => r.data),
  });

  const { data: seasons = [] } = useQuery<PeakSeason[]>({
    queryKey: ["peak-seasons"],
    queryFn: () => api.get("/leave/peak-seasons").then((r) => r.data),
  });

  const { data: existingRequests = [] } = useQuery<LeaveRequest[]>({
    queryKey: ["leave-requests", employeeId],
    queryFn: () => api.get("/leave/requests", { params: { employee_id: employeeId } }).then((r) => r.data),
  });

  const selectedType = types.find((t) => t.id === leaveTypeId) ?? null;
  // 4h: half days exist to spend fractional credits — lieu-only, single-day.
  const creditBased = selectedType?.accrual_mode === "credit_based";
  const effectiveHalfDay = halfDay && creditBased;
  const estimate = useMemo(
    () => (effectiveHalfDay ? 0.5 : estimateWorkdays(startDate, endDate)),
    [startDate, endDate, effectiveHalfDay],
  );
  const balanceItem = selectedType
    ? balance?.items.find((i) => i.leave_type_id === selectedType.id) ?? null
    : null;
  const remaining = balanceItem?.remaining_days !== null && balanceItem?.remaining_days !== undefined
    ? Number(balanceItem.remaining_days)
    : null;

  const peakHit = useMemo(() => {
    if (!selectedType || !startDate || !endDate) return null;
    return seasons.find(
      (s) => s.block_types.includes(selectedType.code) && rangeHitsSeason(startDate, endDate, s),
    ) ?? null;
  }, [selectedType, startDate, endDate, seasons]);

  const overlaps = useMemo(() => {
    if (!startDate || !endDate) return [];
    return existingRequests.filter(
      (r) =>
        (r.status === "submitted" || r.status === "approved") &&
        r.start_date <= endDate &&
        r.end_date >= startDate,
    );
  }, [existingRequests, startDate, endDate]);

  const formValid = leaveTypeId !== null && !!startDate &&
    (effectiveHalfDay || (!!endDate && endDate >= startDate));

  async function save(mode: "draft" | "submit") {
    if (!formValid) return;
    setSaving(true);
    setError(null);
    try {
      await api.post("/leave/requests", {
        employee_id: employeeId,
        leave_type_id: leaveTypeId,
        start_date: startDate,
        end_date: effectiveHalfDay ? startDate : endDate,
        half_day: effectiveHalfDay,
        reason: reason || null,
        document_url: historic && documentUrl ? documentUrl : null,
        submit: mode === "submit" && !historic,
        record_as_approved: historic,
      });
      qc.invalidateQueries({ queryKey: ["leave-requests", employeeId] });
      qc.invalidateQueries({ queryKey: ["leave-balance", employeeId] });
      qc.invalidateQueries({ queryKey: ["absences"] });
      toast(
        historic
          ? "Historic leave recorded as approved."
          : mode === "submit" ? "Leave request submitted." : "Draft saved.",
      );
      navigate(`/staff/${employeeId}?tab=leave`);
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "Could not save the request.");
    } finally {
      setSaving(false);
    }
  }

  const name = employee ? `${employee.first_name} ${employee.last_name}` : "…";

  return (
    <div className="max-w-2xl space-y-4">
      {/* Session 23-B (D155): the title moved out of the card and into
          `PageHeader`, which is now the app's only header bar — it carries the
          notification bell and the `?`, so a screen without one has no way to
          reach either. This page was one of six that hand-rolled an <h1>. */}
      <PageHeader title={`New leave request, ${name}`} />

      {/* Breadcrumb */}
      <nav className="flex items-center gap-2 text-sm text-gray-400 max-md:hidden">
        <Link to="/staff" className="hover:text-gray-700 hover:underline">Staff</Link>
        <span>/</span>
        <Link to={`/staff/${employeeId}?tab=leave`} className="hover:text-gray-700 hover:underline">{name}</Link>
        <span>/</span>
        <span className="text-gray-700">New leave request</span>
      </nav>

      <Card className={cx("p-6 space-y-5", FLAT_ON_PHONE)}>
        <div className="grid grid-cols-2 gap-4">
          <Field label="Leave type *" className="col-span-2">
            <Select
              value={leaveTypeId ?? ""}
              onChange={(e) => setLeaveTypeId(e.target.value ? Number(e.target.value) : null)}
            >
              <option value="">Select a type…</option>
              {types.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name_display}
                  {t.accrual_mode === "untracked" ? " (untracked)" : t.accrual_mode === "credit_based" ? " (spends earned credits)" : ""}
                </option>
              ))}
            </Select>
            {types.length === 0 && (
              <p className="text-xs text-orange-700 mt-1">
                No leave types configured for this company yet; an admin can add them under Settings → Company.
              </p>
            )}
          </Field>
          <Field label="First day *">
            <Input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
          </Field>
          <Field label="Last day (inclusive) *">
            <Input
              type="date"
              value={effectiveHalfDay ? startDate : endDate}
              min={startDate || undefined}
              disabled={effectiveHalfDay}
              onChange={(e) => setEndDate(e.target.value)}
            />
          </Field>
          {creditBased && (
            <div className="col-span-2">
              <label className="flex items-center gap-2 text-xs text-gray-600 cursor-pointer select-none">
                <input type="checkbox" checked={halfDay} onChange={(e) => setHalfDay(e.target.checked)} />
                Half day only (spends 0.5 of a credit, e.g. earned from a part-day call-out)
              </label>
            </div>
          )}
          <Field label="Reason" className="col-span-2">
            <Textarea rows={2} value={reason} onChange={(e) => setReason(e.target.value)} />
          </Field>
        </div>

        {/* Live balance preview */}
        {selectedType && (
          <div className="rounded-lg border border-gray-200 bg-gray-50 px-4 py-3 space-y-1 text-sm">
            {balance?.quota_exempt ? (
              <p className="text-gray-600">
                {name} is quota-exempt (casual/contractor); this absence is recorded for documentation only.
              </p>
            ) : selectedType.accrual_mode === "untracked" ? (
              <p className="text-gray-600">{selectedType.name_display} has no quota; nothing to check against.</p>
            ) : creditBased && remaining !== null ? (
              <>
                <p className="text-gray-700">
                  Open credits usable from {formatDate(balanceAsOf)}: <span className="font-semibold">{remaining} day{remaining !== 1 ? "s" : ""}</span>
                  {estimate !== null && (
                    <>
                      {" · "}After this request: <span className={`font-semibold ${remaining - estimate < 0 ? "text-red-600" : ""}`}>
                        {(remaining - estimate).toFixed(remaining % 1 === 0 && estimate % 1 === 0 ? 0 : 2)} days
                      </span>
                    </>
                  )}
                </p>
                <p className="text-xs text-gray-400">
                  Earned by working public holidays/Sundays; captured in the Time-off credits
                  section of the leave tab. Approval debits the credits closest to expiry first.
                </p>
                {estimate !== null && remaining - estimate < 0 && !historic && (
                  <p className="text-xs text-red-600">Not enough open credits; submitting will be rejected.</p>
                )}
              </>
            ) : remaining !== null ? (
              <>
                <p className="text-gray-700">
                  Available on {formatDate(balanceAsOf)}: <span className="font-semibold">{remaining} days</span>
                  {estimate !== null && (
                    <>
                      {" · "}After this request: <span className={`font-semibold ${remaining - estimate < 0 ? "text-red-600" : ""}`}>
                        ≈ {(remaining - estimate).toFixed(estimate % 1 === 0 && remaining % 1 === 0 ? 0 : 2)} days
                      </span>
                    </>
                  )}
                </p>
                {estimate !== null && (
                  <p className="text-xs text-gray-400">
                    ≈ {estimate} working day{estimate !== 1 ? "s" : ""} (Mon to Fri estimate; public holidays and this company's
                    weekend configuration are applied by the server on save).
                  </p>
                )}
                {remaining !== null && estimate !== null && remaining - estimate < 0 && !historic && (
                  <p className="text-xs text-red-600">This would exceed the quota; submitting will be rejected.</p>
                )}
              </>
            ) : null}
          </div>
        )}

        {/* Warnings */}
        {peakHit && (
          <p className="text-xs text-orange-800 bg-orange-50 border border-orange-200 rounded-lg px-3 py-2">
            <Icon name="warning" inline /> This range falls into the peak season “{peakHit.name_display}”; it can still be submitted and approved
            case-by-case, but it will carry a peak-season flag.
          </p>
        )}
        {overlaps.length > 0 && (
          <div className="text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2 space-y-1">
            <p><Icon name="warning" inline /> Overlaps an existing request; submitting will be blocked:</p>
            {overlaps.map((r) => (
              <p key={r.id}>· {r.leave_type_name}, {formatDate(r.start_date)} → {formatDate(r.end_date)} ({r.status})</p>
            ))}
          </div>
        )}

        {/* Historic backfill */}
        <div className="space-y-2 pt-2 border-t border-gray-100">
          <label className="flex items-center gap-2 text-xs text-gray-500 cursor-pointer select-none">
            <input type="checkbox" checked={historic} onChange={(e) => setHistoric(e.target.checked)} />
            Historic backfill; record directly as approved (pre-system leave sheet)
          </label>
          {historic && (
            <OneDriveLinkField
              placeholder="Link to the signed sheet (OneDrive/scan, optional)"
              value={documentUrl}
              onChange={setDocumentUrl}
            />
          )}
        </div>

        {error && <p className="text-xs text-red-600 bg-red-50 rounded px-3 py-2">{error}</p>}

        <div className="flex items-center justify-end gap-2 pt-2 border-t border-gray-100">
          <Link
            to={`/staff/${employeeId}?tab=leave`}
            className="inline-flex items-center text-sm text-gray-500 hover:text-gray-700 px-2 py-1.5"
          >
            Cancel
          </Link>
          {historic ? (
            <Button variant="primary" onClick={() => save("submit")} disabled={saving || !formValid}>
              {saving ? "Saving…" : "Record as approved"}
            </Button>
          ) : (
            <>
              <Button onClick={() => save("draft")} disabled={saving || !formValid}>
                Save as draft
              </Button>
              <Button variant="primary" onClick={() => save("submit")} disabled={saving || !formValid}>
                {saving ? "Saving…" : "Submit request"}
              </Button>
            </>
          )}
        </div>
      </Card>
    </div>
  );
}
