import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { useAuth } from "@/contexts/AuthContext";
import { api } from "@/lib/api";
import type { InstanceRegional, Tenant, TenantKind, Jurisdiction } from "@/lib/types";
import { instanceCurrency } from "@/lib/regional";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import LeaveSettings, { HrNotifySettings } from "@/components/staff/LeaveSettings";
import GuestSignatureSettings from "@/components/rentals/GuestSignatureSettings";
import CompanyContactSettings from "@/components/settings/CompanyContactSettings";
import LogoUpload from "@/components/settings/LogoUpload";
import { Button, Card, CardBody, CardHeader, Eyebrow, Field, Input, Modal, Segmented, Select, cx } from "@/components/ui";

type FormState = {
  display_name: string;
  kind: TenantKind;
  name: string;
  invoice_prefix: string;
  accent_color: string;
  legal_name: string;
  registration_no: string;
  vat_number: string;
  vat_enabled: boolean;
  /** NI-4: percent, "" = the jurisdiction's default. */
  vat_rate_percent: string;
  /** NI-4: package code, "" = none. */
  jurisdiction: string;
  physical_address: string;
  postal_address: string;
  invoice_email: string;
  invoice_due_days: string;
  /** NI-2 b2: "" = the installation's currency. */
  currency: string;
  late_payment_note: string;
  bank_name: string;
  bank_account_holder: string;
  bank_account_number: string;
  bank_branch_name: string;
  bank_branch_code: string;
  bank_swift_bic: string;
  accounting_root: string;
  rental_docs_owner_user_id: string;
  rental_docs_bank_owner_user_id: string;
  rental_docs_from: string;
};

const KIND_OPTIONS: { value: TenantKind; label: string }[] = [
  { value: "company", label: "Company" },
  { value: "person", label: "Person" },
];

function toForm(t: Tenant): FormState {
  return {
    display_name: t.display_name,
    kind: t.kind,
    name: t.name,
    invoice_prefix: t.invoice_prefix ?? "",
    accent_color: t.accent_color ?? "",
    legal_name: t.legal_name ?? "",
    registration_no: t.registration_no ?? "",
    vat_number: t.vat_number ?? "",
    vat_enabled: t.vat_enabled,
    vat_rate_percent: t.vat_rate_percent ?? "",
    jurisdiction: t.jurisdiction ?? "",
    physical_address: t.physical_address ?? "",
    postal_address: t.postal_address ?? "",
    invoice_email: t.invoice_email ?? "",
    invoice_due_days: String(t.invoice_due_days),
    currency: t.currency ?? "",
    late_payment_note: t.late_payment_note ?? "",
    bank_name: t.bank_name ?? "",
    bank_account_holder: t.bank_account_holder ?? "",
    bank_account_number: t.bank_account_number ?? "",
    bank_branch_name: t.bank_branch_name ?? "",
    bank_branch_code: t.bank_branch_code ?? "",
    bank_swift_bic: t.bank_swift_bic ?? "",
    accounting_root: t.accounting_root ?? "",
    rental_docs_owner_user_id: t.rental_docs_owner_user_id ? String(t.rental_docs_owner_user_id) : "",
    rental_docs_bank_owner_user_id: t.rental_docs_bank_owner_user_id ? String(t.rental_docs_bank_owner_user_id) : "",
    rental_docs_from: t.rental_docs_from ?? "",
  };
}

/** RENT-FIN-2: who gets the tasks for the rentals' documents, and from when
 *  the ERP makes them. Empty owner = the first administrator. */
function RentalDocsFields({ form, set }: {
  form: FormState;
  set: <K extends keyof FormState>(key: K, value: FormState[K]) => void;
}) {
  const { data: users = [] } = useQuery<{ id: number; name: string; email: string; is_active: boolean; role: string }[]>({
    queryKey: ["users"],
    queryFn: () => api.get("/users").then((r) => r.data),
  });
  const candidates = users.filter((u) => u.is_active && u.role !== "service");
  const options = (
    <>
      <option value="">First administrator</option>
      {candidates.map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}
    </>
  );
  return (
    <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
      <Field label="Rental documents: owner" htmlFor="tenant-rental-docs-owner"
        hint="Gets the tasks for payout statements and platform invoices.">
        <Select id="tenant-rental-docs-owner" value={form.rental_docs_owner_user_id}
          onChange={(e) => set("rental_docs_owner_user_id", e.target.value)}>{options}</Select>
      </Field>
      <Field label="Bank statement: owner" htmlFor="tenant-rental-docs-bank"
        hint="Looks after the bank account; gets the monthly statement task.">
        <Select id="tenant-rental-docs-bank" value={form.rental_docs_bank_owner_user_id}
          onChange={(e) => set("rental_docs_bank_owner_user_id", e.target.value)}>
          {options}
        </Select>
      </Field>
      <Field label="Rental documents from" htmlFor="tenant-rental-docs-from"
        hint="Nothing earlier becomes a task. Set on the first run.">
        <Input id="tenant-rental-docs-from" type="date" value={form.rental_docs_from}
          onChange={(e) => set("rental_docs_from", e.target.value)} />
      </Field>
    </div>
  );
}

/** NI-2 b2: the company's own currency, or the installation's. Applies to
 *  invoices, receipts and bank imports created from now on; what is stored
 *  keeps its currency. The list is the installation's (admin route — this
 *  screen is admin-only). */
function CurrencyField({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const { data } = useQuery<InstanceRegional>({
    queryKey: ["instance-regional"],
    queryFn: () => api.get("/instance/regional").then((r) => r.data),
    staleTime: 60_000,
  });
  const own = data?.values.currency ?? instanceCurrency();
  return (
    <Field
      label="Currency"
      htmlFor="tenant-currency"
      hint="For invoices, receipts and bank imports from now on. Existing ones keep theirs."
    >
      <Select id="tenant-currency" value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">Installation default ({own})</option>
        {(data?.options.currencies ?? []).map((c) => (
          <option key={c.code} value={c.code}>{c.code}</option>
        ))}
        {value && !data?.options.currencies.some((c) => c.code === value) && <option value={value}>{value}</option>}
      </Select>
    </Field>
  );
}

/** NI-4: which country's labour law Staff applies to this company. The list is
 *  the packages this release ships; "None" applies no country's rules. */
function JurisdictionField({ value, saved, onChange }: {
  value: string;
  saved: string | null;
  onChange: (v: string) => void;
}) {
  const { data: options = [] } = useQuery<Jurisdiction[]>({
    queryKey: ["tenant-jurisdictions"],
    queryFn: () => api.get("/tenants/jurisdictions").then((r) => r.data),
    staleTime: 5 * 60_000,
  });
  const changed = value !== (saved ?? "");
  return (
    <div className="space-y-2">
      <Field
        label="Jurisdiction"
        htmlFor="tenant-jurisdiction"
        hint="The labour law Staff applies: public holidays in leave counting, statutory leave types, employment documents, tax registrations."
      >
        <Select id="tenant-jurisdiction" value={value} onChange={(e) => onChange(e.target.value)}>
          <option value="">None, no country's rules</option>
          {options.map((j) => <option key={j.code} value={j.code}>{j.label}</option>)}
          {value && !options.some((j) => j.code === value) && <option value={value}>{value}</option>}
        </Select>
      </Field>
      {changed && (
        <p className="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
          Changing the jurisdiction changes how leave is counted for every employee of this company:
          new requests use the new public holidays and statutory rules. Requests already made keep the
          days they were counted with, and stored documents are not changed.
        </p>
      )}
    </div>
  );
}

function errorText(err: unknown, fallback: string): string {
  return axios.isAxiosError(err) ? err.response?.data?.detail ?? fallback : fallback;
}

function FormField({ label, value, onChange, type = "text", disabled = false }: {
  label: string; value: string; onChange: (v: string) => void; type?: string; disabled?: boolean;
}) {
  return (
    <div>
      <label className="block text-xs font-medium text-gray-500 mb-1.5">{label}</label>
      <Input type={type} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)} />
    </div>
  );
}

/** The brand colour as a native picker plus its hex, with "none" as a real
 *  choice: a company without a colour gets the neutral default and a grey
 *  badge, which is a fine answer for a private person. */
function ColourField({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <div>
      <label className="block text-xs font-medium text-gray-500 mb-1.5">Colour</label>
      <div className="flex items-center gap-2">
        <input
          type="color"
          aria-label="Pick a colour"
          value={value || "#808080"}
          onChange={(e) => onChange(e.target.value)}
          className="h-9 w-12 rounded border border-border-strong bg-card-raised cursor-pointer"
        />
        <Input
          fluid
          className="w-28"
          placeholder="none"
          value={value}
          onChange={(e) => onChange(e.target.value.trim())}
        />
        {value && (
          <Button size="sm" variant="ghost" onClick={() => onChange("")}>
            No colour
          </Button>
        )}
      </div>
      <p className="text-xs text-gray-400 mt-1">
        The app derives readable tones for both themes from it, for the menu, buttons and this company's badge.
      </p>
    </div>
  );
}

/** The company's own record: identity, invoicing, bank. The HR and guest-email
 *  sections live in their own cards beside this one (the operator 2026-07-27). */
/** The company record form. Exported for the first-run wizard (NI-2 b), which
 *  shows the same form right after the account exists, without "Other actions":
 *  deleting the company you just created is not a setup step. */
export function TenantEditor({
  tenant,
  onDeleted,
  showOtherActions = true,
}: {
  tenant: Tenant;
  onDeleted: () => void;
  showOtherActions?: boolean;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [form, setForm] = useState<FormState>(toForm(tenant));
  const [saving, setSaving] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [message, setMessage] = useState<{ type: "error" | "success"; text: string } | null>(null);
  const locked = tenant.locked_by.length > 0;
  // The default VAT rate of the jurisdiction currently selected in the form.
  const { data: jurisdictionOptions = [] } = useQuery<Jurisdiction[]>({
    queryKey: ["tenant-jurisdictions"],
    queryFn: () => api.get("/tenants/jurisdictions").then((r) => r.data),
    staleTime: 5 * 60_000,
  });
  const vatDefault = jurisdictionOptions.find((j) => j.code === form.jurisdiction)?.vat_rate_percent ?? null;

  useEffect(() => {
    setForm(toForm(tenant));
    setMessage(null);
  }, [tenant.id]);

  function set<K extends keyof FormState>(key: K, value: FormState[K]) {
    setForm((f) => ({ ...f, [key]: value }));
  }

  function refresh() {
    qc.invalidateQueries({ queryKey: ["tenants"] });
    // The badge colours and the accent come from the basic list.
    qc.invalidateQueries({ queryKey: ["tenants-basic"] });
  }

  async function save() {
    setSaving(true);
    setMessage(null);
    try {
      const { name, invoice_prefix, accent_color, ...rest } = form;
      await api.put(`/tenants/${tenant.id}`, {
        ...rest,
        invoice_due_days: Number(form.invoice_due_days) || 0,
        currency: form.currency || null,
        jurisdiction: form.jurisdiction || null,
        vat_rate_percent: form.vat_rate_percent.trim() || null,
        rental_docs_owner_user_id: form.rental_docs_owner_user_id ? Number(form.rental_docs_owner_user_id) : null,
        rental_docs_bank_owner_user_id: form.rental_docs_bank_owner_user_id ? Number(form.rental_docs_bank_owner_user_id) : null,
        rental_docs_from: form.rental_docs_from || null,
        // Only sent while they may still change; the server enforces it anyway.
        ...(locked ? {} : { name, invoice_prefix }),
        ...(accent_color !== (tenant.accent_color ?? "") ? { accent_color: accent_color || null } : {}),
      });
      refresh();
      setMessage({ type: "success", text: "Saved." });
    } catch (err) {
      setMessage({ type: "error", text: errorText(err, "Could not save.") });
    } finally {
      setSaving(false);
    }
  }

  async function remove() {
    setDeleting(true);
    try {
      await api.delete(`/tenants/${tenant.id}`);
      setConfirmDelete(false);
      refresh();
      onDeleted();
      toast(`${tenant.display_name} deleted.`, "success");
    } catch (err) {
      toast(errorText(err, "Could not delete."), "error");
    } finally {
      setDeleting(false);
    }
  }

  return (
    <div className="space-y-4">
      <Card as="section">
        <CardHeader
          title={
            <span className="flex items-center gap-3">
              {tenant.logo_url && (
                <img src={tenant.logo_url} alt="" className="h-8 w-auto rounded border border-border" />
              )}
              {tenant.display_name}
            </span>
          }
          subtitle={`Invoice prefix: ${tenant.invoice_prefix ?? "none"}`}
        />
        <CardBody className="space-y-5">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <FormField label="Name" value={form.display_name} onChange={(v) => set("display_name", v)} />
            <div>
              <label className="block text-xs font-medium text-gray-500 mb-1.5">This is a</label>
              <Segmented
                value={form.kind}
                options={KIND_OPTIONS}
                onChange={(v) => set("kind", v)}
                ariaLabel="Company or person"
              />
            </div>
          </div>

          <div>
            <div className="grid grid-cols-2 gap-3">
              <FormField label="Short name" value={form.name} disabled={locked} onChange={(v) => set("name", v)} />
              <FormField
                label="Invoice prefix"
                value={form.invoice_prefix}
                disabled={locked}
                onChange={(v) => set("invoice_prefix", v.toUpperCase())}
              />
            </div>
            <p className="text-xs text-gray-400 mt-1">
              {locked
                ? "Fixed, because this company has records. The short name is part of file names and links, the prefix part of every invoice number."
                : "Both can be corrected until the first invoice, receipt, mailbox or other record exists. After that they are fixed."}
            </p>
          </div>

          <ColourField value={form.accent_color} onChange={(v) => set("accent_color", v)} />

          <LogoUpload
            label="Logo"
            hint="Shown in the app and used in newsletters. Printed on invoices too, unless a document logo is set. Shrunk to 600 px on upload; the original is not kept."
            currentUrl={tenant.logo_url}
            uploadPath={`/tenants/${tenant.id}/logo`}
            onChanged={refresh}
          />

          {/* the test box-1 ②: documents print on white paper, where a light mark made
              for the dark app disappears. Previewed on white for that reason. */}
          <LogoUpload
            label="Document logo"
            hint="Printed on invoices, receipts and HR documents, on white paper. Empty means the logo above is printed."
            currentUrl={tenant.logo_document_url}
            uploadPath={`/tenants/${tenant.id}/logo?variant=document`}
            onChanged={refresh}
            previewClassName="bg-white"
          />

          <div className="grid grid-cols-2 gap-3 pt-2 border-t border-border">
            <FormField label="Legal name" value={form.legal_name} onChange={(v) => set("legal_name", v)} />
            <FormField label="Registration No." value={form.registration_no} onChange={(v) => set("registration_no", v)} />
          </div>

          <JurisdictionField
            value={form.jurisdiction}
            saved={tenant.jurisdiction}
            onChange={(v) => set("jurisdiction", v)}
          />

          <div className="flex items-center gap-2 flex-wrap">
            <input
              type="checkbox"
              id={`vat-${tenant.id}`}
              checked={form.vat_enabled}
              onChange={(e) => set("vat_enabled", e.target.checked)}
            />
            <label htmlFor={`vat-${tenant.id}`} className="text-sm text-gray-700">VAT registered</label>
            {form.vat_enabled && (
              <Input
                fluid
                className="ml-2 max-w-xs"
                placeholder="VAT number"
                value={form.vat_number}
                onChange={(e) => set("vat_number", e.target.value)}
              />
            )}
          </div>
          {form.vat_enabled && (
            <Field
              label="VAT rate (%)"
              htmlFor={`vat-rate-${tenant.id}`}
              hint={
                vatDefault
                  ? `Empty = ${vatDefault}%, the default of the jurisdiction. New invoices and sales use this rate; existing ones keep theirs.`
                  : "Required: this company has no jurisdiction to take a default from. New invoices and sales use this rate; existing ones keep theirs."
              }
            >
              <Input
                id={`vat-rate-${tenant.id}`}
                type="number"
                min="0"
                max="50"
                step="0.01"
                className="max-w-[8rem]"
                fluid
                placeholder={vatDefault ?? ""}
                value={form.vat_rate_percent}
                onChange={(e) => set("vat_rate_percent", e.target.value)}
              />
            </Field>
          )}

          <div className="grid grid-cols-2 gap-3">
            <FormField label="Physical address" value={form.physical_address} onChange={(v) => set("physical_address", v)} />
            <FormField label="Postal address" value={form.postal_address} onChange={(v) => set("postal_address", v)} />
          </div>

          <div className="grid grid-cols-2 gap-3">
            <FormField label="Invoice email" value={form.invoice_email} onChange={(v) => set("invoice_email", v)} type="email" />
            <FormField label="Invoice due (days)" value={form.invoice_due_days} onChange={(v) => set("invoice_due_days", v)} type="number" />
          </div>

          <CurrencyField value={form.currency} onChange={(v) => set("currency", v)} />

          <FormField label="Late payment note" value={form.late_payment_note} onChange={(v) => set("late_payment_note", v)} />

          <Field
            label="Accounting folder"
            htmlFor="tenant-accounting-root"
            hint="Sent invoices are filed into <year>/<month>/01_Sales_Invoices_Debtors here, paid supplier invoices into 02_Purchase_Invoices_Expenses_Creditors. The folder as the server sees it: an rclone target (onedrive:Company Documents/Acme Ltd/Accounting, nas:/volume1/accounting) or a folder on the server (/srv/accounting). Empty = no filing."
          >
            <Input
              id="tenant-accounting-root"
              value={form.accounting_root}
              placeholder="remote:…/Accounting"
              onChange={(e) => set("accounting_root", e.target.value)}
            />
          </Field>

          <RentalDocsFields form={form} set={set} />

          <div>
            <Eyebrow className="pt-2 border-t border-border mb-3">Bank details</Eyebrow>
            <div className="grid grid-cols-2 gap-3">
              <FormField label="Bank" value={form.bank_name} onChange={(v) => set("bank_name", v)} />
              <FormField label="Account holder" value={form.bank_account_holder} onChange={(v) => set("bank_account_holder", v)} />
              <FormField label="Account number" value={form.bank_account_number} onChange={(v) => set("bank_account_number", v)} />
              <FormField label="Branch name" value={form.bank_branch_name} onChange={(v) => set("bank_branch_name", v)} />
              <FormField label="Branch code" value={form.bank_branch_code} onChange={(v) => set("bank_branch_code", v)} />
              <FormField label="SWIFT/BIC" value={form.bank_swift_bic} onChange={(v) => set("bank_swift_bic", v)} />
            </div>
          </div>

          {message && (
            <p className={`text-xs rounded px-3 py-2 ${message.type === "success" ? "text-emerald-700 bg-emerald-50" : "text-red-600 bg-red-50"}`}>
              {message.text}
            </p>
          )}

          <div className="flex justify-end">
            <Button variant="primary" onClick={save} disabled={saving}>
              {saving ? "Saving…" : "Save changes"}
            </Button>
          </div>
        </CardBody>
      </Card>

      {showOtherActions && (
        <Card as="section">
          <CardHeader title="Other actions" />
          <CardBody className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-xs text-gray-500">
              Only a company with no records can be deleted. Its CRM card goes with it.
            </p>
            <Button variant="danger-ghost" onClick={() => setConfirmDelete(true)}>
              Delete {tenant.kind === "person" ? "person" : "company"}…
            </Button>
          </CardBody>
        </Card>
      )}

      {confirmDelete && (
        <Modal
          title={`Delete ${tenant.display_name}?`}
          onClose={() => setConfirmDelete(false)}
          footer={
            <>
              <Button variant="ghost" onClick={() => setConfirmDelete(false)}>Cancel</Button>
              <Button variant="danger" onClick={remove} disabled={deleting}>
                {deleting ? "Deleting…" : "Delete"}
              </Button>
            </>
          }
        >
          <p className="text-sm text-gray-700">
            This works only while nothing points at it. If it has invoices, contacts, staff or any other record,
            the server refuses and says which.
          </p>
        </Modal>
      )}
    </div>
  );
}

/** "New company or person" (NI-2). Short name and prefix are proposed by the
 *  server as you type (GET /tenants/suggest) and can be corrected before
 *  saving — and later, until the company is first used. */
function NewTenantModal({ onClose, onCreated }: { onClose: () => void; onCreated: (t: Tenant) => void }) {
  const toast = useToast();
  const [kind, setKind] = useState<TenantKind>("company");
  const [displayName, setDisplayName] = useState("");
  const [name, setName] = useState("");
  const [prefix, setPrefix] = useState("");
  const [touched, setTouched] = useState({ name: false, prefix: false });
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const value = displayName.trim();
    if (!value) return;
    const handle = window.setTimeout(() => {
      api
        .get("/tenants/suggest", { params: { display_name: value } })
        .then((r) => {
          if (!touched.name) setName(r.data.name);
          if (!touched.prefix) setPrefix(r.data.invoice_prefix);
        })
        .catch(() => undefined);
    }, 250);
    return () => window.clearTimeout(handle);
  }, [displayName, touched.name, touched.prefix]);

  async function create() {
    setSaving(true);
    try {
      const r = await api.post<Tenant>("/tenants", {
        kind,
        display_name: displayName.trim(),
        ...(name ? { name } : {}),
        ...(prefix ? { invoice_prefix: prefix } : {}),
      });
      toast(`${r.data.display_name} created.`, "success");
      onCreated(r.data);
    } catch (err) {
      toast(errorText(err, "Could not create."), "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      title="New company or person"
      onClose={onClose}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={create} disabled={saving || !displayName.trim()}>
            {saving ? "Creating…" : "Create"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <Segmented value={kind} options={KIND_OPTIONS} onChange={setKind} ariaLabel="Company or person" />
        <Field label={kind === "person" ? "Full name" : "Company name"}>
          <Input autoFocus value={displayName} onChange={(e) => setDisplayName(e.target.value)} />
        </Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Short name" hint="Used in file names and links.">
            <Input
              value={name}
              onChange={(e) => {
                setTouched((t) => ({ ...t, name: true }));
                setName(e.target.value);
              }}
            />
          </Field>
          <Field label="Invoice prefix" hint="Part of every invoice number.">
            <Input
              value={prefix}
              onChange={(e) => {
                setTouched((t) => ({ ...t, prefix: true }));
                setPrefix(e.target.value.toUpperCase());
              }}
            />
          </Field>
        </div>
        <p className="text-xs text-gray-400">
          Logo, colour, address and bank details follow on the next screen. You get access to the new
          {kind === "person" ? " person" : " company"} straight away; give others access under Settings, Users.
        </p>
      </div>
    </Modal>
  );
}

export default function CompanySettingsPage() {
  const { user: self, refreshUser, can } = useAuth();
  const qc = useQueryClient();
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);

  const { data: tenants = [], isLoading } = useQuery<Tenant[]>({
    queryKey: ["tenants"],
    queryFn: () => api.get("/tenants").then((r) => r.data),
  });

  if (self?.role !== "admin") {
    return <p className="text-sm text-gray-400">Admin access required.</p>;
  }
  if (isLoading) {
    return <div className="text-sm text-gray-400">Loading…</div>;
  }

  const selected = tenants.find((t) => t.id === selectedId) ?? tenants[0];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-3">
        {tenants.map((t) => (
          <button
            key={t.id}
            onClick={() => setSelectedId(t.id)}
            className={cx(
              // `min-w-0` + a basis so several companies share a row and wrap
              // rather than each insisting on its full label width; the label
              // truncates rather than pushing the page sideways.
              "flex-1 basis-48 min-w-0 max-w-sm flex items-center gap-3 px-4 py-3 rounded-lg transition-colors",
              selected?.id === t.id
                ? "border-2 border-accent-500 bg-accent-50"
                : "border border-border hover:border-border-strong",
            )}
          >
            {t.logo_url && <img src={t.logo_url} alt={t.display_name} className="h-8 w-auto flex-shrink-0" />}
            <span className="text-sm font-medium text-gray-900 text-left truncate" title={t.display_name}>
              {t.display_name}
            </span>
          </button>
        ))}
        <button
          onClick={() => setCreating(true)}
          className="flex-none flex items-center gap-2 px-4 py-3 rounded-lg border border-dashed border-border-strong text-sm text-gray-600 hover:text-gray-900 hover:border-accent-500 transition-colors"
        >
          <span aria-hidden><Icon name="plus" inline /></span> New company or person
        </button>
      </div>

      {tenants.length === 0 && (
        <p className="text-sm text-gray-500">
          No companies yet. Create the first one, a company or a person the installation works for.
        </p>
      )}

      {selected && (
        /* Company record on the left; the three operational sections each get
           their own container on the right half (the operator 2026-07-27): Leave and
           absence, HR notifications, Team signature. */
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-4 items-start" key={selected.id}>
          <TenantEditor
            tenant={selected}
            onDeleted={() => {
              setSelectedId(null);
              void refreshUser();
            }}
          />
          {/* NI-2 b: each section belongs to a module (the leave card reads
              /leave/*, a Staff route) and goes with it when the installation
              switches that module off, instead of showing a 403. */}
          <div className="space-y-4">
            {can("staff") && (
              <Card as="section">
                <CardBody>
                  <LeaveSettings tenant={selected} />
                </CardBody>
              </Card>
            )}
            {can("staff") && (
              <Card as="section">
                <CardBody>
                  <HrNotifySettings tenant={selected} />
                </CardBody>
              </Card>
            )}
            <Card as="section">
              <CardBody>
                <CompanyContactSettings tenant={selected} />
              </CardBody>
            </Card>
            {can("rentals") && (
              <Card as="section">
                <CardBody>
                  <GuestSignatureSettings tenant={selected} />
                </CardBody>
              </Card>
            )}
          </div>
        </div>
      )}

      {creating && (
        <NewTenantModal
          onClose={() => setCreating(false)}
          onCreated={(t) => {
            setCreating(false);
            qc.invalidateQueries({ queryKey: ["tenants"] });
            qc.invalidateQueries({ queryKey: ["tenants-basic"] });
            // The creator now holds the new company (POST /tenants grants it);
            // /auth/me carries that as allowed_tenant_ids, so the company
            // switcher knows it without a re-login.
            void refreshUser();
            setSelectedId(t.id);
          }}
        />
      )}
    </div>
  );
}
