import { useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { HolidayDay, Tenant, TimeOffCredit, TimeOffCreditList } from "@/lib/types";
import Icon from "@/components/Icon";
import { Button, Eyebrow, Field, Input, Modal, TableWrap, Td, Th } from "@/components/ui";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import { formatDate } from "@/lib/staffFormat";

/** Time-off credits (Session 4h): working a public holiday or Sunday earns paid
 * time off (BCEA s18/s16, flat 1:1 — D22), expiring twelve months later unless
 * edited (contract clause 4.1 — D23). Credits are spent through a normal
 * "Time off in lieu" leave request; this section is the earning side.
 *
 * The occasion is DERIVED from the picked date (Sunday / public holiday), not
 * chosen: offering a dropdown would invite claims the server rejects anyway.
 * A holiday that falls on a Sunday counts as the holiday — s18 is the stronger
 * category.
 */

function isoToday(): string {
  return new Date().toISOString().slice(0, 10);
}

/** worked_on + 12 months, clamped to the target month's last day — mirrors the
 * backend's add_months so the prefilled expiry matches what the API defaults. */
function defaultExpiry(workedOn: string): string {
  const d = new Date(workedOn + "T00:00:00");
  const year = d.getFullYear() + 1;
  const month = d.getMonth();
  const lastDay = new Date(year, month + 1, 0).getDate();
  const day = Math.min(d.getDate(), lastDay);
  return new Date(Date.UTC(year, month, day)).toISOString().slice(0, 10);
}

function daysAgoIso(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() - days);
  return d.toISOString().slice(0, 10);
}

const AMOUNT_PRESETS = [
  { label: "Full day", value: "1" },
  { label: "Half day", value: "0.5" },
] as const;

function RecordCreditDialog({
  employeeId, existing, onClose, onSaved,
}: {
  employeeId: number;
  /** When set, the dialog edits this credit instead of creating one. */
  existing: TimeOffCredit | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const toast = useToast();
  const { user } = useAuth();
  const [workedOn, setWorkedOn] = useState(existing?.worked_on ?? "");
  const [days, setDays] = useState(existing?.days ?? "1");
  const [customDays, setCustomDays] = useState(false);
  const [expiresOn, setExpiresOn] = useState(existing?.expires_on ?? "");
  const [expiryTouched, setExpiryTouched] = useState(existing !== null);
  const [note, setNote] = useState(existing?.note ?? "");
  const [saving, setSaving] = useState(false);

  const redeemed = existing ? Number(existing.redeemed_days) > 0 : false;

  // Twelve months of past holidays cover every date the picker allows.
  const { data: holidays = [] } = useQuery<HolidayDay[]>({
    queryKey: ["credit-dialog-holidays"],
    queryFn: () =>
      api.get("/leave/holidays", { params: { from: daysAgoIso(370), to: isoToday() } })
        .then((r) => r.data),
  });
  const { data: tenants = [] } = useQuery<Tenant[]>({
    queryKey: ["tenants"],
    queryFn: () => api.get("/tenants").then((r) => r.data),
  });
  const workingDays = tenants.find((t) => t.id === user?.default_tenant_id)?.leave_working_days ?? [0, 1, 2, 3, 4];

  const holidayByDate = useMemo(
    () => Object.fromEntries(holidays.map((h) => [h.holiday_date, h.name])),
    [holidays],
  );

  // Derive the occasion from the date; the server re-validates from its own
  // holiday source, this is the live feedback.
  const picked = workedOn ? new Date(workedOn + "T00:00:00") : null;
  const holidayName = workedOn ? holidayByDate[workedOn] : undefined;
  const isSunday = picked ? picked.getDay() === 0 : false;
  const occasion = holidayName ? "public_holiday" : isSunday ? "sunday" : null;
  const inFuture = workedOn > isoToday();
  const sundayIsWorkingDay = occasion === "sunday" && workingDays.includes(6);

  const effectiveExpiry = expiryTouched ? expiresOn : workedOn ? defaultExpiry(workedOn) : "";

  const dateProblem = !workedOn
    ? null
    : inFuture
      ? "Work not yet done cannot be credited; record it on or after the day."
      : !occasion
        ? "Not a public holiday or Sunday; no time-off credit is due for this date."
        : null;

  async function save() {
    setSaving(true);
    try {
      if (existing) {
        const payload: Record<string, unknown> = { expires_on: effectiveExpiry, note: note || null };
        if (!redeemed) {
          payload.worked_on = workedOn;
          payload.occasion = occasion;
          payload.days = days;
        }
        await api.patch(`/leave/credits/${existing.id}`, payload);
        toast("Credit updated.");
      } else {
        await api.post("/leave/credits", {
          employee_id: employeeId,
          worked_on: workedOn,
          occasion,
          days,
          expires_on: effectiveExpiry || null,
          note: note || null,
        });
        toast("Credit recorded.");
      }
      onSaved();
      onClose();
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail ?? "Could not save the credit.", "error");
    } finally {
      setSaving(false);
    }
  }

  const canSave = Boolean(workedOn && occasion && !inFuture && days && effectiveExpiry) && !saving;

  return (
    <Modal
      title={existing ? "Edit time-off credit" : "Record holiday / Sunday work"}
      onClose={onClose}
      footer={
        <>
          <Button variant="ghost" size="sm" onClick={onClose}>Cancel</Button>
          <Button variant="primary" size="sm" onClick={save} disabled={!canSave}>
            {existing ? "Save changes" : "Record credit"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <p className="text-xs text-gray-500">
          A worked public holiday or Sunday earns the same amount of paid time off
          (contract clause 4.1). It expires twelve months after the day worked.
        </p>

        {redeemed && (
          <p className="text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
            This credit has been redeemed against; only the note and expiry are editable.
            Cancel the redeeming request first to change the rest.
          </p>
        )}

        <Field label="Day worked">
          <Input
            type="date"
            value={workedOn}
            max={isoToday()}
            disabled={redeemed}
            onChange={(e) => setWorkedOn(e.target.value)}
          />
        </Field>
        {workedOn && (
          dateProblem ? (
            <p className="text-xs text-red-600">{dateProblem}</p>
          ) : (
            <div className="space-y-1">
              <p className="text-xs text-emerald-700">
                {occasion === "public_holiday" ? <><Icon name="check" inline /> Public holiday: {holidayName}</> : <><Icon name="check" inline /> Sunday</>}
              </p>
              {sundayIsWorkingDay && (
                <p className="text-xs text-amber-700">
                  Sunday is a configured working day for this company; if it was part of the
                  normal roster, no credit may be due (the pay premium is the accountant's side).
                </p>
              )}
            </div>
          )
        )}

        <Field label="Credit earned" hint="Part-day call-outs in quarter steps, at most 1 per worked day.">
          <div className="flex items-center gap-2">
            {AMOUNT_PRESETS.map((p) => (
              <button
                key={p.value}
                type="button"
                disabled={redeemed}
                onClick={() => { setDays(p.value); setCustomDays(false); }}
                className={`text-xs px-3 py-1.5 rounded-lg border disabled:opacity-50 ${
                  !customDays && days === p.value
                    ? "border-accent-500 bg-accent-50 text-accent-900 font-medium"
                    : "border-gray-300 text-gray-600 hover:border-gray-400"
                }`}
              >
                {p.label}
              </button>
            ))}
            <button
              type="button"
              disabled={redeemed}
              onClick={() => setCustomDays(true)}
              className={`text-xs px-3 py-1.5 rounded-lg border disabled:opacity-50 ${
                customDays ? "border-accent-500 bg-accent-50 text-accent-900 font-medium" : "border-gray-300 text-gray-600 hover:border-gray-400"
              }`}
            >
              Custom
            </button>
            {customDays && (
              <Input
                dense
                fluid
                className="w-20"
                type="number"
                step="0.25"
                min="0.25"
                max="1"
                value={days}
                disabled={redeemed}
                onChange={(e) => setDays(e.target.value)}
                aria-label="Days credited"
              />
            )}
          </div>
        </Field>

        <Field
          label="Expires on"
          hint="Prefilled: twelve months after the worked day (clause 4.1). Never less than one month."
        >
          <Input
            type="date"
            value={effectiveExpiry}
            onChange={(e) => { setExpiresOn(e.target.value); setExpiryTouched(true); }}
          />
        </Field>

        <Field label="Note (optional)">
          <Input
            type="text"
            value={note}
            placeholder="e.g. Airbnb turnover cleaning"
            onChange={(e) => setNote(e.target.value)}
          />
        </Field>
      </div>
    </Modal>
  );
}

export default function TimeOffCredits({ employeeId, employeeActive }: { employeeId: number; employeeActive: boolean }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [dialog, setDialog] = useState<"closed" | "create" | TimeOffCredit>("closed");
  // Two-click inline confirm — the project pattern (no window.confirm/alert).
  const [confirmDeleteId, setConfirmDeleteId] = useState<number | null>(null);

  const listKey = ["time-off-credits", employeeId];
  const { data, isLoading } = useQuery<TimeOffCreditList>({
    queryKey: listKey,
    queryFn: () => api.get("/leave/credits", { params: { employee_id: employeeId } }).then((r) => r.data),
  });

  function refresh() {
    qc.invalidateQueries({ queryKey: listKey });
    qc.invalidateQueries({ queryKey: ["leave-balance", employeeId] });
  }

  async function remove(credit: TimeOffCredit) {
    try {
      await api.delete(`/leave/credits/${credit.id}`);
      refresh();
      toast("Credit deleted.");
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail ?? "Could not delete the credit.", "error");
    } finally {
      setConfirmDeleteId(null);
    }
  }

  const summary = data?.summary;

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <Eyebrow>Time-off credits</Eyebrow>
        {employeeActive && (
          <Button type="button" variant="ghost" size="sm" icon="plus"
            onClick={() => setDialog("create")}>
            Record holiday / Sunday work
          </Button>
        )}
      </div>

      {isLoading || !data ? (
        <div className="py-4 text-center text-sm text-gray-400">Loading…</div>
      ) : data.items.length === 0 ? (
        <p className="text-xs text-gray-400 border border-dashed border-gray-200 rounded-lg px-3 py-3">
          No credits yet. Working a public holiday or Sunday earns paid time off;
          record it here, spend it via a "Time off in lieu" request.
        </p>
      ) : (
        <>
          {summary && (
            <p className="text-xs text-gray-500">
              Open <span className="font-medium text-gray-800">{summary.open}</span> of {summary.earned} earned
              {" · "}{summary.redeemed} taken
              {Number(summary.expired) > 0 && <> · <span className="text-red-600">{summary.expired} expired unused</span></>}
              {summary.next_expiry && <> · next expiry {formatDate(summary.next_expiry)}</>}
            </p>
          )}
          <div className="border border-border rounded-lg bg-card overflow-hidden">
            <TableWrap>
              <thead>
                <tr>
                  <Th>Day worked</Th>
                  <Th>Occasion</Th>
                  <Th className="text-right">Credit</Th>
                  <Th className="text-right">Open</Th>
                  <Th>Expires</Th>
                  <Th>Note</Th>
                  <Th />
                </tr>
              </thead>
              <tbody>
                {data.items.map((c) => (
                  <tr key={c.id}>
                    <Td className="whitespace-nowrap text-gray-900">{formatDate(c.worked_on)}</Td>
                    <Td>
                      {c.occasion === "public_holiday" ? (c.holiday_name ?? "Public holiday") : "Sunday"}
                    </Td>
                    <Td className="text-right text-gray-900">{c.days}</Td>
                    <Td className="text-right">
                      {c.expired ? (
                        <span className="text-red-600" title="Expired with days unused">{c.remaining_days} <Icon name="close" inline /></span>
                      ) : (
                        <span className={Number(c.remaining_days) === 0 ? "text-gray-400" : "text-emerald-700 font-medium"}>
                          {c.remaining_days}
                        </span>
                      )}
                    </Td>
                    <Td className="whitespace-nowrap">
                      <span className={c.expired ? "text-red-600" : undefined}>{formatDate(c.expires_on)}</span>
                    </Td>
                    <Td className="max-w-[180px]" title={c.note ?? undefined}>
                      <span className="block truncate text-gray-500">{c.note ?? ""}</span>
                    </Td>
                    <Td className="text-right whitespace-nowrap">
                      {confirmDeleteId === c.id ? (
                        <>
                          <Button variant="danger" size="sm" className="mr-2" onClick={() => remove(c)}>Really delete?</Button>
                          <Button variant="ghost" size="sm" onClick={() => setConfirmDeleteId(null)}>Keep</Button>
                        </>
                      ) : (
                        <>
                          <Button variant="ghost" size="sm" className="mr-2" onClick={() => setDialog(c)}>Edit</Button>
                          <Button variant="danger-ghost" size="sm" onClick={() => setConfirmDeleteId(c.id)}>Delete</Button>
                        </>
                      )}
                    </Td>
                  </tr>
                ))}
              </tbody>
            </TableWrap>
          </div>
        </>
      )}

      {dialog !== "closed" && (
        <RecordCreditDialog
          employeeId={employeeId}
          existing={dialog === "create" ? null : dialog}
          onClose={() => setDialog("closed")}
          onSaved={refresh}
        />
      )}
    </div>
  );
}
