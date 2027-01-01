import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { formatDate } from "@/lib/datetime";
import { api } from "@/lib/api";
import Icon from "@/components/Icon";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  Field,
  FLAT_ON_PHONE,
  Input,
  PageHeader,
  ROW_LEAD,
  Segmented,
  Select,
  Textarea,
  TOUCH_TARGET,
  cx,
} from "@/components/ui";
import { FieldGrid, SectionHeading } from "@/components/DetailPrimitives";
import { useToast } from "@/components/Toast";
import { DOC_TYPE_LABELS, fetchBlob, formatBytes } from "@/lib/staffFormat";
import type {
  MyDocument,
  MyEmployee,
  MyLeaveContext,
  MyLeavePreview,
  MyProfile,
  MyReview,
} from "@/lib/types";

/**
 * "My page" — the self-service area of an employee login (Session 12, D47).
 *
 * Everything here talks to /api/v1/me/..., where no other person's record is
 * addressable. It is deliberately NOT a filtered view of the Staff module: a
 * colleague with full Staff access still manages other people over there, while
 * their own leave runs through here.
 *
 * Nothing on this page reveals salary, bank details or ID numbers — those stay
 * in the personnel file.
 */

/** An entry in a list of this page: the text first, and what stands beside it goes
 *  below it where there is no room. */
const ENTRY =
  "flex flex-wrap items-center gap-x-3 gap-y-1 border border-gray-100 rounded-lg px-3 py-2 bg-gray-50";

type Section = "profile" | "documents" | "leave" | "review";

const SECTIONS: { value: Section; label: string }[] = [
  { value: "profile", label: "My details" },
  { value: "documents", label: "Documents" },
  { value: "leave", label: "Leave" },
  { value: "review", label: "Annual review" },
];

function StatusBadge({ status }: { status: string }) {
  const tone =
    status === "approved"
      ? "success"
      : status === "rejected"
      ? "danger"
      : status === "cancelled"
      ? "neutral"
      : "warning";
  return (
    <Badge tone={tone} className="capitalize">
      {status}
    </Badge>
  );
}

function LeaveSection({ employeeId }: { employeeId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [form, setForm] = useState({
    leave_type_id: 0,
    start_date: "",
    end_date: "",
    half_day: false,
    reason: "",
  });
  const [preview, setPreview] = useState<MyLeavePreview | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const { data, isLoading } = useQuery<MyLeaveContext>({
    queryKey: ["me-leave", employeeId],
    queryFn: () => api.get(`/me/staff/${employeeId}/leave`).then((r) => r.data),
  });

  async function runPreview(next: typeof form) {
    if (!next.leave_type_id || !next.start_date || !next.end_date) {
      setPreview(null);
      return;
    }
    try {
      const r = await api.post<MyLeavePreview>(`/me/staff/${employeeId}/leave-preview`, {
        leave_type_id: next.leave_type_id,
        start_date: next.start_date,
        end_date: next.end_date,
        half_day: next.half_day,
      });
      setPreview(r.data);
    } catch {
      setPreview(null);
    }
  }

  function update(patch: Partial<typeof form>) {
    const next = { ...form, ...patch };
    setForm(next);
    void runPreview(next);
  }

  async function submit() {
    setSubmitting(true);
    try {
      await api.post(`/me/staff/${employeeId}/leave-requests`, {
        leave_type_id: form.leave_type_id,
        start_date: form.start_date,
        end_date: form.end_date,
        half_day: form.half_day,
        reason: form.reason || null,
      });
      toast("Leave request submitted");
      setForm({ leave_type_id: 0, start_date: "", end_date: "", half_day: false, reason: "" });
      setPreview(null);
      qc.invalidateQueries({ queryKey: ["me-leave", employeeId] });
    } catch (err) {
      toast(
        axios.isAxiosError(err)
          ? err.response?.data?.detail ?? "Could not submit the request."
          : "Could not submit the request.",
        "error"
      );
    } finally {
      setSubmitting(false);
    }
  }

  async function withdraw(requestId: number) {
    try {
      await api.post(`/me/staff/${employeeId}/leave-requests/${requestId}/cancel`);
      toast("Request withdrawn");
      qc.invalidateQueries({ queryKey: ["me-leave", employeeId] });
    } catch (err) {
      toast(
        axios.isAxiosError(err)
          ? err.response?.data?.detail ?? "Could not withdraw the request."
          : "Could not withdraw the request.",
        "error"
      );
    }
  }

  if (isLoading || !data) return <p className="text-sm text-gray-400">Loading…</p>;

  const canSubmit =
    form.leave_type_id > 0 &&
    form.start_date !== "" &&
    form.end_date !== "" &&
    !preview?.blocking_error &&
    !submitting;

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-sm font-semibold text-gray-900">Your leave balance</h2>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-2 mt-2">
          {data.balance.items.map((item) => (
            <div key={item.leave_type_id} className="border border-gray-100 rounded-lg p-3 bg-gray-50">
              <p className="text-xs text-gray-500">{item.name_display}</p>
              <p className="text-lg font-semibold text-gray-900">
                {item.remaining_days ?? "—"}
              </p>
              <p className="text-xs text-gray-400">
                {item.remaining_days === null
                  ? "Not quota tracked"
                  : `${item.used_days} used of ${item.entitled_days}`}
              </p>
            </div>
          ))}
        </div>
      </div>

      <div className="border-t border-gray-100 pt-4">
        <h2 className="text-sm font-semibold text-gray-900">Request leave</h2>
        {/* The dates carry labels: an iPhone draws an empty date field as an
            empty box, and nothing said which of the two was the first day. */}
        <div className="grid grid-cols-2 md:grid-cols-3 gap-2 mt-2">
          <Field label="Type of leave" htmlFor="leave-type" className="max-md:col-span-2">
            <Select
              id="leave-type"
              value={form.leave_type_id}
              onChange={(e) => update({ leave_type_id: Number(e.target.value) })}
            >
              <option value={0}>Select leave type…</option>
              {data.types.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name_display}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="First day" htmlFor="leave-start">
            <Input
              id="leave-start"
              type="date"
              value={form.start_date}
              onChange={(e) => update({ start_date: e.target.value })}
            />
          </Field>
          <Field label="Last day" htmlFor="leave-end">
            <Input
              id="leave-end"
              type="date"
              value={form.end_date}
              onChange={(e) => update({ end_date: e.target.value })}
            />
          </Field>
        </div>
        <Field label="Reason (optional)" htmlFor="leave-reason" className="mt-2">
          <Input
            id="leave-reason"
            value={form.reason}
            onChange={(e) => setForm((f) => ({ ...f, reason: e.target.value }))}
          />
        </Field>

        {preview && (
          <div className="mt-2 space-y-1">
            {preview.blocking_error ? (
              <p className="text-xs text-red-600 bg-red-50 rounded px-2 py-1.5">
                {preview.blocking_error}
              </p>
            ) : (
              <p className="text-xs text-gray-600">
                {preview.workdays_count} working day
                {preview.workdays_count === "1" ? "" : "s"}
              </p>
            )}
            {preview.peak_season_conflict && (
              <p className="text-xs text-amber-700 bg-amber-50 rounded px-2 py-1.5">
                This falls into a peak season. You can still submit it; the office will decide.
              </p>
            )}
            {preview.accrual_shortfall_days && (
              <p className="text-xs text-amber-700 bg-amber-50 rounded px-2 py-1.5">
                This is {preview.accrual_shortfall_days} day(s) ahead of what you have accrued
                so far.
              </p>
            )}
          </div>
        )}

        <Button variant="primary" className="mt-3" onClick={submit} disabled={!canSubmit}>
          {submitting ? "Submitting…" : "Submit request"}
        </Button>
      </div>

      <div className="border-t border-gray-100 pt-4">
        <h2 className="text-sm font-semibold text-gray-900">Your requests</h2>
        {data.requests.length === 0 ? (
          <EmptyState
            compact
            title="No leave requests yet."
            hint="Anything you file, and what it did to your balance, shows up here."
          />
        ) : (
          <div className="space-y-1.5 mt-2">
            {data.requests.map((req) => (
              <div key={req.id} className={ENTRY}>
                <div className={ROW_LEAD}>
                  <p className="text-base md:text-sm text-gray-900">{req.leave_type_name}</p>
                  <p className="text-sm md:text-xs text-gray-500">
                    {formatDate(req.start_date)} to {formatDate(req.end_date)} · {req.workdays_count} day
                    {req.workdays_count === "1" ? "" : "s"}
                    {req.half_day && " (half day)"}
                  </p>
                  {req.decision_note && (
                    <p className="text-sm md:text-xs text-gray-500 mt-0.5">Note: {req.decision_note}</p>
                  )}
                </div>
                <div className="flex items-center gap-3">
                  <StatusBadge status={req.status} />
                  {req.status === "submitted" && (
                    <Button size="sm" onClick={() => withdraw(req.id)}>Withdraw</Button>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

function ReviewSection({ employeeId }: { employeeId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [drafts, setDrafts] = useState<Record<number, Partial<MyReview>>>({});

  const { data = [], isLoading } = useQuery<MyReview[]>({
    queryKey: ["me-reviews", employeeId],
    queryFn: () => api.get(`/me/staff/${employeeId}/reviews`).then((r) => r.data),
  });

  async function save(review: MyReview, release: boolean) {
    const draft = drafts[review.id] ?? {};
    try {
      await api.patch(`/me/staff/${employeeId}/reviews/${review.id}`, {
        employee_highlights: draft.employee_highlights ?? review.employee_highlights,
        employee_lowlights: draft.employee_lowlights ?? review.employee_lowlights,
        employee_general: draft.employee_general ?? review.employee_general,
      });
      if (release) {
        await api.post(`/me/staff/${employeeId}/reviews/${review.id}/release`);
      }
      toast(release ? "Shared with your manager" : "Saved");
      qc.invalidateQueries({ queryKey: ["me-reviews", employeeId] });
    } catch (err) {
      toast(
        axios.isAxiosError(err) ? err.response?.data?.detail ?? "Could not save." : "Could not save.",
        "error"
      );
    }
  }

  if (isLoading) return <p className="text-sm text-gray-400">Loading…</p>;
  if (data.length === 0) {
    return (
      <EmptyState
        compact
        title="No annual review has been opened for you yet."
        hint="One is opened on your work anniversary; you fill in your half before the meeting."
      />
    );
  }

  return (
    <div className="space-y-4">
      {data.map((review) => {
        const draft = drafts[review.id] ?? {};
        const value = (field: keyof MyReview) =>
          (draft[field] as string | undefined) ?? ((review[field] as string | null) ?? "");
        const locked = review.employee_input_released || review.status === "completed";
        return (
          <div key={review.id} className="border border-gray-100 rounded-lg p-4 space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-semibold text-gray-900">Review {review.year}</h3>
              <StatusBadge status={review.status} />
              {review.employee_input_released && (
                <span className="text-xs text-gray-500">shared with your manager</span>
              )}
            </div>

            {(["employee_highlights", "employee_lowlights", "employee_general"] as const).map(
              (field) => (
                <Field
                  key={field}
                  htmlFor={`${field}-${review.id}`}
                  label={
                    field === "employee_highlights"
                      ? "What went well"
                      : field === "employee_lowlights"
                      ? "What was difficult"
                      : "Anything else"
                  }
                >
                  <Textarea
                    id={`${field}-${review.id}`}
                    disabled={locked}
                    value={value(field)}
                    onChange={(e) =>
                      setDrafts((d) => ({
                        ...d,
                        [review.id]: { ...d[review.id], [field]: e.target.value },
                      }))
                    }
                  />
                </Field>
              )
            )}

            {!locked && (
              <div className="flex flex-wrap gap-2">
                <Button onClick={() => save(review, false)}>Save draft</Button>
                <Button variant="primary" onClick={() => save(review, true)}>Share with manager</Button>
              </div>
            )}

            <div className="border-t border-gray-100 pt-3">
              <p className="text-xs font-medium text-gray-500 uppercase tracking-wide">
                Your manager's notes
              </p>
              {review.manager_input_withheld ? (
                <p className="text-xs text-gray-400 mt-1">
                  Your manager has not shared their notes yet.
                </p>
              ) : (
                <div className="text-xs text-gray-700 mt-1 space-y-1 whitespace-pre-wrap">
                  {review.manager_highlights && <p>{review.manager_highlights}</p>}
                  {review.manager_lowlights && <p>{review.manager_lowlights}</p>}
                  {review.manager_general && <p>{review.manager_general}</p>}
                </div>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}

const LABELS: Record<string, string> = {
  male: "Male", female: "Female", other: "Other", prefer_not_to_say: "Prefer not to say",
  single: "Single", married: "Married", divorced: "Divorced",
  widowed: "Widowed", life_partner: "Life partner",
  permanent: "Permanent", part_time: "Part-time", casual: "Casual",
  contractor: "Contractor",
};

/** Own address and phone — the two fields that are the employee's to correct
 *  (2026-08-07).
 *
 *  FB6 made this whole screen read-only, and that was right for what it holds:
 *  a salary account, an ID number and a hire date are what the office and a
 *  signed contract agree on. Address and phone are not that. Nobody knows them
 *  better than the person themself, and the read-only version meant someone who
 *  moved had to ask and then hope — while the employment contract, which prints
 *  the address out of the personnel file, quietly kept the old one.
 *
 *  What makes it safe to open is the write-through underneath: this saves into
 *  the personnel record, and `identity_sync` carries it to the contact card and
 *  to a second record if this person also works for the other company. There is
 *  no version of the change that only some screens see.
 *
 *  The bank block stays where it is, deliberately — that is where salary GOES,
 *  and a self-service field would let a hijacked login redirect a wage.
 */
function ContactSection({ employeeId, profile }: { employeeId: number; profile: MyProfile }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [address, setAddress] = useState(profile.address ?? "");
  const [phone, setPhone] = useState(profile.phone ?? "");

  async function save() {
    setBusy(true);
    try {
      await api.patch(`/me/staff/${employeeId}/contact`, {
        address: address.trim() || null,
        phone: phone.trim() || null,
      });
      toast("Saved. Your contact card is updated too.");
      setEditing(false);
      qc.invalidateQueries({ queryKey: ["me-profile", employeeId] });
    } catch {
      toast("Could not save that.", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <SectionHeading title="Contact" />
      {editing ? (
        <div className="space-y-2">
          <Field label="Address" htmlFor="me-address">
            <Input id="me-address" value={address} onChange={(ev) => setAddress(ev.target.value)} />
          </Field>
          <Field label="Phone" htmlFor="me-phone">
            <Input id="me-phone" type="tel" value={phone} onChange={(ev) => setPhone(ev.target.value)} />
          </Field>
          <p className="text-xs text-gray-400">
            Your email address is how you sign in, so the office changes that one.
          </p>
          <div className="flex gap-2 pt-1">
            <Button variant="primary" onClick={save} disabled={busy}>
              {busy ? "Saving…" : "Save"}
            </Button>
            <Button onClick={() => setEditing(false)} disabled={busy}>Cancel</Button>
          </div>
        </div>
      ) : (
        <>
          <FieldGrid
            fields={[
              { label: "Email", value: profile.email, kind: "email" },
              { label: "Phone", value: profile.phone, kind: "phone" },
              { label: "Address", value: profile.address },
            ]}
          />
          <button
            onClick={() => {
              setAddress(profile.address ?? "");
              setPhone(profile.phone ?? "");
              setEditing(true);
            }}
            className={cx("text-left text-sm md:text-xs text-accent-500 hover:underline", TOUCH_TARGET)}
          >
            Moved or got a new number? Update it here
          </button>
        </>
      )}
    </>
  );
}

/** Own master data (FB6, the operator: "eigenes profil / stammdaten").
 *
 *  Read-only, and the page says why rather than leaving the reader to wonder:
 *  these values print on the contract, the SARS export and the information
 *  form, so changing one is a decision the office records, not a field edit.
 *
 *  Built on `FieldGrid` so the FB3 rule holds here too — filled fields in the
 *  grid, everything missing on one muted line instead of a screen of blanks.
 */
function ProfileSection({ employeeId }: { employeeId: number }) {
  const { data, isLoading } = useQuery<MyProfile>({
    queryKey: ["me-profile", employeeId],
    queryFn: () => api.get(`/me/staff/${employeeId}/profile`).then((r) => r.data),
  });

  if (isLoading || !data) return <p className="text-sm text-gray-400">Loading…</p>;

  return (
    <div className="space-y-4">
      <SectionHeading title="Employment" flush />
      <FieldGrid
        fields={[
          { label: "Company", value: data.company_name },
          { label: "Position", value: data.position },
          { label: "Type", value: LABELS[data.employment_type] ?? data.employment_type },
          { label: "Hired", value: data.hire_date ? formatDate(data.hire_date) : null },
          {
            label: "Working hours per day",
            value: data.working_hours_per_day ? `${Number(data.working_hours_per_day)} hours` : null,
          },
          {
            label: "Working days per week",
            value: data.working_days_per_week ? `${data.working_days_per_week} days` : null,
          },
        ]}
      />

      <ContactSection employeeId={employeeId} profile={data} />

      <SectionHeading title="Personal" />
      <FieldGrid
        fields={[
          { label: "Date of birth", value: data.date_of_birth ? formatDate(data.date_of_birth) : null },
          { label: "Gender", value: data.gender ? LABELS[data.gender] ?? data.gender : null },
          {
            label: "Marital status",
            value: data.marital_status ? LABELS[data.marital_status] ?? data.marital_status : null,
          },
          { label: "Nationality", value: data.nationality },
        ]}
      />

      <SectionHeading title={data.tax_registrations ? "Identification, tax and UIF" : "Identification and tax"} />
      <FieldGrid
        fields={[
          { label: "ID / passport number", value: data.id_number },
          { label: "VAT / tax number", value: data.tax_number },
          ...(data.tax_registrations
            ? [
                { label: "SARS income tax ref.", value: data.sars_income_tax_ref },
                { label: "UIF reference no.", value: data.uif_reference_no },
              ]
            : []),
          ...(data.work_permit_required
            ? [
                { label: "Work permit number", value: data.work_permit_number },
                {
                  label: "Work permit expires",
                  value: data.work_permit_expires ? formatDate(data.work_permit_expires) : null,
                },
              ]
            : []),
        ]}
      />

      <SectionHeading title="Salary account" />
      <FieldGrid
        fields={[
          { label: "Bank", value: data.bank_name },
          { label: "Account number", value: data.bank_account_number },
          { label: "Branch code", value: data.bank_branch_code },
          { label: "Account holder", value: data.bank_account_holder },
        ]}
      />

      <p className="text-xs text-gray-400">
        This is what the office has on file. Your address and phone are yours to correct
        above. For anything else — a bank account, an ID number, a date — tell them and
        they will change it here, which keeps your contract and your payslip in step.
      </p>
    </div>
  );
}

/** The own documents (FB6). The whole file, not a chosen subset: what an
 *  employer keeps about someone is theirs to see. Two kinds, as everywhere in
 *  Staff — an upload streams through the authenticated endpoint, a OneDrive
 *  link (D166) opens in a new tab because there is nothing on the server. */
function DocumentsSection({ employeeId }: { employeeId: number }) {
  const toast = useToast();
  const { data = [], isLoading } = useQuery<MyDocument[]>({
    queryKey: ["me-documents", employeeId],
    queryFn: () => api.get(`/me/staff/${employeeId}/documents`).then((r) => r.data),
  });

  async function download(doc: MyDocument) {
    try {
      await fetchBlob(`/me/staff/${employeeId}/documents/${doc.id}/download`, {
        filename: doc.filename,
      });
    } catch {
      toast("Could not download that document.", "error");
    }
  }

  if (isLoading) return <p className="text-sm text-gray-400">Loading…</p>;
  if (data.length === 0) {
    return (
      <EmptyState
        compact
        title="No documents on file yet."
        hint="Your contract, certificates and signed leave forms appear here once the office files them."
      />
    );
  }

  return (
    <div className="space-y-1.5">
      {data.map((doc) => (
        <div key={doc.id} className={ENTRY}>
          <div className={ROW_LEAD}>
            <p
              className="text-base md:text-sm text-gray-900 break-words max-md:line-clamp-2 md:truncate"
              title={doc.filename}
            >
              {doc.filename}
            </p>
            <p className="text-sm md:text-xs text-gray-400">
              {formatDate(doc.uploaded_at)}
              {doc.size_bytes != null && ` · ${formatBytes(doc.size_bytes)}`}
              {doc.description && ` · ${doc.description}`}
            </p>
          </div>
          <div className="flex items-center gap-3">
            <Badge>{DOC_TYPE_LABELS[doc.doc_type] ?? doc.doc_type}</Badge>
            {doc.external_url ? (
              <a
                href={doc.external_url}
                target="_blank"
                rel="noopener noreferrer"
                className={cx("inline-flex items-center gap-1 text-sm md:text-xs text-accent-500 hover:underline", TOUCH_TARGET)}
              >
                Open <Icon name="external" inline />
              </a>
            ) : (
              <button
                onClick={() => download(doc)}
                className={cx("text-sm md:text-xs text-accent-500 hover:underline", TOUCH_TARGET)}
              >
                Download
              </button>
            )}
          </div>
        </div>
      ))}
    </div>
  );
}

export default function MyPage() {
  // FB6 added the first two. the operator’s brief was "eigenes profil / stammdaten,
  // eigene dokumente, abwesenheiten und anträge"; the page had the third only,
  // which is why a fresh employee account looked empty to him.
  const [tab, setTab] = useState<Section>("profile");
  const [selected, setSelected] = useState<number | null>(null);

  const { data = [], isLoading } = useQuery<MyEmployee[]>({
    queryKey: ["me-staff"],
    queryFn: () => api.get("/me/staff").then((r) => r.data),
  });

  // Every branch renders the header, not just the happy one (Session 23-B).
  // Since D155 the bell and the `?` live only there, so a page that drops it
  // while loading blinks them out on each navigation — and an empty state that
  // drops it leaves an account with no modules at all (D47) no way to reach
  // either. This screen is exactly that account's home.
  if (isLoading) {
    return (
      <div className="max-w-4xl space-y-4">
        <PageHeader title="My page" />
        <div className="text-sm text-gray-400">Loading…</div>
      </div>
    );
  }
  if (data.length === 0) {
    return (
      <div className="max-w-4xl space-y-4">
        <PageHeader title="My page" />
        <div className="max-w-md mx-auto mt-16 bg-card border border-gray-200 rounded-xl p-6 text-center space-y-2">
          <p className="text-sm font-semibold text-gray-900">Nothing here yet</p>
          <p className="text-xs text-gray-500">
            This page shows your own leave and annual review. It appears once your login is linked
            to a personnel record.
          </p>
        </div>
      </div>
    );
  }

  // Two records only when the same person is employed by both companies —
  // rare, so the switch stays out of the way until it is actually needed.
  const active = data.find((e) => e.employee_id === selected) ?? data[0];

  return (
    <div className="max-w-4xl space-y-4">
      {/* D155: `PageHeader` is the app's only header bar since 23-B — it carries
          the notification bell and the `?`. This page rendered its own <h1>
          inside the card, so a self-service account (D47, no modules at all)
          would have had no way to reach either. */}
      <PageHeader
        title={`${active.first_name} ${active.last_name}`}
        subtitle={`${active.position ?? "—"} · ${active.company_name}${
          active.hire_date ? ` · joined ${formatDate(active.hire_date)}` : ""
        }`}
        actions={
          // Two records only when the same person is employed by both
          // companies — rare, so the switch stays out of the way until needed.
          data.length > 1 ? (
            <Select
              dense
              aria-label="Employment record"
              value={active.employee_id}
              onChange={(e) => setSelected(Number(e.target.value))}
            >
              {data.map((e) => (
                <option key={e.employee_id} value={e.employee_id}>
                  {e.company_name}
                </option>
              ))}
            </Select>
          ) : undefined
        }
      />

      <Card className={cx("p-6 space-y-5", FLAT_ON_PHONE)}>
        <Segmented tabs ariaLabel="Sections" value={tab} options={SECTIONS} onChange={setTab} />

        {tab === "profile" && <ProfileSection employeeId={active.employee_id} />}
        {tab === "documents" && <DocumentsSection employeeId={active.employee_id} />}
        {tab === "leave" && <LeaveSection employeeId={active.employee_id} />}
        {tab === "review" && <ReviewSection employeeId={active.employee_id} />}
      </Card>
    </div>
  );
}
