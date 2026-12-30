import { FormEvent, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { PASSWORD_RULES, passwordMeetsRules } from "@/lib/passwordRules";
import { BRANDING_QUERY_KEY, PRODUCT_NAME } from "@/lib/useInstanceBranding";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import LogoUpload from "@/components/settings/LogoUpload";
import { Button, Card, CardBody, CardHeader, Field, Input, Select, Skeleton } from "@/components/ui";
import { TenantEditor } from "@/pages/settings/CompanySettingsPage";
import type { InstanceBranding, RegionalOptions, RegionalValues, Tenant } from "@/lib/types";
import RegionalFields, { guessRegional } from "@/components/settings/RegionalFields";
import { setRegional } from "@/lib/regional";

/**
 * First run (NI-2 b). Reachable only while the installation has no account —
 * the server enforces that; this page just asks `GET /setup` and sends
 * everyone else to the sign-in page.
 *
 * Steps 1–5 are collected in the browser and sent as ONE `POST /setup`, which
 * creates the admin, the companies, the module list and the regional values
 * (time zone, currency, number format, holidays — NI-2 b2) in a single
 * transaction. Then the page signs in through the ordinary login with the
 * password just typed, and step 6 is the same company form an admin uses
 * later (Settings → Companies). The installation ends "usable, unarmed" (N8).
 */

type Profile = "person" | "company" | "several";
type Kind = "company" | "person";

interface SetupModule {
  key: string;
  label: string;
  always_on: boolean;
}

interface SetupStatus {
  needed: boolean;
  modules: SetupModule[];
  /** NI-2 b2: the product's choice lists, only while `needed`. */
  regional_options: RegionalOptions | null;
}

interface Row {
  kind: Kind;
  display_name: string;
}

const STEPS = ["Account", "Profile", "Companies", "Modules", "Region", "Details", "Name and logo", "Done"] as const;

/** Only DEFAULTS (decision P): the modules step shows them preselected and
 *  everything stays changeable. Marketing is off for every profile because
 *  the broad presets leave it out too (PRESET_EXCLUDED). */
const PROFILE_OFF: Record<Profile, string[]> = {
  person: ["staff", "pos", "marketing", "housekeeping"],
  company: ["marketing"],
  several: ["marketing"],
};

const PROFILE_ROWS: Record<Profile, Row[]> = {
  person: [{ kind: "person", display_name: "" }],
  company: [{ kind: "company", display_name: "" }],
  several: [
    { kind: "company", display_name: "" },
    { kind: "person", display_name: "" },
  ],
};

const PROFILE_OPTIONS: { value: Profile; label: string; hint: string }[] = [
  { value: "person", label: "A person", hint: "Your own household, freelance work or private records." },
  { value: "company", label: "A company", hint: "One business with its invoices, contacts and team." },
  { value: "several", label: "Several", hint: "More than one company, or companies and people side by side." },
];

function errorText(err: unknown, fallback: string): string {
  return axios.isAxiosError(err) ? err.response?.data?.detail ?? fallback : fallback;
}

function StepHeader({ step }: { step: number }) {
  return (
    <ol className="flex flex-wrap gap-x-3 gap-y-1 text-xs" aria-label="Setup steps">
      {STEPS.map((label, i) => (
        <li
          key={label}
          aria-current={i === step ? "step" : undefined}
          className={i === step ? "text-gray-900 font-medium" : i < step ? "text-gray-500" : "text-gray-400"}
        >
          {i + 1}. {label}
        </li>
      ))}
    </ol>
  );
}

/** The installation's own name and app logo: sign-in page and top of the
 *  menu. Not a company's letterhead — that was the step before. Proposed from
 *  the first company or person entered, every part skippable. */
function BrandingStep({ tenants, onDone }: { tenants: Tenant[]; onDone: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const first = tenants[0];
  const [name, setName] = useState(first?.display_name ?? "");
  const [saving, setSaving] = useState(false);
  const { data: branding } = useQuery<InstanceBranding>({
    queryKey: BRANDING_QUERY_KEY,
    queryFn: () => api.get("/branding").then((r) => r.data),
  });
  const refresh = () => qc.invalidateQueries({ queryKey: BRANDING_QUERY_KEY });
  const withLogo = tenants.filter((t) => t.logo_url);

  async function reuseLogo(t: Tenant) {
    if (!t.logo_url) return;
    try {
      // Through the ordinary upload route, so the app logo gets the same
      // processing and its own file; deleting the company logo later does not
      // take the app logo with it.
      const blob = await fetch(t.logo_url, { cache: "no-store" }).then((r) => r.blob());
      const body = new FormData();
      body.append("file", blob, t.logo_url.split("/").pop() ?? "logo");
      await api.post("/branding/logo/light", body);
      refresh();
      toast(`Using the logo of ${t.display_name}.`, "success");
    } catch (err) {
      toast(errorText(err, "Could not use that logo."), "error");
    }
  }

  async function save() {
    setSaving(true);
    try {
      await api.put("/branding", { name: name.trim() });
      refresh();
      onDone();
    } catch (err) {
      toast(errorText(err, "Could not save the name."), "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card as="section">
      <CardHeader
        title="Name and logo of this installation"
        subtitle={`What the sign-in page and the top of the menu show. This is the installation's own mark, separate from each company's invoice logo. Left empty, it shows ${PRODUCT_NAME}.`}
      />
      <CardBody className="space-y-5">
        <Field label="Name" htmlFor="setup-brand-name">
          <Input id="setup-brand-name" maxLength={60} value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        {withLogo.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {withLogo.map((t) => (
              <Button key={t.id} variant="secondary" onClick={() => reuseLogo(t)}>
                Use the logo of {t.display_name}
              </Button>
            ))}
          </div>
        )}
        <div className="grid gap-5 sm:grid-cols-2">
          <LogoUpload
            label="Logo for the light theme"
            hint="Also used in the dark theme when there is no separate one."
            currentUrl={branding?.logo_url ?? null}
            uploadPath="/branding/logo/light"
            onChanged={refresh}
          />
          <LogoUpload
            label="Logo for the dark theme (optional)"
            hint="For a logo whose lettering disappears on a dark background."
            currentUrl={branding?.logo_dark_url ?? null}
            uploadPath="/branding/logo/dark"
            onChanged={refresh}
          />
        </div>
        <div className="flex flex-wrap justify-between gap-2">
          <Button variant="ghost" onClick={onDone}>Skip</Button>
          <Button variant="primary" onClick={save} disabled={saving}>
            {saving ? "Saving…" : "Save and continue"}
          </Button>
        </div>
      </CardBody>
    </Card>
  );
}

export default function SetupPage() {
  const navigate = useNavigate();
  const { login } = useAuth();
  const { data: status, isLoading } = useQuery<SetupStatus>({
    queryKey: ["setup-status"],
    queryFn: () => api.get("/setup").then((r) => r.data),
    staleTime: 0,
  });

  const queryClient = useQueryClient();
  const [step, setStep] = useState(0);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [profile, setProfile] = useState<Profile | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [modules, setModules] = useState<Set<string>>(new Set());
  const [regional, setRegionalDraft] = useState<RegionalValues | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState<Tenant[]>([]);
  const [detailIndex, setDetailIndex] = useState(0);

  // Somebody finished setup (or the page was opened on a running instance):
  // there is nothing to do here. Not while WE are past step 5, though — our
  // own POST is what flipped the answer.
  useEffect(() => {
    if (status && !status.needed && step < 5) navigate("/login", { replace: true });
  }, [status, step, navigate]);

  // A first guess from this browser, which usually sits next to the machine.
  useEffect(() => {
    if (status?.regional_options && regional === null) setRegionalDraft(guessRegional(status.regional_options));
  }, [status, regional]);

  const allKeys = useMemo(() => (status?.modules ?? []).map((m) => m.key), [status]);

  function chooseProfile(p: Profile) {
    setProfile(p);
    setRows(PROFILE_ROWS[p].map((r) => ({ ...r })));
    setModules(new Set(allKeys.filter((k) => !PROFILE_OFF[p].includes(k))));
  }

  if (isLoading || !status) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-bg p-4">
        <Skeleton className="h-64 w-full max-w-lg" />
      </div>
    );
  }

  const accountOk =
    name.trim().length > 0 && /.+@.+\..+/.test(email.trim()) && passwordMeetsRules(password) && password === confirm;
  const rowsOk = rows.length > 0 && rows.every((r) => r.display_name.trim().length > 0);

  function next(e?: FormEvent) {
    e?.preventDefault();
    setError(null);
    setStep((s) => s + 1);
  }

  async function create() {
    if (!profile) return;
    setBusy(true);
    setError(null);
    try {
      await api.post("/setup", {
        admin: { name: name.trim(), email: email.trim(), password },
        profile,
        tenants: rows.map((r) => ({ kind: r.kind, display_name: r.display_name.trim() })),
        modules: [...modules],
        regional,
      });
      // Every formatter reads these (lib/regional.ts); from here on the
      // wizard shows dates and amounts the way the installation will.
      if (regional) {
        setRegional({ timeZone: regional.time_zone, currency: regional.currency, locale: regional.locale });
      }
      queryClient.invalidateQueries({ queryKey: BRANDING_QUERY_KEY });
      const signedIn = await login(email.trim(), password);
      if (signedIn.status !== "signed-in") {
        // A fresh account has no second factor; if this ever changes, the
        // sign-in page is where that step lives.
        navigate("/login", { replace: true });
        return;
      }
      setPassword("");
      setConfirm("");
      // In the order they were entered: /tenants sorts by name, and the
      // first one entered is the admin's default company.
      const tenants = (await api.get<Tenant[]>("/tenants")).data.slice().sort((a, b) => a.id - b.id);
      setCreated(tenants);
      setDetailIndex(0);
      setStep(5);
    } catch (err) {
      setError(errorText(err, "Setup failed. Nothing was created; check the fields and try again."));
    } finally {
      setBusy(false);
    }
  }

  const detail = created[detailIndex];

  async function nextDetail() {
    if (detailIndex + 1 < created.length) {
      setDetailIndex(detailIndex + 1);
      return;
    }
    // Re-read before the branding step: a logo uploaded just now is what it
    // offers to reuse.
    try {
      const fresh = (await api.get<Tenant[]>("/tenants")).data.slice().sort((a, b) => a.id - b.id);
      setCreated(fresh);
    } catch {
      // The step works without it; it just offers no logo to reuse.
    }
    next();
  }

  return (
    <div className="min-h-screen bg-bg p-4 sm:p-6">
      <div className={`mx-auto space-y-4 ${step === 5 ? "max-w-4xl" : "max-w-lg"}`}>
        <div className="space-y-2">
          <h1 className="text-xl font-semibold text-gray-900">Set up {PRODUCT_NAME}</h1>
          <StepHeader step={step} />
        </div>

        {step === 0 && (
          <Card as="section">
            <CardHeader
              title="Your account"
              subtitle="This installation is empty. The account you create now is its administrator."
            />
            <CardBody>
              <form onSubmit={next} className="space-y-4">
                <Field label="Name" htmlFor="setup-name">
                  <Input id="setup-name" value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" autoFocus />
                </Field>
                <Field label="Email" htmlFor="setup-email" hint="You sign in with this address.">
                  <Input id="setup-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" />
                </Field>
                <Field label="Password" htmlFor="setup-password">
                  <Input
                    id="setup-password"
                    type="password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    autoComplete="new-password"
                  />
                </Field>
                {password && (
                  <div className="space-y-0.5 -mt-2">
                    {PASSWORD_RULES.map((r) => (
                      <p key={r.label} className={`text-xs ${r.test(password) ? "text-emerald-700" : "text-gray-500"}`}>
                        <Icon name="check" inline className={r.test(password) ? "" : "opacity-25"} label={r.test(password) ? "Met" : "Not met yet"} /> {r.label}
                      </p>
                    ))}
                  </div>
                )}
                <Field
                  label="Confirm password"
                  htmlFor="setup-confirm"
                  error={confirm && confirm !== password ? "The two passwords differ." : null}
                >
                  <Input
                    id="setup-confirm"
                    type="password"
                    value={confirm}
                    onChange={(e) => setConfirm(e.target.value)}
                    autoComplete="new-password"
                  />
                </Field>
                <div className="flex justify-end">
                  <Button type="submit" variant="primary" disabled={!accountOk}>Continue</Button>
                </div>
              </form>
            </CardBody>
          </Card>
        )}

        {step === 1 && (
          <Card as="section">
            <CardHeader
              title="What is this installation for?"
              subtitle="This only sets defaults for the next two steps. You can change everything later in Settings."
            />
            <CardBody className="space-y-2">
              {PROFILE_OPTIONS.map((o) => (
                <label
                  key={o.value}
                  className={`flex items-start gap-3 min-h-[44px] rounded-lg border px-3 py-2 cursor-pointer ${
                    profile === o.value ? "border-accent-500 bg-accent-50" : "border-border hover:border-border-strong"
                  }`}
                >
                  <input
                    type="radio"
                    name="profile"
                    checked={profile === o.value}
                    onChange={() => chooseProfile(o.value)}
                    className="mt-1 h-4 w-4 accent-accent-500"
                  />
                  <span>
                    <span className="block text-sm font-medium text-gray-900">{o.label}</span>
                    <span className="block text-xs text-gray-500">{o.hint}</span>
                  </span>
                </label>
              ))}
              <div className="flex justify-between pt-2">
                <Button variant="ghost" onClick={() => setStep(0)}>Back</Button>
                <Button variant="primary" onClick={() => next()} disabled={!profile}>Continue</Button>
              </div>
            </CardBody>
          </Card>
        )}

        {step === 2 && (
          <Card as="section">
            <CardHeader
              title="Companies and people"
              subtitle="Everything in this installation belongs to one of these: invoices, contacts, staff. Add at least one. Address, bank details and logo follow after this step."
            />
            <CardBody className="space-y-3">
              {rows.map((r, i) => (
                <div key={i} className="flex flex-wrap items-end gap-2">
                  <Field label="Kind" htmlFor={`setup-kind-${i}`} className="w-32">
                    <Select
                      id={`setup-kind-${i}`}
                      value={r.kind}
                      onChange={(e) =>
                        setRows(rows.map((x, j) => (j === i ? { ...x, kind: e.target.value as Kind } : x)))
                      }
                    >
                      <option value="company">Company</option>
                      <option value="person">Person</option>
                    </Select>
                  </Field>
                  <Field label={r.kind === "person" ? "Full name" : "Company name"} htmlFor={`setup-name-${i}`} className="flex-1 basis-48 min-w-0">
                    <Input
                      id={`setup-name-${i}`}
                      value={r.display_name}
                      maxLength={120}
                      onChange={(e) =>
                        setRows(rows.map((x, j) => (j === i ? { ...x, display_name: e.target.value } : x)))
                      }
                    />
                  </Field>
                  {rows.length > 1 && (
                    <Button variant="ghost" onClick={() => setRows(rows.filter((_, j) => j !== i))}>
                      Remove
                    </Button>
                  )}
                </div>
              ))}
              <Button variant="secondary" onClick={() => setRows([...rows, { kind: "company", display_name: "" }])}>
                Add another
              </Button>
              <div className="flex justify-between pt-2">
                <Button variant="ghost" onClick={() => setStep(1)}>Back</Button>
                <Button variant="primary" onClick={() => next()} disabled={!rowsOk}>Continue</Button>
              </div>
            </CardBody>
          </Card>
        )}

        {step === 3 && (
          <Card as="section">
            <CardHeader
              title="Modules"
              subtitle="What this installation runs. A module that is off is hidden for everyone; switching it on later in Settings → Instance loses nothing."
            />
            <CardBody className="space-y-3">
              <ul className="grid gap-x-6 sm:grid-cols-2">
                {status.modules.map((m) => {
                  const on = m.always_on || modules.has(m.key);
                  return (
                    <li key={m.key}>
                      <label className={`flex items-center gap-3 min-h-[44px] ${m.always_on ? "" : "cursor-pointer"}`}>
                        <input
                          type="checkbox"
                          checked={on}
                          disabled={m.always_on}
                          onChange={() => {
                            const nextSet = new Set(modules);
                            if (nextSet.has(m.key)) nextSet.delete(m.key);
                            else nextSet.add(m.key);
                            setModules(nextSet);
                          }}
                          className="h-4 w-4 rounded border-border-strong accent-accent-500"
                        />
                        <span className="text-sm text-gray-900">
                          {m.label}
                          {m.always_on && <span className="text-xs text-gray-500"> · always on</span>}
                        </span>
                      </label>
                    </li>
                  );
                })}
              </ul>
              {error && <p className="text-sm text-red-700 bg-red-50 rounded px-3 py-2">{error}</p>}
              <div className="flex justify-between pt-2">
                <Button variant="ghost" onClick={() => setStep(2)}>Back</Button>
                <Button variant="primary" onClick={() => next()}>Continue</Button>
              </div>
            </CardBody>
          </Card>
        )}

        {step === 4 && regional && status.regional_options && (
          <Card as="section">
            <CardHeader
              title="Region and format"
              subtitle="How times, amounts and dates are shown, and which public holidays the calendar marks. All of it stays changeable in Settings → Instance."
            />
            <CardBody className="space-y-3">
              <RegionalFields
                value={regional}
                onChange={setRegionalDraft}
                options={status.regional_options}
                disabled={busy}
              />
              {error && <p className="text-sm text-red-700 bg-red-50 rounded px-3 py-2">{error}</p>}
              <div className="flex justify-between pt-2">
                <Button variant="ghost" onClick={() => setStep(3)} disabled={busy}>Back</Button>
                <Button variant="primary" onClick={create} disabled={busy}>
                  {busy ? "Creating…" : "Create installation"}
                </Button>
              </div>
            </CardBody>
          </Card>
        )}

        {step === 5 && detail && (
          <section className="space-y-4">
            <div className="space-y-1">
              <h2 className="text-base font-semibold text-gray-900">
                {created.length > 1 ? `${detailIndex + 1} of ${created.length}: ` : ""}
                {detail.display_name}
              </h2>
              <p className="text-sm text-gray-700">
                Your account exists and you are signed in. Add what invoices and letters need for{" "}
                {detail.kind === "person" ? "this person" : "this company"}, then save. Every field is optional
                now and stays editable in Settings → Companies.
              </p>
            </div>
            <div key={detail.id}>
              <TenantEditor tenant={detail} onDeleted={() => undefined} showOtherActions={false} />
            </div>
            <div className="flex flex-wrap justify-between gap-2">
              <Button variant="ghost" onClick={() => setDetailIndex((i) => i - 1)} disabled={detailIndex === 0}>
                Previous
              </Button>
              <Button variant="primary" onClick={nextDetail}>
                {detailIndex + 1 < created.length ? `Next: ${created[detailIndex + 1].display_name}` : "Continue"}
              </Button>
            </div>
          </section>
        )}

        {step === 6 && <BrandingStep tenants={created} onDone={() => next()} />}

        {step === 7 && (
          <Card as="section">
            <CardHeader title="Ready to use, not yet armed" />
            <CardBody className="space-y-3 text-sm text-gray-700">
              <p>
                The installation works: you can add contacts, write invoices and invite colleagues. It does not act
                outward yet. Mail, AI providers and the other channels stay off until you test each one on this
                machine and arm it.
              </p>
              <p>That step is in Settings → Instance → Test &amp; arm, once the mail account or key is set up.</p>
              <div className="flex flex-wrap justify-end gap-2 pt-2">
                <Button variant="secondary" onClick={() => navigate("/", { replace: true })}>
                  Go to the dashboard
                </Button>
                <Button variant="primary" onClick={() => navigate("/settings/instance", { replace: true })}>
                  Open Settings → Instance
                </Button>
              </div>
            </CardBody>
          </Card>
        )}
      </div>
    </div>
  );
}
