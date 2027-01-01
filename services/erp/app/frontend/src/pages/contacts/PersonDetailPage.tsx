import { useState } from "react";
import { useParams, useNavigate, Link, useSearchParams, useLocation } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { formatDate } from "@/lib/datetime";
import { api } from "@/lib/api";
import type { Person, Tag, Relationship, StaffRecordRef } from "@/lib/types";
import Icon from "@/components/Icon";
import { FieldGrid } from "@/components/DetailPrimitives";
import TenantBadge, { useTenants } from "@/components/TenantBadge";
import HistorySection from "@/components/contact/HistorySection";
import RecordMeetingButton from "@/components/meetings/RecordMeetingButton";
import ContactMailsSection from "@/components/contact/ContactMailsSection";
import ContactWhatsAppSection from "@/components/contact/ContactWhatsAppSection";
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
  TEXT_ACTION,
} from "@/components/ui";
import { useFormDraft } from "@/lib/useFormDraft";

// ── Staff record section (4g) ────────────────────────────────────
// Recorded employees land in the CRM as normal persons (scope-sync
// 2026-07-19); this section shows the employment FACT — company, position,
// active — which is CRM-visible cross-tenant like the badge itself. The
// personnel file behind it stays class-4: the link into /staff only renders
// when the viewer's active company is the employer (it would 404 otherwise).

function StaffRecordSection({ personId }: { personId: number }) {
  const { user } = useAuth();
  const { data: records = [] } = useQuery<StaffRecordRef[]>({
    queryKey: ["person-staff-records", personId],
    queryFn: () => api.get(`/persons/${personId}/staff-records`).then((r) => r.data),
  });
  if (records.length === 0) return null;

  return (
    <Card>
      <CardHeader title="Staff record" />
      <CardBody className="space-y-2">
        {records.map((rec) => (
          <div
            key={rec.employee_id}
            className="flex items-center justify-between gap-2 text-sm py-1.5 px-2 bg-card-raised rounded-lg"
          >
            <span className="flex items-center gap-2 min-w-0">
              <TenantBadge tenantId={rec.tenant_id} short />
              <span className="text-gray-700 truncate">
                {rec.position ?? rec.employment_type.replace("_", " ")}
                {!rec.is_active && <span className="text-gray-400"> · inactive</span>}
              </span>
            </span>
            {rec.tenant_id === user?.default_tenant_id ? (
              <Link
                to={`/staff/${rec.employee_id}`}
                className={cx(TEXT_ACTION, "whitespace-nowrap flex-shrink-0")}
              >
                Open staff record →
              </Link>
            ) : (
              <span
                className="text-xs text-gray-400 whitespace-nowrap flex-shrink-0"
                title="Personnel files are company-bound; switch your active company to open this one."
              >
                other company
              </span>
            )}
          </div>
        ))}
      </CardBody>
    </Card>
  );
}

// ── Relationships section ────────────────────────────────────────

function RelationshipsSection({ personId }: { personId: number }) {
  const qc = useQueryClient();
  const [adding, setAdding] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [companySearch, setCompanySearch] = useState("");
  const [selectedCompanyId, setSelectedCompanyId] = useState<number | null>(null);

  const relsKey = ["person-rels", personId];
  const { data: rels = [], isLoading } = useQuery<Relationship[]>({
    queryKey: relsKey,
    queryFn: () => api.get(`/persons/${personId}/relationships`).then((r) => r.data),
  });

  const { data: companies = [] } = useQuery({
    queryKey: ["companies", companySearch],
    queryFn: () =>
      api.get("/companies", { params: { search: companySearch || undefined } }).then((r) => r.data),
    enabled: adding,
  });

  function invalidate() {
    qc.invalidateQueries({ queryKey: relsKey });
  }

  function stopAdding() {
    setAdding(false);
    setSelectedCompanyId(null);
    setCompanySearch("");
  }

  async function deleteRel(relId: number) {
    await api.delete(`/relationships/${relId}`);
    invalidate();
  }

  return (
    <Card>
      <CardHeader
        title="Company affiliations"
        actions={
          !adding && (
            <Button size="sm" onClick={() => setAdding(true)}>
              Add affiliation
            </Button>
          )
        }
      />
      <CardBody className="space-y-2">
        {adding && (
          <div className="rounded-lg border border-border bg-card-raised p-3 space-y-3">
            <Field label="Company">
              <Input
                type="text"
                placeholder="Search company…"
                value={companySearch}
                onChange={(e) => {
                  setCompanySearch(e.target.value);
                  setSelectedCompanyId(null);
                }}
                autoFocus
              />
            </Field>
            {companies.length > 0 && !selectedCompanyId && (
              <div className="border border-border rounded-lg divide-y divide-border max-h-40 overflow-y-auto">
                {companies.slice(0, 8).map((c: { id: number; name: string }) => (
                  <button
                    key={c.id}
                    onClick={() => {
                      setSelectedCompanyId(c.id);
                      setCompanySearch(c.name);
                    }}
                    className="w-full max-md:min-h-[44px] text-left px-3 py-1.5 text-sm text-gray-700 hover:bg-gray-100 hover:text-gray-900"
                  >
                    {c.name}
                  </button>
                ))}
              </div>
            )}
            {selectedCompanyId ? (
              <RelationshipEditForm
                initial={{ role: "", start_date: "", end_date: "", notes: "" }}
                saveLabel="Add"
                onSave={async (values) => {
                  await api.post(`/persons/${personId}/relationships`, {
                    company_id: selectedCompanyId,
                    ...values,
                  });
                  invalidate();
                  stopAdding();
                }}
                onCancel={stopAdding}
              />
            ) : (
              <div className="flex justify-end">
                <Button variant="ghost" onClick={stopAdding}>
                  Cancel
                </Button>
              </div>
            )}
          </div>
        )}

        {isLoading ? (
          <p className="text-sm text-gray-400">Loading…</p>
        ) : rels.length === 0 ? (
          !adding && (
            <EmptyState
              compact
              title="No affiliations yet."
              hint="Which companies this person belongs to, and how."
            />
          )
        ) : (
          rels.map((r) =>
            editingId === r.id ? (
              <div key={r.id} className="rounded-lg border border-border bg-card-raised p-3 space-y-3">
                <p className="text-sm font-medium text-gray-900">{r.company_name}</p>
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
                {/* Company icon in front of the name (FB2 walkthrough): moving
                    the section up put it in front of the operator, but a row of
                    text-only names read as note lines rather than as
                    affiliations. The icon is a category anchor the eye lands
                    on before the name. Same primitive the Contacts list uses,
                    so the mental model stays one. */}
                <div className="flex items-start gap-2 min-w-0">
                  <ContactTypeIcon kind="company" size="sm" />
                  <div className="min-w-0 break-words">
                    <Link
                      to={`/contacts/companies/${r.company_id}`}
                      className="text-sm font-medium text-gray-900 hover:text-accent-500"
                    >
                      {r.company_name}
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
                    aria-label={`Remove affiliation with ${r.company_name}`}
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

export default function PersonDetailPage() {
  const { id } = useParams<{ id: string }>();
  const isNew = id === "new";
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const qc = useQueryClient();
  const { user } = useAuth();
  const tenants = useTenants();
  const [editing, setEditing] = useState(isNew);
  /* See CompanyDetailPage: fields a scan read off a document ("Read as
   * contact", FB10 Teil 2), seeded once and fully editable. */
  const prefill = (useLocation().state as { prefill?: Record<string, string> } | null)?.prefill;
  const [form, setForm] = useState<Record<string, string>>(isNew && prefill ? prefill : {});
  const [tenantId, setTenantId] = useState<number | null>(null);
  const [showBirthdayInCalendar, setShowBirthdayInCalendar] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  // FB1 — the form the operator lost to an expiry, so the one that gets the net first.
  // Keyed by record so a draft for contact 42 cannot surface in contact 43.
  const draft = useFormDraft(
    `person-${id}`,
    { form, tenantId, showBirthdayInCalendar },
    { enabled: editing, dirty: Object.values(form).some((v) => v?.trim()) },
  );

  // Back-link that preserves the list's filters.
  const backUrl = `/contacts?${searchParams.toString()}` || "/contacts";

  const { data: person, isLoading, isError } = useQuery<Person>({
    queryKey: ["person", id],
    queryFn: () => api.get(`/persons/${id}`).then((r) => r.data),
    enabled: !isNew,
  });

  const { data: allTags = [] } = useQuery<Tag[]>({
    queryKey: ["tags"],
    queryFn: () => api.get("/tags").then((r) => r.data),
  });

  // Does this contact also have a personnel file? (2026-08-07.) Same query key
  // as `StaffRecordSection` further down, so react-query serves both from one
  // request. It decides whether the bank block below is a field set or a
  // pointer — for a colleague the salary account lives in Staff, and the
  // backend refuses the write either way (`PUT /persons/{id}`).
  const { data: staffRecords = [] } = useQuery<StaffRecordRef[]>({
    queryKey: ["person-staff-records", id],
    queryFn: () => api.get(`/persons/${id}/staff-records`).then((r) => r.data),
    enabled: !isNew,
  });
  const isColleague = staffRecords.length > 0;

  function startEdit() {
    if (person) {
      setForm({
        first_name: person.first_name,
        last_name: person.last_name,
        birthday: person.birthday ?? "",
        primary_email: person.primary_email ?? "",
        secondary_email: person.secondary_email ?? "",
        phone: person.phone ?? "",
        phone_secondary: person.phone_secondary ?? "",
        address: person.address ?? "",
        website: person.website ?? "",
        profession: person.profession ?? "",
        bank_name: person.bank_name ?? "",
        bank_account_holder: person.bank_account_holder ?? "",
        bank_account_number: person.bank_account_number ?? "",
        bank_branch_code: person.bank_branch_code ?? "",
        bank_swift_bic: person.bank_swift_bic ?? "",
        onedrive_folder_url: person.onedrive_folder_url ?? "",
        language: person.language ?? "en",
      });
      setTenantId(person.tenant_id);
      setShowBirthdayInCalendar(person.show_birthday_in_calendar);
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
      const payload = {
        ...Object.fromEntries(Object.entries(form).map(([k, v]) => [k, v || null])),
        show_birthday_in_calendar: showBirthdayInCalendar,
        tenant_id: tenantId ?? user?.default_tenant_id ?? null,
        // GS-1: never null — English is the default, not "unknown".
        language: form.language === "de" ? "de" : "en",
      };
      if (isNew) {
        const res = await api.post("/persons", payload);
        qc.invalidateQueries({ queryKey: ["persons"] });
        draft.clear();
        navigate(`/contacts/persons/${res.data.id}`, { replace: true });
      } else {
        await api.put(`/persons/${id}`, payload);
        qc.invalidateQueries({ queryKey: ["person", id] });
        qc.invalidateQueries({ queryKey: ["persons"] });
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
    if (!person) return;
    const hasTag = person.tags.some((t) => t.id === tag.id);
    if (hasTag) await api.delete(`/persons/${person.id}/tags/${tag.id}`);
    else await api.post(`/persons/${person.id}/tags/${tag.id}`);
    qc.invalidateQueries({ queryKey: ["person", id] });
    qc.invalidateQueries({ queryKey: ["persons"] });
  }

  async function toggleArchive() {
    if (!person) return;
    await api.put(`/persons/${person.id}`, { is_archived: !person.is_archived });
    qc.invalidateQueries({ queryKey: ["person", id] });
    qc.invalidateQueries({ queryKey: ["persons"] });
  }

  async function deletePerson() {
    if (!person) return;
    await api.delete(`/persons/${person.id}`);
    qc.invalidateQueries({ queryKey: ["persons"] });
    navigate(backUrl);
  }

  // See `PageState`: a page-replacing return has to bring the header with it.
  if (!isNew && isLoading) {
    return <PageState title="Contact" state="loading" />;
  }
  if (!isNew && isError) {
    return (
      <PageState
        title="Contact"
        state="error"
        message="Could not load this contact."
        action={
          <Link to="/contacts">
            <Button>Back to Contacts</Button>
          </Link>
        }
      />
    );
  }

  const p = person;
  const personName = p ? `${p.first_name} ${p.last_name}` : "New person";
  const canSave = Boolean(form.first_name?.trim() && form.last_name?.trim());

  const detailsCard = (
    <Card>
      <CardHeader title={editing ? "Edit details" : "Details"} />
      <CardBody className="space-y-5">
        {editing ? (
          <>
            {draft.recovered && (
              <DraftRecoveryBar
                savedAt={draft.recovered.savedAt}
                onRestore={() => {
                  const v = draft.restore();
                  if (!v) return;
                  setForm(v.form);
                  setTenantId(v.tenantId);
                  setShowBirthdayInCalendar(v.showBirthdayInCalendar);
                }}
                onDiscard={draft.discard}
              />
            )}
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <Field label="First name *" htmlFor="first-name">
                <Input
                  id="first-name"
                  value={form.first_name ?? ""}
                  onChange={(e) => handleChange("first_name", e.target.value)}
                  autoFocus={isNew}
                />
              </Field>
              <Field label="Last name *" htmlFor="last-name">
                <Input
                  id="last-name"
                  value={form.last_name ?? ""}
                  onChange={(e) => handleChange("last_name", e.target.value)}
                />
              </Field>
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
              <Field label="Birthday" htmlFor="birthday">
                <Input
                  id="birthday"
                  type="date"
                  value={form.birthday ?? ""}
                  onChange={(e) => handleChange("birthday", e.target.value)}
                />
                <label className="flex items-center gap-1.5 pt-1 text-xs text-gray-500 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={showBirthdayInCalendar}
                    onChange={(e) => setShowBirthdayInCalendar(e.target.checked)}
                  />
                  Show in company calendar
                </label>
              </Field>
              <Field label="Email (primary)" htmlFor="email">
                <Input
                  id="email"
                  type="email"
                  value={form.primary_email ?? ""}
                  onChange={(e) => handleChange("primary_email", e.target.value)}
                />
              </Field>
              <Field label="Email (secondary)" htmlFor="email2">
                <Input
                  id="email2"
                  type="email"
                  value={form.secondary_email ?? ""}
                  onChange={(e) => handleChange("secondary_email", e.target.value)}
                />
              </Field>
              <Field label="Phone" htmlFor="phone">
                <Input
                  id="phone"
                  type="tel"
                  value={form.phone ?? ""}
                  onChange={(e) => handleChange("phone", e.target.value)}
                />
              </Field>
              <Field label="Phone 2" htmlFor="phone2">
                <Input
                  id="phone2"
                  type="tel"
                  value={form.phone_secondary ?? ""}
                  onChange={(e) => handleChange("phone_secondary", e.target.value)}
                />
              </Field>
              <Field label="Address" htmlFor="address" className="sm:col-span-2">
                <Input
                  id="address"
                  value={form.address ?? ""}
                  onChange={(e) => handleChange("address", e.target.value)}
                />
              </Field>
              <Field
                label="Profession"
                htmlFor="profession"
                hint="For one-person suppliers where opening a Company is more than the record needs."
              >
                <Input
                  id="profession"
                  value={form.profession ?? ""}
                  onChange={(e) => handleChange("profession", e.target.value)}
                  placeholder="e.g. Landscape gardener"
                />
              </Field>
              <Field
                label="Guest language"
                htmlFor="language"
                hint="Guest emails and guest-site links for this contact's stays."
              >
                <Select
                  id="language"
                  value={form.language === "de" ? "de" : "en"}
                  onChange={(e) => handleChange("language", e.target.value)}
                >
                  <option value="en">English</option>
                  <option value="de">German</option>
                </Select>
              </Field>
              <Field label="Website" htmlFor="website">
                <Input
                  id="website"
                  type="url"
                  value={form.website ?? ""}
                  onChange={(e) => handleChange("website", e.target.value)}
                  placeholder="example.com"
                />
              </Field>
            </div>

            {/* Bank details (FB2). Read-only view lives in the Financial info
                card on the right; editing them next to the other master data
                keeps "Save" as one click for someone updating a supplier's new
                account and the phone number they gave with it.

                For a COLLEAGUE it is a pointer instead (2026-08-07). Two
                editable copies of one salary account is one number too many,
                and the personnel file is where payroll reads and where the
                change log records who moved it. The fields are not merely
                hidden: `PUT /persons/{id}` refuses the write, so this is the
                screen agreeing with the rule rather than the only thing
                enforcing it. */}
            {isColleague ? (
              <div className="border-t border-border pt-4">
                <p className="text-xs font-medium text-gray-500 uppercase tracking-wider">
                  Bank details
                </p>
                <p className="text-xs text-gray-400 mt-1.5">
                  This contact is on staff, so their salary account is kept in the personnel
                  record under Staff — one account, in the place payroll reads it from.
                </p>
              </div>
            ) : (
            <details className="border-t border-border pt-4" open={
              Boolean(form.bank_name || form.bank_account_number || form.bank_account_holder)
            }>
              <summary className="text-xs font-medium text-gray-500 uppercase tracking-wider cursor-pointer select-none">
                Bank details
              </summary>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-3">
                <Field label="Bank" htmlFor="bank_name">
                  <Input
                    id="bank_name"
                    value={form.bank_name ?? ""}
                    onChange={(e) => handleChange("bank_name", e.target.value)}
                  />
                </Field>
                <Field label="Account holder" htmlFor="bank_account_holder">
                  <Input
                    id="bank_account_holder"
                    value={form.bank_account_holder ?? ""}
                    onChange={(e) => handleChange("bank_account_holder", e.target.value)}
                  />
                </Field>
                <Field label="Account number" htmlFor="bank_account_number">
                  <Input
                    id="bank_account_number"
                    value={form.bank_account_number ?? ""}
                    onChange={(e) => handleChange("bank_account_number", e.target.value)}
                  />
                </Field>
                <Field label="Branch code" htmlFor="bank_branch_code">
                  <Input
                    id="bank_branch_code"
                    value={form.bank_branch_code ?? ""}
                    onChange={(e) => handleChange("bank_branch_code", e.target.value)}
                  />
                </Field>
                <Field label="SWIFT / BIC" htmlFor="bank_swift_bic" className="sm:col-span-2">
                  <Input
                    id="bank_swift_bic"
                    value={form.bank_swift_bic ?? ""}
                    onChange={(e) => handleChange("bank_swift_bic", e.target.value)}
                  />
                </Field>
              </div>
            </details>
            )}

            {!isNew && p && (
              <TagSection tags={p.tags} allTags={allTags} editing onToggle={toggleTag} />
            )}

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
            {/* FB3 — `FieldGrid` partitions: what is filled becomes fields,
                what is not becomes one muted "Not recorded" line. FB2's grey
                dash per field admitted the gap but still spent a full row on
                it, so a sparse contact was mostly absence. */}
            <FieldGrid
              fields={[
                { label: "Profession", value: p?.profession },
                { label: "Email", value: p?.primary_email, kind: "email" },
                { label: "Phone", value: p?.phone, kind: "phone" },
                { label: "Email 2", value: p?.secondary_email, kind: "email" },
                { label: "Phone 2", value: p?.phone_secondary, kind: "phone" },
                { label: "Website", value: p?.website, kind: "url" },
                {
                  label: "Birthday",
                  value: p?.birthday
                    ? `${formatDate(p.birthday)}${p.show_birthday_in_calendar ? " (shown in calendar)" : ""}`
                    : undefined,
                },
                { label: "Address", value: p?.address },
                { label: "Guest language", value: p ? (p.language === "de" ? "German" : "English") : undefined },
              ]}
            />
            {p && <TagSection tags={p.tags} allTags={allTags} editing={false} onToggle={toggleTag} />}
          </>
        )}
      </CardBody>
    </Card>
  );

  return (
    <div className="space-y-4">
      {/* The breadcrumb sits BELOW the header since 23-B, on every detail page.
          The header is pinned now and paints an opaque strip above itself to
          cover <main>'s padding — anything within ~30px above it gets painted
          over, which is the same rule §7b states for StickyToolbar and which I
          missed when the header inherited that anatomy. Measured on this page:
          the breadcrumb sat at y 30–55 and the strip at y 45–75, so its lower
          third was covered at rest (the operator’s find, and the reason the sticky
          header cannot have anything above it). */}
      <PageHeader
        title={
          <span className="flex items-center gap-2 flex-wrap">
            {personName}
            {p?.is_archived && <Badge tone="neutral">Deactivated</Badge>}
          </span>
        }
        subtitle={
          // Primary affiliation right under the name — the first thing anyone
          // opens this page to check ("who does she work for"), moved off
          // the sidebar section and into the header where it does not require
          // scrolling to see. Falls back to the profession line for the
          // one-person-supplier case (a person, a person).
          p?.companies?.length
            ? p.companies.length === 1
              ? p.companies[0].role
                ? `${p.companies[0].role} at ${p.companies[0].name}`
                : p.companies[0].name
              : `${p.companies[0].name} · ${p.companies.length - 1} more`
            : p?.profession ?? undefined
        }
        meta={p && <TenantBadge tenantId={p.tenant_id} short />}
        // A fragment, not a div: PageHeader counts DOM children for its "⋯", and
        // a wrapper makes four buttons one (MOB-MAIL). Edit comes first because
        // the first one stays painted on a phone.
        actions={
          !editing && !isNew && p && (
            <>
              <Button variant="primary" className="md:order-last" onClick={startEdit}>
                Edit
              </Button>
              <ContactQuickActions
                kind="person"
                id={p.id}
                name={personName}
                email={p.primary_email}
              />
              {/* MEET-1 feedback A: on a phone the History card is far down the
                  page, so the recorder is reachable from the header too. */}
              <RecordMeetingButton type="person" id={p.id} label={personName} />
            </>
          )
        }
      />

      <nav className="flex items-center gap-2 text-sm text-gray-400 max-md:hidden">
        <Link to={backUrl} className="hover:text-gray-700 hover:underline">
          Contacts
        </Link>
        <span aria-hidden>/</span>
        <span className="text-gray-700">{personName}</span>
      </nav>

      {isNew ? (
        // Nothing else exists yet for a contact that has no id, so the form
        // keeps a readable line length instead of stretching to a half screen
        // with an empty column beside it (D51).
        <div className="max-w-3xl">{detailsCard}</div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 items-start">
          {/* Left: who this is and what they are attached to.
              Affiliations moved above the details card (FB2 — "company
              affiliations need to be more prominent at people level"). They
              are what half the visits to this page are for — knowing which
              company someone belongs to, before reading their phone number. */}
          <div className="space-y-4">
            {p && <RelationshipsSection personId={p.id} />}
            {p && <StaffRecordSection personId={p.id} />}
            {detailsCard}
            {p && (
              <>
                {/* The folder link is next to the details it complements —
                    "here is who they are, and here is where their paperwork
                    is". Rendered even without a link (so someone can add
                    one), hidden entirely on isNew because the record has no
                    id to write to yet. */}
                <FolderLinkCard
                  apiBase="persons"
                  targetId={p.id}
                  value={p.onedrive_folder_url}
                  canEdit
                />
                <KbSection targetType="person" targetId={p.id} />
                <ContactActions
                  isArchived={p.is_archived}
                  onToggleArchive={toggleArchive}
                  onDelete={deletePerson}
                />
              </>
            )}
          </div>

          {/* Right: what has happened with them (decision 2026-07-10, E2). */}
          {p && (
            <div className="space-y-4">
              <HistorySection apiBase="persons" targetId={p.id} targetLabel={`${p.first_name} ${p.last_name}`.trim()} />
              <ContactMailsSection apiBase="persons" targetId={p.id} />
              <ContactWhatsAppSection personId={p.id} personName={`${p.first_name} ${p.last_name}`.trim()} />
              <FinancialSection apiBase="persons" targetId={p.id} contact={p} />
              <ContactTasksSection
                apiBase="persons"
                targetId={p.id}
                contactLabel={`${p.first_name} ${p.last_name}`}
              />
            </div>
          )}
        </div>
      )}
    </div>
  );
}
