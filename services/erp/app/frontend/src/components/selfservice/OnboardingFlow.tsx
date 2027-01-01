import Icon from "@/components/Icon";
import { useCallback, useEffect, useRef, useState } from "react";
import axios from "axios";
import { formatDate } from "@/lib/datetime";
import { splitScanResult } from "@/lib/scanMerge";
import type { ScanConflict } from "@/lib/scanMerge";
import type {
  CompetencyTaskInfo,
  FieldOrigin,
  OnboardingDraft,
  OnboardingPhotoInfo,
  OnboardingPhotoKind,
  OnboardingScanResult,
  SelfOnboardingContext,
} from "@/lib/types";

// The onboarding wizard (Session 26) — the new hire's own screen, opened from a
// link on their phone. No login, no session: the token in the URL is the
// identity, so this uses bare axios like the rest of the public surface.
//
// TWO THINGS THAT LOOK LIKE OMISSIONS AND ARE NOT:
//
// 1. `useFormDraft` is NOT used here, although it exists and would fit the
//    shape. It persists to localStorage, keeps drafts for 7 days, and is only
//    cleared device-wide on LOGOUT — which a tokenised public page does not
//    have. An ID number, a date of birth and a bank account would be left behind
//    in clear text on whatever device opened the link (a family phone, an office
//    tablet), with the raw token sitting next to them as the storage key. The
//    server draft IS the persistence: every step PATCHes, and the page says so.
//
// 2. Nothing is scored in the browser. The skills check posts raw answers; the
//    server counts them at submit, from the same rows the questions came from.
//
// Plain English and big touch targets throughout: the reader is filling in a
// form about themselves, on a phone, probably not in their first language.

// Same three-tier reasoning as `lib/api.ts` (Session HRT, block B), applied by
// hand because this instance deliberately does not go through it: `api` carries
// the token interceptor and the refresh, and neither has any business on a
// public page. The values are inlined rather than imported so that importing
// the authenticated client here never becomes tempting.
//
// This surface arguably needs it MORE than the app does. It is a new hire, on
// their own phone, on a page they were sent once, and the scan behind
// `/scan-photo` is the same 85-second vision call the mail attachment uses. A
// button that spins for ever there is not a bug someone reports, it is someone
// who quietly does not finish their onboarding.
const pub = axios.create({ baseURL: "/api/v1", timeout: 30_000 });
const PUB_AI_TIMEOUT_MS = 100_000;

type StepId =
  | "welcome" | "personal" | "identity" | "contact" | "tax" | "banking"
  | "check" | "summary";

interface Step {
  id: StepId;
  title: string;
}

// ID FIRST, then the fields it can fill (the operator, 2026-08-12). Photographing the
// document before typing anything means most of the personal step arrives
// already filled in — and the person is correcting a suggestion rather than
// typing from scratch, which is both faster and the more accurate direction.
const BASE_STEPS: Step[] = [
  { id: "welcome", title: "Welcome" },
  { id: "identity", title: "Your ID" },
  { id: "personal", title: "About you" },
  { id: "contact", title: "How to reach you" },
  { id: "tax", title: "Tax and UIF" },
  { id: "banking", title: "Where your pay goes" },
  { id: "summary", title: "Check and send" },
];

const PHOTO_LABELS: Record<OnboardingPhotoKind, string> = {
  id_copy: "ID or passport",
  bank_card: "Bank card",
  work_permit: "Work permit",
  other: "Other document",
};

export default function OnboardingFlow({ token, context, companyName, expiresAt, onDone }: {
  token: string;
  context: SelfOnboardingContext;
  companyName: string | null;
  expiresAt: string | null;
  onDone: () => void;
}) {
  const [draft, setDraft] = useState<OnboardingDraft>(context.payload ?? {});
  const [origin, setOrigin] = useState<Record<string, FieldOrigin>>(
    context.payload_origin ?? {},
  );
  const [photos, setPhotos] = useState<OnboardingPhotoInfo[]>(context.photos ?? []);
  const [stepIndex, setStepIndex] = useState(0);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  // Fields the person accepted from a scan since the last save. Sent with the
  // PATCH so the server can record WHERE the value came from — everything else
  // that changed counts as typed.
  const [fromScan, setFromScan] = useState<string[]>([]);

  // NI-4: "UIF" only where the company's jurisdiction has it.
  const baseSteps = BASE_STEPS.map((s) =>
    s.id === "tax" && !context.tax_registrations ? { ...s, title: "Tax" } : s,
  );
  const steps: Step[] = context.include_competency_check
    ? [...baseSteps.slice(0, -1), { id: "check" as const, title: "A few short tasks" }, baseSteps[baseSteps.length - 1]]
    : baseSteps;
  const step = steps[stepIndex];

  // Typing. Anything the person writes is theirs from that moment: a later scan
  // will offer an alternative but never replace it.
  const set = useCallback((patch: OnboardingDraft) => {
    setDraft((d) => ({ ...d, ...patch }));
    setFromScan((s) => s.filter((f) => !(f in patch)));
  }, []);

  // Accepting a scan suggestion. Same write, different provenance — which is the
  // whole point of keeping the two apart.
  const acceptScan = useCallback((patch: OnboardingDraft) => {
    setDraft((d) => ({ ...d, ...patch }));
    setOrigin((o) => ({
      ...o, ...Object.fromEntries(Object.keys(patch).map((f) => [f, "scan" as const])),
    }));
    setFromScan((s) => [...new Set([...s, ...Object.keys(patch)])]);
  }, []);

  // The server draft is the truth: every step forward writes it. If the write
  // fails the step does NOT advance, so the person cannot walk away believing
  // the office has something it does not.
  async function saveAndGo(delta: number) {
    setError(null);
    if (delta > 0 && step.id !== "welcome") {
      setSaving(true);
      try {
        await pub.patch(`/self/${token}/onboarding`, { ...draft, accepted_from_scan: fromScan });
        setFromScan([]);
      } catch (err) {
        setError(readError(err) ?? "Could not save. Check your connection and try again.");
        setSaving(false);
        return;
      }
      setSaving(false);
    }
    setStepIndex((i) => Math.min(Math.max(i + delta, 0), steps.length - 1));
    window.scrollTo({ top: 0 });
  }

  async function submit() {
    setError(null);
    setSubmitting(true);
    try {
      await pub.patch(`/self/${token}/onboarding`, { ...draft, accepted_from_scan: fromScan });
      await pub.post(`/self/${token}/onboarding/submit`);
      onDone();
    } catch (err) {
      setError(readError(err) ?? "Could not send. Please try again.");
      setSubmitting(false);
    }
  }

  return (
    <div className="min-h-screen bg-bg flex items-start justify-center p-4 sm:p-6">
      <div className="bg-card rounded-2xl border border-border w-full max-w-lg p-5 sm:p-8 space-y-5">
        <header className="space-y-1">
          <div className="flex items-baseline justify-between gap-3">
            <h1 className="text-lg font-semibold text-gray-900">{step.title}</h1>
            <span className="text-xs text-gray-400 whitespace-nowrap">
              Step {stepIndex + 1} of {steps.length}
            </span>
          </div>
          <div className="h-1 rounded-full bg-card-raised overflow-hidden" role="presentation">
            <div
              className="h-full bg-accent-500 transition-all"
              style={{ width: `${((stepIndex + 1) / steps.length) * 100}%` }}
            />
          </div>
        </header>

        {step.id === "welcome" && (
          <WelcomeStep context={context} companyName={companyName} expiresAt={expiresAt} />
        )}
        {step.id === "personal" && <PersonalStep draft={draft} set={set} />}
        {step.id === "identity" && (
          <IdentityStep
            token={token}
            draft={draft}
            set={set}
            origin={origin}
            onAcceptScan={acceptScan}
            photos={photos}
            setPhotos={setPhotos}
            scanAvailable={context.scan_available}
            country={context.country}
            countryAdjective={context.country_adjective}
          />
        )}
        {step.id === "contact" && <ContactStep draft={draft} set={set} context={context} />}
        {step.id === "tax" && <TaxStep draft={draft} set={set} taxRegistrations={context.tax_registrations} />}
        {step.id === "banking" && (
          <BankingStep
            token={token}
            draft={draft}
            set={set}
            origin={origin}
            onAcceptScan={acceptScan}
            photos={photos}
            setPhotos={setPhotos}
            scanAvailable={context.scan_available}
          />
        )}
        {step.id === "check" && (
          <CompetencyStep token={token} savedAnswers={context.competency_answers} />
        )}
        {step.id === "summary" && <SummaryStep draft={draft} photos={photos} />}

        {error && (
          <p className="text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">
            {error}
          </p>
        )}

        <div className="flex items-center gap-3 pt-1">
          {stepIndex > 0 && (
            <button
              type="button"
              onClick={() => saveAndGo(-1)}
              className="min-h-11 px-4 rounded-lg border border-border text-sm text-gray-700"
            >
              Back
            </button>
          )}
          {step.id === "summary" ? (
            <button
              type="button"
              onClick={submit}
              disabled={submitting}
              className="min-h-11 flex-1 px-4 rounded-lg bg-accent-500 text-accent-fg text-sm font-medium disabled:opacity-60"
            >
              {submitting ? "Sending…" : "Send to the office"}
            </button>
          ) : (
            <button
              type="button"
              onClick={() => saveAndGo(1)}
              disabled={saving}
              className="min-h-11 flex-1 px-4 rounded-lg bg-accent-500 text-accent-fg text-sm font-medium disabled:opacity-60"
            >
              {saving ? "Saving…" : "Next"}
            </button>
          )}
        </div>

        <p className="text-xs text-gray-400 text-center">
          Your answers are saved with the office after every step, so you can stop and
          come back to this link.
        </p>
      </div>
    </div>
  );
}

function readError(err: unknown): string | null {
  // A timeout arrives with no `response` at all, so every caller's `?? "…"`
  // fallback used to fire and blame whatever that caller was doing ("That photo
  // could not be uploaded"). On a phone with two bars that is the wrong
  // diagnosis pointed at the wrong thing, and the reader retries the same photo
  // instead of moving somewhere with signal. Plain wording on purpose: this
  // page is read on a phone, probably not in the reader's first language.
  const code = (err as { code?: string } | null)?.code;
  if (code === "ECONNABORTED" || code === "ETIMEDOUT") {
    return "That took too long and was stopped. Please check your connection and try again.";
  }
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : null;
}

// ── Field primitives ─────────────────────────────────────────────
// Deliberately local rather than the app's `Input`: this page renders outside
// the auth layout for someone on a phone, and the touch targets here are larger
// than the in-app form controls.

function Text({ label, value, onChange, hint, type = "text", required }: {
  label: string;
  value: string | null | undefined;
  onChange: (v: string) => void;
  hint?: string;
  type?: string;
  required?: boolean;
}) {
  return (
    <label className="block space-y-1">
      <span className="text-sm font-medium text-gray-700">
        {label}{required && <span className="text-gray-400"> (needed)</span>}
      </span>
      <input
        type={type}
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value)}
        className="w-full min-h-11 px-3 rounded-lg border border-border bg-card-raised text-base text-gray-900"
      />
      {hint && <span className="block text-xs text-gray-400">{hint}</span>}
    </label>
  );
}

function Choice({ label, value, options, onChange }: {
  label: string;
  value: string | null | undefined;
  options: { value: string; label: string }[];
  onChange: (v: string) => void;
}) {
  return (
    <label className="block space-y-1">
      <span className="text-sm font-medium text-gray-700">{label}</span>
      <select
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value)}
        className="w-full min-h-11 px-3 rounded-lg border border-border bg-card-raised text-base text-gray-900"
      >
        <option value="">Please choose</option>
        {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </label>
  );
}

// ── Steps ────────────────────────────────────────────────────────

function WelcomeStep({ context, companyName, expiresAt }: {
  context: SelfOnboardingContext;
  companyName: string | null;
  expiresAt: string | null;
}) {
  return (
    <div className="space-y-4">
      <p className="text-base text-gray-900">
        Hi {context.employee_first_name}
      </p>
      {context.review_note && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 space-y-1">
          <p className="text-sm font-medium text-amber-900">The office asked you to check:</p>
          <p className="text-sm text-amber-900">{context.review_note}</p>
        </div>
      )}
      <p className="text-sm text-gray-700">
        {companyName} has started your file. Please fill in your own details and take a
        photo of your ID. It takes about ten minutes.
      </p>
      <dl className="rounded-lg border border-border bg-card-raised p-3 space-y-1.5 text-sm">
        <div className="flex justify-between gap-3">
          <dt className="text-gray-500">Name</dt>
          <dd className="text-gray-900 text-right">
            {context.employee_first_name} {context.employee_last_name}
          </dd>
        </div>
        {context.position && (
          <div className="flex justify-between gap-3">
            <dt className="text-gray-500">Position</dt>
            <dd className="text-gray-900 text-right">{context.position}</dd>
          </div>
        )}
        <div className="flex justify-between gap-3">
          <dt className="text-gray-500">Company</dt>
          <dd className="text-gray-900 text-right">{companyName}</dd>
        </div>
      </dl>
      <p className="text-xs text-gray-400">
        If anything above is wrong, you can correct it on the next screens — the office
        checks everything before it goes into your file. This link works until{" "}
        {expiresAt ? formatDate(expiresAt) : "shortly"}.
      </p>
    </div>
  );
}

function PersonalStep({ draft, set }: { draft: OnboardingDraft; set: (p: OnboardingDraft) => void }) {
  return (
    <div className="space-y-4">
      <Text label="First name" value={draft.first_name} onChange={(v) => set({ first_name: v })} />
      <Text label="Last name" value={draft.last_name} onChange={(v) => set({ last_name: v })} />
      <Text
        label="Date of birth" type="date" required
        value={draft.date_of_birth} onChange={(v) => set({ date_of_birth: v })}
      />
      <Choice
        label="Gender" value={draft.gender} onChange={(v) => set({ gender: v })}
        options={[
          { value: "male", label: "Male" },
          { value: "female", label: "Female" },
          { value: "other", label: "Other" },
          { value: "prefer_not_to_say", label: "Prefer not to say" },
        ]}
      />
      <Choice
        label="Marital status" value={draft.marital_status} onChange={(v) => set({ marital_status: v })}
        options={[
          { value: "single", label: "Single" },
          { value: "married", label: "Married" },
          { value: "divorced", label: "Divorced" },
          { value: "widowed", label: "Widowed" },
          { value: "life_partner", label: "Life partner" },
        ]}
      />
      <Text label="Nationality" value={draft.nationality} onChange={(v) => set({ nationality: v })} />
    </div>
  );
}

function IdentityStep(props: {
  token: string;
  draft: OnboardingDraft;
  set: (p: OnboardingDraft) => void;
  origin: Record<string, FieldOrigin>;
  onAcceptScan: (p: OnboardingDraft) => void;
  photos: OnboardingPhotoInfo[];
  setPhotos: (p: OnboardingPhotoInfo[]) => void;
  scanAvailable: boolean;
  country: string | null;
  countryAdjective: string | null;
}) {
  const { draft, set, country, countryAdjective } = props;
  return (
    <div className="space-y-4">
      <PhotoField {...props} kind="id_copy" onPrefill={set} />
      <Text
        label="ID or passport number" required
        value={draft.id_number} onChange={(v) => set({ id_number: v })}
        hint={`Your ${countryAdjective ? `${countryAdjective} ` : ""}ID number, or your passport number if you do not have one.`}
      />
      <label className="flex items-start gap-2.5">
        <input
          type="checkbox"
          checked={!!draft.work_permit_required}
          onChange={(e) => set({ work_permit_required: e.target.checked })}
          className="mt-1 h-5 w-5"
        />
        <span className="text-sm text-gray-700">
          I need a work permit to work in {country ?? "this country"}
          <span className="block text-xs text-gray-400">
            {countryAdjective ? `${countryAdjective} citizens` : "Citizens"} and permanent residents do not.
          </span>
        </span>
      </label>
      {draft.work_permit_required && (
        <>
          <PhotoField {...props} kind="work_permit" onPrefill={set} />
          <Text
            label="Permit number" required
            value={draft.work_permit_number} onChange={(v) => set({ work_permit_number: v })}
          />
          <Text
            label="Permit expires" type="date" required
            value={draft.work_permit_expires} onChange={(v) => set({ work_permit_expires: v })}
          />
        </>
      )}
    </div>
  );
}

function ContactStep({ draft, set, context }: {
  draft: OnboardingDraft;
  set: (p: OnboardingDraft) => void;
  context: SelfOnboardingContext;
}) {
  return (
    <div className="space-y-4">
      <Text
        label="Where you live" required
        value={draft.address} onChange={(v) => set({ address: v })}
        hint="Street, suburb, town and postal code."
      />
      <Text label="Your phone number" type="tel" required
        value={draft.phone} onChange={(v) => set({ phone: v })} />
      <Text
        label="Your email address" type="email"
        value={draft.email ?? context.email} onChange={(v) => set({ email: v })}
        hint={context.email ? `The office has ${context.email}. Correct it here if that is wrong.` : undefined}
      />
      <div className="pt-2 space-y-1">
        <p className="text-sm font-medium text-gray-900">If something happens at work</p>
        <p className="text-xs text-gray-400">Who should we call?</p>
      </div>
      <Text label="Their name" required
        value={draft.emergency_contact_name} onChange={(v) => set({ emergency_contact_name: v })} />
      <Text label="Their phone number" type="tel" required
        value={draft.emergency_contact_phone} onChange={(v) => set({ emergency_contact_phone: v })} />
      <Text label="How you know them"
        value={draft.emergency_contact_relationship}
        onChange={(v) => set({ emergency_contact_relationship: v })}
        hint="For example: wife, brother, friend." />
    </div>
  );
}

function TaxStep({ draft, set, taxRegistrations }: {
  draft: OnboardingDraft; set: (p: OnboardingDraft) => void; taxRegistrations: boolean;
}) {
  return (
    <div className="space-y-4">
      <p className="text-sm text-gray-500">
        Leave anything blank that you do not have — the office can sort it out with the
        accountant.
      </p>
      {taxRegistrations && (
        <>
          <Text label="SARS income tax number" value={draft.sars_income_tax_ref}
            onChange={(v) => set({ sars_income_tax_ref: v })} />
          <Text label="UIF reference number" value={draft.uif_reference_no}
            onChange={(v) => set({ uif_reference_no: v })} />
        </>
      )}
      <Text label="VAT or tax number" value={draft.tax_number}
        onChange={(v) => set({ tax_number: v })}
        hint="Only if you have your own registered business." />
    </div>
  );
}

function BankingStep(props: {
  token: string;
  draft: OnboardingDraft;
  set: (p: OnboardingDraft) => void;
  origin: Record<string, FieldOrigin>;
  onAcceptScan: (p: OnboardingDraft) => void;
  photos: OnboardingPhotoInfo[];
  setPhotos: (p: OnboardingPhotoInfo[]) => void;
  scanAvailable: boolean;
}) {
  const { draft, set } = props;
  const onPaper = !!draft.banking_on_paper;
  return (
    <div className="space-y-4">
      <label className="flex items-start gap-2.5">
        <input
          type="checkbox"
          checked={onPaper}
          onChange={(e) => set({ banking_on_paper: e.target.checked })}
          className="mt-1 h-5 w-5"
        />
        <span className="text-sm text-gray-700">
          I will bring my bank details to the office
          <span className="block text-xs text-gray-400">
            Tick this if you do not have an account yet, or do not have the details with you.
          </span>
        </span>
      </label>
      {!onPaper && (
        <>
          <PhotoField {...props} kind="bank_card" onPrefill={set} />
          <Text label="Bank" value={draft.bank_name} onChange={(v) => set({ bank_name: v })} />
          <Text label="Account number" value={draft.bank_account_number}
            onChange={(v) => set({ bank_account_number: v })} />
          <Text label="Branch code" value={draft.bank_branch_code}
            onChange={(v) => set({ bank_branch_code: v })}
            hint="Not on the card — check your bank app or your statement." />
          <Text label="Name on the account" value={draft.bank_account_holder}
            onChange={(v) => set({ bank_account_holder: v })}
            hint="Not on the card either. Type it as the bank has it." />
          <p className="text-xs text-gray-400">
            Please fill in all four, or tick the box above. Three out of four cannot be
            paid into.
          </p>
        </>
      )}
    </div>
  );
}

function SummaryStep({ draft, photos }: {
  draft: OnboardingDraft;
  photos: OnboardingPhotoInfo[];
}) {
  const rows: [string, string | null | undefined][] = [
    ["Name", [draft.first_name, draft.last_name].filter(Boolean).join(" ") || null],
    ["Date of birth", draft.date_of_birth ? formatDate(draft.date_of_birth) : null],
    ["ID / passport", draft.id_number],
    ["Address", draft.address],
    ["Phone", draft.phone],
    ["Email", draft.email],
    ["Emergency contact", draft.emergency_contact_name],
    ["Emergency phone", draft.emergency_contact_phone],
    ["Bank", draft.banking_on_paper ? "Bringing details to the office" : draft.bank_name],
    ["Account number", draft.banking_on_paper ? null : draft.bank_account_number],
  ];
  return (
    <div className="space-y-4">
      <p className="text-sm text-gray-700">Please confirm everything is correct.</p>
      <dl className="rounded-lg border border-border bg-card-raised p-3 space-y-1.5 text-sm">
        {rows.filter(([, v]) => v).map(([label, value]) => (
          <div key={label} className="flex flex-wrap gap-x-3">
            <dt className="text-gray-500">{label}</dt>
            <dd className="ml-auto min-w-0 text-gray-900 text-right break-words">{value}</dd>
          </div>
        ))}
      </dl>
      <p className="text-sm text-gray-500">
        {photos.length} photo{photos.length === 1 ? "" : "s"} attached.
      </p>
      <p className="text-xs text-gray-400">
        The office checks everything before it goes into your file, and will print your
        forms for you to sign.
      </p>
    </div>
  );
}

// ── Photo capture + scan ─────────────────────────────────────────

const CONFLICT_LABELS: Record<string, string> = {
  first_name: "First name",
  last_name: "Last name",
  date_of_birth: "Date of birth",
  id_number: "ID / passport number",
  nationality: "Nationality",
  work_permit_number: "Permit number",
  work_permit_expires: "Permit expires",
  bank_name: "Bank",
  bank_account_number: "Account number",
};

function PhotoField({ token, kind, photos, setPhotos, scanAvailable, draft, origin, onPrefill, onAcceptScan }: {
  token: string;
  kind: OnboardingPhotoKind;
  photos: OnboardingPhotoInfo[];
  setPhotos: (p: OnboardingPhotoInfo[]) => void;
  scanAvailable: boolean;
  draft: OnboardingDraft;
  origin: Record<string, FieldOrigin>;
  onPrefill: (patch: OnboardingDraft) => void;
  onAcceptScan: (patch: OnboardingDraft) => void;
}) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [busy, setBusy] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [conflicts, setConflicts] = useState<ScanConflict[]>([]);
  const mine = photos.filter((p) => p.kind === kind);

  async function upload(file: File) {
    setBusy(true);
    setMessage(null);
    const form = new FormData();
    form.append("kind", kind);
    form.append("file", file);
    try {
      const { data } = await pub.post<OnboardingPhotoInfo>(
        // A phone camera photo over a mobile uplink is the slowest thing this
        // page does, and it is the FIRST thing it asks for. 30 s would turn a
        // weak signal into "that photo could not be uploaded", which reads as
        // a problem with the photo.
        `/self/${token}/onboarding/photos`, form,
        { timeout: PUB_AI_TIMEOUT_MS },
      );
      setPhotos([...photos, data]);
      if (scanAvailable) await scan(data.id);
    } catch (err) {
      setMessage(readError(err) ?? "That photo could not be uploaded.");
    } finally {
      setBusy(false);
    }
  }

  async function scan(photoId: number) {
    setScanning(true);
    try {
      const { data } = await pub.post<OnboardingScanResult>(
        // The one call on this page that is allowed to be slow: a vision call
        // the server itself caps at 85 s (`doc_ai_timeout_seconds`). The 30 s
        // default would cut it off well before the backend could answer.
        `/self/${token}/onboarding/photos/${photoId}/scan`, {},
        { timeout: PUB_AI_TIMEOUT_MS },
      );
      if (data.recognized && Object.keys(data.fields).length > 0) {
        // A SUGGESTION, and it stays one. Empty boxes get filled; a box that
        // already holds something the OFFICE pre-filled or the PERSON typed is
        // never overwritten — the disagreement is shown and they choose.
        //
        // Without this rule, moving the ID scan to the front (which is what
        // makes the wizard fast) would have made the problem worse rather than
        // better: more pre-filled values for a blurry photo to quietly replace.
        const { fills, conflicts: found } = splitScanResult(data.fields, draft, origin);
        if (Object.keys(fills).length) onAcceptScan(fills);
        setConflicts(found);
        setMessage(
          Object.keys(fills).length
            ? `We read some details from your photo — please check them.${
                data.notes.length ? ` ${data.notes.join(" ")}` : ""
              }`
            : found.length
              ? null
              : "Your photo matches what we already have.",
        );
      } else if (data.reason === "budget_exhausted") {
        setMessage("Please type the rest in — the reader is used up for this form.");
      } else if (data.reason && data.reason !== "unavailable") {
        setMessage("We could not read that photo. Please type the details in below.");
      }
    } catch {
      setMessage("We could not read that photo. Please type the details in below.");
    } finally {
      setScanning(false);
    }
  }

  async function remove(photoId: number) {
    try {
      await pub.delete(`/self/${token}/onboarding/photos/${photoId}`);
      setPhotos(photos.filter((p) => p.id !== photoId));
      setMessage(null);
    } catch (err) {
      setMessage(readError(err) ?? "Could not remove that photo.");
    }
  }

  return (
    <div className="space-y-2 rounded-lg border border-dashed border-border p-3">
      <p className="text-sm font-medium text-gray-700">Photo of your {PHOTO_LABELS[kind]}</p>
      {mine.length === 0 ? (
        <p className="text-xs text-gray-400">
          Lay it flat, good light, all four corners in the picture.
        </p>
      ) : (
        <ul className="space-y-1">
          {mine.map((p) => (
            <li key={p.id} className="flex items-center justify-between gap-3 text-sm">
              <span className="text-gray-700"><Icon name="check" inline /> Photo added</span>
              <button
                type="button"
                onClick={() => remove(p.id)}
                className="min-h-11 px-3 text-sm text-gray-500 underline"
              >
                Take again
              </button>
            </li>
          ))}
        </ul>
      )}
      {/* Bare <input type="file"> is hidden behind our own button: the native
          control labels itself in the OS language and cannot be translated —
          the same reason the app has FilePicker. */}
      <input
        ref={inputRef}
        type="file"
        accept="image/jpeg,image/png"
        capture="environment"
        className="sr-only"
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) upload(file);
          e.target.value = "";
        }}
      />
      <button
        type="button"
        onClick={() => inputRef.current?.click()}
        disabled={busy || scanning}
        className="min-h-11 w-full px-4 rounded-lg border border-border bg-card-raised text-sm font-medium text-gray-700 disabled:opacity-60"
      >
        {busy ? "Uploading…" : scanning ? "Reading…" : mine.length ? "Take another photo" : "Take a photo"}
      </button>
      {message && <p className="text-xs text-gray-500">{message}</p>}

      {conflicts.map((c) => (
        <div key={c.field} className="rounded-lg border border-amber-200 bg-amber-50 p-2.5 space-y-2">
          <p className="text-sm text-amber-900">
            {/* The label is presentation and stays here; `splitScanResult` deals
                in field names, so it can be tested without any wording. */}
            <span className="font-medium">
              {CONFLICT_LABELS[c.field] ?? c.field.replace(/_/g, " ")}
            </span>{" "}
            does not match.
          </p>
          <div className="space-y-1.5">
            <button
              type="button"
              onClick={() => {
                onPrefill({ [c.field]: c.existing } as OnboardingDraft);
                setConflicts((rest) => rest.filter((x) => x.field !== c.field));
              }}
              className="min-h-11 w-full px-3 rounded-lg border border-border bg-card text-left text-sm text-gray-900"
            >
              {c.existingOrigin === "office" ? "The office has" : "You entered"}{" "}
              <span className="font-medium">{c.existing}</span>
            </button>
            <button
              type="button"
              onClick={() => {
                onAcceptScan({ [c.field]: c.scanned } as OnboardingDraft);
                setConflicts((rest) => rest.filter((x) => x.field !== c.field));
              }}
              className="min-h-11 w-full px-3 rounded-lg border border-border bg-card text-left text-sm text-gray-900"
            >
              Your document says <span className="font-medium">{c.scanned}</span>
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}

// ── Skills check ─────────────────────────────────────────────────

function CompetencyStep({ token, savedAnswers }: {
  token: string;
  savedAnswers: SelfOnboardingContext["competency_answers"];
}) {
  const [tasks, setTasks] = useState<CompetencyTaskInfo[] | null>(null);
  const [answers, setAnswers] = useState<Record<number, string>>(
    Object.fromEntries((savedAnswers ?? []).map((a) => [a.task_id, a.answer])),
  );
  const [index, setIndex] = useState(0);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    pub.get<{ tasks: CompetencyTaskInfo[] }>(`/self/${token}/onboarding/competency`)
      .then((r) => setTasks(r.data.tasks))
      .catch(() => setTasks([]));
  }, [token]);

  // Saved as they go, so a phone that runs out of battery halfway does not cost
  // the whole check. There is deliberately no visible timer: a clock turns a work
  // sample into pressure, which is not what is being measured.
  async function save(taskId: number, answer: string) {
    setSaving(true);
    try {
      await pub.post(`/self/${token}/onboarding/competency/answers`, {
        answers: [{ task_id: taskId, answer }],
      });
    } catch {
      /* The next step's PATCH and the submit both retry the whole picture. */
    } finally {
      setSaving(false);
    }
  }

  if (tasks === null) return <p className="text-sm text-gray-500">Loading…</p>;
  if (tasks.length === 0) {
    return <p className="text-sm text-gray-500">Nothing to do here — carry on.</p>;
  }

  const task = tasks[index];
  const value = answers[task.id] ?? "";

  return (
    <div className="space-y-4">
      <p className="text-xs text-gray-400">
        Task {index + 1} of {tasks.length}. Take your time — there is no clock.
      </p>
      <p className="text-base text-gray-900">{task.prompt}</p>

      {task.options ? (
        <div className="space-y-2">
          {task.options.map((option) => (
            <button
              key={option}
              type="button"
              onClick={() => setAnswers({ ...answers, [task.id]: option })}
              className={`min-h-11 w-full px-3 rounded-lg border text-left text-sm ${
                value === option
                  ? "border-accent-500 bg-accent-50 text-gray-900"
                  : "border-border bg-card-raised text-gray-700"
              }`}
            >
              {option}
            </button>
          ))}
        </div>
      ) : task.section === "writing" ? (
        <textarea
          rows={5}
          value={value}
          onChange={(e) => setAnswers({ ...answers, [task.id]: e.target.value })}
          className="w-full px-3 py-2 rounded-lg border border-border bg-card-raised text-base text-gray-900"
        />
      ) : (
        <input
          type="text"
          inputMode="numeric"
          value={value}
          onChange={(e) => setAnswers({ ...answers, [task.id]: e.target.value })}
          className="w-full min-h-11 px-3 rounded-lg border border-border bg-card-raised text-base text-gray-900"
        />
      )}

      <div className="flex items-center gap-3">
        {index > 0 && (
          <button
            type="button"
            onClick={() => setIndex(index - 1)}
            className="min-h-11 px-4 rounded-lg border border-border text-sm text-gray-700"
          >
            Previous task
          </button>
        )}
        {index < tasks.length - 1 && (
          <button
            type="button"
            disabled={saving}
            onClick={async () => {
              if (value.trim()) await save(task.id, value);
              setIndex(index + 1);
            }}
            className="min-h-11 flex-1 px-4 rounded-lg border border-border bg-card-raised text-sm font-medium text-gray-700 disabled:opacity-60"
          >
            Next task
          </button>
        )}
        {index === tasks.length - 1 && (
          <button
            type="button"
            disabled={saving}
            onClick={() => { if (value.trim()) save(task.id, value); }}
            className="min-h-11 flex-1 px-4 rounded-lg border border-border bg-card-raised text-sm font-medium text-gray-700 disabled:opacity-60"
          >
            {saving ? "Saving…" : "Save last answer"}
          </button>
        )}
      </div>
    </div>
  );
}
