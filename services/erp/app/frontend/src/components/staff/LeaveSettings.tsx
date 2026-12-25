import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { LeaveType, PeakSeason, Tenant } from "@/lib/types";
import { Button, EmptyState, Eyebrow, Field, Input, Select, TOUCH_TARGET, cx } from "@/components/ui";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";

// Company-level leave configuration, shown per selected tenant on the Company
// settings page. Note: leave types / policies / peak seasons are read/written
// against the caller's ACTIVE tenant (staff is strict class-4), so editing a
// company's leave config requires that company to be the active one — we guide
// the user to switch rather than silently write to the wrong tenant.

const WEEKDAYS = [
  { value: 0, label: "Mon" }, { value: 1, label: "Tue" }, { value: 2, label: "Wed" },
  { value: 3, label: "Thu" }, { value: 4, label: "Fri" }, { value: 5, label: "Sat" }, { value: 6, label: "Sun" },
];

function WorkingDaysEditor({ tenant }: { tenant: Tenant }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [days, setDays] = useState<number[]>(tenant.leave_working_days);
  const [saving, setSaving] = useState(false);

  useEffect(() => setDays(tenant.leave_working_days), [tenant.id, tenant.leave_working_days]);

  function toggle(d: number) {
    setDays((prev) => prev.includes(d) ? prev.filter((x) => x !== d) : [...prev, d].sort((a, b) => a - b));
  }

  async function save() {
    if (days.length === 0) {
      toast("Select at least one working day.", "error");
      return;
    }
    setSaving(true);
    try {
      await api.put(`/tenants/${tenant.id}`, { leave_working_days: days });
      qc.invalidateQueries({ queryKey: ["tenants"] });
      toast("Working days saved.");
    } catch {
      toast("Could not save working days.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-2">
      <Eyebrow>Working days (for leave calculation)</Eyebrow>
      <div className="flex flex-wrap gap-1.5">
        {WEEKDAYS.map((w) => (
          <button
            key={w.value}
            onClick={() => toggle(w.value)}
            // Seven toggles at 37px, 7px apart. They decide which days count as
            // working days for the whole leave engine, so a mis-tap here is a
            // wrong quota rather than a wrong screen.
            className={cx(
              "px-3 py-1.5 rounded-lg text-xs border transition-colors inline-flex items-center justify-center",
              TOUCH_TARGET,
              days.includes(w.value)
                ? "bg-accent-fill text-accent-fg border-accent-500"
                : "text-gray-500 border-gray-200 hover:border-gray-300",
            )}
          >
            {w.label}
          </button>
        ))}
      </div>
      <p className="text-xs text-gray-400">
        {tenant.jurisdiction_detail
          ? "Days off between these, plus the public holidays of the company's jurisdiction, are excluded when counting a leave request's workdays."
          : "Days off between these are excluded when counting a leave request's workdays. No public holidays are subtracted: this company has no jurisdiction."}
      </p>
      <Button variant="primary" size="sm" onClick={save} disabled={saving}>
        {saving ? "Saving…" : "Save working days"}
      </Button>
    </div>
  );
}

// Session 4f: who gets the mail when an employee submits something via a
// self-service magic link (leave request filed / review prep completed).
// tenant B -> a colleague, tenant A -> a colleague/the operator. Unset = no mail is sent.
/** Own section since 14-C: the company screen gives each operational block its
 *  own container (the operator 2026-07-27), so this is exported rather than nested
 *  inside LeaveSettings. It is one setting, and it is not about leave rules. */
export function HrNotifySettings({ tenant }: { tenant: Tenant }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [saving, setSaving] = useState(false);

  const { data: users = [] } = useQuery<{ id: number; name: string; email: string; is_active: boolean; role: string }[]>({
    queryKey: ["users"],
    queryFn: () => api.get("/users").then((r) => r.data),
  });
  const candidates = users.filter((u) => u.is_active && u.role !== "service");

  async function save(value: string) {
    setSaving(true);
    try {
      await api.put(`/tenants/${tenant.id}`, { hr_notify_user_id: value ? Number(value) : null });
      qc.invalidateQueries({ queryKey: ["tenants"] });
      toast(value ? "Notification recipient saved." : "Notifications disabled for this company.");
    } catch {
      toast("Could not save the notification recipient.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-2">
      <h3 className="text-base font-medium text-gray-900">HR notifications (self-service)</h3>
      {/* `fluid` + `w-full`: a <select> takes its intrinsic width from its
          LONGEST option, and these read "Name (email@company.co.za)". At
          `dense`'s `w-auto` that made the block 357px inside a 293px column.
          `fluid` is the primitive's own answer to "the parent decides the
          width" — passing `w-56` next to `dense` would silently lose to
          `w-auto` on Tailwind's output order (§5). */}
      <Select
        dense
        fluid
        className="w-full"
        value={tenant.hr_notify_user_id ?? ""}
        onChange={(e) => save(e.target.value)}
        disabled={saving}
      >
        <option value="">Nobody (no mails)</option>
        {candidates.map((u) => <option key={u.id} value={u.id}>{u.name} ({u.email})</option>)}
      </Select>
      <p className="text-xs text-gray-400">
        Gets an email when an employee of {tenant.display_name} files a leave request or finishes
        review prep via a self-service link.
      </p>
    </div>
  );
}

// The codes the engine keys off (backend `LEAVE_TYPE_CODES`); the display name
// is free. NI-4: a company without a jurisdiction has no template to seed, so
// this form is how it gets leave types at all.
const LEAVE_CODES: { value: string; label: string }[] = [
  { value: "annual", label: "Annual" },
  { value: "sick", label: "Sick" },
  { value: "family_responsibility", label: "Family responsibility" },
  { value: "personal", label: "Personal" },
  { value: "unpaid", label: "Unpaid" },
  { value: "other", label: "Other" },
  { value: "time_off_in_lieu", label: "Time off in lieu" },
];

const ACCRUAL_LABELS: Record<string, string> = {
  cycle_12_months: "Days per 12-month cycle",
  cycle_36_months: "Days per 36-month cycle",
  untracked: "Recorded, no quota",
};

function AddLeaveTypeForm({ existing, onDone }: { existing: string[]; onDone: () => void }) {
  const toast = useToast();
  const free = LEAVE_CODES.filter((c) => !existing.includes(c.value));
  const [code, setCode] = useState(free[0]?.value ?? "");
  const [name, setName] = useState(free[0] ? `${free[0].label} leave` : "");
  const [mode, setMode] = useState("cycle_12_months");
  const [days, setDays] = useState("");
  const [saving, setSaving] = useState(false);
  const creditBased = code === "time_off_in_lieu";

  if (free.length === 0) return null;

  async function save() {
    setSaving(true);
    try {
      await api.post("/leave/types", {
        code,
        name_display: name.trim(),
        accrual_mode: creditBased ? "credit_based" : mode,
        default_days_per_cycle: !creditBased && mode !== "untracked" && days !== "" ? days : null,
      });
      toast("Leave type added.");
      onDone();
    } catch {
      toast("Could not add the leave type.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="rounded-lg border border-border bg-card-raised p-3 space-y-3">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <Field label="Kind">
          <Select
            value={code}
            onChange={(e) => {
              setCode(e.target.value);
              const picked = LEAVE_CODES.find((c) => c.value === e.target.value);
              if (picked) setName(`${picked.label} leave`);
            }}
          >
            {free.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
          </Select>
        </Field>
        <Field label="Name shown">
          <Input value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        {!creditBased && (
          <Field label="Entitlement">
            <Select value={mode} onChange={(e) => setMode(e.target.value)}>
              {Object.entries(ACCRUAL_LABELS).map(([value, label]) => (
                <option key={value} value={value}>{label}</option>
              ))}
            </Select>
          </Field>
        )}
        {!creditBased && mode !== "untracked" && (
          <Field label="Days">
            <Input type="number" min="0" step="0.5" value={days} onChange={(e) => setDays(e.target.value)} />
          </Field>
        )}
      </div>
      {creditBased && (
        <p className="text-xs text-gray-400">Spends time-off credits; there is no per-cycle figure.</p>
      )}
      <div className="flex justify-end gap-2">
        <Button variant="ghost" size="sm" onClick={onDone}>Cancel</Button>
        <Button variant="primary" size="sm" onClick={save} disabled={saving || !name.trim()}>
          {saving ? "Adding…" : "Add leave type"}
        </Button>
      </div>
    </div>
  );
}

function LeaveTypesEditor({ tenant }: { tenant: Tenant }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [seeding, setSeeding] = useState(false);
  const [adding, setAdding] = useState(false);
  // NI-4: the statutory template belongs to the company's jurisdiction.
  const jurisdiction = tenant.jurisdiction_detail;

  const { data: types = [], isLoading } = useQuery<LeaveType[]>({
    queryKey: ["leave-types"],
    queryFn: () => api.get("/leave/types").then((r) => r.data),
  });

  async function seed() {
    setSeeding(true);
    try {
      await api.post("/leave/types/seed-defaults");
      qc.invalidateQueries({ queryKey: ["leave-types"] });
      toast("Default leave types added.");
    } catch {
      toast("Could not seed leave types.", "error");
    } finally {
      setSeeding(false);
    }
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <Eyebrow>Leave types</Eyebrow>
        <div className="flex items-center gap-3">
          {jurisdiction && (
            <button
              onClick={seed}
              disabled={seeding}
              className="text-xs text-accent-600 hover:underline disabled:opacity-40"
            >
              Seed {jurisdiction.code} defaults
            </button>
          )}
          {!adding && (
            <button onClick={() => setAdding(true)} className="text-xs text-accent-600 hover:underline">
              + Add leave type
            </button>
          )}
        </div>
      </div>
      {adding && (
        <AddLeaveTypeForm
          existing={types.map((t) => t.code)}
          onDone={() => { setAdding(false); qc.invalidateQueries({ queryKey: ["leave-types"] }); }}
        />
      )}
      {isLoading ? (
        <p className="text-xs text-gray-400">Loading…</p>
      ) : types.length === 0 ? (
        <p className="text-xs text-gray-400">
          {jurisdiction
            ? `No leave types for the active company yet; click “Seed ${jurisdiction.code} defaults” for the statutory set of ${jurisdiction.label}, or add them one by one.`
            : "No leave types for the active company yet. This company has no jurisdiction, so there is no statutory set to seed: add them one by one."}
        </p>
      ) : (
        <ul className="divide-y divide-gray-100 border border-gray-200 rounded-lg">
          {types.map((t) => (
            <li key={t.id} className="flex items-center justify-between px-3 py-2 text-sm">
              <span className="text-gray-900">{t.name_display}</span>
              <span className="text-xs text-gray-400">
                {t.accrual_mode === "untracked"
                  ? "untracked"
                  : t.accrual_mode === "cycle_36_months"
                    // Sick derives its figure from the working week, so there is
                    // no fixed number to show here.
                    ? (t.default_days_per_cycle ? `${t.default_days_per_cycle} days per 36-month cycle` : "36-month cycle, from the working week")
                    : `${t.default_days_per_cycle ?? "0"} days per 12-month cycle`}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function PeakSeasonsEditor() {
  const qc = useQueryClient();
  const toast = useToast();
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({ name_display: "", start_month: "12", start_day: "15", end_month: "1", end_day: "15" });

  const { data: seasons = [] } = useQuery<PeakSeason[]>({
    queryKey: ["peak-seasons"],
    queryFn: () => api.get("/leave/peak-seasons").then((r) => r.data),
  });

  function set(k: keyof typeof form, v: string) {
    setForm((f) => ({ ...f, [k]: v }));
  }

  async function create() {
    try {
      await api.post("/leave/peak-seasons", {
        name_display: form.name_display,
        start_month: Number(form.start_month),
        start_day: Number(form.start_day),
        end_month: Number(form.end_month),
        end_day: Number(form.end_day),
        block_types: ["annual"],
      });
      qc.invalidateQueries({ queryKey: ["peak-seasons"] });
      setAdding(false);
      setForm({ name_display: "", start_month: "12", start_day: "15", end_month: "1", end_day: "15" });
      toast("Peak season added.");
    } catch {
      toast("Could not add the peak season.", "error");
    }
  }

  async function remove(id: number) {
    try {
      await api.delete(`/leave/peak-seasons/${id}`);
      qc.invalidateQueries({ queryKey: ["peak-seasons"] });
      toast("Peak season removed.");
    } catch {
      toast("Could not remove the peak season.", "error");
    }
  }

  return (
    <div className="space-y-2">
      <Eyebrow>Peak seasons (annual leave warning window)</Eyebrow>
      {seasons.length === 0 && !adding && (
        <EmptyState
          compact
          title="No peak seasons defined."
          hint="Leave requested inside one is flagged as a warning, never blocked."
        />
      )}
      {seasons.map((s) => (
        <div key={s.id} className="flex items-center justify-between px-3 py-2 bg-gray-50 rounded-lg text-sm">
          <span className="text-gray-900">
            {s.name_display} <span className="text-xs text-gray-400">({s.start_day}/{s.start_month} → {s.end_day}/{s.end_month})</span>
          </span>
          <Button variant="danger-ghost" size="sm" onClick={() => remove(s.id)}>Remove</Button>
        </div>
      ))}
      {adding ? (
        <div className="border border-border rounded-lg p-3 space-y-2 bg-card">
          <Input
            type="text"
            placeholder="Name, e.g. Summer peak"
            value={form.name_display}
            onChange={(e) => set("name_display", e.target.value)}
          />
          <div className="flex items-center gap-2 text-xs text-gray-500 flex-wrap">
            From day <Input dense fluid className="w-14" type="number" min="1" max="31" value={form.start_day} onChange={(e) => set("start_day", e.target.value)} />
            month <Input dense fluid className="w-14" type="number" min="1" max="12" value={form.start_month} onChange={(e) => set("start_month", e.target.value)} />
            to day <Input dense fluid className="w-14" type="number" min="1" max="31" value={form.end_day} onChange={(e) => set("end_day", e.target.value)} />
            month <Input dense fluid className="w-14" type="number" min="1" max="12" value={form.end_month} onChange={(e) => set("end_month", e.target.value)} />
          </div>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" size="sm" onClick={() => setAdding(false)}>Cancel</Button>
            <Button variant="primary" size="sm" onClick={create} disabled={!form.name_display}>Add</Button>
          </div>
        </div>
      ) : (
        <button onClick={() => setAdding(true)} className="text-xs text-accent-500 hover:underline">+ Add peak season</button>
      )}
    </div>
  );
}

export default function LeaveSettings({ tenant }: { tenant: Tenant }) {
  const { user } = useAuth();
  // Leave config is written against the ACTIVE tenant (class 4). If the selected
  // company isn't the active one, the leave-types/peak-seasons queries below would
  // hit the wrong tenant — so we gate on it.
  const isActive = user?.default_tenant_id === tenant.id;

  return (
    <div className="space-y-5">
      <h3 className="text-base font-medium text-gray-900">Leave and absence</h3>
      <WorkingDaysEditor tenant={tenant} />
      {isActive ? (
        <>
          <LeaveTypesEditor tenant={tenant} />
          <PeakSeasonsEditor />
        </>
      ) : (
        <p className="text-xs text-gray-500 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
          Leave types and peak seasons are managed for your active company only. Switch your active company to
          {" "}{tenant.display_name} (Staff header or Settings → Profile) to edit them here.
        </p>
      )}
    </div>
  );
}
