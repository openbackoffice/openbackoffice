import { useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Employee, EmployeeCandidate, IdentityDiff } from "@/lib/types";
import { GENDERS, MARITAL_STATUSES } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import { PrintPdfButton } from "@/components/PrintPdfButton";
import { Field, EditField, SectionHeading } from "@/components/DetailPrimitives";
import { useTenants } from "@/components/TenantBadge";
import { EmploymentTypeBadge, InactiveBadge } from "@/components/staff/StaffBadges";
import ContractsSection from "@/components/staff/ContractsSection";
import ExitDocumentsSection from "@/components/staff/ExitDocumentsSection";
import DocumentsTab from "@/components/staff/DocumentsTab";
import HrFormsSection from "@/components/staff/HrFormsSection";
import FolderLinkCard from "@/components/contact/FolderLinkCard";
import LeaveTab from "@/components/staff/LeaveTab";
import CommunicationTab from "@/components/staff/CommunicationTab";
import EmployeePhoto from "@/components/staff/EmployeePhoto";
import ReviewsTab from "@/components/staff/ReviewsTab";
import OnboardingSection from "@/components/staff/OnboardingSection";
import ChangeLogList from "@/components/ChangeLogList";
// `Field` is already taken in this file by the VIEW primitive (label + value);
// the form one from `ui` comes in under an alias rather than either being
// renamed — both names are right in their own file.
import {
  Button,
  Card,
  Field as FormField,
  Input,
  PageHeader,
  PageState,
  Select,
  TOUCH_TARGET,
  cx,
} from "@/components/ui";
import { EMPLOYMENT_TYPES, EMPLOYMENT_TYPE_LABELS, fetchBlob, formatDate } from "@/lib/staffFormat";
import { formatWithSign } from "@/lib/regional";
import { useActiveCompany } from "@/lib/jurisdiction";

type TabId = "master" | "documents" | "leave" | "communication" | "reviews";

const TABS: { id: TabId; label: string }[] = [
  { id: "master", label: "Master Data" },
  { id: "documents", label: "Documents" },
  { id: "leave", label: "Leave" },
  { id: "communication", label: "Communication" },
  { id: "reviews", label: "Reviews & Skills" },
];

type FormState = Record<string, string>;

function buildForm(e?: Employee): FormState {
  return {
    first_name: e?.first_name ?? "",
    last_name: e?.last_name ?? "",
    employment_type: e?.employment_type ?? "permanent",
    position: e?.position ?? "",
    hire_date: e?.hire_date ?? "",
    working_hours_per_day: e?.working_hours_per_day ?? "",
    working_days_per_week: e?.working_days_per_week != null ? String(e.working_days_per_week) : "",
    email: e?.email ?? "",
    phone: e?.phone ?? "",
    address: e?.address ?? "",
    emergency_contact_name: e?.emergency_contact_name ?? "",
    emergency_contact_phone: e?.emergency_contact_phone ?? "",
    emergency_contact_relationship: e?.emergency_contact_relationship ?? "",
    date_of_birth: e?.date_of_birth ?? "",
    gender: e?.gender ?? "",
    marital_status: e?.marital_status ?? "",
    nationality: e?.nationality ?? "",
    id_number: e?.id_number ?? "",
    tax_number: e?.tax_number ?? "",
    sars_income_tax_ref: e?.sars_income_tax_ref ?? "",
    uif_reference_no: e?.uif_reference_no ?? "",
    work_permit_number: e?.work_permit_number ?? "",
    work_permit_expires: e?.work_permit_expires ?? "",
    salary_amount: e?.salary_amount ?? "",
    hourly_rate: e?.hourly_rate ?? "",
    daily_rate: e?.daily_rate ?? "",
    bank_name: e?.bank_name ?? "",
    bank_account_number: e?.bank_account_number ?? "",
    bank_branch_code: e?.bank_branch_code ?? "",
    bank_account_holder: e?.bank_account_holder ?? "",
  };
}

// Booleans and the skills list stay out of FormState: it is a Record<string, string>
// and save() maps "" -> null over it, which would turn `false` into null and mangle
// the skill objects.
function buildFlags(e?: Employee) {
  return {
    // Defaults mirror the information form's own wording: everyone under the
    // earnings threshold is UIF-registered, PAYE is the exception.
    uif_contributor: e?.uif_contributor ?? true,
    paye_applicable: e?.paye_applicable ?? false,
    // Foreign nationals need a permit, citizens / permanent residents do not.
    work_permit_required: e?.work_permit_required ?? false,
  };
}

const LABELS: Record<string, string> = {
  male: "Male", female: "Female", other: "Other", prefer_not_to_say: "Prefer not to say",
  single: "Single", married: "Married", divorced: "Divorced",
  widowed: "Widowed", life_partner: "Life partner",
};

// Bank details sit behind an extra click in view mode (privacy nudge — plaintext
// by decision 2026-07-15, but not on-screen by default).
function BankDetails({ e }: { e: Employee }) {
  const [shown, setShown] = useState(false);
  const hasBank = e.bank_name || e.bank_account_number || e.bank_branch_code || e.bank_account_holder;
  if (!hasBank) return null;
  return (
    <div className="space-y-2">
      <SectionHeading title="Bank details" />
      {shown ? (
        <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
          <Field label="Bank" value={e.bank_name} />
          <Field label="Account number" value={e.bank_account_number} />
          <Field label="Branch code" value={e.bank_branch_code} />
          <Field label="Account holder" value={e.bank_account_holder} />
        </dl>
      ) : (
        <button onClick={() => setShown(true)} className="text-xs text-gray-400 hover:text-accent-500">
          Show bank details…
        </button>
      )}
    </div>
  );
}

// The sheet the accountant needs for SARS/UIF registration. Not a plain <a href>: the
// endpoint needs the Bearer token, which a normal link does not send.
function InformationFormButton({ employee }: { employee: Employee }) {
  const toast = useToast();
  return (
    <div>
      <button
        onClick={async () => {
          try {
            await fetchBlob(`/staff/employees/${employee.id}/information-form/pdf`, { open: true });
          } catch {
            toast("Could not open the information form.", "error");
          }
        }}
        className="text-xs text-accent-500 hover:underline"
      >
        Employee Information Form (PDF) ↗
      </button>
      <PrintPdfButton
        url={`/staff/employees/${employee.id}/information-form/pdf`}
        label=""
        title="Print the information form"
      />
      <p className="text-xs text-gray-400 mt-0.5">
        For the accountant — SARS / UIF registration. Contains ID and banking details.
      </p>
    </div>
  );
}

// 4g: every employee has (or can get) a CRM contact card — employer badge,
// Employee tag, contact data only. New records get one automatically; this
// section is the backfill path for records that predate the auto-sync.
function CrmPersonSection({ employee }: { employee: Employee }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [busy, setBusy] = useState(false);

  async function createOrLink() {
    setBusy(true);
    try {
      const r = await api.post(`/staff/employees/${employee.id}/crm-person`);
      const messages: Record<string, string> = {
        created: "CRM person created.",
        matched: "Linked to an existing CRM person (matched by email).",
        linked: "Already linked to a CRM person.",
      };
      toast(messages[r.data.result] ?? "Linked.");
      qc.invalidateQueries({ queryKey: ["employee", String(employee.id)] });
    } catch {
      toast("Could not create the CRM person.", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <SectionHeading title="CRM" />
      {employee.crm_person_id ? (
        <>
          <Link
            to={`/contacts/persons/${employee.crm_person_id}`}
            className="text-xs text-accent-500 hover:underline"
          >
            Open CRM contact card ↗
          </Link>
          <p className="text-xs text-gray-400 mt-0.5">
            Contact data only — the personnel file stays here in Staff.
          </p>
        </>
      ) : (
        <>
          <button
            onClick={createOrLink}
            disabled={busy}
            className="text-xs text-accent-500 hover:underline disabled:opacity-40"
          >
            {busy ? "Creating…" : "Create / link CRM person…"}
          </button>
          <p className="text-xs text-gray-400 mt-0.5">
            Records from before the CRM sync have no contact card yet — this creates
            one, or links an existing person by email match.
          </p>
        </>
      )}
    </div>
  );
}


// FB6. The link `employees.user_account_id` has been load-bearing since D46 —
// it is what turns a login into a self-service account — and until now there
// was NO surface anywhere in the app that could set it. The rights dialog even
// pointed at "the employee's Master data tab", which is this file, and the
// field was not in it: an admin who ticked the `employee` preset got an account
// that saw "No modules assigned yet" and no way to fix it.
//
// Admin-only, matching the backend (`PUT /staff/employees/{id}` refuses this
// one field for anybody else): linking hands another person access to this
// file's /me area, and granting access to somebody else is the admin verb.
function LoginAccountSection({ employee }: { employee: Employee }) {
  const qc = useQueryClient();
  const toast = useToast();
  const { user } = useAuth();
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  // FB6, second round. the operator on the walkthrough: "Bin bei sipho dlami, der noch
  // keinen self service hat … Dort kann ich login-account verlinken, aber es
  // sind nur die anderen user zur auswahl. Wie ist hier der angedachte weg?"
  // There was none — the picker can only link an account that already exists,
  // and four of his seven records have none. This is the other half.
  const [creating, setCreating] = useState(false);
  const [newEmail, setNewEmail] = useState("");
  const [newPassword, setNewPassword] = useState("");

  // `/users/selectable`, not `/users/basic`: the latter is what
  // `architecture.md` lists and it does not exist — the path falls through to
  // `PUT /users/{id}` and answers 405. Found by clicking, and the doc line is
  // corrected in this session. This one is id + name of active humans, service
  // accounts excluded, readable by any authenticated user.
  //
  // Loaded even outside edit mode: the VIEW text names the linked person, and
  // gating the query on `editing` rendered "user #49" until somebody opened the
  // picker.
  const { data: users = [] } = useQuery<{ id: number; name: string }[]>({
    queryKey: ["users-selectable"],
    queryFn: () => api.get("/users/selectable").then((r) => r.data),
    staleTime: 300_000,
  });

  const linked = users.find((u) => u.id === employee.user_account_id);

  async function save(value: number | null) {
    setBusy(true);
    try {
      await api.put(`/staff/employees/${employee.id}`, { user_account_id: value });
      toast(value === null ? "Login unlinked." : "Login linked to this record.");
      setEditing(false);
      qc.invalidateQueries({ queryKey: ["employee", String(employee.id)] });
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      toast(detail ?? "Could not change the link.", "error");
    } finally {
      setBusy(false);
    }
  }

  /** Create the account for THIS person and link it in one step. */
  async function createLogin() {
    setBusy(true);
    try {
      const { data } = await api.post(`/staff/employees/${employee.id}/login`, {
        email: newEmail.trim() || null,
        password: newPassword.trim() || null,
        send_invitation: false,
      });
      toast(
        data.result === "matched"
          ? `Linked the existing account ${data.email}.`
          : `Login created for ${data.email}.`,
      );
      setCreating(false);
      setNewPassword("");
      qc.invalidateQueries({ queryKey: ["employee", String(employee.id)] });
      qc.invalidateQueries({ queryKey: ["users-selectable"] });
      qc.invalidateQueries({ queryKey: ["users"] });
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      toast(detail ?? "Could not create the login.", "error");
    } finally {
      setBusy(false);
    }
  }

  if (user?.role !== "admin") return null;

  return (
    <div>
      <SectionHeading title="Login account" />
      {employee.user_account_id ? (
        <p className="text-xs text-gray-500">
          Linked to {linked?.name ?? `user #${employee.user_account_id}`}. That
          login sees this record under <span className="font-medium">My page</span> —
          own leave, own documents, own master data. It grants no Staff access.
        </p>
      ) : (
        <p className="text-xs text-gray-500">
          No login yet, so this person has no self-service page. Create one here, or
          link an account that already exists.
        </p>
      )}

      {creating ? (
        <div className="mt-1.5 space-y-2 border border-border rounded-lg p-3 bg-card-raised max-w-md">
          <FormField label="Email" hint="This is what they sign in with.">
            <Input
              type="email"
              value={newEmail}
              onChange={(ev) => setNewEmail(ev.target.value)}
              placeholder="name@example.com"
            />
          </FormField>
          <FormField
            label="Starting password"
            hint="Give it to them directly; they can change it under Profile."
          >
            <Input
              type="text"
              value={newPassword}
              onChange={(ev) => setNewPassword(ev.target.value)}
              placeholder="At least 12 characters"
            />
          </FormField>
          {/* The two facts that decide whether this is the right button, said
              before it is pressed rather than in a toast afterwards. */}
          <p className="text-xs text-gray-400">
            Creates an account with <span className="font-medium">no modules</span> —
            its whole world is My page for this record. An account with this address
            already? It gets linked instead of duplicated.
          </p>
          <div className="flex gap-2">
            <Button
              size="sm"
              variant="primary"
              onClick={createLogin}
              disabled={busy || !newEmail.trim() || newPassword.trim().length < 12}
            >
              {busy ? "Creating…" : "Create and link"}
            </Button>
            <Button size="sm" onClick={() => setCreating(false)} disabled={busy}>Cancel</Button>
          </div>
        </div>
      ) : editing ? (
        <div className="flex flex-wrap items-center gap-2 mt-1.5">
          <Select
            dense
            aria-label="Login account"
            value={employee.user_account_id ?? ""}
            disabled={busy}
            onChange={(ev) => save(ev.target.value === "" ? null : Number(ev.target.value))}
          >
            <option value="">Not linked</option>
            {users.map((u) => (
              <option key={u.id} value={u.id}>{u.name}</option>
            ))}
          </Select>
          <Button size="sm" onClick={() => setEditing(false)} disabled={busy}>Cancel</Button>
        </div>
      ) : (
        <div className="flex flex-wrap gap-3 mt-0.5">
          {!employee.user_account_id && (
            <button
              onClick={() => {
                // Pre-filled from the record — the address is usually already
                // there, and typing it a second time is a chance to typo it.
                setNewEmail(employee.email ?? "");
                setCreating(true);
              }}
              className="text-xs text-accent-500 hover:underline"
            >
              Create a login…
            </button>
          )}
          <button
            onClick={() => setEditing(true)}
            className="text-xs text-accent-500 hover:underline"
          >
            {employee.user_account_id ? "Change or remove the link…" : "Link an existing account…"}
          </button>
        </div>
      )}
    </div>
  );
}

/** Start a personnel record from a login that already exists (2026-08-07).
 *
 *  the operator: *"jeder user hat auch my profile und open your contact card, also
 *  einen crm eintrag. Bei new employee soll also ein nutzer gewählt werden
 *  können, und bereits ausgefüllte personaldaten dann logischerweise auch
 *  übernommen werden."*
 *
 *  It sits at the TOP of the form rather than in a Login section further down,
 *  because its whole value is being seen before the typing starts. Picking is
 *  optional in both directions: a record for somebody with no login is the
 *  normal case for most of the team, and picking here does not commit anything
 *  until Save.
 */
function StartFromLogin({
  value,
  onPick,
}: {
  value: number | null;
  onPick: (candidate: EmployeeCandidate | null) => void;
}) {
  const { data: candidates = [], isError } = useQuery<EmployeeCandidate[]>({
    queryKey: ["employee-candidates"],
    queryFn: () => api.get("/staff/employee-candidates").then((r) => r.data),
    staleTime: 60_000,
  });
  const picked = candidates.find((c) => c.user_id === value) ?? null;

  // Admin-only endpoint, and this form is reachable with staff:manage. Saying
  // nothing beats a broken box: everything below still works by hand.
  if (isError) return null;

  return (
    <div className="rounded-lg border border-border bg-card-raised p-3 space-y-2">
      <FormField
        label="Start from a login"
        hint="Optional. Takes over the name, contact details and birthday already on file, and links the account so this person gets My page."
      >
        <Select
          value={value ?? ""}
          onChange={(ev) =>
            onPick(
              ev.target.value === ""
                ? null
                : candidates.find((c) => c.user_id === Number(ev.target.value)) ?? null,
            )
          }
        >
          <option value="">No login, enter by hand</option>
          {candidates.map((c) => (
            <option key={c.user_id} value={c.user_id} disabled={c.employee_id_here !== null}>
              {c.name} ({c.email})
              {c.employee_id_here !== null ? " — already recorded here" : ""}
            </option>
          ))}
        </Select>
      </FormField>
      {picked?.unlinked_employee_id_here != null && (
        // Found while measuring this feature, not by reasoning about it: a colleague
        // and a colleague have accounts AND personnel records that were never linked
        // (the open point at the end of FB6). Nothing in the data marks them as
        // the same person, so the duplicate check cannot fire — the email match
        // can, and this is the one place where saying it costs nothing.
        <p className="text-xs text-amber-600">
          Careful: a personnel record with this email already exists at this company.{" "}
          <Link
            to={`/staff/${picked.unlinked_employee_id_here}`}
            className="underline hover:no-underline"
          >
            Open it
          </Link>{" "}
          and link the login there instead of recording this person twice.
        </p>
      )}
      {picked && picked.also_employed_at.length > 0 && (
        // Legitimate — `employees` is tenant-bound and the same human can work
        // for both companies — but worth saying before somebody records what
        // they think is a duplicate.
        <p className="text-xs text-gray-400">
          This person already has a personnel record at the other company. Both are kept
          in step: a change to address or phone reaches every record they have.
        </p>
      )}
      {picked && !picked.crm_person_id && (
        <p className="text-xs text-gray-400">
          This login has no contact card yet — one is created when you save, and the two
          stay in step from then on.
        </p>
      )}
    </div>
  );
}

/** Where this file and its contact card still disagree, and one click to settle
 *  it (2026-08-07, the operator’s choice over a migration that picks a winner).
 *
 *  Renders nothing in the normal case. Everything recorded since the
 *  write-through went in is equal by construction; this exists for the records
 *  that predate it, where an address was maintained on one side for months.
 */
function IdentityDiffSection({ employee }: { employee: Employee }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const [choices, setChoices] = useState<Record<string, "file" | "card">>({});

  const { data } = useQuery<IdentityDiff>({
    queryKey: ["employee-identity-diff", employee.id],
    queryFn: () =>
      api.get(`/staff/employees/${employee.id}/identity-diff`).then((r) => r.data),
    enabled: employee.crm_person_id !== null,
  });

  const rows = data?.rows ?? [];
  if (rows.length === 0) return null;

  async function apply() {
    setBusy(true);
    try {
      await api.post(`/staff/employees/${employee.id}/identity-diff`, { choices });
      toast("Values matched up.");
      setChoices({});
      qc.invalidateQueries({ queryKey: ["employee-identity-diff", employee.id] });
      qc.invalidateQueries({ queryKey: ["employee", String(employee.id)] });
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      toast(detail ?? "Could not apply that.", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <SectionHeading title="Differs from the contact card" />
      <p className="text-xs text-gray-500 mb-2">
        These were filled in separately before the two records were kept in step. Pick the
        value that is right and both sides follow it from now on.
      </p>
      <div className="space-y-2">
        {rows.map((row) => (
          <div key={row.field} className="rounded-lg border border-border p-2.5 space-y-1.5">
            <p className="text-xs font-medium text-gray-600">{row.label}</p>
            <div className="flex flex-wrap gap-2">
              {(["file", "card"] as const).map((side) => {
                const text = side === "file" ? row.file_value : row.card_value;
                return (
                  <button
                    key={side}
                    onClick={() => setChoices((c) => ({ ...c, [row.field]: side }))}
                    className={cx(
                      "text-left text-xs rounded-lg border px-2.5 py-1.5 flex-1 min-w-[10rem]",
                      choices[row.field] === side
                        ? "border-accent-500 bg-accent-500/10 text-gray-900"
                        : "border-border text-gray-600 hover:border-gray-400",
                    )}
                  >
                    <span className="block text-gray-400">
                      {side === "file" ? "Personnel record" : "Contact card"}
                    </span>
                    {text ?? <span className="italic text-gray-400">empty</span>}
                  </button>
                );
              })}
            </div>
            {row.note && <p className="text-xs text-gray-400">{row.note}</p>}
          </div>
        ))}
      </div>
      <div className="mt-2">
        <Button
          size="sm"
          variant="primary"
          onClick={apply}
          disabled={busy || Object.keys(choices).length === 0}
        >
          {busy ? "Applying…" : "Apply"}
        </Button>
      </div>
    </div>
  );
}


function MasterDataView({ e, onPhotoChanged }: { e: Employee; onPhotoChanged: () => void }) {
  // NI-4: SARS/UIF exist only under a jurisdiction that registers employees
  // for them (South Africa); the documents only under any jurisdiction.
  const company = useActiveCompany();
  const taxRegistrations = company.jurisdiction?.tax_registrations ?? false;
  return (
    <div className="space-y-5">
      {/* D67. Above the fields rather than beside the page title: it belongs to
          the record, not to the chrome, and the personnel file is the one place
          it may be shown at all. */}
      <EmployeePhoto employee={e} onChanged={onPhotoChanged} />

      <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
        <Field label="Position" value={e.position} />
        <Field label="Hired" value={e.hire_date ? formatDate(e.hire_date) : null} />
        <Field label="Email" value={e.email} />
        <Field label="Phone" value={e.phone} />
        <Field label="Address" value={e.address} />
        <Field label="Date of birth" value={e.date_of_birth ? formatDate(e.date_of_birth) : null} />
        <Field label="Gender" value={e.gender ? LABELS[e.gender] ?? e.gender : null} />
        <Field label="Marital status" value={e.marital_status ? LABELS[e.marital_status] ?? e.marital_status : null} />
        <Field label="Nationality" value={e.nationality} />
        <Field label="Working hours per day" value={e.working_hours_per_day ? `${Number(e.working_hours_per_day)} hours` : null} />
        <Field label="Working days per week" value={e.working_days_per_week ? `${e.working_days_per_week} days` : null} />
      </dl>

      {/* Only when there is something to show — the view side lists maintained
          fields, the edit side lists all of them (the FieldGrid rule). */}
      {(e.emergency_contact_name || e.emergency_contact_phone) && (
        <>
          <SectionHeading title="Emergency contact" />
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
            <Field label="Name" value={e.emergency_contact_name} />
            <Field label="Phone" value={e.emergency_contact_phone} />
            <Field label="Relationship" value={e.emergency_contact_relationship} />
          </dl>
        </>
      )}

      {(e.id_number || e.tax_number || (taxRegistrations && (e.sars_income_tax_ref || e.uif_reference_no))) && (
        <>
          <SectionHeading title={taxRegistrations ? "Identification, tax & UIF" : "Identification & tax"} />
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
            <Field label="ID / passport number" value={e.id_number} />
            <Field label="VAT / tax number" value={e.tax_number} />
            {taxRegistrations && (
              <>
                <Field label="SARS income tax ref." value={e.sars_income_tax_ref} />
                <Field label="UIF reference no." value={e.uif_reference_no} />
                <Field label="UIF contributor" value={e.uif_contributor ? "Yes" : "No"} />
                <Field label="PAYE applicable" value={e.paye_applicable ? "Yes" : "No"} />
              </>
            )}
          </dl>
        </>
      )}

      <SectionHeading title="Work permit" />
      <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
        <Field label="Work permit required" value={e.work_permit_required ? "Yes, foreign national" : "No, citizen or permanent resident"} />
        {e.work_permit_required && <Field label="Permit number" value={e.work_permit_number} />}
        {e.work_permit_required && <Field label="Permit expires" value={e.work_permit_expires ? formatDate(e.work_permit_expires) : null} />}
      </dl>

      {(e.salary_amount || e.hourly_rate || e.daily_rate) && (
        <>
          <SectionHeading title="Compensation (current)" />
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
            <Field label="Monthly salary" value={formatWithSign(e.salary_amount, company.currency)} />
            <Field label="Hourly rate" value={formatWithSign(e.hourly_rate, company.currency)} />
            <Field label="Daily rate" value={formatWithSign(e.daily_rate, company.currency)} />
          </dl>
          <p className="text-xs text-gray-400 -mt-2">
            Snapshot for quick access — the history lives in the contract versions below.
          </p>
        </>
      )}

      <BankDetails e={e} />

      <IdentityDiffSection employee={e} />

      <CrmPersonSection employee={e} />

      <LoginAccountSection employee={e} />

      {company.jurisdiction && (
        <>
          <SectionHeading title="Forms" />
          <InformationFormButton employee={e} />
        </>
      )}

      <ContractsSection employee={e} />

      {company.jurisdiction && <ExitDocumentsSection employee={e} />}
    </div>
  );
}

export default function EmployeeDetailPage() {
  const company = useActiveCompany();
  const taxRegistrations = company.jurisdiction?.tax_registrations ?? false;
  const { id } = useParams<{ id: string }>();
  const isNew = id === "new";
  const navigate = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const { user, can } = useAuth();
  const tenants = useTenants();
  const isAdmin = user?.role === "admin";
  const canManageStaff = can("staff", "manage");

  const [params, setParams] = useSearchParams();
  const tab = (params.get("tab") as TabId) ?? "master";
  function setTab(t: TabId) {
    setParams((p) => { if (t === "master") p.delete("tab"); else p.set("tab", t); return p; });
  }

  const [editing, setEditing] = useState(isNew);
  const [form, setForm] = useState<FormState>(buildForm());
  const [flags, setFlags] = useState(buildFlags());
  const [tenantId, setTenantId] = useState<number | null>(null);
  // Which login this new record belongs to, and the contact card behind it
  // (2026-08-07). Held next to the form rather than inside it because neither
  // is a text field, and both are sent with the create.
  const [fromLogin, setFromLogin] = useState<EmployeeCandidate | null>(null);
  //: What the last pick wrote into the form, so switching candidates can replace
  //: its own values without touching anything a human typed. A ref, not state:
  //: nothing renders from it.
  const prefilled = useRef<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const { data: employee, isLoading, isError } = useQuery<Employee>({
    queryKey: ["employee", id],
    queryFn: () => api.get(`/staff/employees/${id}`).then((r) => r.data),
    enabled: !isNew,
  });

  function startEdit() {
    if (employee) {
      setForm(buildForm(employee));
      setFlags(buildFlags(employee));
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
      const payload: Record<string, unknown> = Object.fromEntries(
        Object.entries(form).map(([k, v]) => [k, v || null]),
      );
      payload.employment_type = form.employment_type; // required, never null
      // Added AFTER the "" -> null mapping above, never through it: `false || null`
      // is null, which would silently clear a deliberate "no".
      payload.uif_contributor = flags.uif_contributor;
      payload.paye_applicable = flags.paye_applicable;
      payload.work_permit_required = flags.work_permit_required;
      // working_days_per_week is an int, not a string — "" must become null, a value
      // a real number (the "" -> null map above already handled the empty case).
      payload.working_days_per_week = form.working_days_per_week ? Number(form.working_days_per_week) : null;
      // skills_acquired is deliberately NOT sent here: it is edited in the Reviews &
      // Skills tab now, and omitting it (exclude_unset on the backend) leaves it
      // untouched rather than wiping it on every master-data save.
      if (isNew) {
        payload.tenant_id = tenantId ?? user?.default_tenant_id ?? null;
        // Both links travel with the create (2026-08-07). `crm_person_id` is
        // sent as well as derived on the backend — belt and braces, and it also
        // covers the case where the picker knows a card the account row does
        // not, which is what a stale account query looks like.
        payload.user_account_id = fromLogin?.user_id ?? null;
        payload.crm_person_id = fromLogin?.crm_person_id ?? null;
        const res = await api.post("/staff/employees", payload);
        qc.invalidateQueries({ queryKey: ["employees"] });
        toast("Employee created.");
        navigate(`/staff/${res.data.id}`, { replace: true });
      } else {
        await api.put(`/staff/employees/${id}`, payload);
        qc.invalidateQueries({ queryKey: ["employee", id] });
        qc.invalidateQueries({ queryKey: ["employees"] });
        setEditing(false);
        toast("Saved.");
      }
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setSaveError(typeof detail === "string" ? detail : "Could not save. Check the fields and try again.");
    } finally {
      setSaving(false);
    }
  }

  async function toggleActive() {
    if (!employee) return;
    try {
      await api.put(`/staff/employees/${employee.id}`, { is_active: !employee.is_active });
      qc.invalidateQueries({ queryKey: ["employee", id] });
      qc.invalidateQueries({ queryKey: ["employees"] });
      toast(employee.is_active ? "Employee deactivated." : "Employee reactivated.");
    } catch {
      toast("Could not update.", "error");
    }
  }

  async function deleteEmployee() {
    if (!employee) return;
    try {
      await api.delete(`/staff/employees/${employee.id}`);
      qc.invalidateQueries({ queryKey: ["employees"] });
      toast("Employee deleted, including documents and history.");
      navigate("/staff");
    } catch {
      toast("Could not delete this employee.", "error");
    }
  }

  // See `PageState` — a page-replacing return keeps the bell and the `?`.
  if (!isNew && isLoading) {
    return <PageState title="Employee" state="loading" />;
  }
  if (!isNew && isError) {
    return (
      <PageState
        title="Employee"
        state="error"
        message="Could not load this employee."
        action={
          <Link to="/staff">
            <Button>Back to Staff</Button>
          </Link>
        }
      />
    );
  }

  const e = employee;
  const name = e ? `${e.first_name} ${e.last_name}` : "New employee";

  /** Take over what the login and its contact card already know.
   *
   *  A field is filled when it is EMPTY or still holds what the last pick put
   *  there. Both halves are load-bearing, and the second one was found by
   *  clicking: "only fill empty fields" alone is the obvious rule and it leaves
   *  the previous candidate's name standing when you switch — pick a colleague, then
   *  Chantel, and you get Chantel's address under a colleague’s name. Anything a
   *  human typed is still never overwritten.
   */
  function prefillFrom(candidate: EmployeeCandidate | null) {
    const previous = prefilled.current;
    prefilled.current = {};
    setFromLogin(candidate);
    if (!candidate) return;
    const incoming: Record<string, string | null> = {
      first_name: candidate.first_name,
      last_name: candidate.last_name,
      email: candidate.email,
      phone: candidate.phone,
      address: candidate.address,
      date_of_birth: candidate.date_of_birth,
      position: candidate.position,
    };
    setForm((f) => {
      const next = { ...f };
      for (const [field, value] of Object.entries(incoming)) {
        const untouched = !next[field] || next[field] === previous[field];
        if (!untouched) continue;
        next[field] = value ?? "";
        if (value) prefilled.current[field] = value;
      }
      return next;
    });
  }

  const editForm = (
    <div className="space-y-5">
      {isNew && <StartFromLogin value={fromLogin?.user_id ?? null} onPick={prefillFrom} />}

      <SectionHeading title="Personal" flush />
      <div className="grid grid-cols-2 gap-4">
        <EditField label="First name *" name="first_name" value={form.first_name} onChange={handleChange} />
        <EditField label="Last name *" name="last_name" value={form.last_name} onChange={handleChange} />
        <EditField label="Date of birth" name="date_of_birth" value={form.date_of_birth} onChange={handleChange} type="date" />
        <EditField label="Nationality" name="nationality" value={form.nationality} onChange={handleChange} />
        <div>
          <label className="block text-xs font-medium text-gray-500 mb-1.5">Gender</label>
          <Select value={form.gender} onChange={(ev) => handleChange("gender", ev.target.value)}>
            <option value="">(not set)</option>
            {GENDERS.map((g) => <option key={g} value={g}>{LABELS[g]}</option>)}
          </Select>
        </div>
        <div>
          <label className="block text-xs font-medium text-gray-500 mb-1.5">Marital status</label>
          <Select value={form.marital_status} onChange={(ev) => handleChange("marital_status", ev.target.value)}>
            <option value="">(not set)</option>
            {MARITAL_STATUSES.map((m) => <option key={m} value={m}>{LABELS[m]}</option>)}
          </Select>
        </div>
      </div>

      <SectionHeading title={taxRegistrations ? "Identification, tax & UIF" : "Identification & tax"} />
      <div className="grid grid-cols-2 gap-4">
        <EditField label="ID / passport number" name="id_number" value={form.id_number} onChange={handleChange} />
        <EditField label="VAT / tax number" name="tax_number" value={form.tax_number} onChange={handleChange} />
        {taxRegistrations && (
          <>
            {/* Two different numbers — the information form lists them as separate rows. */}
            <EditField label="SARS income tax ref." name="sars_income_tax_ref" value={form.sars_income_tax_ref} onChange={handleChange} />
            <EditField label="UIF reference no." name="uif_reference_no" value={form.uif_reference_no} onChange={handleChange} />
            <label className="flex items-center gap-2 text-sm text-gray-600">
              <input type="checkbox" checked={flags.uif_contributor}
                     onChange={(ev) => setFlags((f) => ({ ...f, uif_contributor: ev.target.checked }))} />
              UIF contributor
            </label>
            <label className="flex items-center gap-2 text-sm text-gray-600">
              <input type="checkbox" checked={flags.paye_applicable}
                     onChange={(ev) => setFlags((f) => ({ ...f, paye_applicable: ev.target.checked }))} />
              PAYE applicable
            </label>
          </>
        )}
      </div>

      <SectionHeading title="Work permit (foreign nationals)" />
      <div className="grid grid-cols-2 gap-4">
        <div className={flags.work_permit_required ? "" : "col-span-2"}>
          <label className="block text-xs font-medium text-gray-500 mb-1.5">Work permit required?</label>
          <Select
            value={flags.work_permit_required ? "yes" : "no"}
            onChange={(ev) => setFlags((f) => ({ ...f, work_permit_required: ev.target.value === "yes" }))}
          >
            <option value="no">No, citizen or permanent resident</option>
            <option value="yes">Yes, foreign national</option>
          </Select>
        </div>
        {/* Permit number/expiry only make sense once a permit is required. */}
        {flags.work_permit_required && (
          <>
            <EditField label="Work permit number" name="work_permit_number" value={form.work_permit_number} onChange={handleChange} />
            <EditField label="Work permit expires" name="work_permit_expires" value={form.work_permit_expires} onChange={handleChange} type="date" />
          </>
        )}
      </div>

      <SectionHeading title="Contact" />
      <div className="grid grid-cols-2 gap-4">
        <EditField label="Email" name="email" value={form.email} onChange={handleChange} type="email" />
        <EditField label="Phone" name="phone" value={form.phone} onChange={handleChange} type="tel" />
        <div className="col-span-2">
          <EditField label="Address" name="address" value={form.address} onChange={handleChange} />
        </div>
      </div>

      {/* Session 26. Under Contact rather than in a section of its own: it is a
          phone number, and the one thing that matters about it is that whoever
          opens this file in a hurry finds it next to the other one. */}
      <SectionHeading title="Emergency contact" />
      <div className="grid grid-cols-2 gap-4">
        <EditField label="Name" name="emergency_contact_name" value={form.emergency_contact_name} onChange={handleChange} />
        <EditField label="Phone" name="emergency_contact_phone" value={form.emergency_contact_phone} onChange={handleChange} type="tel" />
        <div className="col-span-2">
          <EditField label="Relationship (spouse, parent, friend…)" name="emergency_contact_relationship" value={form.emergency_contact_relationship} onChange={handleChange} />
        </div>
      </div>

      <SectionHeading title="Employment" />
      <div className="grid grid-cols-2 gap-4">
        <div>
          <label className="block text-xs font-medium text-gray-500 mb-1.5">Employment type *</label>
          <Select
            value={form.employment_type}
            onChange={(ev) => handleChange("employment_type", ev.target.value)}
          >
            {EMPLOYMENT_TYPES.map((t) => <option key={t} value={t}>{EMPLOYMENT_TYPE_LABELS[t]}</option>)}
          </Select>
        </div>
        <EditField label="Position" name="position" value={form.position} onChange={handleChange} />
        <EditField label="Hire date" name="hire_date" value={form.hire_date} onChange={handleChange} type="date" />
        {/* These two feed the rate calculation on the contract and the information
            form's "Est. Monthly" line. Left empty, both fall back to the company
            standard (7 hours, 5 days). */}
        <EditField label="Working hours per day" name="working_hours_per_day" value={form.working_hours_per_day} onChange={handleChange} type="number" />
        <EditField label="Working days per week" name="working_days_per_week" value={form.working_days_per_week} onChange={handleChange} type="number" />
        {isNew && (
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-1.5">Company (fixed after create)</label>
            <Select
              value={tenantId ?? user?.default_tenant_id ?? ""}
              onChange={(ev) => setTenantId(Number(ev.target.value))}
            >
              {tenants.map((t) => <option key={t.id} value={t.id}>{t.display_name}</option>)}
            </Select>
          </div>
        )}
      </div>

      <SectionHeading title="Compensation (current snapshot)" />
      <div className="grid grid-cols-3 gap-4">
        <EditField label={`Monthly salary (${company.currency})`} name="salary_amount" value={form.salary_amount} onChange={handleChange} type="number" />
        <EditField label={`Hourly rate (${company.currency})`} name="hourly_rate" value={form.hourly_rate} onChange={handleChange} type="number" />
        <EditField label={`Daily rate (${company.currency})`} name="daily_rate" value={form.daily_rate} onChange={handleChange} type="number" />
      </div>

      <SectionHeading title="Bank details (salary account)" />
      <div className="grid grid-cols-3 gap-4">
        <EditField label="Bank" name="bank_name" value={form.bank_name} onChange={handleChange} />
        <EditField label="Account number" name="bank_account_number" value={form.bank_account_number} onChange={handleChange} />
        <EditField label="Branch code" name="bank_branch_code" value={form.bank_branch_code} onChange={handleChange} />
        <div className="col-span-2">
          <EditField label="Account holder" name="bank_account_holder" value={form.bank_account_holder} onChange={handleChange} />
        </div>
      </div>

      {/* Form footer: confirm on the right, like every other form (14-B). */}
      <div className="space-y-2 pt-3 border-t border-border">
        {saveError && <p className="text-xs text-red-600 bg-red-50 rounded px-2 py-1.5">{saveError}</p>}
        <div className="flex items-center justify-end gap-2">
          {isNew ? (
            <Link to="/staff">
              <Button variant="ghost">Cancel</Button>
            </Link>
          ) : (
            <Button variant="ghost" onClick={() => { setEditing(false); setSaveError(null); }}>
              Cancel
            </Button>
          )}
          <Button
            variant="primary"
            onClick={save}
            disabled={saving || !form.first_name || !form.last_name}
          >
            {saving ? "Saving…" : "Save"}
          </Button>
        </div>
      </div>
    </div>
  );

  return (
    <div className="max-w-5xl space-y-4">
      {/* Session 23-B (D155): title, badges and the one filled action moved out
          of the card into `PageHeader`. That is where 14-B always said they
          belonged, and since this session it is also the only bar carrying the
          notification bell and the `?` — this page was one of six rendering
          none, which would have left those two unreachable here. */}
      <PageHeader
        title={
          <span className="flex items-center gap-2 flex-wrap">
            {isNew ? "New employee" : editing ? `Edit ${name}` : name}
            {!editing && e && (
              <>
                <EmploymentTypeBadge type={e.employment_type} />
                {!e.is_active && <InactiveBadge />}
              </>
            )}
          </span>
        }
        actions={
          !editing && !isNew && tab === "master" ? (
            <Button variant="primary" onClick={startEdit}>Edit</Button>
          ) : undefined
        }
      />

      {/* Breadcrumb */}
      <nav className="flex items-center gap-2 text-sm text-gray-400">
        <Link to="/staff" className="hover:text-gray-700 hover:underline">Staff</Link>
        <span>/</span>
        <span className="text-gray-700">{name}</span>
      </nav>

      <Card className="p-6 space-y-5">

        {/* Tabs (hidden while creating). No overflow-x-auto here: the buttons'
            -mb-px border-overlay trick makes them 1px taller than the row, and
            any overflow:auto axis turns the other axis into auto too — the row
            became a 1px-scrollable box, rendering as a stray ▲▼ scrollbar next
            to Edit (the operator’s find, 2026-07-19). flex-wrap covers narrow screens
            until the Session-15 mobile pass. */}
        {!isNew && !editing && (
          <div className="flex flex-wrap border-b border-border gap-1 -mb-1">
            {TABS.map((t) => (
              <button
                key={t.id}
                onClick={() => setTab(t.id)}
                className={cx(
                  // Same 38px strip as the rental detail page, same fix (23-D).
                  "px-3.5 py-2 text-sm whitespace-nowrap border-b-2 -mb-px transition-colors",
                  TOUCH_TARGET,
                  "inline-flex items-center",
                  tab === t.id
                    ? "border-accent-500 text-accent-700 font-medium"
                    : "border-transparent text-gray-500 hover:text-gray-800",
                )}
              >
                {t.label}
              </button>
            ))}
          </div>
        )}

        {/* Content */}
        {isNew || editing ? (
          editForm
        ) : e ? (
          <>
            {tab === "master" && (
              <>
                <MasterDataView
                  e={e}
                  onPhotoChanged={() => qc.invalidateQueries({ queryKey: ["employee", id] })}
                />
                {/* Session 26. On Master Data because that is where the fields it
                    proposes live, and the card carries its own link panel — the
                    third embedding of SelfServiceLinks, next to Leave and
                    Reviews. It renders in all four states, and reads the
                    contents through a route that needs `manage`. */}
                <div className="pt-4">
                  <OnboardingSection employeeId={e.id} employeeActive={e.is_active} />
                </div>
                {/* Who changed the bank details, ID number, pay or contract
                    terms (24-PRE-2). On Master Data rather than a sixth tab:
                    those are the fields it covers, and the tab strip's height
                    is measured across all thirteen staff pages since 14-C.

                    `staff:manage`, not `staff:view` — the backend demands the
                    same and returns 403 otherwise. Reading former bank details
                    is more than reading current ones, so the read-only account
                    that may open this file does not get its history. */}
                {canManageStaff && (
                  <div className="pt-4 border-t border-border">
                    <SectionHeading title="Change history" flush />
                    <p className="text-xs text-gray-500 mt-1 mb-2">
                      Bank details, ID number, pay and contract terms. Each entry
                      shows the value before the change; account numbers are kept
                      as their last digits only.
                    </p>
                    <ChangeLogList
                      url={`/staff/employees/${e.id}/change-log`}
                      queryKey={["employee", String(e.id), "change-log"]}
                      emptyTitle="No changes recorded yet."
                      emptyHint="Entries appear from the next edit to bank details, ID number, pay or contract terms."
                    />
                  </div>
                )}

                {/* Rare and destructive moves live at the foot, away from the
                    everyday controls — same "Other actions" rule as the CRM
                    and finance detail pages. Delete keeps its confirm step and
                    sits far right of Deactivate. */}
                <div className="pt-4 border-t border-border">
                  <SectionHeading title="Other actions" flush />
                  <div className="mt-3 flex items-center gap-2 flex-wrap">
                    <Button size="sm" onClick={toggleActive}>
                      {e.is_active ? "Deactivate employee" : "Reactivate employee"}
                    </Button>
                    {isAdmin && (
                      confirmDelete ? (
                        <span className="ml-auto flex items-center gap-2 text-xs">
                          <span className="text-gray-500">Delete permanently, incl. documents, contracts and history?</span>
                          <Button variant="danger" size="sm" onClick={deleteEmployee}>Confirm delete</Button>
                          <Button variant="ghost" size="sm" onClick={() => setConfirmDelete(false)}>Cancel</Button>
                        </span>
                      ) : (
                        <Button variant="danger-ghost" size="sm" className="ml-auto" onClick={() => setConfirmDelete(true)}>
                          Delete…
                        </Button>
                      )
                    )}
                  </div>
                </div>
              </>
            )}
            {tab === "documents" && (
              <div className="space-y-4">
                {/* FB4 — the folder those documents live in, above the list of
                    individual links. Rendered here rather than inside
                    `DocumentsTab` because that component takes only an id, and
                    this card needs the record itself; widening its contract for
                    one card would be the more invasive change. */}
                <FolderLinkCard
                  apiBase="staff/employees"
                  targetId={e.id}
                  value={e.onedrive_folder_url}
                  canEdit={can("staff", "manage")}
                />
                <DocumentsTab employeeId={e.id} />
                {/* HR-1. South African labour-law wording, so only for a company
                    with a jurisdiction — the backend answers 409 otherwise. */}
                {company.jurisdiction && <HrFormsSection employee={e} />}
              </div>
            )}
            {tab === "leave" && <LeaveTab employeeId={e.id} employeeActive={e.is_active} />}
            {tab === "communication" && <CommunicationTab employeeId={e.id} />}
            {tab === "reviews" && <ReviewsTab employeeId={e.id} />}
          </>
        ) : null}
      </Card>
    </div>
  );
}
