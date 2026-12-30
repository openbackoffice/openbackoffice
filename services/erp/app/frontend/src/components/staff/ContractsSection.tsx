import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { ContractType, Employee, EmploymentContract, RatePreview } from "@/lib/types";
import Icon from "@/components/Icon";
import { Badge, Button, EmptyState, Field, Input, Select, Textarea } from "@/components/ui";
import { useToast } from "@/components/Toast";
import { PrintPdfButton } from "@/components/PrintPdfButton";
import { SectionHeading } from "@/components/DetailPrimitives";
import { fetchBlob, formatDate } from "@/lib/staffFormat";
import { formatWithSign } from "@/lib/regional";
import { useActiveCompany } from "@/lib/jurisdiction";
import OneDriveLinkField from "@/components/OneDriveLinkField";

// Versioned contract chain (Session 4a): a raise or extension is a NEW version
// that supersedes the previous one — that chain IS the salary history.
//
// The rate row is bidirectional (the operator’s testing round, 2026-07-17): type any one of
// monthly / hourly / daily and the other two follow, computed by the backend from the
// employee's hours-per-day and days-per-week. Both are shown and editable here so the
// "35 hours in a day" mistake (hourly 13.19 next to daily 461.54) is visible instead of
// silent.

const DEFAULT_SUMMER = "08:00 - 16:00, Monday to Friday";
const DEFAULT_WINTER = "08:30 - 16:30, Monday to Friday";

type RateBasis = "" | "monthly" | "hourly" | "daily";

interface RateForm {
  start_date: string;
  end_date: string;
  contract_type: ContractType;
  reports_to: string;
  department: string;
  duties: string;
  summer_hours: string;
  winter_hours: string;
  thirteenth_cheque_eligible: boolean;
  salary_amount: string;
  hourly_rate: string;
  daily_rate: string;
  hours_per_day: string;
  days_per_week: string;
  rate_basis: RateBasis;   // which of the three the user last typed = the authoritative one
  content_pdf_path: string;
}

const EMPTY_FORM: RateForm = {
  start_date: "", end_date: "", contract_type: "indefinite", reports_to: "", department: "",
  duties: "", summer_hours: "", winter_hours: "", thirteenth_cheque_eligible: false,
  salary_amount: "", hourly_rate: "", daily_rate: "", hours_per_day: "", days_per_week: "",
  rate_basis: "", content_pdf_path: "",
};

// A new version starts from what we already know about the person: salary and start
// date carried over from the employee (editable), hours pre-filled with the standard.
function formForNew(employee: Employee): RateForm {
  return {
    ...EMPTY_FORM,
    start_date: employee.hire_date ?? "",
    salary_amount: employee.salary_amount ?? "",
    rate_basis: employee.salary_amount ? "monthly" : "",
    // Fall back to the company standard (7h, 5 days) so the calculation works
    // immediately and the numbers are visible and editable — the old system did the
    // same. Empty here would silently disable the calc.
    hours_per_day: employee.working_hours_per_day ?? "7",
    days_per_week: employee.working_days_per_week != null ? String(employee.working_days_per_week) : "5",
    summer_hours: DEFAULT_SUMMER,
    winter_hours: DEFAULT_WINTER,
  };
}

// Editing an existing draft: contract fields from the contract, calc inputs
// (hours/days) from the employee, since the contract does not store those.
function formForEdit(c: EmploymentContract, employee: Employee): RateForm {
  return {
    start_date: c.start_date,
    end_date: c.end_date ?? "",
    contract_type: c.contract_type,
    reports_to: c.reports_to ?? "",
    department: c.department ?? "",
    duties: c.duties.join("\n"),
    summer_hours: c.summer_hours ?? "",
    winter_hours: c.winter_hours ?? "",
    thirteenth_cheque_eligible: c.thirteenth_cheque_eligible,
    salary_amount: c.salary_amount ?? "",
    hourly_rate: c.hourly_rate ?? "",
    daily_rate: c.daily_rate ?? "",
    hours_per_day: employee.working_hours_per_day ?? "7",
    days_per_week: employee.working_days_per_week != null ? String(employee.working_days_per_week) : "5",
    rate_basis: c.salary_amount ? "monthly" : c.hourly_rate ? "hourly" : c.daily_rate ? "daily" : "",
    content_pdf_path: c.content_pdf_path ?? "",
  };
}

export default function ContractsSection({ employee }: { employee: Employee }) {
  // NI-4: the contract PDF cites a country's labour law, so it exists only
  // under a jurisdiction; the versions themselves are kept for every company.
  const { jurisdiction, currency } = useActiveCompany();
  const employeeId = employee.id;
  const qc = useQueryClient();
  const toast = useToast();
  const [adding, setAdding] = useState(false);
  // Which UNSIGNED version is being corrected (null = creating a new one). Editing is
  // for filling in gaps on a draft — a signed contract is frozen and the backend 409s.
  const [editingId, setEditingId] = useState<number | null>(null);
  const [form, setForm] = useState<RateForm>(EMPTY_FORM);
  const [saving, setSaving] = useState(false);

  const key = ["employee-contracts", employeeId];
  const { data: contracts = [] } = useQuery<EmploymentContract[]>({
    queryKey: key,
    queryFn: () => api.get(`/staff/employees/${employeeId}/contracts`).then((r) => r.data),
  });

  const formOpen = adding || editingId !== null;
  const isFixedTerm = form.contract_type === "fixed_term";

  // The authoritative rate is whichever field was typed last; the other two are
  // derived. `basisAmount` is that field's current value.
  const basisAmount =
    form.rate_basis === "monthly" ? form.salary_amount :
    form.rate_basis === "hourly" ? form.hourly_rate :
    form.rate_basis === "daily" ? form.daily_rate : "";

  const wantsPreview =
    formOpen && form.rate_basis !== "" &&
    Number(basisAmount) > 0 && Number(form.hours_per_day) > 0 && Number(form.days_per_week) > 0;

  const { data: preview } = useQuery<RatePreview>({
    queryKey: ["rate-preview", employeeId, form.rate_basis, basisAmount, form.hours_per_day, form.days_per_week],
    queryFn: () =>
      api.get(`/staff/employees/${employeeId}/rate-preview`, {
        params: {
          basis: form.rate_basis,
          amount: basisAmount,
          hours_per_day: form.hours_per_day,
          days_per_week: form.days_per_week,
        },
      }).then((r) => r.data),
    enabled: wantsPreview,
  });

  // Display values: the basis field shows what was typed; the other two show the
  // computed result. No derived value is stored in form state, so there is no
  // recompute loop — only the three values that get saved are read from here.
  const rates = {
    monthly: form.rate_basis === "monthly" ? form.salary_amount : (preview?.monthly ?? ""),
    hourly: form.rate_basis === "hourly" ? form.hourly_rate : (preview?.hourly ?? ""),
    daily: form.rate_basis === "daily" ? form.daily_rate : (preview?.daily ?? ""),
  };

  function set<K extends keyof RateForm>(k: K, v: RateForm[K]) {
    setForm((f) => ({ ...f, [k]: v }));
  }
  // Editing a rate field makes it the authoritative one.
  function setRate(field: "salary_amount" | "hourly_rate" | "daily_rate", basis: RateBasis, v: string) {
    setForm((f) => ({ ...f, [field]: v, rate_basis: basis }));
  }

  const canSave = Boolean(form.start_date) && (!isFixedTerm || Boolean(form.end_date));

  function closeForm() {
    setAdding(false);
    setEditingId(null);
    setForm(EMPTY_FORM);
  }

  async function save() {
    setSaving(true);
    const hoursChanged = (form.hours_per_day || null) !== (employee.working_hours_per_day ?? null);
    const daysChanged = (form.days_per_week ? Number(form.days_per_week) : null) !== (employee.working_days_per_week ?? null);
    const contractPayload = {
      start_date: form.start_date,
      // An indefinite contract must not carry an end date — sending one is a 400.
      end_date: isFixedTerm ? form.end_date : null,
      contract_type: form.contract_type,
      reports_to: form.reports_to || null,
      department: form.department || null,
      duties: form.duties.split("\n").map((d) => d.trim()).filter(Boolean),
      summer_hours: form.summer_hours || null,
      winter_hours: form.winter_hours || null,
      thirteenth_cheque_eligible: form.thirteenth_cheque_eligible,
      // All three saved together (the form computed them), so the contract PDF and
      // the information form print the same numbers.
      salary_amount: rates.monthly || null,
      hourly_rate: rates.hourly || null,
      daily_rate: rates.daily || null,
      content_pdf_path: form.content_pdf_path || null,
    };
    try {
      // Hours/days belong on the EMPLOYEE (the info form reads them too). If they were
      // edited here, persist them there so the two documents can't disagree.
      if (hoursChanged || daysChanged) {
        await api.put(`/staff/employees/${employeeId}`, {
          working_hours_per_day: form.hours_per_day || null,
          working_days_per_week: form.days_per_week ? Number(form.days_per_week) : null,
        });
        qc.invalidateQueries({ queryKey: ["employee", String(employeeId)] });
      }
      if (editingId !== null) {
        await api.put(`/staff/employees/${employeeId}/contracts/${editingId}`, contractPayload);
      } else {
        await api.post(`/staff/employees/${employeeId}/contracts`, contractPayload);
      }
      qc.invalidateQueries({ queryKey: key });
      toast(editingId !== null ? "Contract updated." : "Contract version added.");
      closeForm();
    } catch (e: any) {
      toast(e?.response?.data?.detail ?? "Could not save the contract version.", "error");
    } finally {
      setSaving(false);
    }
  }

  async function openContractPdf(c: EmploymentContract) {
    try {
      await fetchBlob(`/staff/employees/${employeeId}/contracts/${c.id}/pdf`, { open: true });
    } catch {
      toast("Could not open the contract PDF.", "error");
    }
  }

  const sorted = [...contracts].sort((a, b) => b.version - a.version);

  function compensation(c: EmploymentContract): string {
    const parts = [
      c.salary_amount && `${formatWithSign(c.salary_amount, currency)}/month`,
      c.hourly_rate && `${formatWithSign(c.hourly_rate, currency)}/hour`,
      c.daily_rate && `${formatWithSign(c.daily_rate, currency)}/day`,
    ].filter(Boolean);
    return parts.join(" · ");
  }

  return (
    <div className="space-y-2">
      <SectionHeading title="Contract history" />
      {sorted.length === 0 && !adding && (
        <EmptyState
          compact
          title="No contract versions yet."
          hint="Recording one here is what the employment contract PDF renders from."
        />
      )}
      {sorted.map((c) => (
        <div key={c.id} className={`px-3 py-2 rounded-lg text-xs ${c.superseded_by_id === null ? "bg-accent-50 border border-accent-200" : "bg-gray-50"}`}>
          <div className="flex items-center gap-2 flex-wrap">
            <span className="font-semibold text-gray-700">v{c.version}</span>
            {c.superseded_by_id === null && <Badge tone="accent">Current</Badge>}
            <Badge tone="neutral">
              {c.contract_type === "fixed_term" ? "Fixed term" : "Indefinite"}
            </Badge>
            <span className="text-gray-500">
              {formatDate(c.start_date)}{c.end_date ? ` → ${formatDate(c.end_date)}` : " → open-ended"}
            </span>
            <span className="text-gray-700 ml-auto">{compensation(c)}</span>
          </div>
          <p className="text-gray-400 mt-1 flex flex-wrap gap-x-2">
            {/* Not a plain <a href>: the endpoint needs the Bearer token, which a
                normal link does not send (fetchBlob is the house pattern). */}
            {jurisdiction && (
              <>
                <button onClick={() => openContractPdf(c)} className="text-accent-500 hover:underline">
                  Contract PDF <Icon name="external" inline />
                </button>
                <PrintPdfButton
                  url={`/staff/employees/${employeeId}/contracts/${c.id}/pdf`}
                  label=""
                  title="Print the contract"
                />
              </>
            )}
            {/* Only a draft can be corrected: unsigned and still the current version. */}
            {c.signed_at === null && c.superseded_by_id === null && (
              <>
                ·{" "}
                <button
                  onClick={() => { setAdding(false); setEditingId(c.id); setForm(formForEdit(c, employee)); }}
                  className="text-accent-500 hover:underline"
                >
                  Edit
                </button>
              </>
            )}
            {c.thirteenth_cheque_eligible && <span>· 13th cheque clause included</span>}
            {c.signed_at && <span>· Signed {formatDate(c.signed_at)}</span>}
            {c.content_pdf_path && (
              <>· <a href={c.content_pdf_path} target="_blank" rel="noreferrer" className="text-accent-500 hover:underline">Signed copy <Icon name="external" inline /></a></>
            )}
          </p>
        </div>
      ))}

      {formOpen ? (
        <div className="border border-border rounded-lg p-3 space-y-3 bg-card">
          {editingId !== null && (
            <p className="text-xs text-gray-500">
              Correcting an unsigned version; filling in gaps, not a change of terms.
              Once it is signed, a change means a new version.
            </p>
          )}
          <div className="grid grid-cols-2 gap-3">
            <Field label="Contract type *">
              <Select value={form.contract_type} onChange={(e) => set("contract_type", e.target.value as ContractType)}>
                <option value="indefinite">Indefinite, until terminated</option>
                <option value="fixed_term">Fixed term, expires on a date</option>
              </Select>
            </Field>
            <Field label="Start date *">
              <Input type="date" value={form.start_date} onChange={(e) => set("start_date", e.target.value)} />
            </Field>
            {isFixedTerm && (
              <Field label="End date *">
                <Input type="date" value={form.end_date} onChange={(e) => set("end_date", e.target.value)} />
              </Field>
            )}
            <Field label="Reports to">
              <Input type="text" value={form.reports_to} onChange={(e) => set("reports_to", e.target.value)} />
            </Field>
            <Field label="Department / area">
              <Input type="text" value={form.department} onChange={(e) => set("department", e.target.value)} />
            </Field>
            <Field label="Summer hours (Sep to Apr)">
              <Input type="text" value={form.summer_hours} onChange={(e) => set("summer_hours", e.target.value)} />
            </Field>
            <Field label="Winter hours (May to Aug)">
              <Input type="text" value={form.winter_hours} onChange={(e) => set("winter_hours", e.target.value)} />
            </Field>
          </div>

          <Field label="Duties, one per line (clause 2)">
            <Textarea rows={3} placeholder={"Maintain the garden and grounds\nAssist with guest turnovers"} value={form.duties} onChange={(e) => set("duties", e.target.value)} />
          </Field>

          {/* Rate: type any ONE, the other two follow. Hours/day and days/week feed the
              calculation and are shown so a nonsense value (35 hrs/day) is obvious. */}
          <div className="rounded-lg bg-gray-50 border border-gray-200 p-3 space-y-3">
            <p className="text-xs text-gray-500">Enter any one rate; the other two are calculated.</p>
            <div className="grid grid-cols-3 gap-3">
              <Field label={`Monthly (${currency})`}>
                <Input type="number" min="0" step="0.01" value={rates.monthly} onChange={(e) => setRate("salary_amount", "monthly", e.target.value)} />
              </Field>
              <Field label={`Hourly (${currency})`}>
                <Input type="number" min="0" step="0.01" value={rates.hourly} onChange={(e) => setRate("hourly_rate", "hourly", e.target.value)} />
              </Field>
              <Field label={`Daily (${currency})`}>
                <Input type="number" min="0" step="0.01" value={rates.daily} onChange={(e) => setRate("daily_rate", "daily", e.target.value)} />
              </Field>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Hours per day">
                <Input type="number" min="0" step="0.5" value={form.hours_per_day} onChange={(e) => set("hours_per_day", e.target.value)} placeholder="7" />
              </Field>
              <Field label="Days per week">
                <Input type="number" min="1" max="7" step="1" value={form.days_per_week} onChange={(e) => set("days_per_week", e.target.value)} placeholder="5" />
              </Field>
            </div>
            {preview?.formula && <p className="text-xs text-gray-400">{preview.formula}</p>}
            {preview?.hours_look_like_weekly && (
              <p className="text-xs text-amber-700">
                <Icon name="warning" inline /> {form.hours_per_day} hours per day looks like a week's hours; the hourly rate will be off. Did you mean ~7-8?
              </p>
            )}
          </div>

          <div className="grid grid-cols-2 gap-3 items-end">
            <Field label="Signed PDF link (optional)">
              <OneDriveLinkField value={form.content_pdf_path} onChange={(v) => set("content_pdf_path", v)} />
            </Field>
            <label className="flex items-center gap-2 text-xs text-gray-600 pb-1">
              <input type="checkbox" checked={form.thirteenth_cheque_eligible} onChange={(e) => set("thirteenth_cheque_eligible", e.target.checked)} />
              Include 13th cheque clause (discretionary)
            </label>
          </div>

          <div className="flex justify-end gap-2 pt-1">
            <Button variant="ghost" size="sm" onClick={closeForm}>Cancel</Button>
            <Button variant="primary" size="sm" onClick={save} disabled={saving || !canSave}>
              {saving ? "Saving…" : editingId !== null ? "Save changes" : "Add version"}
            </Button>
          </div>
        </div>
      ) : (
        // The label used to say "New contract version (raise / extension)" even
        // on an empty record, and the operator went looking for a way to print a colleague’s
        // first contract and did not find it (2026-08-19): the wording named two
        // reasons that both presuppose a contract already exists. The button was
        // right, the sentence was wrong. It now says what it does in the state
        // the reader is actually in.
        <button onClick={() => { setEditingId(null); setForm(formForNew(employee)); setAdding(true); }} className="text-xs text-accent-500 hover:underline">
          {contracts.length === 0
            ? "+ Record the employment contract (this is what the PDF prints from)"
            : "+ New contract version (raise / extension)"}
        </button>
      )}
    </div>
  );
}
