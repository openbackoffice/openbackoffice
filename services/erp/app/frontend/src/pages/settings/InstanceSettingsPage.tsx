import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/datetime";
import { useToast } from "@/components/Toast";
import { Badge, Button, Card, CardBody, CardHeader, Field, Input, Modal, Skeleton } from "@/components/ui";
import LogoUpload from "@/components/settings/LogoUpload";
import type { InstanceBranding, InstanceModules, InstanceRegional, RegionalValues } from "@/lib/types";
import RegionalFields from "@/components/settings/RegionalFields";
import BtcpayCard from "@/components/settings/BtcpayCard";
import SocialCard from "@/components/settings/SocialCard";
import BitcoinPricingCard from "@/components/settings/BitcoinPricingCard";
import IndemnityCard from "@/components/settings/IndemnityCard";
import AttentionAlertsCard from "@/components/settings/AttentionAlertsCard";
import WebsiteCard from "@/components/settings/WebsiteCard";
import { SettingsSection, useOpenSections } from "@/components/settings/SettingsSection";
import UpdatesCard from "@/components/settings/UpdatesCard";
import { useAuth } from "@/contexts/AuthContext";
import { BRANDING_QUERY_KEY, PRODUCT_NAME } from "@/lib/useInstanceBranding";

/**
 * Settings → Instance (SAFE-1b, E3). Which machine this is, and which
 * channels it may act outward on.
 *
 * Arming is stored as "armed for machine <hash>". A database restored on
 * another box keeps its rows but not its arming, because the other box has a
 * different hash. "Test & arm" makes ONE connection attempt per stored
 * credential — no retry — and only a clean result arms the channel. The
 * confirmation is the first characters of THIS machine's hash, typed: the
 * number is computed by the server from the host's /etc/machine-id, so the
 * page cannot pretend to be another machine.
 */

type ChannelStatus = "armed" | "armed_elsewhere" | "unarmed" | "not_configured" | "not_in_use";

interface InstanceChannel {
  key: string;
  label: string;
  description: string;
  status: ChannelStatus;
  configured: boolean;
  in_use: boolean;
  armed_at: string | null;
  armed_by: string | null;
  tested_at: string | null;
  armed_for_hash: string | null;
}

interface InstanceStatus {
  instance_hash: string | null;
  last_armed_hash: string | null;
  enforce: boolean;
  machine_id_path: string;
  confirm_length: number;
  channels: InstanceChannel[];
}

interface ArmResult {
  armed: boolean;
  attempts: { target: string; ok: boolean; error: string }[];
  instance: InstanceStatus;
}

const STATUS_BADGE: Record<ChannelStatus, { tone: "success" | "warning" | "danger" | "neutral"; label: string }> = {
  armed: { tone: "success", label: "Armed" },
  armed_elsewhere: { tone: "danger", label: "Armed on another machine" },
  unarmed: { tone: "warning", label: "Not armed" },
  not_configured: { tone: "neutral", label: "Not configured" },
  not_in_use: { tone: "neutral", label: "Not in use" },
};

const MODULES_QUERY_KEY = ["instance-modules"];

function short(hash: string | null, n = 8): string {
  return hash ? `${hash.slice(0, n)}…` : "—";
}

function errorText(err: unknown, fallback: string): string {
  return axios.isAxiosError(err) ? err.response?.data?.detail ?? fallback : fallback;
}

function ArmDialog({
  channel,
  status,
  onClose,
}: {
  channel: InstanceChannel;
  status: InstanceStatus;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<ArmResult | null>(null);

  async function run() {
    setBusy(true);
    try {
      const r = await api.post<ArmResult>(`/instance/${channel.key}/arm`, { confirm });
      setResult(r.data);
      qc.setQueryData(["instance"], r.data.instance);
      qc.invalidateQueries({ queryKey: ["instance-banner"] });
      toast(
        r.data.armed ? `${channel.label} is armed on this machine.` : `${channel.label} stays unarmed — the test failed.`,
        r.data.armed ? "success" : "error",
      );
    } catch (err) {
      toast(errorText(err, "Could not test the channel."), "error");
    } finally {
      setBusy(false);
    }
  }

  const ready = confirm.trim().length === status.confirm_length;

  return (
    <Modal
      onClose={onClose}
      title={`Test & arm — ${channel.label}`}
      footer={
        result ? (
          <Button variant="primary" onClick={onClose}>Close</Button>
        ) : (
          <>
            <Button variant="ghost" onClick={onClose}>Cancel</Button>
            <Button variant="primary" onClick={run} disabled={!ready || busy}>
              {busy ? "Testing…" : "Test & arm"}
            </Button>
          </>
        )
      }
    >
      {!result && (
        <div className="space-y-3 text-sm text-gray-700">
          <p>
            One connection attempt per stored credential, no retry. Only if every attempt
            succeeds is {channel.label} armed — for this machine and no other.
          </p>
          <p className="text-xs text-gray-500">
            This machine: <span className="font-mono text-gray-900">{short(status.instance_hash, 16)}</span>
            {" · "}last armed on:{" "}
            <span className="font-mono text-gray-900">{short(status.last_armed_hash, 16)}</span>
          </p>
          <label className="block space-y-1">
            <span className="text-xs text-gray-500">
              Type the first {status.confirm_length} characters of this machine's hash to confirm
            </span>
            <Input
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              maxLength={status.confirm_length}
              autoFocus
              spellCheck={false}
              autoComplete="off"
              className="font-mono"
            />
          </label>
        </div>
      )}
      {result && (
        <ul className="space-y-1.5 text-xs">
          {result.attempts.map((a) => (
            <li key={a.target} className="flex items-baseline gap-2 flex-wrap">
              <Badge tone={a.ok ? "success" : "danger"}>{a.ok ? "OK" : "Failed"}</Badge>
              <span className="text-gray-700">{a.target}</span>
              {a.error && <span className="text-gray-500 break-words basis-full">{a.error}</span>}
            </li>
          ))}
        </ul>
      )}
    </Modal>
  );
}

/** Name and app logo of this installation (NI-2). What the login page and the
 *  top of the sidebar show; until NI-2 both were compiled in. */
function BrandingCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const { data } = useQuery<InstanceBranding>({
    queryKey: BRANDING_QUERY_KEY,
    queryFn: () => api.get("/branding").then((r) => r.data),
  });
  const [name, setName] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const value = name ?? data?.name ?? "";
  const refresh = () => qc.invalidateQueries({ queryKey: BRANDING_QUERY_KEY });

  async function saveName() {
    setSaving(true);
    try {
      const r = await api.put<InstanceBranding>("/branding", { name: value.trim() });
      qc.setQueryData(BRANDING_QUERY_KEY, r.data);
      setName(null);
      toast("Name saved.", "success");
    } catch (err) {
      toast(errorText(err, "Could not save the name."), "error");
    } finally {
      setSaving(false);
    }
  }

  if (!data) return <Skeleton className="h-40" />;
  return (
    <Card>
      <CardHeader
        title="Name and logo of this installation"
        subtitle="Shown on the sign-in page and at the top of the menu. This is the installation's own mark, not a company's: invoice logos are set per company under Companies."
      />
      <CardBody className="space-y-5">
        <Field label="Name" hint={`Empty shows just ${PRODUCT_NAME}.`}>
          <div className="flex flex-wrap gap-2">
            <Input fluid className="flex-1 min-w-0 basis-56" maxLength={60} value={value} onChange={(e) => setName(e.target.value)} />
            <Button variant="primary" onClick={saveName} disabled={saving || value.trim() === data.name}>
              Save
            </Button>
          </div>
        </Field>
        <div className="grid gap-5 lg:grid-cols-2">
          <LogoUpload
            label="Logo for the light theme"
            hint="Also used in the dark theme when there is no separate one. PNG with a transparent background works best."
            currentUrl={data.logo_url}
            uploadPath="/branding/logo/light"
            onChanged={refresh}
          />
          <LogoUpload
            label="Logo for the dark theme (optional)"
            hint="For a logo whose lettering disappears on a dark background."
            currentUrl={data.logo_dark_url}
            uploadPath="/branding/logo/dark"
            onChanged={refresh}
          />
        </div>
      </CardBody>
    </Card>
  );
}


/** Which modules this installation runs (NI-2 b, N3). Off means hidden and
 *  refused for everyone, admins included; the data and every account's rights
 *  stay, so switching a module back on restores it exactly as it was. */
function ModulesCard({ channelLabels }: { channelLabels: Record<string, string> }) {
  const qc = useQueryClient();
  const toast = useToast();
  const { refreshUser } = useAuth();
  const { data } = useQuery<InstanceModules>({
    queryKey: MODULES_QUERY_KEY,
    queryFn: () => api.get("/instance/modules").then((r) => r.data),
  });
  const [draft, setDraft] = useState<Set<string> | null>(null);
  const [saving, setSaving] = useState(false);

  if (!data) return <Skeleton className="h-40" />;
  const saved = new Set(data.modules.filter((m) => m.enabled).map((m) => m.key));
  const chosen = draft ?? saved;
  const dirty = draft !== null && (draft.size !== saved.size || [...draft].some((k) => !saved.has(k)));

  function toggle(key: string) {
    const next = new Set(chosen);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    setDraft(next);
  }

  async function save() {
    setSaving(true);
    try {
      const r = await api.put<InstanceModules>("/instance/modules", { enabled: [...chosen] });
      qc.setQueryData(MODULES_QUERY_KEY, r.data);
      setDraft(null);
      // Menu, widgets and bell all read the signed-in account's modules, and
      // those just changed — the channel list below may have, too.
      await refreshUser();
      qc.invalidateQueries({ queryKey: ["instance"] });
      qc.invalidateQueries({ queryKey: ["instance-banner"] });
      // Settings → AI shows only the tasks of modules that are on (AI-SET-1).
      qc.invalidateQueries({ queryKey: ["ai-provider"] });
      toast("Modules saved.", "success");
    } catch (err) {
      toast(errorText(err, "Could not save the modules."), "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card>
      <CardHeader
        title="Modules"
        subtitle="A module that is off is hidden and refused for everyone, admins included. Data stays: switching it back on restores everything, including each account's rights."
        actions={
          <Button variant="primary" onClick={save} disabled={!dirty || saving}>
            {saving ? "Saving…" : "Save"}
          </Button>
        }
      />
      <CardBody>
        <ul className="grid gap-x-6 sm:grid-cols-2">
          {data.modules.map((m) => {
            const on = chosen.has(m.key) || m.always_on;
            return (
              <li key={m.key}>
                <label
                  className={`flex items-start gap-3 min-h-[44px] py-2 ${m.always_on ? "cursor-default" : "cursor-pointer"}`}
                >
                  <input
                    type="checkbox"
                    checked={on}
                    disabled={m.always_on}
                    onChange={() => toggle(m.key)}
                    className="mt-0.5 h-4 w-4 rounded border-border-strong accent-accent-500"
                  />
                  <span className="min-w-0">
                    <span className="text-sm text-gray-900">{m.label}</span>
                    {m.always_on && <span className="block text-xs text-gray-500">Always on: the start page.</span>}
                    {!m.always_on && m.channels.length > 0 && (
                      <span className="block text-xs text-gray-500">
                        Off also takes {m.channels.map((c) => channelLabels[c] ?? c).join(", ")} out of use.
                      </span>
                    )}
                  </span>
                </label>
              </li>
            );
          })}
        </ul>
      </CardBody>
    </Card>
  );
}

/** NI-2 b2: time zone, currency, number format, public holidays. Saving
 *  reloads the page: every formatter reads these once at start (main.tsx), and
 *  half a screen in the old zone next to half in the new one would be worse
 *  than a reload. */
function RegionalCard() {
  const toast = useToast();
  const { data } = useQuery<InstanceRegional>({
    queryKey: ["instance-regional"],
    queryFn: () => api.get("/instance/regional").then((r) => r.data),
  });
  const [draft, setDraft] = useState<RegionalValues | null>(null);
  const [saving, setSaving] = useState(false);

  if (!data) return <Skeleton className="h-40" />;
  const value = draft ?? data.values;
  const dirty = draft !== null && JSON.stringify(draft) !== JSON.stringify(data.values);

  async function save() {
    setSaving(true);
    try {
      await api.put<InstanceRegional>("/instance/regional", value);
      toast("Saved. Reloading to apply the new format.", "success");
      window.setTimeout(() => window.location.reload(), 800);
    } catch (err) {
      toast(errorText(err, "Could not save."), "error");
      setSaving(false);
    }
  }

  return (
    <Card>
      <CardHeader
        title="Region and format"
        subtitle="Stored times do not change, only how they are shown: a new time zone moves day and month boundaries in lists and reports. Invoices keep the currency they were issued in."
        actions={
          <Button variant="primary" onClick={save} disabled={!dirty || saving}>
            {saving ? "Saving…" : "Save"}
          </Button>
        }
      />
      <CardBody>
        <RegionalFields value={value} onChange={setDraft} options={data.options} disabled={saving} />
      </CardBody>
    </Card>
  );
}

export default function InstanceSettingsPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [arming, setArming] = useState<InstanceChannel | null>(null);
  const { data, isLoading } = useQuery<InstanceStatus>({
    queryKey: ["instance"],
    queryFn: () => api.get("/instance").then((r) => r.data),
  });
  // Same query and key as ModulesCard, so switching Rentals there updates this.
  const { data: modules } = useQuery<InstanceModules>({
    queryKey: MODULES_QUERY_KEY,
    queryFn: () => api.get("/instance/modules").then((r) => r.data),
  });
  const on = (key: string) => modules?.modules.some((m) => m.key === key && m.enabled) ?? false;
  const rentalsOn = on("rentals");
  // Module settings follow their module (AI-SET-1). These three are plain
  // app settings the server does not refuse, so this is about not asking an
  // installation for the price of something it does not sell.
  const bitcoinOn = on("pos") || rentalsOn;
  // Credentials follow their CHANNEL: asking for a key that this installation
  // cannot arm would end at a "Test & arm" that is not there.
  const channelOn = (key: string) => data?.channels.some((c) => c.key === key && c.in_use) ?? false;
  const btcpayOn = channelOn("btcpay");
  const socialOn = channelOn("social");
  const websiteOn = on("marketing");
  const alertsOn = on("mail") || rentalsOn;
  const { isOpen, toggle } = useOpenSections(["system"]);

  async function disarm(key: string, label: string) {
    try {
      const r = await api.post<InstanceStatus>(`/instance/${key}/disarm`);
      qc.setQueryData(["instance"], r.data);
      qc.invalidateQueries({ queryKey: ["instance-banner"] });
      toast(`${label} disarmed.`, "success");
    } catch (err) {
      toast(errorText(err, "Could not disarm."), "error");
    }
  }

  if (isLoading || !data) return <Skeleton className="h-64" />;

  const inUse = data.channels.filter((c) => c.in_use);
  // A channel of a switched-off module can be neither armed nor used, so it is
  // counted instead of listed. One that is out of use for another reason stays.
  const offChannels = new Set(
    modules?.modules.filter((m) => !m.enabled).flatMap((m) => m.channels),
  );
  const shownChannels = data.channels.filter((c) => c.in_use || !offChannels.has(c.key));
  const hiddenCount = data.channels.length - shownChannels.length;
  const armedCount = inUse.filter((c) => c.status === "armed").length;

  return (
    <div className="space-y-2 max-w-4xl">
      {/* AI-SET-1 (the operator, 2026-11-30): twelve cards in a row, in the order
          they were built, became four sections. System opens by default: UPD-1
          put the update card first because "is there something to install" is
          the question this page is opened for most often. The two AI cards
          (Assistant, meeting vocabulary) moved to Settings → AI. */}
      <SettingsSection
        id="system"
        title="System"
        description="Updates, this machine, and the channels it may act outward on."
        summary={<Badge tone="neutral">{armedCount} of {inUse.length} channels armed</Badge>}
        open={isOpen("system")}
        onToggle={toggle}
      >
        <UpdatesCard />

        <Card>
          <CardHeader
            title="This machine"
            subtitle="An instance acts outward only on channels armed on this machine. A restored copy elsewhere reads unarmed."
            actions={
              <Button variant="ghost" onClick={() => disarm("all", "Every channel")}>
                Disarm all
              </Button>
            }
          />
          <CardBody>
            <dl className="grid gap-x-4 gap-y-2 text-sm sm:grid-cols-[max-content_1fr]">
              <dt className="text-gray-500">Machine hash</dt>
              <dd className="font-mono text-gray-900 break-all">
                {data.instance_hash ?? (
                  <span className="text-red-700 font-sans">
                    Unknown — {data.machine_id_path} is missing or empty. Nothing can be armed.
                  </span>
                )}
              </dd>
              <dt className="text-gray-500">Last armed on</dt>
              <dd className="font-mono text-gray-900 break-all">
                {data.last_armed_hash ?? <span className="font-sans text-gray-500">never</span>}
                {data.last_armed_hash && data.instance_hash && data.last_armed_hash !== data.instance_hash && (
                  <span className="font-sans text-red-700"> — a different machine</span>
                )}
              </dd>
              <dt className="text-gray-500">Mode</dt>
              <dd className="text-gray-900">
                {data.enforce
                  ? "Enforce — unarmed channels are refused."
                  : "Observe — unarmed channels are logged as WOULD BLOCK and still go through."}
              </dd>
            </dl>
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="Channels" />
          <CardBody>
            <ul className="divide-y divide-border">
              {shownChannels.map((c) => {
                const badge = STATUS_BADGE[c.status];
                const canArm = !!data.instance_hash && c.in_use && c.configured && c.status !== "armed";
                return (
                  <li key={c.key} className="py-3 first:pt-0 last:pb-0 flex flex-wrap items-start gap-3">
                    <div className="min-w-0 flex-1 basis-64">
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="text-sm font-medium text-gray-900">{c.label}</span>
                        <Badge tone={badge.tone}>{badge.label}</Badge>
                      </div>
                      <p className="text-xs text-gray-500 mt-0.5">{c.description}</p>
                      {c.armed_at && (
                        <p className="text-xs text-gray-400 mt-0.5">
                          armed {formatDateTime(c.armed_at)} by {c.armed_by ?? "unknown"}
                          {c.armed_for_hash && ` · for ${short(c.armed_for_hash)}`}
                        </p>
                      )}
                    </div>
                    <div className="flex gap-2 flex-shrink-0">
                      {canArm && (
                        <Button variant="secondary" onClick={() => setArming(c)}>Test &amp; arm</Button>
                      )}
                      {c.armed_at && (
                        <Button variant="ghost" onClick={() => disarm(c.key, c.label)}>Disarm</Button>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
            {hiddenCount > 0 && (
              <p className="text-xs text-gray-400 mt-3 pt-3 border-t border-border">
                {hiddenCount === 1
                  ? "1 channel hidden because its module is off."
                  : `${hiddenCount} channels hidden because their modules are off.`}
              </p>
            )}
          </CardBody>
        </Card>
      </SettingsSection>

      <SettingsSection
        id="identity"
        title="Identity"
        description="Name, app logo, language, currency and formats."
        open={isOpen("identity")}
        onToggle={toggle}
      >
        <BrandingCard />
        <RegionalCard />
      </SettingsSection>

      <SettingsSection
        id="modules"
        title="Modules"
        description="Which parts of the app this installation runs."
        summary={
          modules && (
            <Badge tone="neutral">
              {modules.modules.filter((m) => m.enabled).length} of {modules.modules.length} on
            </Badge>
          )
        }
        open={isOpen("modules")}
        onToggle={toggle}
      >
        <ModulesCard channelLabels={Object.fromEntries(data.channels.map((c) => [c.key, c.label]))} />
      </SettingsSection>

      {(btcpayOn || socialOn || bitcoinOn || rentalsOn || websiteOn || alertsOn) && (
        <SettingsSection
          id="module-settings"
          title="Module settings"
          description="Settings that belong to one module, shown while it is on."
          open={isOpen("module-settings")}
          onToggle={toggle}
        >
          {btcpayOn && <BtcpayCard />}
          {bitcoinOn && <BitcoinPricingCard />}
          {/* the test box-1 ①: the guest indemnity belongs to Rentals. Without the module
              the server refuses its settings (403); the card stays away instead
              of showing a switch that cannot be read. */}
          {rentalsOn && <IndemnityCard />}
          {websiteOn && <WebsiteCard />}
          {socialOn && <SocialCard />}
          {alertsOn && <AttentionAlertsCard />}
        </SettingsSection>
      )}

      {arming && <ArmDialog channel={arming} status={data} onClose={() => setArming(null)} />}
    </div>
  );
}
