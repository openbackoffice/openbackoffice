import { useState } from "react";
import { useParams, useNavigate, Link, useSearchParams, useLocation } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Company, Person, Tag, PersonRelationship } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { FieldGrid } from "@/components/DetailPrimitives";
import TenantBadge, { useTenants } from "@/components/TenantBadge";
import HistorySection from "@/components/contact/HistorySection";
import RecordMeetingButton from "@/components/meetings/RecordMeetingButton";
import ContactMailsSection from "@/components/contact/ContactMailsSection";
import FinancialSection from "@/components/contact/FinancialSection";
import ContactTasksSection from "@/components/contact/ContactTasksSection";
import KbSection from "@/components/contact/KbSection";
import ContactActions from "@/components/contact/ContactActions";
import ContactTypeIcon from "@/components/contact/ContactTypeIcon";
import FolderLinkCard from "@/components/contact/FolderLinkCard";
import ContactQuickActions from "@/components/contact/ContactQuickActions";
import TagSection from "@/components/contact/TagSection";
import RelationshipEditForm, { formatRelSpan } from "@/components/contact/RelationshipEditForm";
import { useAuth } from "@/contexts/AuthContext";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  DraftRecoveryBar,
  EmptyState,
  Field,
  Input,
  PageHeader,
  PageState,
  REVEAL_ON_HOVER,
  Select,
  cx,
} from "@/components/ui";
import { useFormDraft } from "@/lib/useFormDraft";

/** Fields Settings → Company owns on one of our own company cards (D168).
 *  Mirrors services/tenant_crm.SYNCED_FIELDS; the API rejects them by name, so
 *  this list only decides what the form draws and what it sends. */
const SETTINGS_OWNED_FIELDS = [
  "registration",
  "vat_number",
  "primary_address",
  "primary_email",
  // FB2 — bank details on an own-company card mirror the tenant too, otherwise
  // "the CRM says 12345, Finance prints 54321" is one save away.
  "bank_name",
  "bank_account_holder",
  "bank_account_number",
  "bank_branch_code",
  "bank_swift_bic",
] as const;

/** Why five fields on this card cannot be typed here. Shown in both modes: in
 *  edit mode it explains the greyed rows, in view mode it explains where to go
 *  — a user without Settings access needs the second sentence more than the
 *  first, and they are the reason the card exists at all. */
function OwnCompanyNote() {
  return (
    <p className="text-sm text-gray-500 bg-card-raised border border-border rounded-lg px-3 py-2">
      This is one of your own companies. Its name, registration number, VAT
      number, address and email are maintained in Settings → Company, so they
      stay identical on every invoice and contract. Notes, tags, people, phone
      and website are edited here as usual.
    </p>
  );
}

/** A Settings-owned value in the shape of a form field, so the edit grid keeps
 *  its rhythm instead of growing holes where the inputs would be. */
function SettingsOwnedField({
  label,
  value,
  className,
}: {
  label: string;
  value?: string | null;
  className?: string;
}) {
  return (
    <Field label={label} hint="Maintained in Settings → Company" className={className}>
      <p className="text-base text-gray-600 py-2 break-words">{value || "—"}</p>
    </Field>
  );
}

// ── People section ───────────────────────────────────────────────

/** Attach someone to this company — an existing contact or a brand-new one.
 *  The mirror of the "Add affiliation" flow on the person page (the operator
 *  2026-07-25: recording people belongs on the company screen too, not only
 *  three clicks away on a person you have to create first). */
function AddPersonForm({ companyId, onDone }: { companyId: number; onDone: () => void }) {
  const toast = useToast();
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<Person | null>(null);
  // Switches the panel from "find someone" to "type a new contact". Entered
  // explicitly rather than inferred from an empty search result, so a typo
  // never silently becomes a duplicate contact.
  const [creating, setCreating] = useState(false);
  const [first, setFirst] = useState("");
  const [last, setLast] = useState("");
  const [email, setEmail] = useState("");
  const [phone, setPhone] = useState("");

  const { data: matches = [] } = useQuery<Person[]>({
    queryKey: ["persons", search],
    queryFn: () => api.get("/persons", { params: { search } }).then((r) => r.data),
    enabled: search.trim().length > 0 && !selected && !creating,
  });

  async function submit(values: {
    role: string | null;
    start_date: string | null;
    end_date: string | null;
    notes: string | null;
  }) {
    try {
      await api.post(`/companies/${companyId}/relationships`, {
        ...(selected
          ? { person_id: selected.id }
          : {
              first_name: first.trim(),
              last_name: last.trim(),
              primary_email: email.trim() || null,
              phone: phone.trim() || null,
            }),
        ...values,
      });
      toast(selected ? "Person linked." : "Person created and linked.");
      onDone();
    } catch (err) {
      const status = (err as { response?: { status?: number } })?.response?.status;
      toast(
        status === 409 ? "That person already holds this role here." : "Could not add the person.",
        "error",
      );
    }
  }

  const readyToDescribe = selected !== null || (creating && first.trim() && last.trim());

  return (
    <div className="rounded-lg border border-border bg-card-raised p-3 space-y-3">
      {!creating && !selected && (
        <>
          <Field label="Person">
            <Input
              type="text"
              placeholder="Search people…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              autoFocus
            />
          </Field>
          {matches.length > 0 && (
            <div className="border border-border rounded-lg divide-y divide-border max-h-40 overflow-y-auto">
              {matches.slice(0, 8).map((p) => (
                <button
                  key={p.id}
                  onClick={() => setSelected(p)}
                  className="w-full max-md:min-h-[44px] text-left px-3 py-1.5 text-sm text-gray-700 hover:bg-gray-100 hover:text-gray-900"
                >
                  {p.first_name} {p.last_name}
                  {p.primary_email && <span className="text-gray-400"> · {p.primary_email}</span>}
                </button>
              ))}
            </div>
          )}
          <div className="flex items-center justify-between gap-2">
            <Button
              size="sm"
              onClick={() => {
                setCreating(true);
                // Carry whatever was typed into the search over as a first
                // name — the usual case is "searched, not found, so add them".
                const parts = search.trim().split(/\s+/);
                if (parts[0]) setFirst(parts[0]);
                if (parts.length > 1) setLast(parts.slice(1).join(" "));
              }}
            >
              Add a new person instead
            </Button>
            <Button size="sm" variant="ghost" onClick={onDone}>
              Cancel
            </Button>
          </div>
        </>
      )}

      {creating && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <Field label="First name *">
            <Input type="text" value={first} onChange={(e) => setFirst(e.target.value)} autoFocus />
          </Field>
          <Field label="Last name *">
            <Input type="text" value={last} onChange={(e) => setLast(e.target.value)} />
          </Field>
          <Field label="Email">
            <Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} />
          </Field>
          <Field label="Phone">
            <Input type="tel" value={phone} onChange={(e) => setPhone(e.target.value)} />
          </Field>
        </div>
      )}

      {selected && <p className="text-sm font-medium text-gray-900">{selected.first_name} {selected.last_name}</p>}

      {readyToDescribe ? (
        <RelationshipEditForm
          initial={{ role: "", start_date: "", end_date: "", notes: "" }}
          saveLabel={selected ? "Link" : "Create and link"}
          onSave={submit}
          onCancel={onDone}
        />
      ) : (
        creating && (
          <div className="flex justify-end">
            <Button variant="ghost" onClick={onDone}>
              Cancel
            </Button>
          </div>
        )
      )}
    </div>
  );
}

function PeopleSection({ companyId }: { companyId: number }) {
  const qc = useQueryClient();
  const [editingId, setEditingId] = useState<number | null>(null);
  const [adding, setAdding] = useState(false);
  const relsKey = ["company-rels", companyId];
  const { data: rels = [], isLoading } = useQuery<PersonRelationship[]>({
    queryKey: relsKey,
    queryFn: () => api.get(`/companies/${companyId}/relationships`).then((r) => r.data),
  });

  function invalidate() {
    qc.invalidateQueries({ queryKey: relsKey });
    qc.invalidateQueries({ queryKey: ["company", String(companyId)] });
    // The contacts list shows each company's people on its card now, so it is
    // stale the moment one is added here.
    qc.invalidateQueries({ queryKey: ["companies"] });
    qc.invalidateQueries({ queryKey: ["persons"] });
  }

  async function deleteRel(relId: number) {
    await api.delete(`/relationships/${relId}`);
    invalidate();
  }

  return (
    <Card>
      <CardHeader
        title="People"
        subtitle={rels.length > 0 ? `${rels.length} linked` : undefined}
        actions={
          !adding && (
            <Button size="sm" onClick={() => setAdding(true)}>
              Add person
            </Button>
          )
        }
      />
      <CardBody className="space-y-2">
        {adding && (
          <AddPersonForm
            companyId={companyId}
            onDone={() => {
              invalidate();
              setAdding(false);
            }}
          />
        )}

        {isLoading ? (
          <p className="text-sm text-gray-400">Loading…</p>
        ) : rels.length === 0 ? (
          // No action: "Add person" is already the card's header button.
          !adding && (
            <EmptyState
              compact
              title="No people linked yet."
              hint="Who to call at this company, and in what role."
            />
          )
        ) : (
          rels.map((r) =>
            editingId === r.id ? (
              <div key={r.id} className="rounded-lg border border-border bg-card-raised p-3 space-y-3">
                <p className="text-sm font-medium text-gray-900">
                  {r.person_first_name} {r.person_last_name}
                </p>
                <RelationshipEditForm
                  initial={{
                    role: r.role ?? "",
                    start_date: r.start_date ?? "",
                    end_date: r.end_date ?? "",
                    notes: r.notes ?? "",
                  }}
                  onSave={async (values) => {
                    await api.put(`/relationships/${r.id}`, values);
                    invalidate();
                    setEditingId(null);
                  }}
                  onCancel={() => setEditingId(null)}
                />
              </div>
            ) : (
              <div
                key={r.id}
                className="flex items-start justify-between gap-2 py-1.5 px-2 bg-card-raised rounded-lg group"
              >
                {/* Person icon in front of the name (FB2 walkthrough): text-
                    only rows read as note lines rather than as people. Same
                    primitive the Contacts list uses, so the row here reads
                    as the same category anchor as everywhere else. */}
                <div className="flex items-start gap-2 min-w-0">
                  <ContactTypeIcon kind="person" size="sm" />
                  <div className="min-w-0 break-words">
                    <Link
                      to={`/contacts/persons/${r.person_id}`}
                      className="text-sm font-medium text-gray-900 hover:text-accent-500"
                    >
                      {r.person_first_name} {r.person_last_name}
                    </Link>
                    {r.role && <span className="ml-2 text-xs text-gray-500">{r.role}</span>}
                    {formatRelSpan(r.start_date, r.end_date) && (
                      <span className="ml-2 text-xs text-gray-400">
                        {formatRelSpan(r.start_date, r.end_date)}
                      </span>
                    )}
                    {r.notes && <p className="text-xs text-gray-400 truncate">{r.notes}</p>}
                  </div>
                </div>
                <div className={cx("flex gap-1 items-center flex-shrink-0", REVEAL_ON_HOVER)}>
                  <Button size="sm" variant="ghost" onClick={() => setEditingId(r.id)}>
                    Edit
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => deleteRel(r.id)}
                    aria-label={`Remove ${r.person_first_name} ${r.person_last_name}`}
                    title="Remove"
                  >
                    <Icon name="close" inline />
                  </Button>
                </div>
              </div>
            ),
          )
        )}
      </CardBody>
    </Card>
  );
}

// ── Main page ────────────────────────────────────────────────────

export default function CompanyDetailPage() {
  const { id } = useParams<{ id: string }>();
  const isNew = id === "new";
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const qc = useQueryClient();
  const { user } = useAuth();
  const tenants = useTenants();
  const [editing, setEditing] = useState(isNew);
  /* Fields a scan read off a document, handed over in router state by "Read as
   * contact" (FB10 Teil 2). Initial state only: the scan proposes, the person
   * looks at every field and presses Save — nothing was created behind their
   * back. Draft recovery is untouched by this, because recovery is never
   * automatic either (useFormDraft offers, it does not restore). */
  const prefill = (useLocation().state as { prefill?: Record<string, string> } | null)?.prefill;
  const [form, setForm] = useState<Record<string, string>>(isNew && prefill ? prefill : {});
  const [tenantId, setTenantId] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  // FB1 — same net as the person form; keyed per record.
  const draft = useFormDraft(
    `company-${id}`,
    { form, tenantId },
    { enabled: editing, dirty: Object.values(form).some((v) => v?.trim()) },
  );

  const backUrl = `/contacts?${searchParams.toString()}` || "/contacts";

  const { data: company, isLoading, isError } = useQuery<Company>({
    queryKey: ["company", id],
    queryFn: () => api.get(`/companies/${id}`).then((r) => r.data),
    enabled: !isNew,
  });

  const { data: allTags = [] } = useQuery<Tag[]>({
    queryKey: ["tags"],
    queryFn: () => api.get("/tags").then((r) => r.data),
  });

  // Our own company card. It is a normal contact in every other respect —
  // notes, tags, people, website and phone are edited right here — but the
  // fields that also print on invoices and contracts have one owner (D168).
  const isOwnCompany = company?.tenant_link_id != null;

  function startEdit() {
    if (company) {
      setForm({
        name: company.name,
        vat_number: company.vat_number ?? "",
        registration: company.registration ?? "",
        industry: company.industry ?? "",
        primary_address: company.primary_address ?? "",
        primary_email: company.primary_email ?? "",
        website: company.website ?? "",
        phone: company.phone ?? "",
        bank_name: company.bank_name ?? "",
        bank_account_holder: company.bank_account_holder ?? "",
        bank_account_number: company.bank_account_number ?? "",
        bank_branch_code: company.bank_branch_code ?? "",
        bank_swift_bic: company.bank_swift_bic ?? "",
        onedrive_folder_url: company.onedrive_folder_url ?? "",
      });
      setTenantId(company.tenant_id);
    }
    setEditing(true);
  }

  function handleChange(name: string, value: string) {
    setForm((f) => ({ ...f, [name]: value }));
  }

  async function save() {
    setSaving(true);
    setSaveError(null);
    try {
      const payload: Record<string, unknown> = {
        ...Object.fromEntries(Object.entries(form).map(([k, v]) => [k, v || null])),
        tenant_id: tenantId ?? user?.default_tenant_id ?? null,
      };
      // One of our own company cards (D168): Settings → Company owns these, and
      // the API rejects them by name. Stripping them here rather than relying on
      // the fields being read-only means a stale form state cannot turn a
      // perfectly ordinary save (a note, a website) into a 400.
      if (isOwnCompany) {
        for (const field of [...SETTINGS_OWNED_FIELDS, "name", "tenant_id", "status"]) {
          delete payload[field];
        }
      }
      if (isNew) {
        const res = await api.post("/companies", payload);
        qc.invalidateQueries({ queryKey: ["companies"] });
        draft.clear();
        navigate(`/contacts/companies/${res.data.id}`, { replace: true });
      } else {
        await api.put(`/companies/${id}`, payload);
        qc.invalidateQueries({ queryKey: ["company", id] });
        qc.invalidateQueries({ queryKey: ["companies"] });
        draft.clear();
        setEditing(false);
      }
    } catch {
      setSaveError("Could not save. Check the fields and try again.");
    } finally {
      setSaving(false);
    }
  }

  async function toggleTag(tag: Tag) {
    if (!company) return;
    const hasTag = company.tags.some((t) => t.id === tag.id);
    if (hasTag) await api.delete(`/companies/${company.id}/tags/${tag.id}`);
    else await api.post(`/companies/${company.id}/tags/${tag.id}`);
    qc.invalidateQueries({ queryKey: ["company", id] });
    qc.invalidateQueries({ queryKey: ["companies"] });
  }

  async function toggleArchive() {
    if (!company) return;
    await api.put(`/companies/${company.id}`, {
      status: company.status === "archived" ? "active" : "archived",
    });
    qc.invalidateQueries({ queryKey: ["company", id] });
    qc.invalidateQueries({ queryKey: ["companies"] });
  }

  async function deleteCompany() {
    if (!company) return;
    await api.delete(`/companies/${company.id}`);
    qc.invalidateQueries({ queryKey: ["companies"] });
    navigate(backUrl);
  }

  // Through `PageState` rather than a bare EmptyState: both of these replace
  // the WHOLE page, and since D155 that includes the notification bell and the
  // help link. See the primitive.
  if (!isNew && isLoading) return <PageState title="Company" state="loading" />;
  if (!isNew && isError) {
    return (
      <PageState
        title="Company"
        state="error"
        message="Could not load this company."
        action={
          <Link to="/contacts">
            <Button>Back to Contacts</Button>
          </Link>
        }
      />
    );
  }

  const c = company;
  const archived = c?.status === "archived";
  const companyName = c?.name ?? "New company";
  const canSave = isOwnCompany || Boolean(form.name?.trim());

  const detailsCard = (
    <Card>
      <CardHeader title={editing ? "Edit details" : "Details"} />
      <CardBody className="space-y-5">
        {editing ? (
          <>
            {isOwnCompany && <OwnCompanyNote />}
            {draft.recovered && (
              <DraftRecoveryBar
                savedAt={draft.recovered.savedAt}
                onRestore={() => {
                  const v = draft.restore();
                  if (!v) return;
                  setForm(v.form);
                  setTenantId(v.tenantId);
                }}
                onDiscard={draft.discard}
              />
            )}
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              {isOwnCompany ? (
                <SettingsOwnedField label="Company name" value={c?.name} className="sm:col-span-2" />
              ) : (
                <Field label="Company name *" htmlFor="name" className="sm:col-span-2">
                  <Input
                    id="name"
                    value={form.name ?? ""}
                    onChange={(e) => handleChange("name", e.target.value)}
                    autoFocus={isNew}
                  />
                </Field>
              )}
              {isOwnCompany ? (
                <SettingsOwnedField
                  label="Company"
                  value={tenants.find((t) => t.id === c?.tenant_id)?.display_name}
                />
              ) : (
                <Field
                  label="Company"
                  htmlFor="tenant"
                  hint="Which company recorded this contact. Both companies see it either way."
                >
                  <Select
                    id="tenant"
                    value={tenantId ?? user?.default_tenant_id ?? ""}
                    onChange={(e) => setTenantId(Number(e.target.value))}
                  >
                    {tenants.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.display_name}
                      </option>
                    ))}
                  </Select>
                </Field>
              )}
              <Field label="Industry" htmlFor="industry">
                <Input
                  id="industry"
                  value={form.industry ?? ""}
                  onChange={(e) => handleChange("industry", e.target.value)}
                />
              </Field>
              {isOwnCompany ? (
                <SettingsOwnedField label="Email" value={c?.primary_email} />
              ) : (
                <Field label="Email" htmlFor="email">
                  <Input
                    id="email"
                    type="email"
                    value={form.primary_email ?? ""}
                    onChange={(e) => handleChange("primary_email", e.target.value)}
                  />
                </Field>
              )}
              <Field label="Phone" htmlFor="phone">
                <Input
                  id="phone"
                  type="tel"
                  value={form.phone ?? ""}
                  onChange={(e) => handleChange("phone", e.target.value)}
                />
              </Field>
              <Field label="Website" htmlFor="website">
                <Input
                  id="website"
                  value={form.website ?? ""}
                  onChange={(e) => handleChange("website", e.target.value)}
                />
              </Field>
              {isOwnCompany ? (
                <>
                  <SettingsOwnedField label="VAT number" value={c?.vat_number} />
                  <SettingsOwnedField label="Registration" value={c?.registration} />
                  <SettingsOwnedField
                    label="Address"
                    value={c?.primary_address}
                    className="sm:col-span-2"
                  />
                </>
              ) : (
                <>
                  <Field label="VAT number" htmlFor="vat">
                    <Input
                      id="vat"
                      value={form.vat_number ?? ""}
                      onChange={(e) => handleChange("vat_number", e.target.value)}
                    />
                  </Field>
                  <Field label="Registration" htmlFor="registration">
                    <Input
                      id="registration"
                      value={form.registration ?? ""}
                      onChange={(e) => handleChange("registration", e.target.value)}
                    />
                  </Field>
                  <Field label="Address" htmlFor="address" className="sm:col-span-2">
                    <Input
                      id="address"
                      value={form.primary_address ?? ""}
                      onChange={(e) => handleChange("primary_address", e.target.value)}
                    />
                  </Field>
                </>
              )}
            </div>

            {/* Bank details of the supplier (FB2). On our own company cards
                these mirror the Tenant and are edited in Settings → Company —
                the SETTINGS_OWNED_FIELDS list keeps this form from posting
                them, so a stale draft cannot 400 the save. */}
            {!isOwnCompany && (
              <details
                className="border-t border-border pt-4"
                open={Boolean(
                  form.bank_name || form.bank_account_number || form.bank_account_holder,
                )}
              >
                <summary className="text-xs font-medium text-gray-500 uppercase tracking-wider cursor-pointer select-none">
                  Bank details
                </summary>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-3">
                  <Field label="Bank" htmlFor="c_bank_name">
                    <Input
                      id="c_bank_name"
                      value={form.bank_name ?? ""}
                      onChange={(e) => handleChange("bank_name", e.target.value)}
                    />
                  </Field>
                  <Field label="Account holder" htmlFor="c_bank_account_holder">
                    <Input
                      id="c_bank_account_holder"
                      value={form.bank_account_holder ?? ""}
                      onChange={(e) => handleChange("bank_account_holder", e.target.value)}
                    />
                  </Field>
                  <Field label="Account number" htmlFor="c_bank_account_number">
                    <Input
                      id="c_bank_account_number"
                      value={form.bank_account_number ?? ""}
                      onChange={(e) => handleChange("bank_account_number", e.target.value)}
                    />
                  </Field>
                  <Field label="Branch code" htmlFor="c_bank_branch_code">
                    <Input
                      id="c_bank_branch_code"
                      value={form.bank_branch_code ?? ""}
                      onChange={(e) => handleChange("bank_branch_code", e.target.value)}
                    />
                  </Field>
                  <Field label="SWIFT / BIC" htmlFor="c_bank_swift_bic" className="sm:col-span-2">
                    <Input
                      id="c_bank_swift_bic"
                      value={form.bank_swift_bic ?? ""}
                      onChange={(e) => handleChange("bank_swift_bic", e.target.value)}
                    />
                  </Field>
                </div>
              </details>
            )}

            {!isNew && c && <TagSection tags={c.tags} allTags={allTags} editing onToggle={toggleTag} />}

            {saveError && (
              <p className="text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">
                {saveError}
              </p>
            )}
            {/* Form footers are right-aligned, matching Modal (14-B). */}
            <div className="flex items-center justify-end gap-2 pt-4 border-t border-border">
              {!isNew && (
                <Button
                  variant="ghost"
                  onClick={() => {
                    setEditing(false);
                    setSaveError(null);
                  }}
                >
                  Cancel
                </Button>
              )}
              <Button variant="primary" onClick={save} disabled={saving || !canSave}>
                {saving ? "Saving…" : "Save"}
              </Button>
            </div>
          </>
        ) : (
          <>
            {/* View mode lists only fields that are filled in — the CRM card UX
                from scoping-decisions, and a promise rather than an
                optimisation. */}
            {isOwnCompany && <OwnCompanyNote />}
            {/* FB3 — same partition as the person card: filled fields in the
                grid, the rest on one muted line. Emails, phones and websites
                render as links; that lives in the primitive, not here. */}
            <FieldGrid
              fields={[
                { label: "Email", value: c?.primary_email, kind: "email" },
                { label: "Phone", value: c?.phone, kind: "phone" },
                { label: "Website", value: c?.website, kind: "url" },
                { label: "Industry", value: c?.industry },
                { label: "VAT", value: c?.vat_number },
                { label: "Registration", value: c?.registration },
                { label: "Address", value: c?.primary_address },
              ]}
            />
            {c && <TagSection tags={c.tags} allTags={allTags} editing={false} onToggle={toggleTag} />}
          </>
        )}
      </CardBody>
    </Card>
  );

  return (
    <div className="space-y-4">
      {/* Breadcrumb below the header — see PersonDetailPage: a pinned header
          paints an opaque strip over whatever sits within ~30px above it. */}
      <PageHeader
        title={
          <span className="flex items-center gap-2 flex-wrap">
            {companyName}
            {archived && <Badge tone="neutral">Deactivated</Badge>}
          </span>
        }
        subtitle={
          // The one line about a company someone actually opens this page to
          // see (FB2 — "people more prominent on company level"). Person count
          // rather than the first name, because a company card is a summary of
          // a group; the first person cannot represent the twenty behind them,
          // and industry is not a substitute — the town has three "Property
          // Services". Falls back to the industry so the line is never empty.
          c?.person_count
            ? `${c.person_count} ${c.person_count === 1 ? "person" : "people"} on file` +
              (c.industry ? ` · ${c.industry}` : "")
            : c?.industry ?? undefined
        }
        meta={c && <TenantBadge tenantId={c.tenant_id} short />}
        // A fragment, not a div: PageHeader counts DOM children for its "⋯", and
        // a wrapper makes four buttons one (MOB-MAIL). Edit comes first because
        // the first one stays painted on a phone.
        actions={
          !editing && !isNew && c && (
            <>
              <Button variant="primary" className="md:order-last" onClick={startEdit}>
                Edit
              </Button>
              <ContactQuickActions
                kind="company"
                id={c.id}
                name={companyName}
                email={c.primary_email}
              />
              {/* MEET-1 feedback A: on a phone the History card is far down the
                  page, so the recorder is reachable from the header too. */}
              <RecordMeetingButton type="company" id={c.id} label={companyName} />
            </>
          )
        }
      />

      <nav className="flex items-center gap-2 text-sm text-gray-400 max-md:hidden">
        <Link to={backUrl} className="hover:text-gray-700 hover:underline">
          Contacts
        </Link>
        <span aria-hidden>/</span>
        <span className="text-gray-700">{companyName}</span>
      </nav>

      {isNew ? (
        <div className="max-w-3xl">{detailsCard}</div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 items-start">
          {/* Left: what this company is and who belongs to it.
              PeopleSection moved above the details card (FB2 — "people more
              prominent on company level"): the ordinary reason for opening a
              company page is to find one of its people, not to check its VAT
              number. */}
          <div className="space-y-4">
            {c && <PeopleSection companyId={c.id} />}
            {detailsCard}
            {c && (
              <>
                <FolderLinkCard
                  apiBase="companies"
                  targetId={c.id}
                  value={c.onedrive_folder_url}
                  canEdit
                />
                <KbSection targetType="company" targetId={c.id} />
                {/* No "Other actions" on one of our own cards: the API refuses
                    both (409 on delete, 400 on archive), and a button that can
                    only fail is worse than no button. Removing the company
                    itself is a Settings → Company decision. */}
                {!isOwnCompany && (
                  <ContactActions
                    isArchived={archived}
                    onToggleArchive={toggleArchive}
                    onDelete={deleteCompany}
                  />
                )}
              </>
            )}
          </div>

          {/* Right: what has happened with them (decision 2026-07-10, E2). */}
          {c && (
            <div className="space-y-4">
              <HistorySection apiBase="companies" targetId={c.id} targetLabel={c.name} />
              <ContactMailsSection apiBase="companies" targetId={c.id} />
              <FinancialSection apiBase="companies" targetId={c.id} contact={c} />
              <ContactTasksSection apiBase="companies" targetId={c.id} contactLabel={c.name} />
            </div>
          )}
        </div>
      )}
    </div>
  );
}
